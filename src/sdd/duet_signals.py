"""Causal, participant-local inputs for the formal duet."""
import math

import numpy as np

from .alpha_brightness import PosteriorAlpha
from .association_features import BodyProcessor
from .duet_acquisition import ParticipantInput, ROLES


class DuetSignals:
    def __init__(self, role, config, rate, alpha_settings, recovery_warmup, *, eog_calibration=None):
        self.eeg = ParticipantInput(role, config, rate, recovery_warmup=recovery_warmup)
        self.rate = rate
        analysis = config['analysis']
        self.rail = analysis['rail_limit_uv']*analysis['saturation_fraction']
        self.flat_limit = analysis['flatline_peak_to_peak_min']
        self.max_age = config['session']['max_age_seconds']
        self.alpha = PosteriorAlpha(analysis, rate, alpha_settings)
        self.posterior = None
        self.last_bad = [(-math.inf, '')]*6
        association = config['association']
        self.body = {
            'blink': BodyProcessor('blink', {**association['blink'], **(eog_calibration or {})}, rate, self.rail),
            'jaw': BodyProcessor('jaw', association['jaw'], rate, self.rail),
        }
        self.latest_body = {}
        self.blink_enabled = False

    def add(self, samples, stamps, body_phases, *, track_alpha):
        previous = self.eeg.last_sample
        self.eeg.add(samples, stamps)
        if self.eeg.reason in ('invalid_sample_clock', 'backwards_sample_clock'):
            for body in self.body.values():
                body.reset(keep_calibration=True)
                body.events.clear()
            self.latest_body.clear()
            if track_alpha:
                observations = list(self.alpha.add(samples, stamps, accepted=False))
                if observations:
                    self.posterior = observations[-1]
                return observations
            return []
        for sample, stamp in zip(samples, stamps):
            at = float(stamp) if previous is None else max(float(stamp), previous)
            if previous is not None and at-previous > .1:
                for body in self.body.values():
                    body.cancel_event(previous, 'timestamp_gap')
                    body.reset(keep_calibration=True)
                self.latest_body.clear()
            for index in np.flatnonzero(~np.isfinite(sample[:6]) | (abs(sample[:6]) >= self.rail)):
                self.last_bad[index] = (at, 'saturation' if math.isfinite(sample[index]) else 'nonfinite')
            jaw, blink = body_phases(at)
            self.body['jaw'].add_sample(sample[7], at, jaw)
            self.body['blink'].add_sample(sample[6], at, blink, events_enabled=self.blink_enabled)
            previous = at
        for name, body in self.body.items():
            if body.rows:
                self.latest_body[name] = body.rows[-1]
                body.rows.clear()
        if not track_alpha:
            return []
        observations = list(self.alpha.add(samples, stamps))
        if observations:
            self.posterior = observations[-1]
        return observations

    def fresh(self, sampled_at, at):
        return sampled_at is not None and -.1 <= at-sampled_at <= self.max_age

    def status(self, at, baselines):
        status = self.eeg.status(at)
        frame = status['feature'] or {}
        stream_error = status['reason']
        eeg_error = (stream_error or frame.get('timing_quality') or
                     ('' if self.fresh(frame.get('sampled_at'), at) else 'stale_feature'))
        stream_ok = self.fresh(self.eeg.last_sample, at) and stream_error not in (
            'invalid_sample_clock', 'backwards_sample_clock', 'malformed_chunk')
        energy, channel_reasons = [], {}
        # Mask raw quality immediately, even between two EEG feature frames.
        for index, role in enumerate(ROLES[:6]):
            error = eeg_error or frame['quality'][role]
            value = None if error else frame['energy_uv2'][index]
            bad_at, bad_reason = self.last_bad[index]
            if not error and self.eeg.times and bad_at >= self.eeg.times[0]:
                error = bad_reason
            if not error:
                baseline = baselines.get(role, {})
                if not math.isfinite(value):
                    error = 'nonfinite_energy'
                elif 'p05_uv2' not in baseline:
                    error = baseline.get('reason', 'no_personal_baseline')
                else:
                    lo, hi = baseline['p05_uv2'], baseline['p95_uv2']
                    value = float(np.clip((value-lo)/(hi-lo), 0, 1))
            channel_reasons[role] = error
            energy.append(None if error else value)
        body_reasons = {}
        for name, body in self.body.items():
            row = self.latest_body.get(name, {})
            body_reasons[name] = (
                'stream_unavailable' if not stream_ok else body.quality_reason
                or ('' if self.fresh(row.get('t'), at) else 'stale_feature')
                or (body.calibration_reason if body.bounds is None else ''))
        posterior = self.posterior
        alpha_reason = ('stream_unavailable' if not stream_ok else
                        'stale_or_pending_alpha' if not posterior or not self.fresh(posterior.sampled_at, at)
                        else posterior.reason)
        return dict(energy=energy, eeg=channel_reasons, stream=stream_error,
                    blink=body_reasons['blink'], jaw=body_reasons['jaw'], alpha=alpha_reason,
                    amount=None if body_reasons['jaw'] else self.latest_body['jaw']['amount'])
