"""A-only comparison through the production Winter SynthDef and music engine.

First run --capture-original BEFORE changing synthesis; then run --finish.
Raw WAVs retain production gain/limiting. Only MP3 listening copies get a
constant loudness-matching gain. Requires numpy, scipy and imageio-ffmpeg.
"""
import argparse
import copy
import hashlib
from itertools import groupby
import json
from pathlib import Path
import re
import subprocess

import numpy as np
from scipy.io import wavfile

from src.sdd.mapping_audition import find_sclang
from src.sdd.mapping_render import sc_atom
from src.sdd.performance import ROOT, PerformanceEngine, load_performance_config, play_scores


DEFAULT_OUTPUT = ROOT / 'reports/dev/harmonic_ground_20261206'
SELECTIONS = [(0.04, 3), (8.04, 3), (10.04, 0), (12.04, 1), (14.04, 2)]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def comparison_score(config, selections=SELECTIONS):
    engine = PerformanceEngine(config, selection_seed=8)
    score = [engine.start_voice('A', 0.02, silent_start=True)]
    score += engine.set_brightness('A', 0.5, 0.02)
    events = []
    for at, group in selections:
        bank_before = engine.states['A'].bank
        messages, event = engine.select_group('A', energy=[0.] * 6,
            valid=[i == group for i in range(6)], at=at)
        score += messages
        events.append(dict(event, emitted_messages=messages, bank_before=bank_before,
                           bank_after=engine.states['A'].bank))
    score += [[18.04, ['n_set', 1000, 'gate', 0]], [38., ['c_set', 0, 0]]]
    return score, events


def actual_voicings(config):
    engine = PerformanceEngine(config, selection_seed=8)
    rows = []
    for group, (channel, name) in enumerate(zip(('F3', 'F4', 'C3', 'C4', 'P3', 'P4'),
                                               config['group_names_A'])):
        messages, event = engine.select_group('A', energy=[0.] * 6,
            valid=[i == group for i in range(6)], at=float(group))
        frequencies = next(msg[4:] for _, msg in messages if str(msg[2]).startswith('voiceFrequencies'))
        weights = next(msg[4:] for _, msg in messages if str(msg[2]).startswith('voiceWeights'))
        midi = sorted(round(69 + 12 * np.log2(f / 440)) for f, w in zip(frequencies, weights) if w)
        names = [f"{('C','C#','D','Eb','E','F','F#','G','G#','A','Bb','B')[n % 12]}{n // 12 - 1}"
                 for n in midi]
        rows.append(dict(channel=channel, chord=name, midi=midi, notes=names,
                         osc=messages, selection=event))
    return rows


