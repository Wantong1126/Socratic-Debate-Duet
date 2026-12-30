import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from src.sdd.challenge_web import HandsetServer


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.edge = self.enterContext(patch('src.sdd.challenge_web.challenge.send_edge', return_value=True))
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

    def test_role_binding_and_expiry(self):
        with patch('src.sdd.challenge_web.time') as clock:
            clock.monotonic.side_effect = lambda: self.now
            clock.monotonic_ns.return_value = 123
            with urlopen(self.links['A']+'/state') as response:
                key = json.load(response)['ticket']

            def post(actor, edge):
                req = Request(self.links[actor]+'/'+edge, method='POST', headers={
                    'X-SDD-Ticket': key, 'X-SDD-Number': '1', 'X-SDD-Seq': '2'})
                with urlopen(req) as response:
                    return json.load(response)['active']

            self.assertFalse(post('B', 'down'))
            for edge in ('down', 'pulse', 'up'):
                self.assertTrue(post('A', edge))
                self.edge.assert_called_with(50000, 'A', 123, 1, edge, 2)
            self.now += 4
            self.assertFalse(post('A', 'down'))
            self.assertEqual(self.edge.call_count, 3)
