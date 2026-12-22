"""Exercise the actual three-channel DiskOut in scsynth without opening devices."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave

import numpy as np

from src.sdd.mapping_audition import find_sclang
from src.sdd.performance import ROOT
from src.sdd.take import RATE, split, event


class TestServerCapture(unittest.TestCase):
    def test_offline_diskout(self):
        try:
            sclang = find_sclang()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        seconds = 1800 if os.environ.get('TIES_LONG') else 4
        # NRT can run >300x faster than real time. Give the asynchronous
        # disk writer headroom even for the 4 s fixture. A live-sized buffer
        # can wrap in under 2 ms here, overwriting the initial silence.
        buffer = 524288
        flush = buffer/RATE + .02
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = folder/'test.scd'
            script.write_text(r'''(
var folder = PathName(thisProcess.nowExecutingPath).pathOnly;
var options = ServerOptions.new, finish = SECONDS + FLUSH;
thisProcess.interpreter.executeFile(CAPTURE);
options.numInputBusChannels=1; options.numOutputBusChannels=2;
Score([
    [0, [\d_recv, ~tiesCapture.asBytes]],
    [0, [\d_recv, SynthDef(\voices, { Out.ar(0,SinOsc.ar([440,880])*0.2) }).asBytes]],
    [0, [\d_recv, SynthDef(\mic, { ReplaceOut.ar(2,SinOsc.ar(250)*0.1) }).asBytes]],
    [0, [\d_recv, SynthDef(\master, { ReplaceOut.ar(0,In.ar(0,2)*0.5) }).asBytes]],
    [0, [\b_alloc,900,BUFFER,3]],
    [0.01, [\b_write,900,folder+/+"capture.pcm","raw","int24",0,0,1]],
    [0.02, [\s_new,\master,1010,1,0]],
    [0.02, [\s_new,\mic,1002,0,0]],
    [0.02, [\s_new,\tiesCapture,90000,3,1010]],
    [0.5, [\s_new,\voices,1000,0,0]],
    [finish+0.1, [\n_free,90000]],
    [finish+0.2, [\b_close,900]],
    [finish+0.3, [\b_free,900]]
]).recordNRT(oscFilePath:folder+/+"test.osc", outputFilePath:folder+/+"monitor.wav",
    headerFormat:"WAV",sampleFormat:"int24",sampleRate:48000,options:options,
    duration:finish+0.4,action:{0.exit});
)'''.replace('BUFFER', str(buffer)).replace('FLUSH', str(flush)).replace('SECONDS', str(seconds)).replace('CAPTURE', json.dumps(
                (ROOT/'sound/duet_capture.scd').as_posix())), encoding='utf8')
            result = subprocess.run([sclang, '-D', str(script)], capture_output=True, timeout=150)
            self.assertEqual(result.returncode, 0, result.stdout[-1000:])
            data = dict(events=[event('recording_start', 0)])
            split(folder, data, True)
            self.assertGreaterEqual(data['duration_seconds'], seconds)
            self.assertLessEqual(data['duration_seconds'], seconds+flush+.10)
            for name, expected in [('music', [440, 880]), ('conversation', [250]), ('monitor', [440, 880])]:
                with wave.open(str(folder/(name+'.wav'))) as f:
                    def read():
                        raw = np.frombuffer(f.readframes(RATE), 'i1')
                        return raw[2::3].reshape(-1, len(expected))
                    start = read()[:RATE//4]
                    self.assertEqual(bool(start.any()), name == 'conversation', (name,start[:4],np.max(abs(start))))
                    for at in (1, seconds//2, seconds-2):
                        f.setpos(at*RATE)
                        values = read()
                        self.assertEqual(np.max(abs(values)), 13)
                        spectrum = abs(np.fft.rfft(values, axis=0))
                        self.assertEqual(np.argmax(spectrum, axis=0).tolist(), expected)

