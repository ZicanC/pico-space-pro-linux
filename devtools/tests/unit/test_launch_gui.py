"""simulator/interactive/launch.py: the M5.12 launcher contract (docs/simulator/gui-control.md).

  * the run lock (every subcommand, exit 4 naming the holder), stop at any phase, --size tables;
  * start --gui: session.json / live.json, ctl.sock (ping, status, view, stop, bad_request), stdin EOF,
    exit codes 0/1/5/6, QEMU in its own session;
  * the metric helpers shared by start, smoke and --gui, on hand-computed inputs;
  * plain start unchanged: golden QEMU argv, golden terminal output (fast mode with a fake QEMU, full mode's
    a/l/r/s keys with a stand-in Session).
No QEMU: a fake qemu-system-aarch64 (simgui_support.FAKE_QEMU) and fake QMP servers stand in.
"""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simgui_support as S   # noqa: E402

L = S.load_launch()


def gui_args(mode="fast", **kw):
    return S._Args(mode=mode, display="none", gui=True, **kw)


class GuiFixture:
    """A GuiControl on temp dirs, without stdin."""

    def make(self, mode="fast", stdin_fd=-1):
        self.dir = Path(S.tmpdir())
        self.out = self.dir / "out"
        self.run_dir = Path(tempfile.mkdtemp(prefix="psg-run-"))
        c = L.GuiControl(self.out, gui_args(mode), self.run_dir, stdin_fd=stdin_fd)
        self.addCleanup(self._clean, c, self.dir, self.run_dir)
        return c

    @staticmethod
    def _clean(c, *dirs):
        c.close()
        for d in dirs:
            shutil.rmtree(d, ignore_errors=True)

    def session(self):
        return json.loads((self.out / "session.json").read_text())


def client(path, req, box, delay=0.0):
    """Send one ctl request from a thread (the test's main thread pumps)."""
    def go():
        time.sleep(delay)
        try:
            box.append(S.ctl(path, req, timeout=5))
        except Exception as e:      # noqa: BLE001
            box.append({"exception": repr(e)})
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def pump_until(c, threads, timeout=5.0):
    end = time.time() + timeout
    while any(t.is_alive() for t in threads) and time.time() < end:
        c.pump(0.05)


# ---------------------------------------------------------------- lock

class LockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = S.tmpdir()
        self.work, self.env = S.make_fake_work(self.tmp)
        self.lockfile = self.work / "simulator/out/interactive" / L.LOCK_NAME

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_launch(self, *argv, timeout=60):
        return subprocess.run([sys.executable, "-B", str(S.LAUNCH)] + list(argv), env=self.env, capture_output=True,
                              text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def test_every_subcommand_exits_4_naming_the_holder(self):
        lock = L.SessionLock(self.lockfile)
        me = str(os.getpid())         # a live pid: the message names it and its command
        self.assertTrue(lock.acquire({"pid": os.getpid(), "cmd": "launch.py profile --link bypass", "started": time.time()}))
        try:
            for argv in (["start"], ["start", "--gui", "--display", "none"], ["smoke"], ["profile"], ["replay"],
                         ["prepare"]):
                r = self.run_launch(*argv)
                self.assertEqual(r.returncode, L.EXIT_LOCK_BUSY, (argv, r.stdout, r.stderr))
                self.assertIn(me, r.stdout)
                self.assertIn("launch.py profile --link bypass", r.stdout)
                self.assertIn("占用", r.stdout)
                self.assertNotIn("Traceback", r.stdout + r.stderr)
            # the busy run never writes the holder's session files
            self.assertFalse((self.lockfile.parent / "session.json").exists())
        finally:
            lock.release()

    def test_dead_holder_in_the_file_is_not_named_as_running(self):
        # the file still names a job that is gone while someone else holds the lock (a probe, a job just starting)
        self.lockfile.parent.mkdir(parents=True, exist_ok=True)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        fd = os.open(str(self.lockfile), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            os.write(fd, (json.dumps({"pid": dead.pid, "cmd": "launch.py prepare", "started": time.time()}) + "\n").encode())
            fcntl.flock(fd, fcntl.LOCK_SH)
            r = self.run_launch("smoke")
        finally:
            os.close(fd)
        self.assertEqual(r.returncode, L.EXIT_LOCK_BUSY, r.stdout + r.stderr)
        self.assertIn("已经不在了", r.stdout)
        self.assertNotIn("launch.py prepare", r.stdout)

    def test_a_short_probe_does_not_make_a_launcher_busy(self):
        # the app probes with a shared flock held for microseconds; acquire() tries again for LOCK_RETRY_S
        self.lockfile.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lockfile), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_SH)
        threading.Timer(0.15, lambda: os.close(fd)).start()
        lock = L.SessionLock(self.lockfile)
        t0 = time.time()
        self.assertTrue(lock.acquire({"pid": os.getpid()}))
        self.assertLess(time.time() - t0, L.LOCK_RETRY_S + 0.2)
        lock.release()

    def test_lock_is_free_again_when_the_holder_exits(self):
        code = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('L',sys.argv[1]);"
                "L=importlib.util.module_from_spec(s);s.loader.exec_module(L);"
                "print(L.SessionLock(sys.argv[2]).acquire({'pid':1}))")
        r = subprocess.run([sys.executable, "-c", code, str(S.LAUNCH), str(self.lockfile)], capture_output=True,
                           text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "True", r.stderr)
        lock = L.SessionLock(self.lockfile)
        self.assertTrue(lock.acquire({"pid": os.getpid()}))
        second = L.SessionLock(self.lockfile)
        self.assertFalse(second.acquire({"pid": 0}))
        self.assertEqual(second.holder().get("pid"), os.getpid())
        lock.release()
        self.assertTrue(second.acquire({"pid": 1}))
        second.release()


