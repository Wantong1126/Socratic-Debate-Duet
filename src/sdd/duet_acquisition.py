"""F2 input boundary for the performance entrypoint. No music mapping or cues.

Raw LSL stamps are preserved; each inlet maps separately into the shared
monotonic clock. Replay reuses recorded acquisition timing and participant IDs.
"""
from collections import deque
from contextlib import nullcontext
from dataclasses import asdict
import hashlib
import json
import time
import uuid

import numpy as np

from src.eeg_control_session import ControlSession
from .association_features import channel_quality
from .audition_features import posterior_alpha_powers
from .duet_calibration import EyeCalibration, energy_baseline
from .replay_source import ReplaySource
from .session_recorder import SessionRecorder

ROLES = ('F3', 'F4', 'C3', 'C4', 'P3', 'P4', 'vertical_EOG', 'jaw_EMG')


class ParticipantInput:
    def __init__(self, participant, config, rate, calibration=None, *, on_feature=None):
        if participant not in ('A', 'B') or not np.isfinite(rate) or not 80 < rate <= 2000:
            raise ValueError('participant A/B and supported sample rate required')
        self.participant, self.config, self.rate = participant, config, rate
        self.last_sample = None
        self.latest = None
        self.sample_count = self.resets = 0
        self.raw_count = 0
        self.calibration = calibration
        self.on_feature = on_feature
        self.reason = 'waiting_for_samples'
        self._reset()

    def _reset(self):
        a = self.config['analysis']
        self.window = deque(maxlen=round(self.rate*a['window_seconds']))
        self.times = deque(maxlen=self.window.maxlen)
        self.raw_indices = deque(maxlen=self.window.maxlen)
        # Only raw descriptors are exposed here. Automatic legacy normalization
        # is private and is NOT the manually marked F2 personal calibration.
        self.processor = ControlSession(self.rate, a['update_rate_hz'], a['baseline_seconds'], None,
            window_seconds=a['window_seconds'], analysis_low_hz=a['highpass_hz'],
            analysis_high_hz=a['lowpass_hz'], smoothing_seconds=a['smoothing_seconds'],
            warmup_seconds=a['warmup_seconds'], diagnostics=False, transmit=False,
            saturation_abs=a['rail_limit_uv']*a['saturation_fraction'],
            frame_callback=self._feature)
        self.latest = None

    def _feature(self, frame, at):
        a = self.config['analysis']
        window = np.asarray(self.window)
        quality = {role: channel_quality(window[:, i],
            a['rail_limit_uv']*a['saturation_fraction'], a['flatline_peak_to_peak_min'])
            for i, role in enumerate(ROLES)}
        self.latest = dict(participant_id=self.participant, sampled_at=at,
            energy_uv2=[frame.raw[f'eeg{i}_energy'] for i in range(1, 7)],
            quality=quality, window_seconds=a['window_seconds'],
            update_rate_hz=a['update_rate_hz'], calibration='pending_manual_protocol')
        span = self.times[-1]-self.times[0]
        observed = (len(self.times)-1)/span if span > 0 else 0.
        self.latest['observed_rate_hz'] = observed
        self.latest['timing_quality'] = ('' if abs(observed/self.rate-1) <=
            a['arrival_rate_tolerance'] else 'sample_rate_mismatch')
        if self.on_feature is not None:
            self.on_feature(self.times[0], self.latest)
        if self.calibration and self.calibration.started is not None:
            alpha = np.mean(posterior_alpha_powers(np.asarray(self.processor.feature_buffer), self.rate, a))
            self.calibration.observe(self.times[0], at, self.raw_indices[0], self.raw_indices[-1]+1,
                                     self.latest, float(alpha))

    def add(self, samples, stamps):
        data, times = np.asarray(samples, dtype=float), np.asarray(stamps, dtype=float)
        if data.shape != (len(times), 8) or not len(times):
            raise ValueError('expected eight raw columns and one timestamp per sample')
        first_index = self.raw_count
        self.raw_count += len(times)
        if not np.isfinite(times).all():
            self.reason = 'invalid_sample_clock'
            self._reset()
            return
        for index, (row, at) in enumerate(zip(data, times), first_index):
            if self.last_sample is not None:
                delta = at-self.last_sample
                if delta < -.1:
                    self.reason = 'backwards_sample_clock'
                    self._reset()
                    return
                if delta > .1:
                    self.resets += 1
                    self._reset()
                # Preserve original stamps in raw records. Small GUI packet
                # backtracks use the same causal running maximum as raw replay.
                at = max(at, self.last_sample)
            self.window.append(row)
            self.times.append(at)
            self.raw_indices.append(index)
            self.processor.add_chunk([row], [at])
            self.last_sample = float(at)
            self.sample_count += 1
        self.reason = '' if self.latest else 'filter_settling_or_window_pending'

    def status(self, now):
        age = None if self.last_sample is None else now-self.last_sample
        reason = self.reason
        if age is not None and (age > self.config['session']['max_age_seconds'] or age < -.1):
            reason = 'stale_or_future_samples'
        return dict(participant_id=self.participant, reason=reason,
            sample_age_seconds=age, samples=self.sample_count, resets=self.resets,
            feature=self.latest)


