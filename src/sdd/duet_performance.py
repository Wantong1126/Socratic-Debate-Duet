"""Shared formal duet stages and deterministic raw replay timeline."""
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from dataclasses import asdict
from pathlib import Path
import hashlib
import json
import math
import time
import uuid

import numpy as np

from .alpha_brightness import AlphaDetector, AlphaObservation, AlphaScale, AlphaSettings, calibrate_alpha
from .association_check import load_processing, phase_plan
from .challenge import challenge_command
from .duet_acquisition import ROLES, _json_samples, connect_inputs
from .duet_calibration import EyeCalibration
from .duet_signals import DuetSignals
from .performance import (ROOT, PerformanceEngine, PerformanceScheduler, load_performance_config,
                          play_scores, voice_definitions, winter_source)
from .session_recorder import SessionRecorder

ROLES_AB = ('A', 'B')
FORMAT = 'sdd-duet-3'
TICK_SECONDS = .01
RECOVERY_WARMUP_SECONDS = .5
TAIL_SECONDS = 24
REPLAY_LEAD_SECONDS = .25


class DuetPerformance:
    def __init__(self, processing, music, seed, recorder, *, sound, prompt=print,
                 legacy_note_log=False, legacy_b_preview=False, immediate_eyes=False):
        self.immediate_eyes = immediate_eyes
        self.config, self.music = processing, music
        self.recorder, self.sound, self.prompt = recorder, sound, prompt
        self.legacy_note_log = legacy_note_log
        self.legacy_b_preview = legacy_b_preview
        self.messages = []
        self.at = 0.
        self.role, self.stage, self.stage_at = 'A', None, 0.
        self.signals, self.baselines, self.last_quality = {}, {}, {}
        self.alpha_settings = AlphaSettings(**music.get('alpha_association', {}))
        self.eye = self._new_eye()
        self.next_eye_report = 0.
        self.alpha_observations = []
        self.alpha_pending = []
        self.detector = self.alpha_quality = None
        self.continuous_alpha = music.get('alpha_brightness_mode') == 'continuous'
        self.alpha_scales = {}
        self.last_alpha_sample = {}
        self.preview = PerformanceEngine(music)
        self.preview_role = 'A'
        self.preview_node = 1002
        self.preview_audible = False
        self.eog_check_since = None
        self.eog_peak = None
        self.eog_normalized_peak = None
        self.jaw_plan = [(phase, duration) for phase, duration in phase_plan('jaw', processing)
                         if phase.startswith('calibration_')]
        blink = processing['association']['blink']
        # Finish the EOG baseline in the first calm interval, before any bite.
        settle, relax = (duration for _, duration in self.jaw_plan[:2])
        calm = blink['settle_seconds']+blink['baseline_seconds']+2*blink['quality_window_seconds']
        self.jaw_plan[1] = ('calibration_relax', max(relax, calm-settle))
        self.jaw_end = sum(duration for _, duration in self.jaw_plan)
        self.eog_end = sum(duration for _, duration in self.jaw_plan[:2])
        self.music_scheduler = PerformanceScheduler(music, seed)
        self.b_unavailable_since = None
        self.b_unavailable_seconds = 0.
        self.engine = self.music_scheduler.engine
        self.stopped = False

    def _new_eye(self):
        return EyeCalibration(self.role, lambda: self.at, self.config['session']['max_age_seconds'])

    def replay_actions(self):
        return {'raw': self.raw, 'tick': lambda at, _: self.tick(at),
                'operator_action': lambda at, data: self.action(at, data['key']),
                'challenge': lambda at, data: self.sound(at, [[at, challenge_command(data['actor'], data.get('edge'))]]),
                'stop': lambda at, _: self.stop(at)}

    def _record(self, kind, data):
        self.recorder.write(kind, self.at, data)

    def _say(self, text):
        self.prompt(text, flush=True)

    def _stage(self, stage):
        self.stage, self.stage_at = stage, self.at
        self.next_eye_report = self.at + 2
        self.last_alpha_sample.clear()
        self.eog_check_since = None
        self._record('stage', dict(stage=stage, participant_id=self.role))
        text = {
            'eyes': ('按 Space 标记第一轮睁眼。第一段包含预热，等 P3/P4 收齐再切段。' if self.immediate_eyes
                     else '等待两个后部通道有效，再按 Space 标记第一轮睁眼。每段收齐后再按 Space。'),
            'alpha': '尝试睁眼、闭眼，听音色变化。结束后按 Space 开始咬肌校准。',
            'jaw': '先放松下颌、安静看定一点，采 CH7 的静息基线。看到轻咬提示后再咬。',
            'ready': '按 V 检查一次自然眨眼的 CH7 峰值，按 R 重采咬肌和 EOG，按 Space 继续。',
            'performance': '正式演奏。Q 停止并结束录制。',
        }[stage]
        if stage == 'alpha' and self.preview_role == 'B':
            text = '尝试睁眼、闭眼，听你自己的单音如何变亮或变暗。结束后按 Space 开始咬肌校准。'
        self._say(f'{self.role or "A+B"} {stage}: {text}')

    def _report_eyes(self, at):
        """Live operator feedback only. The segment validator still owns progress."""
        current = self.signals.get(self.role)
        started = self.eye.started is not None
        count = self.eye._segment(at)['valid_windows']['alpha'] if started else 0
        minimum = self.eye.minimum_windows
        self.next_eye_report = at + 5
        if count >= minimum:
            self.next_eye_report = math.inf
            self._say(f'{self.role} P3/P4 ready，本段已收齐。按计划保持到段末再按 Space。')
            return
        if not current:
            detail = '尚未收到数据。检查 OpenBCI 的 Data Stream、Networking → LSL 和流名。'
        else:
            eeg = current.eeg
            state = eeg.status(at)
            reason = state['reason']
            if reason == 'filter_settling_or_window_pending':
                p = eeg.processor
                left = (p.warmup_samples + p.window_samples - p.total_samples) / current.rate
                detail = f'已收到数据，预热和第一个分析窗还需约 {math.ceil(max(0., left))} 秒。'
            elif reason:
                detail = f'数据中断或时间异常（{reason}），检查数据流。'
            else:
                frame = state['feature']
                problems = [f'{ch}={frame["quality"][ch]}' for ch in ('P3', 'P4') if frame['quality'][ch]]
                issue = frame['timing_quality'] or ' '.join(problems)
                if issue:
                    detail = f'信号异常（{issue}），检查采样时间和 CH5/CH6 接触。'
                elif not started:
                    detail = '已收到数据，按 Space 开始睁眼。'
                else:
                    detail = '继续保持当前状态。'
                    self.next_eye_report = at + 1
        progress = f'本段有效窗口 {count}/{minimum}。' if started else ''
        self._say(f'{self.role} P3/P4 {progress}{detail}')

    def _new_preview(self):
        self.preview = PerformanceEngine(self.music)
        self.preview_role = 'A' if self.legacy_b_preview else self.role
        self.preview_node += 1
        self.preview_audible = False
        self.alpha_quality = None
        self.alpha_pending.clear()

    def _preview_messages(self, messages):
        for at, command in messages:
            command = command.copy()
            command[2 if command[0] == 's_new' else 1] = self.preview_node
            self.messages.append([at, command])

    def _end_preview(self):
        if self.preview_audible:
            # Fade the preview voice before freeing it.
            self.messages.extend([
                [self.at, ['n_set', self.preview_node, 'transportAlive', 0, 'gate', 0]],
                [self.at+1, ['n_free', self.preview_node]],
            ])
            self.preview_audible = False

    def _finish_eyes(self):
        summary = self.eye._summary()
        self._record('calibration_summary', summary)
        try:
            # The first-live profile fits and gates alpha with the preview estimator.
            # The independent EEG summary is retained for diagnostics and replay.
            reason = self.eye.protocol_reason() if self.alpha_settings.relaxed_calibration else summary['reason']
            if reason:
                raise ValueError(reason)
            spans = {condition: [(segment['start_monotonic'], segment['end_monotonic'])
                                 for segment in self.eye.segments if segment['condition'] == condition]
                     for condition in ('eyes_open', 'eyes_closed')}
            thresholds, evidence = calibrate_alpha(self.alpha_observations, spans, self.alpha_settings,
                                                   continuous=self.continuous_alpha)
        except ValueError as exc:
            self._record('alpha_calibration', dict(participant_id=self.role, reason=str(exc)))
            self._say(f'{self.role} alpha 校准未通过（{exc}）。重新开始三轮。')
            self.eye = self._new_eye()
            self.alpha_observations.clear()
            self._stage('eyes')
            return
        fit = dict(participant_id=self.role, evidence=evidence)
        if self.continuous_alpha:
            scale = AlphaScale(*(evidence[condition]['brightness_anchor_uv2']
                                 for condition in ('eyes_open', 'eyes_closed')))
            self.alpha_scales[self.role] = scale
            fit['brightness_scale'] = asdict(scale)
        else:
            self.detector = AlphaDetector(thresholds, self.alpha_settings.confirmation_seconds)
            fit['thresholds_uv2'] = asdict(thresholds)
        self._record('alpha_calibration', fit)
        if self.alpha_settings.relaxed_calibration:
            opened = evidence['eyes_open']['percentile_uv2']
            closed = evidence['eyes_closed']['percentile_uv2']
            self._say(f'{self.role} alpha 校准通过。{self.alpha_settings.power_window_seconds:g} 秒功率窗，'
                      f'睁眼中位数 {opened:.1f}、闭眼中位数 {closed:.1f} µV²。')
        self.baselines[self.role] = summary['energy_baselines']
        self._new_preview()
        self.alpha_observations.clear()
        self._stage('alpha')

    def _body_phase(self, elapsed):
        for phase, duration in self.jaw_plan:
            if elapsed < duration:
                return phase
            elapsed -= duration
        return None

    def _body_phases(self, role, at):
        if role != self.role or self.stage != 'jaw' or at < self.stage_at:
            return None, None
        elapsed = at-self.stage_at
        return self._body_phase(elapsed), 'calibration_baseline' if elapsed < self.eog_end else None

    def _begin_jaw(self):
        for body in self.signals[self.role].body.values():
            body.reset()
        self.signals[self.role].latest_body.clear()
        self.jaw_prompt = None
        self._stage('jaw')

    def action(self, at, key):
        self.at = at
        current = self.signals.get(self.role)
        if key == 'r' and self.stage == 'ready':
            self._begin_jaw()
        elif key == 'v' and self.stage == 'ready':
            if current.body['blink'].bounds is None:
                self._say(f'{self.role} 尚无有效 CH7 基线，按 R 重采。')
            else:
                self.eog_check_since, self.eog_peak = at, None
                self.eog_normalized_peak = None
                self._say(f'{self.role} 请在接下来 4 秒内自然眨一次眼。')
        elif key == ' ' and self.stage == 'eyes':
            if self.eye.started is None and not self.immediate_eyes:
                if not current or current.status(at, {})['alpha']:
                    self._say(f'{self.role} 等待有效的 P3/P4 样本。')
                    return
                # Start once EEG windows are being emitted as well.
                if not current.eeg.latest or current.eeg.status(at)['reason']:
                    self._say(f'{self.role} 等待 EEG 滤波和分析窗就绪。')
                    return
            elif self.eye.started is not None and self.eye._segment(at)['valid_windows']['alpha'] < self.eye.minimum_windows:
                if self.immediate_eyes:
                    self._report_eyes(at)
                else:
                    self._say(f'{self.role} 本段有效 P3/P4 窗口还未收齐。')
                return
            self.eye.advance(self.recorder, at, prompt=self.prompt)
            self.next_eye_report = at + 1
            if self.eye.done:
                self._finish_eyes()
        elif key == ' ' and self.stage == 'alpha':
            self._end_preview()
            self._begin_jaw()
        elif key == ' ' and self.stage == 'ready':
            if self.role == 'A':
                self.role = 'B'
                self.eye = self._new_eye()
                self._stage('eyes')
            else:
                self.role = None
                for signals in self.signals.values():
                    blink = signals.body['blink']
                    blink.cancel_event(at, 'enter_performance')
                    blink.events.clear()
                    blink.armed = False
                self._stage('performance')
                self.messages += self.music_scheduler.start(at)
        self._flush()

    def raw(self, at, data):
        self.at = at
        role, rate = data['participant_id'], data['sample_rate']
        if role not in ROLES_AB or tuple(data['channels']) != ROLES or data['units'] != ['uV']*8:
            raise ValueError('duet raw requires participant A/B and the confirmed eight uV channels')
        samples = np.asarray(data['samples'], dtype=float)
        stamps = np.asarray(data['acquisition_quality']['mapped_sampled_at'], dtype=float)
        if samples.shape != (len(stamps), 8) or not len(stamps):
            raise ValueError('duet raw chunk has invalid sample shape')
        if role not in self.signals:
            self.signals[role] = DuetSignals(
                role, self.config, rate, self.alpha_settings, RECOVERY_WARMUP_SECONDS,
                eog_calibration=self.music.get('eog_calibration', {}).get(role))
        signals = self.signals[role]
        if signals.rate != rate:
            raise ValueError(f'participant {role} sampling rate changed')
        eyes = role == self.role and self.stage == 'eyes'
        preview = role == self.role and self.stage == 'alpha'
        signals.eeg.calibration = self.eye if eyes else None
        observations = signals.add(samples, stamps, lambda sample_at: self._body_phases(role, sample_at),
                                   track_alpha=eyes or preview or role in self.alpha_scales)
        if eyes and self.eye.started is not None:
            self.alpha_observations.extend(obs for obs in observations if obs.sampled_at >= self.eye.started)
        if preview and not self.continuous_alpha:
            self.alpha_pending.extend(obs for obs in observations if obs.sampled_at >= self.stage_at)

    def _alpha_target(self, role):
        obs = self.signals[role].posterior
        if self.last_alpha_sample.get(role) == obs.sampled_at:
            return None
        self.last_alpha_sample[role] = obs.sampled_at
        level = self.alpha_scales[role].brightness(obs.power_uv2)
        self._record('alpha_brightness', dict(participant_id=role, stage=self.stage,
                     sampled_at=obs.sampled_at, power_uv2=obs.power_uv2, brightness=level))
        return level

    def _advance_preview(self, quality):
        voice = self.preview_role
        reason = quality['alpha']
        if reason != self.alpha_quality:
            self.alpha_quality = reason
            self._record('alpha_quality', dict(participant_id=self.role, reason=reason))
            self._say(f'{self.role} alpha {"未知 " + reason if reason else "有效"}')
        if reason:
            if self.detector:
                self.detector.update(AlphaObservation(self.at, reason=reason))
            self.alpha_pending.clear()
            return
        elif not self.preview_audible:
            self.preview_audible = True
            part = '低和弦' if voice == 'A' else '弓拉颤音琴单音'
            self._say(f'{self.role} 开始发送{part}。两副耳机应同时听到，Space 会结束试听。')
            self._preview_messages([self.preview.start_voice(voice, self.at, alpha_association=True,
                                                            silent_start=voice == 'A')])
            if not self.continuous_alpha:
                self._preview_messages(self.preview.set_brightness(voice, 'normal', self.at))
            if voice == 'A':
                self._preview_messages(self.preview.emit_voicing(voice, self.at))
        if self.continuous_alpha:
            level = self._alpha_target(self.role)
            if level is not None:
                self._preview_messages(self.preview.set_brightness(voice, level, self.at))
            return
        for obs in self.alpha_pending:
            evidence_at = self.detector.update(obs)
            if evidence_at is not None:
                endpoint = 'bright' if self.detector.state == 'enhanced' else 'normal'
                self._say(f'{self.role} alpha → {endpoint}  ({obs.power_uv2:.1f} µV²)')
                self._record('alpha_transition', dict(participant_id=self.role, endpoint=endpoint,
                    state=self.detector.state, evidence_at=evidence_at, sampled_at=obs.sampled_at))
                self._preview_messages(self.preview.set_brightness(voice, endpoint, self.at))
        self.alpha_pending.clear()

    def _advance_music(self, quality):
        scheduler = self.music_scheduler
        previous_note = self.engine.last_b_note
        if self.continuous_alpha and quality['A']['alpha']:
            self.engine.states['A'].pending_target.pop('brightness', None)
        for role, status in quality.items():
            scheduler.update(role, status['energy'], [not reason for reason in status['eeg'].values()],
                             status['amount'], eog_valid=not status['blink'])
        self.messages += scheduler.advance(self.at)
        if scheduler.mode['B'] == 'muted' and self.b_unavailable_since is None:
            self.b_unavailable_since = self.at
            issues = '、'.join(dict.fromkeys(quality['B']['eeg'].values()))
            self._say(f'B 六路脑电暂时都不可用（{issues}），暂停新的单音。')
        elif scheduler.mode['B'] != 'muted' and self.b_unavailable_since is not None:
            self.b_unavailable_seconds += self.at - self.b_unavailable_since
            self.b_unavailable_since = None
            self._say('B 脑电恢复，等待下一次起音。')
        for role, signals in self.signals.items():
            blink = signals.body['blink']
            deferred = []
            for event in blink.events:
                if self.at < event['t'] <= self.at+.1:
                    deferred.append(event)
                else:
                    self.messages += scheduler.accept_blink(role, event, self.at)
            blink.events[:] = deferred
            enabled = scheduler.body_controls_active(role) and scheduler.eog_valid[role]
            if not enabled:
                blink.cancel_event(self.at, 'performance_input_unavailable')
                blink.armed = False
            signals.blink_enabled = enabled
            if self.continuous_alpha and scheduler.mode[role] == 'normal' and not quality[role]['alpha']:
                level = self._alpha_target(role)
                if level is not None:
                    self.messages += self.engine.set_brightness(role, level, self.at)
        for decision in scheduler.decisions:
            self._record('group_selection', decision)
        scheduler.decisions.clear()
        for event in self.engine.blinks:
            self._record('blink', event)
            if event['accepted']:
                gesture = 'A drift' if event['participant_id'] == 'A' else 'B tremble'
                self._say(f'{gesture}  CH7 {event["peak_uv"]:.0f} µV')
            elif event['participant_id'] == 'B' and event['valid'] and event['reason'] == 'no_current_b_note':
                self._say(f'B 检测到眨眼  CH7 {event["peak_uv"]:.0f} µV，当时旋律在休止。')
        self.engine.blinks.clear()
        note = self.engine.last_b_note
        if note and note[0] == self.at and (note is not previous_note or self.legacy_note_log):
            _, pitch, group = note
            note_data = dict(midi=pitch, group=group, speed=self.engine.states['B'].speed)
            if self.engine.winter_v2:
                note_data['bpm'] = 60*self.engine.states['B'].speed
            self._record('b_note', note_data)

    def _quality(self, role):
        if role in self.signals:
            return self.signals[role].status(self.at, self.baselines.get(role, {}))
        return dict(energy=[None]*6, eeg=dict.fromkeys(ROLES[:6], 'disconnected'),
                    stream='disconnected', blink='disconnected', jaw='disconnected',
                    alpha='disconnected', amount=None)

    def tick(self, at):
        self.at = at
        if self.stage is None:
            self._stage('eyes')
        quality = {role: self._quality(role) for role in ROLES_AB}
        if self.stage == 'eyes' and self.immediate_eyes and at >= self.next_eye_report:
            self._report_eyes(at)
        elif self.stage == 'alpha':
            self._advance_preview(quality[self.role])
            if self.preview_role == 'B' and self.preview_audible:
                # Play B's first pattern at its reference tempo. Only brightness
                # follows the participant during the preview.
                self._preview_messages(self.preview.advance(at))
        elif self.stage == 'ready' and self.eog_check_since is not None:
            blink = self.signals[self.role].body['blink']
            # Use only a valid rolling window wholly inside this prompted check.
            if (not quality[self.role]['blink'] and blink.last_time is not None
                    and blink.last_time - blink.size/blink.rate >= self.eog_check_since):
                if blink.blink_stats is None:
                    self.eog_peak = max(self.eog_peak or 0., max(map(abs, blink.filtered)))
                else:
                    center, scale, bounds = blink.blink_stats
                    peak = max(abs(sample-center) for sample in blink.filtered)
                    peak_z = peak/scale
                    if self.eog_normalized_peak is None or peak_z > self.eog_normalized_peak[0]:
                        self.eog_peak = peak
                        self.eog_normalized_peak = (peak_z, bounds[1])
            if at-self.eog_check_since >= 4:
                self.eog_check_since = None
                result = dict(participant_id=self.role, peak_uv=self.eog_peak, enter_uv=blink.bounds[1])
                if self.eog_normalized_peak is not None:
                    peak_z, enter = self.eog_normalized_peak
                    result.update(peak_z=peak_z, enter_z=blink.config['enter_mad'], enter_uv=enter)
                self._record('eog_check', result)
                if self.eog_peak is None:
                    self._say(f'{self.role} CH7 没有有效采样窗。')
                else:
                    enter = result['enter_uv']
                    reached = '达到' if self.eog_peak >= enter else '低于'
                    self._say(f'{self.role} CH7 峰值 {self.eog_peak:.0f} µV，{reached}触发线 {enter:.0f} µV。')
        elif self.stage == 'jaw':
            phase = self._body_phase(at-self.stage_at)
            if phase != self.jaw_prompt:
                self.jaw_prompt = phase
                if phase:
                    self._record('jaw_marker', dict(participant_id=self.role, phase=phase))
                    self._say(f'{self.role} '+('轻咬。' if phase == 'calibration_bite' else '放松下颌。'))
            if at-self.stage_at >= self.jaw_end:
                for name, body in self.signals[self.role].body.items():
                    body.freeze()
                    self._record('body_calibration', dict(participant_id=self.role, input=name,
                        bounds_uv=body.bounds, reason=body.calibration_reason))
                    self._say(f'{self.role} {name}: {body.calibration_reason or "校准通过"}')
                self._stage('ready')
        elif self.stage == 'performance':
            self._advance_music(quality)
        for role, status in quality.items():
            row = {key: status[key] for key in ('stream', 'eeg', 'blink', 'jaw', 'alpha')}
            if self.stage == 'performance':
                if not self.continuous_alpha:
                    row.pop('alpha')
                row['music'] = self.music_scheduler.mode[role]
            if self.last_quality.get(role) != row:
                self._record('input_quality', dict(participant_id=role, **row))
                self.last_quality[role] = row
                if self.stage == 'performance':
                    alpha_status = ''
                    if self.continuous_alpha:
                        alpha_status = ' 明暗保持' if row['alpha'] or row['music'] != 'normal' else ' 明暗有效'
                    self._say(f'{role} {row["music"]} '
                              f'EEG={sum(not reason for reason in row["eeg"].values())}/6 '
                              f'EOG={row["blink"] or "valid"} EMG={row["jaw"] or "valid"}{alpha_status}')
        self._flush()

    def _flush(self):
        if self.messages:
            self._record('music', self.messages)
            self.sound(self.at, self.messages)
            self.messages = []

    def stop(self, at):
        self.at = at
        if self.stage == 'eyes':
            self.eye._close_segment(self.recorder, at)
            self._record('calibration_summary', self.eye._summary())
        self._end_preview()
        if self.stage == 'performance':
            pending = at-self.b_unavailable_since if self.b_unavailable_since is not None else 0.
            self._say(f'合奏 {at-self.stage_at:.1f} 秒，B 六路脑电同时不可用共 '
                      f'{self.b_unavailable_seconds+pending:.1f} 秒。')
            self.messages += [[at, ['n_set', self.engine.node(role), 'gate', 0]] for role in ROLES_AB]
            # No gesture should fire after gate 0, including queued drift steps.
        self._flush()
        self._record('stage', dict(stage='stopped', participant_id=self.role))
        self.stopped = True


