"""Unified association protocol for mapping_audition, using its existing I/O.

COMPLETE means the acquisition protocol finished, never listening/association
success. Manual records are control demonstrations with no human raw evidence.
"""
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import time
import tomllib
import uuid

import numpy as np

from src.sonification.protocol import OrganismControlSender, OrganismVoicingFrame
from .association_features import AssociationProcessor, CHANNELS, channel_quality
from .blink_protocol import BLINK_ADDRESS, BLINK_CANCEL_ADDRESS, blink_packet
from .music_mapping import MUSIC_ADDRESS, MusicMapping, manual_trajectory, music_packet
from .replay_source import RawSampleReplay
from .session_recorder import SessionRecorder
from .session_runtime import SessionRuntime
from .session_types import FrameEnvelope

ROOT = Path(__file__).resolve().parents[2]
ROLES = ['F3', 'F4', 'C3', 'C4', 'P3', 'P4', 'vertical_EOG', 'jaw_EMG']
OWNERS = {'alpha': 'brightness', 'blink': 'short loudness envelope', 'jaw': 'speed'}


def safe_json(value):
    if isinstance(value, dict):
        return {k: safe_json(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, np.ndarray)):
        return [safe_json(v) for v in value]
    if isinstance(value, (float, np.floating)):
        return float(value) if np.isfinite(value) else None
    if isinstance(value, np.generic):
        return value.item()
    return value


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions(sound_config):
    try:
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT,
            stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        commit = 'unknown'
    files = ['src/sdd/association_check.py', 'src/sdd/association_features.py',
             'src/sdd/audition_features.py', 'src/sdd/music_mapping.py',
             'src/eeg_preprocessing.py', 'src/eeg_control_session.py', 'src/eeg_control_features.py',
             'src/sdd/blink_protocol.py', 'src/sdd/replay_source.py', 'src/sdd/session_recorder.py',
             'sound/music_audition_control.scd', 'sound/eeg_harmonic_field_v2_core.scd']
    return dict(commit=commit, files_sha256={f: digest(ROOT/f) for f in files},
                sound_config_sha256=hashlib.sha256(json.dumps(sound_config, sort_keys=True).encode()).hexdigest())


def load_processing(path):
    config = tomllib.loads((ROOT/'config/live_eeg.toml').read_text(encoding='utf-8'))
    config['association'] = json.loads(Path(path).read_text(encoding='utf-8'))
    c = config['association']
    c['blink'].setdefault('adaptive_window_seconds', 6.)
    if not c['gap_seconds'] < c.get('recoverable_gap_seconds', .2) < c['outage_seconds']:
        raise ValueError('recoverable_gap_seconds must be between gap_seconds and outage_seconds')
    if sorted(c['order']) != ['alpha', 'blink', 'jaw']:
        raise ValueError('association order must contain alpha, blink and jaw once')
    for key in ('manual_seconds', 'preflight_seconds', 'outage_seconds', 'calibration_timeout_seconds', 'gap_seconds'):
        if not np.isfinite(c[key]) or c[key] <= 0:
            raise ValueError(f'invalid association {key}')
    for name in ('alpha', 'blink', 'jaw'):
        for key, value in c[name].items():
            if key == 'envelope' or value is None:
                continue
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not np.isfinite(value) or value <= 0:
                raise ValueError(f'invalid association {name}.{key}')
            if key in ('repeats', 'calibration_repeats', 'validation_repeats', 'filter_order') and int(value) != value:
                raise ValueError(f'{name}.{key} must be a positive integer')
    if c['blink']['enter_mad'] <= c['blink']['exit_mad']:
        raise ValueError('blink enter_mad must exceed exit_mad')
    if c['blink']['min_duration_seconds'] >= c['blink']['max_duration_seconds']:
        raise ValueError('blink minimum duration must be below maximum duration')
    blink_packet('config-validation', 'event', 0, 0, c['blink']['envelope'])
    return config


def selected_checks(choice, config):
    if choice == 'all':
        raise ValueError('run alpha/blink individually; jaw now uses --association-check jaw --parts A/B in the performance engine')
    return [choice]


def phase_plan(check, config, manual=False, seconds=None):
    c = config['association']
    if manual:
        return [('manual_demonstration', seconds or c['manual_seconds'])]
    if check == 'alpha':
        return [('calibration_baseline', None)] + [
            (f'validation_{condition}_round{r+1}', c['alpha']['condition_seconds'])
            for r in range(c['alpha']['repeats']) for condition in ('eyes_open', 'eyes_closed')]
    if check == 'blink':
        b = c['blink']
        return [('calibration_settle', b['settle_seconds']),
            ('calibration_baseline', b['baseline_seconds']+b['quality_window_seconds'])] + [
            (f'validation_{condition}_{r+1}', b[f'{condition}_seconds'])
            for r in range(b['repeats']) for condition in ('single', 'interval')] + [
            ('validation_no_voluntary_blink', b['control_seconds'])]
    j = c['jaw']
    return [('calibration_settle', j['settle_seconds']), ('calibration_relax', j['relax_seconds'])] + [
        (phase, j['bite_seconds'] if phase == 'calibration_bite' else j['rest_seconds'])
        for _ in range(j['calibration_repeats']) for phase in ('calibration_bite', 'calibration_relax')] + [
        (f'validation_{condition}_{r+1}', j['bite_seconds'] if condition == 'bite' else j['rest_seconds'])
        for r in range(j['validation_repeats']) for condition in ('bite', 'relax')] + [
        ('transfer_normal_reading', j['read_seconds']), ('transfer_emphasized_reading', j['read_seconds'])]


