"""Synthetic algorithm regressions, never participant validation evidence."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from src.sdd.association_check import (Protocol, SoundTransport, availability,
    announce_prompt, clip_replay_segments, load_processing, make_summary, montage_from_file,
    phase_plan, replay_segments, recompute_recording)
from src.sdd.association_features import AssociationProcessor, BodyProcessor
from src.sdd.audition_features import EnergyProcessor
from src.sdd.blink_protocol import blink_packet, validate_blink_packet
from src.sdd.mapping_audition import CheckVoice, fresh_alpha_check_output
from src.sdd.music_mapping import MusicMapping, load_config
from src.sdd.session_recorder import SessionRecorder

ROOT = Path(__file__).resolve().parents[1]


class AssociationTests(unittest.TestCase):
    def setUp(self):
        self.config = load_processing(ROOT/'config/association_check.json')

    def test_body_prompts_are_text_only_and_cancel_previous_speech(self):
        voice = MagicMock()
        with patch('builtins.print') as output:
            for name in ('blink', 'jaw'):
                marker = announce_prompt(name, 'prompt', voice)
                self.assertEqual(marker['voice_started'], 'disabled')
                self.assertIsNone(marker['voice_queued_at_monotonic'])
                self.assertIsNone(marker['voice_text'])
            self.assertEqual(output.call_count, 2)
        voice.say.assert_not_called()
        self.assertEqual(voice.cancel.call_count, 2)
        with patch('builtins.print'):
            marker = announce_prompt('alpha', 'prompt', voice)
        voice.say.assert_called_once()
        self.assertEqual(marker['voice_started'], 'unknown')

    def test_voice_cancel_stops_active_and_discards_queued_instructions(self):
        active, terminated = threading.Event(), threading.Event()
        process = MagicMock()
        process.poll.return_value = None
        process.returncode = 1
        def communicate(**kwargs):
            active.set()
            if not terminated.wait(2):
                raise AssertionError('active speech was not cancelled')
            return None, b''
        process.communicate.side_effect = communicate
        process.terminate.side_effect = terminated.set
        with patch('src.sdd.mapping_audition.subprocess.Popen', return_value=process) as launch:
            voice = CheckVoice()
            try:
                voice.say('active alpha prompt')
                self.assertTrue(active.wait(2))
                voice.say('stale queued prompt')
                voice.cancel()
            finally:
                terminated.set()
                voice.close()
            launch.assert_called_once()
            process.terminate.assert_called_once()
            self.assertFalse(voice.worker.is_alive())

    def test_replay_range_uses_original_raw_time_and_keeps_recording_boundaries(self):
        segments = [dict(check='blink', phase='first', start=20., end=24.),
                    dict(check='blink', phase='second', start=24., end=29.)]
        selected = clip_replay_segments(segments, 22., 4.)
        self.assertEqual([(s['start'], s['end']) for s in selected], [(22., 24.), (24., 26.)])
        self.assertEqual(segments[0]['start'], 20.)
        self.assertEqual(clip_replay_segments(segments, 30., 2.), [])
        self.assertEqual(clip_replay_segments(segments, 28., 20.)[0]['end'], 29.)
        for start, duration in ((-1., None), (float('nan'), None), (0., 0.), (0., float('inf'))):
            with self.assertRaises(ValueError):
                clip_replay_segments(segments, start, duration)


    def jaw(self, chunk):
        config = copy.deepcopy(self.config)
        config['association']['jaw'].update(settle_seconds=.1, minimum_valid_calibration_seconds=.5)
        processor = AssociationProcessor(config, 250)
        at = 0.
        for phase, seconds, amp in [('calibration_relax', 2, 1), ('calibration_bite', 2, 12),
                                     ('validation_relax_1', 1, 1), ('validation_bite_1', 1, 15)]:
            t = at+np.arange(round(250*seconds))/250
            x = np.zeros((len(t), 8))
            x[:, 7] = amp*np.sin(2*np.pi*61*t)
            processor.set_phase('jaw', phase, at)
            for begin in range(0, len(t), chunk):
                processor.add(x[begin:begin+chunk], t[begin:begin+chunk])
            at += seconds
        return processor


    def blink(self, chunk):
        config = copy.deepcopy(self.config)
        b = config['association']['blink']
        b.update(settle_seconds=.1, baseline_seconds=1, min_duration_seconds=.02)
        processor = AssociationProcessor(config, 250)
        processor.set_phase('blink', 'calibration_baseline', 0)
        t = np.arange(500)/250
        x = np.zeros((len(t), 8))
        x[:, 6] = np.sin(2*np.pi*2*t)+.2*np.sin(2*np.pi*7*t)
        for start in range(0, len(t), chunk):
            processor.add(x[start:start+chunk], t[start:start+chunk])
        processor.set_phase('blink', 'validation_single_1', 2)
        t = 2+np.arange(750)/250
        x = np.zeros((len(t), 8))
        x[:, 6] = np.sin(2*np.pi*2*t)+100*np.exp(-((t-2.6)/.06)**2)
        for start in range(0, len(t), chunk):
            processor.add(x[start:start+chunk], t[start:start+chunk])
        return processor


    def test_alpha_keeps_approved_processing_and_brightness(self):
        c = copy.deepcopy(self.config)
        c['analysis'].update(warmup_seconds=0, baseline_seconds=1, smoothing_seconds=.5)
        t = np.arange(250*6)/250
        x = np.zeros((len(t), 8))
        amplitude = 3+2*np.sin(2*np.pi*.5*t)
        x[:, 4] = amplitude*np.sin(2*np.pi*10*t)
        x[:, 5] = x[:, 4]
        expected = EnergyProcessor(c, 250, 'posterior_alpha')
        expected.add(x, t)
        actual = AssociationProcessor(c, 250)
        actual.set_phase('alpha', 'calibration_baseline', 0)
        for start in range(0, len(t), 113):
            actual.add(x[start:start+113], t[start:start+113])
        self.assertEqual(actual.alpha.rows, expected.rows)
        self.assertTrue(any(r['valid'] for r in actual.rows))
        sound = load_config(ROOT/'config/mapping_audition_brightness_contrast.json')
        r = MusicMapping('brightness', sound).update(.5, 0)
        self.assertEqual(sound['brightness_exponent'], 3)
        for i in range(4):
            self.assertAlmostEqual(r['controls'][f'musicGroup{i+1}'], sound['groups_low'][i]+.125*(sound['groups_high'][i]-sound['groups_low'][i]))

    def test_jaw_uses_active_calibration_and_is_chunk_invariant(self):
        a, b = self.jaw(1), self.jaw(137)
        self.assertEqual(a.rows, b.rows)
        self.assertEqual(a.bounds('jaw'), b.bounds('jaw'))
        self.assertGreater(a.bounds('jaw')[1], 5)
        high = [r for r in a.rows if r['phase'] == 'validation_bite_1' and r['valid']]
        self.assertGreater(high[-1]['amount'], .9)
        self.assertTrue(all(r['bounds_uv'] == a.bounds('jaw') for r in high))
        p = BodyProcessor('jaw', self.config['association']['jaw'], 250, 1000)
        p.relax = [1.]*100; p.active = [1.01]*100
        p.freeze()
        self.assertIsNone(p.bounds)
        self.assertIn('degenerate', p.calibration_reason)
        phases = [phase for phase, _ in phase_plan('jaw', self.config)]
        self.assertIn('transfer_normal_reading', phases)
        self.assertIn('transfer_emphasized_reading', phases)

    def test_blink_produces_one_candidate_per_waveform(self):
        a, b = self.blink(1), self.blink(173)
        self.assertEqual(a.rows, b.rows)
        self.assertEqual(a.events, b.events)
        valid = [e for e in a.events if e['valid']]
        self.assertEqual(len(valid), 1)
        self.assertGreater(valid[0]['peak_uv'], 8)
        c = copy.deepcopy(self.config['association']['blink'])
        c.update(settle_seconds=0, min_duration_seconds=.1, max_duration_seconds=.2)
        p = BodyProcessor('blink', c, 250, 1000)
        p.baseline = list(np.sin(np.arange(2500)))
        p.freeze()
        # Bypass only filtering here to exercise the event state machine.
        p.filter.process = lambda chunk: np.asarray(chunk)
        for i in range(300):
            value = 20.+np.sin(i) if 70 <= i < 220 else np.sin(i)
            p.add_sample(value, i/250, 'validation_single_1')
        self.assertEqual(len(p.events), 1)
        self.assertEqual(p.events[0]['reason'], 'duration_too_long')

    def test_rolling_blink_threshold_recovers_after_electrode_gain_drifts(self):
        c = copy.deepcopy(self.config['association']['blink'])
        c.update(settle_seconds=.25, baseline_seconds=2., min_duration_seconds=.02)
        p = BodyProcessor('blink', c, 250, 180000)
        for at in np.arange(4*250)/250:
            p.add_sample(30000+20*np.sin(2*np.pi*2*at), at, 'calibration_baseline')
        p.freeze()
        seed = p.bounds[1]
        for at in 4+np.arange(16*250)/250:
            gain = np.interp(at, [4., 10.], [20., .25])
            dc = 30000+50*(at-4)
            blink = 8*np.exp(-((at-15)/.06)**2)-8*np.exp(-((at-18)/.06)**2)
            p.add_sample(dc+gain*np.sin(2*np.pi*2*at)+blink, at, 'validation_single_1')
        valid = [event for event in p.events if event['valid']]
        self.assertEqual(len(valid), 2)
        np.testing.assert_allclose([event['t'] for event in valid], [15., 18.], atol=.25)
        self.assertTrue(all(e['thresholds_uv'][1] < seed/20 and e['peak_z'] >= c['enter_mad'] for e in valid))
        self.assertTrue(all(e['peak_uv'] < 12 for e in valid))

    def test_body_calibration_ignores_constant_electrode_offset(self):
        for name in ('blink', 'jaw'):
            with self.subTest(name=name):
                reference = BodyProcessor(name, self.config['association'][name], 250, 180000)
                shifted = BodyProcessor(name, self.config['association'][name], 250, 180000)
                for i in range(250*18):
                    at = i/250
                    phase = ('calibration_baseline' if name == 'blink' else
                             'calibration_relax' if at < 12 else 'calibration_bite')
                    frequency = 2 if name == 'blink' else 61
                    amplitude = 2 if at < 12 or name == 'blink' else 15
                    value = amplitude*np.sin(2*np.pi*frequency*at)
                    reference.add_sample(value, at, phase)
                    shifted.add_sample(value-172500, at, phase)
                reference.freeze()
                shifted.freeze()
                self.assertIsNotNone(reference.bounds)
                np.testing.assert_allclose(shifted.bounds, reference.bounds, atol=1e-7)
                np.testing.assert_allclose([r['filtered_uv'] for r in shifted.rows],
                                           [r['filtered_uv'] for r in reference.rows], atol=1e-7)
                self.assertEqual(shifted.events, reference.events)
                # Saturation uses original raw, and recovery starts a new origin.
                shifted.add_sample(-190000, 18., phase)
                self.assertIsNone(shifted.filter_origin)
                shifted.add_sample(-160000, 18.004, phase)
                self.assertEqual(shifted.filter_origin, -160000)
                self.assertEqual(shifted.filtered[-1], 0.)
                for i in range(2, shifted.step):
                    shifted.add_sample(-160000, 18.+i/250, phase)
                self.assertEqual(shifted.rows[-1]['reason'], 'saturation')
                shifted.reset()
                self.assertIsNone(shifted.filter_origin)

    def test_bad_or_disconnected_body_channels_never_control_sound(self):
        p = AssociationProcessor(self.config, 250)
        for name in ('blink', 'jaw'):
            p.set_phase(name, 'calibration_baseline' if name == 'blink' else 'calibration_relax', 0)
            t = np.arange(2500)/250
            p.add(np.zeros((len(t), 8)), t)
            p.body[name].freeze()
            self.assertIsNone(p.bounds(name))
            self.assertFalse(any(r['valid'] for r in p.rows if r['input'] == name))
        self.assertEqual(p.events, [])
        result = availability(np.zeros((750, 8)), self.config, ['blink', 'jaw'])
        self.assertIn('CH7 flatline', result['blink'])
        self.assertIn('CH8 flatline', result['jaw'])
        p = self.jaw(100)
        blink_filter = p.body['blink'].filter
        old_bounds = p.bounds('jaw')
        self.assertIsNotNone(old_bounds)
        p.add(np.zeros((1, 8)), [10])
        self.assertIsNone(p.bounds('jaw'))
        self.assertIs(p.body['blink'].filter, blink_filter)
        self.assertEqual(p.resets[-1]['reason'], 'timestamp_gap')
        self.assertFalse(p.latest('jaw')['valid'])
        p.add(np.full((100, 8), np.nan), 10+np.arange(1, 101)/250)
        self.assertFalse(p.latest('jaw')['valid'])

    def test_short_formal_gap_recovers_without_losing_jaw_calibration(self):
        p = self.jaw(100)
        bounds = p.bounds('jaw')
        p.set_phase('jaw', 'validation_relax_2', 6.12)
        t = 6.12+np.arange(250)/250
        x = np.zeros((len(t), 8))
        x[:, 7] = np.sin(2*np.pi*61*t)
        p.add(x, t)
        self.assertEqual(len(p.gaps), 1)
        self.assertAlmostEqual(p.gaps[0]['duration_seconds'], .124, places=3)
        self.assertEqual(p.resets, [])
        self.assertEqual(p.bounds('jaw'), bounds)
        self.assertTrue(any(r['reason'] == 'timestamp_gap_recovery' for r in p.rows))
        self.assertTrue(p.latest('jaw')['valid'])

    def test_short_blink_gap_cancels_pending_event_and_rearms_after_recovery(self):
        p = self.blink(173)
        bounds = p.bounds('blink')
        prior = len(p.events)
        t = 5.12+np.arange(250)/250
        x = np.zeros((len(t), 8))
        x[:, 6] = 2*np.sin(2*np.pi*2*t)+120*np.exp(-((t-5.2)/.045)**2)
        p.add(x, t)
        self.assertEqual(len(p.gaps), 1)
        self.assertEqual(p.bounds('blink'), bounds)
        self.assertEqual(len(p.events), prior)
        self.assertTrue(p.latest('blink')['valid'])

    def test_sound_events_require_valid_unique_fresh_candidates(self):
        with patch('src.sdd.mapping_audition.start_receiver', return_value=(MagicMock(), MagicMock(), 57120, 57130)), \
             patch('src.sdd.association_check.OrganismControlSender'):
            s = SoundTransport(Path('.'), load_config(), 'test')
            s.process.poll.return_value = None
            s.update('blink', 0, 0, 0, 0)
            c = self.config
            event = dict(event_id='one', valid=True, t=0)
            self.assertIsNotNone(s.event(event, c, 0, 0, 0))
            self.assertIsNone(s.event(event, c, .1, 0, .1))
            self.assertIsNone(s.event(dict(event, event_id='rejected', valid=False), c, .1, 0, .1))
            self.assertEqual(s.event_seq, 1)
            self.assertEqual(sum('event' in r for r in s.controls), 1)
            # Independent continuous owner always leaves other controls fixed.
            blink_controls = s.controls[0]['controls']
            reference = MusicMapping('colour', load_config()).update(0, 0)['controls']
            self.assertEqual(blink_controls, reference)
        p = blink_packet('s', 'e', 1, .1, self.config['association']['blink']['envelope'])
        self.assertTrue(validate_blink_packet(p))
        for kwargs in ({'seen': {'e'}}, {'last_seq': 1}, {'session': 'other'}):
            with self.assertRaises(ValueError):
                validate_blink_packet(p, **kwargs)
        for index, value in ((0, 1), (4, .6), (5, float('nan')), (7, 0)):
            bad = list(p); bad[index] = value
            with self.assertRaises(ValueError):
                validate_blink_packet(bad)

    def test_recording_inputs_and_replay_boundaries(self):
        p = self.jaw(100)
        markers = [dict(check='jaw', phase='validation_bite_1', action='start', sample_t=5.),
                   dict(check='jaw', phase='validation_bite_1', action='end', sample_t=30.)]
        segments = replay_segments(p, markers, ['jaw', 'blink'],
            {'jaw': {'status': 'INCOMPLETE'}, 'blink': {'status': 'UNAVAILABLE'}}, 6.)
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]['end'], 6.)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'montage.json'
            data = dict(confirmed=True, enabled_channels=['CH7'], positions={'CH7':'actual EOG placement'},
                reference='actual reference', bias='actual bias', units='uV', raw_stream=True)
            path.write_text(json.dumps(data))
            self.assertEqual(montage_from_file(path, ['blink']), data)
            with self.assertRaisesRegex(ValueError, 'CH8'):
                montage_from_file(path, ['jaw'])
            out = Path(d)/'check'; out.mkdir()
            evidence = out/'records.jsonl'; evidence.write_text('original')
            self.assertNotEqual(fresh_alpha_check_output(out), out)
            self.assertEqual(evidence.read_text(), 'original')
        from src.sdd.mapping_audition import main
        with patch('src.sdd.mapping_audition.start_receiver') as receiver, patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                main(['--association-check','all','--mode','manual','--check-output','unused',
                      '--duration','24'])
            receiver.assert_not_called()

    def test_live_recording_recomputes_and_loss_never_completes(self):
        p = self.jaw(200)
        protocol = Protocol(['jaw'], self.config)
        protocol.phase_index = len(protocol.plans['jaw'])-1
        protocol.enter(0, 0)
        protocol.advance(.5, .5, True, p)
        protocol.advance(2, 2, False, p)
        self.assertTrue(protocol.done)
        self.assertEqual(protocol.status['jaw']['status'], 'INCOMPLETE')
        protocol.advance(1000, 1000, True, p)
        self.assertEqual(protocol.status['jaw']['status'], 'INCOMPLETE')
        from src.sdd.association_check import run_association
        for lose_stream in (False, True):
            c = copy.deepcopy(self.config)
            c['association'].update(preflight_seconds=.2, outage_seconds=.5)
            j = c['association']['jaw']
            j.update(settle_seconds=.1, relax_seconds=1., bite_seconds=.5, rest_seconds=.5,
                calibration_repeats=1, minimum_valid_calibration_seconds=.25,
                validation_repeats=1, read_seconds=.5)
            clock = SimpleNamespace(t=200., bite=False, sent=0)
            original_enter = Protocol.enter
            def enter(protocol, now, sample_t):
                original_enter(protocol, now, sample_t)
                clock.bite = 'bite' in protocol.phase
            class Inlet:
                index = 0
                closed = False
                def flush(self): pass
                def close_stream(self): self.closed = True
                def pull_chunk(self, **kwargs):
                    if lose_stream and clock.sent > 0:
                        return [], []
                    stamps = 100+np.arange(self.index, self.index+25)/250
                    self.index += 25
                    x = np.zeros((len(stamps), 8))
                    x[:, 7] = (12 if clock.bite else 1)*np.sin(2*np.pi*61*stamps)
                    return x.tolist(), stamps.tolist()
            class Sound:
                controls = []
                port = 57120
                server_port = 57130
                def __init__(self, *args): self.controls = []
                def cancel(self, **kwargs): pass
                def update(self, check, amount, sample_at, now, sample_t):
                    clock.sent += 1
                    result = MusicMapping('colour', load_config()).update(amount, now)
                    row = dict(check=check, sample_t=sample_t, smoothed_amount=amount, controls=result['controls'])
                    self.controls.append(row)
                    return row
                def close(self): pass
            @dataclass
            class Metadata:
                synthetic_test: bool = True
            inlet = Inlet()
            with tempfile.TemporaryDirectory() as d:
                out = Path(d)/'unit-test-only'
                args = SimpleNamespace(alpha_check_output=None, invitation=False, render_all=False,
                    actions=None, check_output=out, mode='live', start=None, duration=None,
                    check_seconds=None, inspect=False, montage='test', session=None, once=False,
                    diagnostic=False, association_config='test', association_check='jaw', stream_name='test')
                def sleep(seconds): clock.t += .1
                with patch('src.sdd.association_check.load_processing', return_value=c), \
                     patch('src.sdd.association_check.montage_from_file', return_value={'synthetic_test':True}), \
                     patch('src.sdd.mapping_audition.connect_live', return_value=(inlet, Metadata(), 250., 0.)), \
                     patch('src.sdd.mapping_audition.CheckVoice') as voice, \
                     patch.object(Protocol, 'enter', enter), \
                     patch('src.sdd.mapping_audition.keypress', return_value=None), \
                     patch('src.sdd.association_check.SoundTransport', Sound), \
                     patch('src.sdd.association_check.time.monotonic', side_effect=lambda: clock.t), \
                     patch('src.sdd.association_check.time.sleep', side_effect=sleep), \
                     patch.dict('sys.modules', {'pylsl':SimpleNamespace(local_clock=lambda:100+max(0, inlet.index-1)/250+.01)}), \
                     patch('builtins.print'):
                    run_association(args, load_config())
                voice.assert_not_called()
                summary = json.loads((out/'association_check_summary.json').read_text(encoding='utf-8'))
                self.assertEqual(summary['checks']['jaw']['status'], 'INCOMPLETE' if lose_stream else 'COMPLETE')
                self.assertFalse(inlet.closed)  # no explicit close_stream() error log
                if not lose_stream:
                    _, replay, _, status = recompute_recording(out, ['jaw'], self.config)
                    self.assertEqual(status['jaw']['status'], 'COMPLETE')
                    self.assertEqual(replay.bounds('jaw'), summary['checks']['jaw']['calibration_range'])
                    records = [json.loads(line) for line in (out/'records.jsonl').read_text(encoding='utf-8').splitlines()]
                    recorded = [row['data'] for row in records if row['kind'] == 'association_feature']
                    self.assertEqual(len(recorded), len(replay.rows))
                    for live, offline in zip(recorded, replay.rows):
                        self.assertEqual(live['valid'], offline['valid'])
                        self.assertEqual(live['phase'], offline['phase'])
                        self.assertAlmostEqual(live['rms_uv'], offline['rms_uv'], places=8)


if __name__ == '__main__':
    unittest.main()
