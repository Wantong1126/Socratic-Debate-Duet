"""Duet music commands shared by realtime playback and NRT rendering."""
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
from .winter_motives import MorphingArp, MotiveTransport, validate_score

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SELECTION_BETA = 2.0
MUSIC_END = 24.1
RENDER_END = 48.0
DRIFT_STEP_SECONDS = .125
DRIFT_SECONDS = 4*DRIFT_STEP_SECONDS
B_NOTE_HOLD_SECONDS = 1.6
B_ENVELOPE_DEFAULTS = dict(attack_limit_seconds=.35, release_limit_seconds=2.2, release_ratio=2.5)
BLINK_DEFAULTS = dict(a_attack_seconds=.02, b_duration_seconds=.12, b_crossfade_seconds=.02)
ROLE_PATCH_CONTROLS = {
    'slot_gain': ('chordSlotGain', 0., 1.),
    'eq_rq': ('chordEqRq', .1, 3.),
    'eq_db': ('chordEqDb', -12., 0.),
    'delay_highpass_hz': ('delayHighpassHz', 40., 1000.),
    'reverb_highpass_hz': ('reverbHighpassHz', 40., 1000.),
    'alpha_brightness_range': ('alphaBrightnessRange', 1., 3.),
    'note_evenness': ('noteEvenness', 0., 1.),
    'pipe_mix': ('pipeMix', 0., 1.),
    'pipe_air': ('pipeAir', 0., 1.),
    'bowed_level_compensation': ('bowedLevelComp', 0., 1.),
    'echo_stability': ('echoStability', 0., 1.),
}


def lower_chord_tone(note, chord):
    """Closest strictly lower pitch from the pitch classes of this chord."""
    return note - min((note-tone) % 12 or 12 for tone in chord)


def drift_route(chord):
    original = list(chord)

    def below(notes):
        bass = lower_chord_tone(min(notes), original)
        voicing = []
        for pitch in sorted(bass + (note-bass) % 12 for note in original):
            while pitch in voicing:
                pitch += 12
            voicing.append(pitch)
        return sorted(voicing)

    first = below(original)
    return [original, first, below(first), first, original]


def speed_bounds(config, role):
    arp = config.get('motive_arp', {})
    if role == 'B' and arp.get('version') == 2:
        if 'jaw_bpm' in arp:
            low, high = arp['jaw_bpm']
            return low/60, high/60
        rate = arp['bpm']/60
        return rate*arp['jaw_floor_ratio'], rate  # saved Winter profiles
    if role == 'B':
        return config['speed'].get('B', (1.25, 5.))  # archived notes per second
    return config['speed'][role]


