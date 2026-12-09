import json
import math
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.sdd.alpha_brightness import AlphaObservation, AlphaScale
from src.sdd.association_check import load_processing
from src.sdd.duet_acquisition import ROLES
from src.sdd.duet_performance import DuetPerformance, ReplayComparison, live_duet
from src.sdd.performance import PerformanceEngine, load_performance_config


class DuetCalibrationIntegrationTests(unittest.TestCase):
    def test_continuous_alpha_reaches_the_preview_and_only_its_own_formal_voice(self):
        root = Path(__file__).resolve().parents[1]
        music = load_performance_config(root/'config/performance.json')
        duet = DuetPerformance(load_processing(root/'config/association_check.json'), music,
                               8, ReplayComparison(), sound=lambda *_: None, prompt=lambda *_, **__: None)
        for role in 'AB':
            duet.raw(0., dict(participant_id=role, sample_rate=250., channels=ROLES, units=['uV']*8,
                              samples=[[0.]*8], acquisition_quality=dict(mapped_sampled_at=[0.])))
        duet.alpha_scales = {'A': AlphaScale(4., 36.), 'B': AlphaScale(16., 144.)}
        duet._stage('alpha')
        duet._new_preview()
        for i, power in enumerate((1., 9., 16., 25., 49.)):
            duet.at = float(i)
            duet.signals['A'].posterior = AlphaObservation(duet.at, duet.at-1, power)
            duet._advance_preview({'alpha': ''})
        def colours():
            return [(msg[1], msg[3]) for _, msg in duet.messages if msg[0] == 'n_set'
                    and msg[2] == 'alphaBrightness']
        self.assertEqual(colours(), [(duet.preview_node, x) for x in (0., .25, .5, .75, 1.)])
        duet.messages.clear()
        duet.at = 5.
        duet._stage('performance')
        starts = duet.music_scheduler.start(duet.at)
        self.assertEqual([('continuousBrightness' in m, m[1]) for _, m in starts],
                         [(True, 'winterGround'), (True, 'winterBowedArp')])
        quality = {role: dict(energy=[1.]*6, eeg=dict.fromkeys(ROLES[:6], ''), amount=0., blink='', alpha='')
                   for role in 'AB'}
        for role in 'AB':
            duet.signals[role].posterior = AlphaObservation(5., 4., 25.)
        duet._advance_music(quality)
        self.assertEqual(colours(), [(1000, .75), (1001, .125)])
        duet.messages.clear()
        duet.at = 5.06
        duet.signals['A'].posterior = AlphaObservation(5.06, reason='posterior_saturation')
        quality['A']['alpha'] = 'posterior_saturation'
        duet.signals['B'].posterior = AlphaObservation(5.06, 4.06, 100.)
        duet._advance_music(quality)
        duet._advance_music(quality)
        self.assertEqual(colours(), [(1001, .75)])
        self.assertEqual(duet.engine.states['A'].brightness, .75)

    def test_only_latest_a_colour_waits_for_drift_while_b_keeps_changing(self):
        root = Path(__file__).resolve().parents[1]
        music = load_performance_config(root/'config/performance.json')
        engine = PerformanceEngine(music)
        engine.set_performance(True, 0.)
        engine.emit_voicing('A', 1.)
        engine.accept_blink('A', dict(event_id='A1', t=1., onset_t=1., valid=True), 1.)
        self.assertIsNotNone(engine.drift)
        for at, level in ((1.1, .23), (1.3, .67)):
            self.assertEqual(engine.set_brightness('A', level, at), [])
        self.assertEqual(engine.set_brightness('B', .34, 1.4), [[1.4, ['n_set', 1001, 'alphaBrightness', .34]]])
        deadline = engine.drift['handoff_at']
        self.assertEqual(engine.advance_blinks(deadline), [[deadline, ['n_set', 1000, 'alphaBrightness', .67]]])

    def test_tremble_exposes_a_new_notes_attack_and_returns_before_the_fastest_next_note(self):
        root = Path(__file__).resolve().parents[1]
        music = load_performance_config(root/'config/performance.json')
        del music['motive_arp']  # Archived sequential notes defer the next strike for the blink.
        music.update(note_interval_seconds=1.4,
                     note_envelope=dict(attack_limit_seconds=.16, release_limit_seconds=.75, release_ratio=.95))
        for age in (0., .032, .2):
            with self.subTest(age=age):
                engine = PerformanceEngine(music)
                engine.set_performance(True, 0.)
                engine.emit_voicing('B', 1.)
                at = 1.+age
                event = dict(event_id='test', t=at, onset_t=at, valid=True)
                messages = engine.accept_blink('B', event, at)
                expected_start = max(at, 1.+.075)
                self.assertAlmostEqual(messages[0][0], expected_start)
                self.assertAlmostEqual(engine.blinks[-1]['returns_at'], expected_start+.12)
                self.assertFalse(engine.play_b_note(expected_start+.1, True))
                self.assertTrue(engine.play_b_note(expected_start+.121, False))

    def test_eog_tuning_is_local_to_each_player_and_recomputed_from_rest(self):
        root = Path(__file__).resolve().parents[1]
        config = load_processing(root/'config/association_check.json')
        music = load_performance_config(root/'config/performance.json')
        duet = DuetPerformance(config, music, 8, ReplayComparison(), sound=lambda *_: None)
        # Give both roles identical input so only the configured sensitivity differs.
        baseline = np.tile([-20., -10., 0., 10., 20.], 500)
        scale = 1.4826*np.median(abs(baseline-np.median(baseline)))
        for role, enter_mad, exit_mad in [('A', 8., 3.), ('B', 3., 1.5)]:
            duet.raw(0., dict(participant_id=role, sample_rate=250., channels=ROLES,
                units=['uV']*8, samples=[[0.]*8], acquisition_quality=dict(mapped_sampled_at=[0.])))
            body = duet.signals[role].body['blink']
            body.baseline = list(baseline)
            body.freeze()
            np.testing.assert_allclose(body.bounds, [exit_mad*scale, enter_mad*scale])
            self.assertEqual(duet.signals[role].body['jaw'].config, config['association']['jaw'])
        self.assertEqual(config['association']['blink']['enter_mad'], 8.)

    def test_b_phone_press_in_same_tick_as_logging_does_not_stop_live(self):
        root = Path(__file__).resolve().parents[1]
        args = SimpleNamespace(confirm_live_hardware=True, stream_name_a='participant_A',
            stream_name_b='participant_B', source_id_a=None, source_id_b=None,
            association_config=root/'config/association_check.json',
            performance_config=root/'config/performance.json', seed=8, actions=None,
            synthetic_input=True, no_audio=False, duration=None)
        audio = Mock(last_reply=11.)
        audio.health.side_effect = lambda: audio.on_challenge('B')
        with tempfile.TemporaryDirectory() as tmp:
            take = Path(tmp)/'phone'
            with (patch('src.sdd.duet_audio.DuetAudio', return_value=audio),
                  patch('src.sdd.duet_performance.connect_inputs', return_value={}),
                  patch('src.sdd.mapping_audition.keypress', side_effect=['', 'q']),
                  patch('src.sdd.duet_performance.time.monotonic', side_effect=[10., 11., 11.01, 12., 12.01])):
                live_duet(args, take)
            rows = [json.loads(line) for line in (take/'records.jsonl').read_text(encoding='utf-8').splitlines()]
        challenge = next(row for row in rows if row['kind'] == 'challenge')
        tick = next(row for row in rows if row['kind'] == 'tick')
        self.assertEqual((challenge['t'], challenge['data']['actor']), (tick['t'], 'B'))
        self.assertEqual(next(row['data']['reason'] for row in rows if row['kind'] == 'stop'), 'operator')
        self.assertEqual(sorted(row['t'] for row in rows), [row['t'] for row in rows])

    def test_repeated_host_tick_logs_each_b_trigger_once(self):
        root = Path(__file__).resolve().parents[1]
        for legacy, expected_rows in ((False, 1), (True, 2)):
            recorder = ReplayComparison()
            duet = DuetPerformance(load_processing(root/'config/association_check.json'),
                load_performance_config(), 8, recorder, sound=lambda *_: None, legacy_note_log=legacy)
            duet.music_scheduler.start(1.)
            duet.at = 1.
            quality = {r: dict(energy=[1.]*6, eeg=dict.fromkeys(ROLES[:6], ''), amount=0., blink='', alpha='pending')
                       for r in 'AB'}
            duet._advance_music(quality)
            duet._advance_music(quality)
            self.assertEqual(sum(json.loads(row)['kind'] == 'b_note' for row in recorder.output), expected_rows)
            self.assertEqual(sum('noteTrigger' in message and message[-1] == 1
                                 for _, message in duet.messages), 1)

    def test_first_live_uses_preview_separation_and_still_requires_each_eye_segment(self):
        root = Path(__file__).resolve().parents[1]
        config = load_processing(root/'config/association_check.json')
        music = load_performance_config(root/'config/performance.json')
        for closed_power, missing_windows, expected in (
                (18.5, False, 'alpha'), (10.5, False, 'eyes'), (18.5, True, 'eyes')):
            with self.subTest(closed_power=closed_power, missing_windows=missing_windows):
                duet = DuetPerformance(config, music, 8, ReplayComparison(),
                                       sound=lambda *_: None, prompt=lambda *_, **__: None)
                eye = duet.eye
                for index, condition in enumerate(eye.phases):
                    start = index*12
                    # The two-second percentile ranges overlap in all three rounds.
                    values = [2, 10, 20] if condition == 'eyes_open' else [3, 18.5, 25]
                    if missing_windows and index == 5:
                        values = []
                    evidence = {name: [[2*i, 2*i+2, v] for i, v in enumerate(values)]
                                for name in (*ROLES[:6], 'alpha')}
                    eye.segments.append(dict(condition=condition, start_monotonic=start,
                        end_monotonic=start+12, evidence=evidence, valid_windows={'alpha': len(values)}))
                    power = 10 if condition == 'eyes_open' else closed_power
                    for offset in (2, 4, 6, 8):
                        duet.alpha_observations.append(AlphaObservation(start+offset+1, start+offset, power))
                eye.index = len(eye.phases)
                self.assertEqual(eye._summary()['status'], 'rejected')
                duet._finish_eyes()
                self.assertEqual(duet.stage, expected)

    def test_eog_baseline_finishes_before_first_bite_with_only_one_inlet(self):
        root = Path(__file__).resolve().parents[1]
        config = load_processing(root/'config/association_check.json')
        duet = DuetPerformance(config, load_performance_config(), 8, ReplayComparison(),
                               sound=lambda *_: None, prompt=lambda *_, **__: None)
        rate = 250.

        def raw(first, end):
            stamps = np.arange(first, end)/rate
            samples = np.column_stack([np.sin(2*math.pi*(2+index)*stamps) for index in range(8)])
            duet.raw(float(stamps[-1]), dict(participant_id='A', sample_rate=rate,
                channels=ROLES, units=['uV']*8, samples=samples,
                acquisition_quality=dict(mapped_sampled_at=stamps)))

        raw(0, 10)
        duet.stage = 'alpha'
        duet.action(.1, ' ')
        end = round((duet.stage_at+duet.eog_end)*rate)
        for first in range(25, end, 25):
            raw(first, min(first+25, end))
        blink = duet.signals['A'].body['blink']
        blink.freeze()
        self.assertEqual(blink.calibration_reason, '')
        self.assertIsNotNone(blink.bounds)
        self.assertIsNone(blink.pending)
        self.assertEqual(blink.events, [])
        self.assertEqual(duet._body_phases('A', duet.stage_at+duet.eog_end+.01),
                         ('calibration_bite', None))
        self.assertNotIn('B', duet.signals)
        duet._stage('ready')
        check_at = end/rate
        duet.action(check_at, 'v')
        for first in range(end, end+1050, 25):
            raw(first, first+25)
            duet.tick((first+24)/rate)
        checks = [json.loads(row)['data'] for row in duet.recorder.output if json.loads(row)['kind'] == 'eog_check']
        self.assertEqual(len(checks), 1)
        self.assertGreater(checks[0]['peak_uv'], 0.)
        self.assertEqual(checks[0]['enter_z'], blink.config['enter_mad'])
        self.assertAlmostEqual(checks[0]['peak_uv']/checks[0]['enter_uv'],
                               checks[0]['peak_z']/checks[0]['enter_z'])
        self.assertEqual(blink.events, [])
        self.assertFalse(duet.signals['A'].blink_enabled)
