"""Single participant audition. Default: the specified human raw replay, no LSL."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
import tomllib
import uuid
import base64
import queue
import threading
import sys

import numpy as np

from src.sonification.protocol import OrganismControlSender, OrganismVoicingFrame
from .audition_features import EnergyProcessor, recompute
from .replay_source import RawSampleReplay
from .session_runtime import SessionRuntime
from .session_types import FrameEnvelope
from .session_recorder import SessionRecorder
from .reimagination import (ReimaginationButton as InvitationButton,
    ReimaginationControlMessage as InvitationControlMessage, ReimaginationOscSender as InvitationOscSender,
    ReimaginationEnvelopeController as InvitationEnvelopeController,
    ReimaginationEnvelopeConfig as InvitationEnvelopeConfig, sample_dict)
from .music_mapping import CANDIDATES, MUSIC_ADDRESS, MusicMapping, load_config, music_packet, manual_trajectory, display_parameters

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_AUDITION_OSC_PORT = 57120
DEFAULT_AUDITION_SERVER_PORT = 57130


def find_sclang():
    options = [os.environ.get('SDD_SCLANG'), shutil.which('sclang'),
        r'D:\OpenBCI\supercollider\sclang.exe', r'C:\Program Files\SuperCollider-3.14.1\sclang.exe']
    for p in options:
        if p and Path(p).is_file():
            return str(p)
    raise RuntimeError('sclang not found; set SDD_SCLANG to the existing installation')


def prepare_replay(directory, start, clock=time.monotonic, input_name='f3_energy'):
    source = RawSampleReplay(directory, clock=clock)
    if not 0 <= start < source.relative[-1]:
        raise ValueError('fragment start is outside the recording')
    processor = EnergyProcessor(source.metadata['config'], source.sample_rate, input_name)
    end = int(np.searchsorted(source.relative, start))
    processor.add(source.samples[:end], source.relative[:end])
    if not processor.rows or not processor.rows[-1]['valid']:
        raise ValueError(f'fragment must follow valid personal calibration for {input_name}; choose --start >= 52')
    source.index = end
    source.started = clock()-start
    return source, processor


def _udp_port_available(port):
    """Check whether a localhost UDP port can be used by a new receiver."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            # sclang listens on the wildcard address. On Windows a loopback
            # probe can succeed even though that language port is occupied.
            probe.bind(('', port))
    except OSError:
        return False
    return True


def audition_port_pairs():
    for offset in range(64):
        yield DEFAULT_AUDITION_OSC_PORT + offset * 20, DEFAULT_AUDITION_SERVER_PORT + offset * 20


def receiver_port_candidates():
    """Yield isolated OSC/scsynth port pairs, preferring the documented defaults."""
    # Keep each pair in its own small block.  This permits a fresh audition to
    # run even when an interrupted older SuperCollider process still owns the
    # default 57120/57130 pair.
    for osc_port, server_port in audition_port_pairs():
        if _udp_port_available(osc_port) and _udp_port_available(server_port):
            yield osc_port, server_port


