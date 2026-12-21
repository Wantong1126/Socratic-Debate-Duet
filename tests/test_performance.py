import copy
from collections import Counter
import json
import math
from pathlib import Path
import unittest

from src.sdd.performance import (PerformanceEngine, blink_acceptance, diagnostic_score, drift_route,
                                 energy_probabilities, load_performance_config,
                                 selection_replay, PerformanceScheduler, RateClock, speed_score,
                                 bowed_vibraphone_bank)
from src.sdd.music_mapping import hz

# These suites exercise the saved pre-handoff policies, including overlapping morphs.
from src.sdd.performance import load_performance_config as load_current_config


def load_performance_config(*args, **kwargs):
    config = load_current_config(*args, **kwargs)
    config.pop('chord_update', None)
    config.pop('a_blink_voicing', None)
    config.get('motive_arp', {}).pop('phrase_selection', None)
    return config



def archived_sequential_config():
    """Playback contract for sessions recorded before the regional score."""
    config = load_performance_config()
    del config['motive_arp']
    config['alpha_brightness_mode'] = 'two_state_preview'
    config['blink'].pop('b_minimum_note_age_seconds', None)
    config.update(note_interval_seconds=1.4, note_crossfade_seconds=.04, master_energy=.55,
                  note_envelope=dict(attack_limit_seconds=.35, release_limit_seconds=2.2, release_ratio=2.5))
    config['groups_B'] = [[69,72,76,79], [72,76,79,81], [74,76,81,84],
                          [76,79,81,86], [67,74,79,81], [69,76,79,84]]
    return config


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.config = archived_sequential_config()
        self.config['note_interval_seconds'] = .8
        self.engine = PerformanceEngine(self.config)

    def test_b_sends_current_interval_only_at_note_onset(self):
        self.assertEqual(self.engine.advance(0)[-1][1][-4:], ['noteInterval', .8, 'noteTrigger', 1])
        self.engine.states['B'].speed = 5
        self.assertEqual(self.engine.advance(.79), [])
        self.assertEqual(self.engine.advance(.8)[-1][1][-4:], ['noteInterval', .2, 'noteTrigger', 1])
        self.assertEqual(self.engine.advance(.99), [])
        self.assertEqual(self.engine.advance(1.)[-1][1][-4:], ['noteInterval', .2, 'noteTrigger', 1])
        self.engine.states['B'].speed = 6
        with self.assertRaises(ValueError):
            self.engine.advance(1.2)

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

    def test_a_delay_control_is_independent_of_reverb_and_output(self):
        config = load_performance_config(Path(__file__).resolve().parents[1]/'config/performance.json')
        message = PerformanceEngine(config).start_voice('A', 0)[1]
        controls = dict(zip(message[5::2], message[6::2]))
        self.assertEqual(controls['delayMix'], 0)
        self.assertEqual(controls['reverbMix'], .19)
        self.assertEqual(controls['reverbTime'], 3.5)
        self.assertEqual(controls['chordRelease'], 2.2)
        self.assertEqual(controls['cutoffHz'], 2200)
        self.assertEqual(controls['resonanceQ'], .9)
        self.assertEqual(controls['chordSlotGain'], .8)
        self.assertEqual(controls['normalizeChord'], 1)
        self.assertEqual(controls['chordEqRq'], 1.8)
        self.assertEqual(controls['chordEqDb'], -4)
        self.assertEqual(controls['delayHighpassHz'], 220)
        self.assertEqual(controls['reverbHighpassHz'], 240)
        self.assertEqual(controls['voicingCrossfade'], 1.3)
        self.assertEqual(controls['chordAttack'], 2)
        self.assertEqual(controls['outputTrim'], 17.)
        self.assertEqual(controls['rolePeakLimit'], .42)
        self.assertEqual(controls['pipeMix'], config['roles']['A']['pipe_mix'])
        self.assertEqual(controls['pipeAir'], config['roles']['A']['pipe_air'])
        self.assertNotIn('bowedLevelComp', controls)
        self.assertNotIn('echoStability', controls)
        b = PerformanceEngine(config).start_voice('B', 0)[1]
        self.assertNotIn('delayMix', b)
        self.assertNotIn('normalizeChord', b)
        b_controls = dict(zip(b[5::2], b[6::2]))
        self.assertEqual(b_controls['resonanceQ'], 1.1)
        self.assertNotIn('pipeMix', b_controls)
        self.assertNotIn('pipeAir', b_controls)
        self.assertEqual(b_controls['bowedLevelComp'], config['roles']['B']['bowed_level_compensation'])
        self.assertEqual(b_controls['echoStability'], config['roles']['B']['echo_stability'])

    def test_saved_winter_profiles_do_not_acquire_new_synth_controls(self):
        config = load_current_config()
        for role, keys in [('A', ('pipe_mix', 'pipe_air')), ('B', ('bowed_level_compensation', 'echo_stability'))]:
            for key in keys:
                del config['roles'][role][key]
        engine = PerformanceEngine(config)
        for role in 'AB':
            message = engine.start_voice(role, 0, silent_start=True)[1]
            self.assertTrue({'pipeMix', 'pipeAir', 'bowedLevelComp', 'echoStability'}.isdisjoint(message))

    def test_rejects_invalid_role_patch_controls(self):
        import tempfile

        for key, value in (('slot_gain', 1.1), ('eq_rq', 0), ('eq_db', 1),
                           ('delay_highpass_hz', float('nan')), ('reverb_highpass_hz', 0),
                           ('resonance_q', .2), ('normalize_chord', 1),
                           ('pipe_air', -0.1), ('pipe_mix', 1.1)):
            config = copy.deepcopy(self.config)
            config['roles']['A'][key] = value
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)/'invalid.json'
                path.write_text(json.dumps(config), encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_performance_config(path)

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


class BowedVibraphoneTests(unittest.TestCase):
    def test_selected_source_changes_only_b_and_keeps_its_existing_controls(self):
        root = Path(__file__).resolve().parents[1]
        selected = load_performance_config(root/'config/performance.json')
        previous = copy.deepcopy(selected)
        previous['roles']['B']['timbre'] = 'woodwind'
        before, after = PerformanceEngine(previous), PerformanceEngine(selected)
        self.assertEqual(before.start_voice('A', 0), after.start_voice('A', 0))
        old_b, new_b = before.start_voice('B', 0)[1], after.start_voice('B', 0)[1]
        self.assertEqual(new_b[1], 'winterBowedArp')
        expected = old_b.copy()
        expected[1] = new_b[1]
        del expected[expected.index('woodwind'):expected.index('woodwind')+2]
        self.assertEqual(expected, new_b)
        for at in (0., .8, 1.4, 2.8):
            self.assertEqual(before.advance(at), after.advance(at))
        self.assertEqual(before.set_brightness('B', .75, 3), after.set_brightness('B', .75, 3))

    def test_recordings_with_the_old_sources_still_select_their_own_synth(self):
        for timbre in ('winter', 'woodwind'):
            config = archived_sequential_config()
            config['roles']['B']['timbre'] = timbre
            message = PerformanceEngine(config).start_voice('B', 0)[1]
            self.assertEqual(message[1], 'performanceFieldB')
            self.assertEqual('woodwind' in message, timbre == 'woodwind')
        del config['roles']['B']['timbre']
        self.assertEqual(PerformanceEngine(config).start_voice('B', 0)[1][1], 'performanceFieldB')

    def test_selected_recordings_are_shipped_with_their_measured_roots(self):
        import hashlib
        import numpy as np
        from scipy.io import wavfile

        bank = bowed_vibraphone_bank()
        np.testing.assert_allclose([root for _, root, _ in bank], [220, 392, 880], rtol=.002)
        directory = bank[0][2].parent
        manifest = json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['license'], 'CC0-1.0')
        for (_, _, path), sample in zip(bank, manifest['samples']):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), sample['sha256'])
            rate, audio = wavfile.read(path)
            self.assertEqual(rate, 44100)
            self.assertEqual(audio.ndim, 1)
            self.assertTrue(np.isfinite(audio).all())
            self.assertGreater(np.sqrt(np.mean(audio**2)), .1)
            self.assertGreater(len(audio)/rate, 2.7)



