"""Causal posterior alpha and personal brightness calibration, independent of music and cues."""
from collections import deque
from dataclasses import dataclass
import math

import numpy as np

from src.eeg_preprocessing import EEGFilterConfig, StreamingEEGPreprocessor
from .association_features import channel_quality


MAX_SAMPLE_GAP = .1


@dataclass(frozen=True)
class AlphaSettings:
    power_window_seconds: float = .25
    update_rate_hz: float = 20.
    settle_seconds: float = .5
    confirmation_seconds: float = .15
    calibration_guard_seconds: float = 2.
    minimum_valid_seconds: float = 3.
    minimum_separation_ratio: float = 1.25
    relaxed_calibration: bool = False

    def __post_init__(self):
        if not isinstance(self.relaxed_calibration, bool):
            raise ValueError('relaxed_calibration must be a boolean')
        numeric_settings = (value for name, value in vars(self).items() if name != 'relaxed_calibration')
        if any(not math.isfinite(value) or value <= 0 for value in numeric_settings):
            raise ValueError('alpha association settings must be finite and positive')
        if self.minimum_separation_ratio <= 1 or 1/self.update_rate_hz >= MAX_SAMPLE_GAP:
            raise ValueError('alpha association requires separation and feature updates faster than the gap limit')


@dataclass(frozen=True)
class AlphaObservation:
    sampled_at: float
    window_start: float | None = None
    power_uv2: float | None = None
    reason: str = ''


class PosteriorAlpha:
    def __init__(self, analysis, rate, settings):
        self.rate = rate
        self.rail = analysis['rail_limit_uv'] * analysis['saturation_fraction']
        self.flat_limit = analysis['flatline_peak_to_peak_min']
        self.rate_tolerance = analysis['arrival_rate_tolerance']
        self.band_hz = (analysis['posterior_alpha_low_hz'], analysis['posterior_alpha_high_hz'])
        self.filter = StreamingEEGPreprocessor(rate, EEGFilterConfig(
            highpass_hz=self.band_hz[0], lowpass_hz=self.band_hz[1], notch_hz=None), channels=2)
        self.window_samples = max(2, round(rate*settings.power_window_seconds))
        self.settle_samples = math.ceil(rate*settings.settle_seconds)
        self.hop_samples = max(1, round(rate/settings.update_rate_hz))
        self.window = deque(maxlen=self.window_samples)
        self.last_sample = None
        self.last_reason = None
        self.samples_seen = 0

    def _invalidate(self, at, reason):
        self.filter.zi.fill(0.)
        self.window.clear()
        self.samples_seen = 0
        if self.last_reason != reason:
            self.last_reason = reason
            yield AlphaObservation(at, reason=reason)

    def add(self, samples, stamps, *, accepted=True):
        data, times = np.asarray(samples, dtype=float), np.asarray(stamps, dtype=float)
        if times.ndim != 1 or data.shape != (len(times), 8):
            raise ValueError('alpha requires eight raw columns and one timestamp per sample')
        for posterior, stamp in zip(data[:, 4:6], times):
            previous = self.last_sample
            if not math.isfinite(stamp):
                yield from self._invalidate(previous or 0., 'invalid_sample_clock')
                continue
            if previous is not None:
                if stamp < previous - MAX_SAMPLE_GAP:
                    yield from self._invalidate(previous, 'backwards_sample_clock')
                    continue
                if stamp > previous + MAX_SAMPLE_GAP:
                    yield from self._invalidate(previous + MAX_SAMPLE_GAP, 'timestamp_gap')
                stamp = max(stamp, previous)
            at = self.last_sample = float(stamp)
            finite = np.isfinite(posterior).all()
            if not accepted or not finite or np.any(abs(posterior) >= self.rail):
                reason = ('rejected_raw_chunk' if not accepted else
                          'posterior_nonfinite' if not finite else 'posterior_saturation')
                yield from self._invalidate(at, reason)
                continue
            if self.last_reason is None:
                self.last_reason = 'filter_settling'
                yield AlphaObservation(at, reason=self.last_reason)
            filtered = self.filter.process(posterior[None, :])[0]
            self.samples_seen += 1
            if self.samples_seen <= self.settle_samples:
                continue
            self.window.append((at, posterior, filtered))
            if (len(self.window) < self.window_samples or
                    (self.samples_seen-self.settle_samples-self.window_samples) % self.hop_samples):
                continue
            start = self.window[0][0]
            span = at-start
            if not span or abs((self.window_samples-1)/(span*self.rate)-1) > self.rate_tolerance:
                yield AlphaObservation(at, start, reason='sample_rate_mismatch')
                continue
            _, raw, clean = zip(*self.window)
            quality = [channel_quality(values, self.rail, self.flat_limit) for values in np.asarray(raw).T]
            if any(quality):
                reason = '|'.join(f'{name}:{issue}' for name, issue in zip(('P3', 'P4'), quality) if issue)
                yield from self._invalidate(at, reason)
                continue
            self.last_reason = ''
            yield AlphaObservation(at, start, float(np.mean(np.square(clean))))


