import copy
import json
import math
from pathlib import Path
import unittest

from src.sdd.performance import (PerformanceEngine, diagnostic_score,
                                 energy_probabilities, load_performance_config,
                                 selection_replay, PerformanceScheduler, RateClock, speed_score)
from src.sdd.music_mapping import hz


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.config = load_performance_config()
        self.config['note_interval_seconds'] = .8
        self.engine = PerformanceEngine(self.config)

    def test_b_fastest_notes_allow_independent_long_tails(self):
        self.assertGreater(self.config['note_release_seconds'], 3)
        self.engine.states['B'].speed = 5
        self.assertEqual(len(self.engine.advance(0)), 3)
        self.assertEqual(self.engine.advance(.19), [])
        self.assertEqual(len(self.engine.advance(.2)), 3)
        self.engine.states['B'].speed = 6
        with self.assertRaises(ValueError):
            self.engine.advance(.4)

    def test_state_and_output_isolation(self):
        b = copy.deepcopy(self.engine.states['B'])
        messages = self.engine.set_group('A', 2, 4)
        messages += self.engine.set_brightness('A', 'bright', 4)
        self.assertEqual(self.engine.states['B'], b)
        self.assertTrue(all(row[1][1] == 1000 for row in messages))
        self.engine.states['A'].features['energy'] = 9
        self.engine.states['A'].pending_target['group'] = 3
        self.assertEqual(self.engine.states['B'].features, {})
        self.assertEqual(self.engine.states['B'].pending_target, {})

    def test_b_order_and_group_change_on_next_note(self):
        expected = self.config['groups_B'][0]
        for i, note in enumerate(expected):
            messages = self.engine.advance(i*.8)
            self.assertAlmostEqual(messages[0][1][4], hz(note))
            self.assertEqual(messages[-1][1][-2:], ['noteTrigger', 1])
        self.assertEqual(self.engine.set_group('B', 3, 2.5), [])
        messages = self.engine.advance(3.2)
        self.assertAlmostEqual(messages[0][1][4], hz(self.config['groups_B'][3][0]))
        self.assertEqual(self.engine.advance(3.21), [])

    def test_a_changes_banks_without_restarting_life_and_b_clock_survives(self):
        self.engine.advance(0)
        messages = self.engine.set_group('A', 3, .4)
        self.assertFalse(any('gate' in row[1] or 's_new' in row[1] for row in messages))
        self.assertEqual(messages[-1][1][-2:], ['noteTrigger', 0])
        self.assertEqual(len(self.engine.advance(.8)), 3)
        # Stalls do not replay a backlog of notes.
        self.assertEqual(len(self.engine.advance(20)), 3)
        with self.assertRaises(ValueError):
            self.engine.advance(19)

    def test_score_covers_high_register_and_fixed_pitch_brightness(self):
        score = diagnostic_score(self.config)
        self.assertEqual(sum(row[1][0] == 's_new' for row in score), 2)
        high = [row[1][4] for row in score if row[1][0] == 'n_setn'
                and row[1][1] == 1001 and str(row[1][2]).startswith('voiceFrequencies')]
        self.assertGreater(max(high), 1000)
        self.assertEqual(score, diagnostic_score(self.config))
        # Brightness contains only spectrum weights, never pitch or level.
        message = self.engine.set_brightness('A', 'bright', 1)[0][1]
        self.assertEqual(message, ['n_setn', 1000, 'musicGroups', 4,
                                   *self.config['brightness_bright']])



