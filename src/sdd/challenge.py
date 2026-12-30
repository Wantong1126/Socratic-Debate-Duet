"""Hold Space in this window to challenge the other player."""
import socket
import time

from pythonosc.osc_message import OscMessage
from pythonosc.osc_message_builder import OscMessageBuilder


def osc_message(address, arguments=()):
    builder = OscMessageBuilder(address=address)
    for arg in arguments:
        builder.add_arg(arg)
    return builder.build()


def challenge_command(actor, edge=None, *, live=False):
    node = {'A': 1001, 'B': 1000}[actor]
    control = {None: 'challenge', 'down': 'challengeDown', 'up': 'challengeUp',
               'pulse': 'challengePulse'}[edge]
    return ['n_set', node, control, 1] + (['challengeLive', int(live)] if edge == 'down' else [])


class Gestures:
    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.latest = dict.fromkeys('AB', (0, 0))
        self.active = {}

    def expire(self, now):
        for actor, (_, deadline) in list(self.active.items()):
            if now >= deadline:
                self.release(actor)

    def release(self, actor):
        if self.active.pop(actor, None):
            self.dispatch(actor, 'up')

    def receive(self, now, actor, generation, number, edge, seq):
        self.expire(now)
        key = generation, number
        if key < self.latest[actor]:
            return False
        if key > self.latest[actor]:
            if edge == 'pulse':
                return False
            self.release(actor)
            self.latest[actor] = key
            if edge == 'down' and self.dispatch(actor, edge):
                self.active[actor] = (seq, now + .75)
        elif edge == 'up':
            self.release(actor)
        elif edge == 'pulse' and actor in self.active and seq > self.active[actor][0]:
            self.dispatch(actor, edge)
            self.active[actor] = (seq, now + .75)
        return actor in self.active


class NoDuet(RuntimeError):
    pass


def discover_port():
    from .mapping_audition import audition_port_pairs

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(('127.0.0.1', 0))
        probe = osc_message('/duet/discover').dgram
        for language, _ in audition_port_pairs():
            sock.sendto(probe, ('127.0.0.1', language))
        deadline = time.monotonic() + .25
        found = set()
        while time.monotonic() < deadline:
            sock.settimeout(max(.001, deadline-time.monotonic()))
            try:
                data, addr = sock.recvfrom(2048)
            except ConnectionResetError:  # unoccupied Windows UDP port
                continue
            except socket.timeout:
                break
            msg = OscMessage(data)
            if addr[0] == '127.0.0.1' and msg.address == '/duet/control_port':
                found.add(msg.params[0])
        if not found:
            raise NoDuet('没有找到正在发声的本机双人演出')
        if len(found) > 1:
            raise RuntimeError(f'有多个演出，请用 --port 选择演出终端显示的端口 {sorted(found)}')
        return found.pop()


def send_edge(port, actor, generation, number, edge, seq):
    args = [actor, str(generation), number, edge, seq]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(.45)
        sock.sendto(osc_message('/duet/gesture', args).dgram, ('127.0.0.1', port))
        data, addr = sock.recvfrom(2048)
        msg = OscMessage(data)
        if addr != ('127.0.0.1', port) or msg.address != '/duet/ack':
            raise OSError('Unexpected gesture reply')
        return bool(msg.params[0])


def main():
    import argparse
    import tkinter as tk

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from', dest='actor', choices=('A', 'B'), required=True)
    parser.add_argument('--port', type=int)
    args = parser.parse_args()
    port = args.port or discover_port()
    window = tk.Tk()
    window.title('TIES ' + args.actor)
    tk.Label(window, text=args.actor + ' · 按住空格质疑对方', padx=40, pady=30).pack()
    generation = str(time.monotonic_ns())
    number = seq = 0
    timer = None

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        def send(edge):
            nonlocal seq
            seq += 1
            packet = osc_message('/duet/gesture', [args.actor, generation, number, edge, seq])
            sock.sendto(packet.dgram, ('127.0.0.1', port))

        def pulse():
            nonlocal timer
            send('pulse')
            timer = window.after(150, pulse)

        def down(event):
            nonlocal timer, number
            if timer is None:
                number += 1
                send('down')
                timer = window.after(150, pulse)

        def release(event=None):
            nonlocal timer
            if timer is not None:
                window.after_cancel(timer)
                timer = None
                send('up')

        window.bind('<KeyPress-space>', down)
        window.bind('<KeyRelease-space>', release)
        window.bind('<FocusOut>', release)
        window.protocol('WM_DELETE_WINDOW', lambda: (release(), window.destroy()))
        window.mainloop()


if __name__ == '__main__':
    main()
