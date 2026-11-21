"""Duet music commands shared by realtime playback and NRT rendering."""
from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
from itertools import groupby
import json
import math
from pathlib import Path
import subprocess

from .music_mapping import hz
from .mapping_render import sc_atom

ROOT = Path(__file__).resolve().parents[2]
DRIFT_HALF_SECONDS = .25
DUET_START = 16.04
MUSIC_END = 24.1
RENDER_END = 48.0


def drift_voicings(notes, counts):
    """Lower successive upper notes by one octave, retaining each chord tone."""
    pitches = sorted(notes)
    return [sorted(note - (12 if i >= len(pitches)-count else 0)
                   for i, note in enumerate(pitches)) for count in counts]


def load_performance_config(path=ROOT/'config/performance.json'):
    c = json.loads(Path(path).read_text(encoding='utf-8'))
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
        raise ValueError('winter envelope exceeds the 32-voice lifetime budget')
    if not math.isfinite(c['resonance_q']) or not .7 <= c['resonance_q'] <= 2:
        raise ValueError('resonance Q must stay within 0.7..2')
    for role in ('A', 'B'):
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
    return c


@dataclass
class ParticipantState:
    participant: str
    input_status: str = 'unconnected'
    features: dict = field(default_factory=dict)
    group: int = 0
    note_position: int = 0
    speed: float = 1.25
    brightness: str = 'normal'
    event_state: str = 'idle'
    pending_target: dict = field(default_factory=dict)
    bank: int = 1
    next_note: float = 0.0


