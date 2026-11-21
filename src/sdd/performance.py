"""Duet music commands shared by realtime playback and NRT rendering."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
from itertools import groupby
import json
import math
from numbers import Real
from pathlib import Path
import random
import subprocess
import time

from .music_mapping import hz
from .mapping_render import sc_atom

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SELECTION_BETA = 2.0
DRIFT_HALF_SECONDS = .25
MUSIC_END = 24.1
RENDER_END = 48.0
REPLAY_PREROLL = .04


def drift_voicings(notes, counts):
    """Lower successive upper notes by one octave, retaining each chord tone."""
    pitches = sorted(notes)
    return [sorted(note - (12 if i >= len(pitches)-count else 0)
                   for i, note in enumerate(pitches)) for count in counts]
def load_performance_config(path=ROOT/'config/performance.json'):
    c = json.loads(Path(path).read_text(encoding='utf-8'))
    # F1 and F4 configurations written before F3 are still usable.
    c.setdefault('selection_beta', DEFAULT_SELECTION_BETA)
    c.setdefault('speed', {'A': [.125, .5], 'B': [1.25, 5.], 'smoothing_seconds': .25})
    energy_probabilities([0.]*6, [False]*6, c['selection_beta'])
    limits = c['frequency_range_hz']
    if len(limits) != 2 or not 40 <= limits[0] < limits[1] <= 2000:
        raise ValueError('performance frequency range must stay within 40..2000 Hz')
    for role in ('A', 'B'):
        groups = c['groups_'+role]
        if len(groups) != 6:
            raise ValueError('one group per EEG channel required')
        for notes in groups:
            if not 1 <= len(notes) <= 6 or len(set(notes)) != len(notes):
                raise ValueError('groups need one to six distinct notes')
            if any(not isinstance(n, int) or n % 12 not in (9, 0, 2, 4, 7)
                   or not c['frequency_range_hz'][0] <= hz(n) <= c['frequency_range_hz'][1]
                   for n in notes):
                raise ValueError('notes must be in A minor pentatonic and frequency range')
    for name in ('brightness_normal', 'brightness_bright'):
        if len(c[name]) != 4 or any(not math.isfinite(v) or not 0 <= v <= 1 for v in c[name]):
            raise ValueError('four finite spectral weights required')
    for name in ('note_interval_seconds', 'chord_crossfade_seconds', 'note_crossfade_seconds',
                 'note_attack_seconds', 'note_release_seconds'):
        if not math.isfinite(c[name]) or c[name] <= 0:
            raise ValueError('music times must be finite and positive')
    if c['note_attack_seconds'] > 1.2 or c['note_release_seconds'] > 5:
        raise ValueError('winter envelope exceeds the 36-voice lifetime budget')
    if not math.isfinite(c['resonance_q']) or not .7 <= c['resonance_q'] <= 2:
        raise ValueError('resonance Q must stay within 0.7..2')
    for role in ('A', 'B'):
        low, high = c['speed'][role]
        if not all(math.isfinite(value) for value in (low, high)) or not 0 < low <= high <= (0.5 if role == 'A' else 5):
            raise ValueError('speed rates exceed the voice lifetime budget')
        if not 500 <= c['roles'][role]['cutoff_hz'] <= 7500:
            raise ValueError('cutoff must stay within 500..7500 Hz')
    if not 0 < c['roles']['A']['attack_seconds'] <= 4 or not 0 < c['roles']['A']['release_seconds'] <= 6:
        raise ValueError('A envelope exceeds the six-chord pool budget')
    if 'drift' in c:
        drift = c['drift']
        counts = drift['lower_top_notes']
        if (len(counts) < 2 or counts[0] != 0
                or any(type(count) is not int for count in counts)
                or any(a >= b for a, b in zip(counts, counts[1:]))
                or counts[-1] > min(map(len, c['groups_A']))):
            raise ValueError('drift requires successive counts of upper notes to lower')
        if not (0 < drift['attack_seconds'] <= DRIFT_HALF_SECONDS/(2*(len(counts)-1))
                and 0 < drift['level'] <= 1):
            raise ValueError('invalid drift attack or level')
        for notes in c['groups_A']:
            voicings = drift_voicings(notes, counts)
            if (any(max(a) <= max(b) for a, b in zip(voicings, voicings[1:]))
                    or any(not limits[0] <= hz(n) <= limits[1] for v in voicings for n in v)):
                raise ValueError('each A drift step must lower the top pitch within range')
    if not math.isfinite(c['speed']['smoothing_seconds']) or c['speed']['smoothing_seconds'] <= 0:
        raise ValueError('speed smoothing must be positive')
    return c


def energy_probabilities(energy, valid, beta):
    """Masked softmax over six already participant-normalized EEG energies."""
    if len(energy) != 6 or len(valid) != 6 or any(type(flag) is not bool for flag in valid):
        raise ValueError('selection needs six EEG energies and six boolean validity flags')
    if isinstance(beta, bool) or not isinstance(beta, Real) or not math.isfinite(beta) or beta <= 0:
        raise ValueError('selection_beta must be finite and positive')
    active = [float(value) for value, eligible in zip(energy, valid) if eligible
              and isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)]
    if len(active) != sum(valid):
        raise ValueError('valid EEG candidates need finite normalized energy')
    if not active:
        return [0.0] * 6
    highest = max(active)
    beta = float(beta)
    weights = [0.0] * 6
    for channel, (value, eligible) in enumerate(zip(energy, valid)):
        if eligible:
            value = float(value)
            gap = value - highest
            exponent = beta * gap if math.isfinite(gap) or beta >= 1 else beta * value - beta * highest
            weights[channel] = math.exp(exponent)
    total = math.fsum(weights)
    return [weight / total for weight in weights]


@dataclass
class ParticipantState:
    participant: str
    input_status: str = 'unconnected'
    features: dict = field(default_factory=dict)
    group: int | None = 0
    note_position: int = 0
    speed: float = 1.25
    brightness: str = 'normal'
    event_state: str = 'idle'
    pending_target: dict = field(default_factory=dict)
    bank: int = 1
    next_note: float = 0.0


@dataclass
class RateClock:
    rate: float
    smoothing: float = .25
    phase: float = 0.0
    at: float | None = None

    def tick(self, at, target):
        if not math.isfinite(at) or (self.at is not None and at < self.at):
            raise ValueError('clock must be finite and monotonic')
        if not math.isfinite(target) or target <= 0:
            raise ValueError('rate must be finite and positive')
        if self.at is None:
            self.at, self.rate = at, target
            return True
        elapsed = at-self.at
        self.at = at
        decay = math.exp(-elapsed/self.smoothing)
        self.phase += target*elapsed + (self.rate-target)*self.smoothing*(1-decay)
        self.rate = target + (self.rate-target)*decay
        due = self.phase >= 1-1e-9
        if due:
            self.phase = self.phase % 1 if elapsed <= .5 else 0.0
            if self.phase > 1-1e-9:
                self.phase = 0.0
        return due


class PerformanceScheduler:
    """Three independent clocks; input refresh never emits or resets a note."""
    def __init__(self, config, seed=8):
        self.engine = PerformanceEngine(config, selection_seed=seed)
        self.clocks = {role: RateClock(config['speed'][role][0], config['speed']['smoothing_seconds'])
                       for role in ('A', 'B')}
        self.jaw = {'A': 0.0, 'B': 0.0}
        self.inputs = {}
        self.probability_at = {'A': -math.inf, 'B': -math.inf}
        self.group_at = None
        self.decisions = []
        self.last_time = -math.inf

    def update(self, role, energy, valid, jaw=None):
        self.engine.node(role)
        energy_probabilities(energy, valid, self.engine.config['selection_beta'])
        if jaw is not None:
            if not math.isfinite(jaw) or not 0 <= jaw <= 1:
                raise ValueError('jaw must be calibrated into 0..1, or None for invalid input')
            self.jaw[role] = jaw
        self.inputs[role] = (list(energy), list(valid))

    def advance(self, at):
        if not math.isfinite(at) or at < self.last_time:
            raise ValueError('music clock must be finite and monotonic')
        self.last_time = at
        messages = self.engine.finish_drift(at)
        for role, clock in self.clocks.items():
            if role not in self.inputs:
                continue
            state = self.engine.states[role]
            if at-self.probability_at[role] >= .3-1e-9:
                state.features['energy'], state.features['valid'] = self.inputs[role]
                self.probability_at[role] = at
            energy, valid = state.features['energy'], state.features['valid']
            if not any(valid) and state.group is None:
                continue
            low, high = self.engine.config['speed'][role]
            target = low+(high-low)*self.jaw[role]
            due = clock.tick(at, target)
            if role == 'A' and self.engine.active_drift:
                state.pending_target['speed'] = clock.rate
            else:
                state.speed = clock.rate
            select = due if role == 'A' else (self.group_at is None or at >= self.group_at-1e-9)
            if select:
                selected, decision = self.engine.select_group(role, energy=energy, valid=valid, at=at)
                messages += selected
                self.decisions.append(decision)
                if role == 'B':
                    self.group_at = at+5 if self.group_at is None or at-self.group_at > .5 else self.group_at+5
            if role == 'B' and due and state.group is not None:
                messages += self.engine.emit_voicing(role, at)
                state.note_position += 1
        return messages


class PerformanceEngine:
    """Independent music states. Selection is requested separately from ticking notes."""
    def __init__(self, config, *, selection_seed=None):
        if selection_seed is not None and type(selection_seed) is not int:
            raise ValueError('selection seed must be an integer')
        self.config = config
        self._selection_rng = {role: random.Random(f'{selection_seed}:{role}')
                               for role in ('A', 'B')} if selection_seed is not None else {}
        self.states = {role: ParticipantState(role, group=None if self._selection_rng else 0)
                       for role in ('A', 'B')}
        self.states['B'].speed = 1/config['note_interval_seconds']
        self.last_time = -1.0
        self.performance_since = math.inf
        self.seen_blinks = set()
        self.blinks = []
        self.active_drift = None
        self.held_drift_voice = None
        self.next_drift_node = 2000

    @staticmethod
    def node(role):
        if role not in ('A', 'B'):
            raise ValueError('participant must be A or B')
        return 1000 if role == 'A' else 1001

    def voicing(self, role):
        state = self.states[role]
        if state.group is None:
            return []
        notes = self.config['groups_'+role][state.group]
        return notes if role == 'A' else [notes[state.note_position % len(notes)]]

    def start_voice(self, role, at, *, alpha_association=False, audible=True):
        config = self.config
        message = ['s_new', 'performanceField'+role, self.node(role), 0, 0,
            'musicEnabled', 1, 'transportAlive', int(audible), 'masterEnergy', config['master_energy'],
            'noteMode', int(role == 'B'), 'attack', 2.0 if role == 'A' else .05,
            'noteAttack', config['note_attack_seconds'], 'noteRelease', config['note_release_seconds'],
            'cutoffHz', config['roles'][role]['cutoff_hz'],
            'resonanceQ', config['resonance_q'],
            'chordAttack', config['roles']['A']['attack_seconds'],
            'chordRelease', config['roles']['A']['release_seconds'],
            'voicingCrossfade', config['chord_crossfade_seconds'] if role == 'A' else config['note_crossfade_seconds'],
            'outputTrim', config['output_trim'], 'reverbMix', config['roles'][role]['reverb_mix'],
            'reverbTime', config['roles'][role]['reverb_seconds']]
        if alpha_association:
            message.extend(['voicingBank', self.states[role].bank, 'associationBrightness', 1])
        return [at, message]

    def emit_voicing(self, role, at, *, resume_chord=False):
        state, node = self.states[role], self.node(role)
        notes = self.voicing(role)
        if not notes:
            return []
        state.bank = 1-state.bank
        suffix = 'A' if state.bank == 0 else 'B'
        resume = ['chordHold', 1] if resume_chord else []
        return [[at, ['n_setn', node, 'voiceFrequencies'+suffix, 6,
                      *[hz(n) for n in notes], *([65.41]*(6-len(notes)))]],
                [at, ['n_setn', node, 'voiceWeights'+suffix, 6,
                      *([1.0]*len(notes)), *([0.0]*(6-len(notes)))]],
                [at, ['n_set', node, 'voicingBank', state.bank,
                      *resume, 'noteTrigger', int(role == 'B')]]]

    def set_group(self, role, group, at):
        self.node(role)
        if isinstance(group, bool) or not isinstance(group, int) or not 0 <= group < 6:
            raise ValueError('group index must be 0..5')
        state = self.states[role]
        result = self.finish_drift(at) if role == 'A' else []
        if role == 'A' and self.active_drift:
            state.pending_target['group'] = group
            return result
        if state.group == group:
            return result
        state.group = group
        state.note_position = 0
        if role == 'A':
            release = self.release_drift_voice(at)
            result += release + self.emit_voicing(role, at, resume_chord=bool(release))
        return result

    def select_group(self, role, *, energy, valid, at):
        self.node(role)
        if not self._selection_rng or not math.isfinite(at) or at < 0:
            raise ValueError('selection needs a seed and a finite nonnegative time')
        probabilities = energy_probabilities(energy, valid,
            self.config.get('selection_beta', DEFAULT_SELECTION_BETA))
        candidates = [group for group, weight in enumerate(probabilities) if weight > 0]
        previous = self.states[role].group
        selected = None
        messages = []
        if candidates:
            selected = self._selection_rng[role].choices(candidates,
                [probabilities[group] for group in candidates])[0]
            messages = self.set_group(role, selected, at)
        return messages, dict(t=at, participant_id=role, energy=list(energy), valid=list(valid),
            probabilities=probabilities, previous_channel=None if previous is None else previous + 1,
            selected_channel=None if selected is None else selected + 1)

    def set_brightness(self, role, endpoint, at):
        self.node(role)
        if endpoint not in ('normal', 'bright'):
            raise ValueError('unknown brightness endpoint')
        result = self.finish_drift(at) if role == 'A' else []
        if role == 'A' and self.active_drift:
            self.states[role].pending_target['brightness'] = endpoint
            return result
        self.states[role].brightness = endpoint
        weights = self.config['brightness_'+endpoint]
        result += self.spectrum_target(role, weights, at)
        if role == 'A' and self.held_drift_voice:
            result.append([at, ['n_setn', self.held_drift_voice['node'], 'musicGroups', 4, *weights]])
        return result

    def spectrum_target(self, role, weights, at):
        return [[at, ['n_setn', self.node(role), 'musicGroups', 4, *weights]]]

    def set_performance(self, enabled, at):
        self.performance_since = at if enabled else math.inf

    def release_drift_voice(self, at, *, stopping=False):
        voice, self.held_drift_voice = self.held_drift_voice, None
        if voice is None:
            return []
        # Make the returned top voicing audible even when a new chord is due
        # at the exact return boundary. This does not extend the event lock.
        attack = self.config['drift']['attack_seconds']
        release_at = at if stopping else max(at, voice['at'] + 2*attack)
        voice['released_at'] = release_at
        return [[release_at, ['n_set', voice['node'], 'gate', 0]]]

    def accept_a_blink(self, candidate, at):
        result = self.finish_drift(at)
        event_id = candidate['event_id']
        record = dict(candidate, received_at=at, accepted=False)
        self.blinks.append(record)
        if event_id in self.seen_blinks:
            record['reason'] = 'duplicate'
            return result
        self.seen_blinks.add(event_id)
        if not candidate['valid']:
            return result
        if candidate['onset_t'] < self.performance_since or at < self.performance_since:
            record['reason'] = 'outside_performance'
        elif not candidate['onset_t'] <= candidate['t'] <= at <= candidate['t']+.5:
            record['reason'] = 'stale_or_invalid_time'
        elif self.active_drift:
            record['reason'] = 'drift_refractory'
        elif self.states['A'].group is None:
            record['reason'] = 'waiting_for_a_group'
        else:
            state = self.states['A']
            drift = self.config['drift']
            downward = drift_voicings(self.voicing('A'), drift['lower_top_notes'])
            route = downward + downward[-2::-1]
            spacing = DRIFT_HALF_SECONDS/(len(downward)-1)
            record.update(accepted=True, reason='', group=state.group, steps=[],
                          returns_at=at+2*DRIFT_HALF_SECONDS)
            self.active_drift = record
            state.event_state = 'drift'
            result.append([at, ['n_set', self.node('A'), 'chordHold', 0]])
            role = self.config['roles']['A']
            for i, notes in enumerate(route):
                onset = at + i*spacing if i < len(route)-1 else record['returns_at']
                result += self.release_drift_voice(onset)
                node = self.next_drift_node
                self.next_drift_node += 1
                voice = dict(at=onset, midi=notes, node=node, released_at=None)
                record['steps'].append(voice)
                self.held_drift_voice = voice
                result += [
                    [onset, ['s_new', 'performanceDrift', node, 0, 0,
                             'attack', drift['attack_seconds'], 'release', role['release_seconds'],
                             'level', drift['level'], 'cutoffHz', role['cutoff_hz'],
                             'resonanceQ', self.config['resonance_q']]],
                    [onset, ['n_setn', node, 'frequencies', 6,
                             *map(hz, notes), *([65.41]*(6-len(notes)))]],
                    [onset, ['n_setn', node, 'weights', 6,
                             *([1.0]*len(notes)), *([0.0]*(6-len(notes)))]],
                    [onset, ['n_setn', node, 'musicGroups', 4,
                             *self.config['brightness_'+state.brightness]]],
                ]
        return result

    def finish_drift(self, at):
        event = self.active_drift
        if event is None or at < event['returns_at']:
            return []
        self.active_drift = None
        state = self.states['A']
        state.event_state = 'idle'
        target = state.pending_target.copy()
        state.pending_target.clear()
        deadline = event['returns_at']
        event['applied_target'] = dict(target, at=deadline)
        result = []
        if 'group' in target:
            result += self.set_group('A', target['group'], deadline)
        if 'brightness' in target:
            result += self.set_brightness('A', target['brightness'], deadline)
        if 'speed' in target:
            state.speed = target['speed']
        return result

    def advance(self, at):
        if not math.isfinite(at) or at < self.last_time:
            raise ValueError('music clock must be finite and monotonic')
        self.last_time = at
        result = self.finish_drift(at)
        state = self.states['B']
        if not 0 < state.speed <= 5:
            raise ValueError('B note speed must stay within 0..5 notes/second')
        if state.group is None or at + 1e-9 < state.next_note:
            return result
        # No catch-up burst after a host stall.
        result += self.emit_voicing('B', at)
        state.note_position += 1
        state.next_note = at + 1/state.speed
        return result


def diagnostic_score(config, parts='duet'):
    """24s: A solo, B solo, duet; fixed chords + spectral endpoint comparison."""
    return _diagnostic_score(config, parts)[0]


def _diagnostic_score(config, parts, fixture=None):
    engine = PerformanceEngine(config, selection_seed=fixture['seed'] if fixture is not None else None)
    selections = []

    def choose(role, checkpoint, at, fixed_group):
        if fixture is None:
            if role == 'A' and checkpoint == 'initial':
                return engine.emit_voicing(role, at)
            return engine.set_group(role, fixed_group, at)
        try:
            frame = fixture['checkpoints'][role][checkpoint]
            energy, valid = frame['energy'], frame['valid']
        except (KeyError, TypeError):
            raise ValueError(f'missing energy or validity at {role}/{checkpoint}') from None
        if not isinstance(energy, list) or not isinstance(valid, list):
            raise ValueError(f'energy and validity must be arrays at {role}/{checkpoint}')
        messages, decision = engine.select_group(role, energy=energy, valid=valid, at=at)
        selections.append(decision)
        return messages

    initial = choose('A', 'initial', .03, 0) + choose('B', 'initial', .04, 0)
    score = []
    for role in ('A', 'B'):
        score.append(engine.start_voice(role, .01, audible=engine.states[role].group is not None))
        score += engine.set_brightness(role, 'normal', .02)
    score += initial
    switches = {40: ('A', 2), 120: ('B', 3)}
    for step in range(240):
        t = round(.04 + step*.1, 5)
        update_mix = ('A', 'B') if step in (0, 80, 160) else ()
        if step in switches:
            role, fixed_group = switches[step]
            waiting = engine.states[role].group is None
            score += choose(role, 'switch', t, fixed_group)
            if waiting and engine.states[role].group is not None:
                update_mix += (role,)
        for role in update_mix:
            audible = (engine.states[role].group is not None and parts in ('duet', role)
                       and (step >= 160 or role == ('A' if step < 80 else 'B')))
            score.append([t, ['n_set', engine.node(role), 'transportAlive', int(audible)]])
        if step in (180, 210):
            for role in ('A', 'B'):
                score += engine.set_brightness(role, 'bright' if step == 180 else 'normal', t)
        score += engine.advance(t)
    for role in ('A', 'B'):
        score.append([MUSIC_END, ['n_set', engine.node(role), 'gate', 0]])
    score.append([RENDER_END, ['c_set', 0, 0]])
    return sorted(score, key=lambda row: row[0]), selections


def selection_replay(config, parts, fixture):
    if not isinstance(fixture, dict) or fixture.get('kind') != 'performance_selection_fixture':
        raise ValueError('performance replay requires a synthetic performance_selection_fixture JSON')
    if type(fixture.get('seed')) is not int:
        raise ValueError('selection fixture seed must be an integer')
    fixed_config = {**config, 'brightness_bright': config['brightness_normal'],
                    'selection_beta': config.get('selection_beta', DEFAULT_SELECTION_BETA)}
    score, selections = _diagnostic_score(fixed_config, parts, fixture)
    return dict(source='synthetic normalized EEG energies; no raw EEG or calibration',
        config=fixed_config, parts=parts, fixture=fixture, seed=fixture['seed'], selections=selections,
        score=score, score_before=diagnostic_score(fixed_config, parts))


def drift_score(config, frames, jaw_rows, candidates, start, end, max_age, *, seed):
    """Drive the performance scheduler from A's causal features and confirmed blinks."""
    scheduler = PerformanceScheduler(config, seed=seed)
    engine = scheduler.engine
    engine.set_performance(True, REPLAY_PREROLL)
    events = defaultdict(list)
    for candidate in candidates:
        events[candidate['t']].append(candidate)
    timestamps = [row['t'] for row in frames]
    jaw_times = [row['t'] for row in jaw_rows]

    def fresh(rows, times, at):
        index = bisect_right(times, at+1e-9)-1
        return rows[index] if index >= 0 and at-times[index] <= max_age else None

    score = []
    duration = end-start
    ticks = {round(REPLAY_PREROLL + step/100, 5) for step in range(math.ceil(duration*100))}
    for at in sorted(ticks | events.keys()):
        raw_at = start + (at-REPLAY_PREROLL)
        eeg = fresh(frames, timestamps, raw_at)
        jaw = fresh(jaw_rows, jaw_times, raw_at)
        scheduler.update('A', eeg['energy'] if eeg else [None]*6, eeg['valid'] if eeg else [False]*6,
                         jaw['amount'] if jaw and jaw['valid'] else None)
        changes = scheduler.advance(at)
        if not score and engine.states['A'].group is not None:
            # Start in the same bundle as the first selected frequencies.
            score.append(engine.start_voice('A', at))
            score += engine.set_brightness('A', 'normal', at)
        score += changes
        for candidate in events.get(at, ()):
            score += engine.accept_a_blink(candidate, at)

    if not score:
        raise ValueError('no fresh calibrated EEG candidates in the replay interval')
    off_at = REPLAY_PREROLL + duration + 2*DRIFT_HALF_SECONDS
    score += engine.finish_drift(off_at)
    score += engine.release_drift_voice(off_at, stopping=True)
    score.extend([[off_at, ['n_set', engine.node('A'), 'gate', 0]], [off_at+24, ['c_set', 0, 0]]])
    return sorted(score, key=lambda row: row[0]), scheduler.decisions, engine.blinks