def _terminate_receiver(process):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def start_receiver(log_path):
    candidates = iter(receiver_port_candidates())
    for attempt in range(1, 65):
        try:
            osc_port, server_port = next(candidates)
        except StopIteration as exc:
            raise RuntimeError('no free UDP port pair available for SuperCollider audition') from exc
        log = log_path.open('w' if attempt == 1 else 'a', encoding='utf-8')
        log.write(f'RECEIVER_START attempt={attempt} osc_port={osc_port} server_port={server_port}\n')
        log.flush()
        environment = dict(os.environ, SDD_AUDITION_OSC_PORT=str(osc_port),
            SDD_AUDITION_SERVER_PORT=str(server_port))
        # sclang's language UDP socket receives the OSCdefs. It must bind the
        # same selected control port, independently of scsynth's server port.
        process = subprocess.Popen([find_sclang(), '-u', str(osc_port), '-D', 'scripts/run_mapping_audition.scd'],
            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=environment,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        deadline = time.monotonic()+40
        while True:
            output = log_path.read_text(encoding='utf-8', errors='replace')
            if 'MAPPING_AUDITION_READY' in output:
                return process, log, osc_port, server_port
            # A different local process may bind one of the ports after the
            # availability check.  Retry on a fresh pair instead of making the
            # operator find and kill an unrelated receiver.
            port_conflict = ('Could not open UDP port' in output
                or 'Could not bind to requested port' in output
                or 'No networking: unable to bind udp socket' in output)
            if port_conflict:
                _terminate_receiver(process)
                log.close()
                break
            if process.poll() is not None or time.monotonic() > deadline:
                _terminate_receiver(process)
                log.close()
                raise RuntimeError(f'receiver did not start; see {log_path}')
            time.sleep(.1)
    raise RuntimeError(f'receiver could not reserve an isolated UDP port pair; see {log_path}')


def keypress():
    if os.name == 'nt':
        import msvcrt
        return msvcrt.getwch().lower() if msvcrt.kbhit() else None
    return None


class EyesOpenClosedCheck:
    """Condition markers only; they never change a feature or music value."""
    phases = ('eyes_open', 'eyes_closed') * 3

    def __init__(self, seconds=20.0, outage_seconds=1.0):
        self.seconds, self.index, self.started = float(seconds), -1, None
        self.outage_seconds = outage_seconds
        self.last_healthy = None
        self.failure_reason = None
        self.finished_at = None

    def abort(self, reason, now):
        if not self.complete and self.failure_reason is None:
            self.failure_reason, self.finished_at = reason, now

    def processor_reset(self, reason, now):
        """Recover during calibration; preserve a failed trial once markers start."""
        if self.started is None:
            return False
        self.abort(reason, now)
        return True

    @property
    def status(self):
        return 'INCOMPLETE' if self.failure_reason else ('COMPLETE' if self.complete else 'RUNNING')

    def phase_at(self, at):
        if self.started is None or at < self.started:
            return -1
        return min(len(self.phases)-1, int((at-self.started)/self.seconds))

    @property
    def current(self):
        return None if self.index < 0 or self.index >= len(self.phases) else self.phases[self.index]

    @property
    def complete(self):
        return self.failure_reason is None and self.index >= len(self.phases)

    def advance(self, now, ready):
        """Return newly entered markers. Start only after valid alpha exists."""
        markers = []
        if self.failure_reason or self.complete:
            return markers
        if self.started is not None and now-self.last_healthy >= self.outage_seconds:
            self.abort('sustained_data_outage', now)
            return markers
        if ready:
            self.last_healthy = now
        if self.started is None:
            if not ready:
                return markers
            self.started, self.index = now, 0
            return [(self.current, now)]
        if not ready:
            return markers
        while not self.complete and now - self.started >= (self.index + 1) * self.seconds:
            self.index += 1
            if self.complete:
                self.finished_at = now
            else:
                markers.append((self.current, self.started + self.index * self.seconds))
        return markers



class CheckVoice:
    """Independent queued speech; never blocks acquisition or changes music."""
    def __init__(self):
        self.messages = queue.Queue()
        self.lock = threading.Lock()
        self.generation = 0
        self.process = None
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def say(self, text):
        with self.lock:
            self.messages.put((self.generation, text))

    def cancel(self):
        """Discard queued instructions and stop speech before a silent stage."""
        with self.lock:
            self.generation += 1
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()

    def _run(self):
        while True:
            message = self.messages.get()
            if message is None:
                return
            generation, text = message
            script = ("Add-Type -AssemblyName System.Speech; "
                "$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$chinese = $voice.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'zh*' } | Select-Object -First 1; "
                "if ($chinese) { $voice.SelectVoice($chinese.VoiceInfo.Name) }; "
                "$voice.Speak('" + text.replace("'", "''") + "'); $voice.Dispose()")
            try:
                with self.lock:
                    if generation != self.generation:
                        continue
                    self.process = process = subprocess.Popen(['powershell', '-NoProfile', '-EncodedCommand',
                        base64.b64encode(script.encode('utf-16-le')).decode('ascii')],
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                try:
                    _, error = process.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    raise
                if process.returncode and generation == self.generation:
                    raise subprocess.CalledProcessError(process.returncode, 'speech', stderr=error)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f'ALPHA CHECK VOICE unavailable: {exc}', flush=True)
            finally:
                with self.lock:
                    self.process = None

    def close(self):
        self.messages.put(None)
        self.worker.join(timeout=20)


def covered_seconds(intervals, start, end):
    """Union of observed intervals, clipped to the requested condition."""
    total, cursor = 0.0, start
    for left, right in sorted(intervals):
        left, right = max(start, left), min(end, right)
        if right > max(cursor, left):
            total += right-max(cursor, left)
            cursor = right
    return total

def fresh_alpha_check_output(requested):
    """Keep previous recordings and choose a new sibling for a repeated run."""
    requested = Path(requested)
    candidate, retry = requested, 0
    while candidate.exists():
        retry += 1
        candidate = requested.with_name(f'{requested.name}_retry{retry:02d}')
    return candidate


def connect_live(args):
    """Shared LSL acquisition validation for legacy and association entrypoints."""
    if not args.confirm_live_hardware or not args.stream_name:
        raise ValueError('live requires --stream-name and --confirm-live-hardware; confirm raw/uV montage')
    from src.window_engine import connect_openbci_lsl, describe_lsl_stream
    from src.window_engine import normalize_uv_unit as _unit
    inlet, info, rate = connect_openbci_lsl(5, stream_name=args.stream_name)
    try:
        metadata = describe_lsl_stream(info)
        if metadata.channel_count != 8:
            raise ValueError('live audition requires exactly eight channels')
        if any(u.lower() != 'unknown' and _unit(u) != 'uV' for u in metadata.channel_units):
            raise ValueError('live metadata units conflict with confirmed uV configuration')
        correction = inlet.time_correction(timeout=2)
    except BaseException:
        # Release the inlet through pylsl even if initialization is interrupted.
        del inlet
        raise
    return inlet, metadata, rate, correction


def run(args, config):
    # Validate ownership and raw data before opening any sound device.
    if args.input == 'posterior_alpha' and (args.candidate != 'brightness' or args.mode == 'manual'):
        raise ValueError('posterior_alpha is available only for replay/live and routes only to the approved brightness candidate')
    if args.alpha_check_output and (args.mode != 'live' or args.input != 'posterior_alpha' or args.candidate != 'brightness'):
        raise ValueError('--alpha-check-output requires --mode live --input posterior_alpha --candidate brightness')
    if args.alpha_check_output:
        requested = args.alpha_check_output
        args.alpha_check_output = fresh_alpha_check_output(requested)
        if args.alpha_check_output != requested:
            print(f'ALPHA CHECK previous output preserved: {requested}', flush=True)
        print(f'ALPHA CHECK output: {args.alpha_check_output}', flush=True)
    mapping = MusicMapping(args.candidate, config, invitation=args.invitation, diagnostic=args.diagnostic)
    source = processor = inlet = None
    if args.mode == 'replay':
        source, processor = prepare_replay(args.session, args.start, input_name=args.input)
        if args.start+args.duration > source.relative[-1]:
            raise ValueError('requested fragment extends past the actual raw recording')
        print('SOURCE replay raw recomputation: ' + str(args.session), flush=True)
        print(json.dumps(source.audit), flush=True)
    elif args.mode == 'live':
        inlet, metadata, rate, correction = connect_live(args)
        processor = EnergyProcessor(tomllib.loads((ROOT/'config/live_eeg.toml').read_text(encoding='utf-8')), rate, args.input)
        print('SOURCE live '+json.dumps(asdict(metadata))+'; 30s settling + 2s window + 20s baseline; input='+args.input, flush=True)
    else:
        print('SOURCE manual; keyboard amount or deterministic low-middle-high-low trajectory', flush=True)
    directory = ROOT/config['output_directory']/time.strftime('session_%Y%m%d_%H%M%S')
    directory.mkdir(parents=True, exist_ok=False)
    session_config = dict(config, mode=args.mode, candidate=args.candidate, input=args.input,
        input_session=str(args.session), fragment_start=args.start, reimagination=args.invitation)
    (directory/'config.json').write_text(json.dumps(session_config, indent=2), encoding='utf-8')
    process, receiver_log, osc_port, server_port = start_receiver(directory/'receiver.log')
    session_config['receiver_transport'] = dict(host='127.0.0.1', osc_port=osc_port,
        server_port=server_port)
    (directory/'config.json').write_text(json.dumps(session_config, indent=2), encoding='utf-8')
    print(f'RECEIVER control UDP {osc_port}; SuperCollider server UDP {server_port}', flush=True)
    sender = OrganismControlSender(port=osc_port)
    sid = 'audition-'+uuid.uuid4().hex[:12]
    alpha_check = EyesOpenClosedCheck() if args.alpha_check_output else None
    voice = CheckVoice() if alpha_check else None
    raw_intervals = []
    valid_intervals = []
    recorder = None
    alpha_check_alpha_rows, alpha_check_music_rows = [], []
    if alpha_check:
        # RawSampleReplay reconstructs its processor from metadata.config. Keep
        # the actual live processor configuration there; audition-only state is
        # a separately named record and cannot overwrite acquisition settings.
        recorder = SessionRecorder(args.alpha_check_output, session_id=sid, config=processor.config,
            code_version={'entry': 'src.sdd.mapping_audition', 'input': 'posterior_alpha'},
            source={'mode': 'live', 'real_eeg': True, 'stream_name': args.stream_name}, seed=None,
            monotonic_origin=time.monotonic(), wall_origin=time.time(), allow_live_recording=True,
            extra_metadata={'audition_session_config': session_config})
        print('ALPHA CHECK: after calibration, follow each prompt for 20 seconds: OPEN, CLOSED, repeated three times. Markers only label conditions; they do not control sound.', flush=True)
        print('ALPHA CHECK 正在校准，无需按键。保持睁眼，等待约52秒连续有效数据；听到第1轮提示后再按提示操作。', flush=True)
        voice.say('正在校准，请保持睁眼，等待第一轮提示，无需按键')
        # Discard samples queued while SuperCollider was starting.
        inlet.flush()
    controller = InvitationEnvelopeController(InvitationEnvelopeConfig(**config['reimagination']))
    runtime = SessionRuntime(sender, session_id=sid, invitation_controller=controller,
        rate=config['control_hz'])
    invitation_sender = InvitationOscSender(client=sender.client)
    button = InvitationButton(session_id=sid, source=args.reimagination_source, target='A',
        prompt_id='question_weighing_criterion', clock=lambda: now)
    frame_seq = music_seq = invitation_seq = 0
    previous_voicing = None
    voicing_at = -1e9
    last_feature = last_feature_at = None
    last_row_count = len(processor.rows) if processor else 0
    started = time.monotonic()
    action_started = started
    actions = json.loads(args.actions.read_text(encoding='utf-8')) if args.actions else []
    action_index = 0
    if source:
        source.started = started-args.start
    paused, ended, manual_amount = False, False, None
    paused_since = None
    last_print, next_manual, last_event, term_index = -1e9, started, None, 0
    pending_candidate = None
    recorded_feature_count = 0
    next_calibration_status = started
    last_raw_at = None

    def record_feature_rows():
        """Persist each alpha result, including invalid windows, only when opted in."""
        nonlocal recorded_feature_count
        if not recorder:
            return
        for row in processor.rows[recorded_feature_count:]:
            data = {key: value for key, value in row.items() if key not in ('t',)}
            for key, value in list(data.items()):
                if isinstance(value, float) and not np.isfinite(value):
                    data[key] = None
            at = time.monotonic()-max(0, local_clock()-(row['t']+correction))
            phase = alpha_check.phase_at(at)
            condition = alpha_check.phases[phase] if phase >= 0 else None
            data['condition'] = condition
            if row['valid']:
                valid_intervals.append((at-1/processor.config['analysis']['update_rate_hz'], at))
            recorder.write('posterior_alpha', time.monotonic(), data, live=True)
            alpha_check_alpha_rows.append((phase, condition, data))
        recorded_feature_count = len(processor.rows)

    def save_alpha_check_summary():
        if not recorder:
            return
        rounds = []
        for index, condition in enumerate(EyesOpenClosedCheck.phases):
            alpha = [row for phase, _, row in alpha_check_alpha_rows if phase == index]
            music = [row for phase, _, row in alpha_check_music_rows if phase == index]
            valid = [row for row in alpha if row['valid']]
            amounts = [row['amount'] for row in valid]
            powers = [row['raw_posterior_alpha_uv2'] for row in valid]
            groups = {f'musicGroup{i}': [row['controls'][f'musicGroup{i}'] for row in music] for i in range(1, 5)}
            span = lambda values: None if not values else [float(min(values)), float(np.median(values)), float(max(values))]
            begin = (alpha_check.started or 0)+index*alpha_check.seconds
            end = begin+alpha_check.seconds
            raw_coverage = covered_seconds(raw_intervals, begin, end) if alpha_check.started is not None else 0
            valid_coverage = covered_seconds(valid_intervals, begin, end) if alpha_check.started is not None else 0
            rounds.append({'raw_data_coverage_seconds': raw_coverage,
                'valid_control_coverage_seconds': valid_coverage,
                'missing_raw_seconds': max(0, alpha_check.seconds-raw_coverage),
                'missing_valid_seconds': max(0, alpha_check.seconds-valid_coverage),
                'windows_invalid': len(alpha)-len(valid),
                'windows_missing': max(0, round(alpha_check.seconds*processor.config['analysis']['update_rate_hz'])-len(alpha)),
                'expected_windows': round(alpha_check.seconds*processor.config['analysis']['update_rate_hz']),
                'control_top_fraction': None if not music else float(np.mean([row['amount'] >= .98 for row in music])),
                'alpha_amount_top_fraction': None if not amounts else float(np.mean(np.asarray(amounts) >= .98)),
                'round': index // 2 + 1, 'condition': condition,
                'windows_total': len(alpha), 'windows_valid': len(valid),
                'posterior_alpha_uv2_min_median_max': span(powers),
                'amount_min_median_max': span(amounts),
                'brightness_groups_min_max': {name: None if not values else [float(min(values)), float(max(values))] for name, values in groups.items()}})
        output = Path(args.alpha_check_output)/'alpha_check_summary.json'
        output.write_text(json.dumps({'status': alpha_check.status, 'failure_reason': alpha_check.failure_reason,
            'control_top_threshold': .98, 'control_top_definition': 'brightness smoothed control amount >= 0.98; fraction of transmitted controls', 'input': 'posterior_alpha', 'unit': 'uV^2',
            'protocol': 'eyes_open_20s, eyes_closed_20s, repeated three times; markers do not control sound',
            'rounds': rounds}, indent=2), encoding='utf-8')
        for row in rounds:
            print('ALPHA SUMMARY round={round} condition={condition} valid={windows_valid}/{windows_total} coverage={raw_data_coverage_seconds:.2f}s valid_coverage={valid_control_coverage_seconds:.2f}s missing={missing_raw_seconds:.2f}s top={control_top_fraction} alpha={posterior_alpha_uv2_min_median_max} amount={amount_min_median_max} brightness={brightness_groups_min_max}'.format(**row), flush=True)
    if alpha_check:
        print('ALPHA CHECK 自动运行：Q停止；空格、R或数字切换键会中止本次检查。', flush=True)
    else:
        print('KEYS 1 level | 2 melody | 3 brightness | 4 sound colour | 5 harmony', flush=True)
        print('SPACE pause/resume | R repeat/reset | V enable/disable reimagination | I reimagine | E end | D decline | Q stop | +/- manual amount | T trajectory', flush=True)
        print('Reimagination '+('enabled' if args.invitation else 'disabled; restart with --reimagination on a compatible candidate or press V'), flush=True)
    try:
        with (directory/'controls.jsonl').open('w', encoding='utf-8') as log:
            def write(kind, data):
                log.write(json.dumps(dict(kind=kind, data=data), allow_nan=False)+'\n')
                log.flush()
            while True:
                now = time.monotonic()
                if process.poll() is not None:
                    raise RuntimeError('SuperCollider exited during audition')
                key = keypress()
                if action_index < len(actions) and now-action_started >= actions[action_index]['at']:
                    key = actions[action_index]['key']
                    print('SCRIPTED_KEY '+repr(key), flush=True)
                    action_index += 1
                if alpha_check and key in ('r', ' ', '1', '2', '3', '4', '5'):
                    alpha_check.abort('operator_pause_or_processor_reset', now)
                    break
                if key == 'q':
                    break
                if key == 'v':
                    sample = controller.advance('A', now)
                    if sample.invitation_amount > 0 or sample.phase in ('attack', 'hold', 'release'):
                        print('End the current reimagination with E and wait for release before toggling.', flush=True)
                    else:
                        try:
                            MusicMapping(mapping.candidate, config, invitation=not args.invitation, diagnostic=args.diagnostic)
                        except ValueError as exc:
                            print(exc, flush=True)
                        else:
                            args.invitation = not args.invitation
                            mapping.invitation = args.invitation
                            print('Reimagination '+('enabled' if args.invitation else 'disabled'), flush=True)
                if key and key in '12345':
                    candidate = CANDIDATES[int(key)-1]
                    try:
                        MusicMapping(candidate, config, invitation=args.invitation, diagnostic=args.diagnostic)
                    except ValueError as exc:
                        print(exc, flush=True)
                    else:
                        pending_candidate = candidate
                        key = 'r'
                if key == 'r':
                    # Pause transport during causal pre-roll; no packet catch-up.
                    controller.pause('A', now)
                    if source:
                        source, processor = prepare_replay(args.session, args.start, input_name=args.input)
                    elif processor:
                        processor = EnergyProcessor(processor.config, processor.sample_rate, args.input)
                        inlet.flush()
                    started = time.monotonic()
                    if source:
                        source.started = started-args.start
                    now = started
                    paused = ended = False
                    paused_since = None
                    last_feature = last_feature_at = None
                    last_row_count = len(processor.rows) if processor else 0
                    recorded_feature_count = 0
                    mapping = MusicMapping(pending_candidate or mapping.candidate, config,
                        invitation=args.invitation, diagnostic=args.diagnostic)
                    pending_candidate = None
                    previous_voicing = None
                    print('RESTART reset filters/window/calibration/smoothing; candidate='+mapping.candidate, flush=True)
                if key == ' ':
                    paused = not paused
                    if paused:
                        paused_since = now
                        controller.pause('A', now)
                        if source:
                            source.pause()
                    else:
                        started += now-paused_since
                        if source:
                            source.resume()
                        if inlet:
                            inlet.flush()
                            processor = EnergyProcessor(processor.config, processor.sample_rate, args.input)
                            last_row_count = 0
                            recorded_feature_count = 0
                    print('PAUSED' if paused else 'RESUMED', flush=True)
                if key in ('+', '-') and args.mode == 'manual':
                    manual_amount = min(1, max(0, (.5 if manual_amount is None else manual_amount)+(.1 if key == '+' else -.1)))
                if key == 't':
                    manual_amount = None
                if key == 'i' and args.invitation and not paused and not ended:
                    event = button.press()
                    accepted = controller.invite(event)
                    write('reimagination_event', dict(event.to_dict(), accepted=accepted))
                    if accepted:
                        last_event = event
                    print(f'BUTTON PRESSED source={event.source} target=A accepted={accepted}', flush=True)
                if key in ('e', 'd'):
                    (controller.end if key == 'e' else controller.decline)('A', now)
                elapsed = now-started
                if not paused and not ended:
                    if source:
                        samples, original, relative = source.poll_samples()
                        processor.add(samples, relative)
                        if len(processor.rows) > last_row_count:
                            last_feature = processor.rows[-1]
                            last_feature_at = source.started+last_feature['t']
                            last_row_count = len(processor.rows)
                        elapsed = now-source.started-args.start
                    elif inlet:
                        from pylsl import local_clock
                        samples, stamps = inlet.pull_chunk(timeout=0, max_samples=256)
                        if samples:
                            age = local_clock()-(float(stamps[-1])+correction)
                            if not np.isfinite(age) or not 0 <= age <= .5:
                                if alpha_check and alpha_check.processor_reset('stale_or_invalid_timestamp_processor_reset', now):
                                    break
                                if alpha_check:
                                    if now >= next_calibration_status:
                                        print('ALPHA CHECK 校准等待：时间戳过期，清空积压并重新校准。', flush=True)
                                        next_calibration_status = now+5
                                    inlet.flush()
                                processor = EnergyProcessor(processor.config, processor.sample_rate, args.input)
                                last_row_count = 0
                                recorded_feature_count = 0
                                last_feature = last_feature_at = None
                            else:
                                last_raw_at = now
                                data, stamp = np.asarray(samples), np.asarray(stamps)
                                if recorder:
                                    recorder.raw(at=now, sampled_at=stamp.tolist(), samples=data.tolist(), sample_rate=rate,
                                        channels=['F3','F4','C3','C4','P3','P4','vertical_EOG','jaw_EMG'], units=['uV']*8,
                                        mode='live', participant_id='A')
                                raw_intervals.extend((now-age+float(t-stamp[-1]), now-age+float(t-stamp[-1])+1/rate) for t in stamp)
                                previous_session = processor.session
                                processor.add(data, stamp)
                                record_feature_rows()
                                if alpha_check and processor.session is not previous_session:
                                    if alpha_check.processor_reset('timestamp_gap_processor_reset', now):
                                        break
                                    last_feature = last_feature_at = None
                                    if now >= next_calibration_status:
                                        print('ALPHA CHECK 校准重启：EEG时间戳断档，等待连续有效数据；三轮检查尚未开始。', flush=True)
                                        next_calibration_status = now+5
                                if len(processor.rows) > last_row_count:
                                    last_feature = processor.rows[-1]
                                    last_feature_at = now-max(0, local_clock()-(last_feature['t']+correction))
                                    last_row_count = len(processor.rows)
                    elif now >= next_manual:
                        last_feature = dict(valid=True, amount=manual_trajectory(elapsed, args.duration) if manual_amount is None else manual_amount)
                        last_feature_at = now
                        next_manual = now+1/config['control_hz']
                    # poll_samples and causal processing take time. Received-at
                    # must be sampled afterwards, not before the last due sample.
                    now = time.monotonic()
                    elapsed = now-source.started-args.start if source else now-started
                    healthy = last_feature is not None and last_feature['valid'] and 0 <= now-last_feature_at <= .5
                    if healthy:
                        if last_feature_at > runtime.last_sampled:
                            runtime.offer(FrameEnvelope(sid, 'A', frame_seq, last_feature_at, now,
                                'fixture' if args.mode == 'manual' else args.mode, tuple(config['fixed_frame'])))
                            frame_seq += 1
                        result = mapping.update(last_feature['amount'], elapsed)
                        sender.client.send_message(MUSIC_ADDRESS, music_packet(sid, music_seq, result['controls']))
                        if recorder:
                            recorder.write('music_control', now, {
                                'input': 'posterior_alpha', 'amount': last_feature['amount'],
                                'controls': result['controls'], 'candidate': result['candidate'],
                                'processing_latency_seconds': max(0.0, now-last_feature_at),
                                'processing_support_seconds': last_feature.get('processing_support_seconds'),
                            }, live=True)
                            alpha_check_music_rows.append((alpha_check.index, alpha_check.current, dict(
                                controls=result['controls'], amount=result['smoothed_amount'])))
                        music_seq += 1
                        voicing = (tuple(result['frequencies_hz']), tuple(result['note_weights']))
                        if voicing != previous_voicing and now-voicing_at >= 1.5:
                            sender.send_voicing(OrganismVoicingFrame.from_active(*voicing))
                            previous_voicing, voicing_at = voicing, now
                            write('voicing_applied', dict(at=elapsed, frequencies_hz=voicing[0], weights=voicing[1]))
                            print(f'VOICING applied_at={elapsed:.2f}s Hz={voicing[0]} note_weights={voicing[1]} crossfade_s=1.35', flush=True)
                        if now-last_print >= (5.0 if alpha_check else .5):
                            write('music', dict(result, source=args.mode, raw_feature=last_feature,
                                sampled_at_playback=last_feature_at, sent_at=now))
                            feature_text = ''
                            if alpha_check:
                                phase = alpha_check.phase_at(now)
                                remaining = max(0, (phase+1)*alpha_check.seconds-(now-alpha_check.started)) if phase >= 0 else 0
                                feature_text = f' round={phase//2+1} condition={alpha_check.phases[phase] if phase >= 0 else 'calibration'} remaining={remaining:.1f}s'
                            if args.input == 'posterior_alpha':
                                feature_text += (f" posterior_alpha_uv2={last_feature.get('raw_posterior_alpha_uv2')}"
                                    f" P3={last_feature.get('alpha_p3_uv2')} P4={last_feature.get('alpha_p4_uv2')}"
                                    f" quality={last_feature.get('quality')}")
                            print(f'{args.mode} {mapping.candidate} input={args.input} amount={result["amount"]:.3f} state={result["state"]} t={elapsed:.2f}s parameters={display_parameters(result)}{feature_text}', flush=True)
                            last_print = now
                    else:
                        runtime.latest = None
                    if alpha_check:
                        if alpha_check.started is None and not healthy and now >= next_calibration_status:
                            baseline = processor.alpha_frames_seen/processor.config['analysis']['update_rate_hz']
                            reason = ('尚未收到新鲜EEG数据' if last_raw_at is None else
                                'EEG数据中断，检查OpenBCI GUI的数据流和LSL输出' if now-last_raw_at > 1 else
                                last_feature.get('reason', '等待滤波稳定和分析窗口') if last_feature else
                                '等待滤波稳定和分析窗口')
                            print(f'ALPHA CHECK 校准中：有效基线={baseline:.1f}/20s; {reason}; 无需按键，等待第1轮提示。', flush=True)
                            next_calibration_status = now+5
                        for condition, marker_at in alpha_check.advance(now, healthy):
                            recorder.write('task_marker', now, {'condition': condition, 'scheduled_at_monotonic': marker_at}, live=True)
                            print(f'ALPHA CHECK \u7b2c{alpha_check.index//2+1}\u8f6e '+('\u7741\u773c' if condition == 'eyes_open' else '\u95ed\u773c')+'; 20s', flush=True)
                            voice.say(f'\u7b2c{alpha_check.index//2+1}\u8f6e, '+('\u7741\u773c' if condition == 'eyes_open' else '\u95ed\u773c'))
                        if alpha_check.failure_reason:
                            break
                        if alpha_check.complete:
                            print('ALPHA CHECK COMPLETE; stopping after six recorded conditions.', flush=True)
                            break
                    if elapsed >= args.duration and (args.mode != 'live' or args.once):
                        if args.once:
                            break
                        ended = True
                        controller.end('A', now)
                        print('FRAGMENT COMPLETE; R repeat, 1–8 switch/repeat, Q stop', flush=True)
                runtime.tick()
                now = time.monotonic()
                sample = controller.advance('A', now)
                if last_event:
                    invitation_sender.send(InvitationControlMessage(sid, last_event.event_id, 'A', invitation_seq,
                        now, sample.invitation_amount), now=now)
                    invitation_seq += 1
                    write('reimagination_control', sample_dict(sample))
                    if invitation_seq % 10 == 0:
                        print(f'REIMAGINATION source={sample.source} target=A phase={sample.phase} amount={sample.invitation_amount:.3f} upper_shift_semitones={sample.invitation_amount*config["reimagination_semitones"]:.3f}', flush=True)
                for termination in controller.terminations[term_index:]:
                    write('reimagination_termination', asdict(termination))
                    print('REIMAGINATION '+termination.reason, flush=True)
                term_index = len(controller.terminations)
                time.sleep(.05)
    finally:
        if alpha_check:
            if not alpha_check.complete:
                alpha_check.abort('stopped_before_protocol_end', time.monotonic())
            print(f'ALPHA CHECK {alpha_check.status}; reason={alpha_check.failure_reason}', flush=True)
            if alpha_check.started is None:
                print('ALPHA CHECK 校准未完成，三轮睁眼/闭眼检查尚未开始。', flush=True)
            voice.say('\u7ed3\u675f, \u68c0\u67e5\u5b8c\u6210' if alpha_check.complete else '\u7ed3\u675f, \u68c0\u67e5\u672a\u5b8c\u6210')
        runtime.stop('stopped')
        # Explicit close_stream() can report a transmission error on exit.
        inlet = None
        if recorder:
            save_alpha_check_summary()
            recorder.close()
            voice.close()
        sender.close()
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)
        controller.advance('A', time.monotonic())
        (directory/'terminations.json').write_text(json.dumps([asdict(v) for v in controller.terminations], indent=2), encoding='utf-8')
        receiver_log.close()
    if process.returncode != 0:
        raise RuntimeError(f'receiver exit {process.returncode}; inspect {directory}')
    print('STOPPED; logs='+str(directory), flush=True)