def prompt_text(check, phase):
    prefix = f'{check}: measuring ' + {'alpha': 'CH5/CH6 posterior alpha',
        'blink': 'CH7 EOG candidate excursions', 'jaw': 'CH8 jaw RMS'}[check]
    prefix += f'; changing only {OWNERS[check]}. '
    if phase == 'manual_demonstration':
        instruction = {'alpha': '手动试听明亮度，低、中、高、低。',
            'blink': '手动试听短暂响度起伏；不是眨眼检测。',
            'jaw': '手动试听咬肌速度，放松、活动、放松。'}[check]
        return prefix+instruction+'Manual sound demonstration; no physiological evidence.'
    if check == 'alpha':
        if phase.startswith('calibration'):
            instruction = '校准，请保持睁眼，等待滤波稳定与个人基线。'
        else:
            round_ = phase.rsplit('round', 1)[-1]
            instruction = f'第{round_}轮，'+('睁眼。' if 'eyes_open' in phase else '闭眼。')
    elif phase == 'calibration_settle':
        instruction = '等待独立滤波稳定，请放松。'
    elif phase == 'calibration_baseline':
        instruction = '个人基线，请看前方，不主动眨眼。'
    elif 'no_voluntary' in phase:
        instruction = '对照段，不主动眨眼，自然保持，不需强忍。'
    elif 'single' in phase:
        instruction = '请眨眼一次，然后等待。'
    elif 'interval' in phase:
        instruction = '请再眨眼一次，保持间隔，然后等待。'
    elif 'bite' in phase:
        instruction = '请短时轻咬合。'
    elif 'relax' in phase:
        instruction = '请放松下颌。'
    elif 'emphasized' in phase:
        instruction = '强调朗读：我们需要重新检查刚才使用的比较标准。'
    else:
        instruction = '正常朗读：我们需要重新检查刚才使用的比较标准。'
    return prefix+instruction


def voice_text(check, text):
    label = {'alpha': '后部alpha，连续明亮度', 'blink': '眨眼候选，短暂响度起伏',
             'jaw': '咬肌活动，速度'}[check]
    return label+'。'+text.split('. ', 1)[-1]


class Protocol:
    """One sequential protocol, with an irreversible formal-check loss gate."""
    def __init__(self, checks, config, manual=False, seconds=None):
        self.config, self.manual = config, manual
        self.checks = list(checks)
        self.plans = {name: phase_plan(name, config, manual, seconds) for name in checks}
        self.status = {name: dict(status='INCOMPLETE', reason='not_started') for name in checks}
        self.check_index, self.phase_index = 0, 0
        self.stage_started = None
        self.last_healthy = None
        self.formal_started = False
        self.done = False
        self.markers = []
        self.unavailable_channels = {}

    @property
    def check(self):
        return None if self.done else self.checks[self.check_index]

    @property
    def phase(self):
        return None if self.done else self.plans[self.check][self.phase_index][0]

    def enter(self, now, sample_t):
        self.stage_started = now
        if self.phase.startswith(('validation', 'transfer')):
            self.formal_started = True
            self.last_healthy = now
        self.markers.append(dict(check=self.check, phase=self.phase, action='start',
            sample_t=sample_t, planned_seconds=self.plans[self.check][self.phase_index][1],
            text=prompt_text(self.check, self.phase)))

    def abort(self, reason):
        if self.done:
            return
        self.status[self.check] = dict(status='INCOMPLETE', reason=reason)
        for name in self.checks[self.check_index+1:]:
            self.status[name] = dict(status='INCOMPLETE', reason='not_run_after_'+reason)
        self.done = True

    def unavailable(self, reason, now, sample_t):
        self.status[self.check] = dict(status='UNAVAILABLE', reason=reason)
        self.markers.append(dict(check=self.check, phase=self.phase, action='unavailable',
            sample_t=sample_t, reason=reason))
        self.next_check(now, sample_t)

    def next_check(self, now, sample_t):
        self.check_index += 1
        self.phase_index = 0
        self.formal_started = False
        self.last_healthy = None
        while self.check_index < len(self.checks) and self.unavailable_channels.get(self.checks[self.check_index]):
            name = self.checks[self.check_index]
            self.status[name] = dict(status='UNAVAILABLE', reason=self.unavailable_channels[name])
            self.check_index += 1
        if self.check_index == len(self.checks):
            self.done = True
        else:
            self.enter(now, sample_t)

    def advance(self, now, sample_t, healthy, processor):
        if self.done:
            return
        if self.stage_started is None:
            self.enter(now, sample_t)
            return
        outage = self.config['association']['outage_seconds']
        # Check the elapsed gap before accepting a newly recovered sample.
        if self.formal_started and now-self.last_healthy >= outage:
            self.abort('sustained_data_outage_or_invalid_control')
            return
        if healthy:
            self.last_healthy = now
        phase, duration = self.plans[self.check][self.phase_index]
        elapsed = now-self.stage_started
        if self.check == 'alpha' and duration is None:
            if not healthy:
                if elapsed >= self.config['association']['calibration_timeout_seconds']:
                    self.unavailable('alpha_calibration_timeout_or_invalid_P3_P4', now, sample_t)
                return
        elif elapsed < duration:
            return
        if self.formal_started and not healthy:
            return
        self.markers.append(dict(check=self.check, phase=self.phase, action='end', sample_t=sample_t))
        if self.phase_index+1 == len(self.plans[self.check]):
            self.status[self.check] = dict(status='COMPLETE', reason='protocol_finished; listening_and_association_not_assessed')
            self.next_check(now, sample_t)
            return
        self.phase_index += 1
        if self.phase.startswith('validation') and not self.manual and self.check in ('blink', 'jaw'):
            processor.body[self.check].freeze()
            if processor.bounds(self.check) is None:
                self.unavailable(processor.body[self.check].calibration_reason, now, sample_t)
                return
        self.enter(now, sample_t)


def montage_from_file(path, checks):
    if not path:
        raise ValueError('live association check requires --montage FILE: record actual enabled channels, positions, reference and bias')
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    for key in ('confirmed', 'enabled_channels', 'positions', 'reference', 'bias', 'units', 'raw_stream'):
        if key not in data:
            raise ValueError(f'montage missing {key}')
    if data['confirmed'] is not True or data['units'] != 'uV' or data['raw_stream'] is not True:
        raise ValueError('confirm actual montage, uV units and raw stream in montage file')
    for check in checks:
        for index in CHANNELS[check]:
            channel = f'CH{index+1}'
            if channel not in data['enabled_channels'] or not data['positions'].get(channel):
                raise ValueError(f'{check} requires enabled {channel} and its actual electrode position')
            if 'REPLACE' in data['positions'][channel]:
                raise ValueError(f'record actual {channel} wiring instead of the example placeholder')
    if not data['reference'] or not data['bias']:
        raise ValueError('record actual reference and bias connections')
    if 'REPLACE' in data['reference'] or 'REPLACE' in data['bias']:
        raise ValueError('record actual reference and bias instead of the example placeholders')
    return data


