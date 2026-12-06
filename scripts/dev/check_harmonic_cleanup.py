"""Render A cleanup against its saved pre-change source/configuration.

Uses the production music engine and Winter SynthDef. The before.scd,
before_config.json and before_score.json snapshots must already exist.
"""
import argparse
import copy
import json
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.signal import welch

from scripts.dev.check_harmonic_ground import (
    comparison_score, drift_score, mp3_copies, probe_summary, render, write_json,
)
from src.sdd.performance import ROOT, load_performance_config, play_scores


def spectrum(path):
    rate, audio = wavfile.read(path)
    # The same active region and relative band powers avoid treating a simple
    # volume reduction as evidence that the low-mid balance has changed.
    region = audio[round(10.2*rate):round(16.5*rate), :2].mean(axis=1)
    frequencies, power = welch(region, rate, nperseg=16384)
    total = power[(frequencies >= 40) & (frequencies < 7500)].sum()
    return {name: float(power[(frequencies >= low) & (frequencies < high)].sum()/total)
            for name, low, high in (('low_40_250', 40, 250),
                                   ('low_mid_250_900', 250, 900),
                                   ('upper_900_3500', 900, 3500))}


def meter_render(source, score, path):
    text = source.read_text(encoding='utf-8')
    if '~winterGround =' in text:
        room = '        signal = ~winterRoomMix.(room[0], room[1]);'
        output = '    Out.ar(\\out.kr(0), Limiter.ar('
        assert text.count(room) == text.count(output) == 1
        text = text.replace(room, '        Out.ar(2, room[0]); Out.ar(4, room[1]);\n' + room)
        text = text.replace(output, '    Out.ar(6, level);\n' + output)
    else:
        # Saved pre-refactor snapshots use the original inline output stage.
        anchor = '        Out.ar(out, Limiter.ar('
        assert text.count(anchor) == 1
        probe = '''        Out.ar(2, dry);
        Out.ar(4, wet);
        Out.ar(6, LeakDC.ar(signal) * outputTrim * alive * LagUD.kr(1-sensorMuted, 0.15, 0.5));
'''
        text = text.replace(anchor, probe+anchor)
    instrumented = path.with_suffix('.meter_source.scd')
    instrumented.write_text(text, encoding='utf-8')
    render(instrumented, score, path, output_channels=8)
    _, audio = wavfile.read(path)
    return {name: float(np.max(np.abs(audio[:, start:start+2])))
            for name, start in (('output_peak', 0), ('dry_sum_peak', 2),
                                ('reverb_return_peak', 4), ('before_limiter_peak', 6))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'reports/dev/harmonic_cleanup_20261206')
    parser.add_argument('--capture-before', action='store_true', help='save the current patch before editing')
    args = parser.parse_args()
    output = args.output.resolve()
    if args.capture_before:
        output.mkdir(parents=True, exist_ok=False)
        (output/'before.scd').write_bytes((ROOT/'sound/performance_winter.scd').read_bytes())
        (output/'before_performance.py').write_bytes((ROOT/'src/sdd/performance.py').read_bytes())
        config = load_performance_config(ROOT/'config/first_live.json')
        score, events = comparison_score(config)
        write_json(output/'before_config.json', config)
        write_json(output/'before_score.json', score)
        write_json(output/'events.json', events)
        print('BEFORE_CAPTURED '+str(output), flush=True)
        return
    before = output/'before.scd'
    old_config = load_performance_config(output/'before_config.json')
    old_score = json.loads((output/'before_score.json').read_text(encoding='utf-8'))
    config = load_performance_config(ROOT/'config/first_live.json')
    after = output/'after.scd'
    after.write_bytes((ROOT/'sound/performance_winter.scd').read_bytes())
    write_json(output/'after_config.json', config)
    score, events = comparison_score(config)
    assert events == json.loads((output/'events.json').read_text(encoding='utf-8'))
    assert config['groups_A'] == old_config['groups_A']
    for key in ('master_energy', 'output_trim', 'role_peak_limit', 'chord_crossfade_seconds'):
        assert config[key] == old_config[key]

    checks = {}
    checks['01_before'] = render(before, old_score, output/'01_before.wav')
    # The existing renderer compiles A and both B definitions and uses normal
    # production output/limiter settings. Its PCM WAV is the listening source.
    play_scores({'02_cleanup': score}, {'parts': 'A'}, output, render=True, blink=True)
    for name in ('01_before', '02_cleanup'):
        checks[name+'_bands'] = spectrum(output/(name+'.wav'))

    # Explicit b=1 initial value, six-note chords, repeated drift and fast
    # ordinary changes expose peak load that the main b=0.5 comparison misses.
    stress = copy.deepcopy(config)
    stress['groups_A'][3] = stress['groups_A'][1][:]
    stress_score, _ = drift_score(stress)
    stress_score[0][1].extend(['alphaBrightness', 1.])
    for _, message in stress_score:
        if 'alphaBrightness' in message:
            message[message.index('alphaBrightness')+1] = 1.
    checks['bright_drift_headroom'] = meter_render(after, stress_score, output/'bright_drift_meter.wav')
    assert checks['bright_drift_headroom']['dry_sum_peak'] < 1
    assert checks['bright_drift_headroom']['before_limiter_peak'] < config['role_peak_limit']

    render(after, score, output/'envelope_probe.wav', probe=True)
    rate, envelopes, onsets = probe_summary(output/'envelope_probe.wav')
    np.testing.assert_allclose([at for at, _ in onsets], [.04, 10.04, 12.04, 14.04], atol=64/rate)
    release = envelopes[round(10.04*rate):round(12.*rate), 0]
    ordinary_release = np.flatnonzero(release < 1e-6)[0]/rate
    assert abs(ordinary_release - 1.3) < 2*64/rate
    stop = envelopes[round(18.04*rate):round(21.*rate), 3]
    stop_release = np.flatnonzero(stop < 1e-6)[0]/rate
    assert abs(stop_release - 2.2) < 2*64/rate
    checks['envelopes'] = dict(actual_onsets=onsets, repeated_selection_retriggered=False,
                              ordinary_release_seconds=ordinary_release, stop_release_seconds=stop_release)

    drift, blinks = drift_score(config)
    render(after, drift, output/'drift_probe.wav', probe=True)
    rate, _, onsets = probe_summary(output/'drift_probe.wav')
    np.testing.assert_allclose([at for at, _ in onsets],
        [.04, 4., 4.125, 4.25, 4.375, 4.5, 9., 9.125, 9.25, 9.375, 9.5, 9.54], atol=64/rate)
    checks['drift'] = dict(events=blinks, actual_onsets=onsets)
    write_json(output/'validation.json', checks)
    mp3_copies([output/'01_before.wav', output/'02_cleanup.wav'], output)
    print('CLEANUP_VERIFIED '+str(output), flush=True)


if __name__ == '__main__':
    main()