def load_performance_config(path=ROOT/'config/performance.json'):
    path = Path(path)
    c = json.loads(path.read_text(encoding='utf-8'))
    sound_file = c.pop('winter_sound', None)
    if sound_file:
        # Store the resolved values in the take so later edits cannot change a normal replay.
        c = {**json.loads((path.parent/sound_file).read_text(encoding='utf-8')), **c}
    if 'motive_arp' in c:
        arp = c['motive_arp']
        if arp.get('version', 1) not in (1, 2):
            raise ValueError('unknown Winter arp version')
        if arp.get('version') == 2:
            if 'jaw_bpm' in arp:
                bpm = arp['jaw_bpm']
                if (not isinstance(bpm, list) or len(bpm) != 2
                        or not all(isinstance(value, Real) for value in bpm)
                        or not 30 <= bpm[0] < bpm[1] <= 180):
                    raise ValueError('B jaw tempo requires increasing endpoints between 30 and 180 BPM')
            elif not 0 < arp['jaw_floor_ratio'] <= 1:
                raise ValueError('invalid relaxed tempo')
            if not 0 < arp['min_gap_beats'] <= 1:
                raise ValueError('invalid minimum attack spacing')
            patterns = arp['patterns']
            if [p['channel'] for p in patterns] != ['F3', 'F4', 'C3', 'C4', 'P3', 'P4']:
                raise ValueError('Winter needs six patterns in EEG channel order')
            for p in patterns:
                low, high = p['register']
                if (not 0 <= low <= high <= 127 or not p['step_beats']
                        or any(not 0 < step <= 16 for step in p['step_beats'])
                        or not 0 < p['density'] <= 1 or not 0 < p['hold'] <= 1):
                    raise ValueError(f"invalid register, rhythm or articulation for {p['channel']}")
        if (not 30 <= arp['bpm'] <= 180 or not 1 <= arp['morph_seconds'] <= 120
                or type(arp['seed']) is not int):
            raise ValueError('arp needs 30..180 BPM, a 1..120 second morph and an integer seed')
        if arp.get('phrase_selection', 'morph') not in ('morph', 'highest_at_bar'):
            raise ValueError('unknown B phrase selection')
        c['groups_B'] = c['groups_A']
    elif 'motive_score' in c:
        score = c['motive_score']
        if isinstance(score, str):
            score = json.loads((Path(path).parent/score).read_text(encoding='utf-8'))
        validate_score(score, c['groups_A'])
        c['motive_score'] = score  # Record the full score for deterministic replay.
        c['groups_B'] = [row['notes'] for row in score['regions']]
    # F1 and F4 configurations written before F3 are still usable.
    c.setdefault('selection_beta', DEFAULT_SELECTION_BETA)
    if c.get('alpha_brightness_mode', 'two_state_preview') not in ('continuous', 'two_state_preview'):
        raise ValueError('unknown duet alpha brightness mode')
    if c['roles']['B'].get('timbre', 'winter') not in ('woodwind', 'winter', 'bowed_vibraphone'):
        raise ValueError('unknown B timbre')
    c.setdefault('speed', {'A': [.125, .5], 'B': [1.25, 5.], 'smoothing_seconds': .25})
    if c.get('chord_update', 'immediate') not in ('immediate', 'b_bar'):
        raise ValueError('unknown chord update boundary')
    if c.get('a_blink_voicing', 'fold') not in ('fold', 'bass_only'):
        raise ValueError('unknown A blink voicing')
    if type(c.get('b_body_controls_during_a_hold', False)) is not bool:
        raise ValueError('B body controls during A hold must be a boolean')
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
            if any(type(n) is not int
                   or not c['frequency_range_hz'][0] <= hz(n) <= c['frequency_range_hz'][1]
                   for n in notes):
                raise ValueError('notes must be integer MIDI pitches within frequency range')
    for name in ('brightness_normal', 'brightness_bright'):
        if len(c[name]) != 4 or any(not math.isfinite(v) or not 0 <= v <= 1 for v in c[name]):
            raise ValueError('four finite spectral weights required')
    if not 0 <= c.get('preview_harmonic_tilt', 0) <= 2:
        raise ValueError('preview harmonic tilt must be within 0..2')
    for role, bounds in c.get('eog_calibration', {}).items():
        if role not in ('A', 'B') or set(bounds) != {'enter_mad', 'exit_mad'}:
            raise ValueError('EOG settings require a duet role and enter_mad/exit_mad')
        if not 0 <= bounds['exit_mad'] < bounds['enter_mad'] < math.inf:
            raise ValueError('EOG entry multiplier must be finite and exceed the exit multiplier')
    current = c.get('motive_arp', {}).get('version') == 2
    times = ['chord_crossfade_seconds']
    if not current:
        times += ['note_interval_seconds', 'note_crossfade_seconds']
        envelope = c['note_envelope'] = {**B_ENVELOPE_DEFAULTS, **c.get('note_envelope', {})}
        for name, limit in B_ENVELOPE_DEFAULTS.items():
            if not 0 < envelope[name] <= limit:
                raise ValueError(f'B {name} must be positive and at most {limit}')
    for name in times:
        if not math.isfinite(c[name]) or c[name] <= 0:
            raise ValueError('music times must be finite and positive')
    if not math.isfinite(c['resonance_q']) or not .7 <= c['resonance_q'] <= 2:
        raise ValueError('resonance Q must stay within 0.7..2')
    for role in ('A', 'B'):
        low, high = speed_bounds(c, role)
        if not all(math.isfinite(value) for value in (low, high)) or not 0 < low <= high <= (0.5 if role == 'A' else 5):
            raise ValueError('speed rates exceed the voice lifetime budget')
        if not 500 <= c['roles'][role]['cutoff_hz'] <= 7500:
            raise ValueError('cutoff must stay within 500..7500 Hz')
        trim = c['roles'][role].get('output_trim', c['output_trim'])
        if not math.isfinite(trim) or trim < 0:
            raise ValueError('role output trim must be finite and nonnegative')
        delay_mix = c['roles'][role].get('delay_mix', 1)
        if not math.isfinite(delay_mix) or not 0 <= delay_mix <= 1:
            raise ValueError('role delay mix must be within 0..1')
        role_q = c['roles'][role].get('resonance_q', c['resonance_q'])
        if not math.isfinite(role_q) or not .7 <= role_q <= 2:
            raise ValueError('role resonance Q must stay within 0.7..2')
        for key, (_, low, high) in ROLE_PATCH_CONTROLS.items():
            if key in c['roles'][role]:
                value = c['roles'][role][key]
                if not isinstance(value, Real) or isinstance(value, bool) or not math.isfinite(value) or not low <= value <= high:
                    raise ValueError(f'role {key} must be within {low}..{high}')
        if type(c['roles'][role].get('normalize_chord', False)) is not bool:
            raise ValueError('normalize_chord must be a boolean')
    if 'role_peak_limit' in c and not 0 < c['role_peak_limit'] <= .5:
        raise ValueError('role peak limit must leave room for both parts')
    if type(c['roles']['B'].get('release_on_next_note', False)) is not bool:
        raise ValueError('release_on_next_note must be a boolean')
    if not 0 < c['roles']['A']['attack_seconds'] <= 4 or not 0 < c['roles']['A']['release_seconds'] <= 6:
        raise ValueError('A envelope exceeds the six-chord pool budget')
    if not math.isfinite(c['speed']['smoothing_seconds']) or c['speed']['smoothing_seconds'] <= 0:
        raise ValueError('speed smoothing must be positive')
    blink = c['blink'] = {**BLINK_DEFAULTS, **c.get('blink', {})}
    if 'b_return_seconds' in blink and not 0 < blink['b_return_seconds'] <= .2:
        raise ValueError('B needs a short audible return before the melody resumes')
    if not (0 < blink['a_attack_seconds'] <= DRIFT_STEP_SECONDS/2
            and 0 < blink['b_crossfade_seconds'] < blink['b_duration_seconds']/2 <= .1):
        raise ValueError('blink envelopes must fit their gesture times')
    minimum_note_age = blink.get('b_minimum_note_age_seconds', 0)
    max_age = .2 if current else 1/speed_bounds(c, 'B')[1]-blink['b_duration_seconds']
    if not 0 <= minimum_note_age <= max_age+1e-9:
        raise ValueError('B note onset and tremble must fit its fastest note interval')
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
    brightness: str | float = 'normal'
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

    def suspend(self):
        self.at = None
        self.phase = 0.0

    def tick(self, at, target, *, pulse=True):
        if not math.isfinite(at) or (self.at is not None and at < self.at):
            raise ValueError('clock must be finite and monotonic')
        if not math.isfinite(target) or target <= 0:
            raise ValueError('rate must be finite and positive')
        if self.at is None:
            self.at, self.rate = at, target
            return pulse
        elapsed = at-self.at
        self.at = at
        decay = math.exp(-elapsed/self.smoothing)
        if pulse:
            self.phase += target*elapsed + (self.rate-target)*self.smoothing*(1-decay)
        self.rate = target + (self.rate-target)*decay
        if not pulse:
            return False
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
        self.bounds = {role: speed_bounds(config, role) for role in ('A', 'B')}
        self.clocks = {role: RateClock(low, config['speed']['smoothing_seconds'])
                       for role, (low, _) in self.bounds.items()}
        self.jaw = {'A': 0.0, 'B': 0.0}
        self.inputs = {}
        self.probability_at = {'A': -math.inf, 'B': -math.inf}
        self.group_at = None
        self.decisions = []
        self.last_time = -math.inf
        self.formal = False
        self.mode = {'A': 'waiting', 'B': 'waiting'}
        self.eog_valid = {'A': False, 'B': False}
        self.b_muted = True

    def start(self, at):
        """Enter formal performance with uninitialized, silent voices."""
        self.formal = True
        self.engine.set_performance(True, at)
        if self.engine.motives:
            self.engine.motives.at = at
        messages = []
        for role in ('A', 'B'):
            messages.append(self.engine.start_voice(role, at, silent_start=True))
            if not self.engine.continuous_alpha:
                messages += self.engine.set_brightness(role, 'normal', at)
        return messages

    def update(self, role, energy, valid, jaw=None, *, eog_valid=True):
        self.engine.node(role)
        energy_probabilities(energy, valid, self.engine.config['selection_beta'])
        if jaw is not None:
            if not math.isfinite(jaw) or not 0 <= jaw <= 1:
                raise ValueError('jaw must be calibrated into 0..1, or None for invalid input')
        self.inputs[role] = (list(energy), list(valid), jaw, eog_valid)

    def accept_blink(self, role, candidate, at):
        reason = None
        if self.formal and not self.body_controls_active(role):
            reason = 'performance_' + self.mode[role]
        elif self.formal and not self.eog_valid[role]:
            reason = 'invalid_eog'
        return self.engine.accept_blink(role, candidate, at, blocked_reason=reason)

    def body_controls_active(self, role):
        mode = self.mode[role]
        return mode == 'normal' or (role == 'B' and mode == 'hold'
                                    and self.engine.config.get('b_body_controls_during_a_hold', False))

    def _apply_modes(self, at):
        has_eeg = {role: role in self.inputs and any(self.inputs[role][1]) for role in self.clocks}
        previous_body_controls = {role: self.body_controls_active(role) for role in self.clocks}
        modes = {'A': 'normal' if has_eeg['A'] else 'hold',
                 'B': ('normal' if has_eeg['A'] else 'hold') if has_eeg['B'] else 'muted'}
        for role, mode in modes.items():
            if mode == 'hold' and self.engine.states[role].group is None:
                modes[role] = 'waiting'
        previous_modes, self.mode = self.mode, modes
        for role, mode in modes.items():
            state = self.engine.states[role]
            eog_valid = role in self.inputs and self.inputs[role][3]
            if eog_valid != self.eog_valid[role]:
                self.engine.blink_since[role] = at
                self.eog_valid[role] = eog_valid
            if previous_modes[role] != mode:
                # A's missing EEG can freeze the harmony without disabling B's CH7/CH8.
                if not (role == 'B' and previous_body_controls[role] and self.body_controls_active(role)):
                    self.engine.blink_since[role] = at
                self.probability_at[role] = -math.inf
                if role == 'A' and mode != 'normal':
                    state.pending_target.clear()
                    self.engine.pending_a_group = None
                if role == 'B' and mode != 'normal':
                    self.group_at = None
        messages = []
        if modes['B'] in ('muted', 'waiting'):
            self.engine.b_note_due = False
            if modes['B'] == 'muted':
                self.engine.last_b_note = None
            # Let an already-triggered neighbor complete its pitch return.
            if not self.b_muted and at >= self.engine.b_tremble_until:
                messages.append([at, ['n_set', self.engine.node('B'), 'sensorMuted', 1]])
                self.b_muted = True
        return messages

    def advance(self, at):
        if not math.isfinite(at) or at < self.last_time:
            raise ValueError('music clock must be finite and monotonic')
        self.last_time = at
        messages = self._apply_modes(at) if self.formal else []
        if self.engine.drift and at > self.engine.drift['handoff_at']:
            messages += self.engine.advance_blinks(at)
        for role, clock in self.clocks.items():
            if role not in self.inputs:
                continue
            state = self.engine.states[role]
            mode = self.mode[role] if self.formal else 'normal'
            if mode in ('muted', 'waiting') or (role == 'A' and mode == 'hold'):
                if role == 'B' and self.engine.motives:
                    transport = self.engine.motives
                    if self.engine.winter_v2:
                        transport.advance(at, transport.rate, allow_attack=False)
                    else:
                        transport.advance(at, transport.rate)
                clock.suspend()
                continue
            energy, valid, jaw, _ = self.inputs[role]
            if (mode == 'normal' and (valid != state.features.get('valid')
                    or at-self.probability_at[role] >= .3-1e-9)):
                state.features['energy'], state.features['valid'] = energy, valid
                self.probability_at[role] = at
            if mode == 'normal' and not any(valid) and state.group is None:
                continue
            low, high = self.bounds[role]
            body_active = not self.formal or self.body_controls_active(role)
            if body_active and jaw is not None:
                self.jaw[role] = jaw
            target = low+(high-low)*self.jaw[role] if body_active else state.speed
            if not body_active:
                clock.rate = target
            elif self.formal and jaw is None and state.group is not None:
                target = clock.rate
            rhythmic_b = role == 'B' and self.engine.winter_v2
            due = clock.tick(at, target, pulse=not rhythmic_b)
            if role == 'A' and self.engine.drift:
                state.pending_target['speed'] = clock.rate
            else:
                state.speed = clock.rate
            select = due if role == 'A' else (self.group_at is None or at >= self.group_at-1e-9)
            if role == 'B' and self.engine.arp and self.engine.motives.exclusive:
                select = self.engine.motives.boundary_due(at, clock.rate)
                # Sample the latest available energy at the musical boundary.
                state.features['energy'], state.features['valid'] = energy, valid
            if select and mode == 'normal':
                selected, decision = self.engine.select_group(role, at=at,
                    energy=state.features['energy'], valid=state.features['valid'])
                messages += selected
                self.decisions.append(decision)
                if role == 'B':
                    self.group_at = at+5 if self.group_at is None or at-self.group_at > .5 else self.group_at+5
            if role == 'B':
                notes = (self.engine.play_motive(at, clock.rate) if rhythmic_b else
                         self.engine.play_b_note(at, due, speed_ratio=clock.rate/low))
                if self.formal and notes and self.b_muted:
                    messages.append([at, ['n_set', self.engine.node('B'), 'sensorMuted', 0]])
                    self.b_muted = False
                messages += notes
        return messages + self.engine.advance_blinks(at)