def drift_replay(args, config):
    from .association_check import digest, load_processing, recompute_recording, replay_segments
    from .duet_acquisition import replay_energy

    if args.parts == 'B' or 'drift' not in config:
        raise ValueError('raw blink replay requires participant A and an A drift configuration')
    source, features, markers, statuses = recompute_recording(
        args.session, ['blink', 'jaw'], load_processing(args.association_config))
    source_end = float(source.relative[-1])
    quiet = [m for m in markers if m['check'] == 'blink' and m['phase'] == 'calibration_baseline']
    spans = [(left['sample_t'], right['sample_t']) for left, right in zip(quiet, quiet[1:])
             if left['action'] == 'start' and right['action'] == 'end'
             and 0 <= left['sample_t'] < right['sample_t'] <= source_end]
    start = spans[0][1] if args.start is None and spans else args.start
    spans = [span for span in spans if start is not None and span[1] <= start]
    if start is None or not math.isfinite(start) or not spans or start >= source_end:
        raise ValueError('choose a replay start after a marked quiet blink calibration and within the recording')
    end = min(source_end, start+(7.5 if args.duration is None else args.duration))
    segments = replay_segments(features, markers, ['blink'], statuses, source_end)
    if not segments:
        raise ValueError('recording requires calibrated CH7 and blink validation samples')
    frames, baselines = replay_energy(source, *spans[-1], end)
    max_age = source.metadata['config']['session']['max_age_seconds']
    jaw = sorted((row for row in features.rows if row['input'] == 'jaw'), key=lambda row: row['t'])
    candidates = [dict(event, raw_t=event['t'], raw_onset_t=event['onset_t'],
                       t=REPLAY_PREROLL + (event['t']-start), onset_t=REPLAY_PREROLL + (event['onset_t']-start))
                  for event in features.events if start <= event['t'] < end
                  and any(segment['start'] <= event['t'] < segment['end'] for segment in segments)]
    seed = 8
    score, selections, blinks = drift_score(config, frames, jaw, candidates, start, end, max_age, seed=seed)
    trace = dict(source='participant A raw EEG/EOG replay', stage='performance',
                 records_sha256=digest(args.session/'records.jsonl'), session=str(args.session),
                 config=config, parts='A', seed=seed, raw_start=start, raw_duration=end-start,
                 score_start=REPLAY_PREROLL, quiet_baseline_seconds=spans[-1], energy_baselines=baselines,
                 eeg_frames=frames, jaw_status=statuses['jaw'],
                 jaw_source='calibrated CH8' if any(row['valid'] and start-max_age <= row['t'] < end for row in jaw)
                 else 'default minimum rate; no calibrated CH8 in this clip',
                 blink_candidates=blinks, selections=selections, score=score)
    if args.render_performance:
        trace['score_before'], _, _ = drift_score(config, frames, jaw, (), start, end, max_age, seed=seed)
    return trace