def _actions(path):
    if not path:
        return deque()
    rows = json.loads(path.read_text(encoding='utf-8-sig'))
    last = 0.
    for row in rows:
        if (not math.isfinite(row['at']) or row['at'] < last or row['key'] not in (' ', 'r', 'v', 'q')):
            raise ValueError('actions must be time-ordered Space, R, V or Q keys')
        last = row['at']
    return deque(rows)


def _recording_version(music):
    from .performance import sample_versions

    paths = ('config/live_eeg.toml', 'src/eeg_control_session.py', 'src/eeg_control_features.py',
             'src/eeg_preprocessing.py', 'src/sdd/duet_performance.py', 'src/sdd/duet_signals.py',
             'src/sdd/duet_audio.py', 'src/sdd/challenge.py',
             'src/sdd/duet_acquisition.py', 'src/sdd/duet_calibration.py', 'src/sdd/alpha_brightness.py',
             'src/sdd/association_features.py', 'src/sdd/performance.py',
             'src/sdd/winter_motives.py', winter_source(voice_definitions(music)['A']))
    return {**{name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in paths},
            **sample_versions()}


def live_duet(args, output):
    from .duet_audio import DuetAudio
    from .mapping_audition import keypress

    if not args.confirm_live_hardware:
        raise ValueError('duet live requires --confirm-live-hardware (raw uV and the confirmed eight channels)')
    selectors = {role: {key: getattr(args, f'{key}_{role.lower()}')
                        for key in ('stream_name', 'source_id')} for role in ROLES_AB}
    if any(not any(selector.values()) for selector in selectors.values()) or selectors['A'] == selectors['B']:
        raise ValueError('duet live requires distinct explicit LSL selectors for A and B')
    processing, music = load_processing(args.association_config), load_performance_config(args.performance_config)
    seed = 8 if args.seed is None else args.seed
    actions = _actions(args.actions)
    metadata = dict(duet_format=FORMAT, music_config=music, channel_roles=ROLES,
                    tick_seconds=TICK_SECONDS, recovery_warmup_seconds=RECOVERY_WARMUP_SECONDS)
    raw_mode = 'fixture' if args.synthetic_input else 'live'
    source = dict(mode=raw_mode, real_eeg=not args.synthetic_input, bindings=selectors,
                  scripted_actions=bool(actions))
    with ExitStack() as stack:
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        if args.synthetic_input:
            recorder = stack.enter_context(SessionRecorder(output, session_id='duet-'+uuid.uuid4().hex,
                config=processing, code_version=_recording_version(music), seed=seed, source=source,
                monotonic_origin=0., wall_origin=time.time(), allow_live_recording=True,
                extra_metadata=metadata))
            audio = None if args.no_audio else DuetAudio(output, music)
        else:
            from .take import Take
            from .mapping_audition import find_sclang
            if args.no_audio:
                raise ValueError('现场双人演出需要录音，不能使用 --no-audio')
            recorder = stack.enter_context(Take(output, find_sclang()))
            work = Path(stack.enter_context(TemporaryDirectory(prefix='ties-')))
            audio = DuetAudio(work, music, take=recorder)
        if audio:
            stack.callback(audio.close)
        origin = time.monotonic()
        at = 0.
        if audio:
            # health() dispatches synchronously within this tick. Use the same
            # timestamp for its button events and the raw data/actions that follow.
            audio.on_challenge = lambda actor, edge: recorder.write(
                'challenge', at, dict(actor=actor, edge=edge))
        recorder.write('timeline_origin', 0., dict(host_monotonic=origin, wall_clock=time.time()))
        recorder.write('audio_health', 0., dict(state='starting' if audio else 'disabled'))
        print(f'DUET LIVE • Space advances • R retries body calibration • Q stops • {output}', flush=True)
        duet = DuetPerformance(processing, music, seed, recorder,
                               sound=audio.send if audio else lambda *_: None,
                               immediate_eyes=not args.synthetic_input)
        connections, last_errors = {}, {}
        discovery, next_discovery = None, 0.
        reason = 'operator'
        try:
            while True:
                at = time.monotonic()-origin
                if audio:
                    audio.health()
                    if audio.last_reply > origin and not last_errors.get('audio'):
                        recorder.write('audio_health', at, dict(state='connected'))
                        last_errors['audio'] = 'connected'
                if discovery and discovery.done():
                    for role, connection in discovery.result().items():
                        connections[role] = connection
                        recorder.write('input_bound', at, dict(participant_id=role, **{
                            key: value for key, value in connection.items() if key != 'inlet'}))
                        print(f'{role} LSL: {connection["metadata"]["name"]}', flush=True)
                    discovery, next_discovery = None, at+1
                missing = {role: selector for role, selector in selectors.items() if role not in connections}
                if missing and discovery is None and at >= next_discovery:
                    discovery = pool.submit(connect_inputs, missing, wait_time=.35, allow_missing=True,
                        active_uids=tuple(row['metadata']['uid'] for row in connections.values()))
                for role, connection in connections.items():
                    try:
                        samples, stamps = connection['inlet'].pull_chunk(timeout=0, max_samples=256)
                    except Exception as exc:
                        error = f'{type(exc).__name__}: {exc}'
                        if last_errors.get(role) != error:
                            recorder.write('input_error', at, dict(participant_id=role, reason=error))
                            last_errors[role] = error
                        continue
                    if len(stamps):
                        last_errors.pop(role, None)
                        mapped = np.asarray(stamps)+connection['clock_offset']-origin
                        raw = dict(sampled_at=_json_samples([stamps])[0], samples=_json_samples(samples),
                            sample_rate=connection['metadata']['nominal_srate'], channels=ROLES, units=['uV']*8,
                            mode=raw_mode, participant_id=role,
                            acquisition_quality=dict(mapped_sampled_at=_json_samples([mapped])[0]))
                        recorder.raw(at=at, **raw)
                        duet.raw(at, raw)
                key = keypress()
                if actions and actions[0]['at'] <= at:
                    key = actions.popleft()['key']
                if key == 'q' or (args.duration is not None and at >= args.duration):
                    reason = 'operator' if key == 'q' else 'duration'
                    break
                if key in (' ', 'r', 'v'):
                    recorder.write('operator_action', at, dict(key=key))
                    duet.action(at, key)
                recorder.write('tick', at, {})
                duet.tick(at)
                time.sleep(max(0., origin+at+TICK_SECONDS-time.monotonic()))
        except KeyboardInterrupt:
            reason = 'keyboard_interrupt'
        except (OSError, RuntimeError, ValueError) as exc:
            reason = 'failure'
            recorder.write('runtime_error', at, dict(reason=str(exc)))
            if audio and 'Winter audio' in str(exc):
                recorder.write('audio_health', at, dict(state='lost', reason=str(exc)))
            raise
        finally:
            stop_at = max(at, time.monotonic()-origin)
            recorder.write('stop', stop_at, dict(reason=reason))
            duet.stop(stop_at)
            connections.clear()
    print(f'DUET STOP • {output}', flush=True)


