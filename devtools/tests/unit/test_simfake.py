"""simulator/interactive/simfake.py: `launch.py start --gui --fake --out DIR`, the stand-in for front-end tests.

The whole cycle (ready, ctl, fake QMP input and screendumps, stop) in a few seconds, the same JSON shapes as
the real launcher (the shared fixtures in devtools/tests/fixtures/sim-gui/), the failure modes, and that the
fake never takes the run lock or touches the build tree.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simgui_support as S   # noqa: E402

L = S.load_launch(name="psl_launch_simfake")


def key(q, code, down):
    return q.cmd("input-send-event", events=[{"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": code}}}])


def read_ppm(p):
    data = Path(p).read_bytes()
    head = data.split(b"\n", 3)
    assert head[0] == b"P6", head[0]
    w, h = (int(x) for x in head[1].split())
    assert head[2] == b"255"
    px = head[3]
    assert len(px) == 3 * w * h, (len(px), w, h)
    return w, h, px


class FakeRun:
    def start_fake(self, *extra, env=None):
        self.out = Path(S.tmpdir())
        self.addCleanup(shutil.rmtree, self.out, True)
        p = subprocess.Popen([sys.executable, "-B", str(S.LAUNCH), "start", "--gui", "--fake", "--out", str(self.out)]
                             + list(extra), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env=dict(os.environ, **(env or {})))
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def session(self):
        return S.read_json(self.out / "session.json") or {}

    def live(self):
        return S.read_json(self.out / "live.json") or {}

    def wait_phase(self, ph, timeout=5.0):
        return S.wait_for(lambda: self.session().get("phase") == ph, timeout, 0.02)

    def finish(self, p, timeout=20):
        killer = threading.Timer(timeout, p.kill)
        killer.start()
        try:
            out = p.stdout.read()
            p.wait()
        finally:
            killer.cancel()
            p.stdout.close()
            if not p.stdin.closed:
                p.stdin.close()
        return out.decode(errors="replace")


class SimfakeCycleTest(FakeRun, unittest.TestCase):
    def test_full_mode_cycle_under_5_seconds(self):
        t0 = time.time()
        p = self.start_fake("--mode", "full", "--link", "bypass", "--size", "640x360")
        self.assertTrue(self.wait_phase("ready"), self.session())
        doc = self.session()
        self.assertTrue(doc["fake"])
        self.assertEqual(S.ctl(doc["ctl"], {"op": "ping"})["phase"], "ready")
        q = S.QmpClient(doc["qmp_tools"])
        try:
            self.assertEqual(q.greeting["QMP"]["version"]["package"], "simfake")
            # F1 flips the bridge's mode; the next status shows it
            key(q, "f1", True)
            key(q, "f1", False)
            self.assertEqual(S.ctl(doc["ctl"], {"op": "status"})["live"]["input"]["mode"], "app")
            key(q, "f1", True)
            key(q, "f1", False)
            # a 150-count move to the right turns the head 18 degrees right
            q.cmd("input-send-event", events=[{"type": "rel", "data": {"axis": "x", "value": 150}}])
            live = S.ctl(doc["ctl"], {"op": "status"})["live"]
            self.assertEqual(live["input"]["mode"], "view")
            self.assertAlmostEqual(live["input"]["yaw"], -18.0, places=3)
            # screendumps: the size asked for, and the picture follows the view and the input
            self.assertEqual(q.cmd("screendump", filename=str(self.out / "a.ppm"), device="vivian"), {"return": {}})
            self.assertEqual(S.ctl(doc["ctl"], {"op": "view", "view": "left"})["reply"], "ok view=left")
            self.assertEqual(q.cmd("screendump", filename=str(self.out / "b.ppm"), device="vivian"), {"return": {}})
            q.cmd("input-send-event", events=[{"type": "rel", "data": {"axis": "x", "value": -40}}])
            self.assertEqual(q.cmd("screendump", filename=str(self.out / "c.ppm")), {"return": {}})
            a, b, c = (read_ppm(self.out / n) for n in ("a.ppm", "b.ppm", "c.ppm"))
            self.assertEqual(a[:2], (640, 360))
            self.assertNotEqual(a[2], b[2])
            self.assertNotEqual(b[2], c[2])
            self.assertGreater(len(set(a[2][i:i + 3] for i in range(0, len(a[2]), 3 * 97))), 1)   # not one colour
            live = S.ctl(doc["ctl"], {"op": "status"})["live"]
            self.assertEqual(live["model"]["view"], "left")
            self.assertGreater(live["latency"]["n"], 0)
            self.assertEqual(S.shape_diff(S.fixture("live.json"), live), [])
        finally:
            q.close()
        self.assertTrue(S.ctl(doc["ctl"], {"op": "stop"})["ok"])
        out = self.finish(p)
        self.assertEqual(p.returncode, 0, out)
        self.assertLess(time.time() - t0, 5.0)
        doc = self.session()
        self.assertEqual((doc["phase"], doc["exit_code"], doc["errors"]), ("stopped", 0, []))
        self.assertEqual(S.shape_diff(S.fixture("session.json"), doc), [])
        self.assertEqual(S.shape_diff(S.fixture("live.json"), self.live()), [])
        inputs = [json.loads(l) for l in (self.out / "inputs.jsonl").read_text().splitlines()]
        self.assertEqual(len(inputs), 6)
        self.assertEqual(inputs[0]["events"], [{"type": "key", "data": {"down": True, "key": {"type": "qcode", "data": "f1"}}}])
        self.assertEqual((self.out / "forbidden.jsonl").read_text(), "")
        self.assertFalse(Path(doc["ctl"]).exists())
        self.assertFalse(Path(doc["qmp_tools"]).exists())

    def test_fast_mode_and_stdin_eof(self):
        p = self.start_fake("--size", "800x600")
        self.assertTrue(self.wait_phase("ready"))
        doc = self.session()
        self.assertEqual((doc["mode"], doc["link"], doc["size"]), ("fast", None, "800x600"))
        rep = S.ctl(doc["ctl"], {"op": "view", "view": "ap"})
        self.assertEqual((rep["ok"], rep["code"]), (False, "not_full"))
        q = S.QmpClient(doc["qmp_tools"])
        try:
            self.assertEqual(q.cmd("screendump", filename=str(self.out / "f.ppm"), device="vivian")["error"]["class"],
                             "DeviceNotFound")
            self.assertEqual(q.cmd("screendump", filename=str(self.out / "f.ppm")), {"return": {}})
            self.assertEqual(read_ppm(self.out / "f.ppm")[:2], (800, 600))
            self.assertIn("error", q.cmd("qom-get", path="/machine/peripheral/vivian", property="hook"))
            self.assertIn("error", q.cmd("no-such-command"))
        finally:
            q.close()
        forbidden = [json.loads(l) for l in (self.out / "forbidden.jsonl").read_text().splitlines()]
        self.assertEqual([f["execute"] for f in forbidden], ["qom-get"])
        self.assertIsNone(self.live()["model"])
        p.stdin.close()
        out = self.finish(p)
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual(self.session()["phase"], "stopped")

    def test_qmp_needs_capabilities_first_and_serves_one_client(self):
        import socket
        p = self.start_fake()
        self.assertTrue(self.wait_phase("ready"))
        path = self.session()["qmp_tools"]
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(path)
        f = s.makefile("rwb")
        self.assertIn("QMP", json.loads(f.readline()))
        f.write(b'{"execute": "query-status"}\n')
        f.flush()
        self.assertEqual(json.loads(f.readline())["error"]["class"], "CommandNotFound")
        f.write(b'{"execute": "qmp_capabilities", "id": 7}\n')
        f.flush()
        self.assertEqual(json.loads(f.readline()), {"return": {}, "id": 7})
        self.assertEqual(json.loads(f.readline())["event"], "RESUME")      # an event clients must skip
        s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)            # QEMU: the second client waits
        s2.settimeout(0.5)
        s2.connect(path)
        with self.assertRaises(socket.timeout):
            s2.recv(10)
        f.close()
        s.close()
        s2.settimeout(5)
        self.assertIn(b"QMP", s2.recv(4096))                               # served once the first left
        s2.close()
        S.ctl(self.session()["ctl"], {"op": "stop"})
        self.finish(p)
        self.assertEqual(p.returncode, 0)

    def test_never_takes_the_lock_or_touches_the_build_tree(self):
        work = Path(S.tmpdir())
        self.addCleanup(shutil.rmtree, work, True)
        (work / "desktop/out/rootfs").mkdir(parents=True)
        lock = L.SessionLock(work / "simulator/out/interactive" / L.LOCK_NAME)
        self.assertTrue(lock.acquire({"pid": 99, "cmd": "launch.py profile"}))   # a real run holds the lock
        try:
            p = self.start_fake(env={"PSL_WORK": str(work)})
            self.assertTrue(self.wait_phase("ready"))
            S.ctl(self.session()["ctl"], {"op": "stop"})
            out = self.finish(p)
            self.assertEqual(p.returncode, 0, out)
            self.assertEqual(sorted(x.name for x in (work / "simulator/out/interactive").iterdir()), [L.LOCK_NAME])
        finally:
            lock.release()


class SimfakeFailureTest(FakeRun, unittest.TestCase):
    def run_fail(self, kind, *extra, stop=False):
        p = self.start_fake(*extra, env={"PSL_SIMFAKE_FAIL": kind})
        if stop:
            self.assertTrue(self.wait_phase("ready"))
            time.sleep(0.8)
            S.ctl(self.session()["ctl"], {"op": "stop"})
        out = self.finish(p)
        return p.returncode, self.session(), out

    def test_die(self):
        rc, doc, out = self.run_fail("die")
        self.assertEqual(rc, 1, out)
        self.assertEqual((doc["phase"], doc["errors"][0]["kind"], doc["exit_code"]), ("failed", "die", 1))

    def test_qemu_exit(self):
        rc, doc, out = self.run_fail("qemu-exit")
        self.assertEqual(rc, L.EXIT_QEMU, out)
        self.assertEqual((doc["phase"], doc["errors"][0]["kind"]), ("failed", "qemu-exit"))

    def test_ready_timeout(self):
        rc, doc, out = self.run_fail("ready-timeout", "--ready-timeout", "0.5")
        self.assertEqual(rc, L.EXIT_READY_TIMEOUT, out)
        self.assertEqual((doc["phase"], doc["errors"][0]["kind"]), ("failed", "ready-timeout"))

    def test_guest_timeout_keeps_running(self):
        rc, doc, out = self.run_fail("guest-timeout", stop=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(doc["errors"][0]["kind"], "guest-timeout")
        self.assertTrue(doc["errors"][0]["file"].endswith("diag-windows.txt"))

    def test_panel(self):
        rc, doc, out = self.run_fail("panel", "--mode", "full", stop=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(doc["errors"][0]["kind"], "panel")
        self.assertIn("面板无输出", doc["errors"][0]["text"])


if __name__ == "__main__":
    unittest.main()
