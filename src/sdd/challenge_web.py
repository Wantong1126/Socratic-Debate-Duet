"""LAN handsets for the local duet. Run independently of the audio session."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit

from . import challenge


class LocalDuet:
    def __init__(self, port):
        self.fixed_port = port
        self.port = port
        self.next_search = 0.
        self.lock = threading.Lock()

    def locate(self):
        with self.lock:
            if self.port is None and time.monotonic() >= self.next_search:
                try:
                    self.port = challenge.discover_port()
                except challenge.NoDuet:
                    self.next_search = time.monotonic() + 1
            return self.port

    def lost(self, port):
        with self.lock:
            if self.port == port:
                self.port = self.fixed_port


class Handset:
    def __init__(self, actor, duet):
        self.actor = actor
        self.duet = duet
        self.tickets = {}
        self.lock = threading.Lock()

    def state(self, submitted=None):
        with self.lock:
            port = self.duet.locate()
            try:
                seconds = challenge.remaining(self.actor, port) if port else 0.
                now = time.monotonic()
                self.tickets = {key: value for key, value in self.tickets.items()
                                if value[0] > now and value[1] == port}
                notice = ''
                if seconds > 0:
                    self.tickets.clear()
                elif submitted is not None and submitted in self.tickets:
                    # Consume every tab's ticket before dispatch, even if the audio ACK is lost.
                    self.tickets.clear()
                    status = challenge.press(self.actor, port)[1] if port else 0
                    if status:
                        seconds = challenge.remaining(self.actor, port)
                    else:
                        notice = '声部未就绪'
                ticket = None
                if seconds <= 0:
                    ticket = secrets.token_urlsafe(16)
                    self.tickets[ticket] = (time.monotonic()+4, port)
                return dict(remaining=seconds, ticket=ticket, notice=notice)
            except OSError:
                self.duet.lost(port)
                self.tickets.clear()
                raise


class HandsetServer(ThreadingHTTPServer):
    def __init__(self, address, audio_port=None):
        super().__init__(address, Handler)
        duet = LocalDuet(audio_port)
        self.handsets = {'/'+secrets.token_urlsafe(20): Handset(actor, duet) for actor in 'AB'}
        self.page = Path(__file__).with_name('challenge_phone.html').read_bytes()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Polls and private performer URLs do not belong in the show log.

    def reply(self, code, body, kind='application/json'):
        if kind == 'application/json':
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', kind+'; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # A sleeping phone can disappear after audio has accepted.

    def do_GET(self):
        path = urlsplit(self.path).path.rstrip('/')
        if path == '/health':
            return self.reply(200, dict(service='sdd-challenge', pid=os.getpid()))
        if path in self.server.handsets:
            return self.reply(200, self.server.page, 'text/html')
        if path.endswith('/state'):
            return self.button_request(path, False)
        title = '手机已连到 ThinkPad' if not path else '这个参与者链接已失效'
        page = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<title>SDD 手机按钮</title>'
                '<main style="max-width:26rem;margin:12vh auto;padding:1.25rem;font:1.125rem/1.6 system-ui">'
                f'<h1>{title}</h1>'
                '<p>请从本次启动手机服务的 PowerShell 复制完整的「给 A 的链接」或「给 B 的链接」，'
                '包括地址末尾的识别码。</p></main></html>')
        self.reply(404 if path else 200, page.encode('utf-8'), 'text/html')

    def do_POST(self):
        self.button_request(urlsplit(self.path).path, True)

    def button_request(self, path, write):
        prefix, _, suffix = path.rpartition('/')
        handset = self.server.handsets.get(prefix)
        if not handset or suffix != ('press' if write else 'state'):
            return self.reply(404, {})
        ticket = None
        if write:
            ticket = self.headers.get('X-SDD-Ticket')
            if not ticket:
                return self.reply(400, {})
        try:
            state = handset.state(ticket)
        except (OSError, RuntimeError) as exc:
            return self.reply(503, dict(error=str(exc)))
        self.reply(200, state)


def lan_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(('192.0.2.1', 9))  # Ask the routing table; send no packet.
            return probe.getsockname()[0]
        except OSError:
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
                if not ipaddress.IPv4Address(ip).is_loopback:
                    return ip
    raise OSError('请用 --bind 指定演出 Wi-Fi 的 IPv4 地址')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', type=ipaddress.IPv4Address, help='本机演出 Wi-Fi 的 IPv4 地址')
    parser.add_argument('--port', type=int, default=8765, help='HTTP 端口')
    parser.add_argument('--audio-port', type=int, help='指定某一场双人演出的本机控制端口')
    args = parser.parse_args()
    ip = str(args.bind or lan_address())
    if ipaddress.IPv4Address(ip).is_unspecified:
        parser.error('--bind 需要填写手机可访问的 Wi-Fi 地址')
    try:
        with HandsetServer((ip, args.port), args.audio_port) as server:
            base = f'http://{ip}:{server.server_port}'
            for path, handset in server.handsets.items():
                print(f'给 {handset.actor} 的链接  {base}{path}', flush=True)
            print(f'手机连通性检查  {base}/', flush=True)
            print(f'PowerShell 检查  {base}/health    Ctrl+C 停止网页服务', flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        parser.exit(1, f'网页服务启动失败。{exc}\n')


if __name__ == '__main__':
    main()
