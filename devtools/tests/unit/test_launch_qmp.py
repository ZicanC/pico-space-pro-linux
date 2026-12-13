"""simulator/interactive/launch.py: Qmp.close() really ends the QMP connection.

QEMU serves one QMP client at a time. If close() leaves the connection open, the next client
(stop()'s system_powerdown) never gets a greeting and times out, and the guest is killed instead of
shut down. Found in the M5.9 final run: every sim step logged "客体没有按时关机（timed out）".
"""
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest

_SRC = Path(__file__).resolve().parents[3] / "simulator" / "interactive" / "launch.py"
_spec = importlib.util.spec_from_file_location("psl_launch", _SRC)
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)


class FakeQmp:
    """One client at a time, like QEMU: greet, answer every command, notice when the client hangs up."""

    def __init__(self, path):
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        self.hangups = []
        self.commands = []
        self.t = threading.Thread(target=self.serve, daemon=True)
        self.t.start()

    def serve(self):
        for n in range(2):
            c, _ = self.srv.accept()
            c.settimeout(5)
            f = c.makefile("rwb")
            f.write(b'{"QMP": {"version": {}, "capabilities": []}}\n')
            f.flush()
            try:
                while True:
                    line = f.readline()
                    if not line:
                        self.hangups.append(n)
                        break
                    self.commands.append((n, json.loads(line)["execute"]))
                    f.write(b'{"return": {}}\n')
                    f.flush()
            except socket.timeout:
                return          # the client never hung up: the next one is never served
            finally:
                f.close()
                c.close()

    def close(self):
        self.srv.close()


class QmpCloseTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "q.sock")
        self.fake = FakeQmp(self.path)

    def tearDown(self):
        self.fake.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass
        os.rmdir(self.dir)

    def test_close_hangs_up_while_the_object_is_still_referenced(self):
        q = L.Qmp(self.path, timeout=2)
        q.cmd("query-status")
        q.close()                       # q stays referenced, as in the smoke tests before stop()
        q2 = L.Qmp(self.path, timeout=2)   # stop() connects again: must get its greeting
        q2.cmd("system_powerdown")
        q2.close()
        self.fake.t.join(5)
        self.assertEqual(self.fake.hangups, [0, 1])
        self.assertIn((1, "system_powerdown"), self.fake.commands)
        del q


if __name__ == "__main__":
    unittest.main()