class BlinkTests(unittest.TestCase):
    def setUp(self):
        self.config = archived_sequential_config()
        self.config['note_interval_seconds'] = .8
        self.engine = PerformanceEngine(self.config)

    def blink(self, role, event_id, at, *, onset=None, confirmed=None, valid=True):
        return self.engine.accept_blink(role, dict(event_id=event_id, t=at if confirmed is None else confirmed,
            onset_t=at-.01 if onset is None else onset, valid=valid, reason='' if valid else 'quality'), at)

    def test_exact_guide_route_and_pitch_classes_for_every_chord(self):
        self.assertEqual(drift_route(self.config['groups_A'][0]), [
            [41,45,48,52,55], [40,41,43,45,48], [36,40,41,43,45],
            [40,41,43,45,48], [41,45,48,52,55]])
        doubled = [45, 52, 57, 60]
        for chord in [*self.config['groups_A'], doubled]:
            with self.subTest(chord=chord):
                route = drift_route(chord)
                self.assertEqual(route, route[::-1])
                self.assertEqual(route[0], chord)
                self.assertGreater(min(route[0]), min(route[1]))
                self.assertGreater(min(route[1]), min(route[2]))
                for step in route:
                    self.assertEqual(Counter(n % 12 for n in step), Counter(n % 12 for n in chord))
                    self.assertTrue(all(self.config['frequency_range_hz'][0] <= hz(n)
                                        <= self.config['frequency_range_hz'][1] for n in step))

    def test_a_queues_latest_target_and_b_keeps_playing(self):
        self.engine.emit_voicing('A', .02)
        self.engine.set_performance(True, .03)
        self.engine.advance(.04)
        score = self.blink('A', 'first', .75)
        event = self.engine.blinks[-1]
        self.assertEqual([row['at'] for row in event['steps']], [.75,.875,1.,1.125,1.25])
        for index, step in enumerate(event['steps']):
            pitch, weights, strike = [msg for at, msg in score if at == step['at']]
            self.assertEqual(pitch[:2], ['n_setn', 1000])
            self.assertEqual(pitch[4:], [*map(hz, step['midi']), *([65.41]*(6-len(step['midi'])))])
            self.assertEqual(weights[:2], ['n_setn', 1000])
            self.assertEqual(strike[4:10], ['driftStep', 1, 'driftAttack', .02, 'driftFocus', int(index < 4)])
            self.assertEqual('driftLowest' in strike, index == 2)
        self.assertEqual(self.engine.set_group('A', 2, .8), [])
        b_note = self.engine.advance(.84)
        self.assertEqual(b_note[0][1][4], hz(72))
        self.assertTrue(all(msg[1] == 1001 for _, msg in b_note))
        self.assertEqual(self.engine.set_brightness('A', 'bright', 1.1), [])
        self.assertEqual(self.engine.set_group('A', 3, 1.25), [])
        self.assertEqual(self.engine.states['A'].group, 0)
        self.assertEqual(self.engine.advance(1.25), [])
        self.assertEqual(self.engine.states['A'].event_state, 'idle')
        resumed = self.engine.advance(1.29)
        self.assertEqual(event['applied_target'], dict(group=3, brightness='bright', at=1.29))
        self.assertEqual(event['steps'][-1]['midi'], self.config['groups_A'][0])
        self.assertTrue(all(at == 1.29 and 'driftStep' not in msg for at, msg in resumed))
        self.assertEqual(self.engine.states['A'].group, 3)

    def test_rejects_previous_phase_duplicate_stale_and_refractory(self):
        self.engine.emit_voicing('A', .01)
        self.assertEqual(self.blink('A', 'pre', .45), [])
        self.engine.set_performance(True, .5)
        self.assertEqual(self.blink('A', 'crossing', .55, onset=.49), [])
        self.assertEqual(self.blink('A', 'bad', .6, valid=False), [])
        self.assertEqual(self.blink('A', 'late', 1.8, onset=.6, confirmed=.7), [])
        self.assertTrue(self.blink('A', 'first', 2.))
        self.assertEqual(self.blink('A', 'first', 2.1), [])
        self.assertEqual(self.blink('A', 'second', 2.49), [])
        self.assertTrue(self.blink('A', 'third', 2.5))
        self.assertEqual(self.blink('A', 'second', 3.2), [])
        self.assertEqual([event['reason'] for event in self.engine.blinks], [
            'outside_performance', 'outside_performance', 'quality', 'stale_or_invalid_time', '',
            'duplicate', 'refractory', '', 'duplicate'])

    def test_b_uses_the_sounding_note_group_and_returns_before_next_note(self):
        self.engine.set_performance(True, 0.)
        for at in (0., .8, 1.6):
            self.engine.advance(at)
        self.engine.set_group('B', 3, 2.2)
        commands = self.blink('B', 'B1', 2.35)
        event = self.engine.blinks[-1]
        self.assertEqual(event['midi'], [76, 72, 76])
        self.assertEqual(event['group'], 0)
        self.assertEqual(commands, [[2.35, ['n_set', 1001, 'trembleFrequency', hz(72),
                                            'trembleDuration', .12, 'trembleFade', .02, 'trembleTrigger', 1]]])
        self.assertEqual(self.engine.advance(2.4), [])
        self.assertEqual(self.blink('B', 'B2', 2.4), [])
        self.assertEqual(self.engine.blinks[-1]['reason'], 'refractory')
        self.assertEqual(self.engine.advance(event['returns_at'])[0][1][4], hz(76))
        self.assertEqual(self.engine.states['B'].group, 3)
        self.assertEqual(self.engine.states['B'].note_position, 1)

    def test_b_wraps_below_lowest_chord_tone_and_respects_range(self):
        self.engine.set_performance(True, 0.)
        self.engine.advance(.05)
        self.assertTrue(self.blink('B', 'low', .3))
        self.assertEqual(self.engine.blinks[-1]['midi'], [69,67,69])
        self.config['frequency_range_hz'] = [430,1400]
        self.assertEqual(self.blink('B', 'out-of-range', .6), [])
        self.assertEqual(self.engine.blinks[-1]['reason'], 'neighbor_outside_range')

    def test_b_prefers_the_lower_note_already_in_its_voicing(self):
        self.engine.set_performance(True, 0.)
        self.engine.set_group('B', 5, 0.)  # A4, E5, G5, C6
        self.engine.advance(0.)
        self.engine.advance(.8)
        self.assertTrue(self.blink('B', 'middle', .95))
        self.assertEqual(self.engine.blinks[-1]['midi'], [76,69,76])

    def test_dense_a_events_reuse_the_same_voice_and_keep_latest_group(self):
        self.engine.emit_voicing('A', .03)
        self.engine.set_performance(True, .04)
        score = self.blink('A', 0, 1.)
        self.assertEqual(self.engine.set_group('A', 1, 1.1), [])
        for index in range(1, 15):
            score += self.blink('A', index, 1+index*.5)
        self.assertTrue(all(msg[1] == 1000 for _, msg in score))
        self.assertEqual(sum('driftStep' in msg for _, msg in score), 75)
        self.assertEqual(self.engine.states['A'].group, 0)
        self.engine.advance(self.engine.blinks[-1]['handoff_at'])
        self.assertEqual(self.engine.states['A'].group, 1)

    def test_acceptance_scores_use_two_groups_and_include_b_notes_during_a_drift(self):
        scores, trace = blink_acceptance(archived_sequential_config())
        self.assertEqual(list(scores), ['A_drift', 'B_tremble', 'AB_blink'])
        for events in trace['events'].values():
            self.assertEqual({event['group'] for event in events}, {0, 3})
            self.assertTrue(all(e['source'] == 'manual' for e in events))
        ab_notes = [at for at, msg in scores['AB_blink']
                    if msg[:2] == ['n_set', 1001] and msg[-2:] == ['noteTrigger', 1]]
        self.assertIn(4.24, ab_notes)
        self.assertIn(11.24, ab_notes)