class PerformanceEngine:
    """Independent music states and A's blink-triggered voicing route."""
    def __init__(self, config):
        self.config = config
        self.states = {r: ParticipantState(r) for r in ('A', 'B')}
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
        notes = self.config['groups_'+role][state.group]
        return notes if role == 'A' else [notes[state.note_position % len(notes)]]

    def start_voice(self, role, at, *, alpha_association=False):
        config = self.config
        message = ['s_new', 'performanceField'+role, self.node(role), 0, 0,
            'musicEnabled', 1, 'transportAlive', 1, 'masterEnergy', config['master_energy'],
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
        return result

    def advance(self, at):
        if not math.isfinite(at) or at < self.last_time:
            raise ValueError('music clock must be finite and monotonic')
        self.last_time = at
        result = self.finish_drift(at)
        state = self.states['B']
        if not 0 < state.speed <= 5:
            raise ValueError('B note speed must stay within 0..5 notes/second')
        if at + 1e-9 < state.next_note:
            return result
        # No catch-up burst after a host stall.
        result += self.emit_voicing('B', at)
        state.note_position += 1
        state.next_note = at + 1/state.speed
        return result


def diagnostic_score(config, parts='duet', *, candidates=(), audit=None):
    """24s: A solo, B solo, duet. Optional CH7 candidates enter during the duet."""
    engine = PerformanceEngine(config)
    score = []
    for role in ('A', 'B'):
        score.append(engine.start_voice(role, .01))
        score += engine.set_brightness(role, 'normal', .02)
    score += engine.emit_voicing('A', .03)
    ticks = {round(.04 + step*.1, 5): step for step in range(240)}
    blinks = defaultdict(list)
    for event in candidates:
        blinks[event['t']].append(event)
    for t in sorted(ticks.keys() | blinks.keys()):
        step = ticks.get(t)
        if t == DUET_START:
            engine.set_performance(True, t)
        for event in blinks.get(t, ()):
            score += engine.accept_a_blink(event, t)
        if step is None:
            continue
        # Solo sections use post-spectrum gain, never sensor mapping.
        if step in (0, 80, 160):
            for role in ('A', 'B'):
                audible = (parts in ('duet', role)) and (step == 160 or role == ('A' if step == 0 else 'B'))
                score.append([t, ['n_set', engine.node(role), 'transportAlive', int(audible)]])
        if step == 40:
            score += engine.set_group('A', 2, t)
        if step == 120:
            score += engine.set_group('B', 3, t)
        if step in (180, 210):
            for role in ('A', 'B'):
                score += engine.set_brightness(role, 'bright' if step == 180 else 'normal', t)
        score += engine.advance(t)
    score += engine.finish_drift(MUSIC_END)
    score += engine.release_drift_voice(MUSIC_END, stopping=True)
    for role in ('A', 'B'):
        score.append([MUSIC_END, ['n_set', engine.node(role), 'gate', 0]])
    score.append([RENDER_END, ['c_set', 0, 0]])
    if audit is not None:
        audit.extend(engine.blinks)
    return sorted(score, key=lambda row: row[0])


def replay_candidates(args):
    from .association_check import load_processing, recompute_recording, replay_segments

    start = 0. if args.start is None else args.start
    limit = MUSIC_END-DUET_START-2*DRIFT_HALF_SECONDS
    duration = 7.5 if args.duration is None else args.duration
    if not math.isfinite(start) or start < 0 or not 0 < duration <= limit:
        raise ValueError(f'replay requires start >= 0 and 0 < duration <= {limit:.2f}s')
    source, features, markers, statuses = recompute_recording(
        args.session, ['blink'], load_processing(args.association_config))
    end = float(source.relative[-1])
    if start >= end:
        raise ValueError('replay start is outside the recording')
    segments = replay_segments(features, markers, ['blink'], statuses, end)
    if not segments:
        raise ValueError('recording requires calibrated CH7 and blink validation samples')
    events = [dict(event, raw_t=event['t'], raw_onset_t=event['onset_t'],
                   t=DUET_START + (event['t']-start), onset_t=DUET_START + (event['onset_t']-start))
              for event in features.events if start <= event['t'] < start+duration
              and any(segment['start'] <= event['t'] < segment['end'] for segment in segments)]
    return events, dict(source='recorded CH7; fixed music controls', session=str(args.session),
                        raw_start=start, raw_duration=duration, score_start=DUET_START)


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


def run_performance(args):
    from .mapping_audition import find_sclang, receiver_port_candidates
    c = load_performance_config(args.performance_config)
    if args.alpha_association:
        from .alpha_association import association_replay
        from .music_mapping import load_config
        jobs, details = association_replay(args.session, c, args.start, args.duration,
            legacy_config=load_config(args.config) if args.compare_alpha else None)
        inputs = dict(details, config=c, parts='A', scores=jobs)
        default_output = ROOT/'reports/sdd_v1/f4_acceptance'
    elif args.mode == 'replay':
        if 'drift' not in c:
            raise ValueError('performance replay requires a drift configuration')
        candidates, source = replay_candidates(args)
        audit = []
        score = diagnostic_score(c, args.parts, candidates=candidates, audit=audit)
        jobs = {'after': score}
        if args.render_performance:
            jobs = dict(before=diagnostic_score(c, args.parts), **jobs)
        inputs = dict(source, config=c, parts=args.parts, blink_candidates=audit, score=score)
        default_output = ROOT/'reports/dev/f5_drift'
    else:
        score = diagnostic_score(c, args.parts)
        jobs = {'after': score}
        inputs = dict(source='fixed synthetic music controls; no EEG', config=c, parts=args.parts, score=score)
        default_output = ROOT/'reports/sdd_v1/f1_acceptance'
    output = Path(args.performance_output or default_output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output/'input.json').write_text(json.dumps(inputs, indent=2, allow_nan=False), encoding='utf-8')
    core = ROOT/'sound/eeg_harmonic_field_v2_core.scd'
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
            manifest[name].update(check_audio(wav))
    (output/'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print('PERFORMANCE_COMPLETE '+str(output))


def check_audio(path):
    import numpy as np
    from scipy.io import wavfile
    rate, audio = wavfile.read(path)
    audio = audio.astype(float)/(2**31)
    peak = float(abs(audio).max())
    tail = float(abs(audio[-int(rate*.3):]).max())
    rms = float(np.sqrt(np.mean(audio[int(rate):int(24*rate)]**2)))
    if not np.isfinite(audio).all() or peak >= .85 or rms < 1e-5 or tail > 1e-4:
        raise RuntimeError(f'audio check failed: peak={peak}, rms={rms}, tail={tail}')
    return dict(sample_rate=rate, channels=audio.shape[1], peak=peak,
                rms_dbfs=20*math.log10(rms), tail_peak=tail, finite=True)
