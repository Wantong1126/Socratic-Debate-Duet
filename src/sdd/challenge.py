"""Press A's or B's challenge button on a running local duet."""
import argparse
import socket
import time

from pythonosc.osc_message import OscMessage
from pythonosc.osc_message_builder import OscMessageBuilder


def osc_message(address, arguments=()):
    builder = OscMessageBuilder(address=address)
    for arg in arguments:
        builder.add_arg(arg)
    return builder.build()


def challenge_command(actor, reply_port=0):
    node = {'A': 1001, 'B': 1000}[actor]
    return ['n_set', node, 'challengePort', reply_port, 'challenge', 1]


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


def _request(actor, port, address, response):
    if port is None:
        port = discover_port()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(('127.0.0.1', 0))
        sock.sendto(osc_message(address, [actor]).dgram, ('127.0.0.1', port))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            sock.settimeout(max(.001, deadline-time.monotonic()))
            data, addr = sock.recvfrom(2048)
            msg = OscMessage(data)
            if addr[0] == '127.0.0.1' and msg.address == response:
                return msg.params
        raise TimeoutError('等待演出电脑确认超时')


def press(actor, port=None):
    return _request(actor, port, '/duet/challenge', '/duet/challenge/result')


def remaining(actor, port=None):
    return _request(actor, port, '/duet/challenge/state', '/duet/challenge/remaining')[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from', dest='actor', choices=('A', 'B'), required=True)
    parser.add_argument('--port', type=int, help='演出终端显示的本机控制端口')
    args = parser.parse_args()
    try:
        target, status, hz = press(args.actor, args.port)
    except (RuntimeError, OSError) as exc:
        parser.exit(1, f'未收到演出确认。{exc}\n')
    if not status:
        print(f'{target} 声部未就绪')
    else:
        action = '开始持续 15 秒' if status == 1 else '持续中，沿用原结束时间'
        print(f'{target} 留下 {hz:.2f} Hz，{action}')


if __name__ == '__main__':
    main()