def replay_energy(source, baseline_start, baseline_end, end):
    """Recompute A's six energies with the F2 input processor and a marked quiet baseline."""
    saved = source.metadata['config']
    # This recording supplies a settled quiet span. The legacy 30-second UI
    # delay would skip it. Only complete windows within the labelled span fit.
    config = dict(saved, analysis=dict(saved['analysis'], warmup_seconds=0))
    windows = []

    def collect(start, feature):
        at = feature['sampled_at']
        energy = [None if feature['timing_quality'] or feature['quality'][role] or not np.isfinite(value)
                  else float(value) for role, value in zip(ROLES, feature['energy_uv2'])]
        windows.append((start, at, energy))

    participant = ParticipantInput('A', config, source.sample_rate, on_feature=collect)
    stop = int(np.searchsorted(source.relative, end))
    raw_times = source.original_lsl-source.sample_clock_origin
    index = 0
    for row in source.rows:
        if row['kind'] != 'raw':
            continue
        data = row['data']
        next_index = min(stop, index+len(data['samples']))
        stamps = raw_times[index:next_index]
        if data.get('acquisition_quality', {}).get('accepted', True) and np.isfinite(stamps).all():
            participant.add(source.samples[index:next_index], stamps)
        elif participant.last_sample is not None:
            at = float(source.relative[index])
            windows.append((at, at, [None]*6))
            participant = ParticipantInput('A', config, source.sample_rate, on_feature=collect)
        index = next_index
        if index >= stop:
            break

    baselines = {}
    for channel, role in enumerate(ROLES[:6]):
        usable = []
        next_start = baseline_start
        for start, at, energies in windows:
            value = energies[channel]
            if next_start <= start and at < baseline_end and value is not None and value > 0:
                usable.append(value)
                next_start = at
        result = (energy_baseline(usable) if len(usable) >= EyeCalibration.minimum_windows
                  else dict(reason='insufficient_quiet_windows'))
        baselines[role] = dict(result, windows=len(usable))

    frames = []
    for _, at, powers in windows:
        if at < baseline_end:
            continue
        energy = []
        for value, bounds in zip(powers, baselines.values()):
            if value is None or 'reason' in bounds:
                energy.append(None)
            else:
                low, high = bounds['p05_uv2'], bounds['p95_uv2']
                energy.append(min(1., max(0., (value-low)/(high-low))))
        frames.append(dict(t=at, energy=energy, valid=[x is not None for x in energy]))
    return sorted(frames, key=lambda frame: frame['t']), baselines