@dataclass(frozen=True)
class AlphaThresholds:
    exit_uv2: float
    enter_uv2: float


@dataclass(frozen=True)
class AlphaScale:
    dark_uv2: float
    light_uv2: float

    def brightness(self, power_uv2):
        # Interpolate signal strength (the square root of power) on the person's own scale.
        dark, light = math.sqrt(self.dark_uv2), math.sqrt(self.light_uv2)
        return min(1., max(0., (math.sqrt(power_uv2) - dark) / (light - dark)))


def calibrate_alpha(observations, spans, settings, *, continuous=False):
    """Use disjoint, validated windows wholly inside each labelled class."""
    evidence = {}
    open_percentile, closed_percentile = (50, 50) if settings.relaxed_calibration else (80, 20)
    for condition, percentile in (('eyes_open', open_percentile), ('eyes_closed', closed_percentile)):
        label_ranges = spans[condition]
        intervals = [label_ranges] if isinstance(label_ranges, tuple) else label_ranges
        windows = []
        for start, end in intervals:
            first = start+settings.calibration_guard_seconds
            last = end-settings.calibration_guard_seconds
            for obs in observations:
                if (obs.power_uv2 is not None and obs.window_start >= first and obs.sampled_at <= last
                        and (not windows or obs.window_start > windows[-1].sampled_at)):
                    windows.append(obs)
        coverage = sum(obs.sampled_at-obs.window_start for obs in windows)
        if coverage < settings.minimum_valid_seconds:
            raise ValueError(f'alpha calibration: {condition} has only {coverage:.2f}s of valid support '
                             f'(need {settings.minimum_valid_seconds:g}s)')
        evidence[condition] = dict(label_range_seconds=list(label_ranges),
            used_window_ranges_seconds=[[obs.window_start, obs.sampled_at] for obs in windows],
            valid_seconds=coverage,
            percentile_uv2=float(np.percentile([obs.power_uv2 for obs in windows], percentile)))
        if continuous:
            # A broad range leaves intermediate shades audible outside the usual open/closed values.
            edge = 10 if condition == 'eyes_open' else 90
            evidence[condition]['brightness_anchor_uv2'] = float(np.percentile(
                [obs.power_uv2 for obs in windows], edge))
    low, high = (evidence[condition]['percentile_uv2'] for condition in ('eyes_open', 'eyes_closed'))
    if high <= max(low*settings.minimum_separation_ratio, low+np.finfo(float).eps):
        raise ValueError(f'alpha calibration is not separable: open P{open_percentile}={low:.2f}, '
                         f'closed P{closed_percentile}={high:.2f} uV^2')
    return AlphaThresholds(low+(high-low)/3, low+2*(high-low)/3), evidence


class AlphaDetector:
    def __init__(self, thresholds, confirmation_seconds):
        self.thresholds, self.confirmation_seconds = thresholds, confirmation_seconds
        self.state = self.pending = self.pending_since = self.last_valid = None

    def update(self, observation):
        """Return the start of evidence on a confirmed transition, otherwise None."""
        at, power = observation.sampled_at, observation.power_uv2
        if power is None:
            self.pending = self.pending_since = self.last_valid = None
            return None
        if self.last_valid is not None and at-self.last_valid > MAX_SAMPLE_GAP:
            self.pending = self.pending_since = None
        self.last_valid = at
        target = None
        if self.state != 'enhanced' and power >= self.thresholds.enter_uv2:
            target = 'enhanced'
        elif self.state != 'normal' and power <= self.thresholds.exit_uv2:
            target = 'normal'
        if target != self.pending:
            self.pending, self.pending_since = target, at if target else None
        if self.pending_since is None or at-self.pending_since+1e-9 < self.confirmation_seconds:
            return None
        confirmed_since = self.pending_since
        self.state, self.pending, self.pending_since = target, None, None
        return confirmed_since