def availability(samples, config, checks):
    rail = config['analysis']['rail_limit_uv']*config['analysis']['saturation_fraction']
    return {name: '; '.join(f'CH{i+1} {reason}' for i in CHANNELS[name]
             if (reason := channel_quality(np.asarray(samples)[:, i], rail))) for name in checks}


def union_coverage(rows, rate, start, end, valid_only=False):
    from .mapping_audition import covered_seconds
    intervals = [(r['t']-1/rate, r['t']) for r in rows if not valid_only or r['valid']]
    return covered_seconds(intervals, start, end)


def make_summary(checks, processor, markers, controls, statuses, mode, raw_times):
    result = dict(mode=mode, evidence='manual sound demonstration; no human raw' if mode == 'manual' else
        'raw causal recomputation/acquisition; sent parameters do not establish listening or association success',
        blink_accuracy='unknown: no ground-truth action annotations', checks={})
    c = processor.config['association']
    result['short_timestamp_gaps'] = processor.gaps
    for name in checks:
        rows = [r for r in processor.rows if r['input'] == name]
        valid = [r for r in rows if r['valid']]
        amounts = [r['amount'] for r in valid if r.get('amount') is not None]
        music = [r for r in controls if r['check'] == name]
        events = processor.events if name == 'blink' else []
        rate = processor.config['analysis']['update_rate_hz'] if name == 'alpha' else c[name]['update_hz']
        phases = []
        for marker in markers:
            if marker.get('action') != 'start' or marker['check'] != name:
                continue
            start = marker['sample_t']
            end_marker = next((m for m in markers[markers.index(marker)+1:] if m['check'] == name
                and m['phase'] == marker['phase'] and m['action'] == 'end'), None)
            end = end_marker['sample_t'] if end_marker else (float(raw_times[-1]) if len(raw_times) else start)
            selected = [r for r in rows if start <= r['t'] <= end]
            raw_coverage = 0.
            if len(raw_times):
                from .mapping_audition import covered_seconds
                raw_coverage = covered_seconds([(t, t+1/processor.rate) for t in raw_times if start-1/processor.rate <= t <= end], start, end)
            span = max(0., end-start)
            coverage = union_coverage(selected, rate, start, end, True)
            phases.append(dict(phase=marker['phase'], start_sample_t=start, end_sample_t=end,
                finished=end_marker is not None and not end_marker.get('restart_reason'), observed_span_seconds=span,
                planned_seconds=marker.get('planned_seconds'),
                missing_planned_raw_seconds=None if marker.get('planned_seconds') is None else max(0., marker['planned_seconds']-raw_coverage),
                missing_planned_valid_seconds=None if marker.get('planned_seconds') is None else max(0., marker['planned_seconds']-coverage),
                raw_coverage_seconds=raw_coverage, missing_raw_seconds=max(0., span-raw_coverage),
                valid_coverage_seconds=coverage, missing_valid_seconds=max(0., span-coverage),
                windows_total=len(selected), windows_valid=sum(r['valid'] for r in selected)))
        fields = sorted({k for m in music for k in m.get('controls', {})})
        ranges = {k: [min(m['controls'][k] for m in music if k in m.get('controls', {})),
                      max(m['controls'][k] for m in music if k in m.get('controls', {}))] for k in fields}
        tops = [m['smoothed_amount'] for m in music if m.get('smoothed_amount') is not None]
        calibration_history = []
        for row in rows:
            bounds = row.get('bounds_uv2', row.get('bounds_uv'))
            if bounds is not None and (not calibration_history or bounds != calibration_history[-1]['range']):
                calibration_history.append(dict(sample_t=row['t'], phase=row.get('phase'), range=bounds))
        preserved_bounds = processor.bounds(name)
        if preserved_bounds is None and calibration_history:
            preserved_bounds = calibration_history[-1]['range']
        result['checks'][name] = dict(statuses[name], channels=[f'CH{i+1}' for i in CHANNELS[name]],
            calibration_range=preserved_bounds, calibration_history=calibration_history,
            current_processor_range=processor.bounds(name),
            amount_percentiles=None if not amounts else np.percentile(amounts, [0, 5, 50, 95, 100]).tolist(),
            valid_windows=len(valid), total_windows=len(rows), invalid_reasons=dict(Counter(r['reason'] for r in rows if not r['valid'])),
            phases=phases, music_parameter_ranges=ranges,
            control_top_fraction=None if not tops else float(np.mean(np.asarray(tops) >= c['top_threshold'])),
            control_top_threshold=c['top_threshold'],
            blink_prompt_count=sum(m.get('action') == 'start' and m['check'] == 'blink' and
                ('validation_single' in m['phase'] or 'validation_interval' in m['phase']) for m in markers) if name == 'blink' else None,
            candidate_count=len(events) if name == 'blink' else None,
            valid_candidate_count=sum(e['valid'] for e in events) if name == 'blink' else None,
            candidate_events=events, sent_event_parameters=[m for m in music if 'event' in m])
    return safe_json(result)


def recording_markers(directory, source):
    rows = [json.loads(line) for line in (Path(directory)/'records.jsonl').read_text(encoding='utf-8').splitlines()]
    markers = [dict(row['data']) for row in rows if row['kind'] == 'association_marker']
    if markers:
        return markers
    # Legacy alpha labels used writer/monotonic marker times. Preserve the
    # approximation explicitly; feature timestamps still use original LSL.
    first_raw = next(row for row in rows if row['kind'] == 'raw')
    offset = first_raw['t'] - (first_raw['data']['sampled_at'][-1]-source.original_lsl[0])
    for i, row in enumerate(r for r in rows if r['kind'] == 'task_marker'):
        condition = row['data']['condition']
        markers.append(dict(check='alpha', phase=f'validation_{condition}_round{i//2+1}',
            action='start', sample_t=max(0., row['t']-offset),
            legacy_marker_time='estimated from receive-time/raw-clock offset; speech onset unknown'))
    starts = list(markers)
    for i, marker in enumerate(starts):
        end = starts[i+1]['sample_t'] if i+1 < len(starts) else float(source.relative[-1])
        markers.append(dict(marker, action='end', sample_t=end))
    return sorted(markers, key=lambda m: (m['sample_t'], m['action'] == 'start'))


