import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from src.sdd.take import RATE, Take, check_boot, select_devices, split
import ties_sync


PAIR = ('Windows WASAPI : 麦克风 (Realtek(R) Audio)',
        'Windows WASAPI : Voicemeeter Input (VB-Audio Voicemeeter VAIO)')


def capture(path, duration):
    # Three distinct signals with a shared frame boundary and 3 s music preroll.
    rng = np.random.default_rng(914)
    t = np.arange(RATE)/RATE
    notes = np.stack([np.sin(2*np.pi*t*hz) for hz in (369, 831)], axis=1)
    with path.open('wb') as f:
        for second in range(duration):
            # Synthetic syllables with random pauses, pitch and harmonic structure.
            syllables = rng.uniform(.01, .7, 10)**2
            phases = rng.integers(110, 290, 10).repeat(RATE//10)*t*2*np.pi
            voice = (np.sin(phases)+.4*np.sin(4*phases)+rng.normal(0,.15,RATE))
            samples = np.column_stack([notes*(.1 if second >= 3 else 0),
                                       voice*syllables.repeat(RATE//10)])
            raw = (samples*(2**23)).astype('<i4').view('u1').reshape(-1, 4)
            f.write(raw[:, :3].tobytes())


def movie(folder, drift, offset):
    src = folder/'conversation.wav'
    dest = folder/'phone.MOV'
    # Independent timebase via 48 kHz -> 240 kHz / fractional playback rate.
    filt = (f'aresample=240000,asetrate={round(240000/(1+drift))},aresample=48000,'
            f'adelay={offset}S,highpass=f=220,lowpass=f=3300,volume=0.7')
    subprocess.run([ties_sync.ffmpeg_exe(), '-v', 'error', '-f', 'lavfi', '-i',
                    'color=size=64x64:rate=2', '-i', str(src), '-af', filt,
                    '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(dest)], check=True)
    return dest


class TestTake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)/'take'

    def recorder(self):
        with patch('src.sdd.take.devices', return_value=PAIR), patch(
                'src.sdd.take.mixer', return_value=(Mock(), 1)):
            return Take(self.folder, '')

    def test_reject_device_fallback(self):
        lines = ['IN:'+PAIR[0], 'OUT:'+PAIR[1]]
        self.assertEqual(select_devices(lines), PAIR)
        for wrong in (lines[:1], lines[1:]+['IN:Windows WASAPI : Bluetooth Realtek'],
                      lines+lines, ['OUT:Windows WASAPI : Speakers', lines[0]]):
            with self.assertRaises(RuntimeError):
                select_devices(wrong)
        with self.assertRaises(RuntimeError):
            check_boot('Booting with:\nIn: '+PAIR[0]+'\nOut: Speakers\nSample rate: 48000.000\n', PAIR)

    def test_silent_interrupted(self):
        t = self.recorder()
        t.raw_path.write_bytes(bytes(RATE*9+7))
        with self.assertRaisesRegex(RuntimeError, 'conversation'):
            split(t.folder, t.data, False)
        self.assertEqual(t.data['status'], 'interrupted')
        for name in ('music', 'conversation'):
            with wave.open(str(t.folder/(name+'.wav'))) as f:
                self.assertEqual(f.getnframes(), RATE)
        with self.assertRaises(ValueError):
            ties_sync.align(np.zeros(120000), np.zeros(120000))

    def test_failure_and_unrelated_audio(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.recorder() as t:
                capture(t.raw_path, 16)
                raise KeyboardInterrupt()
        self.assertEqual(t.data['status'], 'interrupted')
        phone = movie(t.folder, 0, 0)
        capture(t.raw_path, 16)
        with wave.open(str(t.folder/'conversation.wav'), 'wb') as f:
            f.setparams((1,3,RATE,16*RATE,'NONE','NONE'))
            f.writeframes(np.random.default_rng(36).bytes(16*RATE*3))
        with self.assertRaises(ValueError):
            ties_sync.sync(phone, t.folder)
        out = t.folder/'sync'
        self.assertEqual([p.name for p in out.iterdir()], ['sync_report.json'])
        self.assertEqual(json.loads((out/'sync_report.json').read_text())['confidence'], 'insufficient')

    def test_end_to_end(self):
        duration = 1800 if os.getenv('TIES_LONG') else 35
        with self.recorder() as t:
            t.audio = Mock()
            for i, (role, stage) in enumerate([('A','eyes'), ('A','alpha'), ('A','jaw'), ('A','ready'),
                                                ('B','eyes'), ('B','alpha'), ('B','jaw'), ('B','ready'),
                                                (None,'performance'), (None,'stopped')]):
                t.write('stage', i, dict(stage=stage, participant_id=role))
                if stage == 'eyes':
                    t.frame(len(t.markers), (i+1)*750-30, 64, RATE)
                    t.write('calibration_marker', i, dict(participant_id=role))
                t.frame(len(t.markers), (duration-1 if stage == 'stopped' else i+1)*750, 64, RATE)
                t.write('calibration_summary', i, {'secret':'never-save'})
                t.raw(samples=['never-save'])
            capture(t.raw_path, duration)
        self.assertEqual(sorted(p.name for p in t.folder.iterdir()), ['conversation.wav','music.wav','timeline.json'])
        self.assertNotIn('never-save', (t.folder/'timeline.json').read_text())
        self.assertEqual([row['event'] for row in t.data['events']], ['recording_start']+
                         ['baseline_start','baseline_end','association_start','association_end']*2+
                         ['performance_start','performance_end','recording_end'])
        for name, channels in [('music', 2), ('conversation', 1)]:
            with wave.open(str(t.folder/(name+'.wav'))) as f:
                self.assertEqual(f.getparams()[:4], (channels, 3, RATE, RATE*duration))
                data = np.frombuffer(f.readframes(4*RATE), 'i1')[2::3].reshape(-1, channels)
                if name == 'music':
                    self.assertFalse(data[:3*RATE].any())
                    self.assertEqual(np.argmax(abs(np.fft.rfft(data[-RATE:],axis=0)),axis=0).tolist(),[369,831])
                else:
                    self.assertTrue(data[:RATE].any())
        drift, offset = .00018, 1.317
        phone = movie(t.folder, drift, round(offset*RATE))
        out = ties_sync.sync(phone, t.folder)
        info = json.loads((out/'sync_report.json').read_text())
        print(duration, 'seconds', info['offset_seconds'], info['drift_ppm'], info['cross_validation'])
        self.assertAlmostEqual(info['offset_seconds'], offset, delta=.01)
        self.assertLess(abs(info['drift_ppm']-180)*duration/1e6, .012)
        self.assertTrue((out/'preview.mp4').is_file())
        with wave.open(str(out/'music_aligned.wav')) as f:
            self.assertEqual(f.getnframes(), round(info['movie_seconds']*RATE))
            onset = np.argmax(np.frombuffer(f.readframes(RATE*6), 'i1')[2::6]!=0)
            self.assertAlmostEqual(onset/RATE, offset+3*(1+drift), delta=.01)