def render(source, score, path, *, probe=False, blink=True, output_channels=None):
    """Compile the real source; optional probes only add envelope/hit outputs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    definitions = path.parent/(path.stem+'.defs')
    definitions.mkdir(exist_ok=True)
    if probe:
        text = source.read_text(encoding='utf-8')
        anchor = '            // A\'s channel chords have four to six notes in every playback mode.'
        assert text.count(anchor) == 1
        text = text.replace(anchor, '            Out.ar(2 + (slot*2), K2A.ar([env, hit]));\n' + anchor)
        source = path.with_suffix('.probe_source.scd')
        source.write_text(text, encoding='utf-8')
    channels = output_channels or (14 if probe else 2)
    bundles = [[at, *(msg for _, msg in rows)] for at, rows in groupby(sorted(score, key=lambda x: x[0]), key=lambda x: x[0])]
    script = '''(
var definition, options, score;
thisProcess.interpreter.executeFile(@SOURCE@);
definition = ~winterField.value(@NAME@.asSymbol, \\A, @BLINK@);
definition.writeDefFile(@DEF_DIR@);
options = ServerOptions.new;
options.numOutputBusChannels = @CHANNELS@; options.numInputBusChannels = 0;
options.memSize = 262144; options.numWireBufs = 1024;
score = [[0.0, [\\d_loadDir, @DEF_DIR@]]] ++ @SCORE@;
Score(score).recordNRT(oscFilePath: @WAV@++".osc", outputFilePath: @WAV@,
    sampleRate: 48000, headerFormat: "WAV", sampleFormat: "float",
    options: options, duration: @END@,
    action: { "HARMONIC_GROUND_COMPLETE".postln; 0.exit });
)
'''
    name = next(msg[1] for _, msg in score if msg[0] == 's_new')
    for key, value in dict(SOURCE=sc_atom(str(source)), NAME=sc_atom(name), DEF_DIR=sc_atom(str(definitions)), BLINK=str(blink).lower(),
                           CHANNELS=str(channels), SCORE=sc_atom(bundles),
                           WAV=sc_atom(str(path)), END=str(score[-1][0])).items():
        script = script.replace('@'+key+'@', value)
    scd = path.with_suffix('.scd')
    scd.write_text(script, encoding='utf-8')
    with path.with_suffix('.log').open('w', encoding='utf-8') as log:
        result = subprocess.run([find_sclang(), '-D', str(scd)], cwd=ROOT,
            stdout=log, stderr=subprocess.STDOUT, timeout=180,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    log = path.with_suffix('.log').read_text(encoding='utf-8', errors='replace')
    if result.returncode or 'ERROR:' in log or 'FAILURE IN SERVER' in log or 'HARMONIC_GROUND_COMPLETE' not in log:
        raise RuntimeError('Render failed: ' + str(path.with_suffix('.log')))
    write_json(path.with_suffix('.score.json'), score)
    rate, audio = wavfile.read(path)
    assert rate == 48000 and audio.shape[1] == channels
    assert np.isfinite(audio).all()
    assert np.max(np.abs(audio[:, :2])) < .85
    assert np.max(np.abs(audio[-14400:, :2])) < 1e-4
    return dict(sample_rate=rate, channels=audio.shape[1], seconds=len(audio)/rate,
                peak=float(np.max(np.abs(audio[:, :2]))),
                tail_peak=float(np.max(np.abs(audio[-14400:, :2]))),
                source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                score_sha256=hashlib.sha256(json.dumps(score).encode()).hexdigest())


def mp3_copies(paths, output):
    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    measured = {}
    for path in paths:
        proc = subprocess.run([ffmpeg, '-hide_banner', '-i', str(path), '-af',
            'loudnorm=I=-20:TP=-1.5:LRA=11:print_format=json', '-f', 'null', '-'],
            capture_output=True, text=True, check=True)
        meter = json.loads(re.search(r'\{\s*"input_i".*?\}', proc.stderr, re.S)[0])
        measured[path.stem] = dict(meter, wav=str(path))
    # One fixed target, with enough true-peak headroom for every copy.
    target = min(-20., *(float(m['input_i']) - float(m['input_tp']) - 2. for m in measured.values()))
    for name, meter in measured.items():
        gain = target - float(meter['input_i'])
        destination = output/(name+'.mp3')
        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-i', meter['wav'],
            '-af', f'volume={gain:.6f}dB', '-c:a', 'libmp3lame', '-b:a', '256k', str(destination)], check=True)
        decoded = subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-i', str(destination),
            '-f', 'f32le', '-acodec', 'pcm_f32le', '-'], capture_output=True, check=True)
        audio = np.frombuffer(decoded.stdout, dtype='<f4')
        assert np.isfinite(audio).all() and 0 < np.max(np.abs(audio)) < 1
        encoded = subprocess.run([ffmpeg, '-hide_banner', '-i', str(destination), '-af',
            'loudnorm=I=-20:TP=-1.5:LRA=11:print_format=json', '-f', 'null', '-'],
            capture_output=True, text=True, check=True)
        encoded_meter = json.loads(re.search(r'\{\s*"input_i".*?\}', encoded.stderr, re.S)[0])
        assert abs(float(encoded_meter['input_i']) - target) < .2
        meter.update(copy_gain_db=gain, target_lufs=target, mp3_decoded_peak=float(np.max(np.abs(audio))),
                     mp3_lufs=float(encoded_meter['input_i']))
    write_json(output/'loudness.json', measured)
    return measured


def capture(output):
    output.mkdir(parents=True, exist_ok=True)
    source = output/'original_performance_winter.scd'
    if source.exists():
        assert source.read_bytes() == (ROOT/'sound/performance_winter.scd').read_bytes(), 'Baseline already captured; use --finish'
    source.write_bytes((ROOT/'sound/performance_winter.scd').read_bytes())
    (output/'original_performance.py').write_bytes((ROOT/'src/sdd/performance.py').read_bytes())
    config = load_performance_config(ROOT/'config/performance.json')
    write_json(output/'original_config.json', config)
    score, events = comparison_score(config)
    write_json(output/'events.json', events)
    write_json(output/'voicings.json', actual_voicings(config))
    stats = {'01_original': render(source, score, output/'01_original.wav')}
    # Remove the echo itself before either its direct send or its GVerb send.
    no_echo = source.read_text(encoding='utf-8').replace(
        'echo = LPF.ar(HPF.ar(echo, 180), 2600);',
        'echo = LPF.ar(HPF.ar(echo, 180), 2600) * 0;')
    assert no_echo != source.read_text(encoding='utf-8')
    (output/'no_delay_performance_winter.scd').write_text(no_echo, encoding='utf-8')
    stats['02_no_delay'] = render(output/'no_delay_performance_winter.scd', score, output/'02_no_delay.wav')
    stats['original_probe'] = render(source, score, output/'original_probe.wav', probe=True)
    write_json(output/'render_checks.json', stats)
    print('Original and echo-only comparison captured:', output, flush=True)


def dry_score(config, brightness):
    config = copy.deepcopy(config)
    config['roles']['A'].update(delay_mix=0., reverb_mix=0.)
    engine = PerformanceEngine(config, selection_seed=8)
    score = [engine.start_voice('A', .02, silent_start=True)]
    # Initialize the existing brightness control at birth, so the 0.45 s
    # smoothing starts at the endpoint rather than sweeping from default 0.5.
    score[0][1].extend(['alphaBrightness', brightness])
    score += engine.set_brightness('A', brightness, .02)
    score += engine.set_group('A', 1, .04)
    score += [[6.04, ['n_set', 1000, 'gate', 0]], [11., ['c_set', 0, 0]]]
    return score


def drift_score(config):
    engine = PerformanceEngine(config, selection_seed=8)
    score = [engine.start_voice('A', .02, silent_start=True)]
    score += engine.set_brightness('A', .5, .02)
    score += engine.set_group('A', 3, .04)
    engine.set_performance(True, .04)
    for at in (4., 9.):
        score += engine.accept_blink('A', dict(event_id=str(at), t=at, onset_t=at-.01, valid=True), at)
        score += engine.set_group('A', 3 if at == 4. else 1, at+.2)
        score += engine.set_brightness('A', .8 if at == 4. else .5, at+.3)
        if at == 9.:
            score += engine.set_group('A', 2, at+.35)
        score += engine.advance_blinks(at+.54)
    score += [[14., ['n_set', 1000, 'gate', 0]], [32., ['c_set', 0, 0]]]
    return sorted(score, key=lambda x: x[0]), engine.blinks


def probe_summary(path):
    rate, audio = wavfile.read(path)
    envelopes = audio[:, 2::2]
    hits = audio[:, 3::2]
    starts = np.argwhere((hits[1:] > .5) & (hits[:-1] <= .5))
    return rate, envelopes, sorted((round((int(i)+1)/rate, 6), int(slot)) for i, slot in starts)


def finish(output):
    # Preserve this experiment's accepted third variant when later timbre
    # work changes the live profile. New cleanup comparisons have their own
    # script and output directory.
    saved_config = output/'final_config.json'
    config = load_performance_config(saved_config if saved_config.exists() else ROOT/'config/performance.json')
    source = output/'final_performance_winter.scd'
    if not source.exists():
        source.write_bytes((ROOT/'sound/performance_winter.scd').read_bytes())
    write_json(output/'final_config.json', config)
    score, events = comparison_score(config)
    assert events == json.loads((output/'events.json').read_text(encoding='utf-8'))
    checks = json.loads((output/'render_checks.json').read_text(encoding='utf-8'))
    checks['03_crossfade_1p3s'] = render(source, score, output/'03_crossfade_1p3s.wav')
    checks['final_probe'] = render(source, score, output/'final_probe.wav', probe=True)
    for brightness in (.5, 1.):
        name = '04_dry_Fsharp_m11_b'+str(brightness).replace('.', 'p')
        checks[name] = render(source, dry_score(config, brightness), output/(name+'.wav'))
    drift, blinks = drift_score(config)
    write_json(output/'drift_events.json', blinks)
    checks['05_drift_handoff'] = render(source, drift, output/'05_drift_handoff.wav')
    checks['drift_probe'] = render(source, drift, output/'drift_probe.wav', probe=True)
    validation = {}
    _, no_delay = wavfile.read(output/'02_no_delay.wav')
    _, final = wavfile.read(output/'03_crossfade_1p3s.wav')
    # Before the first real change, including the duplicate at 8.04, only
    # the old source's delay removal differs; the two versions are identical.
    assert np.array_equal(no_delay[:480000], final[:480000])
    validation['unchanged_first_ten_seconds_vs_no_delay'] = True
    # Cross-check our float WAV against the existing project renderer, which
    # also compiles both B definitions and writes the normal 24-bit output.
    production = output/'production_renderer'
    production.mkdir(exist_ok=True)
    play_scores({'03_crossfade_1p3s': score}, {'parts': 'A'}, production, render=True, blink=True)
    production_rate, production_audio = wavfile.read(production/'03_crossfade_1p3s.wav')
    assert production_rate == 48000
    production_audio = production_audio.astype(float)/(2**31)
    np.testing.assert_allclose(production_audio, final, atol=2**-22, rtol=0)
    validation['production_renderer_max_error'] = float(np.max(np.abs(production_audio-final)))
    for name in ('original_probe', 'final_probe', 'drift_probe'):
        rate, envelopes, hits = probe_summary(output/(name+'.wav'))
        expected = [.04, 10.04, 12.04, 14.04] if name != 'drift_probe' else [
            .04, 4., 4.125, 4.25, 4.375, 4.5, 9., 9.125, 9.25, 9.375, 9.5, 9.54]
        np.testing.assert_allclose([at for at, _ in hits], expected, atol=64/rate)
        validation[name] = dict(actual_onsets=hits, repeated_selection_at_8p04_retriggered=False
                                if name != 'drift_probe' else None)
        if name != 'drift_probe':
            release = envelopes[round(10.04*rate):round(14.*rate), 0]
            zero_at = np.flatnonzero(release < 1e-6)[0]/rate
            expected_release = 3.4 if name == 'original_probe' else 1.3
            assert abs(zero_at - expected_release) < 2*64/rate
            validation[name]['measured_old_slot_release_seconds'] = zero_at
        if name == 'final_probe':
            release = envelopes[round(10.04*rate):round(11.4*rate), 0]
            assert .89 < release[0] < .91
            assert np.all(np.diff(release) <= 1e-5)
            assert np.max(np.abs(release[round(1.31*rate):])) < 1e-6
            validation[name]['old_slot_release_seconds'] = 1.3
            attack = envelopes[round(10.04*rate):round(11.5*rate), 1]
            peak_at = int(np.argmax(attack))/rate
            assert float(np.max(attack)) > .999
            assert abs(peak_at - 1.3) < 2*64/rate
            validation[name]['measured_new_slot_attack_seconds'] = peak_at
    # Change again while the current attack is unfinished: release must start
    # from that slot's actual level, with no jump up to its nominal sustain.
    for duration in (.4, 1.3, 2.1):
        test_config = copy.deepcopy(config)
        test_config['chord_crossfade_seconds'] = duration
        test_score, _ = comparison_score(test_config, [(0.04, 3), (10.04, 0), (10.24, 1)])
        name = f'early_release_{duration}'
        render(source, test_score, output/(name+'.wav'), probe=True)
        rate, envelopes, hits = probe_summary(output/(name+'.wav'))
        release_at = round(10.24*rate)
        before = float(envelopes[release_at-1, 1])
        release = envelopes[release_at:round((10.24+duration+.02)*rate), 1]
        assert 0 < before < .9
        # K2A interpolates telemetry over one server block; allow the last
        # attack block to finish before checking the descending release.
        release_start = int(np.argmax(release[:129]))
        assert abs(float(release[release_start])-before) < .02
        assert np.all(np.diff(release[release_start:]) <= 1e-5)
        assert abs(float(release[-1])) < 1e-6
        validation[name] = dict(level_before_release=before, first_release_level=float(release[release_start]),
                               configured_seconds=duration, end_level=float(release[-1]), actual_onsets=hits)
    write_json(output/'validation.json', validation)
    write_json(output/'render_checks.json', checks)
    mp3_copies([output/(name+'.wav') for name in (
        '01_original', '02_no_delay', '03_crossfade_1p3s',
        '04_dry_Fsharp_m11_b0p5', '04_dry_Fsharp_m11_b1p0', '05_drift_handoff')], output)
    print('All renders, MP3 decoding, onset and envelope checks passed:', output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--capture-original', action='store_true')
    group.add_argument('--finish', action='store_true')
    args = parser.parse_args()
    (capture if args.capture_original else finish)(args.output.resolve())


if __name__ == '__main__':
    main()
