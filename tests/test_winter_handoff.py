from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

from src.sdd.performance import ROOT, PerformanceEngine, PerformanceScheduler, load_performance_config, play_scores
from src.sdd.mapping_audition import find_sclang, main


class WinterHandoffTests(unittest.TestCase):
    def setUp(self):
        self.config = load_performance_config()

    def test_live_and_rehearsal_use_the_single_current_profile(self):
        cases = [
            ['--mode', 'live', '--stream-name-a', 'participant_A', '--stream-name-b', 'participant_B',
             '--confirm-live-hardware'],
            ['--mode', 'replay', '--remap-performance', '--session', 'saved_take'],
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments), patch('src.sdd.duet_performance.run_duet') as run:
                main(['--performance', '--duet', *arguments])
                self.assertEqual(run.call_args.args[0].performance_config, ROOT/'config/performance.json')
        self.assertEqual(self.config['alpha_brightness_mode'], 'continuous')
        self.assertEqual(self.config['alpha_association']['power_window_seconds'], 1.)
        self.assertEqual(self.config['motive_arp']['phrase_selection'], 'highest_at_bar')

    def test_live_rejects_reversed_named_participants(self):
        for option, stream in (('--stream-name-a', 'participant_B'), ('--stream-name-b', 'participant_A')):
            with self.subTest(option=option), redirect_stderr(StringIO()) as stderr:
                with self.assertRaises(SystemExit):
                    main(['--performance', '--duet', '--mode', 'live', option, stream])
                self.assertIn(f'{stream} belongs to Layer', stderr.getvalue())

    def test_boundary_samples_latest_energy_and_commits_chord_before_note(self):
        scheduler = PerformanceScheduler(self.config)
        for role in 'AB':
            scheduler.update(role, [1, 0, 0, 0, 0, 0], [True]*6, jaw=0)
        scheduler.advance(0)
        engine = scheduler.engine
        engine.set_group('A', 1, .5)
        scheduler.update('B', [0, 0, 1, 0, 0, 0], [True]*6, jaw=0)
        scheduler.advance(3.99)
        self.assertEqual(engine.states['A'].group, 0)
        scheduler.advance(4.01)
        self.assertEqual(engine.states['A'].group, 1)
        self.assertEqual(engine.motives.region, 2)
        self.assertEqual(engine.motives.chord, tuple(self.config['groups_A'][1]))
        self.assertEqual(scheduler.decisions[-1]['selected_channel'], 3)

    def test_b_ties_keep_current_and_invalid_channels_cannot_win(self):
        engine = PerformanceEngine(self.config, selection_seed=8)
        for energy, valid, expected in [([0, 0, 1, 0, 0, 0], [True]*6, 3),
                                       ([1, 0, 1, 0, 0, 0], [True]*6, 3),
                                       ([1, 0, .5, 0, 0, 0], [False, True, True, True, True, True], 3)]:
            _, decision = engine.select_group('B', energy=energy, valid=valid, at=0)
            self.assertEqual(decision['selected_channel'], expected)

    def test_blink_preserves_upper_register_and_returns_for_all_chords(self):
        for group, chord in enumerate(self.config['groups_A']):
            engine = PerformanceEngine(self.config)
            engine.states['A'].group = group
            engine.emit_voicing('A', 0)
            event = {}
            engine.start_drift(event, 1)
            route = [step['midi'] for step in event['steps']]
            self.assertEqual(route[0], route[-1])
            self.assertTrue(all(notes[1:] == chord[1:] for notes in route))
            self.assertLess(route[2][0], route[1][0])

    def test_new_phrase_has_no_outgoing_new_onsets_and_emits_tail_fade(self):
        engine = PerformanceEngine(self.config)
        engine.emit_voicing('A', 0)
        engine.set_group('B', 5, 0)
        engine.advance(0)
        engine.set_group('B', 4, .1)
        commands = []
        for i in range(1, 801):
            commands.extend(engine.advance(i/100))
        notes = [(at, cmd[cmd.index('noteRegion')+1]) for at, cmd in commands if 'noteRegion' in cmd]
        self.assertTrue(notes)
        self.assertTrue(all(lane == 4 for at, lane in notes if at >= 2.67))
        self.assertTrue(any('phraseEpoch' in cmd for at, cmd in commands if at >= 2.67))

    def test_p4_enters_on_new_phrase_downbeat(self):
        engine = PerformanceEngine(self.config)
        engine.emit_voicing('A', 0)
        engine.set_group('B', 4, 0)
        for i in range(266):
            engine.advance(i/100)
        engine.set_group('B', 5, 2.66)
        commands = engine.advance(2.67)
        self.assertTrue(any('noteRegion' in cmd and cmd[cmd.index('noteRegion')+1] == 5
                            for _, cmd in commands))

    def test_blink_does_not_consume_first_long_phrase_attack(self):
        engine = PerformanceEngine(self.config)
        engine.emit_voicing('A', 0)
        engine.set_group('B', 4, 0)
        engine.advance(0)
        engine.set_group('B', 5, 2.6)
        engine.b_tremble_until = 2.85
        engine.advance(2.67)
        commands = engine.advance(2.85)
        self.assertTrue(any('noteRegion' in cmd and cmd[cmd.index('noteRegion')+1] == 5
                            for _, cmd in commands))

    def test_old_snapshot_keeps_morph_and_fold(self):
        config = dict(self.config)
        config.pop('a_blink_voicing')
        config.pop('chord_update')
        config['motive_arp'] = dict(config['motive_arp'])
        config['motive_arp'].pop('phrase_selection')
        engine = PerformanceEngine(config)
        self.assertFalse(engine.motives.exclusive)
        engine.emit_voicing('A', 0)
        engine.set_group('A', 1, .1)
        self.assertEqual(engine.states['A'].group, 1)

    def test_wind_follows_chord_and_brightness_keeps_bow_dynamics_in_range(self):
        try:
            find_sclang()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        # Repeat one chord from the same oscillator phases, without the room.
        # Subtracting the two pipe passes isolates the wind, including its onset.
        score = []
        self.config['roles']['A']['reverb_mix'] = 0.
        for start, air in [(0., 0.), (8., self.config['roles']['A']['pipe_air'])]:
            self.config['roles']['A']['pipe_air'] = air
            engine = PerformanceEngine(self.config, selection_seed=8)
            # Avoid exact block boundaries where score rounding could shift
            # oscillator startup by 64 samples relative to the chord hit.
            score.append(engine.start_voice('A', start+.125, silent_start=True))
            score += engine.set_brightness('A', .12, start+.125)
            score += engine.set_group('A', 0, start+.625)
            score += [[start+5., ['n_set', 1000, 'gate', 0]], [start+7.8, ['n_free', 1000]]]

        self.config['roles']['B'].update(delay_mix=0., reverb_mix=0.)
        score.append(engine.start_voice('B', 16.02))
        for i, at in enumerate((16.05, 18.05)):
            score += engine.set_brightness('B', float(i), at)
            score.append([at+.7, ['n_set', 1001, 'noteSlot', i, 'noteFrequency', 440.,
                                  'noteHold', .5, 'noteTrigger', 1]])
        score += [[20., ['n_set', 1001, 'gate', 0]], [21., ['c_set', 0, 0]]]
        with tempfile.TemporaryDirectory() as tmp:
            play_scores({'voices': score}, {}, Path(tmp), render=True, blink=True)
            rate, audio = wavfile.read(Path(tmp)/'voices.wav')
        mono = audio.mean(axis=1) / 2**31
        chord, pipe = mono[:8*rate], mono[8*rate:16*rate]
        self.assertLess(abs(pipe[:int(.625*rate)]).max(), 1e-5)
        self.assertLess(abs(pipe[int(7.5*rate):]).max(), 1e-5)
        breath = pipe - chord
        sustain = slice(2*rate, 5*rate)
        fraction = breath[sustain].std() / chord[sustain].std()
        self.assertTrue(.01 < fraction < .10, fraction)
        onset = slice(round(.72*rate), round(1.1*rate))
        self.assertGreater(breath[onset].std() / chord[onset].std(), fraction)

        # A louder top end must still sound like a colour change on the same note.
        dark, bright = [mono[round(t*rate):round((t+.3)*rate)] for t in (16.8, 18.8)]
        self.assertLess(abs(20*np.log10(bright.std()/dark.std())), 4.)
        def upper_fraction(note):
            power = abs(np.fft.rfft(note * np.hanning(len(note))))**2
            return power[np.fft.rfftfreq(len(note), 1/rate) > 1200].sum() / power.sum()
        self.assertGreater(upper_fraction(bright), 2*upper_fraction(dark))


if __name__ == '__main__':
    unittest.main()