def voice_definitions(config):
    bowed = config['roles']['B'].get('timbre') == 'bowed_vibraphone'
    if config.get('motive_arp', {}).get('version') == 2:
        return {'A': 'winterGround', 'B': 'winterBowedArp' if bowed else 'winterArp'}
    name = 'performanceFieldB' + ('BowedVibraphone' if bowed else '')
    if 'motive_arp' in config:
        name += 'Arp'
    elif 'motive_score' in config:
        name += 'Regional'
    return {'A': 'performanceFieldA', 'B': name}


class PerformanceEngine:
    """Independent music states. Selection is requested separately from ticking notes."""
    def __init__(self, config, *, selection_seed=None):
        if selection_seed is not None and type(selection_seed) is not int:
            raise ValueError('selection seed must be an integer')
        self.config = config
        self.continuous_alpha = config.get('alpha_brightness_mode') == 'continuous'
        self._selection_rng = {role: random.Random(f'{selection_seed}:{role}')
                               for role in ('A', 'B')} if selection_seed is not None else {}
        self.states = {role: ParticipantState(role, group=None if self._selection_rng else 0,
                                              brightness=.5 if self.continuous_alpha else 'normal')
                       for role in ('A', 'B')}
        self.motives = (MotiveTransport(config['motive_score'], self.states['B'].group)
                        if 'motive_score' in config else None)
        self.arp = config.get('motive_arp')
        self.winter_v2 = bool(self.arp and self.arp.get('version') == 2)
        self.states['B'].speed = self.arp['bpm']/60 if self.winter_v2 else 1/config['note_interval_seconds']
        if self.arp:
            seed = self.arp['seed'] if self.winter_v2 else self.arp['seed'] + (selection_seed or 0)
            self.motives = MorphingArp(self.arp, config['groups_A'], self.states['B'].group,
                                       seed, config['frequency_range_hz'])
        self.pending_a_group = None
        self.phrase_epoch = 0
        self.b_context = None
        self.last_b_chord = None
        self.last_time = -1.0
        self.performance_since = math.inf
        self.blink_since = {'A': -math.inf, 'B': -math.inf}
        self.seen_blinks = set()
        self.blinks = []
        self.drift = None
        self.last_a_chord = None
        self.last_b_note = None
        self.last_b_interval = None
        self.last_b_hold = None
        self.b_glide_origin = None
        self.b_glide_paused = 0.
        self.b_held_until = -math.inf
        self.b_slot = -1
        self.arp_slots = [-1, -1]
        self.silent_starts = set()
        self.b_tremble_until = -math.inf
        self.b_note_due = False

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

    def start_voice(self, role, at, *, alpha_association=False, audible=True, silent_start=False):
        if not self.winter_v2:
            return self._start_archived_voice(role, at, alpha_association, audible, silent_start)
        config = self.config
        patch = config['roles'][role]
        name = voice_definitions(config)[role]
        message = ['s_new', name, self.node(role), 0, 0, 'transportAlive', int(audible),
                   'outputTrim', patch.get('output_trim', config['output_trim']),
                   'cutoffHz', patch['cutoff_hz'], 'resonanceQ', patch.get('resonance_q', config['resonance_q']),
                   'reverbMix', patch['reverb_mix'], 'reverbTime', patch['reverb_seconds']]
        if 'role_peak_limit' in config:
            message += ['rolePeakLimit', config['role_peak_limit']]
        if 'delay_mix' in patch:
            message += ['delayMix', patch['delay_mix']]
        for key, (control, _, _) in ROLE_PATCH_CONTROLS.items():
            if key in patch:
                message += [control, patch[key]]
        if role == 'A':
            message += ['chordAttack', patch['attack_seconds'], 'chordRelease', patch['release_seconds'],
                        'voicingCrossfade', config['chord_crossfade_seconds'], 'liminalMix', 1,
                        'normalizeChord', int(patch.get('normalize_chord', False))]
        else:
            self.b_slot, self.arp_slots = -1, [-1, -1]
            if patch.get('timbre') == 'woodwind':
                message += ['woodwind', 1]
        if self.continuous_alpha:
            message += ['continuousBrightness', 1]
        if 'preview_harmonic_tilt' in config:
            message += ['previewHarmonicTilt', config['preview_harmonic_tilt']]
        if alpha_association:
            message += ['associationBrightness', 1]
        if role == 'A' and (alpha_association or silent_start):
            message += ['voicingBank', self.states[role].bank]
        if silent_start:
            if role == 'A':
                self.silent_starts.add(role)
                message += ['chordEnabled', 0]
            else:
                message += ['sensorMuted', 1]
        return [at, message]

    def _start_archived_voice(self, role, at, alpha_association, audible, silent_start):
        config = self.config
        definition = voice_definitions(config)[role]
        if role == 'B' and self.motives:
            self.b_slot = -1
            self.arp_slots = [-1, -1]
        message = ['s_new', definition, self.node(role), 0, 0,
            'musicEnabled', 1, 'transportAlive', int(audible), 'masterEnergy', config['master_energy'],
            'noteMode', int(role == 'B'), 'attack', 2.0 if role == 'A' else .05]
        envelope = config.get('note_envelope')
        if envelope is None:
            # Archived recordings carry the fixed envelope and original command order.
            message.extend(['noteAttack', config['note_attack_seconds'], 'noteRelease', config['note_release_seconds']])
        message.extend([
            'cutoffHz', config['roles'][role]['cutoff_hz'],
            'resonanceQ', config['roles'][role].get('resonance_q', config['resonance_q']),
            'chordAttack', config['roles']['A']['attack_seconds'],
            'chordRelease', config['roles']['A']['release_seconds'],
            'voicingCrossfade', config['chord_crossfade_seconds'] if role == 'A' else config['note_crossfade_seconds'],
            'outputTrim', config['roles'][role].get('output_trim', config['output_trim']),
            'reverbMix', config['roles'][role]['reverb_mix'],
            'reverbTime', config['roles'][role]['reverb_seconds']])
        if 'delay_mix' in config['roles'][role]:
            message.extend(['delayMix', config['roles'][role]['delay_mix']])
        for key, (control, _, _) in ROLE_PATCH_CONTROLS.items():
            if key in config['roles'][role]:
                message.extend([control, config['roles'][role][key]])
        if 'normalize_chord' in config['roles'][role]:
            message.extend(['normalizeChord', int(config['roles'][role]['normalize_chord'])])
        if envelope is not None:
            message.extend(['liminalMix', 1])
            if role == 'B':
                message.extend(['noteAttack', envelope['attack_limit_seconds'],
                                'noteRelease', envelope['release_limit_seconds'],
                                'noteReleaseRatio', envelope['release_ratio'],
                                'trembleDuration', config['blink']['b_duration_seconds']])
        if 'role_peak_limit' in config:
            message.extend(['rolePeakLimit', config['role_peak_limit']])
        if role == 'B' and config['roles']['B'].get('release_on_next_note'):
            message.extend(['releaseOnNextNote', 1])
        if role == 'B' and config['roles']['B'].get('timbre') == 'woodwind':
            message.extend(['woodwind', 1])
        if self.continuous_alpha:
            message.extend(['continuousBrightness', 1])
        if alpha_association:
            message.extend(['voicingBank', self.states[role].bank, 'associationBrightness', 1])
        if (alpha_association or self.continuous_alpha) and 'preview_harmonic_tilt' in config:
            message.extend(['previewHarmonicTilt', config['preview_harmonic_tilt']])
        if silent_start:
            self.silent_starts.add(role)
            message.extend(['chordEnabled', 0, 'voicingBank', self.states[role].bank,
                            'sensorMuted', int(role == 'B')])
        return [at, message]

    def emit_voicing(self, role, at):
        if role == 'B' and self.motives:
            return self.play_b_note(at, True)
        state = self.states[role]
        notes = self.voicing(role)
        if not notes:
            return []
        if role == 'B':
            self.last_b_note = (at, notes[0], state.group)
            self.last_b_interval = 1/state.speed
        else:
            self.last_a_chord = (state.group, tuple(notes))
        return self.write_voicing(role, notes, at)

    def write_voicing(self, role, notes, at, *, drift_focus=None, drift_lowest=False):
        state, node = self.states[role], self.node(role)
        state.bank = 1-state.bank
        suffix = 'A' if state.bank == 0 else 'B'
        step = []
        if drift_focus is not None:
            step = ['driftStep', 1, 'driftAttack', self.config['blink']['a_attack_seconds'],
                    'driftFocus', int(drift_focus)]
            if drift_lowest and (self.winter_v2 or 'note_envelope' in self.config):
                step += ['driftLowest', 1]
        if role == 'B' and 'note_envelope' in self.config:
            step += ['noteInterval', self.last_b_interval]
        if self.winter_v2 and role == 'A':
            step += ['chordTrigger', 1]
        if role == 'A' and role in self.silent_starts:
            step += ['chordEnabled', 1]
            self.silent_starts.remove(role)
        return [[at, ['n_setn', node, 'voiceFrequencies'+suffix, 6,
                      *[hz(n) for n in notes], *([65.41]*(6-len(notes)))]],
                [at, ['n_setn', node, 'voiceWeights'+suffix, 6,
                      *([1.0]*len(notes)), *([0.0]*(6-len(notes)))]],
                [at, ['n_set', node, 'voicingBank', state.bank, *step,
                      'noteTrigger', int(role == 'B')]]]

    def set_group(self, role, group, at, *, commit=False):
        self.node(role)
        if isinstance(group, bool) or not isinstance(group, int) or not 0 <= group < 6:
            raise ValueError('group index must be 0..5')
        state = self.states[role]
        messages = []
        if (role == 'A' and self.config.get('chord_update') == 'b_bar'
                and self.last_a_chord is not None and not commit):
            self.pending_a_group = (at, group)
            return []
        if role == 'A' and self.drift:
            if at <= self.drift['handoff_at']:
                state.pending_target['group'] = group
                return []
            messages += self.advance_blinks(at)
        if state.group == group:
            # A selection was received, but its sustained chord keeps sounding.
            # No bank write means no amplitude or filter-envelope retrigger;
            # brightness updates remain independent of this selection guard.
            return messages
        state.group = group
        state.note_position = 0
        if role == 'B' and self.motives:
            self.motives.request(group, at)
        if role == 'A':
            messages += self.emit_voicing(role, at)
        return messages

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
            if role == 'B' and self.arp and self.motives.exclusive:
                highest = max(energy[i] for i in candidates)
                tied = [i for i in candidates if energy[i] == highest]
                selected = previous if previous in tied else tied[0]
            else:
                selected = self._selection_rng[role].choices(candidates,
                    [probabilities[group] for group in candidates])[0]
            messages = self.set_group(role, selected, at)
        return messages, dict(t=at, participant_id=role, energy=list(energy), valid=list(valid),
            probabilities=probabilities, previous_channel=None if previous is None else previous + 1,
            selected_channel=None if selected is None else selected + 1)

    def set_brightness(self, role, target, at):
        self.node(role)
        if isinstance(target, str):
            if target not in ('normal', 'bright'):
                raise ValueError('unknown brightness endpoint')
            if self.continuous_alpha:
                target = float(target == 'bright')
        elif not self.continuous_alpha or not 0 <= target <= 1:
            raise ValueError('continuous brightness must be within 0..1')
        messages = []
        if role == 'A' and self.drift:
            if at <= self.drift['handoff_at']:
                self.states[role].pending_target['brightness'] = target
                return []
            messages += self.advance_blinks(at)
        self.states[role].brightness = target
        if self.continuous_alpha:
            messages.append([at, ['n_set', self.node(role), 'alphaBrightness', target]])
        else:
            messages += self.spectrum_target(role, self.config['brightness_'+target], at)
        return messages

    def spectrum_target(self, role, weights, at):
        return [[at, ['n_setn', self.node(role), 'musicGroups', 4, *weights]]]

    def set_performance(self, enabled, at):
        if not enabled:
            self.performance_since = math.inf
        elif math.isinf(self.performance_since):
            self.performance_since = at

    def accept_blink(self, role, candidate, at, *, blocked_reason=None):
        """Consume the existing confirmed EOG candidate shape at the music clock."""
        self.node(role)
        messages = self.advance_blinks(at)
        record = dict(candidate, participant_id=role, received_at=at, accepted=False)
        self.blinks.append(record)
        key = (role, candidate['event_id'])
        if key in self.seen_blinks:
            record['reason'] = 'duplicate'
            return messages
        self.seen_blinks.add(key)
        if not candidate['valid']:
            return messages
        onset, confirmed = candidate['onset_t'], candidate['t']
        if min(onset, at) < self.performance_since:
            record['reason'] = 'outside_performance'
        elif blocked_reason:
            record['reason'] = blocked_reason
        elif onset < self.blink_since[role]:
            record['reason'] = 'before_quality_recovery'
        elif not onset <= confirmed <= at <= confirmed+.5:
            record['reason'] = 'stale_or_invalid_time'
        elif ((role == 'A' and self.drift and at < self.drift['returns_at'])
              or (role == 'B' and at < self.b_tremble_until)):
            record['reason'] = 'refractory'
        elif role == 'A':
            messages += self.start_drift(record, at)
        else:
            messages += self.start_tremble(record, at)
        return messages

    def start_drift(self, event, at):
        if self.last_a_chord is None:
            event['reason'] = 'waiting_for_a_chord'
            return []
        group, chord = self.last_a_chord
        route = drift_route(chord)
        if self.config.get('a_blink_voicing') == 'bass_only':
            route = [[min(step), *chord[1:]] for step in route]
        low, high = self.config['frequency_range_hz']
        if any(not low <= hz(note) <= min(high, 1400) for step in route for note in step):
            event['reason'] = 'inversion_outside_range'
            return []
        returns_at = at+DRIFT_SECONDS
        # Let the restored voicing sound before applying a different queued chord.
        handoff_at = returns_at+2*self.config['blink']['a_attack_seconds']
        event.update(accepted=True, reason='', group=group, returns_at=returns_at, handoff_at=handoff_at, steps=[])
        self.drift = event
        self.states['A'].event_state = 'drift'
        messages = []
        for index, notes in enumerate(route):
            step_at = at+index*DRIFT_STEP_SECONDS
            event['steps'].append(dict(at=step_at, midi=notes))
            messages += self.write_voicing('A', notes, step_at, drift_focus=index < len(route)-1,
                                           drift_lowest=index == 2)
        return messages

    def start_tremble(self, event, at):
        if self.last_b_note is None:
            event['reason'] = 'waiting_for_b_note'
            return []
        note_at, pitch, group = self.last_b_note
        hold = B_NOTE_HOLD_SECONDS
        if self.motives and self.last_b_hold is not None:
            hold = self.last_b_hold
        elif 'note_envelope' in self.config:
            hold = min(hold, self.last_b_interval)
        # The first half of a Winter note's sine release is still audible.
        release = (.15, .32, .08, .42, .065, 6.8)[group] if self.winter_v2 else 0.
        gate_end = max(note_at+hold, self.b_held_until)
        if not max(self.performance_since, note_at) <= at < gate_end+.5*release:
            event['reason'] = 'no_current_b_note'
            return []
        duration = self.config['blink']['b_duration_seconds']
        fade = self.config['blink']['b_crossfade_seconds']
        # A blink coinciding with a new note needs an audible home pitch before the dip.
        age = self.config['blink'].get('b_minimum_note_age_seconds', 0.)
        if self.motives:
            age = min(age, hold * 0.5)
        starts_at = max(at, note_at+age)
        if self.winter_v2 and group == 5:
            # P4 can still be gliding. Use the pitch at gesture onset, exactly where the synth pauses its glide.
            elapsed = starts_at-note_at-self.b_glide_paused
            fraction = min(1., max(0., elapsed/max(.08, hold*.82)))
            pitch = self.b_glide_origin + (pitch-self.b_glide_origin)*fraction
        chord = self.last_b_chord or self.config['groups_B'][group]
        neighbor = None if self.arp else max((tone for tone in chord if tone < pitch), default=None)
        if neighbor is None:
            neighbor = lower_chord_tone(pitch, chord)
        low, high = self.config['frequency_range_hz']
        if not low <= hz(neighbor) <= min(high, 1400):
            event['reason'] = 'neighbor_outside_range'
            return []
        returns_at = starts_at+duration
        return_hold = self.config['blink'].get('b_return_seconds', .075) if self.winter_v2 else 0.
        self.b_tremble_until = returns_at+return_hold
        event.update(accepted=True, reason='', group=group, midi=[pitch, neighbor, pitch],
                     returns_at=returns_at, crossfade_seconds=fade)
        if self.winter_v2:
            event['resume_after'] = self.b_tremble_until
            self.b_held_until = max(gate_end, self.b_tremble_until)
            self.b_glide_paused += duration+return_hold
        if age:
            event['starts_at'] = starts_at
        slot = ['trembleSlot', self.b_slot] if self.motives else []
        if self.winter_v2:
            slot += ['trembleReturn', return_hold]
        return [[starts_at, ['n_set', self.node('B'), *slot, 'trembleFrequency', hz(neighbor),
                      'trembleDuration', duration, 'trembleFade', fade, 'trembleTrigger', 1]]]

    def advance_blinks(self, at):
        if self.drift is None or at < self.drift['returns_at']:
            return []
        state = self.states['A']
        state.event_state = 'idle'
        if at < self.drift['handoff_at']:
            return []
        event, self.drift = self.drift, None
        deadline = event['handoff_at']
        targets = dict(state.pending_target)
        state.pending_target.clear()
        event['applied_target'] = dict(targets, at=deadline)
        messages = []
        if 'group' in targets:
            messages += self.set_group('A', targets['group'], deadline)
        if 'brightness' in targets:
            messages += self.set_brightness('A', targets['brightness'], deadline)
        if 'speed' in targets:
            state.speed = targets['speed']
        return messages

    def play_b_note(self, at, due, *, speed_ratio=None):
        state = self.states['B']
        if self.winter_v2:
            return self.play_motive(at, state.speed)
        if self.motives:
            settings = self.arp or self.config['motive_score']
            if speed_ratio is None:
                speed_ratio = state.speed * self.config['note_interval_seconds']
            rate = settings['bpm']/60 * math.sqrt(speed_ratio)
            return self.play_motive(at, rate)
        self.b_note_due |= due
        if not self.b_note_due or at < self.b_tremble_until or state.group is None:
            return []
        self.b_note_due = False
        messages = self.emit_voicing('B', at)
        state.note_position += 1
        return messages

    def play_motive(self, at, rate):
        state = self.states['B']
        messages = []
        if (self.pending_a_group and not self.drift and at >= self.b_tremble_until
                and self.motives.boundary_due(at, rate)):
            requested, group = self.pending_a_group
            self.pending_a_group = None
            messages += self.set_group('A', group, at, commit=True)
        if self.arp:
            self.motives.chord = self.last_a_chord[1] if self.last_a_chord else None
        if self.winter_v2:
            # Keep bar changes and rests on the grid. Skipped attacks never consume a phrase pitch.
            note = self.motives.advance(at, rate, allow_attack=at >= self.b_tremble_until)
        else:
            note = self.motives.advance(at, rate)
        if self.arp and self.motives.exclusive and state.group is not None:
            context = (self.motives.region, self.motives.chord)
            if context != self.b_context and at >= self.b_tremble_until:
                self.b_context = context
                self.phrase_epoch += 1
                self.last_b_note = None
                messages.append([at, ['n_set', self.node('B'), 'phraseEpoch', self.phrase_epoch]])
        if note is None or state.group is None:
            return messages
        if self.arp:
            self.last_b_chord = note['chord']
            self.b_glide_origin = note['origin']
            self.b_glide_paused = 0.
            self.b_held_until = -math.inf
            bank = int(note['region'] == 5)
            self.arp_slots[bank] = (self.arp_slots[bank]+1) % 8
            self.b_slot = bank*8 + self.arp_slots[bank]
        else:
            self.b_slot = (self.b_slot + 1) % 8
        self.last_b_note = at, note['pitch'], note['region']
        self.last_b_interval, self.last_b_hold = note['interval'], note['hold']
        articulation = (['noteRegion', note['region'], 'noteSlot', self.b_slot] if self.arp
                        else ['motiveRegion', note['region']])
        return messages + [[at, ['n_set', self.node('B'), *articulation,
                      'noteFrequency', hz(note['pitch']), 'glideOrigin', hz(note['origin']),
                      'notePan', note['pan'], 'noteStrength', note['strength'],
                      'beatSeconds', 1/rate, 'noteHold', note['hold'], 'noteTrigger', 1]]]

    def advance(self, at):
        if not math.isfinite(at) or at < self.last_time:
            raise ValueError('music clock must be finite and monotonic')
        self.last_time = at
        state = self.states['B']
        if not 0 < state.speed <= 5:
            raise ValueError('B note speed must stay within 0..5 notes/second')
        # No catch-up burst after a host stall.
        messages = self.advance_blinks(at)
        notes = self.play_b_note(at, state.group is not None and at+1e-9 >= state.next_note)
        if notes and not self.motives:
            state.next_note = at+1/state.speed
        return messages + notes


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
        if engine.motives:
            # Match the live 10 ms poll, including swung notes between checkpoints.
            for offset in range(1, 10):
                score += engine.advance(round(t + offset/100, 5))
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


