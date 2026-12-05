"""Independent causal body branches. Initial descriptors, not action classifiers.

Every sample is processed in order; caller chunk boundaries have no meaning.
Task phases only select calibration data. They never manufacture an event.
"""
from collections import deque
import math

import numpy as np

from src.eeg_preprocessing import EEGFilterConfig, StreamingEEGPreprocessor
from .audition_features import EnergyProcessor


CHANNELS = {'alpha': (4, 5), 'blink': (6,), 'jaw': (7,)}


def channel_quality(values, rail, flat_limit=1e-9):
    x = np.asarray(values, dtype=float)
    if not x.size:
        return 'missing_samples'
    if not np.isfinite(x).all():
        return 'nonfinite'
    if np.any(abs(x) >= rail):
        return 'saturation'
    if np.ptp(x) <= flat_limit:
        return 'flatline'
    return ''


class BodyProcessor:
    def __init__(self, name, config, sample_rate, rail):
        self.name, self.config, self.rate, self.rail = name, config, sample_rate, rail
        self.rows, self.events = [], []
        self.event_seq = 0
        self.reset()

    def reset(self, *, keep_calibration=False):
        if keep_calibration:
            calibration = (self.baseline, self.relax, self.active, self.bounds,
                           self.calibration_reason, self.blink_history, self.blink_stats)
        c = self.config
        self.filter = StreamingEEGPreprocessor(self.rate, EEGFilterConfig(
            highpass_hz=c['highpass_hz'], lowpass_hz=c['lowpass_hz'],
            highpass_order=c['filter_order'], lowpass_order=c['filter_order'],
            notch_hz=c['notch_hz'], notch_q=c['notch_q']), channels=1)
        self.filter_origin = None
        seconds = c.get('window_seconds', c.get('quality_window_seconds', .25))
        self.size = max(2, round(seconds*self.rate))
        self.raw, self.filtered = deque(maxlen=self.size), deque(maxlen=self.size)
        self.count = 0
        self.samples_since_bad = 0
        self.step = max(1, round(self.rate/c['update_hz']))
        self.baseline, self.relax, self.active = [], [], []
        self.bounds = None
        history_seconds = c.get('adaptive_window_seconds') if self.name == 'blink' else None
        self.blink_history = (deque(maxlen=max(2, round(history_seconds*self.rate)))
                              if history_seconds is not None else None)
        self.blink_stats = self.pending_blink_stats = None
        self.smoothed = None
        self.calibration_reason = 'calibration_pending'
        self.pending = None
        self.armed = True
        self.last_event_end = -math.inf
        self.last_time = None
        self.suppress_until = -math.inf
        self.quality_reason = 'window_pending'
        if keep_calibration:
            (self.baseline, self.relax, self.active, self.bounds,
             self.calibration_reason, self.blink_history, self.blink_stats) = calibration

    def short_gap(self, at):
        """Invalidate a short missing interval without discarding frozen calibration."""
        self.cancel_event(at, 'timestamp_gap')
        self.armed = False
        self.suppress_until = max(self.suppress_until, at + max(.25, self.size/self.rate))

    def cancel_event(self, at, reason):
        if self.pending is not None:
            self._event(at, False, reason)

    def _event(self, at, valid, reason):
        start, peak = self.pending
        event = dict(event_id=f'{self.name}-{self.event_seq}', t=at,
            onset_t=start, duration_seconds=at-start, peak_uv=peak,
            valid=bool(valid), reason=reason, thresholds_uv=self.bounds,
            feature='absolute causal 0.5-10Hz EOG threshold excursion')
        if self.pending_blink_stats is not None:
            center, scale, bounds = self.pending_blink_stats
            event.update(thresholds_uv=bounds, baseline_center_uv=center, baseline_scale_uv=scale,
                         peak_z=peak/scale, feature='rolling robust absolute EOG z-score excursion')
        self.events.append(event)
        self.event_seq += 1
        self.pending = None
        self.pending_blink_stats = None
        self.last_event_end = at

    @staticmethod
    def _robust_location_scale(values):
        samples = np.asarray(values)
        center = float(np.median(samples))
        return center, float(1.4826*np.median(abs(samples-center)))

    def _blink_statistics(self, center, scale):
        c = self.config
        scale = max(scale, c['minimum_baseline_scale_uv'])
        return center, scale, [c['exit_mad']*scale, c['enter_mad']*scale]

    def freeze(self):
        if self.bounds is not None:
            return
        c = self.config
        if self.name == 'jaw':
            required = round(c['minimum_valid_calibration_seconds']*c['update_hz'])
            if min(len(self.relax), len(self.active)) < required:
                self.calibration_reason = 'insufficient_valid_relax_or_bite_calibration'
                return
            low = float(np.percentile(self.relax, c['low_percentile']))
            high = float(np.percentile(self.active, c['high_percentile']))
            if high-low < c['minimum_range_uv'] or high < low*c['minimum_active_ratio']:
                self.calibration_reason = 'degenerate_or_no_active_jaw_range'
                return
            self.bounds = [low, high]
        else:
            required = round(c['baseline_seconds']*self.rate)
            if len(self.baseline) < required:
                self.calibration_reason = 'insufficient_valid_EOG_baseline'
                return
            center, scale = self._robust_location_scale(self.baseline)
            if scale < c['minimum_baseline_scale_uv']:
                self.calibration_reason = 'degenerate_EOG_baseline'
                return
            if self.blink_history is not None:
                self.blink_history.extend(self.baseline)
                self.blink_stats = self._blink_statistics(center, scale)
                self.bounds = self.blink_stats[2]
            else:
                # Recompute archived recordings with their original detector.
                floor = float(np.percentile(abs(np.asarray(self.baseline)), 95))
                enter = max(c['minimum_threshold_uv'], floor+c['enter_mad']*scale)
                self.bounds = [min(enter*.8, floor+c['exit_mad']*scale), enter]
        self.calibration_reason = ''

    def add_sample(self, value, at, phase, *, events_enabled=True):
        c = self.config
        self.last_time = at
        good = np.isfinite(value) and abs(value) < self.rail
        if not good:
            self.samples_since_bad = 0
            self.cancel_event(at, 'nonfinite' if not np.isfinite(value) else 'saturation')
            self.filter = StreamingEEGPreprocessor(self.rate, EEGFilterConfig(
                highpass_hz=c['highpass_hz'], lowpass_hz=c['lowpass_hz'],
                highpass_order=c['filter_order'], lowpass_order=c['filter_order'],
                notch_hz=c['notch_hz'], notch_q=c['notch_q']), channels=1)
            self.filter_origin = None
        if good and self.filter_origin is None:
            self.filter_origin = float(value)
        # A fixed causal origin prevents the electrode DC offset from becoming
        # a large artificial step in a zero-state high-pass filter. Keep it
        # across chunks/phases; raw quality checks still use original samples.
        centered = float(value)-self.filter_origin if good else 0.
        y = float(self.filter.process([[centered]])[0, 0])
        self.raw.append(float(value))
        self.filtered.append(y)
        self.count += 1
        self.samples_since_bad += 1
        reason = channel_quality(self.raw, self.rail)
        if len(self.raw) < self.size:
            reason = 'window_pending'
        if self.samples_since_bad < round(c['settle_seconds']*self.rate):
            reason = reason or 'filter_settling'
        quality_ok = not reason
        if at < self.suppress_until:
            reason = reason or 'timestamp_gap_recovery'
            quality_ok = False
        self.quality_reason = reason
        if quality_ok and phase == 'calibration_baseline' and self.name == 'blink' and self.bounds is None:
            self.baseline.append(y)
        rms = float(np.sqrt(np.mean(np.square(self.filtered))))
        if quality_ok and self.count % self.step == 0 and self.bounds is None and self.name == 'jaw':
            if phase == 'calibration_relax':
                self.relax.append(rms)
            elif phase == 'calibration_bite':
                self.active.append(rms)
        if events_enabled and self.name == 'blink' and self.bounds is not None:
            stats = self.pending_blink_stats or self.blink_stats
            center, _, thresholds = stats if stats is not None else (0., None, self.bounds)
            amplitude = abs(y-center)
            if not quality_ok:
                self.cancel_event(at, reason)
            elif self.pending is None:
                if amplitude <= thresholds[0]:
                    self.armed = True
                if self.armed and amplitude >= thresholds[1]:
                    self.armed = False
                    self.pending = (at, amplitude)
                    self.pending_blink_stats = stats
                    if at-self.last_event_end < c['refractory_seconds']:
                        self._event(at, False, 'refractory')
            else:
                onset, peak = self.pending
                self.pending = (onset, max(peak, amplitude))
                duration = at-onset
                if duration > c['max_duration_seconds']:
                    self._event(at, False, 'duration_too_long')
                elif amplitude <= thresholds[0]:
                    self._event(at, duration >= c['min_duration_seconds'],
                        '' if duration >= c['min_duration_seconds'] else 'duration_too_short')
        # Today's sample cannot move its own trigger line. Robust statistics resist
        # brief excursions, and a pending candidate keeps its onset reference.
        if self.blink_stats is not None and quality_ok:
            self.blink_history.append(y)
        if self.count % self.step != 0:
            return
        if self.blink_stats is not None and quality_ok:
            self.blink_stats = self._blink_statistics(*self._robust_location_scale(self.blink_history))
        amount = None
        valid = quality_ok and self.bounds is not None
        if valid and self.name == 'jaw':
            x = float(np.clip((rms-self.bounds[0])/(self.bounds[1]-self.bounds[0]), 0, 1))
            previous = x if self.smoothed is None else self.smoothed
            smoothing = c['smoothing_seconds']
            self.smoothed = previous+(x-previous)*(1 if smoothing <= 0 else 1-math.exp(-self.step/self.rate/smoothing))
            amount = self.smoothed
        if not valid:
            self.smoothed = None
        self.rows.append(dict(t=at, input=self.name, valid=bool(valid),
            quality_valid=quality_ok, reason=reason or (self.calibration_reason if not valid else ''),
            quality={f'CH{CHANNELS[self.name][0]+1}': reason}, phase=phase,
            amount=amount, rms_uv=rms, filtered_uv=y,
            bounds_uv=self.blink_stats[2] if self.blink_stats is not None else self.bounds,
            processing_support_seconds=self.size/self.rate))