def recompute_recording(directory, checks, fallback_config):
    source = RawSampleReplay(directory, tolerate_invalid_timestamps=True)
    config = source.metadata['config']
    if 'association' not in config:
        # Legacy recordings support approved alpha only. Body calibration must
        # never be inferred from an unlabelled/zero-channel legacy recording.
        config = dict(config, association=fallback_config['association'])
    processor = AssociationProcessor(config, source.sample_rate)
    markers = recording_markers(directory, source)
    starts = sorted([m for m in markers if m['action'] == 'start'], key=lambda m: m['sample_t'])
    legacy_recording = 'association' not in source.metadata['config']
    schedule = [dict(check='alpha', phase='calibration_baseline', sample_t=0.)] if legacy_recording else []
    schedule += starts
    index = 0
    # Original stamps (including small packet backtracking) feed the same causal
    # path. Running-maximum relative time is used solely to schedule markers.
    raw_times = source.original_lsl-source.sample_clock_origin
    raw_chunks = [r for r in source.rows if r['kind'] == 'raw']
    accepted = np.concatenate([np.full(len(r['data']['samples']), r['data'].get('acquisition_quality', {}).get('accepted', True)) for r in raw_chunks])
    for sample_index, (row, t, scheduling_t) in enumerate(zip(source.samples, raw_times, source.relative)):
        while index < len(schedule) and (sample_index >= schedule[index]['sample_index']
                if 'sample_index' in schedule[index] else schedule[index]['sample_t'] <= scheduling_t):
            marker = schedule[index]
            processor.set_phase(marker['check'], marker['phase'], marker['sample_t'])
            index += 1
        if accepted[sample_index]:
            processor.add(np.asarray(row)[None, :], [t])
        elif sample_index == 0 or accepted[sample_index-1]:
            processor.reset(float(t) if np.isfinite(t) else 0., 'stale_or_invalid_timestamp')
    availability_ = availability(source.samples, config, checks)
    summary_path = Path(directory)/'association_check_summary.json'
    original_status = json.loads(summary_path.read_text(encoding='utf-8'))['checks'] if summary_path.exists() else {}
    statuses = {}
    for name in checks:
        valid = [r for r in processor.rows if r['input'] == name and r['valid']]
        if availability_[name] and not valid:
            statuses[name] = dict(status='UNAVAILABLE', reason=availability_[name])
        elif not valid:
            statuses[name] = dict(status='UNAVAILABLE', reason='no_valid_calibrated_data_or_saved_calibration_phases')
        elif name in original_status:
            statuses[name] = {k: original_status[name][k] for k in ('status', 'reason')}
        elif name == 'alpha':
            legacy = Path(directory)/'alpha_check_summary.json'
            status = json.loads(legacy.read_text(encoding='utf-8')).get('status', 'INCOMPLETE') if legacy.exists() else 'INCOMPLETE'
            statuses[name] = dict(status=status, reason='legacy alpha protocol status; no body evidence')
        else:
            statuses[name] = dict(status='INCOMPLETE', reason='no_saved_protocol_completion')
        formal_resets = [r for r in processor.resets if r['check'] == name and r['phase'].startswith(('validation', 'transfer'))]
        if formal_resets and statuses[name]['status'] != 'UNAVAILABLE':
            statuses[name] = dict(status='INCOMPLETE', reason=formal_resets[0]['reason'])
    return source, processor, markers, statuses


def announce_prompt(check, text, voice):
    displayed = time.monotonic()
    print(text, flush=True)
    spoken = voice_text(check, text) if check == 'alpha' and voice is not None else None
    if spoken is not None:
        voice.say(spoken)
    elif voice is not None:
        voice.cancel()
    return dict(text_display_at_monotonic=displayed, voice_text=spoken,
        voice_queued_at_monotonic=time.monotonic() if spoken is not None else None,
        voice_started_at_monotonic=None, voice_started='unknown' if spoken is not None else 'disabled')


def clip_replay_segments(segments, start=None, duration=None):
    start = 0. if start is None else start
    if not np.isfinite(start) or start < 0:
        raise ValueError('--start must be finite and nonnegative (raw sample seconds)')
    if duration is not None and (not np.isfinite(duration) or duration <= 0):
        raise ValueError('--duration must be finite and positive')
    end = float('inf') if duration is None else start+duration
    return [dict(s, start=max(s['start'], start), end=min(s['end'], end))
            for s in segments if min(s['end'], end) > max(s['start'], start)]


def replay_segments(processor, markers, checks, statuses, end):
    segments = []
    for name in checks:
        if statuses[name]['status'] == 'UNAVAILABLE':
            continue
        phases = [m for m in markers if m['check'] == name and m['action'] == 'start' and m['phase'].startswith(('validation', 'transfer'))]
        if not phases:
            valid = [r for r in processor.rows if r['input'] == name and r['valid']]
            if valid:
                segments.append(dict(check=name, phase='validation_unlabelled', start=valid[0]['t'], end=end))
        for marker in phases:
            finish = next((m for m in markers if m['check'] == name and m['phase'] == marker['phase'] and m['action'] == 'end'), None)
            stop = min(end, finish['sample_t'] if finish else end)
            valid = [r for r in processor.rows if r['input'] == name and r['valid'] and marker['sample_t'] <= r['t'] <= stop]
            if valid and stop > marker['sample_t']:
                segments.append(dict(check=name, phase=marker['phase'], start=max(marker['sample_t'], valid[0]['t']), end=stop))
    return segments