def connect_inputs(bindings, *, clock=time.monotonic):
    """Validate all bindings before opening; never allocate by discovery order."""
    from pylsl import local_clock
    from src import window_engine as lsl
    if not bindings:
        raise ValueError('select at least one participant using --stream-name-a/--stream-name-b or --source-id-a/--source-id-b')
    streams = lsl.list_openbci_lsl()
    # GUI publishers can all use the literal source_id "openbcigui". Names
    # (or name + source ID together) must therefore be usable as selectors.
    selectors = {p: {'source_id': s} if isinstance(s, str) else s
                 for p, s in bindings.items()}
    if any(not any(s.values()) for s in selectors.values()):
        raise ValueError('each participant requires an explicit stream selector')
    selected = {p: lsl.select_openbci_stream(streams, **s) for p, s in selectors.items()}
    identities = [s.uid() for s in selected.values()]
    if len(set(identities)) != len(identities):
        raise ValueError('A/B must bind different physical LSL streams')
    connections = {}
    try:
        for p, info in selected.items():
            metadata = lsl.describe_lsl_stream(info)
            if not np.isfinite(metadata.nominal_srate) or not 80 < metadata.nominal_srate <= 2000:
                raise ValueError('unsupported stream sample rate')
            if any(u.lower() != 'unknown' and lsl.normalize_uv_unit(u) != 'uV'
                   for u in metadata.channel_units):
                raise ValueError('stream units conflict with confirmed raw uV montage')
            # liblsl recovery identifies a source by source_id, which is shared
            # by stock GUI publishers. Keep the exact resolved outlet instead
            # of risking recovery onto the other person's publisher. A rebuilt
            # outlet requires an explicit fresh run and fresh clock correction.
            connection = dict(inlet=lsl.StreamInlet(info, max_buflen=10, recover=False),
                              metadata=asdict(metadata), automatic_outlet_recovery=False)
            connections[p] = connection
            correction = float(connection['inlet'].time_correction(timeout=2))
            offset = clock()-local_clock()+correction
            if not np.isfinite(offset):
                raise ValueError('invalid inlet clock correction')
            connection.update(clock_offset=offset, lsl_correction=correction)
    except BaseException:
        for connection in connections.values():
            del connection['inlet']
        raise
    return connections


def _json_samples(values):
    # Null retains missing/saturated input evidence without emitting illegal
    # JSON NaN. np.asarray(..., dtype=float) restores null to NaN on replay.
    return [[float(v) if np.isfinite(v) else None for v in row] for row in values]


