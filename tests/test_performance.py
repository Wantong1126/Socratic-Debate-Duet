import copy
import unittest

from src.sdd.performance import (PerformanceEngine, diagnostic_score,
                                 load_performance_config)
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


if __name__ == '__main__':
    unittest.main()