def sc_setup():
    """One SynthDef factory/preset for real time and offline rendering."""
    return r'''
thisProcess.interpreter.executeFile(root +/+ "sound/performance_winter.scd");
[\A, \B].do { |role|
    definition = ~winterField.value(("performanceField" ++ role).asSymbol, role);
    definition.writeDefFile(defDirectory);
};
~winterDrift.value.writeDefFile(defDirectory);
'''


def speed_score(config, rows, parts='duet', duration=24, fixed_jaw=None):
    scheduler = PerformanceScheduler(config)
    roles = ('A', 'B') if parts == 'duet' else (parts,)
    score = [row for row in diagnostic_score(config) if row[0] <= .02 and row[1][2 if row[1][0] == 's_new' else 1] in
             [scheduler.engine.node(role) for role in roles]]
    index = 0
    latest = None
    trace = []
    for step in range(round(duration*100)):
        at = round(step/100, 5)
        while index < len(rows) and rows[index]['t'] <= at+1e-9:
            latest = rows[index]
            index += 1
        if latest is None:
            continue
        jaw = latest['amount'] if latest['valid'] and at-latest['t'] <= .5 else None
        for role in roles:
            scheduler.update(role, latest.get('energy', [0.0]*6), latest.get('eeg_valid', [True]*6),
                             fixed_jaw if fixed_jaw is not None else jaw)
        score += [[at+.04, message] for _, message in scheduler.advance(at)]
        if step % 10 == 0:
            trace.append(dict(t=at, jaw=jaw, speed={role: scheduler.engine.states[role].speed for role in roles}))
    for role in roles:
        score.append([duration+.1, ['n_set', scheduler.engine.node(role), 'gate', 0]])
    score.append([duration+24, ['c_set', 0, 0]])
    return sorted(score, key=lambda row: row[0]), scheduler.decisions, trace