def run_acquisition(args, config, *, clock=time.monotonic, sleep=time.sleep):
    from .mapping_audition import keypress, ROOT
    connections, replay = {}, None
    target = getattr(args, 'calibrate_participant', None)
    calibration = None
    duration = args.duration
    if duration is not None and (not np.isfinite(duration) or duration <= 0):
        raise ValueError('duration must be finite and positive')
    if args.mode == 'live':
        if not args.confirm_live_hardware:
            raise ValueError('live requires --confirm-live-hardware (each board: CH1-6 EEG, CH5/6 P3/P4, CH7 EOG, CH8 EMG, raw uV)')
        bindings = {}
        for p in ('A', 'B'):
            selector = dict(source_id=getattr(args, f'source_id_{p.lower()}', None),
                            stream_name=getattr(args, f'stream_name_{p.lower()}', None))
            if any(selector.values()):
                bindings[p] = {k: v for k, v in selector.items() if v is not None}
        if target:
            if set(bindings) != {target}:
                raise ValueError('calibration requires only the selected participant’s live stream')
            calibration = EyeCalibration(target, clock, config['session']['max_age_seconds'])
        connections = connect_inputs(bindings, clock=clock)
    elif args.mode == 'replay':
        if not args.session:
            raise ValueError('acquisition replay requires --session')
        replay = ReplaySource(args.session, mode='raw', clock=clock)
        config = replay.metadata['config']
    else:
        raise ValueError('--acquire-only requires --mode live or replay')
    # The legacy single-person source config names A. Duet ownership comes
    # exclusively from explicit bindings / recorded participant IDs.
    config = {**config, 'source': {k: v for k, v in config['source'].items()
                                  if k != 'participant_id'}}
    origin = clock()
    states = {}
    directory = args.acquisition_output
    if directory is None:
        directory = ROOT/'reports/sdd_v1/duet_inputs'/('session_'+uuid.uuid4().hex[:12])
    try:
        source = dict(mode=args.mode, real_eeg=args.mode == 'live',
            bindings={p: {k: v for k, v in c.items() if k != 'inlet'} for p, c in connections.items()})
        files = ('src/sdd/duet_acquisition.py', 'src/window_engine.py',
                 'src/eeg_control_session.py', 'src/eeg_control_features.py',
                 'src/eeg_preprocessing.py', 'src/sdd/association_features.py',
                 'src/sdd/mapping_audition.py', 'src/sdd/replay_source.py',
                 'src/sdd/session_recorder.py', 'src/sdd/duet_calibration.py',
                 'src/sdd/audition_features.py')
        with SessionRecorder(directory, session_id='duet-'+uuid.uuid4().hex, config=config,
                code_version=dict(files_sha256={f: hashlib.sha256((ROOT/f).read_bytes()).hexdigest()
                                                for f in files}), source=source, seed=None,
                monotonic_origin=origin, wall_origin=time.time(), allow_live_recording=True,
                extra_metadata=dict(channel_roles=ROLES, calibration='manual_eyes' if calibration else 'not_started',
                    purpose='silent performance input check', replay_of=str(args.session) if replay else None)) as recorder, (
                    calibration.recording(recorder) if calibration else nullcontext()):
            print(f'DUET INPUTS silent; Q exits; recording={directory}', flush=True)
            last_print = -float('inf')
            last_input_errors = {}
            while True:
                now = clock()
                key = keypress()
                if (duration is not None and now-origin >= duration) or key == 'q':
                    break
                if calibration and key == ' ':
                    calibration.advance(recorder, now)
                    if calibration.done:
                        break
                chunks = []
                if replay:
                    for row in replay.poll():
                        if row['kind'] != 'raw':
                            continue
                        d = row['data']
                        if tuple(d['channels']) != ROLES or d['units'] != ['uV']*8:
                            raise ValueError('replay requires confirmed eight roles and uV units')
                        mapped = d.get('acquisition_quality', {}).get('mapped_sampled_at')
                        if mapped is None:
                            raise ValueError('use a duet acquisition recording with mapped sample timing')
                        stamps = np.asarray(mapped, dtype=float)-replay.metadata['monotonic_origin']+origin
                        chunks.append((d['participant_id'], d['sample_rate'], d['samples'],
                                       d['sampled_at'], stamps))
                else:
                    for p, c in connections.items():
                        try:
                            samples, raw_stamps = c['inlet'].pull_chunk(timeout=0, max_samples=256)
                        except Exception as exc:
                            reason = f'{type(exc).__name__}: {exc}'
                            if last_input_errors.get(p) != reason:
                                recorder.write('input_error', clock(), dict(participant_id=p,
                                    reason=reason, action='If the LSL outlet was recreated, exit with Q and restart acquisition.'))
                                last_input_errors[p] = reason
                            continue
                        if len(raw_stamps):
                            last_input_errors.pop(p, None)
                            chunks.append((p, c['metadata']['nominal_srate'], samples, raw_stamps,
                                           np.asarray(raw_stamps)+c['clock_offset']))
                for p, rate, samples, raw_stamps, mapped in chunks:
                    if p not in states:
                        states[p] = ParticipantInput(p, config, rate, calibration=calibration)
                    if states[p].rate != rate:
                        raise ValueError('participant sampling rate changed')
                    try:
                        states[p].add(samples, mapped)
                    except ValueError as exc:
                        states[p].reason = 'malformed_chunk'
                        states[p]._reset()
                        recorder.write('input_error', clock(), dict(participant_id=p, reason=str(exc)))
                        continue
                    at = clock()
                    if not replay:
                        recorder.raw(at=at, sampled_at=_json_samples([raw_stamps])[0], samples=_json_samples(samples),
                            sample_rate=rate, channels=ROLES, units=['uV']*8, mode='live', participant_id=p,
                            acquisition_quality=dict(mapped_sampled_at=_json_samples([mapped])[0]))
                now = clock()
                if now-last_print >= 1 or (replay and replay.done):
                    status = {p: states[p].status(now) if p in states else
                        dict(participant_id=p, reason='disconnected') for p in ('A', 'B')}
                    recorder.write('input_status', now, status)
                    if calibration:
                        participant_status = status[target]
                        feature = participant_status.get('feature') or {}
                        quality = feature.get('quality', {})
                        health = (participant_status['reason'] or feature.get('timing_quality')
                                  or quality.get('P3') or quality.get('P4'))
                        calibration.report(now, health)
                    else:
                        print(json.dumps(status, ensure_ascii=False, allow_nan=False), flush=True)
                    last_print = now
                if replay and replay.done:
                    break
                sleep(.005)
    except KeyboardInterrupt:
        pass
    finally:
        # Destroy the inlets through pylsl. An explicit close_stream() can
        # log a transmission error even while the outlets are still sending.
        for connection in connections.values():
            del connection['inlet']
    if connections:
        print('ACQUISITION STOP; LSL inlets released.', flush=True)
    return states