def blink_acceptance(config):
    """Play authored event times through the same selected-group and note engine."""
    cases = {
        'A_drift': (('A',), {4.: 'A', 11.: 'A'}),
        'B_tremble': (('B',), {3.75: 'B', 9.76: 'B'}),
        'AB_blink': (('A', 'B'), {4.: 'A', 6.60: 'B', 9.52: 'B', 11.: 'A'}),
    }
    scores, events = {}, {}
    music_end = 16.24
    for name, (roles, triggers) in cases.items():
        engine = PerformanceEngine(config)
        engine.set_performance(True, .04)
        score = []
        for role in roles:
            score.append(engine.start_voice(role, .04))
            score += engine.set_brightness(role, 'normal', .04)
        if 'A' in roles:
            score += engine.emit_voicing('A', .04)
        if 'B' not in roles:
            engine.states['B'].group = None

        for step in range(4, round(music_end*100)):
            at = step/100
            if at == 8:
                for role in roles:
                    score += engine.set_group(role, 3, at)
            score += engine.advance(at)
            if at in triggers:
                role = triggers[at]
                score += engine.accept_blink(role, dict(event_id=f'{name}-{step}', valid=True,
                    t=at, onset_t=at, source='manual'), at)
                if not engine.blinks[-1]['accepted']:
                    raise ValueError(f"{name} manual blink at {at:g}s: {engine.blinks[-1]['reason']}")

        score += engine.advance_blinks(music_end)
        score.extend([music_end, ['n_set', engine.node(role), 'gate', 0]] for role in roles)
        score.append([music_end+24, ['c_set', 0, 0]])
        scores[name] = sorted(score, key=lambda row: row[0])
        events[name] = engine.blinks
    return scores, dict(source='manual blink events with explicitly selected groups',
        config=config, groups=[[.04, 0], [8., 3]], music_end=music_end, events=events)


