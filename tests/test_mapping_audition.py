import base64
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from src.sdd.audition_features import EnergyProcessor, recompute
from src.sdd.mapping_audition import CheckVoice, EyesOpenClosedCheck, covered_seconds, fresh_alpha_check_output, prepare_replay, receiver_port_candidates, start_receiver
from src.sdd.mapping_render import make_trace, score_for
from src.sdd.music_mapping import CANDIDATES, MusicMapping, load_config, music_packet, validate_packet
from src.sdd.replay_source import RawSampleReplay
from src.sdd.session_recorder import SessionRecorder

ROOT = Path(__file__).resolve().parents[1]
RECORDING = ROOT/'reports/sdd_v1/live_sessions/obci_eeg1_20260919_194100'


class Clock:
    def __init__(self): self.now = 0.
    def __call__(self): return self.now


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT/'config/mapping_audition_brightness_contrast.json')

    def test_candidate_ownership_and_isolation(self):
        allowed = {
            'level': {'auditionLevelDb'},
            'pitch': set(), 'harmony': set(), 'note_weights': set(),
            'brightness': {f'musicGroup{i}' for i in range(1, 5)},
            'colour': {'musicColour'},
            'space_reverb': {'musicReverbMix', 'musicReverbTime', 'musicPulse'},
            'space_delay': {'musicEchoMix', 'musicPulse'},
            'rhythm': {'musicRhythmPattern', 'musicPulse'},
        }
        for candidate in CANDIDATES:
            mapping = MusicMapping(candidate, self.config)
            before = mapping.update(0., 0)
            for i in range(1, 201):
                after = mapping.update(1., i*.05)
            changes = {k for k in before['controls'] if before['controls'][k] != after['controls'][k]}
            self.assertLessEqual(changes, allowed[candidate])
            if candidate not in ('pitch', 'harmony'):
                self.assertEqual(before['frequencies_hz'], after['frequencies_hz'])
            if candidate != 'note_weights':
                self.assertEqual(before['note_weights'], after['note_weights'])
            self.assertEqual(after['controls']['invitationDiagnosticDepth'], 0)
        for candidate in self.config['reserved_for_reimagination']:
            with self.assertRaisesRegex(ValueError, 'conflict'):
                MusicMapping(candidate, self.config, invitation=True)

    def test_pitch_hysteresis_and_crossfade_hold(self):
        m = MusicMapping('pitch', self.config)
        transitions = []
        for i in range(1000):
            r = m.update(.34+(.02 if i%2 else -.02), i*.05)
            if r['discrete_changed']: transitions.append(i*.05)
        self.assertEqual(transitions, [])
        for i in range(1000, 1400):
            r = m.update(1, i*.05)
            if r['discrete_changed']: transitions.append(i*.05)
        self.assertTrue(all(b-a >= 1.5 for a,b in zip(transitions, transitions[1:])))
        self.assertEqual(r['midi'], [44,51,55,60,67])

    def test_retired_candidates_are_not_active_and_no_pulse_is_added(self):
        for candidate in ('space_reverb','space_delay','rhythm','note_weights'):
            with self.assertRaises(ValueError): MusicMapping(candidate,self.config)
        for candidate in CANDIDATES:
            m=MusicMapping(candidate,self.config)
            for i in range(100):
                r=m.update(i/100,i*.05)
                self.assertEqual(r['controls']['musicRhythmPattern'],0)
                self.assertEqual(r['controls']['musicPulse'],1)

    def test_harmony_is_ab_major_seventh_with_four_distinct_chords(self):
        m=MusicMapping('harmony',self.config)
        seen=set()
        for i in range(500):
            r=m.update(min(1,i/150),i*.05)
            seen.add(tuple(r['midi']))
        self.assertEqual(len(seen),4)
        self.assertEqual(self.config['harmony_names'][0],'Abmaj7')
        self.assertEqual(set(self.config['harmony_midi'][0]),{44,51,55,60,63})

    def test_extension_rejects_wrong_target_stale_duplicate_and_nonfinite(self):
        controls = MusicMapping('timbre', self.config).update(.5,0)['controls']
        packet = music_packet('test', 5, controls)
        self.assertTrue(validate_packet(packet, last_seq=4, session='test'))
        for index, value in ((0,1),(1,'other'),(2,5),(3,.51),(4,float('nan')),(4,float('inf')),(9,.9),(12,3)):
            bad = list(packet); bad[index] = value
            with self.assertRaises(ValueError):
                validate_packet(bad, last_seq=5 if index==2 else 4, session='test')
        with self.assertRaises(ValueError): validate_packet(packet[:-1])

    def test_invitation_keeps_contemporary_timbre_and_existing_voice(self):
        rows = [dict(t=i*.25, amount=(i%40)/40, valid=True, raw_energy_uv2=100) for i in range(500)]
        only = make_trace('timbre', self.config, rows, source='replay', comparison='physiology_only')
        together = make_trace('timbre', self.config, rows, source='replay', comparison='combined')
        self.assertEqual(len(together['reimagination_events']),1)
        self.assertEqual(together['terminations'][0]['reason'],'completed')
        for a,b in zip(only['frames'],together['frames']):
            for i in range(1,5):
                self.assertEqual(a['controls'][f'musicGroup{i}'],b['controls'][f'musicGroup{i}'])
        self.assertEqual(together['frames'][-1]['reimagination']['reimagination_amount'],0)
        score,_ = score_for(together)
        self.assertEqual(sum(r[1][0]=='s_new' for r in score),1)
        self.assertTrue(any(r[1][0]=='n_set' and 'gate' in r[1] for r in score))

    def test_raw_sample_clock_pause_restart_and_no_writer_pacing(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p/'metadata.json').write_text(json.dumps({'config':{'analysis':{'rail_limit_uv':187500,'saturation_fraction':.98}}}))
            stamps = [100,100.004,100.003,100.012]
            row = dict(kind='raw',t=50,data=dict(channels=['F3','F4','C3','C4','P3','P4','vertical_EOG','jaw_EMG'],
                units=['uV']*8,mode='live',participant_id='A',samples=[[i]*8 for i in range(4)],
                sampled_at=stamps,sample_rate=250))
            (p/'records.jsonl').write_text(json.dumps(row)+'\n')
            clock=Clock(); source=RawSampleReplay(p,clock=clock)
            self.assertEqual(source.original_lsl.tolist(),stamps)
            self.assertEqual(len(source.poll_samples()[0]),1)
            clock.now=.005
            self.assertEqual(len(source.poll_samples()[0]),2)
            source.pause(); clock.now=100
            self.assertEqual(len(source.poll_samples()[0]),0)
            source.resume()
            self.assertEqual(len(source.poll_samples()[0]),0)
            clock.now+=.01
            self.assertEqual(len(source.poll_samples()[0]),1)
            source.restart()
            self.assertEqual(len(source.poll_samples()[0]),1)
            row['data']['units'][0]='V'
            (p/'records.jsonl').write_text(json.dumps(row)+'\n')
            with self.assertRaises(ValueError): RawSampleReplay(p)

    def test_missing_recording_does_not_fall_back(self):
        with self.assertRaises(FileNotFoundError): RawSampleReplay(ROOT/'missing-human-session')

    def test_receiver_uses_next_isolated_port_pair_when_defaults_are_busy(self):
        with patch('src.sdd.mapping_audition._udp_port_available',
                   side_effect=[False, True, True]):
            self.assertEqual(next(receiver_port_candidates()), (57140, 57150))

    def test_receiver_binds_sclang_language_port_to_selected_control_port(self):
        calls = []
        class Process:
            def poll(self): return None
        def popen(argv, **kwargs):
            calls.append(argv)
            kwargs['stdout'].write('MAPPING_AUDITION_READY control_udp=57360 server_udp=57370\n')
            kwargs['stdout'].flush()
            return Process()
        with tempfile.TemporaryDirectory() as directory:
            log_path=Path(directory)/'receiver.log'
            with patch('src.sdd.mapping_audition.receiver_port_candidates', return_value=iter([(57360,57370)])), \
                 patch('src.sdd.mapping_audition.find_sclang', return_value='sclang.exe'), \
                 patch('src.sdd.mapping_audition.subprocess.Popen', side_effect=popen):
                _, log, osc_port, server_port=start_receiver(log_path)
                log.close()
        self.assertEqual((osc_port,server_port),(57360,57370))
        self.assertEqual(calls, [['sclang.exe','-u','57360','-D','scripts/run_mapping_audition.scd']])

    def test_gap_resets_feature_and_scaling_state(self):
        import tomllib
        c=tomllib.loads((ROOT/'config/live_eeg.toml').read_text())
        p=EnergyProcessor(c)
        t=np.arange(250)/250
        x=np.tile(np.sin(2*np.pi*10*t)[:,None],(1,8))
        p.add(x,t)
        previous=p.session
        p.add(x,t+2)
        self.assertIsNot(previous,p.session)
        self.assertIsNone(p.session.engine.bounds)
        self.assertFalse(any(r['valid'] for r in p.rows))

    def test_known_10hz_posterior_alpha_drives_existing_brightness_only(self):
        import tomllib
        c=tomllib.loads((ROOT/'config/live_eeg.toml').read_text())
        c['analysis'].update(warmup_seconds=0, baseline_seconds=1, smoothing_seconds=0)
        p=EnergyProcessor(c, input_name='posterior_alpha')
        rate=250; t=np.arange(rate*7)/rate
        samples=np.zeros((len(t),8))
        # A changing 10 Hz calibration section prevents a degenerate range;
        # the final, stronger 10 Hz section must produce a higher alpha amount.
        amplitude=np.where(t < 4, 3+2*np.sin(2*np.pi*.5*t), 18.)
        samples[:,4]=amplitude*np.sin(2*np.pi*10*t)
        samples[:,5]=amplitude*np.sin(2*np.pi*10*t+.2)
        p.add(samples,t)
        valid=[row for row in p.rows if row['valid']]
        self.assertTrue(valid)
        self.assertEqual(valid[-1]['input'], 'posterior_alpha')
        self.assertGreater(valid[-1]['raw_posterior_alpha_uv2'], 20)
        self.assertGreater(valid[-1]['amount'], .9)
        mapping=MusicMapping('brightness', self.config)
        low=mapping.update(0,0)['controls']
        high=mapping.update(valid[-1]['amount'],10)['controls']
        self.assertNotEqual([low[f'musicGroup{i}'] for i in range(1,5)],
                            [high[f'musicGroup{i}'] for i in range(1,5)])
        self.assertEqual(low['musicColour'], high['musicColour'])

    def test_alpha_check_recording_replays_with_its_own_processor_config(self):
        """A new alpha-check recording is self-contained for RawSampleReplay."""
        import tomllib
        processor_config=tomllib.loads((ROOT/'config/live_eeg.toml').read_text())
        processor_config['analysis'].update(warmup_seconds=0, baseline_seconds=1,
                                            smoothing_seconds=0)
        rate=250; t=np.arange(rate*7)/rate
        samples=np.zeros((len(t),8))
        amplitude=np.where(t < 4, 3+2*np.sin(2*np.pi*.5*t), 18.)
        samples[:,4]=amplitude*np.sin(2*np.pi*10*t)
        samples[:,5]=amplitude*np.sin(2*np.pi*10*t+.2)
        live=EnergyProcessor(processor_config, rate, 'posterior_alpha')
        live.add(samples,t)
        audition_config={'candidate':'brightness','input':'posterior_alpha',
                         'receiver_transport':{'osc_port':57120}}
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'alpha_check'
            with SessionRecorder(path, session_id='alpha-check-test', config=processor_config,
                code_version={'entry':'test'}, source={'mode':'live','real_eeg':True}, seed=None,
                monotonic_origin=0, wall_origin=0, allow_live_recording=True,
                extra_metadata={'audition_session_config':audition_config}) as recorder:
                recorder.raw(at=0, sampled_at=t.tolist(), samples=samples.tolist(), sample_rate=rate,
                    channels=['F3','F4','C3','C4','P3','P4','vertical_EOG','jaw_EMG'],
                    units=['uV']*8, mode='live', participant_id='A')
            source=RawSampleReplay(path)
            self.assertEqual(source.metadata['config'], processor_config)
            self.assertEqual(source.metadata['audition_session_config'], audition_config)
            replay=EnergyProcessor(source.metadata['config'], source.sample_rate, 'posterior_alpha')
            replay.add(source.samples, source.relative)
        self.assertEqual(len(live.rows), len(replay.rows))
        for expected, actual in zip(live.rows, replay.rows):
            self.assertEqual(expected['input'], actual['input'])
            self.assertEqual(expected['valid'], actual['valid'])
            self.assertEqual(expected['quality'], actual['quality'])
            for key in ('raw_posterior_alpha_uv2', 'alpha_p3_uv2', 'alpha_p4_uv2', 'amount'):
                if expected[key] is None or actual[key] is None:
                    self.assertEqual(expected[key], actual[key])
                else:
                    self.assertAlmostEqual(expected[key], actual[key], places=12)

    def test_bad_posterior_input_and_condition_markers_do_not_create_control(self):
        import tomllib
        c=tomllib.loads((ROOT/'config/live_eeg.toml').read_text())
        c['analysis'].update(warmup_seconds=0, baseline_seconds=1, smoothing_seconds=0)
        p=EnergyProcessor(c, input_name='posterior_alpha')
        t=np.arange(250*4)/250
        samples=np.zeros((len(t),8)); samples[:,4]=np.nan; samples[:,5]=np.nan
        p.add(samples,t)
        self.assertFalse(any(row['valid'] for row in p.rows))
        check=EyesOpenClosedCheck(seconds=20)
        self.assertEqual(check.advance(0, False), [])
        self.assertEqual(check.advance(1, True), [('eyes_open', 1)])
        mapping=MusicMapping('brightness', self.config)
        self.assertEqual(mapping.update(.42,0)['controls'], mapping.update(.42,0)['controls'])
        for tick in np.arange(1.25, 21, .25):
            check.advance(float(tick), True)
        self.assertEqual(check.advance(21, True), [('eyes_closed', 21)])

    def test_alpha_check_voice_uses_independent_ordered_speech(self):
        with patch('src.sdd.mapping_audition.subprocess.Popen') as speak:
            speak.return_value.communicate.return_value = (None, b'')
            speak.return_value.returncode = 0
            voice = CheckVoice()
            prompts = ['\u7b2c1\u8f6e, \u7741\u773c', '\u7b2c1\u8f6e, \u95ed\u773c', '\u7ed3\u675f']
            for prompt in prompts:
                voice.say(prompt)
            voice.close()
        self.assertEqual(speak.call_count, 3)
        for call, prompt in zip(speak.call_args_list, prompts):
            script = base64.b64decode(call.args[0][-1]).decode('utf-16-le')
            self.assertIn(prompt, script)
            self.assertIn('System.Speech', script)

    def test_alpha_check_midstream_outage_never_reports_complete(self):
        check = EyesOpenClosedCheck(seconds=2, outage_seconds=1)
        check.advance(0, True)
        for tick in np.arange(.25, 6, .25):
            check.advance(float(tick), True)
        phase = check.index
        check.advance(6, False)
        check.advance(6.75, False)
        self.assertEqual(check.status, 'INCOMPLETE')
        self.assertEqual(check.failure_reason, 'sustained_data_outage')
        self.assertEqual(check.index, phase)
        self.assertEqual(check.advance(120, True), [])
        self.assertFalse(check.complete)

    def test_alpha_check_calibration_resets_allow_all_six_markers(self):
        check = EyesOpenClosedCheck(seconds=2)
        for reason in ('timestamp_gap_processor_reset', 'stale_or_invalid_timestamp_processor_reset'):
            self.assertFalse(check.processor_reset(reason, 1))
            self.assertIsNone(check.failure_reason)
            self.assertEqual(check.advance(2, False), [])
        markers = []
        for tick in np.arange(10, 22.25, .25):
            markers.extend(check.advance(float(tick), True))
        self.assertTrue(check.complete)
        self.assertEqual([condition for condition, _ in markers], list(check.phases))

    def test_alpha_check_processor_reset_after_first_marker_aborts(self):
        for reason in ('timestamp_gap_processor_reset', 'stale_or_invalid_timestamp_processor_reset'):
            check = EyesOpenClosedCheck()
            check.advance(0, True)
            self.assertTrue(check.processor_reset(reason, .5))
            self.assertEqual(check.failure_reason, reason)
            self.assertEqual(check.advance(1, True), [])
            self.assertFalse(check.complete)

    def test_repeated_alpha_output_preserves_existing_recordings(self):
        with tempfile.TemporaryDirectory() as directory:
            requested = Path(directory)/'check'
            self.assertEqual(fresh_alpha_check_output(requested), requested)
            requested.mkdir()
            record = requested/'records.jsonl'
            record.write_text('original evidence', encoding='utf-8')
            first = fresh_alpha_check_output(requested)
            self.assertEqual(first.name, 'check_retry01')
            first.mkdir()
            second = fresh_alpha_check_output(requested)
            self.assertEqual(second.name, 'check_retry02')
            self.assertFalse(second.exists())
            self.assertEqual(record.read_text(encoding='utf-8'), 'original evidence')

    def test_alpha_check_reset_and_delayed_timer_cannot_complete(self):
        check = EyesOpenClosedCheck(seconds=2)
        check.advance(0, True)
        check.abort('timestamp_gap_processor_reset', 1)
        check.advance(120, True)
        self.assertEqual(check.status, 'INCOMPLETE')
        delayed = EyesOpenClosedCheck(seconds=2)
        delayed.advance(0, True)
        delayed.advance(120, True)
        self.assertEqual(delayed.status, 'INCOMPLETE')

    def test_alpha_check_complete_requires_continuous_healthy_data(self):
        check = EyesOpenClosedCheck(seconds=2)
        markers = []
        for tick in np.arange(0, 12.25, .25):
            markers.extend(check.advance(float(tick), True))
        self.assertEqual(check.status, 'COMPLETE')
        self.assertEqual([condition for condition, _ in markers], list(check.phases))

    def test_alpha_check_coverage_is_clipped_union_with_gaps(self):
        self.assertAlmostEqual(covered_seconds([(-1, 1), (.5, 2), (3, 5)], 0, 4), 3)
        self.assertEqual(covered_seconds([], 0, 20), 0)

    @unittest.skipUnless(RECORDING.exists(), 'private human recording absent; no fixture substitution')
    def test_real_raw_recompute_is_repeatable_and_rejects_bad_eog(self):
        s, rows, audit = recompute(RECORDING)
        self.assertEqual(audit['samples'],30000)
        self.assertGreater(audit['saturated_fraction_by_channel'][6],.1)
        self.assertLess(audit['near_endpoint_fraction'],.05)
        self.assertGreater(audit['first_valid_seconds'],50)
        clock=Clock()
        source, processor = prepare_replay(RECORDING,60,clock)
        clock.now=4
        x,original,relative=source.poll_samples()
        processor.add(x,relative)
        expected = [r for r in rows if r['t'] <= 64]
        self.assertEqual(processor.rows,expected)


if __name__ == '__main__': unittest.main()