class SpeedTests(unittest.TestCase):
    def run_clock(self, jaw, duration=16):
        scheduler = PerformanceScheduler(archived_sequential_config())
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
        scheduler = PerformanceScheduler(archived_sequential_config())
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
        self.assertAlmostEqual(scheduler.engine.states['B'].speed, 60/60)

    def test_input_refresh_does_not_emit_select_or_reset_clock(self):
        scheduler = PerformanceScheduler(archived_sequential_config())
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


class PerformanceHealthTests(unittest.TestCase):
    off = [False] * 6
    first = [True, False, False, False, False, False]
    last = [False, False, False, False, False, True]

    def setUp(self):
        config = archived_sequential_config()
        config.pop('b_body_controls_during_a_hold')
        self.scheduler = PerformanceScheduler(config)
        self.engine = self.scheduler.engine
        self.start = self.scheduler.start(0)

    def tick(self, at, a, b, jaw=(0, 0), eog=(True, True)):
        for role, mask, amount, eye in zip(('A', 'B'), (a, b), jaw, eog):
            self.scheduler.update(role, [0, None, None, None, None, 0], mask, amount,
                                  eog_valid=eye)
        return [message for _, message in self.scheduler.advance(at)]

    def blink(self, role, at, onset=None):
        return self.scheduler.accept_blink(role, dict(event_id=str(at), valid=True,
            onset_t=at-.1 if onset is None else onset, t=at), at)

    def test_shared_hold_b_mute_and_fresh_recovery(self):
        self.assertEqual(self.tick(0, self.off, self.first), [])
        self.assertEqual(self.scheduler.mode, {'A': 'waiting', 'B': 'waiting'})
        self.assertEqual(self.scheduler.decisions, [])
        self.assertTrue(all(msg[1][msg[1].index('chordEnabled')+1] == 0
                            for msg in self.start if msg[1][0] == 's_new'))
        self.assertEqual(self.tick(.1, self.first, self.off)[0][1], 1000)
        self.assertIsNone(self.engine.states['B'].group)
        self.tick(.2, self.first, self.first)
        self.assertEqual(self.scheduler.mode, {'A': 'normal', 'B': 'normal'})
        self.assertEqual(self.engine.last_b_note[2], 0)
        held = self.tick(1, self.off, self.last, jaw=(1, 1))
        self.assertEqual(self.scheduler.mode, {'A': 'hold', 'B': 'hold'})
        self.assertEqual([msg[1] for msg in held], [1001]*3)
        self.assertEqual(self.engine.last_b_note[2], 0)
        self.assertEqual(self.engine.states['B'].speed, 1.25)
        self.assertEqual(len(self.scheduler.decisions), 2)
        self.assertEqual(self.blink('B', 1.2), [])
        self.assertEqual(self.engine.blinks[-1]['reason'], 'performance_hold')
        self.assertEqual(self.tick(2, self.off, self.off), [['n_set', 1001, 'sensorMuted', 1]])
        self.assertEqual(self.tick(8, self.last, self.off)[0][1], 1000)
        self.assertEqual(self.engine.states['A'].group, 5)
        self.assertEqual(self.scheduler.mode, {'A': 'normal', 'B': 'muted'})
        self.assertEqual(self.tick(10, self.last, self.last)[0], ['n_set', 1001, 'sensorMuted', 0])
        self.assertEqual(self.engine.last_b_note,
                         (10, self.engine.config['groups_B'][5][0], 5))
        self.assertEqual(self.tick(10, self.last, self.last), [])
        self.assertEqual(self.scheduler.decisions[-1]['probabilities'], [0, 0, 0, 0, 0, 1])
        self.assertEqual(self.blink('B', 10.1, onset=9.99), [])
        self.assertEqual(self.engine.blinks[-1]['reason'], 'before_quality_recovery')

    def test_active_gestures_return_and_local_quality_is_independent(self):
        self.tick(0, self.first, self.first, jaw=(1, 0))
        drift = self.blink('A', .2)
        self.assertEqual(len(drift), 15)
        self.engine.set_group('A', 5, .23)
        self.assertTrue(self.blink('B', .24))
        muted = self.tick(.25, self.off, self.off)
        self.assertEqual(muted, [])
        self.assertEqual(self.tick(.37, self.off, self.off), [['n_set', 1001, 'sensorMuted', 1]])
        self.tick(.8, self.off, self.off)
        self.assertEqual(self.engine.states['A'].group, 0)
        self.assertEqual(self.engine.blinks[0]['steps'][-1]['midi'],
                         self.engine.blinks[0]['steps'][0]['midi'])
        self.assertEqual(len(self.engine.blinks[0]['applied_target']), 1)
        self.tick(1, self.first, self.first, jaw=(None, 0), eog=(False, True))
        self.assertEqual(self.engine.states['A'].speed, .5)
        self.assertEqual(self.blink('A', 1.2), [])
        self.assertEqual(self.engine.blinks[-1]['reason'], 'invalid_eog')
        self.assertTrue(self.blink('B', 1.21))
        self.tick(2, self.first, self.first, jaw=(None, 0))
        self.assertEqual(self.blink('A', 2.02, onset=1.99), [])
        self.assertTrue(self.blink('A', 2.2))