class SpeedTests(unittest.TestCase):
    def run_clock(self, jaw, duration=16):
        scheduler = PerformanceScheduler(load_performance_config())
        notes = []
        for step in range(duration*100+1):
            at = step/100
            for role in ('A', 'B'):
                scheduler.update(role, [0]*6, [True]*6, jaw)
            notes.extend(at for _, message in scheduler.advance(at)
                         if message[0] == 'n_set' and message[1] == 1001 and 'noteTrigger' in message)
        return scheduler, notes

    def test_endpoints_and_five_second_group_clock(self):
        for jaw, a_times, note_period in ((0, [0,8,16], .8), (1, list(range(0,17,2)), .2)):
            scheduler, notes = self.run_clock(jaw)
            self.assertEqual([row['t'] for row in scheduler.decisions if row['participant_id']=='A'], a_times)
            self.assertEqual([row['t'] for row in scheduler.decisions if row['participant_id']=='B'], [0,5,10,15])
            self.assertAlmostEqual(notes[1]-notes[0], note_period)

    def test_rate_update_preserves_phase_and_smooths_speed(self):
        clock = RateClock(1.25)
        clock.tick(0, 1.25)
        self.assertFalse(clock.tick(.4, 1.25))
        phase = clock.phase
        self.assertFalse(clock.tick(.4, 5))
        self.assertEqual(clock.phase, phase)
        self.assertFalse(clock.tick(.41, 5))
        self.assertGreater(clock.rate, 1.25)
        self.assertLess(clock.rate, 5)
        self.assertTrue(clock.tick(.65, 5))

    def test_empty_input_waits_for_initialization_and_stall_never_bursts(self):
        scheduler = PerformanceScheduler(load_performance_config())
        scheduler.update('B', [0]*6, [False]*6, 1)
        self.assertEqual(scheduler.advance(0), [])
        scheduler.update('B', [0]*6, [True]*6, 1)
        self.assertEqual(len(scheduler.advance(20)), 3)
        self.assertEqual(len(scheduler.advance(40)), 3)
        self.assertEqual(scheduler.advance(40), [])
        with self.assertRaises(ValueError):
            scheduler.advance(39)

    def test_invalid_jaw_holds_speed_and_participants_are_independent(self):
        scheduler = PerformanceScheduler(load_performance_config())
        scheduler.update('A', [0]*6, [True]*6, 1)
        scheduler.update('B', [0]*6, [True]*6, 0)
        scheduler.advance(0)
        scheduler.update('A', [0]*6, [True]*6, None)
        scheduler.advance(1)
        self.assertEqual(scheduler.engine.states['A'].speed, .5)
        self.assertEqual(scheduler.engine.states['B'].speed, 1.25)

    def test_input_refresh_does_not_emit_select_or_reset_clock(self):
        scheduler = PerformanceScheduler(load_performance_config())
        scheduler.update('B', [0]*6, [True]*6, 0)
        scheduler.advance(0)
        for step in range(1, 8):
            scheduler.update('B', [step]*6, [True]*6, 0)
            self.assertEqual(scheduler.advance(step*.1), [])
        self.assertEqual(len(scheduler.decisions), 1)
        self.assertEqual(len(scheduler.advance(.8)), 3)

    def test_score_uses_same_synth_spectrum_and_gain_for_both_jaw_inputs(self):
        config = load_performance_config()
        rows = [dict(t=step/20, valid=True, amount=1) for step in range(480)]
        fast, _, _ = speed_score(config, rows)
        slow, _, _ = speed_score(config, rows, fixed_jaw=0)
        controls = lambda score: [row for row in score if row[1][0] == 's_new' or 'musicGroups' in row[1]]
        self.assertEqual(controls(fast), controls(slow))
        self.assertEqual(sum(row[1][0]=='s_new' for row in fast), 2)
        self.assertGreater(len(fast), len(slow))


