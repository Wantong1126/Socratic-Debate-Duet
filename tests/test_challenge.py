"""Exercise the actual Winter nodes, including commands already in an OSC score."""
from pathlib import Path
import re
import tempfile
import unittest

import numpy as np
from scipy.io import wavfile

from src.sdd.challenge import challenge_command
from src.sdd.mapping_audition import find_sclang
from src.sdd.music_mapping import hz
from src.sdd.performance import ROOT, PerformanceEngine, load_performance_config, play_scores


class ChallengeTests(unittest.TestCase):
    def test_two_node_deadlines_selection_and_queued_notes(self):
        try:
            find_sclang()
        except RuntimeError as exc:
            self.skipTest(str(exc))

        engine = PerformanceEngine(load_performance_config(ROOT/'config/performance.json'))
        score = [engine.start_voice(role, .02, silent_start=True) for role in 'AB']

        def press(at, actor):
            score.append([at, challenge_command(actor)])

        def b_note(at, midi, slot, hold, region):
            score.append([at, ['n_set', 1001, 'sensorMuted', 0, 'noteRegion', region,
                               'noteFrequency', hz(midi), 'glideOrigin', hz(midi),
                               'noteSlot', slot, 'noteHold', hold, 'noteTrigger', 1]])

        for actor in 'AB':
            press(.1, actor)  # silent formal nodes must not start a timer
        score += engine.write_voicing('A', [55, 48, 43, 50], .25)
        b_note(.3, 57, 8, 2., 5)  # still sounding after the following short note
        b_note(.6, 72, 0, .02, 2)
        press(.9, 'B')
        press(1.5, 'A')
        for actor in 'AB':
            press(2.5, actor)
        score += engine.write_voicing('A', [42, 45, 49, 52, 56, 59], 3., drift_focus=True)
        for second in range(3, 16):
            b_note(second+.1, 83, 1, .4, 0)
            score.append([second+.2, ['n_set', 1001, 'trembleSlot', 1,
                                      'trembleFrequency', hz(80), 'trembleTrigger', 1]])
        press(16.25, 'B')  # A has resumed on the new chord
        press(16.25, 'A')  # B has a later deadline
        b_note(16.8, 64, 3, .02, 2)
        press(17.2, 'A')   # rest: reuse the last audible note
        for role in 'AB':
            score.append([18., ['n_set', engine.node(role), 'gate', 0]])
        score.append([19., ['c_set', 0, 0]])

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            play_scores({'challenge': sorted(score, key=lambda row: row[0])}, {}, out,
                        render=True, blink=True)
            log = (out/'challenge.log').read_text(encoding='utf-8', errors='replace')
            held = list(map(float, re.findall(r'WINTER_HELD_HZ: ([\d.]+)', log)))
            np.testing.assert_allclose(held, [hz(n) for n in (48, 57, 49, 64)], rtol=1e-5)
            durations = list(map(float, re.findall(r'WINTER_RESUME_AFTER_S: ([\d.]+)', log)))
            np.testing.assert_allclose(durations, [15., 15.], atol=64/48000)
            rate, audio = wavfile.read(out/'challenge.wav')
            for second in (4, 8, 14):
                mono = audio[rate*second:rate*(second+1)].mean(axis=1)
                spectrum = abs(np.fft.rfft(mono * np.hanning(rate)))
                def level(midi):
                    bin_index = round(hz(midi))
                    return spectrum[bin_index-3:bin_index+4].max()
                for midi in (48, 57):
                    self.assertGreater(level(midi), 20 * max(level(83), level(80)))
