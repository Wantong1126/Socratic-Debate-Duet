"""Realtime transport and process watchdog, independent of sensor quality."""
from itertools import groupby
from collections import deque
import json
from contextlib import nullcontext
import socket
import threading
from queue import SimpleQueue
import subprocess
import time

from pythonosc.osc_bundle_builder import OscBundleBuilder
from pythonosc.osc_message import OscMessage, ParseError

from .mapping_render import sc_atom
from .challenge import challenge_command, osc_message
from .performance import ROOT, sc_setup, voice_definitions

OSC_LEAD_SECONDS = .06


def capture_script(source, take):
    def string(value):
        return json.dumps(str(value).replace('\\', '/'), ensure_ascii=False)

    options = f'''
s.options.inDevice = {string(take.pair[0])};
s.options.outDevice = {string(take.pair[1])};
s.options.sampleRate = 48000;
s.options.blockSize = 64;
s.options.hardwareBufferSize = 512;
s.options.numInputBusChannels = 1;
thisProcess.interpreter.executeFile(root +/+ "sound/duet_capture.scd");
'''
    start = r'''
    ~armed = false;
    OSCdef(\tiesArm, { |msg, when, addr|
        if(addr.ip == "127.0.0.1") { ~armed = true };
    }, '/duet/arm');
    "TIES_BOOTED".postln;
    100.do { if(~armed.not and: {stopping.not}) { 0.05.wait } };
    OSCdef(\tiesArm).free;
    if(~armed.not or: {stopping}) { s.quit; 0.4.wait; 1.exit };
    OSCdef(\tiesFrame, { |msg|
        ("TIES_FRAME " ++ msg[3..6].collect(_.asInteger).join(" ")).postln;
    }, '/ties/frame', s.addr);
    s.sendMsg(\d_recv, ~tiesCapture.asBytes);
    s.sendMsg(\b_alloc, 900, 16384, 3);
    s.sync;
    s.sendMsg(\b_write, 900, PCM_PATH, "raw", "int24", 0, 0, 1);
    s.sync;
    s.sendMsg(\s_new, \tiesCapture, 90000, 3, 1010);
    s.sync;
'''.replace('PCM_PATH', string(take.raw_path))
    finish = r'''
            // Allow two full DiskOut half-buffers past the existing fade.
            0.36.wait;
            s.sendMsg(\n_free, 90000); s.sync;
            s.sendMsg(\b_close, 900); s.sync;
            s.sendMsg(\b_free, 900); s.sync;
'''
    return (source.replace('CAPTURE_OPTIONS', options)
            .replace('CAPTURE_START', start)
            .replace('CAPTURE_FINISH', finish))


