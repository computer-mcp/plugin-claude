"""Public MCP validation against the packaged adapter."""

import tempfile
import unittest

from support import Client


class RobustnessTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.client = Client(directory)
        self.addCleanup(self.client.close)

    def test_invalid_arguments_are_rejected(self):
        for arguments in ({'arbitrary_cwd': '/outside'}, {'no_session_persistence': 'false'}):
            with self.subTest(arguments=arguments):
                reply = self.client.call('claude.run', {'prompt': 'hello', **arguments})
                self.assertTrue(reply['result']['isError'])
                self.assertEqual(Client.value(reply)['error']['code'], 'invalid_arguments')

    def test_native_error_with_a_successful_exit_is_a_tool_error(self):
        reply = self.client.call('claude.run', {'prompt': 'error'})
        self.assertTrue(reply['result']['isError'])
        result = Client.value(reply)
        self.assertEqual(result['exit_code'], 0)
        self.assertTrue(result['final_event']['is_error'])