def main(argv=None):
    # Keep Chinese stage prompts readable when launched through a Windows pipe.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    os.chdir(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='config/mapping_audition_brightness_contrast.json')
    parser.add_argument('--mode', choices=('manual', 'replay', 'live'), default='replay')
    parser.add_argument('--candidate', choices=CANDIDATES, default='colour')
    parser.add_argument('--input', choices=EnergyProcessor.INPUTS, default='f3_energy',
        help='f3_energy (existing) or posterior_alpha (P3/P4 absolute 8-13 Hz power)')
    parser.add_argument('--session', type=Path, help='recording directory or a performance selection fixture JSON')
    parser.add_argument('--start', type=float,
        help='replay start in seconds; association replay uses time since the first recorded raw sample')
    parser.add_argument('--duration', type=float, help='replay duration in seconds from --start')
    parser.add_argument('--reimagination', '--invitation', dest='invitation', action='store_true')
    parser.add_argument('--reimagination-source', choices=('audience','peer_A','peer_B','operator'), default='operator')
    parser.add_argument('--diagnostic', action='store_true')
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--actions', type=Path, help='explicit scripted keyboard actions for reproducible diagnostics')
    parser.add_argument('--inspect', action='store_true')
    parser.add_argument('--render-all', action='store_true')
    parser.add_argument('--performance', action='store_true', help='shared Winter performance engine')
    parser.add_argument('--recording-test', action='store_true', help='30 s duet recording check without sensors')
    parser.add_argument('--duet', action='store_true', help='formal duet calibration, performance, and raw replay')
    parser.add_argument('--remap-performance', action='store_true',
                        help='duet replay with current settings, starting audio at the recorded performance')
    parser.add_argument('--seed', type=int, help='formal live duet selection seed (default 8)')
    parser.add_argument('--no-audio', action='store_true', help='formal duet processing and recording without SuperCollider')
    parser.add_argument('--synthetic-input', action='store_true', help='label formal live LSL input as synthetic')
    parser.add_argument('--acquire-only', action='store_true', help='F2 silent participant input/recording check in the performance system')
    parser.add_argument('--calibrate-participant', choices=('A', 'B'), help='text-only three-round live eye calibration for one participant')
    parser.add_argument('--alpha-association', action='store_true', help='F4 pre-performance replay from a marked participant-A raw recording')
    parser.add_argument('--blink-acceptance', action='store_true', help='render the three F5 WAVs with timed manual blink events')
    parser.add_argument('--compare-alpha', action='store_true', help='render the legacy continuous alpha mapping with the same pad, chord and endpoints')
    parser.add_argument('--source-id-a', help='explicit participant A LSL source_id')
    parser.add_argument('--source-id-b', help='explicit participant B LSL source_id')
    parser.add_argument('--stream-name-a', help='participant A LSL stream name (can disambiguate shared GUI source_id)')
    parser.add_argument('--stream-name-b', help='participant B LSL stream name (can disambiguate shared GUI source_id)')
    parser.add_argument('--acquisition-output', type=Path, help='new directory for duet recordings')
    parser.add_argument('--render-performance', action='store_true', help='NRT rendering of the same duet engine')
    parser.add_argument('--performance-config', type=Path,
                        help='defaults to config/performance.json for all current performance modes')
    parser.add_argument('--performance-output', type=Path)
    parser.add_argument('--parts', choices=('A', 'B', 'duet'), default='duet')
    parser.add_argument('--compare-core', type=Path, help='saved pre-change core for identical-score comparison')
    parser.add_argument('--stream-name')
    parser.add_argument('--confirm-live-hardware', action='store_true')
    parser.add_argument('--alpha-check-output', type=Path,
        help='explicitly save a live 3x open/closed-eyes posterior-alpha check here')
    parser.add_argument('--association-check', choices=('alpha', 'blink', 'jaw', 'all'))
    parser.add_argument('--check-output', type=Path, help='association recording/report directory; repeats create a new sibling')
    parser.add_argument('--association-config', type=Path, default=Path('config/association_check.json'))
    parser.add_argument('--check-seconds', type=float, help='per-check manual demonstration duration (default 24s)')
    parser.add_argument('--montage', type=Path, help='confirmed actual live enabled channels/electrode positions/reference/bias JSON')
    args = parser.parse_args(argv)
    if args.mode == 'live':
        for role, other in (('A', 'B'), ('B', 'A')):
            if getattr(args, f'stream_name_{role.lower()}') == f'participant_{other}':
                parser.error(f'Layer {role} uses participant_{role}. participant_{other} belongs to Layer {other}.')
    if args.recording_test:
        if args.no_audio or args.synthetic_input or args.actions or args.duration or args.session:
            parser.error('--recording-test is a standalone audio check')
        args.mode, args.duet, args.performance = 'live', True, True
    if args.remap_performance and not (args.performance and args.duet and args.mode == 'replay'):
        parser.error('--remap-performance requires --performance --duet --mode replay')
    if args.performance_config is None:
        args.performance_config = ROOT/'config/performance.json'
    if args.duet:
        if (not args.performance or args.mode == 'manual' or args.parts != 'duet'
                or args.acquire_only or args.calibrate_participant or args.blink_acceptance
                or args.association_check or args.alpha_association or args.compare_alpha
                or args.compare_core or args.invitation or args.render_all or args.inspect
                or args.start is not None or args.stream_name or args.alpha_check_output):
            parser.error('--duet requires --performance, live or replay, and no diagnostic switches')
        selectors = args.source_id_a or args.source_id_b or args.stream_name_a or args.stream_name_b
        if args.mode == 'live' and (args.session or args.render_performance or args.performance_output):
            parser.error('duet live records to --acquisition-output')
        if args.mode == 'replay' and (not args.session or selectors or args.actions or args.seed is not None
                or args.synthetic_input or args.duration is not None or args.acquisition_output):
            parser.error('duet replay requires --session and uses its recorded inputs, timing, and seed')
        if args.render_performance and args.no_audio:
            parser.error('choose realtime replay, --render-performance, or --no-audio')
        if args.duration is not None and (not np.isfinite(args.duration) or args.duration <= 0):
            parser.error('duration must be finite and positive')
        from .duet_performance import run_duet
        try:
            run_duet(args)
        except (OSError, ValueError, RuntimeError) as exc:
            parser.error(str(exc))
        return
    if args.seed is not None or args.no_audio or args.synthetic_input:
        parser.error('--seed, --no-audio and --synthetic-input require --performance --duet')
    jaw_speed = args.association_check == 'jaw'
    if args.blink_acceptance and (not args.performance or args.mode != 'manual' or not args.render_performance
            or args.alpha_association or args.association_check or args.acquire_only or args.parts != 'duet'):
        parser.error('--blink-acceptance requires --performance --mode manual --render-performance')
    if args.calibrate_participant and (not args.acquire_only or args.mode != 'live'):
        parser.error('--calibrate-participant requires --performance --acquire-only --mode live')
    if args.compare_alpha and not (args.alpha_association and args.render_performance):
        parser.error('--compare-alpha requires --alpha-association and --render-performance')
    if args.alpha_association and (not args.performance or args.association_check):
        parser.error('--alpha-association requires --performance and its own replay')
    if jaw_speed:
        args.performance = True
        if args.check_output is not None:
            args.performance_output = args.check_output
    if args.acquire_only:
        if not args.performance or args.association_check or args.alpha_association or args.render_performance or args.compare_core or args.actions or args.render_all or args.invitation or args.inspect:
            parser.error('--acquire-only requires --performance and cannot combine with music diagnostics')
        if args.mode == 'replay' and (args.source_id_a or args.source_id_b or args.stream_name_a or args.stream_name_b):
            parser.error('replay uses recorded participant bindings, not live source IDs')
        from .duet_acquisition import run_acquisition
        try:
            run_acquisition(args, tomllib.loads((ROOT/'config/live_eeg.toml').read_text(encoding='utf-8')))
        except (ValueError, RuntimeError) as exc:
            parser.error(str(exc))
        return
    if args.acquisition_output:
        parser.error('--acquisition-output requires --acquire-only')
    if (args.source_id_a or args.source_id_b or args.stream_name_a or args.stream_name_b) and not (jaw_speed and args.mode == 'live'):
        parser.error('participant stream selectors require --acquire-only or a live jaw speed check')
    if args.performance:
        if ((args.mode == 'live' and not jaw_speed) or (args.association_check and not jaw_speed)
                or args.render_all or args.invitation or args.actions or args.inspect):
            parser.error('--performance uses manual or replay for music, and live for jaw speed checks')
        if args.mode == 'live' and args.render_performance:
            parser.error('--render-performance is for manual or replay')
        if args.alpha_association and (args.mode != 'replay' or args.parts == 'B' or args.alpha_check_output):
            parser.error('--alpha-association uses --mode replay --session MARKED_RAW and only the sustained A pad')
        if args.mode == 'replay' and not args.session:
            parser.error('--performance --mode replay requires --session')
        if args.mode == 'manual' and (args.session or args.start is not None or (args.duration is not None and not jaw_speed)):
            parser.error('--session, --start and --duration apply to performance replay')
        from .performance import run_performance
        try:
            run_performance(args)
        except (OSError, ValueError, RuntimeError) as exc:
            parser.error(str(exc))
        return
    if args.render_performance or args.compare_core:
        parser.error('--render-performance and --compare-core require --performance')
    config = load_config(args.config)
    if args.association_check:
        from .association_check import run_association
        if args.check_seconds is not None and (not np.isfinite(args.check_seconds) or args.check_seconds <= 0):
            parser.error('--check-seconds must be finite and positive')
        try:
            run_association(args, config)
        except ValueError as exc:
            parser.error(str(exc))
        return
    if args.check_output or args.montage or args.check_seconds is not None:
        parser.error('--check-output, --montage and --check-seconds require --association-check')
    args.session = args.session or Path(config['session'])
    args.start = config['fragment_start_seconds'] if args.start is None else args.start
    args.duration = config['fragment_seconds'] if args.duration is None else args.duration
    if not np.isfinite([args.start, args.duration]).all() or args.start < 0 or args.duration <= 0:
        parser.error('start/duration must be finite, start >= 0 and duration > 0')
    config = dict(config, fragment_start_seconds=args.start,
        fragment_seconds=args.duration, session=str(args.session))
    if args.render_all and args.input != 'f3_energy':
        parser.error('--render-all currently renders the established F3 trace only; use replay for posterior_alpha')
    if args.inspect or args.render_all:
        source, rows, audit = recompute(args.session, args.input)
        output = ROOT/config['output_directory']
        output.mkdir(parents=True, exist_ok=True)
        audit_name = 'raw_audit.json' if args.input == 'f3_energy' else f'{args.input}_raw_audit.json'
        (output/audit_name).write_text(json.dumps(audit, indent=2), encoding='utf-8')
        print(json.dumps(audit, indent=2))
        if args.render_all:
            from .mapping_render import render_all
            render_all(config, rows, output, args.session)
    else:
        run(args, config)


if __name__ == '__main__':
    main()