# ---------------------------------------------------------------- --size

class SizeTest(unittest.TestCase):
    def check(self, mode, size):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return L.check_size(mode, size), out.getvalue()
            except SystemExit as e:
                return e.code, out.getvalue()

    def test_tables(self):
        for mode, size, want in (("fast", "1280x720", "1280x720"), ("fast", "320x320", "320x320"),
                                 ("fast", "4096x4096", "4096x4096"), ("full", "64x64", "64x64"),
                                 ("full", "1281x720", "1280x720"), ("full", "4096x2160", "4096x2160")):
            self.assertEqual(self.check(mode, size)[0], want, (mode, size))
        for mode, size in (("fast", "12x34x"), ("fast", "319x720"), ("fast", "1280x4097"), ("fast", "1280*720"),
                           ("fast", ""), ("full", "5000x720"), ("full", "63x720"), ("full", "1280x720 "),
                           ("full", "１２８０x720")):
            code, text = self.check(mode, size)
            self.assertEqual(code, 1, (mode, size))
            self.assertIn("错误", text)

    def test_cli_rejects_without_a_traceback(self):
        tmp = S.tmpdir()
        try:
            work, env = S.make_fake_work(tmp)
            for argv in (["start", "--size", "12x34x"], ["smoke", "--mode", "full", "--size", "5000x720"]):
                r = subprocess.run([sys.executable, "-B", str(S.LAUNCH)] + argv, env=env, capture_output=True,
                                   text=True, timeout=60, stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 1, (argv, r.stdout, r.stderr))
                self.assertNotIn("Traceback", r.stdout + r.stderr)
                self.assertIn("--size" if "12x34x" in argv else "超出范围", r.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- stop at any phase

class StopTest(unittest.TestCase):
    def fake_session(self, ctl):
        s = L.Session.__new__(L.Session)
        d = Path(S.tmpdir())
        self.addCleanup(shutil.rmtree, d, True)
        s.serial = d / "serial.log"
        s.serial.write_text("PSL-COMPTEST start interactive-fast\n")
        s.proc = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (s.proc.kill(), s.proc.wait()))
        s.t_start, s.marks, s.ctl = time.time(), {}, ctl
        return s

    def test_watch_returns_soon_after_a_stop_request(self):
        ctl = L.Control()
        s = self.fake_session(ctl)
        threading.Timer(0.3, ctl.request_stop, ("test",)).start()
        t0 = time.time()
        with contextlib.redirect_stdout(io.StringIO()):
            ok = s.watch(until="ready", timeout=30, should_stop=lambda: ctl.stop)
        self.assertFalse(ok)
        self.assertLess(time.time() - t0, 1.0)

    def test_watch_without_should_stop_waits_as_before(self):
        s = self.fake_session(L.Control())
        t0 = time.time()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(s.watch(until="ready", timeout=0.5))
        self.assertGreaterEqual(time.time() - t0, 0.5)

    def test_run_child_ends_the_job_on_stop(self):
        ctl = L.Control()
        threading.Timer(0.3, ctl.request_stop, ("test",)).start()
        t0 = time.time()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = L.run_child(["sleep", "30"], ctl)
        self.assertIsNone(rc)
        self.assertLess(time.time() - t0, 2.0)
        self.assertEqual(L.run_child([sys.executable, "-c", "raise SystemExit(3)"]), 3)
        self.assertEqual(L.run_child([sys.executable, "-c", "raise SystemExit(3)"], L.Control()), 3)

    def test_run_child_lets_a_job_that_got_the_terminals_ctrl_c_clean_up(self):
        # a terminal Ctrl+C reaches the whole foreground group: the job already has its SIGINT. A second one
        # from end_child would cut its cleanup short (the Builder VM job powers its VM down in a finally).
        import signal
        d = Path(S.tmpdir())
        self.addCleanup(shutil.rmtree, d, True)
        mark = d / "mark"
        job = ("import sys,time\nmark=open(sys.argv[1],'w')\nprint('up',flush=True)\n"
               "try:\n    time.sleep(30)\nexcept KeyboardInterrupt:\n    mark.write('cleanup-started\\n');mark.flush()\n"
               "    time.sleep(1.0)\n    mark.write('cleanup-done\\n');mark.flush()\n")
        ctl = L.Control()
        orig = L.tty_foreground
        L.tty_foreground = lambda: True
        self.addCleanup(setattr, L, "tty_foreground", orig)
        procs = []
        real_popen = subprocess.Popen

        def popen(*a, **kw):
            procs.append(real_popen(*a, **kw))
            return procs[-1]
        L.subprocess.Popen = popen
        self.addCleanup(setattr, L.subprocess, "Popen", real_popen)

        def ctrl_c():                     # what the terminal does: SIGINT to the job and to the launcher
            procs[0].send_signal(signal.SIGINT)
            ctl.signum = signal.SIGINT
            ctl.request_stop("signal")
        threading.Timer(0.5, ctrl_c).start()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = L.run_child([sys.executable, "-c", job, str(mark)], ctl, stdout=subprocess.DEVNULL)
        self.assertIsNone(rc)
        self.assertEqual(mark.read_text().split(), ["cleanup-started", "cleanup-done"], out.getvalue())
        self.assertIn("Ctrl+C", out.getvalue())

    def test_child_got_signal_only_for_a_terminal_sigint(self):
        import signal
        orig = L.tty_foreground
        self.addCleanup(setattr, L, "tty_foreground", orig)
        L.tty_foreground = lambda: True
        c = L.Control()
        c.request_stop("ctl")
        self.assertFalse(L.child_got_signal(c, {}))
        c = L.Control()
        c.signum = signal.SIGTERM
        c.request_stop("signal")
        self.assertFalse(L.child_got_signal(c, {}))
        c = L.Control()
        c.signum = signal.SIGINT
        c.request_stop("signal")
        self.assertTrue(L.child_got_signal(c, {}))
        self.assertFalse(L.child_got_signal(c, {"start_new_session": True}))
        L.tty_foreground = lambda: False
        self.assertFalse(L.child_got_signal(c, {}))

    def test_qemu_is_stopped_when_start_fails_after_popen(self):
        d = Path(S.tmpdir())
        self.addCleanup(shutil.rmtree, d, True)
        procs, stopped = [], []

        class Fake(L.Session):
            def __init__(self, args, work, *a, **kw):
                self.args, self.full, self.out, self.proc = args, False, d, None

            def stage_share(self, bindir):
                pass

            def start(self, display):
                self.proc = subprocess.Popen(["sleep", "30"])
                procs.append(self.proc)
                raise OSError(28, "No space left on device")

            def stop(self):
                stopped.append(True)
                self.proc.terminate()
                self.proc.wait()
        orig = (L.Session, L.prepare)
        L.Session, L.prepare = Fake, (lambda work, out, *a, **kw: d)
        self.addCleanup(lambda: setattr(L, "Session", orig[0]) or setattr(L, "prepare", orig[1]))
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(OSError):
                L.start_session(gui_args(), d, L.Control())
        self.assertEqual(stopped, [True])
        self.assertIsNotNone(procs[0].poll())

    def test_end_child_escalates_for_a_job_that_ignores_sigint(self):
        import signal
        p = subprocess.Popen([sys.executable, "-c", "import signal,time;signal.signal(signal.SIGINT,signal.SIG_IGN);"
                              "print('up',flush=True);time.sleep(60)"], stdout=subprocess.PIPE)
        p.stdout.readline()
        t0 = time.time()
        L.end_child(p, waits=((signal.SIGINT, 0.3), (signal.SIGTERM, 2)))
        self.assertEqual(p.returncode, -signal.SIGTERM)
        self.assertLess(time.time() - t0, 3)
        p.stdout.close()

    def test_watch_answers_ctl_stop_while_booting(self):
        d = Path(S.tmpdir())
        run_dir = Path(tempfile.mkdtemp(prefix="psg-run-"))
        ctl = L.GuiControl(d / "out", gui_args(), run_dir, stdin_fd=-1)
        try:
            s = self.fake_session(ctl)
            box = []
            client(ctl.ctl_path, {"op": "stop"}, box, delay=0.3)
            t0 = time.time()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(s.watch(until="ready", timeout=30, should_stop=lambda: ctl.stop))
            self.assertLess(time.time() - t0, 1.5)
            self.assertEqual(ctl.reason, "ctl")
        finally:
            ctl.close()
            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(run_dir, ignore_errors=True)


