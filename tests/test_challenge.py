"""Exercise the actual Winter nodes, including commands already in an OSC score."""
from pathlib import Path
import re
import tempfile
import unittest

import numpy as np
from scipy.io import wavfile

from src.sdd.challenge import challenge_command
from src.sdd.mapping_audition import find_sclang
from src.sdd.music_mapping import hz
from src.sdd.performance import ROOT, PerformanceEngine, load_performance_config, play_scores


class ChallengeTests(unittest.TestCase):
    def test_two_node_edges_selection_and_queued_notes(self):
        try:
            find_sclang()
        except RuntimeError as exc:
            self.skipTest(str(exc))

        engine = PerformanceEngine(load_performance_config(ROOT/'config/performance.json'))
        score = [engine.start_voice(role, .02, silent_start=True) for role in 'AB']

        def press(at, actor):
            score.append([at, challenge_command(actor, 'down', live=True)])

        def b_note(at, midi, slot, hold, region):
            score.append([at, ['n_set', 1001, 'sensorMuted', 0, 'noteRegion', region,
                               'noteFrequency', hz(midi), 'glideOrigin', hz(midi),
                               'noteSlot', slot, 'noteHold', hold, 'noteTrigger', 1]])

        for actor in 'AB':
            press(.1, actor)  # no note has sounded yet
            score.append([.15, challenge_command(actor, 'up')])
        score += engine.write_voicing('A', [55, 48, 43, 50], .25)
        b_note(.3, 57, 8, 2., 5)  # still sounding after the following short note
        b_note(.6, 72, 0, .02, 2)
        press(.9, 'B')
        press(1.5, 'A')

        for i in range(1, 120):
            for actor, start in [('B', .9), ('A', 1.5)]:
                score.append([start + i*.15, challenge_command(actor, 'pulse')])
        score += engine.write_voicing('A', [42, 45, 49, 52, 56, 59], 3., drift_focus=True)
        for second in range(3, 16):
            b_note(second+.1, 83, 1, .4, 0)
            score.append([second+.2, ['n_set', 1001, 'trembleSlot', 1,
                                      'trembleFrequency', hz(80), 'trembleTrigger', 1]])
        score.append([18.9, challenge_command('B', 'up')])
        score.append([19.5, challenge_command('A', 'up')])
        press(19.25, 'B')  # A has resumed on the new chord

        b_note(19.8, 64, 3, .02, 2)
        press(20.2, 'A')   # rest: reuse the last audible note
        for role in 'AB':
            score.append([21., ['n_set', engine.node(role), 'gate', 0]])
        score.append([29., ['c_set', 0, 0]])

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            play_scores({'challenge': sorted(score, key=lambda row: row[0])}, {}, out,
                        render=True, blink=True)
            log = (out/'challenge.log').read_text(encoding='utf-8', errors='replace')
            held = list(map(float, re.findall(r'WINTER_HELD_HZ: ([\d.]+)', log)))
            np.testing.assert_allclose(held, [hz(n) for n in (48, 57, 49, 64)], rtol=1e-5)
            durations = list(map(float, re.findall(r'WINTER_RESUME_AFTER_S: ([\d.]+)', log)))
            np.testing.assert_allclose(durations, [18., 18., .75, .75], atol=64/48000)
            rate, audio = wavfile.read(out/'challenge.wav')
            self.assertLess(np.max(abs(audio[-rate//4:])) / np.iinfo(audio.dtype).max, .001)
            for second in (4, 8, 14, 17):
                mono = audio[rate*second:rate*(second+1)].mean(axis=1)
                spectrum = abs(np.fft.rfft(mono * np.hanning(rate)))
                def level(midi):
                    bin_index = round(hz(midi))
                    return spectrum[bin_index-3:bin_index+4].max()
                for midi in (48, 57):
                    self.assertGreater(level(midi), 20 * max(level(83), level(80)))


class TransportTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock, patch
        from src.sdd.duet_audio import DuetAudio, Gestures

        audio = self.audio = DuetAudio.__new__(DuetAudio)
        audio.take = audio.on_challenge = None
        audio.formal_nodes = {1000, 1001}
        audio.process = Mock()
        audio.process.poll.return_value = None
        audio.language = ('127.0.0.1', 8000)
        audio.server = 8001
        audio.socket = Mock()
        audio.last_edge = dict.fromkeys('AB', 0.)
        audio.gestures = Gestures(audio._edge)
        self.clock = self.enterContext(patch('src.sdd.duet_audio.time'))
        self.events = []

    def tick(self, at, actor=None, edge='down', number=1, seq=0, stamp='100'):
        from pythonosc.osc_bundle import OscBundle
        from src.sdd.challenge import osc_message

        a = self.audio
        self.clock.monotonic.return_value = self.clock.time.return_value = at
        a.last_ping = a.last_reply = at
        packets = []
        if actor:
            msg = osc_message('/duet/gesture', [actor, stamp, number, edge, seq])
            packets.append((msg.dgram, ('127.0.0.1', 8002)))
        a.socket.recvfrom.side_effect = packets + [BlockingIOError()]
        a.socket.sendto.reset_mock()
        a.health()
        for call in a.socket.sendto.call_args_list:
            data, addr = call.args
            if addr[1] == a.server:
                bundle = OscBundle(data)
                for msg in bundle:
                    self.assertEqual(msg.address, '/n_set')
                    self.assertNotIn('sensorMuted', msg.params)
                    self.assertNotIn('gate', msg.params)
                    if msg.params[1] != 'challengePulse':
                        self.events.append((at, *msg.params[:2]))

    def test_overlap(self):
        self.tick(1, 'A')
        for i in range(11, 40):
            t = i/10
            if t == 2:
                self.tick(t, 'B')
            if t == 3.4:
                self.tick(t, 'A', 'up')
            if t < 3.4:
                self.tick(t, 'A', 'pulse', seq=i)
            if t > 2:
                self.tick(t, 'B', 'pulse', seq=i)
        self.tick(4, 'B', 'up')
        self.assertEqual(self.events, [(1, 1001, 'challengeDown'), (2, 1000, 'challengeDown'),
                                       (3.4, 1001, 'challengeUp'), (4, 1000, 'challengeUp')])

    def test_tap_repeat_reconnect_and_late_packets(self):
        self.tick(1, 'B')
        self.tick(1.001, 'B')
        self.tick(1.002, 'B', 'up')
        self.tick(1.003, 'B', number=2)
        self.tick(1.004, 'B', 'up')
        self.tick(1.1, 'B', 'pulse', 2, 2)
        self.tick(1.7, 'B', 'pulse', 2, 1)
        self.tick(1.86)
        self.tick(2, 'B', 'pulse', 2, 3)
        self.tick(2.1, 'B', number=2)
        self.tick(2.2, 'B', stamp='101')
        self.tick(2.3, 'B', 'up', 2)
        self.tick(2.4, 'B', 'up', stamp='101')
        self.tick(2.5, 'B', 'up', stamp='101')
        self.assertEqual([row[0] for row in self.events], [1, 1.002, 1.003, 1.86, 2.2, 2.4])

    def test_silent_node_and_no_input(self):
        self.audio.formal_nodes.clear()
        self.tick(1, 'A')
        self.audio.formal_nodes.add(1001)
        self.tick(1.1, 'A', 'pulse', seq=1)
        self.tick(1.2, 'A', 'up')
        self.tick(30)
        self.assertEqual(self.events, [])

    def test_stop_clears_both_without_resume(self):
        self.tick(1, 'A')
        self.tick(1, 'B')
        self.audio.close()
        self.assertFalse(self.audio.gestures.active)
        self.assertEqual(len(self.events), 2)

    def test_real_loopback_phone_to_synth_bundle(self):
        import json
        import socket
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from urllib.request import Request, urlopen
        from pythonosc.osc_bundle import OscBundle
        from src.sdd.challenge_web import HandsetServer

        a = self.audio
        a.socket, sink = [self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                          for _ in range(2)]
        for sock in (a.socket, sink):
            sock.bind(('127.0.0.1', 0))
        a.socket.setblocking(False)
        sink.settimeout(1)
        a.server = sink.getsockname()[1]
        server = self.enterContext(HandsetServer(('127.0.0.1', 0), a.socket.getsockname()[1]))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}' + next(iter(server.handsets))
        with urlopen(url+'/state') as response:
            ticket = json.load(response)['ticket']
        with ThreadPoolExecutor(1) as pool:
            for seq, edge in enumerate(('down', 'pulse', 'up')):
                req = Request(url+'/'+edge, method='POST', headers={
                    'X-SDD-Ticket': ticket, 'X-SDD-Number': '1', 'X-SDD-Seq': str(seq)})
                future = pool.submit(urlopen, req)
                at = 1 + seq*.15
                a.last_ping = a.last_reply = at
                self.clock.monotonic.return_value = self.clock.time.return_value = at
                while not future.done():
                    a.health()
                    threading.Event().wait(.002)
                with future.result() as response:
                    self.assertEqual(json.load(response)['active'], edge != 'up')
                msg, = OscBundle(sink.recv(2048))
                self.assertEqual(msg.params[:3], [1001, 'challenge'+edge.title(), 1])