def speed_replay(args, config):
    if args.mode == 'manual':
        duration = 24.0
        rows = [dict(t=step/20, amount=float(8 <= step/20 < 16), valid=True)
                for step in range(480)]
        source = 'synthetic jaw 0 -> 1 -> 0; equal fixed EEG energy; no human data'
    else:
        from .association_check import load_processing, recompute_recording
        processing = load_processing(args.association_config)
        raw, processor, _, statuses = recompute_recording(args.session, ['jaw'], processing)
        valid = [row for row in processor.rows if row['input'] == 'jaw' and row['valid']]
        if not valid:
            raise ValueError('recording has no valid personal jaw calibration: '+str(statuses['jaw']))
        start = valid[0]['t'] if args.start is None else args.start
        duration = min(args.duration or 24, float(raw.relative[-1])-start)
        if start < valid[0]['t'] or duration <= 0:
            raise ValueError('choose a segment after valid jaw calibration')
        rows = [dict(row, t=row['t']-start) for row in processor.rows
                if row['input'] == 'jaw' and start-.5 <= row['t'] < start+duration]
        source = dict(recording=str(args.session), raw_start=start, status=statuses['jaw'],
                      eeg='equal fixed energies to isolate jaw speed; not recorded EEG competition')
    score, decisions, controls = speed_score(config, rows, args.parts, duration)
    before, _, _ = speed_score(config, rows, args.parts, duration, fixed_jaw=0.0)
    return dict(source=source, config=config, parts=args.parts, seed=8, score=score,
                score_before=before, selections=decisions, jaw_controls=controls, duration=duration+24)