class AssociationProcessor:
    """One raw source, independent branches; the approved alpha path is reused."""
    def __init__(self, config, sample_rate):
        self.config, self.rate = config, sample_rate
        rail = config['analysis']['rail_limit_uv']*config['analysis']['saturation_fraction']
        self.alpha = EnergyProcessor(config, sample_rate, 'posterior_alpha')
        self.body = {name: BodyProcessor(name, config['association'][name], sample_rate, rail)
                     for name in ('blink', 'jaw')}
        self.check, self.phase = None, None
        self.last_time = None
        self.resets = []
        self.gaps = []
        self.rows = []
        self.events = []
        self.cursors = {'alpha': 0, 'blink': 0, 'jaw': 0}
        self.event_cursor = 0

    def set_phase(self, check, phase, at):
        if check != self.check:
            self.last_time = None
        if check in self.body and phase.startswith(('validation', 'transfer')):
            self.body[check].freeze()
        self.check, self.phase = check, phase

    def reset(self, at, reason):
        if self.check == 'alpha':
            self.alpha.reset()
        elif self.check in self.body:
            branch = self.body[self.check]
            branch.cancel_event(at, reason)
            if self.check == 'blink':
                self.events.extend(branch.events[self.event_cursor:])
                self.event_cursor = len(branch.events)
            branch.reset()
        self.resets.append(dict(t=at, check=self.check, reason=reason, phase=self.phase))
        self.rows.append(dict(t=at, input=self.check, valid=False, quality_valid=False,
                              amount=None, reason=reason, phase=self.phase, quality={}))
        self.last_time = None

    def add(self, samples, times):
        c = self.config['association']
        for row, at in zip(samples, times):
            at = float(at)
            if not np.isfinite(at):
                self.reset(self.last_time or 0, 'nonfinite_timestamp')
                continue
            if self.last_time is not None:
                dt = at-self.last_time
                if dt > c['gap_seconds'] or dt < -.1:
                    branch = self.body.get(self.check)
                    recoverable = (dt > 0 and dt <= c.get('recoverable_gap_seconds', .2)
                                   and branch is not None and branch.bounds is not None
                                   and self.phase.startswith(('validation', 'transfer')))
                    if recoverable:
                        self.gaps.append(dict(t=at, previous_t=self.last_time,
                                              duration_seconds=dt, check=self.check, phase=self.phase,
                                              reason='short_timestamp_gap'))
                        branch.short_gap(at)
                    else:
                        self.reset(at, 'timestamp_gap' if dt > 0 else 'timestamp_backtrack')
                elif dt > c['missing_sample_tolerance']/self.rate:
                    self.reset(at, 'missing_samples')
            self.last_time = at
            if self.check == 'alpha':
                # Single-sample input fixes caller chunk boundaries without changing
                # filters, Welch power, calibration or brightness calculation.
                self.alpha.add(np.asarray(row)[None, :], [at])
                branch_rows = self.alpha.rows
            elif self.check in self.body:
                self.body[self.check].add_sample(row[CHANNELS[self.check][0]], at, self.phase)
                branch_rows = self.body[self.check].rows
            else:
                continue
            for feature in branch_rows[self.cursors[self.check]:]:
                data = dict(feature, input=self.check, phase=self.phase)
                self.rows.append(data)
            self.cursors[self.check] = len(branch_rows)
            if self.check == 'blink':
                self.events.extend(self.body['blink'].events[self.event_cursor:])
                self.event_cursor = len(self.body['blink'].events)

    def bounds(self, check):
        return self.alpha.alpha_bounds if check == 'alpha' else self.body[check].bounds

    def latest(self, check):
        return next((row for row in reversed(self.rows) if row['input'] == check), None)