class ReplayComparison:
    kinds = {'stage', 'calibration_marker', 'calibration_segment', 'calibration_summary',
             'alpha_calibration', 'alpha_quality', 'alpha_transition', 'alpha_brightness', 'jaw_marker', 'body_calibration',
             'input_quality', 'group_selection', 'blink', 'b_note', 'music', 'eog_check'}

    def __init__(self):
        self.output = deque()
        self.counts = Counter()
        self.mismatch_count = 0
        self.first_difference = None

    def write(self, kind, at, data):
        # Snapshot mutable event data the same way the live JSONL writer does.
        self.output.append(json.dumps(dict(kind=kind, t=at, data=data), sort_keys=True, allow_nan=False))

    def check(self, row):
        expected = json.dumps(row, sort_keys=True, allow_nan=False)
        actual = self.output.popleft() if self.output else None
        self.counts[row['kind']] += 1
        if actual != expected:
            self.mismatch_count += 1
            if self.first_difference is None:
                self.first_difference = dict(recorded=row, replayed=json.loads(actual) if actual else None)


def _wait_for_replay(audio, origin, at, keypress):
    while True:
        if audio:
            audio.health()
        if keypress() == 'q':
            return False
        delay = origin+at-time.monotonic() if audio else 0.
        if delay <= 0:
            return True
        time.sleep(min(.005, delay))


