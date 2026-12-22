import copy
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
import weakref
from unittest.mock import patch

import numpy as np

from src.sdd.duet_acquisition import ParticipantInput, connect_inputs, run_acquisition, ROLES
from src.sdd.duet_calibration import EyeCalibration
from src.sdd.mapping_audition import main
from tests.test_live_eeg import FakeStream


def config():
    c = tomllib.loads(Path('config/live_eeg.toml').read_text(encoding='utf-8'))
    c['analysis'].update(window_seconds=.5, warmup_seconds=.25, baseline_seconds=1)
    return c


def samples(seconds=3, scale=1):
    t = np.arange(round(seconds*250))/250
    x = np.column_stack([scale*(10*np.sin(2*np.pi*(8+i)*t)+
        np.sin(2*np.pi*30*t)) for i in range(8)])
    return x, t


class Clock:
    def __init__(self): self.now = 100.
    def __call__(self): return self.now
    def sleep(self, _): self.now += .25


class DuetInputTests(unittest.TestCase):
    def test_independent_energy_quality_and_gap_reset(self):
        a, b = [ParticipantInput(p, config(), 250) for p in ('A', 'B')]
        x, t = samples()
        a.add(x, t)
        b.add(x*3, t)
        np.testing.assert_allclose(np.asarray(b.latest['energy_uv2'])/
                                   a.latest['energy_uv2'], 9, rtol=.001)
        before_b = copy.deepcopy(b.latest)
        broken = x.copy()
        broken[:, 0] = 0
        broken[:, 6] = np.nan
        a.add(broken, t+4)
        self.assertEqual(a.resets, 1)
        self.assertEqual(a.latest['quality']['F3'], 'flatline')
        self.assertEqual(a.latest['quality']['vertical_EOG'], 'nonfinite')
        self.assertEqual(a.latest['quality']['P4'], '')
        self.assertEqual(b.latest, before_b)
        self.assertEqual(b.resets, 0)
        self.assertEqual(b.status(8)['reason'], 'stale_or_future_samples')
        # A gap restarts settling/window history, without touching B.
        a.add(x[:1], [10])
        self.assertIsNone(a.latest)
        self.assertEqual(a.resets, 2)

    def test_atomic_binding_rejects_duplicate_ambiguous_and_conflicting_units(self):
        from src import window_engine as lsl
        a, b = FakeStream(), FakeStream('second', 'board-B', 'uid-B')
        with patch.object(lsl, 'list_openbci_lsl', return_value=[a, b]), \
                patch.object(lsl, 'StreamInlet') as inlet:
            with self.assertRaisesRegex(ValueError, 'different physical'):
                connect_inputs({'A': 'board-A', 'B': 'board-A'})
            inlet.assert_not_called()
        with patch.object(lsl, 'list_openbci_lsl', return_value=[a, a]), \
                patch.object(lsl, 'StreamInlet') as inlet:
            with self.assertRaisesRegex(RuntimeError, 'Multiple matching'):
                connect_inputs({'A': 'board-A'})
            inlet.assert_not_called()
        b.as_xml = lambda: '<info><desc><channels><channel><unit>volts</unit></channel></channels></desc></info>'
        with patch.object(lsl, 'list_openbci_lsl', return_value=[a, b]), \
                patch.object(lsl, 'StreamInlet') as inlet:
            inlet.return_value.time_correction.return_value = .2
            with self.assertRaisesRegex(ValueError, 'units conflict'):
                connect_inputs({'A': 'board-A', 'B': 'board-B'})
            inlet.return_value.close_stream.assert_not_called()

    def test_separate_inlet_clock_maps_and_failure_cleanup(self):
        from src import window_engine as lsl
        a, b = FakeStream(), FakeStream('second', 'board-B', 'uid-B')
        from unittest.mock import MagicMock
        inlets = [MagicMock(), MagicMock()]
        inlets[0].time_correction.return_value = .1
        inlets[1].time_correction.return_value = -.2
        with patch.object(lsl, 'list_openbci_lsl', return_value=[b, a]), \
                patch.object(lsl, 'StreamInlet', side_effect=inlets), \
                patch('pylsl.local_clock', return_value=90):
            connections = connect_inputs({'A': 'board-A', 'B': 'board-B'}, clock=lambda: 100)
        self.assertAlmostEqual(connections['A']['clock_offset'], 10.1)
        self.assertAlmostEqual(connections['B']['clock_offset'], 9.8)
        self.assertEqual(connections['A']['metadata']['source_id'], 'board-A')
        inlet_refs = []

        class StartupInlet:
            def __init__(self, stream, **_):
                self.source_id = stream.source_id()
                inlet_refs.append(weakref.ref(self))

            def time_correction(self, **_):
                if self.source_id == 'board-B':
                    raise RuntimeError('lost')
                return .1

        with patch.object(lsl, 'list_openbci_lsl', return_value=[a, b]), \
                patch.object(lsl, 'StreamInlet', side_effect=StartupInlet), \
                patch('pylsl.local_clock', return_value=90):
            with self.assertRaisesRegex(RuntimeError, 'lost'):
                connect_inputs({'A': 'board-A', 'B': 'board-B'})
        self.assertEqual(len(inlet_refs), 2)
        for ref in inlet_refs:
            self.assertIsNone(ref())

    def test_stock_gui_shared_source_id_selects_by_name_and_disables_ambiguous_recovery(self):
        from src import window_engine as lsl
        a = FakeStream('participant_A', 'openbcigui', 'uid-A')
        b = FakeStream('participant_B', 'openbcigui', 'uid-B')
        with patch.object(lsl, 'list_openbci_lsl', return_value=[b, a]), \
                patch.object(lsl, 'StreamInlet') as inlet, \
                patch('pylsl.local_clock', return_value=90):
            with self.assertRaisesRegex(RuntimeError, 'Multiple matching'):
                connect_inputs({'A': 'openbcigui', 'B': 'openbcigui'})
            inlet.assert_not_called()
            inlet.return_value.time_correction.return_value = 0
            connections = connect_inputs({'A': {'stream_name': 'participant_A'},
                                          'B': {'stream_name': 'participant_B'}}, clock=lambda: 100)
            self.assertEqual(connections['A']['metadata']['uid'], 'uid-A')
            self.assertEqual(connections['B']['metadata']['uid'], 'uid-B')
            self.assertTrue(all(call.kwargs['recover'] is False for call in inlet.call_args_list))

    def test_live_gui_names_without_underscore_and_exact_priority(self):
        from src import window_engine as lsl
        a = FakeStream('participantA', 'openbcigui', 'uid-A')
        b = FakeStream('participantB', 'openbcigui', 'uid-B')
        bindings = {role: {'stream_name': 'participant_'+role} for role in 'AB'}
        with patch.object(lsl, 'list_openbci_lsl', return_value=[b, a]) as streams, patch.object(lsl, 'StreamInlet') as inlet:
            inlet.return_value.time_correction.return_value = 0
            live = connect_inputs(bindings, allow_missing=True)
            self.assertEqual([live[r]['metadata']['uid'] for r in 'AB'], ['uid-A', 'uid-B'])
            streams.return_value = [a, FakeStream('participant_A', 'openbcigui', 'exact')]
            live = connect_inputs(bindings, allow_missing=True)
            self.assertEqual(list(live), ['A'])
            self.assertEqual(live['A']['metadata']['uid'], 'exact')

    def test_existing_entrypoint_live_recording_and_same_input_replay(self):
        c, clock = config(), Clock()
        x, t = samples()

        class Inlet:
            def __init__(self, scale): self.index, self.scale = 0, scale
            def pull_chunk(self, **_):
                begin, end = self.index, min(self.index+125, len(t))
                self.index = end
                # Deliberately different original clock domains on the boards.
                return (x[begin:end]*self.scale).tolist(), (t[begin:end]+10*self.scale).tolist()

        scales = {'A': 1, 'B': 3}
        inlets = {p: Inlet(scale) for p, scale in scales.items()}
        inlet_refs = [weakref.ref(inlet) for inlet in inlets.values()]
        connections = {p: dict(inlet=i, metadata=dict(nominal_srate=250, source_id=p),
                              clock_offset=100-10*i.scale, lsl_correction=0)
                       for p, i in inlets.items()}
        del inlets
        live_result, replay_result = {}, {}
        with tempfile.TemporaryDirectory() as tmp, patch('sys.stdout', new_callable=io.StringIO), \
                patch('src.sdd.mapping_audition.keypress', return_value=None):
            live, replay = Path(tmp)/'live', Path(tmp)/'replay'
            def live_run(args, _):
                live_result.update(run_acquisition(args, c, clock=clock, sleep=clock.sleep))
            with patch('src.sdd.duet_acquisition.connect_inputs', return_value=connections) as connect, \
                    patch('src.sdd.duet_acquisition.run_acquisition', side_effect=live_run):
                main(['--performance', '--acquire-only', '--mode', 'live', '--duration', '4',
                      '--confirm-live-hardware', '--stream-name-a', 'participant_A', '--stream-name-b', 'participant_B',
                      '--acquisition-output', str(live)])
            self.assertEqual(connect.call_args.args[0], {'A': {'stream_name': 'participant_A'},
                                                        'B': {'stream_name': 'participant_B'}})
            for ref in inlet_refs:
                self.assertIsNone(ref())
            rows = [json.loads(line) for line in (live/'records.jsonl').read_text().splitlines()]
            raw = [r for r in rows if r['kind'] == 'raw']
            self.assertEqual({r['data']['participant_id'] for r in raw}, {'A', 'B'})
            for p in ('A', 'B'):
                restored = [sample for r in raw if r['data']['participant_id'] == p for sample in r['data']['samples']]
                np.testing.assert_equal(restored, x*scales[p])
            replay_clock = Clock()
            def replay_run(args, _):
                replay_result.update(run_acquisition(args, c, clock=replay_clock, sleep=replay_clock.sleep))
            with patch('src.sdd.duet_acquisition.run_acquisition', side_effect=replay_run):
                main(['--performance', '--acquire-only', '--mode', 'replay', '--session', str(live),
                      '--acquisition-output', str(replay)])
            for p in ('A', 'B'):
                self.assertEqual(live_result[p].latest, replay_result[p].latest)
                self.assertEqual(live_result[p].sample_count, len(t))

    def test_single_participant_does_not_require_peer_and_nonfinite_clock_is_rejected(self):
        p = ParticipantInput('B', config(), 250)
        x, t = samples()
        p.add(x, t)
        self.assertEqual(p.status(t[-1])['reason'], '')
        p.add(x[:1], [np.nan])
        self.assertEqual(p.status(t[-1])['reason'], 'invalid_sample_clock')
        self.assertIsNone(p.latest)

    def test_timing_quality_is_separate_from_channel_quality(self):
        p = ParticipantInput('A', config(), 250)
        x, t = samples()
        p.add(x, t*1.5)
        self.assertEqual(p.latest['timing_quality'], 'sample_rate_mismatch')
        self.assertTrue(all(v == '' for v in p.latest['quality'].values()))

    def test_single_live_peer_absent_and_missing_samples_are_saved(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        clock, inlet = Clock(), MagicMock()
        x, _ = samples(.25)
        x[0, 6] = np.nan
        inlet.pull_chunk.side_effect = [(x.tolist(), list(np.arange(len(x))/250+100)),
                                       ([], [])]
        connection = dict(B=dict(inlet=inlet, metadata=dict(nominal_srate=250), clock_offset=0))
        with tempfile.TemporaryDirectory() as tmp, patch('sys.stdout', new_callable=io.StringIO), \
                patch('src.sdd.mapping_audition.keypress', return_value=None), \
                patch('src.sdd.duet_acquisition.connect_inputs', return_value=connection):
            args = SimpleNamespace(mode='live', duration=.5, confirm_live_hardware=True,
                source_id_a=None, source_id_b='B', acquisition_output=Path(tmp)/'inputs', session=None)
            states = run_acquisition(args, config(), clock=clock, sleep=clock.sleep)
            self.assertEqual(set(states), {'B'})
            rows = [json.loads(line) for line in (args.acquisition_output/'records.jsonl').read_text().splitlines()]
            raw = next(r for r in rows if r['kind'] == 'raw')
            self.assertIsNone(raw['data']['samples'][0][6])
            status = next(r for r in rows if r['kind'] == 'input_status')
            self.assertEqual(status['data']['A']['reason'], 'disconnected')
        inlet.close_stream.assert_not_called()

    def test_lost_inlet_does_not_stop_peer_or_repeat_identical_error_records(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        clock, a, b = Clock(), MagicMock(), MagicMock()
        x, t = samples(.25)
        a.pull_chunk.side_effect = RuntimeError('source lost')
        b.pull_chunk.side_effect = [(x.tolist(), list(t+100+offset)) for offset in (0, .25, .5)]
        connections = {p: dict(inlet=i, metadata=dict(nominal_srate=250), clock_offset=0)
                       for p, i in [('A', a), ('B', b)]}
        with tempfile.TemporaryDirectory() as tmp, patch('sys.stdout', new_callable=io.StringIO), \
                patch('src.sdd.mapping_audition.keypress', return_value=None), \
                patch('src.sdd.duet_acquisition.connect_inputs', return_value=connections):
            args = SimpleNamespace(mode='live', duration=.75, confirm_live_hardware=True,
                source_id_a='A', source_id_b='B', acquisition_output=Path(tmp)/'inputs', session=None)
            states = run_acquisition(args, config(), clock=clock, sleep=clock.sleep)
            self.assertEqual(states['B'].sample_count, 3*len(x))
            rows = [json.loads(line) for line in (args.acquisition_output/'records.jsonl').read_text().splitlines()]
            self.assertEqual(sum(r['kind'] == 'input_error' for r in rows), 1)
            self.assertEqual(sum(r['kind'] == 'raw' for r in rows), 3)
        a.close_stream.assert_not_called()
        b.close_stream.assert_not_called()

    def test_cli_eye_protocol_persists_only_selected_participant_and_traceable_windows(self):
        from unittest.mock import MagicMock
        clock = Clock()
        markers = {101 + 4*index for index in range(7)}
        inlet = MagicMock()

        def pull(**_):
            if clock.now == 100:
                return [], []
            stamps = np.arange(np.ceil((clock.now-.25)*250), np.ceil(clock.now*250))/250
            wave = np.sin(2*np.pi*10*stamps)
            amplitude = np.where(np.floor((stamps-101)/4) % 2, 12., 4.)
            columns = [wave*(amplitude if index in (4, 5) else 4.) + np.sin(2*np.pi*31.7*stamps)
                       for index in range(8)]
            columns[0] = np.zeros_like(wave)
            return np.column_stack(columns).tolist(), stamps.tolist()

        inlet.pull_chunk.side_effect = pull
        connections = {'B': dict(inlet=inlet, metadata=dict(nominal_srate=250), clock_offset=0)}
        with tempfile.TemporaryDirectory() as tmp, patch('sys.stdout', new_callable=io.StringIO), \
                patch('src.sdd.mapping_audition.keypress', side_effect=lambda: ' ' if clock.now in markers else None), \
                patch('src.sdd.duet_acquisition.connect_inputs', return_value=connections) as connect, \
                patch('src.sdd.duet_acquisition.run_acquisition', side_effect=lambda args, _: run_acquisition(
                    args, config(), clock=clock, sleep=clock.sleep)):
            output = Path(tmp)/'calibration'
            main(['--performance', '--acquire-only', '--mode', 'live', '--calibrate-participant', 'B',
                  '--stream-name-b', 'participant_B', '--confirm-live-hardware', '--acquisition-output', str(output)])
            connect.assert_called_once_with({'B': {'stream_name': 'participant_B'}}, clock=clock)
            rows = [json.loads(line) for line in (output/'records.jsonl').read_text().splitlines()]
        raw_stamps = [stamp for row in rows if row['kind'] == 'raw' for stamp in row['data']['sampled_at']]
        segments = [row['data'] for row in rows if row['kind'] == 'calibration_segment']
        self.assertEqual([segment['condition'] for segment in segments], list(EyeCalibration.phases))
        self.assertEqual({row['data']['participant_id'] for row in rows if 'participant_id' in row['data']}, {'B'})
        for segment in segments:
            previous_stop = 0
            for first, stop, _ in segment['evidence']['alpha']:
                self.assertGreaterEqual(first, previous_stop)
                self.assertGreaterEqual(raw_stamps[first], segment['start_monotonic'] + 1)
                self.assertLess(raw_stamps[stop-1], segment['end_monotonic'])
                previous_stop = stop
        self.assertEqual(rows[-1]['kind'], 'calibration_summary')
        summary = rows[-1]['data']
        self.assertEqual(summary['status'], 'accepted')
        self.assertGreater(summary['alpha_evidence']['closed_p25_uv2'], summary['alpha_evidence']['open_p75_uv2'])
        self.assertEqual(summary['energy_baselines']['F3']['reason'], 'insufficient_open_windows')
        self.assertIn('p95_uv2', summary['energy_baselines']['P3'])

    def test_calibration_rejects_insufficient_and_unseparated_data(self):
        from unittest.mock import MagicMock
        clock, recorder = Clock(), MagicMock()
        feature = dict(timing_quality='', quality=dict.fromkeys(ROLES, ''), energy_uv2=[1]*6)
        for valid, expected in ((False, 'insufficient_valid_alpha_windows'), (True, 'alpha_classes_not_separable')):
            with self.subTest(valid=valid), patch('sys.stdout', new_callable=io.StringIO):
                calibration = EyeCalibration('A', clock, .5)
                with calibration.recording(recorder):
                    for phase in range(6):
                        calibration.advance(recorder, clock.now)
                        for window in range(2):
                            clock.now += 2
                            first = phase*200 + window*100
                            feature['quality']['P4'] = '' if valid else 'nonfinite'
                            calibration.observe(clock.now-.5, clock.now, first, first+100, feature, 4.)
                        clock.now += .25
                    calibration.advance(recorder, clock.now)
                summary = recorder.write.call_args.args[-1]
                self.assertEqual(summary['status'], 'rejected')
                self.assertEqual(summary['reason'], expected)
                self.assertIsNone(summary['alpha_evidence'])

    def test_interrupted_calibration_cannot_create_baselines(self):
        from unittest.mock import MagicMock
        clock, recorder = Clock(), MagicMock()
        with patch('sys.stdout', new_callable=io.StringIO):
            calibration = EyeCalibration('A', clock, .5)
            with calibration.recording(recorder):
                calibration.advance(recorder, clock.now)
                clock.now += 3
                feature = dict(timing_quality='', quality=dict.fromkeys(ROLES, ''), energy_uv2=[1]*6)
                calibration.observe(clock.now-.5, clock.now, 0, 100, feature, 4.)
        summary = recorder.write.call_args.args[-1]
        self.assertEqual(summary['status'], 'incomplete')
        self.assertIsNone(summary['alpha_evidence'])
        self.assertTrue(all('reason' in channel for channel in summary['energy_baselines'].values()))


if __name__ == '__main__':
    unittest.main()
