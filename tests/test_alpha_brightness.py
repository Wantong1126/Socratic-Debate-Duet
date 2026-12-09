"""Synthetic F4 regressions; the live replay evidence is separate."""
from pathlib import Path
import tempfile
import tomllib
import unittest

import numpy as np

from src.sdd.alpha_association import association_replay
from src.sdd.alpha_brightness import (AlphaDetector, AlphaObservation, AlphaSettings,
    AlphaThresholds, PosteriorAlpha, calibrate_alpha)
from src.sdd.duet_acquisition import ROLES
from src.sdd.music_mapping import load_config
from src.sdd.performance import load_performance_config
from src.sdd.session_recorder import SessionRecorder


ROOT = Path(__file__).resolve().parents[1]
RATE = 250


def posterior_signal(times, amplitude, frequency=10):
    samples = np.zeros((len(times), 8))
    phase = 2*np.pi*frequency*times
    samples[:, 4] = amplitude*np.sin(phase)
    samples[:, 5] = amplitude*np.cos(phase)
    return samples


class AlphaBrightnessTests(unittest.TestCase):
    def setUp(self):
        self.live_config = tomllib.loads((ROOT/'config/live_eeg.toml').read_text(encoding='utf-8'))
        self.settings = AlphaSettings()
        self.analysis = self.live_config['analysis']
        self.spans = dict(eyes_open=(0., 8.), eyes_closed=(8., 16.))

    def features(self):
        return PosteriorAlpha(self.analysis, RATE, self.settings)

    def test_band_power_is_causal_and_only_uses_p3_and_p4(self):
        times = np.arange(4*RATE)/RATE
        signal = posterior_signal(times, 10)
        signal[:, :4] = np.nan
        signal[:, 6:] = 1e6
        whole = list(self.features().add(signal, times))
        streamed = self.features()
        prefix = list(streamed.add(signal[:691], times[:691]))
        self.assertEqual(prefix, [obs for obs in whole if obs.sampled_at <= times[690]])
        self.assertEqual(prefix+list(streamed.add(signal[691:], times[691:])), whole)
        offband = list(self.features().add(posterior_signal(times, 10, frequency=28), times))
        self.assertGreater(whole[-1].power_uv2, 35)
        self.assertLess(offband[-1].power_uv2, whole[-1].power_uv2/50)

    def test_posterior_saturation_nonfinite_flatline_and_bad_timing_are_unknown(self):
        times = np.arange(3*RATE)/RATE
        for value, reason in ((np.nan, 'posterior_nonfinite'), (200000, 'posterior_saturation'),
                              (0, 'P4:flatline')):
            with self.subTest(reason=reason):
                samples = posterior_signal(times, 12)
                samples[2*RATE:, 5] = value
                frames = list(self.features().add(samples, times))
                failure = next(obs for obs in frames if obs.reason == reason)
                self.assertIsNone(failure.power_uv2)
                self.assertFalse(any(obs.power_uv2 is not None and obs.sampled_at > failure.sampled_at
                                     for obs in frames))
        samples = posterior_signal(times, 12)
        self.assertEqual(list(self.features().add(samples, times*2))[-1].reason, 'sample_rate_mismatch')

    def test_rejected_chunks_and_clock_gaps_cannot_contribute_features(self):
        times = np.arange(3*RATE)/RATE
        samples = posterior_signal(times, 12)
        processor = self.features()
        self.assertIsNotNone(list(processor.add(samples, times))[-1].power_uv2)
        rejected = list(processor.add(samples[:10], times[:10]+3, accepted=False))
        self.assertEqual([obs.reason for obs in rejected], ['rejected_raw_chunk'])
        recovered = list(processor.add(samples, times+4))
        self.assertEqual(recovered[0].reason, 'timestamp_gap')
        next_valid = next(obs for obs in recovered if obs.power_uv2 is not None)
        self.assertGreaterEqual(next_valid.window_start, 4.5)

    def test_calibration_rejects_low_coverage_and_overlapping_power_distributions(self):
        times = np.arange(16*RATE)/RATE
        observations = list(self.features().add(posterior_signal(times, 5), times))
        with self.assertRaisesRegex(ValueError, 'not separable'):
            calibrate_alpha(observations, self.spans, self.settings)
        with self.assertRaisesRegex(ValueError, 'only .* valid support'):
            calibrate_alpha(observations, dict(self.spans, eyes_closed=(8., 12.)), self.settings)

    def test_accepts_personal_classes_and_confirms_controlled_alpha_change(self):
        times = np.arange(25*RATE)/RATE
        strong = ((times >= 8) & (times < 16)) | ((times >= 20) & (times < 22))
        observations = list(self.features().add(posterior_signal(times, np.where(strong, 16, 3)), times))
        limits, evidence = calibrate_alpha(observations, self.spans, self.settings)
        self.assertLess(evidence['eyes_open']['percentile_uv2'], limits.exit_uv2)
        self.assertLess(limits.exit_uv2, limits.enter_uv2)
        self.assertLess(limits.enter_uv2, evidence['eyes_closed']['percentile_uv2'])
        detector = AlphaDetector(limits, self.settings.confirmation_seconds)
        transitions = [(obs.sampled_at, onset, detector.state) for obs in observations if obs.sampled_at >= 18
                       and (onset := detector.update(obs)) is not None]
        self.assertEqual([state for _, _, state in transitions], ['normal', 'enhanced', 'normal'])
        for (confirmed, evidence_at, _), stimulus_at in zip(transitions[1:], [20, 22]):
            self.assertGreaterEqual(confirmed-evidence_at, .15)
            self.assertGreaterEqual(evidence_at, stimulus_at)
            self.assertLess(confirmed-stimulus_at, .6)

    def test_hysteresis_and_invalid_frames_cancel_pending_without_changing_state(self):
        detector = AlphaDetector(AlphaThresholds(exit_uv2=10, enter_uv2=15), .15)

        def advance(start, powers):
            return [detector.update(AlphaObservation(start+index*.05, power_uv2=power))
                    for index, power in enumerate(powers)]

        self.assertEqual(advance(0, [8, 8, 8, 8]), [None, None, None, 0])
        self.assertEqual(advance(.2, [16, 16, None, 16, 16, 16, 14]), [None]*7)
        self.assertEqual(detector.state, 'normal')
        self.assertEqual(advance(.6, [16, 16, 16, 16]), [None, None, None, .6])
        self.assertEqual(detector.state, 'enhanced')
        self.assertEqual(advance(.8, [12, None, 13, 9, 12]), [None]*5)
        self.assertEqual(detector.state, 'enhanced')
        self.assertEqual(advance(1.1, [9, 9, 9, 9]), [None, None, None, 1.1])
        self.assertEqual(detector.state, 'normal')

    def test_sample_indices_label_calibration_not_music_and_before_after_share_score_controls(self):
        times = np.arange(26*RATE)/RATE
        strong = ((times >= 8) & (times < 16)) | ((times >= 20) & (times < 23))
        weak = 3+.4*np.sin(times)
        samples = posterior_signal(times, np.where(strong, 18, weak))
        self.live_config['analysis'].update(warmup_seconds=.1, baseline_seconds=2.)
        config = load_performance_config()
        # This fixture exercises the archived quarter-second association protocol.
        config['alpha_association']['power_window_seconds'] = .25
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'fixture'
            with SessionRecorder(path, session_id='synthetic', config=self.live_config, code_version={},
                    source={'mode': 'fixture'}, seed=None, monotonic_origin=0., wall_origin=0.,
                    allow_live_recording=True) as recorder:
                recorder.raw(at=50., sampled_at=(times+1000).tolist(), samples=samples.tolist(),
                    sample_rate=RATE, channels=ROLES, units=['uV']*8, mode='live')
                for condition, (begin, end) in self.spans.items():
                    for action, at in [('start', begin), ('end', end)]:
                        recorder.write('association_marker', 50., dict(check='alpha', action=action,
                            phase=f'validation_{condition}_round1', sample_t=50., sample_index=int(at*RATE)))
                recorder.write('association_marker', 50., dict(check='alpha', action='start',
                    phase='validation_eyes_closed_round2', sample_t=50., sample_index=18*RATE))
                recorder.write('association_marker', 50., dict(check='alpha', action='start',
                    phase='validation_eyes_open_round3', sample_t=50., sample_index=19*RATE))
            with self.assertRaisesRegex(ValueError, 'after first-pair calibration'):
                association_replay(path, config, start=12.)
            scores, report = association_replay(path, config, start=17., duration=8., legacy_config=load_config())

        self.assertEqual(report['replay_raw_seconds'], [17., 25.])
        self.assertEqual(report['calibration']['first_pair']['eyes_closed']['label_range_seconds'], [8., 16.])
        tested = [row for row in report['transitions'] if row['audio_score_seconds'] is not None]
        self.assertEqual([row['state'] for row in tested], ['enhanced', 'normal'])
        self.assertGreater(tested[0]['confirmed_raw_seconds'], 20.)
        self.assertLess(tested[0]['confirmed_raw_seconds'], 20.6)

        def spectrum(row):
            return row[1][0] == 'n_setn' and row[1][2] == 'musicGroups'

        controls = {name: [row for row in score if not spectrum(row)] for name, score in scores.items()}
        self.assertEqual(controls['before'], controls['after'])
        self.assertEqual([row[1][1] for row in controls['after'] if row[1][0] == 's_new'], ['winterGround'])
        create = controls['after'][0][1]
        first_voicing, = [row[1] for row in controls['after'] if row[1][0] == 'n_set' and 'voicingBank' in row[1]]
        self.assertNotEqual(create[create.index('voicingBank')+1], first_voicing[first_voicing.index('voicingBank')+1])
        self.assertEqual([row[1][4:] for row in scores['after'] if spectrum(row)],
            [config['brightness_normal'], config['brightness_bright'], config['brightness_normal']])


if __name__ == '__main__':
    unittest.main()