def bowed_vibraphone_bank():
    """Project-owned copies of the exact CC0 loops selected in audition three."""
    directory = ROOT/'sound/samples/bowed_vibraphone'
    manifest = json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    samples = [(index, sample['root_hz'], directory/sample['file'])
               for index, sample in enumerate(manifest['samples'])]
    for _, _, path in samples:
        if not path.is_file():
            raise FileNotFoundError('Bowed vibraphone sample missing: '+str(path))
    return samples


def sample_versions():
    files = [ROOT/'sound/samples/bowed_vibraphone/manifest.json',
             *(path for _, _, path in bowed_vibraphone_bank())]
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files}


def winter_source(name):
    return ('sound/performance_winter.scd' if name in ('winterGround', 'winterArp', 'winterBowedArp')
            else 'sound/old/performance_winter.scd')


def sc_setup(definitions, *, blink=False):
    """Shared SynthDefs and sample-load commands for live and offline sound."""
    samples = bowed_vibraphone_bank()
    setup = ('\n~winterSampleBuffers = '+sc_atom([index for index, _, _ in samples])+';\n'
             '~winterSampleRoots = '+sc_atom([root for _, root, _ in samples])+';\n'
             '~winterSampleCommands = '+sc_atom([['b_allocRead', index, str(path), 0, -1]
                                                for index, _, path in samples])+';\n')
    enabled = str(blink).lower()
    factories = {
        'winterGround': rf'~winterGround.(\winterGround, {enabled})',
        'winterArp': rf'~winterMotives.(\winterArp, {enabled}, \winter)',
        'winterBowedArp': rf'~winterMotives.(\winterBowedArp, {enabled}, \bowedVibraphone)',
        'performanceFieldA': rf'~winterGround.(\performanceFieldA, {enabled})',
    }
    for suffix, source in (('', r'\winter'), ('BowedVibraphone', r'\bowedVibraphone')):
        name = 'performanceFieldB'+suffix
        factories[name] = rf'~winterLegacyMotives.(\{name}, {enabled}, {source})'
        factories[name+'Regional'] = rf'~winterMotives.(\{name}Regional, {enabled}, {source}, true)'
        factories[name+'Arp'] = rf'~winterMotives.(\{name}Arp, {enabled}, {source})'
    names = sorted(set(definitions), key=lambda name: (winter_source(name), name))
    for path, names_in_file in groupby(names, key=winter_source):
        setup += f'\nthisProcess.interpreter.executeFile(root +/+ "{path}");\n'
        for name in names_in_file:
            setup += factories[name]+'.writeDefFile(defDirectory);\n'
    return setup+('\n~winterDefCommands = '+sc_atom(names)+
                  r'.collect { |name| [\d_load, defDirectory +/+ (name ++ ".scsyndef")] };'+'\n')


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
    setup = sc_setup(voice_definitions(config).values())
    script = output/'live.scd'
    header = '(\nvar root, library, config, preset, definition, score, options, defDirectory;\n'
    header += 'root = '+sc_atom(str(ROOT))+'; defDirectory = '+sc_atom(str(output))+';\n'+setup
    body = '''
s = Server(\\performance, NetAddr("127.0.0.1", PORT));
s.options.numInputBusChannels=0; s.options.numOutputBusChannels=2;
s.options.memSize=262144; s.options.numWireBufs=1024;
s.waitForBoot({
    ~winterDefCommands.do { |command| s.sendMsg(*command) };
    ~winterSampleCommands.do { |command| s.sendMsg(*command) };
    s.sync; "SPEED_READY".postln;
}, 20, { 1.exit });
)'''.replace('PORT', str(port))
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
    if args.compare_core:
        raise ValueError('winter engine requires full-version audio comparison, not a legacy core swap')
    c = load_performance_config(args.performance_config)
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        raise ValueError('duration must be finite and positive')
    if args.mode == 'live':
        args.performance_output = args.performance_output or ROOT/'reports/sdd_v1/f3_selection/jaw_speed'
        return run_live_speed(args, c)
    if args.blink_acceptance:
        jobs, inputs = blink_acceptance(c)
        default_output = ROOT/'reports/sdd_v1/f5_acceptance'/time.strftime('%Y%m%d_%H%M%S')
    elif args.alpha_association:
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
        elif args.mode == 'replay':
            if args.start is not None or args.duration is not None:
                raise ValueError('selection fixtures use a fixed diagnostic timeline')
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
    output.mkdir(parents=True, exist_ok=not args.blink_acceptance)
    (output/'input.json').write_text(json.dumps(inputs, indent=2, allow_nan=False), encoding='utf-8')
    play_scores(jobs, inputs, output, render=args.render_performance, blink=args.blink_acceptance)


