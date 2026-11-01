"""Shared causal EEG processing and bounded transmission; no demo or CLI."""
from collections import deque
import time
import numpy as np
from .eeg_control_features import CHANNELS, DESCRIPTORS, EEGControlFeatureEngine, control_names
from .eeg_preprocessing import EEGFilterConfig, StreamingEEGPreprocessor

DEFAULT_CONTROL_HZ = 2.0
MAX_CONTROL_HZ = 4.0
CONTROLS_PER_FRAME = 18


class RateLimitedControlTransmitter:
    """Keep only the newest frame and send without deadline catch-up bursts."""

    def __init__(self, sender, control_hz=DEFAULT_CONTROL_HZ, clock=time.monotonic):
        if not 0 < control_hz <= MAX_CONTROL_HZ:
            raise ValueError(f"control_hz must be in (0, {MAX_CONTROL_HZ:g}]")
        self.sender = sender
        self.control_hz = float(control_hz)
        self.interval = 1.0 / self.control_hz
        self.clock = clock
        self.next_deadline = None
        self.latest = None
        self.frames_sent = 0
        self.first_sent_at = None
        self.first_packet_count = 0

    def offer(self, controls):
        if tuple(controls) != control_names():
            raise ValueError("A control frame must contain the 18 canonical EEG controls in order.")
        values = {name: float(value) for name, value in controls.items()}
        if not all(np.isfinite(value) and 0.0 <= value <= 1.0 for value in values.values()):
            raise ValueError("All control values must be finite and within [0,1].")
        self.latest = values

    def maybe_send(self, now=None):
        if self.latest is None:
            return False
        now = self.clock() if now is None else float(now)
        if self.next_deadline is not None and now < self.next_deadline:
            return False
        self.sender.send(self.latest)
        self.frames_sent += 1
        completed_at = self.clock()
        if self.first_sent_at is None:
            self.first_sent_at = completed_at
            self.first_packet_count = self.sender.packet_count
        # Base the next deadline on completion, not the old schedule. A late
        # iteration therefore drops missed frames and can never catch up in a burst.
        self.next_deadline = completed_at + self.interval
        return True

    def seconds_until_deadline(self):
        if self.next_deadline is None:
            return 0.0
        return max(0.0, self.next_deadline - self.clock())

    def rate_snapshot(self):
        if self.frames_sent < 2 or self.first_sent_at is None:
            return 0.0, 0.0
        elapsed = max(self.clock() - self.first_sent_at, np.finfo(float).eps)
        return ((self.frames_sent - 1) / elapsed,
                (self.sender.packet_count - self.first_packet_count) / elapsed)

    @property
    def total_controls_sent(self):
        return self.sender.packet_count

    @property
    def total_packets_sent(self):
        return self.sender.packet_count