class DuetAudio:
    def __init__(self, output, music, take=None):
        self.take = take
        from .mapping_audition import find_sclang, receiver_port_candidates

        try:
            language, self.server = next(receiver_port_candidates())
        except StopIteration as exc:
            raise RuntimeError('no free UDP ports for the Winter audio process') from exc
        sclang = find_sclang()
        self.language = ('127.0.0.1', language)
        self.log = output/'live.log'
        self.last_ping = self.last_reply = time.monotonic()
        self.formal_nodes = set()
        self.buttons = {actor: deque() for actor in 'AB'}
        self.next_button = dict.fromkeys('AB', 0.)
        self.on_challenge = None
        script = output/'live.scd'
        header = ('(\nvar root, definition, defDirectory, lastPing, controlPort, stop, stopping=false, deadlines;\n'
                  'deadlines = Dictionary.new;\n'
                  f'root = {sc_atom(str(ROOT))}; defDirectory = {sc_atom(str(output))};\n')
        source = (header+sc_setup(voice_definitions(music).values(), blink=True)+r'''
s = Server(\duet, NetAddr("127.0.0.1", SERVER_PORT));
CAPTURE_OPTIONS
s.options.numOutputBusChannels=2;
s.options.memSize=262144; s.options.numWireBufs=1024;
stop = {
    if(stopping.not) {
        stopping = true;
        Routine({
            s.sendMsg(\n_set, 1010, \alive, 0);
            0.6.wait;
            CAPTURE_FINISH
            s.quit; 0.4.wait; "DUET_STOPPED".postln; 0.exit;
        }).play(SystemClock);
    };
};
s.waitForBoot({ Routine({
    OSCdef(\duetStop, { stop.value }, "/duet/stop");
    ~winterDefCommands.do { |command| s.sendMsg(*command) };
    ~winterSampleCommands.do { |command| s.sendMsg(*command) };
    s.sync;
    s.sendMsg(\d_recv, SynthDef(\duetMaster, { |alive=1|
        ReplaceOut.ar(0, In.ar(0, 2) * LagUD.kr(alive, 0.15, 0.5));
    }).asBytes);
    s.sync; s.sendMsg(\s_new, \duetMaster, 1010, 1, 0); s.sync;
    CAPTURE_START
    lastPing = Main.elapsedTime;
    OSCdef(\duetPing, { |msg, when, addr|
        lastPing = Main.elapsedTime;
        controlPort = addr.port;
        if(s.serverRunning) { addr.sendMsg("/duet/pong") };
    }, "/duet/ping");
    OSCdef(\duetDiscover, { |msg, when, addr|
        if((addr.ip == "127.0.0.1") and: {controlPort.notNil}) {
            addr.sendMsg("/duet/control_port", controlPort)
        };
    }, "/duet/discover");
    OSCdef(\duetChallengeResult, { |msg|
        var actor = if(msg[1] == 1000, "B", "A");
        var finish = Main.elapsedTime + msg[6];
        deadlines[actor] = if(msg[4] == 2, { finish.min(deadlines[actor] ? finish) }, { finish });
        if(msg[3] > 0) {
            NetAddr("127.0.0.1", msg[3].asInteger).sendMsg("/duet/challenge/result",
                if(msg[1] == 1000, "A", "B"), msg[4].asInteger, msg[5])
        };
    }, "/winter/challenge", s.addr);
    OSCdef(\duetReadState, { |msg, when, addr|
        if((addr.ip == "127.0.0.1") and: {addr.port == controlPort}) {
            NetAddr("127.0.0.1", msg[2]).sendMsg("/duet/challenge/remaining",
                ((deadlines[msg[1].asString] ? 0) - Main.elapsedTime).max(0).asFloat);
        }
    }, "/duet/read_state");
    SystemClock.sched(0.25, {
        if((Main.elapsedTime-lastPing) > 3) { "DUET_HOST_LOST".postln; stop.value };
        if(stopping) { nil } { 0.25 };
    });
    "DUET_READY".postln;
}).play(SystemClock) }, 20, { 1.exit });
)
'''.replace('SERVER_PORT', str(self.server)))
        if take:
            source = capture_script(source, take)
            self.lines = SimpleQueue()
            self.armed = False
        else:
            source = (source.replace('CAPTURE_OPTIONS', 's.options.numInputBusChannels=0;')
                      .replace('CAPTURE_START', '').replace('CAPTURE_FINISH', ''))
        script.write_text(source, encoding='utf-8')
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(('127.0.0.1', 0))
        self.socket.setblocking(False)
        self.process = None
        try:
            with self.log.open('w', encoding='utf-8') if not take else nullcontext(subprocess.PIPE) as log:
                self.process = subprocess.Popen([sclang, '-u', str(language), '-D', str(script)],
                    cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if take:
                self.reader = threading.Thread(target=self.read_lines, daemon=True)
                self.reader.start()
            deadline = time.monotonic()+30
            output_text = ''
            while True:
                if take:
                    from .take import check_boot, save
                    output_text += self.drain()
                    if not self.armed and 'TIES_BOOTED' in output_text:
                        check_boot(output_text, take.pair)
                        self.socket.sendto(osc_message('/duet/arm').dgram, self.language)
                        self.armed = True
                    if ('DUET_READY' in output_text and 'TIES_FRAME' in output_text and
                            take.raw_path.exists() and take.raw_path.stat().st_size > 0):
                        take.audio = self
                        save(take.folder, take.data)
                        take.check(time.monotonic())
                        break
                else:
                    output_text = self.log.read_text(encoding='utf-8', errors='replace')
                    if 'DUET_READY' in output_text:
                        break
                if self.process.poll() is not None or 'ERROR:' in output_text or time.monotonic() > deadline:
                    detail = (output_text[-800:] if take else str(self.log))
                    raise RuntimeError(f'Winter audio did not start. Check 48 kHz WASAPI and mic permission. {detail}')
                time.sleep(.05)
            self.last_reply = time.monotonic()
            print(f'双人演出本机控制端口 {self.socket.getsockname()[1]}', flush=True)
        except BaseException:
            self.close()
            raise

    def read_lines(self):
        with self.process.stdout as stream:
            for line in stream:
                self.lines.put(line.decode('utf8', 'replace'))

    def drain(self):
        lines = []
        while not self.lines.empty():
            line = self.lines.get()
            if line.startswith('TIES_FRAME '):
                self.take.frame(*map(int, line.split()[1:]))
            if any(f'FAILURE IN SERVER /{cmd}' in line for cmd in ('b_', 's_new', 'd_')):
                raise RuntimeError('Winter audio 启动或录音失败 ' + line.strip())
            lines.append(line)
        return ''.join(lines)

    def mark(self, index):
        from .take import NODE
        command = osc_message('/n_set', [NODE, 'marker', index])
        self.socket.sendto(command.dgram, ('127.0.0.1', self.server))

    def health(self):
        now = time.monotonic()
        if self.take:
            self.drain()
            self.take.check(now)
        if now-self.last_ping >= .25:
            self.socket.sendto(osc_message('/duet/ping').dgram, self.language)
            self.last_ping = now
        while True:
            try:
                payload, address = self.socket.recvfrom(2048)
            except BlockingIOError:
                break
            try:
                msg = OscMessage(payload)
            except ParseError:
                continue
            if address == self.language and msg.address == '/duet/pong':
                self.last_reply = now
            elif msg.address == '/duet/challenge' and msg.params in (['A'], ['B']):
                self.buttons[msg.params[0]].append(address)
            elif msg.address == '/duet/challenge/state' and msg.params in (['A'], ['B']):
                query = osc_message('/duet/read_state', [msg.params[0], address[1]])
                self.socket.sendto(query.dgram, self.language)
        # A trigger control is sampled once per audio block. Keep simultaneous
        # requests for one voice distinct so each button gets its own reply.
        for actor, pending in self.buttons.items():
            if pending and now >= self.next_button[actor]:
                address = pending.popleft()
                command = challenge_command(actor, address[1])
                if command[1] in self.formal_nodes:
                    self.send(0., [[0., command]])
                    if self.on_challenge:
                        self.on_challenge(actor)
                else:
                    target = 'B' if actor == 'A' else 'A'
                    reply = osc_message('/duet/challenge/result', [target, 0, 0.])
                    self.socket.sendto(reply.dgram, address)
                self.next_button[actor] = now + .012
        if self.process.poll() is not None or now-self.last_reply > 2:
            raise RuntimeError('Winter audio process connection lost')

    def send(self, now, messages, *, timeline_origin=None):
        # Use one dispatch time so all five steps of a drift keep their spacing.
        # The lead covers the server's audio block scheduling ahead of wall time.
        dispatch = time.time()+OSC_LEAD_SECONDS
        for at, rows in groupby(sorted(messages, key=lambda row: row[0]), key=lambda row: row[0]):
            # A replay has a fixed wall-clock origin. Raw processing time must not shift its notes.
            deadline = dispatch+max(0., at-now) if timeline_origin is None else timeline_origin+at
            bundle = OscBundleBuilder(deadline)
            for _, command in rows:
                if command[0] == 's_new' and command[2] in (1000, 1001):
                    self.formal_nodes.add(command[2])
                bundle.add_content(osc_message('/'+command[0], command[1:]))
            self.socket.sendto(bundle.build().dgram, ('127.0.0.1', self.server))

    def close(self):
        from .mapping_audition import _terminate_receiver

        try:
            if self.process is not None and self.process.poll() is None:
                try:
                    self.socket.sendto(osc_message('/duet/stop').dgram, self.language)
                    self.process.wait(timeout=5)
                    if self.take:
                        self.reader.join(timeout=1)
                        stopped = 'DUET_STOPPED' in self.drain()
                        if self.take.audio and not stopped:
                            raise RuntimeError('录音进程异常退出')
                except (OSError, subprocess.TimeoutExpired):
                    self.socket.sendto(osc_message('/quit').dgram, ('127.0.0.1', self.server))
                    _terminate_receiver(self.process)
                    if self.take and self.take.audio:
                        raise RuntimeError('录音进程关闭超时')
            elif self.take and self.take.audio:
                raise RuntimeError('录音进程已中断')
        finally:
            self.socket.close()
