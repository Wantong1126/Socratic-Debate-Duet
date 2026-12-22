"""Read-only VoiceMeeter Standard checks. Bus A is shared by both headphones."""
import ctypes
import math
import os
from pathlib import Path
import time


class HeadphoneMonitor:
    """Read meters on the live thread only. Never route, change gain or save audio."""

    messages = {
        'no_input': '警告：录音有音乐，VoiceMeeter 虚拟输入表无信号。检查 Windows 的 Voicemeeter Input。',
        'no_output': '警告：VoiceMeeter 已收到音乐，共用输出 A 无信号。检查 A 按钮、Mute 和推子。',
        'active': 'VoiceMeeter 输入和共用输出 A 都有信号。请确认两副耳机都能连续听到。',
    }

    def __init__(self):
        self.api = None
        self.phase = self.reported = self.previous = None
        self.since = 0.

    def open(self, outputs):
        try:
            directory = Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'))
            dll = 'VoicemeeterRemote64.dll' if ctypes.sizeof(ctypes.c_void_p) == 8 else 'VoicemeeterRemote.dll'
            api = ctypes.WinDLL(str(directory/'VB'/'Voicemeeter'/dll))
            if api.VBVMR_Login() < 0:
                raise OSError('无法连接 VoiceMeeter')
            self.api = api
            time.sleep(.1)  # Initial parameter synchronization, before capture starts.
            kind = ctypes.c_long()
            if (api.VBVMR_IsParametersDirty() < 0 or
                    api.VBVMR_GetVoicemeeterType(ctypes.byref(kind)) or kind.value != 1):
                raise OSError('需要 VoiceMeeter Standard')
            self._describe(outputs)
        except (OSError, AttributeError) as exc:
            self.close()
            print(f'无法读取耳机混音表（{exc}），请两人实际试听。', flush=True)

    def close(self):
        if self.api is not None:
            self.api.VBVMR_Logout()
            self.api = None

    def _value(self, key):
        value = ctypes.c_float()
        if self.api.VBVMR_GetParameterFloat(key.encode(), ctypes.byref(value)):
            raise OSError(key)
        return value.value

    def _describe(self, outputs):
        for index in range(2):
            name = ctypes.create_unicode_buffer(512)
            key = f'Bus[{index}].device.name'
            if self.api.VBVMR_GetParameterStringW(key.encode(), name):
                raise OSError(key)
            warning = '' if name.value in outputs else '，警告：当前 Windows 播放设备列表中未找到，请检查连接'
            print(f'VoiceMeeter A{index+1} 选择了 {name.value or "空设备"}{warning}', flush=True)
        gain = self._value('Strip[2].Gain')
        master = self._value('Bus[0].Gain')
        print(f'音乐输入 {gain:+.1f} dB，共用输出 A {master:+.1f} dB。两人请从低音量试听。', flush=True)
        if not self._value('Strip[2].A1') or self._value('Strip[2].Mute') or self._value('Bus[0].Mute'):
            print('警告：音乐未送往 A 或已静音。检查虚拟输入的 A 按钮和两处 Mute。', flush=True)

    def _peak(self, kind, first):
        # Standard has two stereo hardware inputs before VAIO. Output 0/1
        # meters the common bus, not the two physical devices separately.
        peak = 0.
        for channel in (first, first+1):
            value = ctypes.c_float()
            if self.api.VBVMR_GetLevel(kind, channel, ctypes.byref(value)) or not math.isfinite(value.value):
                raise OSError('VoiceMeeter 电平不可用')
            peak = max(peak, value.value)
        return peak

    def check(self, phase, now, music):
        if self.api is None:
            return
        if self.phase != phase:
            self.phase, self.reported, self.previous = phase, None, None
        if not music or not phase or phase[0] not in ('association', 'performance'):
            self.previous = None
            return
        try:
            incoming, outgoing = self._peak(0, 4), self._peak(3, 0)
        except OSError as exc:
            self.close()
            print(f'{exc}，请人工核对耳机。', flush=True)
            return
        state = 'no_input' if incoming < 1e-5 else 'no_output' if outgoing < 1e-5 else 'active'
        if self.previous != state:
            self.previous, self.since = state, now
        # Ignore short meter lags, including the first sound after silence.
        if state != self.reported and now-self.since >= (.5 if state == 'active' else 1.5):
            self.reported = state
            print(self.messages[state], flush=True)