def run_live_speed(args, config):
    from pythonosc.udp_client import SimpleUDPClient
    from .association_check import load_processing, phase_plan
    from .association_features import BodyProcessor
    from .duet_acquisition import connect_inputs, ROLES, _json_samples
    from .mapping_audition import find_sclang, receiver_port_candidates, keypress, _terminate_receiver
    from .session_recorder import SessionRecorder
    if not args.confirm_live_hardware:
        raise ValueError('live jaw speed requires --confirm-live-hardware')
    roles = ('A', 'B') if args.parts == 'duet' else (args.parts,)
    bindings = {role: dict(stream_name=getattr(args, 'stream_name_'+role.lower()),
                           source_id=getattr(args, 'source_id_'+role.lower())) for role in roles}
    if any(not any(selector.values()) for selector in bindings.values()):
        raise ValueError('each selected role needs --stream-name-a/b or --source-id-a/b')
    processing = load_processing(args.association_config)
    output = Path(args.performance_output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    _, port = next(receiver_port_candidates())
    setup = sc_setup()
    script = output/'live.scd'
    header = '(\nvar root, library, config, preset, definition, score, options, defDirectory;\n'
    header += 'root = '+sc_atom(str(ROOT))+'; defDirectory = '+sc_atom(str(output))+';\n'+setup
    body = '''
s = Server(\\performance, NetAddr("127.0.0.1", PORT));
s.options.numInputBusChannels=0; s.options.numOutputBusChannels=2;
s.options.memSize=262144; s.options.numWireBufs=1024;
s.waitForBoot({ s.sendMsg(\\d_loadDir, DEF); s.sync; "SPEED_READY".postln; }, 20, { 1.exit });
)'''.replace('PORT', str(port)).replace('DEF', sc_atom(str(output)))
    script.write_text(header+body, encoding='utf-8')
    connections = {}
    process = None
    log = (output/'live.log').open('w', encoding='utf-8')
    client = SimpleUDPClient('127.0.0.1', port)
    try:
        connections = connect_inputs(bindings)
        print('Jaw speed check: equal fixed EEG probabilities; independent CH8 calibration per role.', flush=True)
        process = subprocess.Popen([find_sclang(), '-D', str(script)], cwd=ROOT, stdout=log,
                                   stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        deadline = time.monotonic()+30
        while 'SPEED_READY' not in (output/'live.log').read_text(encoding='utf-8', errors='replace'):
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError('audio server failed; see live.log')
            time.sleep(.05)
        scheduler = PerformanceScheduler(config)
        bodies = {role: BodyProcessor('jaw', processing['association']['jaw'],
                  connection['metadata']['nominal_srate'], processing['analysis']['rail_limit_uv']*.98)
                  for role, connection in connections.items()}
        plans = phase_plan('jaw', processing)
        boundaries = []
        elapsed = 0.0
        for phase, length in plans:
            boundaries.append((elapsed, phase))
            elapsed += length
        origin = time.monotonic()
        phases = {}
        sample_counts = {role: 0 for role in roles}
        decision_count = 0
        last_sample = {}
        with SessionRecorder(output/('raw_'+str(time.time_ns())), session_id='jaw-speed', config=processing,
                code_version='working-tree', source=dict(mode='live', real_eeg=True, bindings=bindings), seed=8,
                monotonic_origin=origin, wall_origin=time.time(), allow_live_recording=True) as recorder:
            for at, message in diagnostic_score(config):
                if at <= .02 and message[2 if message[0] == 's_new' else 1] in [scheduler.engine.node(role) for role in roles]:
                    if message[0] == 's_new':
                        message = message + ['transportAlive', 0]
                    client.send_message('/'+message[0], message[1:])
            while True:
                now = time.monotonic()
                at = now-origin
                if keypress() == 'q' or at >= (args.duration or elapsed):
                    break
                for role, connection in connections.items():
                    phase = next(phase for begin, phase in reversed(boundaries) if at >= begin)
                    body = bodies[role]
                    if phases.get(role) != phase:
                        print(f'{role}: {phase} (relax=放松, bite=轻咬); Q退出', flush=True)
                        phases[role] = phase
                        recorder.write('association_marker', now, dict(check='jaw', phase=phase,
                            action='start', participant_id=role, sample_t=at, sample_index=sample_counts[role]))
                        if phase.startswith(('validation', 'transfer')):
                            body.freeze()
                            print(f'{role}: calibration bounds={body.bounds}; {body.calibration_reason or "accepted"}', flush=True)
                    samples, stamps = connection['inlet'].pull_chunk(timeout=0, max_samples=256)
                    if len(stamps):
                        sample_counts[role] += len(stamps)
                        recorder.raw(at=time.monotonic(), sampled_at=list(stamps), samples=_json_samples(samples),
                                     sample_rate=body.rate, channels=ROLES, units=['uV']*8,
                                     mode='live', participant_id=role)
                    for sample, stamp in zip(samples, stamps):
                        mapped = stamp+connection['clock_offset']-origin
                        if role in last_sample and mapped-last_sample[role] > .2:
                            body.reset()
                        last_sample[role] = mapped
                        body.add_sample(sample[7], mapped, phase)
                    latest = body.rows[-1] if body.rows else None
                    if latest and latest['valid'] and 0 <= at-latest['t'] <= .5:
                        scheduler.update(role, [0.0]*6, [True]*6, latest['amount'])
                        client.send_message('/n_set', [scheduler.engine.node(role), 'transportAlive', 1])
                messages = scheduler.advance(at)
                for decision in scheduler.decisions[decision_count:]:
                    recorder.write('group_selection', time.monotonic(), decision)
                decision_count = len(scheduler.decisions)
                for _, message in messages:
                    client.send_message('/'+message[0], message[1:])
                if messages:
                    recorder.write('speed_control', time.monotonic(), dict(jaw=scheduler.jaw,
                        speed={role: scheduler.engine.states[role].speed for role in roles}))
                time.sleep(.01)
    finally:
        client.send_message('/quit', [])
        if process is not None:
            _terminate_receiver(process)
        for connection in connections.values():
            del connection['inlet']
        client.close()
        log.close()


def run_performance(args):
    from .mapping_audition import find_sclang, receiver_port_candidates
    c = load_performance_config(args.performance_config)
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        raise ValueError('duration must be finite and positive')
    if args.mode == 'live':
        args.performance_output = args.performance_output or ROOT/'reports/sdd_v1/f3_selection/jaw_speed'
        return run_live_speed(args, c)
    if args.alpha_association:
        from .alpha_association import association_replay
        from .music_mapping import load_config
        jobs, details = association_replay(args.session, c, args.start, args.duration,
            legacy_config=load_config(args.config) if args.compare_alpha else None)
        inputs = dict(details, config=c, parts='A', scores=jobs)
        default_output = ROOT/'reports/sdd_v1/f4_acceptance'
    else:
        if args.association_check == 'jaw':
            inputs = speed_replay(args, c)
            default_output = ROOT/'reports/sdd_v1/f3_selection/jaw_speed'
        elif args.mode == 'replay' and args.session.is_dir():
            inputs = drift_replay(args, c)
            default_output = ROOT/'reports/dev/f5_f3_replay'
        elif args.mode == 'replay':
            if args.start is not None or args.duration is not None:
                raise ValueError('selection fixtures use a fixed timeline; use a recorded raw directory to select an interval')
            inputs = selection_replay(c, args.parts, json.loads(args.session.read_text(encoding='utf-8-sig')))
            default_output = ROOT/'reports/sdd_v1/f3_selection'
        else:
            inputs = dict(source='fixed synthetic music controls; no EEG', config=c,
                          parts=args.parts, score=diagnostic_score(c, args.parts))
            default_output = ROOT/'reports/sdd_v1/f1_acceptance'
        jobs = {'after': inputs['score']}
        if args.render_performance and 'score_before' in inputs:
            jobs = dict(before=inputs['score_before'], **jobs)
    output = Path(args.performance_output or default_output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output/'input.json').write_text(json.dumps(inputs, indent=2, allow_nan=False), encoding='utf-8')
    manifest = {}
    for name, score in jobs.items():
        end = score[-1][0]
        wav = output/(name+'.wav')
        header = '(\nvar root, definition, score, options, defDirectory;\n'
        header += 'root = '+sc_atom(str(ROOT))+';\ndefDirectory = '+sc_atom(str(output))+';\n'+sc_setup()
        # Write a new voice and its initial voicing in the same OSC bundle.
        bundles = [[at, *(message for _, message in rows)]
                   for at, rows in groupby(score, key=lambda row: row[0])]
        header += '\nscore = '+sc_atom(bundles)+';\n'
        if args.render_performance:
            body = r'''
options = ServerOptions.new;
options.numOutputBusChannels = 2; options.numInputBusChannels = 0;
options.memSize = 262144; options.numWireBufs = 1024;
Score([[0.0, [\d_loadDir, DEF_PATH]]] ++ score).recordNRT(
    oscFilePath: OUTPUT_PATH++".osc", outputFilePath: OUTPUT_PATH,
    sampleRate: 48000, headerFormat: "WAV", sampleFormat: "int24",
    options: options, duration: SCORE_END,
    action: { "PERFORMANCE_COMPLETE".postln; 0.exit });
)
'''.replace('OUTPUT_PATH', sc_atom(str(wav))).replace('DEF_PATH', sc_atom(str(output))).replace('SCORE_END', str(end))
        else:
            _, server_port = next(receiver_port_candidates())
            body = r'''
s = Server(\performance, NetAddr("127.0.0.1", SERVERPORT));
s.options.numInputBusChannels = 0; s.options.numOutputBusChannels = 2;
s.options.memSize = 262144; s.options.numWireBufs = 1024; s.options.sampleRate = 48000;
s.waitForBoot({ Routine({
    var scoreStart;
    s.sendMsg(\d_loadDir, DEF_PATH); s.sync;
    ['/n_go', '/n_end'].do { |address|
        OSCFunc({ |msg|
            if(msg[1] >= 2000) { "DRIFT_NODE % % %".format(address, msg[1], Main.elapsedTime-scoreStart).postln };
        }, address, s.addr);
    };
    scoreStart = Main.elapsedTime + s.latency;
    Score(score).play(s, SystemClock);
    SCORE_END.wait; s.quit; 1.wait; "PERFORMANCE_COMPLETE".postln; 0.exit;
}).play(SystemClock) }, 20, { 1.exit });
)
'''.replace('SERVERPORT', str(server_port)).replace('DEF_PATH', sc_atom(str(output))).replace('SCORE_END', str(end+1))
        script = output/(name+'.scd')
        script.write_text(header+body, encoding='utf-8')
        with (output/(name+'.log')).open('w', encoding='utf-8') as log:
            result = subprocess.run([find_sclang(), '-D', str(script)], cwd=ROOT,
                stdout=log, stderr=subprocess.STDOUT, timeout=max(120, end+40),
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        log_text = (output/(name+'.log')).read_text(encoding='utf-8', errors='replace')
        if result.returncode or any(v in log_text for v in ('ERROR:', 'FAILURE IN SERVER')) or 'PERFORMANCE_COMPLETE' not in log_text:
            raise RuntimeError('performance failed; inspect '+str(output/(name+'.log')))
        manifest[name] = dict(winter_sha256=hashlib.sha256((ROOT/'sound/performance_winter.scd').read_bytes()).hexdigest(),
            score_sha256=hashlib.sha256(json.dumps(score).encode()).hexdigest(),
            human_listening='pending')
        if args.render_performance:
            expect_signal = name == 'before' or 'selections' not in inputs or any(
                row['selected_channel'] is not None and inputs['parts'] in ('duet', row['participant_id'])
                for row in inputs['selections'])
            manifest[name].update(check_audio(wav, expect_signal=expect_signal))
    (output/'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print('PERFORMANCE_COMPLETE '+str(output))


def check_audio(path, *, expect_signal=True):
    import numpy as np
    from scipy.io import wavfile
    rate, audio = wavfile.read(path)
    audio = audio.astype(float)/(2**31)
    peak = float(abs(audio).max())
    tail = float(abs(audio[-int(rate*.3):]).max())
    rms = float(np.sqrt(np.mean(audio[int(rate):int(24*rate)]**2)))
    wrong_level = rms < 1e-5 if expect_signal else peak > 1e-4
    if not np.isfinite(audio).all() or peak >= .85 or wrong_level or tail > 1e-4:
        raise RuntimeError(f'audio check failed: peak={peak}, rms={rms}, tail={tail}')
    return dict(sample_rate=rate, channels=audio.shape[1], peak=peak,
                rms_dbfs=20*math.log10(rms) if rms else None, tail_peak=tail, finite=True)