class SoundTransport:
    """Reuse audition receiver, v2 frame watchdog and one persistent voice."""
    def __init__(self, output, config, sid):
        from .mapping_audition import start_receiver
        self.process, self.log, port, self.server_port = start_receiver(output/'receiver.log')
        self.sender = OrganismControlSender(port=port)
        self.runtime = SessionRuntime(self.sender, session_id=sid, rate=config['control_hz'])
        self.config, self.sid, self.seq, self.frame_seq, self.event_seq = config, sid, 0, 0, 0
        self.mapping, self.check = None, None
        self.sent_events = set()
        self.controls = []
        self.port = port

    def cancel(self, clear_mapping=False):
        self.sender.client.send_message(BLINK_CANCEL_ADDRESS, [0, self.sid])
        self.runtime.latest = None
        if clear_mapping:
            self.check, self.mapping = None, None

    def update(self, check, amount, sample_at, now, sample_t):
        if check == 'jaw':
            raise ValueError('jaw speed uses the performance engine')
        if self.process.poll() is not None:
            raise RuntimeError('SuperCollider exited during association check')
        if self.check != check:
            self.cancel()
            self.check = check
            self.mapping = MusicMapping('brightness' if check == 'alpha' else 'colour', self.config)
        # Blink uses a fixed colour=0 reference. Only its independent events
        # alter gain; markers and quality frames never create those events.
        result = self.mapping.update(0. if check == 'blink' else amount, now)
        if self.seq == 0:
            self.sender.send_voicing(OrganismVoicingFrame.from_active(result['frequencies_hz'], result['note_weights']))
        if sample_at > self.runtime.last_sampled:
            self.runtime.offer(FrameEnvelope(self.sid, 'A', self.frame_seq, sample_at, now,
                'fixture', tuple(self.config['fixed_frame'])))
            self.frame_seq += 1
        self.runtime.tick()
        self.sender.client.send_message(MUSIC_ADDRESS, music_packet(self.sid, self.seq, result['controls']))
        self.seq += 1
        row = dict(check=check, sample_t=sample_t, sampled_at_monotonic=sample_at,
                   sent_at_monotonic=now, smoothed_amount=result['smoothed_amount'], controls=result['controls'])
        self.controls.append(row)
        return row

    def event(self, event, config, now, sample_t, age, manual=False):
        if event['event_id'] in self.sent_events or not event['valid'] or not 0 <= age <= .5:
            return None
        packet = blink_packet(self.sid, event['event_id'], self.event_seq, age, config['association']['blink']['envelope'])
        self.sender.client.send_message(BLINK_ADDRESS, packet)
        self.event_seq += 1
        self.sent_events.add(event['event_id'])
        row = dict(check='blink', sample_t=sample_t, event=event, packet=packet,
            sent_at_monotonic=now, manual=manual)
        self.controls.append(row)
        return row

    def close(self):
        self.cancel()
        self.runtime.stop('association_check_stopped')
        try:
            self.process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            from .mapping_audition import _terminate_receiver
            _terminate_receiver(self.process)
        finally:
            self.sender.close()
            self.log.close()


