"""Malformed MCP input must leave unrelated packaged adapter work intact."""

from pathlib import Path
import tempfile
import unittest

from support import Client, wait_file


class ProtocolAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def connect(self, *, initialize=True):
        client = Client(self.directory, {'FIXTURE_MARKER': str(self.directory / 'pid')},
                        initialize=initialize)
        self.addCleanup(client.close)
        return client

    def test_malformed_and_reused_ids_leave_active_work_alive(self):
        client = self.connect()
        identifier = client.begin('claude.run', {'prompt': 'slow'})
        wait_file(self.directory / 'pid')
        for fields, code in (
            ({'id': '\ud800'}, -32700),
            ({'id': 'invalid', 'params': {'\udfff': 1}}, -32700),
            ({'id': 'invalid', 'params': ['\ud800']}, -32700),
            ({'id': True}, -32600),
            ({'id': identifier}, -32600),
        ):
            with self.subTest(fields=fields):
                client.send({'jsonrpc': '2.0', 'method': 'ping', **fields})
                rejected = client.receive()
                self.assertEqual(rejected['error']['code'], code)
                self.assertEqual(rejected['id'], identifier if fields['id'] == identifier else None)
        self.assertEqual(client.request('ping', {'text': '😀'})['result'], {})
        client.send({'jsonrpc': '2.0', 'method': 'notifications/cancelled',
                     'params': {'requestId': identifier}})
        self.assertEqual(Client.value(client.wait(identifier))['state'], 'cancelled')

    def test_negotiation_uses_exact_supported_dates_and_rejects_malformed_fields(self):
        for proposal, expected in (
            ('2024-11-05', '2024-11-05'), ('2025-03-26', '2025-03-26'),
            ('2025-06-18', '2025-06-18'), ('unsupported', '2025-06-18'),
        ):
            with self.subTest(proposal=proposal):
                client = self.connect(initialize=False)
                for invalid in ({'protocolVersion': True}, {'capabilities': []}, {'clientInfo': {'name': 4}}):
                    params = {'protocolVersion': proposal, 'capabilities': {},
                              'clientInfo': {'name': 'fixture', 'version': '1'}, **invalid}
                    self.assertIn('error', client.request('initialize', params))
                reply = client.request('initialize', {
                    'protocolVersion': proposal, 'capabilities': {},
                    'clientInfo': {'name': 'fixture', 'version': '1'},
                })
                self.assertEqual(reply['result']['protocolVersion'], expected)
