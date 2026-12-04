"""A dead supervisor is not itself proof of completed process cleanup."""
import os
import sys
import unittest
from unittest.mock import Mock, patch
from support import packaged_root
sys.path.insert(0, str(packaged_root() / 'bin'))
import plugin_runtime as runtime
from plugin_runtime import Failure, Process

class CleanupReceiptTests(unittest.TestCase):
    def check_receipt(self, data):
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, data)
            os.close(write_fd)
            write_fd = None
            Process.confirm_cleanup(read_fd)
        finally:
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)
    def test_positive_confirmation_is_required(self):
        self.check_receipt(b'{"cleanup_confirmed":true}')
    def test_eof_without_confirmation_is_unknown(self):
        with self.assertRaises(Failure) as result:
            self.check_receipt(b'')
        self.assertEqual(result.exception.code, 'cleanup_unconfirmed')
    def test_negative_or_malformed_confirmation_is_unknown(self):
        for data in (b'{"cleanup_confirmed":false}', b'not-json', b'{"cleanup_confirmed":1}'):
            with self.assertRaises(Failure):
                self.check_receipt(data)

    def test_denied_process_inspection_cannot_confirm_cleanup(self):
        child=Mock(pid=42,returncode=0)
        writes=[]
        report=Mock(returncode=1,stdout='',stderr='permission denied')
        with patch.object(runtime.subprocess,'Popen',return_value=child), patch.object(runtime.os,'waitid',return_value=object()), patch.object(runtime.os,'killpg',side_effect=PermissionError()), patch.object(runtime.subprocess,'run',return_value=report), patch.object(runtime.os,'write',side_effect=lambda fd,data:writes.append((fd,data))), patch.object(runtime.os,'close'), patch.object(runtime.signal,'signal'):
            result=runtime.supervise(10,11,['/unused'])
        self.assertEqual(result,70)
        receipt=runtime.decoded(next(data for fd,data in writes if fd==11))
        self.assertFalse(receipt['cleanup_confirmed'])

if __name__ == '__main__':
    unittest.main()