def run_association(args, sound_config):
    from .mapping_audition import CheckVoice, fresh_alpha_check_output, keypress, connect_live
    if args.alpha_check_output or args.invitation or args.render_all or args.actions:
        raise ValueError('association check cannot combine with --alpha-check-output, reimagination, --render-all or --actions')
    if args.check_output is None:
        raise ValueError('association check requires --check-output PATH (recording or replay/inspect report directory)')
    if args.mode != 'replay' and (args.start is not None or args.duration is not None):
        raise ValueError('association check chooses stages automatically; use --check-seconds only for manual demonstrations')
    clip_replay_segments([], args.start, args.duration)
    if args.check_seconds is not None and args.mode != 'manual':
        raise ValueError('--check-seconds applies only to manual sound demonstrations')
    if args.inspect and args.mode != 'replay':
        raise ValueError('association --inspect requires --mode replay and --session recording')
    if args.montage and args.mode != 'live':
        raise ValueError('--montage is only used by live acquisition')
    if args.session and args.mode != 'replay':
        raise ValueError('--session is only used by replay/inspect; live uses --check-output')
    if args.once or args.diagnostic:
        raise ValueError('association check cannot combine with --once or --diagnostic')
    config = load_processing(args.association_config)
    checks = selected_checks(args.association_check, config)
    output = fresh_alpha_check_output(args.check_output)
    print('ASSOCIATION CHECK output: '+str(output.resolve()), flush=True)
    print('Sequential independent checks. COMPLETE describes recorded protocol coverage, not association or comfort.', flush=True)
    if args.mode == 'replay':
        run_recording(args, sound_config, config, checks, output)
        return
    montage, inlet, metadata, rate, correction = None, None, None, 250., None
    if args.mode == 'live':
        print('WIRING CH5=P3, CH6=P4, CH7=vertical_EOG, CH8=jaw_EMG; CH1-CH4 may be unused/zero.', flush=True)
        montage = montage_from_file(args.montage, checks)
        inlet, metadata, rate, correction = connect_live(args)
    try:
        processor = AssociationProcessor(config, rate)
    except BaseException:
        del inlet
        raise
    sid = 'association-'+uuid.uuid4().hex[:12]
    origin = time.monotonic()
    recorder = SessionRecorder(output, session_id=sid, config=config, code_version=versions(sound_config),
        source=dict(mode=args.mode, real_eeg=args.mode == 'live', stream_name=args.stream_name), seed=None,
        monotonic_origin=origin, wall_origin=time.time(), allow_live_recording=args.mode == 'live',
        extra_metadata=dict(actual_montage=montage, stream_metadata=asdict(metadata) if metadata else None,
            audition_session_config=sound_config, association_checks=checks,
            voice_onset_policy='blink/jaw disabled; alpha onset unknown, text display and queue time measured separately'))
    sound, voice = None, None
    protocol = Protocol(checks, config, args.mode == 'manual', args.check_seconds)
    raw_times, preflight = [], []
    raw_origin, last_raw_wall, last_sample_t = None, None, 0.
    marker_cursor = feature_cursor = event_cursor = reset_cursor = gap_cursor = 0
    next_status, next_control, next_manual_event = 0., 0., 2.
    failed = None
    latest = None
    raw_sample_count = 0
    manual_origin = None

    def record(kind, data):
        recorder.write(kind, time.monotonic(), safe_json(data), live=args.mode == 'live')

    def flush_markers():
        nonlocal marker_cursor
        for marker in protocol.markers[marker_cursor:]:
            marker['sample_index'] = raw_sample_count
            if marker['action'] == 'start':
                processor.set_phase(marker['check'], marker['phase'], marker['sample_t'])
                sound.cancel()
                marker.update(announce_prompt(marker['check'], marker['text'], voice))
            record('association_marker', marker)
        marker_cursor = len(protocol.markers)

    try:
        sound = SoundTransport(output, sound_config, sid)
        record('receiver_transport', dict(control_port=sound.port, server_port=sound.server_port))
        voice = CheckVoice() if 'alpha' in checks else None
        if inlet:
            inlet.flush()
        preflight_started = time.monotonic()
        while not protocol.done:
            now = time.monotonic()
            key = keypress()
            if key == 'q' or key in ('r', ' ', '1', '2', '3', '4', '5', 'v'):
                protocol.abort('operator_stop' if key == 'q' else 'operator_switch_pause_or_reset')
                break
            new_events = []
            if inlet:
                from pylsl import local_clock
                samples, stamps = inlet.pull_chunk(timeout=0, max_samples=512)
                if samples:
                    data, stamp = np.asarray(samples, dtype=float), np.asarray(stamps, dtype=float)
                    raw_sample_count += len(stamp)
                    age = local_clock()-(float(stamp[-1])+correction)
                    accepted_chunk = bool(np.isfinite(stamp).all() and np.isfinite(age) and 0 <= age <= .5)
                    # Always persist received raw, even if the timestamp is stale.
                    recorder.raw(at=time.monotonic(), sampled_at=safe_json(stamp), samples=safe_json(data), sample_rate=rate,
                        channels=ROLES, units=['uV']*8, mode='live', participant_id='A',
                        acquisition_quality=dict(accepted=accepted_chunk, latest_age_seconds=safe_json(age),
                            reason='' if accepted_chunk else 'stale_or_invalid_timestamp'))
                    if raw_origin is None and np.isfinite(stamp).any():
                        raw_origin = float(stamp[np.isfinite(stamp)][0])
                        record('sample_clock_origin', dict(original_lsl=raw_origin,
                            monotonic_estimate=now-age-(stamp[-1]-raw_origin) if accepted_chunk else None))
                    if not np.isfinite(stamp).all() or not np.isfinite(age) or not 0 <= age <= .5:
                        if protocol.formal_started:
                            processor.reset(last_sample_t, 'stale_or_invalid_timestamp')
                            protocol.abort('stale_or_invalid_timestamp')
                        else:
                            processor.reset(last_sample_t, 'stale_or_invalid_timestamp')
                            inlet.flush()
                            if protocol.stage_started is not None:
                                protocol.markers.append(dict(check=protocol.check, phase=protocol.phase,
                                    action='end', sample_t=last_sample_t, restart_reason='stale_or_invalid_timestamp'))
                                protocol.phase_index = 0
                                protocol.enter(now, last_sample_t)
                                flush_markers()
                        sound.cancel(clear_mapping=True)
                        time.sleep(.01)
                        continue
                    relative = stamp-raw_origin
                    raw_times.extend(relative.tolist())
                    last_sample_t = float(relative[-1])
                    last_raw_wall = now-age
                    if protocol.stage_started is None:
                        preflight.extend(data.tolist())
                        if now-preflight_started >= config['association']['preflight_seconds']:
                            unavailable = availability(preflight, config, checks)
                            protocol.unavailable_channels = unavailable
                            for name, reason in unavailable.items():
                                if reason:
                                    print(f'UNAVAILABLE {name}: {reason}', flush=True)
                            while not protocol.done and unavailable[protocol.check]:
                                print(f'UNAVAILABLE {protocol.check}: {unavailable[protocol.check]}', flush=True)
                                protocol.status[protocol.check] = dict(status='UNAVAILABLE', reason=unavailable[protocol.check])
                                protocol.check_index += 1
                                if protocol.check_index == len(checks):
                                    protocol.done = True
                            if not protocol.done:
                                protocol.enter(now, last_sample_t)
                                flush_markers()
                                # This chunk precedes the calibration marker.
                                # Replay will also start on the following sample.
                                time.sleep(.01)
                                continue
                        else:
                            if now >= next_status:
                                print(f'CHANNEL PREFLIGHT {now-preflight_started:.1f}/{config["association"]["preflight_seconds"]}s', flush=True)
                                next_status = now+1
                            time.sleep(.01)
                            continue
                    if not protocol.done:
                        processor.add(data, relative)
                        for row in processor.rows[feature_cursor:]:
                            record('association_feature', dict(row, original_lsl_t=raw_origin+row['t']))
                        feature_cursor = len(processor.rows)
                        new_events = processor.events[event_cursor:]
                        for event in new_events:
                            record('blink_candidate', dict(event, original_lsl_t=raw_origin+event['t']))
                        event_cursor = len(processor.events)
                        for reset in processor.resets[reset_cursor:]:
                            record('processor_reset', reset)
                            sound.cancel(clear_mapping=True)
                            if protocol.formal_started:
                                protocol.abort(reset['reason'])
                            else:
                                # Start the whole current calibration again; do
                                # not use a shortened bite/relax segment after loss.
                                protocol.markers.append(dict(check=protocol.check, phase=protocol.phase,
                                    action='end', sample_t=last_sample_t, restart_reason=reset['reason']))
                                protocol.phase_index = 0
                                protocol.enter(now, last_sample_t)
                                flush_markers()
                        reset_cursor = len(processor.resets)
                        for gap in processor.gaps[gap_cursor:]:
                            record('processor_short_gap', gap)
                            print(f'SHORT RAW GAP {gap["duration_seconds"]*1000:.1f}ms '
                                  f'{gap["check"]}/{gap["phase"]}; waiting for valid samples', flush=True)
                            sound.cancel(clear_mapping=True)
                        gap_cursor = len(processor.gaps)
                elif protocol.stage_started is None and now-preflight_started >= config['association']['calibration_timeout_seconds']:
                    while not protocol.done:
                        protocol.unavailable('no_fresh_raw_samples', now, last_sample_t)
                if protocol.done:
                    break
                if last_raw_wall is None or now-last_raw_wall > .5:
                    healthy = False
                    sound.cancel(clear_mapping=True)
                else:
                    latest = processor.latest(protocol.check)
                    healthy = latest is not None and latest['valid'] and 0 <= last_sample_t-latest['t'] <= .5
                sample_at = now-max(0., (last_sample_t-(latest['t'] if latest else last_sample_t))) if last_raw_wall is not None else now
                if last_raw_wall is not None:
                    sample_at -= max(0., now-last_raw_wall)
                amount = latest.get('amount') if latest else None
                if healthy and now >= next_control:
                    row = sound.update(protocol.check, 0. if amount is None else amount, sample_at, time.monotonic(), latest['t'])
                    record('association_music_control', row)
                    next_control = now+1/sound_config['control_hz']
                for event in new_events:
                    if protocol.check == 'blink' and protocol.formal_started and healthy:
                        age = max(0., last_sample_t-event['t'])+max(0., now-last_raw_wall)
                        sent = sound.event(event, config, now, event['t'], age)
                        if sent:
                            record('blink_music_event', sent)
                if protocol.stage_started is None:
                    if now >= next_status:
                        print('Waiting for fresh raw; check OpenBCI GUI raw/LSL output.', flush=True)
                        next_status = now+2
                    time.sleep(.01)
                    continue
            else:
                if protocol.stage_started is None:
                    manual_origin = now
                    protocol.enter(now, 0.)
                    flush_markers()
                last_sample_t = now-manual_origin
                stage_elapsed = now-protocol.stage_started
                healthy = True
                if now >= next_control:
                    amount = manual_trajectory(stage_elapsed, args.check_seconds or config['association']['manual_seconds'])
                    row = sound.update(protocol.check, amount, now, time.monotonic(), last_sample_t)
                    record('association_music_control', row)
                    next_control = now+1/sound_config['control_hz']
                if protocol.check == 'blink' and stage_elapsed >= next_manual_event:
                    event = dict(event_id=f'manual-{sound.event_seq}', t=last_sample_t, valid=True,
                        reason='manual sound demonstration; not a blink detection')
                    sent = sound.event(event, config, now, last_sample_t, 0., manual=True)
                    if sent:
                        record('blink_music_event', sent)
                    next_manual_event = stage_elapsed+4.
            if now >= next_status:
                latest = processor.latest(protocol.check)
                elapsed = now-protocol.stage_started
                duration = protocol.plans[protocol.check][protocol.phase_index][1]
                if args.mode == 'manual':
                    progress = 'manual sound demonstration; no physiological measurement'
                elif protocol.check == 'alpha':
                    a = processor.config['analysis']
                    warmup = min(processor.alpha.session.total_samples/rate, a['warmup_seconds'])
                    progress = f'filter settling {warmup:.1f}/{a["warmup_seconds"]}s; valid baseline {processor.alpha.alpha_frames_seen/a["update_rate_hz"]:.1f}/{a["baseline_seconds"]}s'
                elif protocol.check == 'blink':
                    b = processor.body['blink']
                    progress = f'valid baseline {len(b.baseline)/rate:.1f}/{b.config["baseline_seconds"]}s; thresholds={b.bounds}'
                else:
                    b = processor.body['jaw']
                    progress = f'valid calibration relax={len(b.relax)/b.config["update_hz"]:.1f}s bite={len(b.active)/b.config["update_hz"]:.1f}s; frozen range={b.bounds}'
                print(f'STAGE {protocol.check}/{protocol.phase} elapsed={elapsed:.1f}/{duration if duration is not None else "until calibrated"}s valid={healthy} {progress}; reason={latest.get("reason") if latest else "waiting"}', flush=True)
                next_status = now+2.
            old_check = protocol.check
            protocol.advance(time.monotonic(), last_sample_t, healthy, processor)
            flush_markers()
            if old_check != protocol.check:
                next_manual_event = 2.
            time.sleep(.01)
    except KeyboardInterrupt:
        protocol.abort('keyboard_interrupt')
    except Exception as exc:
        failed = exc
        protocol.abort('runtime_error: '+str(exc))
    finally:
        if not protocol.done:
            protocol.abort('stopped_before_protocol_end')
        if inlet:
            reasons = ', '.join(f'{name}={s["status"]}:{s["reason"]}' for name, s in protocol.status.items())
            print('ACQUISITION STOP '+reasons+'; releasing LSL inlet.', flush=True)
            # The pylsl destructor releases the inlet cleanly. On liblsl 1.17.7,
            # explicit close_stream() emits a misleading transmission error.
            inlet = None
        # Save evidence before receiver shutdown; even audio cleanup failures
        # cannot discard raw or the acquisition outcome.
        summary = make_summary(checks, processor, protocol.markers,
            sound.controls if sound else [], protocol.status, args.mode, raw_times)
        (output/'association_check_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        record('association_result', summary)
        record('personal_calibration', {name: processor.bounds(name) for name in checks})
        if voice and processor.check == 'alpha':
            voice.say('结束。')
            record('voice_prompt', dict(text='结束。', voice_queued_at_monotonic=time.monotonic(),
                voice_started_at_monotonic=None, voice_started='unknown'))
        recorder.close()
        if voice:
            voice.close()
        if sound:
            sound.close()
        print('ASSOCIATION CHECK ended: '+str(output.resolve()), flush=True)
        print(json.dumps({name: summary['checks'][name]['status']+': '+summary['checks'][name]['reason'] for name in checks}, ensure_ascii=False), flush=True)
    if failed:
        raise failed


def saved_controls(directory):
    controls = []
    metadata = json.loads((Path(directory)/'metadata.json').read_text(encoding='utf-8'))
    sound = metadata.get('audition_session_config', {})
    for line in (Path(directory)/'records.jsonl').read_text(encoding='utf-8').splitlines():
        row = json.loads(line)
        if row['kind'] in ('association_music_control', 'blink_music_event'):
            controls.append(row['data'])
        elif row['kind'] == 'music_control' and row['data'].get('input') == 'posterior_alpha':
            # Legacy recorder omitted music EMA amount. Recover its position
            # from the actually transmitted group interpolation, when possible.
            amount = None
            if 'groups_low' in sound and sound['groups_high'][0] != sound['groups_low'][0]:
                position = (row['data']['controls']['musicGroup1']-sound['groups_low'][0])/(sound['groups_high'][0]-sound['groups_low'][0])
                amount = float(np.clip(position, 0, 1)**(1/sound.get('brightness_exponent', 1.)))
            controls.append(dict(row['data'], check='alpha', smoothed_amount=amount,
                smoothed_amount_source='recovered from actually sent group interpolation' if amount is not None else 'unknown'))
    return controls


def run_recording(args, sound_config, fallback_config, checks, output):
    from .mapping_audition import CheckVoice, keypress
    if args.session is None:
        raise ValueError('association replay/inspect requires --session PATH')
    source, processor, markers, statuses = recompute_recording(args.session, checks, fallback_config)
    output.mkdir(parents=True, exist_ok=False)
    print('RAW replay source: '+str(args.session.resolve()), flush=True)
    print('Recorded code/sound version: '+json.dumps(source.metadata.get('code_version')), flush=True)
    print('Recorded sound config: '+json.dumps(source.metadata.get('audition_session_config')), flush=True)
    current = versions(sound_config)
    print('Current code/sound version: '+json.dumps(current), flush=True)
    for name in checks:
        print(f'{name}: {statuses[name]["status"]} {statuses[name]["reason"]}', flush=True)
    summary = make_summary(checks, processor, markers, [], statuses, 'replay', source.original_lsl-source.sample_clock_origin)
    with (output/'recomputed_features.jsonl').open('x', encoding='utf-8') as file:
        for row in processor.rows:
            file.write(json.dumps(safe_json(dict(row, original_lsl_t=source.sample_clock_origin+row['t'])), ensure_ascii=False)+'\n')
    (output/'recomputed_blink_candidates.json').write_text(json.dumps(safe_json(processor.events), indent=2), encoding='utf-8')
    (output/'replay_versions.json').write_text(json.dumps(dict(recorded=source.metadata.get('code_version'), current=current), indent=2), encoding='utf-8')
    sound, voice = None, None
    controls = saved_controls(args.session) if args.inspect else []
    stopped = False
    replay_prompts = []
    segments = []
    last_replay_check = None
    try:
        segments = clip_replay_segments(
            replay_segments(processor, markers, checks, statuses, float(source.relative[-1])),
            args.start, args.duration)
        (output/'replay_segments.json').write_text(json.dumps(segments, indent=2), encoding='utf-8')
        if not segments:
            print('No valid replay stages overlap the requested raw sample time range.', flush=True)
        if not args.inspect and segments:
            sound = SoundTransport(output, sound_config, 'association-replay-'+uuid.uuid4().hex[:12])
            voice = CheckVoice() if any(s['check'] == 'alpha' for s in segments) else None
            for segment in segments:
                name = segment['check']
                last_replay_check = name
                print(f'REPLAY {name}/{segment["phase"]} sample {segment["start"]:.3f}-{segment["end"]:.3f}s', flush=True)
                replay_prompts.append(dict(segment, text=prompt_text(name, segment['phase']),
                    **announce_prompt(name, prompt_text(name, segment['phase']), voice)))
                sound.cancel()
                start = time.monotonic()
                rows = sorted([r for r in processor.rows if r['input'] == name and segment['start']-.5 <= r['t'] <= segment['end']], key=lambda r: r['t'])
                events = sorted([e for e in processor.events if e['valid'] and segment['start'] <= e['t'] < segment['end']], key=lambda e: e['t']) if name == 'blink' else []
                ri = ei = 0
                latest = None
                next_control = start
                next_status = start
                while True:
                    now = time.monotonic()
                    at = segment['start']+now-start
                    key = keypress()
                    if key == 'q' or key in ('r', ' ', '1', '2', '3', '4', '5', 'v'):
                        stopped = True
                        break
                    if at > min(segment['end'], source.relative[-1]):
                        break
                    if now >= next_status:
                        print(f'PLAYHEAD raw={at:.3f}s phase={segment["phase"]}', flush=True)
                        next_status = now+1
                    while ri < len(rows) and rows[ri]['t'] <= at:
                        latest = rows[ri]
                        ri += 1
                    healthy = latest is not None and latest['valid'] and 0 <= at-latest['t'] <= .5
                    if healthy and now >= next_control:
                        row = sound.update(name, latest.get('amount') or 0., start+latest['t']-segment['start'], now, latest['t'])
                        controls.append(row)
                        next_control = now+1/sound_config['control_hz']
                    if not healthy:
                        sound.cancel(clear_mapping=True)
                    while ei < len(events) and events[ei]['t'] <= at:
                        event = events[ei]
                        if healthy:
                            row = sound.event(event, processor.config, now, event['t'], at-event['t'])
                            if row:
                                controls.append(row)
                                print(f'BLINK raw={event["t"]:.3f}s id={event["event_id"]} '
                                      f'dip={row["packet"][5]:+.1f}dB rebound={row["packet"][6]:+.1f}dB', flush=True)
                        ei += 1
                    time.sleep(.01)
                if stopped:
                    break
    finally:
        if voice and last_replay_check == 'alpha':
            voice.say('重放结束。')
            replay_prompts.append(dict(text='重放结束。', voice_queued_at_monotonic=time.monotonic(),
                voice_started_at_monotonic=None, voice_started='unknown'))
        if voice:
            voice.close()
        if sound:
            sound.close()
        summary = make_summary(checks, processor, markers, controls, statuses, 'inspect' if args.inspect else 'replay', source.original_lsl-source.sample_clock_origin)
        summary['source_recording'] = str(args.session.resolve())
        summary['playback_stopped_early'] = stopped
        summary['audio_started'] = sound is not None
        summary['requested_raw_range'] = dict(start=args.start, duration=args.duration)
        summary['music_ranges_source'] = 'original recorded sent controls' if args.inspect else 'controls sent during this replay'
        (output/'association_check_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        with (output/'sent_controls.jsonl').open('x', encoding='utf-8') as file:
            for row in controls:
                file.write(json.dumps(safe_json(row))+'\n')
        (output/'replay_prompts.json').write_text(json.dumps(replay_prompts, ensure_ascii=False, indent=2), encoding='utf-8')
        print('ASSOCIATION CHECK ended: '+str(output.resolve()), flush=True)