def play_scores(jobs, inputs, output, *, render, blink, rms_start=1, check_signal=True):
    from .mapping_audition import find_sclang, receiver_port_candidates

    manifest = {}
    for name, score in jobs.items():
        end = score[-1][0]
        wav = output/(name+'.wav')
        header = '(\nvar root, definition, score, options, defDirectory;\n'
        definitions = {msg[1] for _, msg in score if msg[0] == 's_new'}
        header += 'root = '+sc_atom(str(ROOT))+';\ndefDirectory = '+sc_atom(str(output))+';\n'
        header += sc_setup(definitions, blink=blink)
        # Apply each drift step's frequencies and trigger in one OSC bundle.
        bundles = [[at, *(message for _, message in rows)]
                   for at, rows in groupby(score, key=lambda row: row[0])] if blink else score
        # A whole show can contain tens of thousands of independent colour updates.
        # Compile small lists separately so the language's per-function bytecode limit
        # cannot truncate a long score. Keep simultaneous commands in the same bundle.
        if len(bundles) > 512:
            score_path = output/(name+'.score')
            with score_path.open('w', encoding='utf-8', newline='\n') as rows:
                for start in range(0, len(bundles), 128):
                    rows.write(sc_atom(bundles[start:start+128])+'\n')
            header += ('\nscore = List.new;\nFile.readAllString('+sc_atom(str(score_path))+
                       ').split(Char.nl).do { |line| if(line.notEmpty) { score.addAll(line.interpret) } };\n'
                       'score = score.asArray;\n')
        else:
            header += '\nscore = '+sc_atom(bundles)+';\n'
        if render:
            body = r'''
options = ServerOptions.new;
options.numOutputBusChannels = 2; options.numInputBusChannels = 0;
options.memSize = 262144; options.numWireBufs = 1024;
Score((~winterDefCommands ++ ~winterSampleCommands).collect({ |command| [0.0, command] }) ++ score).recordNRT(
    oscFilePath: OUTPUT_PATH++".osc", outputFilePath: OUTPUT_PATH,
    sampleRate: 48000, headerFormat: "WAV", sampleFormat: "int24",
    options: options, duration: SCORE_END,
    action: { "PERFORMANCE_COMPLETE".postln; 0.exit });
)
'''.replace('OUTPUT_PATH', sc_atom(str(wav))).replace('SCORE_END', str(end))
        else:
            _, server_port = next(receiver_port_candidates())
            body = r'''
s = Server(\performance, NetAddr("127.0.0.1", SERVERPORT));
s.options.numInputBusChannels = 0; s.options.numOutputBusChannels = 2;
s.options.memSize = 262144; s.options.numWireBufs = 1024; s.options.sampleRate = 48000;
s.waitForBoot({ Routine({
    ~winterDefCommands.do { |command| s.sendMsg(*command) };
    ~winterSampleCommands.do { |command| s.sendMsg(*command) };
    s.sync;
    Score(score).play(s);
    SCORE_END.wait; s.quit; 1.wait; "PERFORMANCE_COMPLETE".postln; 0.exit;
}).play(SystemClock) }, 20, { 1.exit });
)
'''.replace('SERVERPORT', str(server_port)).replace('SCORE_END', str(end+1))
        script = output/(name+'.scd')
        script.write_text(header+body, encoding='utf-8')
        with (output/(name+'.log')).open('w', encoding='utf-8') as log:
            result = subprocess.run([find_sclang(), '-D', str(script)], cwd=ROOT,
                stdout=log, stderr=subprocess.STDOUT, timeout=max(120, end+40),
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        log_text = (output/(name+'.log')).read_text(encoding='utf-8', errors='replace')
        if result.returncode or any(v in log_text for v in ('ERROR:', 'FAILURE IN SERVER')) or 'PERFORMANCE_COMPLETE' not in log_text:
            raise RuntimeError('performance failed; inspect '+str(output/(name+'.log')))
        sources = {winter_source(d) for d in definitions}
        source_hashes = {p: hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in sorted(sources)}
        manifest[name] = dict(winter_sha256=next(iter(source_hashes.values())) if len(source_hashes) == 1 else None,
            synth_sources=source_hashes, definitions=sorted(definitions),
            samples_sha256=sample_versions(),
            score_sha256=hashlib.sha256(json.dumps(score).encode()).hexdigest(),
            human_listening='pending')
        if render:
            expect_signal = name == 'before' or 'selections' not in inputs or any(
                row['selected_channel'] is not None and inputs['parts'] in ('duet', row['participant_id'])
                for row in inputs['selections'])
            manifest[name].update(check_audio(wav, expect_signal=expect_signal if check_signal else None,
                                              rms_start=rms_start))
    (output/'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print('PERFORMANCE_COMPLETE '+str(output))


def check_audio(path, *, expect_signal=True, rms_start=1):
    import numpy as np
    from scipy.io import wavfile
    rate, audio = wavfile.read(path)
    audio = audio.astype(float)/(2**31)
    peak = float(abs(audio).max())
    tail = float(abs(audio[-int(rate*.3):]).max())
    region = audio[int(rms_start*rate):int((rms_start+23)*rate)]
    rms = float(np.sqrt(np.mean(region**2))) if len(region) else 0.0
    wrong_level = (expect_signal is True and rms < 1e-5) or (expect_signal is False and peak > 1e-4)
    if not np.isfinite(audio).all() or peak >= .85 or wrong_level or tail > 1e-4:
        raise RuntimeError(f'audio check failed: peak={peak}, rms={rms}, tail={tail}')
    return dict(sample_rate=rate, channels=audio.shape[1], peak=peak,
                rms_dbfs=20*math.log10(rms) if rms else None, tail_peak=tail, finite=True)
