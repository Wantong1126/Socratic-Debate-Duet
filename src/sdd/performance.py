"""Shared music engine and score playback for fixed controls and alpha replay."""
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import subprocess

from .music_mapping import hz
from .mapping_render import sc_atom

ROOT = Path(__file__).resolve().parents[2]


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
    """Independent music states. No jaw/colour/amplitude mapping in this engine."""
    def __init__(self, config):
        self.config = config
        self.states = {r: ParticipantState(r) for r in ('A', 'B')}
        self.states['B'].speed = 1/config['note_interval_seconds']
        self.last_time = -1.0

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

    def emit_voicing(self, role, at):
        state, node = self.states[role], self.node(role)
        notes = self.voicing(role)
        state.bank = 1-state.bank
        suffix = 'A' if state.bank == 0 else 'B'
        return [[at, ['n_setn', node, 'voiceFrequencies'+suffix, 6,
                      *[hz(n) for n in notes], *([65.41]*(6-len(notes)))]],
                [at, ['n_setn', node, 'voiceWeights'+suffix, 6,
                      *([1.0]*len(notes)), *([0.0]*(6-len(notes)))]],
                [at, ['n_set', node, 'voicingBank', state.bank,
                      'noteTrigger', int(role == 'B')]]]

    def set_group(self, role, group, at):
        self.node(role)
        if isinstance(group, bool) or not isinstance(group, int) or not 0 <= group < 6:
            raise ValueError('group index must be 0..5')
        state = self.states[role]
        if state.group == group:
            return []
        state.group = group
        state.note_position = 0
        return self.emit_voicing(role, at) if role == 'A' else []

    def set_brightness(self, role, endpoint, at):
        self.node(role)
        if endpoint not in ('normal', 'bright'):
            raise ValueError('unknown brightness endpoint')
        self.states[role].brightness = endpoint
        return self.spectrum_target(role, self.config['brightness_'+endpoint], at)

    def spectrum_target(self, role, weights, at):
        return [[at, ['n_setn', self.node(role), 'musicGroups', 4, *weights]]]

    def advance(self, at):
        if not math.isfinite(at) or at < self.last_time:
            raise ValueError('music clock must be finite and monotonic')
        self.last_time = at
        state = self.states['B']
        if not 0 < state.speed <= 5:
            raise ValueError('B note speed must stay within 0..5 notes/second')
        if at + 1e-9 < state.next_note:
            return []
        # No catch-up burst after a host stall.
        result = self.emit_voicing('B', at)
        state.note_position += 1
        state.next_note = at + 1/state.speed
        return result


def diagnostic_score(config, parts='duet'):
    """24s: A solo, B solo, duet; fixed chords + spectral endpoint comparison.

    This is labelled synthetic control input, not fabricated EEG or calibration.
    """
    engine = PerformanceEngine(config)
    score = []
    for role in ('A', 'B'):
        score.append(engine.start_voice(role, .01))
        score += engine.set_brightness(role, 'normal', .02)
    score += engine.emit_voicing('A', .03)
    for step in range(240):
        t = round(.04 + step*.1, 5)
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
    for role in ('A', 'B'):
        score.append([24.1, ['n_set', engine.node(role), 'gate', 0]])
    score.append([48.0, ['c_set', 0, 0]])
    return sorted(score, key=lambda row: row[0])


def sc_setup():
    """One SynthDef factory/preset for real time and offline rendering."""
    return r'''
thisProcess.interpreter.executeFile(root +/+ "sound/performance_winter.scd");
[\A, \B].do { |role|
    definition = ~winterField.value(("performanceField" ++ role).asSymbol, role);
    definition.writeDefFile(defDirectory);
};
'''


def run_performance(args):
    from .mapping_audition import find_sclang, receiver_port_candidates
    if args.compare_core:
        raise ValueError('winter engine requires full-version audio comparison, not a legacy core swap')
    c = load_performance_config(args.performance_config)
    if args.alpha_association:
        from .alpha_association import association_replay
        from .music_mapping import load_config
        jobs, details = association_replay(args.session, c, args.start, args.duration,
            legacy_config=load_config(args.config) if args.compare_alpha else None)
        inputs = dict(details, config=c, parts='A', scores=jobs)
        default_output = ROOT/'reports/sdd_v1/f4_acceptance'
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
        header = '(\nvar root, library, config, preset, definition, score, options, defDirectory;\n'
        header += 'root = '+sc_atom(str(ROOT))+';\ndefDirectory = '+sc_atom(str(output))+';\n'+sc_setup()
        # Both role definitions are written by sc_setup.
        header += '\nscore = '+sc_atom(score)+';\n'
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
    s.sendMsg(\d_loadDir, DEF_PATH); s.sync;
    Score(score).play(s);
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
        manifest[name] = dict(core_sha256=hashlib.sha256(core.read_bytes()).hexdigest(),
            winter_sha256=hashlib.sha256((ROOT/'sound/performance_winter.scd').read_bytes()).hexdigest(),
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
