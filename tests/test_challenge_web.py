import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from src.sdd.challenge_web import HandsetServer


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.end = {'A': 0., 'B': 0.}
        self.calls = []
        self.ready = True
        self.lost_ack = False

        def press(actor, port):
            self.calls.append(actor)
            if self.ready:
                self.end[actor] = self.now + 15
            if self.lost_ack:
                raise TimeoutError()
            return ['B' if actor == 'A' else 'A', int(self.ready), 220.]

        for name, impl in [('press', press), ('remaining', lambda actor, port: max(0., self.end[actor]-self.now))]:
            self.enterContext(patch('src.sdd.challenge_web.challenge.'+name, side_effect=impl))
        self.server = HandsetServer(('127.0.0.1', 0), 50000)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        base = f'http://127.0.0.1:{self.server.server_port}'
        self.links = {h.actor: base+path for path,h in self.server.handsets.items()}

    def test_root_and_expired_link_explain_how_to_open_the_button(self):
        base = self.links['A'].rsplit('/', 1)[0]
        with urlopen(base+'/') as response:
            self.assertEqual(response.headers.get_content_type(), 'text/html')
            self.assertIn('手机已连到 ThinkPad', response.read().decode('utf-8'))
        with self.assertRaises(HTTPError) as error:
            urlopen(base+'/expired-participant-link')
        with error.exception as response:
            self.assertEqual(response.code, 404)
            self.assertIn('这个参与者链接已失效', response.read().decode('utf-8'))
        with urlopen(self.links['A']+'/?from=test') as response:
            self.assertIn('质疑对方', response.read().decode('utf-8'))

    def request(self, actor, ticket=None):
        url = self.links[actor]
        req = Request(url+'/state') if ticket is None else Request(
            url+'/press', method='POST', headers={'X-SDD-Ticket': ticket})
        with urlopen(req) as response:
            return json.load(response)

    def test_double_tap_refresh_independent_deadlines_and_delayed_duplicate(self):
        key = self.request('A')['ticket']
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.request('A', key), range(2)))
        self.assertEqual([row['remaining'] for row in replies], [15, 15])
        self.now += 4
        self.assertEqual(self.request('A')['remaining'], 11)
        self.assertEqual(self.request('B', self.request('B')['ticket'])['remaining'], 15)
        self.now += 12
        self.assertEqual(self.request('A', key)['remaining'], 0)
        self.assertEqual(self.request('B')['remaining'], 3)
        self.assertEqual(self.calls, ['A', 'B'])

    def test_wrong_role_expired_click_not_ready_and_lost_ack(self):
        with patch('src.sdd.challenge_web.time') as clock:
            clock.monotonic.side_effect = lambda: self.now
            key = self.request('A')['ticket']
            self.request('B', key)
            self.now += 5
            self.request('A', key)
            self.assertEqual(self.calls, [])
            self.ready = False
            self.assertEqual(self.request('A', self.request('A')['ticket'])['notice'], '声部未就绪')
            self.ready, self.lost_ack = True, True
            key = self.request('A')['ticket']
            with self.assertRaises(HTTPError) as exc:
                self.request('A', key)
            self.assertEqual(exc.exception.code, 503)
            self.now += 1
            self.assertEqual(self.request('A', key)['remaining'], 14)
            self.assertEqual(self.calls, ['A', 'A'])
