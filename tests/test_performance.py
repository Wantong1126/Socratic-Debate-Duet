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

    def blink(self, event_id, at, *, onset=None, valid=True):
        return self.engine.accept_a_blink(dict(event_id=event_id, t=at,
            onset_t=at-.1 if onset is None else onset, valid=valid,
            reason='' if valid else 'duration_too_short'), at)

    def test_drift_route_defers_only_a_and_applies_latest_targets_after_return(self):
        self.engine.set_performance(True, 1.)
        group = self.engine.voicing('A')
        commands = self.blink('first', 2.)
        event = self.engine.blinks[-1]
        steps = event['steps']
        self.assertEqual([row['at'] for row in steps], [2, 2.125, 2.25, 2.375, 2.5])
        self.assertEqual([row['midi'] for row in steps], [group,
            [45, 48, 52, 55], [43, 45, 48, 52], [45, 48, 52, 55], group])
        for i, voice in enumerate(steps):
            writes = [msg for t, msg in commands if t == voice['at'] and msg[1] == voice['node']]
            self.assertEqual([msg[0] for msg in writes], ['n_setn']*3)
            self.assertEqual(writes[0][4:8], list(map(hz, voice['midi'])))
            if i:
                self.assertIn([voice['at'], ['n_set', steps[i-1]['node'], 'gate', 0]], commands)
        self.assertEqual(self.engine.set_group('A', 1, 2.1), [])
        self.assertEqual(self.engine.set_group('A', 4, 2.2), [])
        self.assertEqual(self.engine.set_brightness('A', 'bright', 2.2), [])
        self.assertEqual(self.engine.set_brightness('A', 'normal', 2.3), [])
        self.assertEqual(self.engine.states['A'].group, 0)
        self.assertTrue(all(msg[1] == 1001 for _, msg in self.engine.advance(2.25)))
        applied = self.engine.advance(2.5)
        self.assertEqual(event['applied_target'], dict(group=4, brightness='normal', at=2.5))
        self.assertEqual(self.engine.states['A'].group, 4)
        self.assertEqual(steps[-1]['released_at'], 2.58)
        for t, msg in applied:
            if msg[1] == 1000:
                self.assertEqual(t, 2.5)
            else:
                self.assertEqual(msg, ['n_set', steps[-1]['node'], 'gate', 0])

    def test_drift_gate_rejects_old_invalid_and_repeated_candidates(self):
        self.assertEqual(self.blink('early', .8), [])
        self.engine.set_performance(True, 1.)
        self.assertEqual(self.blink('crossing', 1.1, onset=.95), [])
        self.assertEqual(self.blink('bad', 1.2, valid=False), [])
        self.assertEqual(self.engine.accept_a_blink(dict(event_id='old', t=1.3,
            onset_t=1.2, valid=True), 1.9), [])
        self.assertTrue(self.blink('first', 2.))
        self.assertEqual(self.blink('first', 2.1), [])
        self.assertEqual(self.blink('second', 2.49), [])
        self.assertTrue(self.blink('fresh', 2.5))
        self.assertEqual(self.blink('second', 3.1), [])
        self.assertEqual([e['reason'] for e in self.engine.blinks], [
            'outside_performance', 'outside_performance', 'duration_too_short',
            'stale_or_invalid_time', '', 'duplicate', 'drift_refractory', '', 'duplicate'])

    def test_dense_drift_voices_preserve_b_score_and_release_their_own_nodes(self):
        audit = []
        events = [dict(event_id=str(i), valid=True, t=16.2+i*.5, onset_t=16.1+i*.5)
                  for i in range(15)]
        score = diagnostic_score(self.config, candidates=events, audit=audit)
        b_messages = lambda rows: [row for row in rows if row[1][1] == 1001]
        self.assertEqual(b_messages(score), b_messages(diagnostic_score(self.config)))
        self.assertTrue(all(event['accepted'] for event in audit))
        voices = [voice for event in audit for voice in event['steps']]
        self.assertEqual(len({voice['node'] for voice in voices}), 75)
        for voice in voices:
            updates = [row for row in score if row[1][1] == voice['node']]
            pitches = [row for row in updates if row[1][2] == 'frequencies']
            self.assertEqual([row[0] for row in pitches], [voice['at']])
            self.assertEqual(updates[-1], [voice['released_at'], ['n_set', voice['node'], 'gate', 0]])
        self.assertGreater(sum(voice['at'] <= 22.2 < voice['released_at'] + 6 for voice in voices), 60)


if __name__ == '__main__':
    unittest.main()