def _render_duet_replay(score, output, stop_at, *, start_at=0.):
    first_sound = next((at for at, msg in score if msg[0] == 'n_setn'
                        and msg[2].startswith('voiceFrequencies')), None)
    preroll = .05
    score = sorted([[at-start_at+preroll, msg] for at, msg in score], key=lambda row: row[0])
    end = max([stop_at-start_at+preroll, *(at for at, _ in score)])+TAIL_SECONDS
    score.append([end, ['c_set', 0, 0]])
    play_scores({'duet': score}, {}, output, render=True, blink=True, check_signal=False,
                rms_start=0. if first_sound is None else first_sound-start_at+preroll)


def remap_duet(args, output, directory, metadata):
    from .duet_audio import DuetAudio
    from .mapping_audition import keypress

    processing = load_processing(args.association_config)
    music = load_performance_config(args.performance_config)
    seed = metadata['seed']
    realtime = not (args.no_audio or args.render_performance)
    score, opening = [], []
    origin = wall_origin = started_at = audio = None
    with ExitStack() as stack:
        recorder = stack.enter_context(SessionRecorder(
            output, session_id='remap-'+uuid.uuid4().hex, config=processing, seed=seed,
            code_version=_recording_version(music), source=dict(mode='remap', recording=str(directory)),
            monotonic_origin=0., wall_origin=time.time(), extra_metadata=dict(music_config=music, duet_format=FORMAT)))

        def sound(at, messages):
            if duet.stage == 'performance':
                if args.render_performance:
                    score.extend(messages)
                elif audio:
                    audio.send(at, messages, timeline_origin=wall_origin)
                elif realtime:
                    opening.extend(messages)

        def prompt(*parts, **kwargs):
            if audio:
                print(*parts, **kwargs)

        duet = DuetPerformance(processing, music, seed, recorder, sound=sound, prompt=prompt)
        actions = duet.replay_actions()
        # The rehearsal operator controls new challenges during playback.
        del actions['challenge']
        print(f'DUET REMAP PREP • 正在用当前配置静默重算录制中的校准 • {output}', flush=True)
        voices = voice_definitions(music)
        print(f"音源 {winter_source(voices['A'])}  A {voices['A']}  B {voices['B']}", flush=True)
        with (directory/'records.jsonl').open(encoding='utf-8') as stream:
            for line in stream:
                row = json.loads(line)
                kind, at, data = row['kind'], row['t'], row['data']
                if kind in actions:
                    if realtime and not _wait_for_replay(audio, origin, at, keypress):
                        duet.stop(duet.at)
                        print('DUET REMAP STOP • 已停止回放', flush=True)
                        return
                    recorder.write(kind, at, data)
                    actions[kind](at, data)
                elif kind == 'stage' and data['stage'] == 'performance':
                    if duet.stage != 'performance' or duet.stage_at != at:
                        raise ValueError(f'当前配置未能在原演出起点完成双人校准，见 {output/"records.jsonl"}')
                    started_at = at
                    if realtime:
                        audio = DuetAudio(output, music)
                        stack.callback(audio.close)
                        origin = time.monotonic()-at
                        wall_origin = time.time()-at+REPLAY_LEAD_SECONDS
                        audio.send(at, opening, timeline_origin=wall_origin)
                        opening.clear()
                        print(f'DUET REMAP PLAY • 正式合奏从录制第 {at:.1f} 秒原速播放 • Q 停止', flush=True)
        if audio and duet.stopped:
            _wait_for_replay(audio, origin, duet.at+REPLAY_LEAD_SECONDS+TAIL_SECONDS, keypress)
    if started_at is None or not duet.stopped:
        raise ValueError('录制须包含完整的正式合奏起止记录')
    if args.render_performance:
        _render_duet_replay(score, output, duet.at, start_at=started_at)
    print(f'DUET REMAP COMPLETE • {output}', flush=True)