class ControlSession:
    def __init__(self, sample_rate, update_rate, baseline_seconds, sender,
                 window_seconds=2.0, analysis_low_hz=4.0, analysis_high_hz=40.0,
                 smoothing_seconds=0.5, diagnostics=True,
                 control_hz=DEFAULT_CONTROL_HZ, clock=time.monotonic,
                 frame_callback=None, transmit=True,
                 required_quality_channels=(), saturation_abs=None,
                 warmup_seconds=0, energy_log_scale=False):
        self.sample_rate, self.update_rate = float(sample_rate), float(update_rate)
        self.window_samples = int(round(window_seconds * sample_rate))
        self.update_samples = max(1, int(round(sample_rate / update_rate)))
        self.feature_buffer = deque(maxlen=self.window_samples)
        self.quality_buffer = deque(maxlen=self.window_samples)
        self.preprocessor = StreamingEEGPreprocessor(sample_rate)
        analysis_config = EEGFilterConfig(highpass_hz=analysis_low_hz, highpass_order=4,
                                          lowpass_hz=analysis_high_hz, lowpass_order=4,
                                          notch_hz=None)
        self.analysis_filter = StreamingEEGPreprocessor(sample_rate, analysis_config)
        self.engine = EEGControlFeatureEngine(sample_rate, update_rate, baseline_seconds,
                                              analysis_low_hz, analysis_high_hz,
                                              smoothing_seconds,
                                              required_quality_channels=required_quality_channels,
                                              saturation_abs=saturation_abs,
                                              energy_log_scale=energy_log_scale)
        self.warmup_samples = int(round(warmup_seconds * sample_rate))
        self.sender = sender
        self.transmitter = RateLimitedControlTransmitter(sender, control_hz, clock)
        self.frames, self.frame_times = [], []
        self.total_samples = self.last_update_sample = 0
        self.diagnostics = diagnostics
        self._last_diagnostic_second = -1
        self.calibration_seconds = float(baseline_seconds)
        self._last_valid = np.zeros(6, dtype=float)
        self.frame_callback = frame_callback
        self.transmit = bool(transmit)

    def _print_status(self, frame):
        elapsed = min(self.calibration_seconds,
                      frame.baseline_progress * self.calibration_seconds)
        if not self.engine.ready or not frame.normalized:
            print(f"CALIBRATING EEG: {elapsed:.1f} / {self.calibration_seconds:.1f} seconds")
            return
        second = int(self.total_samples / self.sample_rate)
        if second == self._last_diagnostic_second:
            return
        self._last_diagnostic_second = second
        groups = []
        for index, label in enumerate(CHANNELS, 1):
            groups.append(f"{label}  E={frame.normalized[f'eeg{index}_energy']:.2f} "
                          f"C={frame.normalized[f'eeg{index}_centroid']:.2f} "
                          f"M={frame.normalized[f'eeg{index}_mobility']:.2f}")
        frame_rate, message_rate = self.transmitter.rate_snapshot()
        print(" | ".join(groups) +
              f" | RATE frames/sec={frame_rate:.2f} OSC messages/sec={message_rate:.2f} "
              f"total OSC packets sent={self.transmitter.total_packets_sent}")

    def add_chunk(self, chunk, timestamps=None):
        raw = np.asarray(chunk, dtype=float)
        if raw.ndim != 2 or raw.shape[1] < 6:
            raise ValueError("Expected chunks shaped (samples, at least 6 channels).")
        eeg = raw[:, :6]
        repaired = eeg.copy()
        # Causal repair: an invalid sample uses only the last finite value seen
        # on that same channel (or zero before the first valid sample).
        for row in repaired:
            valid = np.isfinite(row)
            row[~valid] = self._last_valid[~valid]
            self._last_valid[valid] = row[valid]
        cleaned = self.preprocessor.process(repaired)
        feature_signal = self.analysis_filter.process(cleaned)
        last_frame = None
        for row_index, (raw_row, feature_row) in enumerate(zip(eeg, feature_signal)):
            if self.total_samples < self.warmup_samples:
                self.total_samples += 1
                continue
            self.quality_buffer.append(raw_row)
            self.feature_buffer.append(feature_row)
            self.total_samples += 1
            if len(self.feature_buffer) < self.window_samples:
                continue
            if self.total_samples - self.last_update_sample < self.update_samples:
                continue
            self.last_update_sample = self.total_samples
            frame = self.engine.update(np.asarray(self.feature_buffer), np.asarray(self.quality_buffer))
            if frame.normalized and self.transmit:
                self.transmitter.offer(frame.normalized)
            self.frames.append(frame)
            last_frame = frame
            if timestamps is not None and row_index < len(timestamps):
                self.frame_times.append(float(timestamps[row_index]))
            else:
                self.frame_times.append(self.total_samples / self.sample_rate)
            if self.frame_callback is not None:
                self.frame_callback(frame, self.frame_times[-1])
        # One large LSL chunk may contain several descriptor frames. Only the
        # newest is retained, and at most one bounded transmission occurs here.
        if self.transmit:
            self.transmitter.maybe_send()
        if self.diagnostics and last_frame is not None:
            self._print_status(last_frame)


