"""One sample clock for the Winter output and the ThinkPad mic."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import wave

import numpy as np

RATE = 48000
WIDTH = 9  # interleaved 24-bit LE stereo + mono
NODE = 90000


def select_devices(lines):
    inputs, outputs = [], []
    for line in lines:
        direction, _, name = line.strip().partition(':')
        if not name.startswith('Windows WASAPI : '):
            continue
        if direction == 'IN' and re.fullmatch(
                r'Windows WASAPI : (麦克风阵列|麦克风|Microphone Array|Microphone) \(Realtek\(R\) Audio\)', name, re.I):
            inputs.append(name)
        if direction == 'OUT' and name.casefold() == 'windows wasapi : voicemeeter input (vb-audio voicemeeter vaio)':
            outputs.append(name)
    if len(inputs) != 1 or len(outputs) != 1:
        raise RuntimeError('无法唯一确认 WASAPI 内置 Realtek 麦克风和 Voicemeeter Input，禁止改用默认设备。')
    return inputs[0], outputs[0]


def devices(sclang):
    from .performance import ROOT
    try:
        result = subprocess.run([sclang, '-D', str(ROOT/'scripts/ties_devices.scd')],
                                capture_output=True, timeout=15, check=True)
    except subprocess.SubprocessError as exc:
        raise RuntimeError('SuperCollider 无法枚举设备') from exc
    lines = result.stdout.decode('utf8', 'replace').splitlines()
    prefix = 'OUT:Windows WASAPI : '
    return select_devices(lines), {line[len(prefix):].strip() for line in lines if line.startswith(prefix)}


def check_boot(log, pair):
    boot = log.rpartition('Booting with:')[2]
    lines = {line.strip() for line in boot.splitlines()}
    if (f'In: {pair[0]}' not in lines or f'Out: {pair[1]}' not in lines or
            not re.search(r'Sample rate: 48000(?:\.0+)?\s', boot)):
        raise RuntimeError('SuperCollider 实际设备或采样率不符，停止。请检查 WASAPI 48 kHz、麦克风权限和 VoiceMeeter。')


def mixer():
    # Keep a process handle so a mixer exit never initiates device rediscovery.
    import ctypes
    import ctypes.wintypes as w
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.OpenProcess.restype = w.HANDLE
    api.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    api.CloseHandle.argtypes = [w.HANDLE]
    listing = subprocess.check_output(['tasklist.exe', '/FO', 'CSV', '/NH'])
    match = re.search(rb'^"voicemeeter(?:_x64)?\.exe","(\d+)"', listing, re.I | re.M)
    handle = match and api.OpenProcess(0x100000, False, int(match[1]))
    if not handle:
        raise RuntimeError('请先启动 VoiceMeeter Standard，确认 A1 和 A2 都只接耳机。')
    return api, handle


def save(folder, data):
    path = folder/'timeline.json'
    tmp = folder/'timeline.tmp'
    tmp.write_text(json.dumps(data, indent=2, allow_nan=False), encoding='utf8')
    tmp.replace(path)


def levels(raw):
    a = np.frombuffer(raw, dtype='u1').reshape(-1, 3, 3)
    # The two high bytes suffice for the near-silence warning.
    return np.max(np.abs(a[:, :, 2].view('i1').astype('i4')*256 + a[:, :, 1]), axis=0)


def split(folder, data, clean):
    """Also works after a crash. Ignore an incomplete last PCM frame."""
    raw = folder/'capture.pcm'
    frames = raw.stat().st_size // WIDTH
    if not frames:
        raise RuntimeError('三通道录音为空。')
    if frames >= (2**32-44)//6:
        raise RuntimeError('超过普通 WAV 容量，三通道原件已保留。')
    peak = np.zeros(3, dtype=int)
    music, mic = folder/'music.wav', folder/'conversation.wav'
    with raw.open('rb') as f, wave.open(str(music.with_suffix('.part')), 'wb') as a, \
            wave.open(str(mic.with_suffix('.part')), 'wb') as b:
        a.setparams((2, 3, RATE, frames, 'NONE', 'NONE'))
        b.setparams((1, 3, RATE, frames, 'NONE', 'NONE'))
        remaining = frames
        while remaining:
            count = min(remaining, 262144)
            chunk = f.read(count*WIDTH)
            if len(chunk) != count*WIDTH:
                raise RuntimeError('三通道文件读取不完整')
            peak = np.maximum(peak, levels(chunk))
            samples = np.frombuffer(chunk, dtype='u1').reshape(count, WIDTH)
            a.writeframesraw(samples[:, :6].tobytes())
            b.writeframesraw(samples[:, 6:].tobytes())
            remaining -= count
    for path, channels in ((music, 2), (mic, 1)):
        part = path.with_suffix('.part')
        with wave.open(str(part)) as f:
            if f.getnframes() != frames or part.stat().st_size != frames*3*channels+44:
                raise RuntimeError('分轨长度错误，保留三通道原件。')
        part.replace(path)
    events = data['events']
    if events[-1]['sample'] > frames:
        clean = False
        events[:] = [e for e in events if e['sample'] <= frames]
    silent = [name for name, p in zip(('music_L', 'music_R', 'conversation'), peak) if p < 4]
    events.append(event('recording_end', frames))
    data.update(duration_seconds=frames/RATE, frames=frames, silent_channels=silent,
                status='interrupted' if not clean else 'silent' if silent else 'complete')
    save(folder, data)
    raw.unlink()
    if silent:
        raise RuntimeError(f'录音已保存，检测到静音或电平过低 {silent}')
    if not clean:
        print('录制中断，已保存可恢复的完整音频帧。', flush=True)


def event(name, sample, role=None):
    row = dict(event=name, sample=sample, seconds=sample/RATE)
    if role:
        row['participant'] = role
    return row


class Take:
    """Allow only phase transitions through the live recorder interface."""
    def __init__(self, folder, sclang):
        from .duet_monitor import HeadphoneMonitor

        self.folder = folder
        self.raw_path = folder/'capture.pcm'
        self.pair, self.outputs = devices(sclang)
        self.monitor = HeadphoneMonitor()
        print('WASAPI', *self.pair, sep='\n', flush=True)
        self.phase = None
        self.audio = None
        self.markers = []
        self.data = dict(sample_rate=RATE, bits=24, status='recording',
                         events=[event('recording_start', 0)])
        self.next_check = self.size = 0
        self.last_growth = self.last_mic = time.monotonic()
        self.muted = False
        self.last_music = self.last_mic
        self.music_warning = False
        self.failed = False
        self.seen = 0
        self.api, self.handle = mixer()
        try:
            folder.mkdir(parents=True, exist_ok=False)
        except BaseException:
            self.api.CloseHandle(self.handle)
            raise

    def __enter__(self):
        self.monitor.open(self.outputs)
        return self

    def raw(self, **kwargs):
        pass

    def write(self, kind, at, data):
        if kind == 'stop':
            self.failed = data['reason'] not in ('operator', 'duration')
        if kind == 'calibration_marker':
            # EyeCalibration emits the first marker only after a valid Space.
            self.change('baseline', data['participant_id'])
        if kind != 'stage':
            return
        phase = dict(eyes=None, alpha='association', jaw='association',
                     ready='association', performance='performance', stopped=None)[data['stage']]
        self.change(phase, data.get('participant_id'))

    def change(self, phase, role=None):
        new = (phase, role) if phase else None
        if new == self.phase:
            return
        # A server marker is timestamped by the recording synth itself.
        self.markers.append((self.phase, new))
        self.phase = new
        self.audio.mark(len(self.markers))

    def frame(self, marker, blocks, block_size, rate):
        if rate != RATE or block_size != 64:
            raise RuntimeError('实际音频时钟与录音设置不符')
        sample = blocks * block_size
        if marker == self.seen:
            return
        if marker != self.seen+1 or marker > len(self.markers):
            raise RuntimeError('阶段时间标记丢失')
        self.seen = marker
        old, new = self.markers[marker-1]
        if old:
            self.data['events'].append(event(old[0]+'_end', sample, old[1]))
        if new:
            self.data['events'].append(event(new[0]+'_start', sample, new[1]))
        save(self.folder, self.data)

    def check(self, now):
        if now < self.next_check:
            return
        self.next_check = now+.5
        if self.api.WaitForSingleObject(self.handle, 0) != 258:
            raise RuntimeError('VoiceMeeter 已退出，停止录音与播放。')
        size = self.raw_path.stat().st_size
        if size > self.size:
            with self.raw_path.open('rb') as f:
                f.seek(self.size)
                chunk = f.read(min(size-self.size, RATE*WIDTH*2)//WIDTH*WIDTH)
            if chunk:
                left, right, mic = levels(chunk)
                self.monitor.check(self.phase, now, max(left, right) >= 32)
                if mic >= 4:
                    self.last_mic = now
                if max(left, right) >= 4:
                    self.last_music = now
                    self.music_warning = False
            self.size = size//WIDTH*WIDTH
            self.last_growth = now
        if self.phase != ('performance', None):
            self.last_music = now
        if now-self.last_music > 10 and not self.music_warning:
            print('警告：正式演出音乐已静音 10 秒，请检查输入和声音引擎。', flush=True)
            self.music_warning = True
        if now-self.last_growth > 3:
            raise RuntimeError('三通道录音写入停滞')
        if now-self.last_mic > 5 and not self.muted:
            print('警告：内置麦克风持续静音，请检查权限和静音键。', flush=True)
            self.muted = True
        if now-self.last_mic <= 5:
            self.muted = False
        if shutil.disk_usage(self.folder).free < size+100_000_000 or size > 6_400_000_000:
            raise RuntimeError('剩余空间或 WAV 长度不足，提前收尾。')

    def __exit__(self, typ, value, tb):
        self.api.CloseHandle(self.handle)
        self.monitor.close()
        if self.raw_path.exists() and self.raw_path.stat().st_size:
            clean = not (typ or self.failed) and self.seen == len(self.markers)
            split(self.folder, self.data, clean)
            if not clean and not typ and not self.failed:
                raise RuntimeError('未收到全部阶段时间标记。')
        elif not typ:
            raise RuntimeError('没有收到三通道录音。')
        elif not any(self.folder.iterdir()):
            self.folder.rmdir()


if __name__ == '__main__':
    import sys
    folder = Path(sys.argv[1])
    data = json.loads((folder/'timeline.json').read_text(encoding='utf8'))
    if data['status'] != 'recording' or any(folder.glob('*.wav')):
        raise SystemExit('只恢复未完成、尚未分轨的目录。')
    split(folder, data, False)