def replay_duet(args, output):
    from .duet_audio import DuetAudio
    from .mapping_audition import keypress

    directory = args.session.resolve()
    metadata = json.loads((directory/'metadata.json').read_text(encoding='utf-8'))
    version = metadata.get('duet_format')
    if version not in ('sdd-duet-1', 'sdd-duet-2', FORMAT):
        raise ValueError('formal replay requires a --performance --duet live recording')
    if args.remap_performance:
        remap_duet(args, output, directory, metadata)
        return
    output.mkdir(parents=True, exist_ok=False)
    comparison = ReplayComparison()
    score = []
    with ExitStack() as stack:
        audio = None if args.no_audio or args.render_performance else DuetAudio(output, metadata['music_config'])
        if audio:
            stack.callback(audio.close)
        def sound(at, messages):
            score.extend(messages)
            if audio:
                audio.send(at, messages)

        duet = DuetPerformance(metadata['config'], metadata['music_config'], metadata['seed'],
                               comparison, sound=sound, prompt=lambda *_, **__: None,
                               legacy_note_log=version == 'sdd-duet-1', legacy_b_preview=version != FORMAT)
        origin = time.monotonic()
        actions = duet.replay_actions()
        print(f'DUET REPLAY • {directory} • Q stops realtime playback', flush=True)
        with (directory/'records.jsonl').open(encoding='utf-8') as stream:
            for line in stream:
                row = json.loads(line)
                kind, at = row['kind'], row['t']
                if kind in actions:
                    if audio and not _wait_for_replay(audio, origin, at, keypress):
                        print('DUET REPLAY STOP • playback interrupted', flush=True)
                        return
                    actions[kind](at, row['data'])
                elif kind in comparison.kinds:
                    comparison.check(row)
    report = dict(recording=str(directory), seed=metadata['seed'], records=dict(comparison.counts),
                  completed=duet.stopped, mismatches=comparison.mismatch_count+len(comparison.output),
                  first_difference=comparison.first_difference,
                  same_source_files=metadata['code_version'] == _recording_version(metadata['music_config']))
    (output/'verification.json').write_text(json.dumps(report, indent=2, ensure_ascii=False),
                                            encoding='utf-8')
    if not report['completed'] or report['mismatches']:
        raise RuntimeError(f'duet replay did not match, see {output/"verification.json"}')
    if args.render_performance:
        _render_duet_replay(score, output, duet.at)
    print(f'DUET REPLAY VERIFIED • {output}', flush=True)


