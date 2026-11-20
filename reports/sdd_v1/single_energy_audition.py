import json
import subprocess
import tomllib
from pathlib import Path

import numpy as np

from src.sdd.duet_acquisition import ParticipantInput, ROLES
from src.sdd.mapping_audition import find_sclang
from src.sdd.mapping_render import sc_atom
from src.sdd.performance import PerformanceEngine, load_performance_config, sc_setup

root = Path(__file__).resolve().parents[2]
source = root / 'reports/sdd_v1/live_sessions/obci_eeg1_20260919_194100/records.jsonl'
output = root / 'reports/sdd_v1/f3_selection/single_recording'
output.mkdir(parents=True, exist_ok=True)
with (root / 'config/live_eeg.toml').open('rb') as stream:
    config = tomllib.load(stream)
music = load_performance_config()
processor = None
frames = []
last = None
origin = None
with source.open(encoding='utf-8') as stream:
    for line in stream:
        row = json.loads(line)
        if row['kind'] != 'raw':
            continue
        data = row['data']
        if processor is None:
            processor = ParticipantInput('A', config, data['sample_rate'])
        if origin is None:
            origin = data['sampled_at'][0]
        processor.add(data['samples'], data['sampled_at'])
        frame = processor.latest
        if frame and frame['sampled_at'] != last and not frame['timing_quality']:
            last = frame['sampled_at']
            valid = [not frame['quality'][channel] for channel in ROLES[:6]]
            frames.append((last-origin, np.asarray(frame['energy_uv2']), valid))

baseline_frames = [energy for at, energy, valid in frames if 33 <= at < 53 and all(valid)]
if not baseline_frames:
    raise RuntimeError('no valid baseline frames')
baseline = np.median(baseline_frames, axis=0)
if np.any(baseline <= 0):
    raise RuntimeError('invalid baseline')
start, duration = 53, 48
for role in ('A', 'B'):
    engine = PerformanceEngine(music, selection_seed=8)
    node = engine.node(role)
    score = [[0.01, ['s_new', 'performanceField'+role, node, 0, 0,
        'transportAlive', 1, 'noteAttack', music['note_attack_seconds'],
        'noteRelease', music['note_release_seconds'], 'cutoffHz', music['roles'][role]['cutoff_hz'],
        'resonanceQ', music['resonance_q'], 'chordAttack', music['roles']['A']['attack_seconds'],
        'chordRelease', music['roles']['A']['release_seconds'], 'outputTrim', music['output_trim'],
        'reverbMix', music['roles'][role]['reverb_mix'], 'reverbTime', music['roles'][role]['reverb_seconds']]]]
    score += engine.set_brightness(role, 'normal', .02)
    decisions = []
    period = 8 if role == 'A' else 5
    for step in range(duration * 10):
        at = round(.04 + step / 10, 4)
        if step % (period * 10) == 0:
            eligible = [frame for frame in frames if frame[0] <= start + step / 10]
            if not eligible:
                raise RuntimeError('missing input frame')
            frame_at, energy, valid = eligible[-1]
            if start + step / 10 - frame_at > .5:
                raise RuntimeError('stale input frame')
            messages, decision = engine.select_group(role, energy=(energy / baseline).tolist(), valid=valid, at=at)
            score += messages
            decisions.append(decision)
        if role == 'B':
            score += engine.advance(at)
    score.append([duration+.1, ['n_set', node, 'gate', 0]])
    score.append([duration+24, ['c_set', 0, 0]])
    score.sort(key=lambda row: row[0])
    wav = output / (role+'.wav')
    script = output / (role+'.scd')
    setup = sc_setup(music, root / 'sound/eeg_harmonic_field_v2_core.scd')
    text = '(\nvar root, library, config, preset, definition, score, options, defDirectory;\n'
    text += 'root = '+sc_atom(str(root))+';\ndefDirectory = '+sc_atom(str(output))+';\n'+setup
    text += '\nscore = '+sc_atom(score)+';\n'
    text += 'options = ServerOptions.new; options.numOutputBusChannels = 2; options.numInputBusChannels = 0; options.memSize = 262144; options.numWireBufs = 1024;\n'
    text += 'Score([[0.0, [\\d_loadDir, '+sc_atom(str(output))+']]] ++ score).recordNRT(oscFilePath: '+sc_atom(str(wav)+'.osc')+', outputFilePath: '+sc_atom(str(wav))+', sampleRate: 48000, headerFormat: "WAV", sampleFormat: "int24", options: options, duration: 72, action: { "DONE".postln; 0.exit });\n)'
    script.write_text(text, encoding='utf-8')
    result = subprocess.run([find_sclang(), '-D', str(script)], cwd=root, capture_output=True, timeout=120)
    log = (result.stdout + result.stderr).decode('utf-8', errors='replace')
    (output/(role+'.log')).write_text(log, encoding='utf-8')
    if result.returncode or 'DONE' not in log or 'ERROR:' in log:
        raise RuntimeError(log[-3000:])
    (output/(role+'.json')).write_text(json.dumps(dict(source=str(source), baseline_seconds=[33,53], baseline=baseline.tolist(), playback_start_seconds=start, decisions=decisions, seed=8, period=period), indent=2), encoding='utf-8')
    print(role, [(round(d['t'], 2), d['selected_channel']) for d in decisions], wav, flush=True)
