"""Text-only, session-local evidence for one participant's eye calibration."""

from contextlib import contextmanager

import numpy as np

from src.eeg_control_features import CHANNELS


class EyeCalibration:
    phases = ('eyes_open', 'eyes_closed') * 3
    transition_seconds = 1.0
    minimum_windows = 2
    minimum_alpha_ratio = 1.2

    def __init__(self, participant, clock, max_age):
        self.participant, self.clock, self.max_age = participant, clock, max_age
        self.index = -1
        self.started = None
        self.windows = []
        self.segments = []

    @property
    def done(self):
        return self.index == len(self.phases)

    def observe(self, start, end, first_sample, stop_sample, feature, alpha):
        if self.started is None or start < self.started + self.transition_seconds:
            return
        if not -.1 <= self.clock() - end <= self.max_age or feature['timing_quality']:
            return
        quality = feature['quality']
        values = {role: value for role, value in zip(CHANNELS, feature['energy_uv2'])
                  if not quality[role] and np.isfinite(value) and value > 0}
        if not (quality['P3'] or quality['P4']) and np.isfinite(alpha) and alpha > 0:
            values['alpha'] = alpha
        self.windows.append((end, first_sample, stop_sample, values))

    def _segment(self, at):
        evidence = {name: [] for name in (*CHANNELS, 'alpha')}
        for end, first, stop, values in self.windows:
            if end >= at:
                continue
            for name, value in values.items():
                accepted = evidence[name]
                if not accepted or first >= accepted[-1][1]:
                    accepted.append([first, stop, value])
        return dict(round=self.index // 2 + 1, condition=self.phases[self.index],
                    start_monotonic=self.started, end_monotonic=at,
                    valid_windows={name: len(rows) for name, rows in evidence.items()},
                    evidence=evidence)

    def advance(self, recorder, at, *, prompt=print):
        if self.done:
            return
        self._close_segment(recorder, at)
        self.index += 1
        if not self.done:
            self.started = at
            recorder.write('calibration_marker', at, dict(participant_id=self.participant,
                round=self.index // 2 + 1, condition=self.phases[self.index], action='start'))
            prompt(f'CAL {self.participant} round {self.index // 2 + 1}/3: '
                   f'{self.phases[self.index]}. Space marks the next phase.', flush=True)

    def _close_segment(self, recorder, at):
        if self.started is None:
            return
        segment = self._segment(at)
        self.segments.append(segment)
        recorder.write('calibration_segment', at, dict(participant_id=self.participant, **segment))
        self.started = None
        self.windows.clear()

    def report(self, at, health):
        if self.started is None:
            message = f'waiting for Space; input={health or "ready"}'
        else:
            valid = self._segment(at)['valid_windows']
            message = (f'round {self.index // 2 + 1}/3 {self.phases[self.index]}; '
                       f'valid alpha windows {valid["alpha"]}/{self.minimum_windows} minimum; '
                       f'EEG windows {min(valid[role] for role in CHANNELS)}–'
                       f'{max(valid[role] for role in CHANNELS)} per channel; input={health or "ready"}')
        print(f'CAL {self.participant}: {message}', flush=True)

    def protocol_reason(self):
        if not self.done:
            return 'protocol_interrupted'
        if any(segment['valid_windows']['alpha'] < self.minimum_windows for segment in self.segments):
            return 'insufficient_valid_alpha_windows'
        return ''

    def _summary(self):
        open_segments = self.segments[::2]
        closed_segments = self.segments[1::2]

        def values(segment, name):
            return [row[2] for row in segment['evidence'][name]]

        energy = {}
        for role in CHANNELS:
            groups = [values(segment, role) for segment in open_segments]
            if self.done and all(len(group) >= self.minimum_windows for group in groups):
                low, high = (float(value) for value in np.percentile(sum(groups, []), [5, 95]))
                energy[role] = (dict(p05_uv2=low, p95_uv2=high) if high-low > np.finfo(float).eps*max(high, 1)*32
                                else dict(reason='degenerate_energy_range'))
            else:
                energy[role] = dict(reason='insufficient_open_windows')

        alpha = None
        reason = self.protocol_reason()
        if not reason:
            opened = [values(segment, 'alpha') for segment in open_segments]
            closed = [values(segment, 'alpha') for segment in closed_segments]
            open_median, open_upper = np.percentile(sum(opened, []), [50, 75])
            closed_lower, closed_median = np.percentile(sum(closed, []), [25, 50])
            if (closed_lower > open_upper and closed_median >= self.minimum_alpha_ratio * open_median
                    and all(np.median(closed_round) > np.median(open_round)
                            for open_round, closed_round in zip(opened, closed))):
                reason = ''
                alpha = dict(open_median_uv2=float(open_median), open_p75_uv2=float(open_upper),
                             closed_p25_uv2=float(closed_lower), closed_median_uv2=float(closed_median))
            else:
                reason = 'alpha_classes_not_separable'
        return dict(participant_id=self.participant, status='incomplete' if not self.done else
                    'rejected' if reason else 'accepted', reason=reason, alpha_evidence=alpha,
                    energy_baselines=energy, segment_count=len(self.segments),
                    transition_seconds=self.transition_seconds, minimum_windows_per_segment=self.minimum_windows,
                    minimum_alpha_median_ratio=self.minimum_alpha_ratio, sample_ranges='zero_based_half_open_per_participant_raw')

    @contextmanager
    def recording(self, recorder):
        print(f'CAL {self.participant}: wait for usable input, then press Space to mark eyes open. Q exits.', flush=True)
        try:
            yield
        finally:
            at = self.clock()
            self._close_segment(recorder, at)
            summary = self._summary()
            recorder.write('calibration_summary', at, summary)
            print(f'CAL {self.participant}: {summary["status"]} {summary["reason"]}'.rstrip(), flush=True)