def run_duet(args):
    folder = 'duet' if args.mode == 'live' else 'duet_remap' if args.remap_performance else 'duet_replay'
    default = ROOT/'recordings'/folder
    base = args.acquisition_output if args.mode == 'live' else args.performance_output
    output = Path(base or default/(time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6])).resolve()
    if args.mode == 'live':
        if getattr(args, 'recording_test', False):
            recording_test(args, output)
        else:
            live_duet(args, output)
    else:
        replay_duet(args, output)


def recording_test(args, output):
    """Run the same recorder with the existing duet audition, without LSL."""
    from .duet_audio import DuetAudio
    from .mapping_audition import find_sclang, keypress
    from .performance import diagnostic_score, MUSIC_END
    from .take import Take

    music = load_performance_config(args.performance_config)
    score = deque(diagnostic_score(music))
    with ExitStack() as stack:
        take = stack.enter_context(Take(output, find_sclang()))
        work = Path(stack.enter_context(TemporaryDirectory(prefix='ties-')))
        audio = DuetAudio(work, music, take=take)
        stack.callback(audio.close)
        print(f'试录会保存内置话筒和音乐，请说几句话。前 6 秒音乐静音。两人都应听到 '
              f'6–14 秒低和弦、14–22 秒单音、22–30 秒合奏。Q 提前结束。{output}', flush=True)
        start = time.monotonic()
        take.change('baseline')
        while True:
            audio.health()
            t = time.monotonic()-start
            if keypress() == 'q' or t >= 6+MUSIC_END+.3:
                break
            if t >= 14:
                take.change('performance')
            elif t >= 6:
                take.change('association')
            rows = []
            while score and score[0][0] <= t-6:
                rows.append(score.popleft())
            if rows:
                audio.send(t-6, rows)
            time.sleep(.005)
        take.change(None)
    print(f'试录已保存 {output}', flush=True)