# ---------------------------------------------------------------- session.json, live.json, stdin

class SessionFileTest(GuiFixture, unittest.TestCase):
    def test_phases_are_written_atomically(self):
        c = self.make()
        seen = [self.session()["phase"]]
        for ph, kw in (("booting", {"qemu_pid": 123}), ("ready", {"ready_s": 16.4}), ("stopping", {})):
            c.phase(ph, **kw)
            seen.append(self.session()["phase"])
        c.finish(0, recording="/r")
        doc = self.session()
        seen.append(doc["phase"])
        self.assertEqual(seen, ["preparing", "booting", "ready", "stopping", "stopped"])
        self.assertEqual((doc["exit_code"], doc["qemu_pid"], doc["ready_s"], doc["recording"]), (0, 123, 16.4, "/r"))
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["live.json", "session.json"])   # no temp files
        self.assertFalse(c.ctl_path.exists())
        self.assertEqual(S.shape_diff(S.fixture("session.json"), doc), [])
        self.assertEqual(S.shape_diff(S.fixture("live.json"), json.loads((self.out / "live.json").read_text())), [])

    def test_die_leaves_failed_and_the_error(self):
        c = self.make()
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                L.die("缺少 kernel：/x")
        self.assertEqual(cm.exception.code, 1)
        doc = self.session()
        self.assertEqual(doc["phase"], "failed")
        self.assertEqual(doc["errors"][0]["kind"], "die")
        self.assertEqual(doc["errors"][0]["text"], "缺少 kernel：/x")
        c.phase("stopping")                        # later phases do not hide the failure
        c.finish(1)
        doc = self.session()
        self.assertEqual((doc["phase"], doc["exit_code"]), ("failed", 1))
        c.close()
        self.assertNotIn(c._on_die, L._ON_DIE)

    def test_guest_timeout_milestone_is_an_error_with_the_diag_file(self):
        c = self.make()
        c.milestone(3.0, "reached session at 3.0s")
        c.milestone(600.5, "timeout windows (600s)")
        doc = self.session()
        self.assertEqual([m["text"] for m in doc["milestones"]], ["reached session at 3.0s", "timeout windows (600s)"])
        self.assertEqual(doc["errors"][0]["kind"], "guest-timeout")
        self.assertTrue(doc["errors"][0]["file"].endswith("share/results/diag-windows.txt"))

    def test_stdin_eof_stops(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        c = self.make(stdin_fd=r)
        self.assertFalse(c.pump(0.1))
        os.close(w)
        t0 = time.time()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(c.pump(5.0))
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(c.reason, "stdin-eof")

    def test_signal_style_stop_wakes_a_long_pump(self):
        c = self.make()
        threading.Timer(0.2, c.request_stop, ("signal",)).start()
        t0 = time.time()
        self.assertTrue(c.pump(5.0))
        self.assertLess(time.time() - t0, 1.0)
        t0 = time.time()                           # once stopping, a pump waits its whole time (stop()'s wait)
        self.assertTrue(c.pump(0.3))
        self.assertGreaterEqual(time.time() - t0, 0.25)

    def test_live_reads_the_guest_files_once_booting(self):
        c = self.make(mode="full")
        share = self.out / "share"
        res = share / "results"
        res.mkdir(parents=True)
        (res / "simdrive.status").write_text(
            "mode=view seq=5 head=0.0000,1.6200,0.6000 yaw=-18.000 pitch=0.000 trigger=0.0 squeeze=0.0 keyboards=1 "
            "mice=1 events=3 switches=0 last_input_ns=20100000000 recorded=3 now_ns=25000000000 points=hand "
            "eyes=0.00,0.00 pinch=0.00\n")
        (res / "status.txt").write_text("uptime=24.50\nOK xr=ready session=running frames=1000 room_space=stage "
                                        "windows=3 attached=3 layout_source=default\nmonado=active spaced=active\n")
        (res / "marks.txt").write_text("".join("[%12.6f] m: PSL frame mark: frame %d bytes x\n" % (10 + i * 0.25, i + 1)
                                               for i in range(57)))   # frames 1..57 at 10.00..24.00 s
        (res / "windows.txt").write_text("OK\nwindow id=browser anchor=room pinned=0 pos=0.000000,1.800000,-1.600000 "
                                         "width=0.900000 pixels=1280x800 output=HEADLESS-1\n")
        c.share, c.marks = share, L.MarksTail(res / "marks.txt")
        live = c.live_snapshot()
        self.assertIsNone(live["input"]["mode"])           # preparing: the share may be the last run's
        c.phase("booting")
        c.phase("ready")
        c.set_model({"frame": {"tap": "console", "drops": "0"}, "preview": {"view": "sbs", "stale": "0", "left": "103",
                     "in_age_ms": "120", "eye_age_ms": "131"}, "live": {"msgs": "7712"}, "vst": {"state": "on"},
                     "rate": (4.1, 8.2), "no_output": None})
        live = c.live_snapshot()
        self.assertEqual(live["input"], {"mode": "view", "head": [0.0, 1.62, 0.6], "yaw": -18.0, "pitch": 0.0,
                                         "points": "hand", "keyboards": 1, "mice": 1})
        self.assertEqual(live["uptime"], 24.5)
        self.assertEqual(live["composed_fps"], 4.0)        # window (14, 24] s: 40 marks / 10 s
        # input at 20.1 s; the first mark at or after it is frame 42 at 20.25 s
        self.assertEqual(live["latency"], {"bridge_to_compose_ms": 150.0, "median_ms": 150.0, "n": 1, "clock": "guest"})
        self.assertEqual(live["model"]["pairs_fps"], 4.1)
        self.assertEqual(live["model"]["frame_no"], 103)
        self.assertEqual([w["id"] for w in live["windows"]], ["browser"])
        self.assertEqual(S.shape_diff(S.fixture("live.json"), live), [])


# ---------------------------------------------------------------- ctl.sock

class FakeQmpServer:
    """QEMU-like: one client at a time, records qom-set/qom-get with their values, answers the hooks."""

    def __init__(self, path):
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen(4)
        self.seq = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            f = c.makefile("rwb")
            f.write(b'{"QMP": {"version": {}, "capabilities": []}}\n')
            f.flush()
            last = ""
            for line in f:
                req = json.loads(line)
                ex, a = req["execute"], req.get("arguments", {})
                ret = {}
                if ex == "qom-set":
                    last = a["value"]
                    self.seq.append(("set", last))
                    time.sleep(0.002)               # widen the window an interleaving would need
                elif ex == "qom-get":
                    self.seq.append(("get", last))
                    ret = {"frame status": "ok tap=console in=10 out=20 drops=0",
                           "preview status": "ok preview=on view=sbs stale=0 left=7 right=7",
                           "live": "ok live=1 msgs=5", "vst status": "ok on=1 state=on"}.get(
                        last, "ok view=" + last.split()[-1])
                f.write((json.dumps({"return": ret}) + "\n").encode())
                f.flush()
            f.close()
            c.close()

    def close(self):
        self.srv.close()


class CtlTest(GuiFixture, unittest.TestCase):
    def test_fixture_requests(self):
        live_fx = S.fixture("live.json")
        for case in S.fixture("ctl.jsonl"):
            mode = "fast" if case["mode"] == "fast" else "full"
            with self.subTest(case["name"]):
                c = self.make(mode=mode)
                calls = []
                if case["phase"] in ("ready", "any"):
                    c.phase("booting")
                    c.phase("ready")
                    c.on_view = lambda v: calls.append(v) or "ok view=" + v
                elif case["phase"] == "booting":
                    c.phase("booting")
                box = []
                t = client(c.ctl_path, case["request"], box)
                pump_until(c, [t])
                got = box[0]
                want = case["reply"]
                self.assertEqual((got.get("ok"), got.get("code")), (want["ok"], want.get("code")), got)
                if want.get("live") == "$live.json":
                    self.assertEqual(S.shape_diff(live_fx, got["live"]), [])
                    want = dict(want, live=got["live"])
                self.assertEqual(S.shape_diff(want, got), [], got)
                if case["name"] == "view":
                    self.assertEqual(calls, ["left"])
                    self.assertEqual(c.model, None)    # no poll yet; the next live.json shows the view
                if case["name"] == "stop":
                    self.assertTrue(c.stop)
                    self.assertEqual(c.reason, "ctl")
                self.assertTrue(isinstance(got.get("error", ""), str))

    def test_a_silent_client_holds_the_launcher_at_most_the_request_deadline(self):
        c = self.make()
        silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        silent.connect(str(c.ctl_path))
        self.addCleanup(silent.close)
        trickle = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        trickle.connect(str(c.ctl_path))
        self.addCleanup(trickle.close)
        stop = threading.Event()

        def drip():                       # one byte every 0.3 s, never a newline
            while not stop.wait(0.3):
                try:
                    trickle.send(b"x")
                except OSError:
                    return
        threading.Thread(target=drip, daemon=True).start()
        self.addCleanup(stop.set)
        box = []
        t0 = time.time()
        th = client(c.ctl_path, {"op": "ping"}, box, delay=0.05)
        pump_until(c, [th], timeout=8)
        self.assertEqual(box[0].get("ok"), True, box)
        self.assertLess(time.time() - t0, 2 * L.CTL_REQUEST_S + 1.0)

    def test_stdin_view_key_rewrites_live_json_at_once(self):
        r, w = os.pipe()
        self.addCleanup(os.close, w)
        c = self.make(mode="full", stdin_fd=r)
        self.addCleanup(lambda: os.close(r) if c.stdin_fd is not None else None)
        c.phase("booting")
        c.phase("ready")
        c.on_view = lambda v: "ok view=" + v
        c.model = {"view": "sbs"}
        c.last_live = time.time() + 60             # no periodic write during the test
        os.write(w, b"l\n")
        with contextlib.redirect_stdout(io.StringIO()):
            c.pump(0.3)
        self.assertEqual(json.loads((self.out / "live.json").read_text())["model"]["view"], "left")

    def test_view_and_panelwatch_never_interleave_on_the_hook(self):
        c = self.make(mode="full")
        qsock = self.run_dir / "qmp.sock"
        fake = FakeQmpServer(qsock)
        self.addCleanup(fake.close)
        q = L.Qmp(qsock, timeout=5)
        self.addCleanup(q.close)
        c.phase("booting")
        c.phase("ready")
        c.on_view = lambda v: q.hook("preview " + v)
        box = []
        views = ["ap", "left", "right", "sbs"] * 3
        threads = [client(c.ctl_path, {"op": "view", "view": v}, box, delay=0.01 * i) for i, v in enumerate(views)]
        pw = L.PanelWatch()
        end = time.time() + 10
        while any(t.is_alive() for t in threads) and time.time() < end:
            c.set_model(pw.poll(q, vst=True))        # the main loop: poll, then serve requests
            c.pump(0.05)
        self.assertEqual(len(box), len(views))
        self.assertTrue(all(r["ok"] for r in box), box)
        # every qom-set is followed by the qom-get of the same line, nothing in between
        sets = fake.seq[0::2]
        gets = fake.seq[1::2]
        self.assertEqual([k for k, _ in sets], ["set"] * len(sets))
        self.assertEqual([(("get", v)) for _, v in sets], gets)
        previews = [v for k, v in sets if v.startswith("preview ") and v != "preview status"]
        self.assertEqual(sorted(previews), sorted("preview " + v for v in views))   # each request exactly once
        self.assertEqual(c.model["vst_state"], "on")

    def test_view_failure_reports_hook_failed(self):
        c = self.make(mode="full")
        c.phase("booting")
        c.phase("ready")
        c.on_view = lambda v: "off"
        self.assertEqual(c.handle({"op": "view", "view": "ap"})["code"], "hook_failed")

        def boom(v):
            raise OSError("QMP closed")
        c.on_view = boom
        rep = c.handle({"op": "view", "view": "ap"})
        self.assertEqual((rep["ok"], rep["code"]), (False, "hook_failed"))
        self.assertIn("QMP closed", rep["error"])


# ---------------------------------------------------------------- metric helpers

MARKS_TXT = """[   10.000000] pico-swan monado-service[1019]:  INFO [psl_frame_mark_draw] PSL frame mark: frame 1 bytes 5a target 3552x3840
some other journal line
[   10.250000] pico-swan monado-service[1019]:  INFO [psl_frame_mark_draw] PSL frame mark: frame 2 bytes 5a target 3552x3840
[   10.500000] pico-swan monado-service[1019]:  INFO [psl_frame_mark_draw] PSL frame mark: frame 3 bytes 5a target 3552x3840
[   10.500000] pico-swan monado-service[1019]:  INFO [psl_frame_mark_draw] PSL frame mark: frame 3 bytes 5a target 3552x3840
"""


class MetricsTest(unittest.TestCase):
    def test_parse_marks(self):
        self.assertEqual(L.parse_marks(MARKS_TXT), {1: 10.0, 2: 10.25, 3: 10.5})

    def test_composed_fps_like_smoke(self):
        marks = {n: 5 + 0.25 * n for n in range(1, 101)}           # 4 per second; smoke takes the last 60
        self.assertAlmostEqual(L.composed_fps(marks), 4.0)
        self.assertIsNone(L.composed_fps({1: 3.0}))
        self.assertIsNone(L.composed_fps({}))

    def test_composed_fps_live(self):
        marks = {i + 1: i * 0.25 for i in range(81)}               # 0.00 .. 20.00 s
        self.assertAlmostEqual(L.composed_fps(marks, 21.0), 4.0)   # (10, 20]: 40 marks / 10 s
        young = {i + 1: i * 0.5 for i in range(7)}                 # 0.0 .. 3.0 s, window not covered yet
        self.assertAlmostEqual(L.composed_fps(young, 4.5), 2.0)    # 6 intervals over 3 s
        self.assertEqual(L.composed_fps({1: 0.0, 2: 5.0}, 30.0), 0.0)   # marks stopped: 0, not the old rate
        self.assertIsNone(L.composed_fps({}, 30.0))

    def test_input_to_compose(self):
        marks = {1: 1.0, 2: 1.25, 3: 1.5}
        first, lat = L.input_to_compose(marks, 1.1)
        self.assertEqual(first, 2)
        self.assertAlmostEqual(lat, 0.15)
        first, lat = L.input_to_compose(marks, 1.1, frame=3)       # smoke --mode full: the changed panel frame
        self.assertEqual(first, 2)
        self.assertAlmostEqual(lat, 0.4)
        self.assertEqual(L.input_to_compose(marks, 1.1, frame=9), (2, None))
        self.assertEqual(L.input_to_compose(marks, 2.0), (None, None))

    def test_latency_track(self):
        lt = L.LatencyTrack()
        marks = {1: 1.0, 2: 1.25, 3: 1.5}
        lt.feed(0, marks)
        self.assertEqual(lt.snapshot()["n"], 0)
        lt.feed(1100000000, marks)
        lt.feed(1100000000, marks)                                 # the same input again: no new sample
        lt.feed(1300000000, marks)
        self.assertEqual(lt.snapshot(), {"bridge_to_compose_ms": 200.0, "median_ms": 175.0, "n": 2, "clock": "guest"})
        lt.feed(1600000000, marks)                                 # no mark after it yet: pending
        self.assertEqual(lt.snapshot()["n"], 2)
        marks[4] = 1.75
        lt.feed(1600000000, marks)
        self.assertEqual(lt.snapshot()["bridge_to_compose_ms"], 150.0)
        self.assertEqual(lt.snapshot()["median_ms"], 150.0)

    def test_submit_rate(self):
        last, r = L.submit_rate(None, {"frames": "1000", "uptime": "20.00"})
        self.assertEqual((last, r), ((20.0, 1000), None))
        last, r = L.submit_rate(last, {"frames": "1716", "uptime": "30.00"})
        self.assertAlmostEqual(r, 71.6)
        self.assertEqual(L.submit_rate(last, {"frames": "x"}), (last, None))
        self.assertEqual(L.submit_rate(last, {"frames": "1716", "uptime": "30.00"}), (last, None))

    def test_panel_helpers(self):
        self.assertIsNone(L.panel_rate(None, (1.0, 5, 10)))
        self.assertEqual(L.panel_rate((1.0, 5, 10), (3.0, 13, 26)), (4.0, 8.0))
        self.assertEqual(L.panel_reason({}, None), "模型没有取帧（frame-tap 没接）")
        self.assertIn("tap=off", L.panel_reason({"tap": "off"}, None))
        self.assertIn("AP 没有送来帧", L.panel_reason({"tap": "console"}, (0.0, 0.0)))
        self.assertIn("眼后端没有输出", L.panel_reason({"tap": "console"}, (4.0, 0.0)))
        self.assertIsNone(L.panel_reason({"tap": "console"}, (4.0, 8.0)))
        self.assertIsNone(L.panel_reason({"tap": "console"}, None))

    def test_marks_tail(self):
        d = Path(S.tmpdir())
        self.addCleanup(shutil.rmtree, d, True)
        p = d / "marks.txt"
        mt = L.MarksTail(p)
        self.assertEqual(mt.read(), {})
        lines = MARKS_TXT.splitlines(True)
        p.write_text(lines[0] + lines[1] + lines[2][:30])          # the last line half written
        self.assertEqual(mt.read(), {1: 10.0})
        with open(p, "a") as f:
            f.write(lines[2][30:] + lines[3])
        self.assertEqual(mt.read(), {1: 10.0, 2: 10.25, 3: 10.5})
        with open(p, "a") as f:                                    # Monado restarted: numbering begins again
            f.write("[   40.000000] x: PSL frame mark: frame 1 bytes 5a\n")
        self.assertEqual(mt.read(), {1: 40.0})
        p.write_text("[   50.000000] x: PSL frame mark: frame 7 bytes 5a\n")   # a new run truncated the file
        self.assertEqual(mt.read(), {7: 50.0})

    def test_live_parts(self):
        st = L.parse_kv("mode=app seq=1 head=1.0000,1.6200,-0.5000 yaw=12.500 pitch=-3.000 keyboards=1 mice=2 "
                        "mode=ignored")
        self.assertEqual(L.live_input(st), {"mode": "app", "head": [1.0, 1.62, -0.5], "yaw": 12.5, "pitch": -3.0,
                                            "points": None, "keyboards": 1, "mice": 2})
        self.assertEqual(L.live_input({})["mode"], None)
        self.assertEqual(L.live_model(None), None)
        m = L.live_model({"frame": {"tap": "console", "drops": "2"}, "preview": {"view": "ap", "stale": "1"},
                          "live": {}, "rate": None, "no_output": None})
        self.assertEqual((m["tap"], m["drops"], m["view"], m["stale"], m["in_fps"], m["live_msgs"], m["vst_state"]),
                         ("console", 2, "ap", True, None, None, None))


# ---------------------------------------------------------------- plain start unchanged

class GoldenTest(unittest.TestCase):
    def test_qemu_argv_unchanged(self):
        self.assertEqual(S.golden_argv(L), S.fixture("golden-argv.json"))

    def test_plain_fast_start_output_unchanged(self):
        tmp = S.tmpdir()
        try:
            rc, out, work = S.run_plain_start(S.LAUNCH, tmp, ["--classic"])
            self.assertEqual(rc, 0, out)
            want = (S.FIXTURES / "golden-start-fast.txt").read_text().splitlines()
            self.assertEqual(S.normalize_output(out, work), want, out)
            self.assertFalse((work / "simulator/out/interactive/session.json").exists())
            self.assertFalse((work / "simulator/out/interactive/live.json").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_plain_start_asks_for_the_shell(self):
        """Only one line more, because this image has none."""
        tmp = S.tmpdir()
        try:
            rc, out, work = S.run_plain_start(S.LAUNCH, tmp)
            self.assertEqual(rc, 0, out)
            lines = S.normalize_output(out, work)
            more = [x for x in lines if "没有外壳" in x]
            self.assertEqual(len(more), 1, out)
            lines.remove(more[0])
            self.assertEqual(lines, (S.FIXTURES / "golden-start-fast.txt").read_text().splitlines(), out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_plain_full_start_keys_unchanged(self):
        rc, out, alive_after_eof = S.run_plain_full(S.LAUNCH, ["a", "l", "x", "r", "s"], extra=["--classic"])
        self.assertEqual(rc, 0, out)
        self.assertTrue(alive_after_eof, "without --gui, stdin EOF must not stop the run")
        want = (S.FIXTURES / "golden-start-full-keys.txt").read_text().splitlines()
        self.assertEqual(S.normalize_full(out), want, out)


# ---------------------------------------------------------------- start --gui end to end (fake QEMU)

class GuiStartTest(unittest.TestCase):
    def setUp(self):
        self.tmp = S.tmpdir()
        self.work, self.env = S.make_fake_work(self.tmp)
        self.out = self.work / "simulator/out/interactive"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, *extra, env=None):
        return subprocess.Popen([sys.executable, "-B", str(S.LAUNCH), "start", "--gui", "--display", "none"] + list(extra),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=dict(self.env, **(env or {})))

    def session(self):
        return S.read_json(self.out / "session.json") or {}

    def finish(self, p, timeout=60):
        """Wait for the launcher to exit with stdin still open (closing it would be a stop request)."""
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

    def test_ready_then_ctl_stop(self):
        p = self.start("--ready-timeout", "20")
        phases = []

        def ready():
            ph = self.session().get("phase")
            if ph and (not phases or phases[-1] != ph):
                phases.append(ph)
            return ph == "ready"
        if not S.wait_for(ready, 20, 0.01):
            self.fail(self.finish(p))
        doc = self.session()
        self.assertIn("booting", phases)
        qpid = doc["qemu_pid"]
        self.assertEqual(os.getpgid(qpid), qpid)          # QEMU leads its own session (start_new_session)
        self.assertNotEqual(os.getpgid(qpid), os.getpgid(p.pid))
        self.assertEqual(S.ctl(doc["ctl"], {"op": "ping"})["phase"], "ready")
        # live.json every 2 s; the rate needs two status.txt samples with different guest uptimes
        live = S.wait_for(lambda: (lambda l: l if l and l["desktop"]["submit_fps"] else None)(
            S.read_json(self.out / "live.json")), 8, 0.2)
        self.assertIsNotNone(live)
        self.assertEqual(live["input"]["mode"], "view")
        self.assertGreater(live["desktop"]["submit_fps"], 0)
        self.assertEqual(S.ctl(doc["ctl"], {"op": "status"})["live"]["phase"], "ready")
        self.assertEqual(S.ctl(doc["ctl"], {"op": "view", "view": "ap"})["code"], "not_full")
        self.assertTrue(S.ctl(doc["ctl"], {"op": "stop"})["ok"])
        out = self.finish(p)
        self.assertEqual(p.returncode, 0, out)
        doc = self.session()
        self.assertEqual((doc["phase"], doc["exit_code"], doc["errors"]), ("stopped", 0, []))
        self.assertTrue(doc["recording"] and Path(doc["recording"]).is_dir())
        self.assertEqual([m["text"].split()[0] for m in doc["milestones"]], ["start", "reached", "ready"])
        self.assertIn("system_powerdown", out)
        self.assertEqual(S.shape_diff(S.fixture("session.json"), doc), [])
        self.assertEqual(S.shape_diff(S.fixture("live.json"), S.read_json(self.out / "live.json")), [])
        self.assertFalse(Path(doc["ctl"]).exists())
        lock = L.SessionLock(self.out / L.LOCK_NAME)       # released
        self.assertTrue(lock.acquire({"pid": 1}))
        lock.release()

    def test_stdin_eof_stops_and_powers_down(self):
        p = self.start("--ready-timeout", "20")
        self.assertTrue(S.wait_for(lambda: self.session().get("phase") == "ready", 20, 0.02))
        p.stdin.close()                                    # what an app crash does
        out = self.finish(p)
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("标准输入关闭了", out)
        self.assertIn("QEMU 退出码 0", out)                # the guest was powered down, not killed
        self.assertEqual(self.session()["phase"], "stopped")

    def test_qemu_exiting_before_ready_is_exit_6(self):
        p = self.start("--ready-timeout", "20", env={"FAKE_QEMU_MODE": "die-early"})
        out = self.finish(p)
        self.assertEqual(p.returncode, L.EXIT_QEMU, out)
        doc = self.session()
        self.assertEqual(doc["phase"], "failed")
        self.assertEqual(doc["errors"][0]["kind"], "qemu-exit")
        self.assertIn("fake failure for the test", doc["errors"][0]["text"])
        self.assertTrue(doc["errors"][0]["file"].endswith("qemu.out"))

    def test_ready_timeout_is_exit_5(self):
        p = self.start("--ready-timeout", "1.5", env={"FAKE_QEMU_MODE": "slow"})
        out = self.finish(p)
        self.assertEqual(p.returncode, L.EXIT_READY_TIMEOUT, out)
        doc = self.session()
        self.assertEqual((doc["phase"], doc["errors"][0]["kind"]), ("failed", "ready-timeout"))

    def test_die_is_exit_1_with_the_error(self):
        p = self.start("--mode", "full", "--size", "5000x720")
        out = self.finish(p)
        self.assertEqual(p.returncode, 1, out)
        self.assertNotIn("Traceback", out)
        doc = self.session()
        self.assertEqual((doc["phase"], doc["exit_code"], doc["errors"][0]["kind"]), ("failed", 1, "die"))
        self.assertIn("超出范围", doc["errors"][0]["text"])

    def test_stop_during_booting(self):
        p = self.start("--ready-timeout", "60", env={"FAKE_QEMU_MODE": "slow"})
        self.assertTrue(S.wait_for(lambda: self.session().get("phase") == "booting", 20, 0.02))
        doc = self.session()
        t0 = time.time()
        self.assertTrue(S.ctl(doc["ctl"], {"op": "stop"})["ok"])
        out = self.finish(p)
        self.assertEqual(p.returncode, 0, out)
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(self.session()["phase"], "stopped")

    def test_fake_needs_gui_and_out(self):
        for argv in (["start", "--fake"], ["start", "--gui", "--fake"], ["start", "--out", "/x"]):
            r = subprocess.run([sys.executable, "-B", str(S.LAUNCH)] + argv, env=self.env, capture_output=True,
                               text=True, timeout=30, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 2, (argv, r.stderr))


if __name__ == "__main__":
    unittest.main()