class EnergySelectionTests(unittest.TestCase):
    def setUp(self):
        self.config = load_performance_config()
        path = Path(__file__).resolve().parents[1] / 'config/performance_selection_fixture.json'
        self.fixture = json.loads(path.read_text(encoding='utf-8'))

    def test_each_a_channel_selects_and_sends_its_complete_floating_chord(self):
        from src.sdd.duet_acquisition import ROLES

        expected = {
            'F3': ('Fmaj9', [41, 45, 48, 52, 55]),
            'F4': ('F#m11', [42, 45, 49, 52, 56, 59]),
            'C3': ('Cm(add9)', [48, 51, 55, 62]),
            'C4': ('Csus2/G', [43, 48, 50, 55]),
            'P3': ('Cmaj7(#11)', [48, 52, 55, 59, 66]),
            'P4': ('A7sus4(add13)', [45, 50, 55, 64, 66]),
        }
        root = Path(__file__).resolve().parents[1]
        for profile in ('performance.json',):
            config = load_performance_config(root/'config'/profile)
            engine = PerformanceEngine(config, selection_seed=8)
            for index, channel in enumerate(ROLES[:6]):
                with self.subTest(profile=profile, channel=channel):
                    name, notes = expected[channel]
                    self.assertEqual(config['group_names_A'][index], name)
                    messages, decision = engine.select_group('A', energy=[0.]*6,
                        valid=[i == index for i in range(6)], at=index)
                    self.assertEqual(decision['selected_channel'], index+1)
                    self.assertEqual(engine.voicing('A'), notes)
                    self.assertEqual(messages[0][1][4:], [*map(hz, notes), *([65.41]*(6-len(notes)))])
                    self.assertEqual(messages[1][1][4:], [*([1.]*len(notes)), *([0.]*(6-len(notes)))])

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
        self.config = archived_sequential_config()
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

    def test_a_same_selection_records_decision_without_retrigger_and_accepts_brightness(self):
        config = load_performance_config(Path(__file__).resolve().parents[1]/'config/performance.json')
        engine = PerformanceEngine(config, selection_seed=8)
        only_c4 = [False, False, False, True, False, False]
        first, _ = engine.select_group('A', energy=[0]*6, valid=only_c4, at=0)
        self.assertEqual(len(first), 3)
        bank, chord = engine.states['A'].bank, engine.last_a_chord
        for at in (2., 4., 8.):
            messages, event = engine.select_group('A', energy=[0]*6, valid=only_c4, at=at)
            self.assertEqual((event['previous_channel'], event['selected_channel']), (4, 4))
            self.assertEqual(messages, [])
            self.assertEqual((engine.states['A'].bank, engine.last_a_chord), (bank, chord))
        self.assertEqual(engine.set_brightness('A', 1., 8.1),
                         [[8.1, ['n_set', 1000, 'alphaBrightness', 1.]]])
        # Each drift step is deliberately retriggered; returning to the same
        # pending group needs no sixth strike after the restored fifth step.
        engine.set_performance(True, 8.2)
        drift = engine.accept_blink('A', dict(event_id='eye', onset_t=8.3, t=8.4, valid=True), 8.4)
        self.assertEqual(sum('driftStep' in msg for _, msg in drift), 5)
        self.assertEqual(engine.set_group('A', 3, 8.5), [])
        self.assertEqual(engine.advance_blinks(9.), [])
        self.assertEqual(engine.last_a_chord, chord)

    def test_comparison_keeps_timing_and_every_non_voicing_control_fixed(self):
        self.config = archived_sequential_config()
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
                self.assertTrue(after_message[2].startswith(('voiceFrequencies', 'voiceWeights')))
                if after_message[2].startswith('voiceFrequencies'):
                    changed.append((after_t, after_message[1]))
        self.assertEqual(changed[:2], [(4.04, 1000), (12.64, 1001)])

    def test_replay_routes_no_voicing_until_a_valid_group_exists(self):
        self.config = archived_sequential_config()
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