class EnergySelectionTests(unittest.TestCase):
    def setUp(self):
        self.config = load_performance_config()
        path = Path(__file__).resolve().parents[1] / 'config/performance_selection_fixture.json'
        self.fixture = json.loads(path.read_text(encoding='utf-8'))

    def test_mask_excludes_invalid_high_values_and_keeps_valid_zero(self):
        energy = [1, .9, 1e308, None, None, 0]
        valid = [True, True, False, False, False, False]
        probabilities = energy_probabilities(energy, valid, 2)
        self.assertAlmostEqual(probabilities[0] / probabilities[1], math.exp(.2))
        self.assertEqual(probabilities[2:], [0] * 4)
        valid[-1] = True
        probabilities = energy_probabilities(energy, valid, 2)
        self.assertAlmostEqual(sum(probabilities), 1)
        self.assertGreater(probabilities[-1], 0)
        self.assertEqual(probabilities[2:5], [0] * 3)

    def test_softmax_stability_and_input_validation(self):
        valid = [True, True, True, False, False, False]
        self.assertEqual(energy_probabilities([1e308, 1e308, -1e308, None, None, None], valid, 1e300),
                         [.5, .5, 0, 0, 0, 0])
        probabilities = energy_probabilities([1e308, 1e308, -1e308, None, None, None], valid, 5e-309)
        self.assertAlmostEqual(probabilities[0] / probabilities[2], math.e)
        for energy, flags, beta in (([0] * 8, valid, 2), ([0] * 6, [1] * 6, 2),
                                    ([math.nan] * 6, valid, 2), ([0] * 6, valid, 0)):
            with self.subTest(energy=energy, flags=flags, beta=beta), self.assertRaises(ValueError):
                energy_probabilities(energy, flags, beta)

    def test_empty_selection_waits_and_does_not_consume_either_random_stream(self):
        engine = PerformanceEngine(self.config, selection_seed=8)
        reference = PerformanceEngine(self.config, selection_seed=8)
        empty = dict(energy=[None] * 6, valid=[False] * 6)
        for role in ('A', 'B'):
            messages, decision = engine.select_group(role, at=0, **empty)
            self.assertEqual(messages, [])
            self.assertIsNone(decision['selected_channel'])
            self.assertEqual(decision['probabilities'], [0] * 6)
            self.assertIsNone(engine.states[role].group)
        self.assertEqual(engine.advance(0), [])
        for role in ('A', 'B'):
            frame = self.fixture['checkpoints'][role]['initial']
            self.assertEqual(engine.select_group(role, at=1, **frame),
                             reference.select_group(role, at=1, **frame))
        for at in (2, 3):
            engine.select_group('A', at=at, **self.fixture['checkpoints']['A']['switch'])
        messages, skipped = engine.select_group('B', at=4, **empty)
        self.assertEqual(messages, [])
        self.assertIsNone(skipped['selected_channel'])
        self.assertEqual(skipped['previous_channel'], 1)
        frame = self.fixture['checkpoints']['B']['switch']
        self.assertEqual(engine.select_group('B', at=5, **frame),
                         reference.select_group('B', at=5, **frame))

    def test_b_same_draw_continues_but_new_group_starts_on_the_next_note(self):
        engine = PerformanceEngine(self.config, selection_seed=8)
        only_first = [True, False, False, False, False, False]
        only_fifth = [False, False, False, False, True, False]
        energy = [0] * 6
        messages, decision = engine.select_group('B', energy=energy, valid=only_first, at=0)
        self.assertEqual(messages, [])
        self.assertEqual(decision['selected_channel'], 1)
        self.assertAlmostEqual(engine.advance(0)[0][1][4], hz(self.config['groups_B'][0][0]))
        engine.select_group('B', energy=energy, valid=only_first, at=1)
        self.assertAlmostEqual(engine.advance(1.4)[0][1][4], hz(self.config['groups_B'][0][1]))
        messages, decision = engine.select_group('B', energy=energy, valid=only_fifth, at=2)
        self.assertEqual(messages, [])
        self.assertEqual(decision['selected_channel'], 5)
        self.assertEqual(engine.advance(2.7), [])
        self.assertAlmostEqual(engine.advance(2.8)[0][1][4], hz(self.config['groups_B'][4][0]))
        self.assertIsNone(engine.states['A'].group)

    def test_comparison_keeps_timing_and_every_non_pitch_control_fixed(self):
        trace = selection_replay(self.config, 'duet', self.fixture)
        self.assertEqual(trace, selection_replay(self.config, 'duet', self.fixture))
        self.assertEqual(trace['seed'], 8)
        self.assertEqual([(row['t'], row['participant_id'], row['selected_channel'])
                          for row in trace['selections']],
                         [(.03, 'A', 1), (.04, 'B', 1), (4.04, 'A', 2), (12.04, 'B', 5)])
        before, after = trace['score_before'], trace['score']
        self.assertEqual(len(before), len(after))
        changed = []
        for (before_t, before_message), (after_t, after_message) in zip(before, after):
            self.assertEqual(before_t, after_t)
            if before_message != after_message:
                self.assertEqual(before_message[:4], after_message[:4])
                self.assertTrue(after_message[2].startswith('voiceFrequencies'))
                changed.append((after_t, after_message[1]))
        self.assertEqual(changed[:2], [(4.04, 1000), (12.64, 1001)])

    def test_replay_routes_no_voicing_until_a_valid_group_exists(self):
        self.fixture['checkpoints']['A']['initial']['valid'] = [False] * 6
        self.fixture['checkpoints']['A']['switch']['valid'] = [False] * 6
        self.fixture['checkpoints']['B']['initial']['valid'] = [False] * 6
        score = selection_replay(self.config, 'duet', self.fixture)['score']
        frequencies = [(at, message[1]) for at, message in score
                       if message[0] == 'n_setn' and message[2].startswith('voiceFrequencies')]
        self.assertEqual(frequencies[0], (12.04, 1001))
        self.assertTrue(all(node == 1001 for _, node in frequencies))
        self.assertFalse(any(message == ['n_set', 1000, 'transportAlive', 1] for _, message in score))


if __name__ == '__main__':
    unittest.main()
