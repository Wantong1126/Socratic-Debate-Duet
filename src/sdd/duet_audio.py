"""Realtime transport and process watchdog, independent of sensor quality."""
from itertools import groupby
import socket
import subprocess
import time

from pythonosc.osc_bundle_builder import OscBundleBuilder
from pythonosc.osc_message import OscMessage
from pythonosc.osc_message_builder import OscMessageBuilder

from .mapping_render import sc_atom
from .performance import ROOT, sc_setup

OSC_LEAD_SECONDS = .06


class DuetAudio:
    def __init__(self, output):
        from .mapping_audition import find_sclang, receiver_port_candidates

        try:
            language, self.server = next(receiver_port_candidates())
        except StopIteration as exc:
            raise RuntimeError('no free UDP ports for the Winter audio process') from exc
        sclang = find_sclang()
        self.language = ('127.0.0.1', language)
        self.log = output/'live.log'
        self.last_ping = self.last_reply = time.monotonic()
        script = output/'live.scd'
        header = ('(\nvar root, definition, defDirectory, lastPing, stop, stopping=false;\n'
                  f'root = {sc_atom(str(ROOT))}; defDirectory = {sc_atom(str(output))};\n')
        script.write_text(header+sc_setup(blink=True)+r'''
s = Server(\duet, NetAddr("127.0.0.1", SERVER_PORT));
s.options.numInputBusChannels=0; s.options.numOutputBusChannels=2;
s.options.memSize=262144; s.options.numWireBufs=1024;
stop = {
    if(stopping.not) {
        stopping = true;
        Routine({
            s.sendMsg(\n_set, 1010, \alive, 0);
            0.6.wait;
            s.quit; 0.4.wait; "DUET_STOPPED".postln; 0.exit;
        }).play(SystemClock);
    };
};
s.waitForBoot({ Routine({
    s.sendMsg(\d_loadDir, defDirectory);
    ~winterSampleCommands.do { |command| s.sendMsg(*command) };
    s.sync;
    s.sendMsg(\d_recv, SynthDef(\duetMaster, { |alive=1|
        ReplaceOut.ar(0, In.ar(0, 2) * LagUD.kr(alive, 0.15, 0.5));
    }).asBytes);
    s.sync; s.sendMsg(\s_new, \duetMaster, 1010, 1, 0); s.sync;
    lastPing = Main.elapsedTime;
    OSCdef(\duetPing, { |msg, when, addr|
        lastPing = Main.elapsedTime;
        if(s.serverRunning) { addr.sendMsg("/duet/pong") };
    }, "/duet/ping");
    OSCdef(\duetStop, { stop.value }, "/duet/stop");
    SystemClock.sched(0.25, {
        if((Main.elapsedTime-lastPing) > 3) { "DUET_HOST_LOST".postln; stop.value };
        if(stopping) { nil } { 0.25 };
    });
    "DUET_READY".postln;
}).play(SystemClock) }, 20, { 1.exit });
)
'''.replace('SERVER_PORT', str(self.server)), encoding='utf-8')
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(('127.0.0.1', 0))
        self.socket.setblocking(False)
        self.process = None
        try:
            with self.log.open('w', encoding='utf-8') as log:
                self.process = subprocess.Popen([sclang, '-u', str(language), '-D', str(script)],
                    cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            deadline = time.monotonic()+30
            while True:
                output_text = self.log.read_text(encoding='utf-8', errors='replace')
                if 'DUET_READY' in output_text:
                    break
                if self.process.poll() is not None or 'ERROR:' in output_text or time.monotonic() > deadline:
                    raise RuntimeError(f'Winter audio did not start, see {self.log}')
                time.sleep(.05)
            self.last_reply = time.monotonic()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _message(address, arguments=()):
        builder = OscMessageBuilder(address=address)
        for arg in arguments:
            builder.add_arg(arg)
        return builder.build()

    def health(self):
        now = time.monotonic()
        if now-self.last_ping >= .25:
            self.socket.sendto(self._message('/duet/ping').dgram, self.language)
            self.last_ping = now
        while True:
            try:
                payload, address = self.socket.recvfrom(2048)
            except BlockingIOError:
                break
            if address == self.language and OscMessage(payload).address == '/duet/pong':
                self.last_reply = now
        if self.process.poll() is not None or now-self.last_reply > 2:
            raise RuntimeError(f'Winter audio process connection lost, see {self.log}')

    def send(self, now, messages):
        # Use one dispatch time so all five steps of a drift keep their spacing.
        # The lead covers the server's audio block scheduling ahead of wall time.
        dispatch = time.time()+OSC_LEAD_SECONDS
        for at, rows in groupby(sorted(messages, key=lambda row: row[0]), key=lambda row: row[0]):
            bundle = OscBundleBuilder(dispatch+max(0., at-now))
            for _, command in rows:
                bundle.add_content(self._message('/'+command[0], command[1:]))
            self.socket.sendto(bundle.build().dgram, ('127.0.0.1', self.server))

    def close(self):
        from .mapping_audition import _terminate_receiver

        try:
            if self.process is not None and self.process.poll() is None:
                try:
                    self.socket.sendto(self._message('/duet/stop').dgram, self.language)
                    self.process.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    self.socket.sendto(self._message('/quit').dgram, ('127.0.0.1', self.server))
                    _terminate_receiver(self.process)
        finally:
            self.socket.close()
