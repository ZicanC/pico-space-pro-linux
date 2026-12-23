"""Unit tests for the debugging mode of the interactive simulator (launch.py start --mode debug, interactive/debugmode.py):
what QEMU is told, what is built from which sources, how a changed program gets into the running guest, what of the log is
shown.

No QEMU and no Builder VM is started: the build is a stand-in, and so is the guest (interactive/guest/debug.sh).
Run from simulator/: python3 -m unittest discover -s tests
"""
import contextlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent.parent / "interactive"


def load(name):
    spec = importlib.util.spec_from_file_location("interactive_" + name, str(HERE / (name + ".py")))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


L, D = load("launch"), load("debugmode")
sys.modules["debugmode"] = D            # launch.py imports it from its own folder


class Dir(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)

    def write(self, name, text="", mode=0o644):
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        p.chmod(mode)
        return p


class OptionsTest(Dir):
    room = (3840, 2100)                 # the screen

    def setUp(self):
        super().setUp()
        self.said = io.StringIO()

    def args(self, *argv):
        got = []
        with mock.patch.object(sys, "argv", ["launch.py", *argv]), mock.patch.object(L, "find_work"), \
                mock.patch.object(D, "screen_room", return_value=self.room), contextlib.redirect_stdout(self.said), \
                mock.patch.object(L, "take_lock"), mock.patch.object(L, "cmd_start", got.append), \
                mock.patch.object(L, "cmd_smoke", got.append), mock.patch.object(L, "cmd_profile", got.append), \
                contextlib.redirect_stderr(io.StringIO()):
            L.main()
        return got[0]

    def test_every_mode_has_its_defaults(self):
        for mode, (size, smp, mem) in L.DEFAULTS.items():
            for cmd in ("start", "smoke"):
                a = self.args(cmd, "--mode", mode)
                self.assertEqual((a.size, a.smp, a.mem), (size, smp, mem), mode)
            self.assertEqual(L.check_size(mode, size), size)
        a = self.args("start", "--mode", "debug", "--size", "1280x800", "--smp", "2", "--mem", "2048")
        self.assertEqual((a.size, a.smp, a.mem), ("1280x800", 2, 2048))
        self.assertEqual(self.args("profile").mode, "full")

    def test_the_window_fits_on_the_screen(self):
        """QEMU's window is as large as the picture, and what is beside the screen cannot be reached."""
        def size(*argv, room):
            self.room, self.said = room, io.StringIO()
            return self.args("start", "--mode", "debug", *argv).size, self.said.getvalue().count("\n")
        self.assertEqual(size(room=(3840, 2100)), ("1920x1200", 0))
        self.assertEqual(size(room=(1920, 1200)), ("1920x1200", 0))
        self.assertEqual(size(room=(1920, 946)), ("1504x940", 1), "the largest that fits, and it is said")
        self.assertEqual(size(room=(1100, 946)), ("1088x680", 1))
        self.assertEqual(size(room=(500, 300)), ("1024x640", 1), "not smaller than launch.py takes")
        self.assertEqual(size(room=None), ("1920x1200", 0))
        self.assertEqual(size("--size", "2560x1600", room=(1920, 946)), ("2560x1600", 1), "a wish is a wish")
        self.assertEqual(size("--size", "1280x800", room=(1920, 946)), ("1280x800", 0))
        self.assertEqual(size("--gui", "--size", "1920x1200", room=(1920, 946)), ("1504x940", 1), "the app always says one")
        self.assertEqual(size("--gui", "--size", "1600x1000", room=(1920, 946)), ("1600x1000", 1))
        self.assertEqual(size("--display", "none", room=(1920, 946)), ("1920x1200", 0), "no window")
        self.assertEqual(L.check_size("debug", "1024x640"), "1024x640")
        # fast mode's window is one of the same kind; the preview of the full mode is not
        for argv, room, want in ((["--size", "1920x1080"], (1920, 946), ("1920x1080", 1)), ([], (1920, 946), ("1280x720", 0)),
                                 ([], (1200, 600), ("1056x594", 1)), ([], (300, 300), ("576x324", 1)),
                                 (["--mode", "full"], (1200, 600), ("1280x720", 0))):
            self.room, self.said = room, io.StringIO()
            self.assertEqual((self.args("start", *argv).size, self.said.getvalue().count("\n")), want, argv)
        self.assertEqual(size("--size", "big", room=(1920, 946)), ("big", 0), "check_size() says what is wrong")

    def test_the_screen_is_asked(self):
        def room(out, **kw):
            with mock.patch.object(D.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=out), **kw):
                return D.screen_room()
        self.assertEqual(room("1920 946\n"), (1920, 946))
        self.assertIsNone(room(""))
        self.assertIsNone(room("0 -32\n"))
        with mock.patch.object(D.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(D.screen_room())

    def test_it_is_always_the_shell(self):
        self.assertEqual(self.args("start", "--mode", "debug").desktop, "shell")
        self.assertEqual(self.args("start", "--mode", "debug", "--classic").desktop, "shell")

    def test_nothing_to_measure(self):
        with self.assertRaises(SystemExit):
            self.args("profile", "--mode", "debug")

    def test_qemu(self):
        def argv(mode, display):
            s = L.Session.__new__(L.Session)
            s.args = SimpleNamespace(cmd="start", mode=mode, size="1920x1200", smp=4, mem=3072, desktop="shell", link="bypass",
                                     accel="hvf", no_tap=False, frame_hash=False, frame_dump=0)
            s.full, s.debug, s.work, s.out, s.tmp = False, mode == "debug", self.dir, self.dir, self.dir
            s.share, s.serial, s.qmp_path = self.dir / "share", self.dir / "serial.log", self.dir / "qmp.sock"
            s.art = {"kernel": "Image", "initrd": "initrd", "rootfs": "rootfs"}
            s.kernel, s.initrd, s.qemu = "Image", "initrd", "qemu"
            with mock.patch.object(L, "free_udp_port", return_value=1):
                return s.qemu_argv(display)
        a = argv("debug", "cocoa")
        self.assertIn("virtio-tablet-pci", a)
        self.assertNotIn("virtio-mouse-pci", a)
        self.assertIn("psl.comptest=interactive-debug", a[a.index("-append") + 1].split())
        self.assertIn("virtio-gpu-pci,xres=1920,yres=1200", a)
        self.assertEqual(a[a.index("-display") + 1], "cocoa")       # a pixel is a pixel, nothing is grabbed
        fast = argv("fast", "cocoa")
        self.assertIn("virtio-mouse-pci", fast)
        self.assertNotIn("virtio-tablet-pci", fast)
        self.assertIn("psl.comptest=interactive-fast", fast[fast.index("-append") + 1].split())
        self.assertIn("full-grab", fast[fast.index("-display") + 1])


class SourcesTest(Dir):
    def setUp(self):
        super().setUp()
        for n in ("src/psl-shell/main.c", "src/psl-shell/icons/x.svg", "pkgs/psl-desktop/PKGBUILD"):
            self.write(n, n)

    def test_what_counts(self):
        names = set(D.sources(self.dir))
        for n in ("src/psl-shell/.main.c.swp", "src/psl-shell/main.c~", "src/x.tmp", "src/__pycache__/a.pyc", "src/.git/HEAD",
                  "docs/01.md", "tests/shell/run.sh"):
            self.write(n, "x")
        self.assertEqual(set(D.sources(self.dir)), names)
        self.assertEqual(names, {"src/psl-shell/main.c", "src/psl-shell/icons/x.svg", "pkgs/psl-desktop/PKGBUILD"})

    def test_digest(self):
        def digest():
            return D.digest(self.dir, D.sources(self.dir))
        one = digest()
        os.utime(self.dir / "src/psl-shell/main.c", (1, 1))
        self.assertEqual(digest(), one, "only when it was written")
        self.write("src/psl-shell/main.c", "other")
        self.assertNotEqual(digest(), one)
        self.write("src/psl-shell/main.c", "src/psl-shell/main.c")
        self.assertEqual(digest(), one)
        self.write("src/new.c")
        self.assertNotEqual(digest(), one)

    def test_differing(self):
        a, b = self.dir / "a", self.dir / "b"
        for t in ("a", "b"):
            self.write(t + "/usr/bin/one", "1", 0o755)
            self.write(t + "/usr/bin/two", "2", 0o755)
            self.write(t + "/etc/three", "3")
        self.assertEqual(D.differing(b, a), [])
        self.assertEqual(D.differing(b, None), ["/etc/three", "/usr/bin/one", "/usr/bin/two"])
        self.write("b/usr/bin/two", "two", 0o755)
        (self.dir / "b/etc/three").chmod(0o600)
        self.write("b/usr/share/four", "4")
        self.assertEqual(D.differing(b, a), ["/etc/three", "/usr/bin/two", "/usr/share/four"])
        self.assertEqual(D.differing(a, b), ["/usr/share/four", "/etc/three", "/usr/bin/two"], "what is gone comes first")


class LogTest(unittest.TestCase):
    def test_lines(self):
        head = "Dec 22 08:45:26.761004 "
        for line, shown in (
                (head + "psl-spaced[812]: view: 1920x1200 pixels", "psl-spaced: view: 1920x1200 pixels"),
                (head + "psl-shell[815]: psl-shell: no icon", "psl-shell: no icon"),
                (head + "systemd[614]: Started psl-shell.service - PSL shell.", None),
                (head + "systemd[614]: psl-desktop.service: Failed to read pids.max for control group /x, ignoring: No data available", None),
                (head + "systemd[614]: psl-shell.service: Main process exited, code=dumped, status=11/SEGV",
                 "systemd: psl-shell.service: Main process exited, code=dumped, status=11/SEGV"),
                (head + "dbus-broker-launch[620]: Ready", None),
                ("==1==ERROR: AddressSanitizer: heap-use-after-free", "==1==ERROR: AddressSanitizer: heap-use-after-free"),
                ("", None)):
            self.assertEqual(D.log_line(line + "\n"), shown, line)


class DesktopTest(Dir):
    """The desktop from its sources into a guest: the build copies a file, the guest does what guest/debug.sh does."""

    def setUp(self):
        super().setUp()
        self.write("repo/desktop/src/psl-shell/main.c", "one")
        self.write("repo/desktop/pkgs/psl-desktop/PKGBUILD", "pkg")
        self.write("work/desktop/src/psl-shell/main.c", "the copy")
        self.share = self.dir / "share"
        (self.share / "results").mkdir(parents=True)
        self.said, self.errors, self.ran, self.builds_ok = [], [], [], True
        self.starts, self.while_building = 0, lambda: None
        env = {k: v for k, v in os.environ.items() if k != "PSL_ARCHIVE_REPO"}
        p = mock.patch.dict(os.environ, dict(env, PSL_ARCHIVE_REPO=str(self.dir / "repo")), clear=True)
        p.start()
        self.addCleanup(p.stop)
        ctl = self.ctl = SimpleNamespace(error=lambda kind, text: self.errors.append(kind), stop=False)
        self.d = D.Desktop(self.dir / "work", self.dir / "out", self.share, ctl, self.said.append, self.run_child)
        self.vm_runs = False
        q = mock.patch.object(D.subprocess, "run", self.run_psl)
        q.start()
        self.addCleanup(q.stop)

    def run_psl(self, argv, **kw):
        what = argv[argv.index("builder") + 1]
        self.ran.append(what)
        if what == "stop":
            self.assertTrue(kw.get("start_new_session"), "a second Ctrl+C must not end it")
            self.assertIn("--if-idle", argv, "somebody else may build in it")
        return subprocess.CompletedProcess(argv, 0, stdout='{"running": %s}' % str(self.vm_runs).lower())

    def run_child(self, argv, ctl, **kw):
        """What launch.py does with a program that takes a while; here: the Builder VM and the build in it."""
        self.ran.append(" ".join(a for a in argv if a in ("start", "sdk-run")))
        if "start" in argv:
            self.vm_runs = self.starts == 0
            return self.starts
        self.while_building()
        if self.builds_ok is not True:
            return self.builds_ok
        mounts = dict((a.split(":")[1], a.split(":")[0]) for a in argv if a.startswith("/") and a.count(":") == 2)
        self.assertEqual(mounts["/pkg"], str(self.dir / "work/desktop/cache/pkg"), "the SDK root has no headers of librime")
        root = Path(mounts["/out"], "root")
        (root / "usr/bin").mkdir(parents=True)
        for name in ("psl-shell", "psl-spaced"):
            (root / "usr/bin" / name).write_text(Path(mounts["/desktop/src"], "psl-shell/main.c").read_text() if name == "psl-shell" else "x")
        return 0

    def guest(self):
        n = (self.share / "desktop").read_text().strip()
        files = (self.share / ("desktop-%s.list" % n)).read_text()
        for f in files.split():
            new, there = self.share / ("desktop-" + n) / f[1:], self.dir / "guest" / f[1:]
            there.parent.mkdir(parents=True, exist_ok=True)
            there.write_bytes(new.read_bytes()) if new.is_file() else there.unlink()
        (self.share / "results" / "update.txt").write_text(n + "\n" + files)
        return files.split()

    def ticks(self, until, timeout=5):
        end = time.monotonic() + timeout
        while not until():
            self.assertLess(time.monotonic(), end, self.said)
            self.d.tick()
            time.sleep(0.02)

    def test_the_checkout_comes_first(self):
        self.assertEqual(self.d.dir, self.dir / "repo" / "desktop")
        with mock.patch.dict(os.environ, PSL_ARCHIVE_REPO=str(self.dir / "nowhere")):
            d = D.Desktop(self.dir / "work", self.dir / "out", self.share, None, self.said.append, self.run_child)
        self.assertEqual(d.dir, self.dir / "work" / "desktop")

    def test_built_once(self):
        self.assertIs(self.d.build(), True)
        self.assertEqual(self.ran, ["status", "start", "sdk-run"])
        self.assertIs(self.d.build(), True)
        self.assertEqual(self.ran, ["status", "start", "sdk-run"], "what is there is what the sources say")
        self.d.close()
        self.assertEqual(self.ran[-1], "stop", "it was started for this session")

    def test_what_it_is_built_with_counts_too(self):
        """build-desktop.sh, the packages of the SDK root and those of the image: another compiler, another desktop."""
        self.write("interactive/build-desktop.sh", "one")
        with mock.patch.object(D, "HERE", self.dir / "interactive"):
            self.assertTrue(self.d.build() and self.d.build())
            self.assertEqual(self.ran.count("sdk-run"), 1)
            self.write("interactive/build-desktop.sh", "two")
            self.d.build()
            self.write("work/devtools/sdk/packages.lock", "gcc 17")
            self.d.build()
            self.write("work/desktop/rootfs/packages.lock", "librime 2")
            self.d.build()
        self.assertEqual(self.ran.count("sdk-run"), 4)

    def test_a_running_vm_is_left_alone(self):
        self.vm_runs = True
        self.assertIs(self.d.build(), True)
        self.d.close()
        self.assertEqual(self.ran, ["status", "sdk-run"])

    def test_stopped_while_the_vm_starts(self):
        self.starts = None                       # Ctrl+C: the child has ended, the machine it has started may run
        self.assertIsNone(self.d.build())
        self.d.close()
        self.d.close()
        self.assertEqual(self.ran, ["status", "start", "stop"], "once")

    def test_stopped_before_the_vm_starts(self):
        self.ctl.stop = True
        self.assertIsNone(self.d.build())
        self.d.close()
        self.assertEqual(self.ran, ["status"])

    def test_the_vm_does_not_start(self):
        self.starts = 1
        self.assertIs(self.d.build(), False)
        self.assertIn("Builder VM", self.d.why)
        self.starts, self.builds_ok = 0, 1
        self.assertIs(self.d.build(), False)
        self.assertIsNone(self.d.why, "this time it is the sources")

    def test_saved_while_it_is_built(self):
        """What is in the build then is not known: the next look builds again, also when the file is as it was."""
        name = "repo/desktop/src/psl-shell/main.c"
        self.while_building = lambda: self.write(name, "two") and None
        self.assertIs(self.d.build(), True)
        self.while_building = lambda: None
        self.d.hand_over()
        self.guest()
        self.assertEqual((self.dir / "guest/usr/bin/psl-shell").read_text(), "two")
        self.write(name, "one")
        self.ticks(lambda: self.d.n == 2)
        self.guest()
        self.assertEqual((self.dir / "guest/usr/bin/psl-shell").read_text(), "one")

    def test_does_not_build(self):
        self.builds_ok = 1
        self.assertIs(self.d.build(), False)
        self.assertFalse(self.d.stamp.exists())
        self.builds_ok = None                    # a stop request came
        self.assertIsNone(self.d.build())

    def test_a_change_gets_into_the_guest(self):
        self.d.build()
        self.d.hand_over()
        self.assertEqual(self.guest(), ["/usr/bin/psl-shell", "/usr/bin/psl-spaced"])
        self.ticks(lambda: self.d.guest_has == 1)
        self.write("repo/desktop/src/psl-shell/main.c", "two!")
        self.ticks(lambda: self.d.n == 2)
        self.assertIn("源码改了（src/psl-shell/main.c），重新构建", self.said)
        self.assertEqual(self.guest(), ["/usr/bin/psl-shell"], "only what is different")
        self.assertEqual((self.share / "desktop-2/usr/bin/psl-shell").read_text(), "two!")
        self.ticks(lambda: self.d.guest_has == 2)
        self.assertTrue(any(s.startswith("客体换上了：/usr/bin/psl-shell") for s in self.said), self.said)
        self.assertFalse((self.share / "desktop-1").exists())
        # one that does not build is said, and nothing is exchanged; put right, it is
        self.builds_ok = 1
        self.write("repo/desktop/src/psl-shell/main.c", "a mistake")
        self.ticks(lambda: self.errors)
        self.assertEqual((self.errors, self.d.n), (["desktop-build"], 2))
        self.builds_ok = True
        self.write("repo/desktop/src/psl-shell/main.c", "three")
        self.ticks(lambda: self.d.n == 3)
        self.assertEqual(self.guest(), ["/usr/bin/psl-shell"])

    def test_one_change_after_the_other(self):
        """While the guest has not told about the last one nothing is built, then once for all of it."""
        self.d.build()
        self.d.hand_over()
        self.write("repo/desktop/src/a.c", "1")
        self.write("repo/desktop/src/b.c", "2")
        end = time.monotonic() + 0.8
        while time.monotonic() < end:
            self.d.tick()
            time.sleep(0.02)
        self.assertEqual(self.d.n, 1)
        self.guest()
        self.ticks(lambda: self.d.n == 2)
        self.assertEqual(self.ran.count("sdk-run"), 2)

    def test_a_late_answer_counts(self):
        """The guest hangs for longer than ANSWER_S: it is said once, what is built meanwhile is handed over, and nothing the
        guest may have taken without a word is left as it is."""
        self.d.build()
        self.d.hand_over()
        self.guest()
        self.ticks(lambda: self.d.guest_has == 1)
        name = "repo/desktop/src/psl-shell/main.c"
        with mock.patch.object(D, "ANSWER_S", 0.2):
            self.write(name, "two")
            self.ticks(lambda: self.d.n == 2)
            self.ticks(lambda: self.d.late)
            end = time.monotonic() + 0.4
            while time.monotonic() < end:
                self.d.tick()
            self.assertEqual(sum("没有换上" in s for s in self.said), 1, self.said)
            self.write(name, "one")              # taken back: the same as what it has told about, not as what it may have
            self.while_building = lambda: self.guest() and None
            self.ticks(lambda: self.d.n == 3)
        self.assertEqual((self.dir / "guest/usr/bin/psl-shell").read_text(), "two")
        self.assertEqual(self.guest(), ["/usr/bin/psl-shell"])
        self.assertEqual((self.dir / "guest/usr/bin/psl-shell").read_text(), "one")
        self.ticks(lambda: self.d.guest_has == 3 and self.d.waits is None)
        # and without any answer in between
        with mock.patch.object(D, "ANSWER_S", 0.2):
            self.write(name, "two")
            self.ticks(lambda: self.d.n == 4)
            self.ticks(lambda: self.d.late)
            self.write(name, "one")
            self.ticks(lambda: self.d.n == 5)
        self.assertEqual((self.share / "desktop-5.list").read_text(), "/usr/bin/psl-shell\n", "version 4 may be there")

    def test_what_is_gone(self):
        self.d.build()
        self.d.hand_over()
        self.guest()
        self.ticks(lambda: self.d.guest_has == 1)
        (self.d.built / "root/usr/bin/psl-spaced").unlink()
        self.d.hand_over()
        self.assertEqual(self.guest(), ["/usr/bin/psl-spaced"])
        self.assertFalse((self.dir / "guest/usr/bin/psl-spaced").exists())
        self.ticks(lambda: self.d.guest_has == 2)
        self.assertTrue(self.said[-1].startswith("客体去掉了：/usr/bin/psl-spaced（"), self.said)

    def test_before_the_guest_is_ready(self):
        """The log is shown from the start. A change is built once the guest has taken the first files: what does not come
        up may be put right by it."""
        self.d.build()
        self.d.hand_over()
        (self.share / "results" / "log.txt").write_text("Dec 22 08:45:26.761004 psl-shell[8]: no\n")
        self.write("repo/desktop/src/psl-shell/main.c", "two")
        with mock.patch.object(D, "ANSWER_S", 0):
            end = time.monotonic() + 0.6
            while time.monotonic() < end:
                self.d.early()
                time.sleep(0.02)
        self.assertEqual((self.said[1:], self.d.n), (["psl-shell: no"], 1), "a guest that is still starting is not late")
        self.guest()
        end = time.monotonic() + 5
        while self.d.n == 1:
            self.assertLess(time.monotonic(), end)
            self.d.early()
            time.sleep(0.02)

    def test_the_log(self):
        log = self.share / "results" / "log.txt"
        log.write_text("Dec 22 08:45:26.761004 psl-shell[8]: one\nDec 22 08:45:26.761004 psl-sh")
        self.d.show_log()
        self.assertEqual(self.said, ["psl-shell: one"])
        with open(log, "a") as f:
            f.write("ell[8]: two\nDec 22 08:45:26.761004 systemd[1]: Started x.\n")
        self.d.show_log()
        self.assertEqual(self.said, ["psl-shell: one", "psl-shell: two"])


class EndTest(Dir):
    """What is left behind, and what is said, when it does not go as it should."""

    def test_an_interrupted_smoke_has_not_passed(self):
        def start(display):
            raise KeyboardInterrupt
        done = []
        s = SimpleNamespace(out=self.dir, share=self.dir, args=SimpleNamespace(size="1920x1200", smp=4, mem=3072), start=start,
                            stop=lambda: done.append("qemu"),
                            desktop=SimpleNamespace(log=lambda text: done.append(text), close=lambda: done.append("vm")))
        with self.assertRaises(KeyboardInterrupt):
            D.smoke(s, None, 10)
        report = json.loads((self.dir / "smoke-debug/report.json").read_text())
        self.assertIs(report["pass"], False)
        self.assertIn("qemu", done)
        self.assertIn("vm", done)
        self.assertTrue(done[-1].startswith("结果：FAIL"), done)

    def test_sources_that_do_not_build_leave_nothing(self):
        gone = []
        s = SimpleNamespace(debug=True, desktop=None, share=self.dir, stage_share=lambda: None, stop=lambda: gone.append(1))
        with mock.patch.object(L, "Session", return_value=s), mock.patch.object(L, "desktop_of", side_effect=SystemExit(1)):
            with self.assertRaises(SystemExit):
                L.start_session(SimpleNamespace(size="1920x1200"), self.dir, L.Control())
        self.assertEqual(gone, [1])

    def test_stopped_just_after_the_build(self):
        done, ctl = [], L.Control()
        s = SimpleNamespace(debug=True, desktop=None, share=self.dir, stage_share=lambda: None, stop=lambda: done.append("folder"))

        def desktop_of(s, ctl):
            ctl.request_stop("signal")
            return SimpleNamespace(close=lambda: done.append("vm"))
        with mock.patch.object(L, "Session", return_value=s), mock.patch.object(L, "desktop_of", desktop_of), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(L.start_session(SimpleNamespace(size="1920x1200"), self.dir, ctl), 0)
        self.assertEqual(done, ["folder", "vm"])

    def test_the_other_self_tests_too(self):
        """Ctrl+C while the guest boots is no PASS; guest programs that cannot be built leave no folder."""
        did = []
        s = SimpleNamespace(out=self.dir, work=self.dir, share=self.dir, full=False, stage_share=lambda bindir: None,
                            start=lambda display: None, stop=lambda: did.append("stop"), status=lambda: {},
                            watch=mock.Mock(side_effect=KeyboardInterrupt))
        args = SimpleNamespace(mode="fast", display=None, size="1280x720", smp=6, mem=6144, ready_timeout=1, desktop="classic")
        with mock.patch.object(L, "find_work", return_value=self.dir), mock.patch.object(L, "Session", return_value=s), \
                contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(L, "prepare", return_value=None), self.assertRaises(KeyboardInterrupt):
                L.cmd_smoke(args)
            self.assertIs(json.loads((self.dir / "smoke/report.json").read_text())["pass"], False)
            did.clear()
            with mock.patch.object(L, "prepare", side_effect=SystemExit(1)), self.assertRaises(SystemExit):
                L.cmd_smoke(args)
        self.assertEqual(did, ["stop"])

    def test_cannot_be_handed_over(self):
        """A full disk just after the build: the Builder VM that was started for it goes off all the same."""
        done = []

        class Built:
            def __init__(self, *args):
                pass

            def build(self):
                return True

            def hand_over(self):
                raise OSError("no room")

            def close(self):
                done.append("vm")
        with mock.patch.object(D, "Desktop", Built), mock.patch.dict(sys.modules, debugmode=D):
            with self.assertRaises(OSError):
                L.desktop_of(SimpleNamespace(work=self.dir, out=self.dir, share=self.dir))
        self.assertEqual(done, ["vm"])

    def test_nothing_is_started_after_the_stop(self):
        """Ctrl+C has gone to the processes there were: one that is started afterwards would not know of it."""
        ctl = L.Control()
        ctl.request_stop("signal")
        with mock.patch.object(L.subprocess, "Popen", side_effect=AssertionError("started")):
            self.assertIsNone(L.run_child(["sleep", "30"], ctl))

    def test_a_closed_terminal_is_a_stop(self):
        code = ("import importlib.util, os, signal, sys, time\n"
                "from pathlib import Path\n"
                "s = importlib.util.spec_from_file_location('launch', sys.argv[1]); L = importlib.util.module_from_spec(s)\n"
                "s.loader.exec_module(L)\n"
                "def run(args, work, ctl):\n"
                "    print('up', flush=True)\n"
                "    while not ctl.stop: time.sleep(0.01)\n"
                "    print('nobody reads it', flush=True)\n"
                "    Path(sys.argv[2]).write_text(ctl.reason)\n"
                "L.start_session, L.find_work = run, lambda: None\n"
                "L.cmd_start(None)\n")
        for nohup in (False, True):
            out = self.dir / ("end-%s" % nohup)
            p = subprocess.Popen([sys.executable, "-c", code, str(HERE / "launch.py"), str(out)], stdout=subprocess.PIPE,
                                 preexec_fn=(lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN)) if nohup else None)
            self.addCleanup(p.kill)
            self.assertEqual(p.stdout.readline(), b"up\n")
            p.stdout.close()                     # the terminal is gone
            p.send_signal(signal.SIGHUP)
            if nohup:
                time.sleep(0.3)
                self.assertIsNone(p.poll(), "nohup means nohup")
                p.kill()
                p.wait()
            else:
                self.assertEqual(p.wait(10), 0)
                self.assertEqual(out.read_text(), "signal")


class GuestScriptTest(unittest.TestCase):
    """What guest/debug.sh and this side have agreed on."""

    def test_names(self):
        sh = (HERE / "guest" / "debug.sh").read_text()
        py = (HERE / "debugmode.py").read_text()
        for name in ("update.txt", "log.txt", "desktop-", ".list"):
            self.assertIn(name, sh)
            self.assertIn(name, py)
        run = (HERE / "guest" / "run.sh").read_text()
        self.assertIn(L.SCENARIO["debug"], run)

    def function(self, name):
        sh = (HERE / "guest" / "debug.sh").read_text()
        start = sh.index(name + "() {")
        return sh[start:sh.index("\n}\n", start) + 3]

    def test_who_starts_again(self):
        """After an exchange: what has read the files that are different, and nothing else."""
        everything = ["daemon-reload", "screen", "restart --no-block psl-desktop.target"]
        spaced, shell = "restart --no-block psl-desktop.service", "restart --no-block psl-shell.service"
        for files, want in (
                (["/usr/bin/psl-spaced"], [spaced]),
                (["/usr/bin/psl-shell"], [shell]),
                (["/usr/share/psl/shell/icons/home.svg", "/etc/psl/desktop/shell.conf"], [shell]),
                (["/usr/bin/psl-shell", "/usr/bin/psl-spaced"], [spaced, shell]),
                (["/usr/lib/psl-desktop/psl-desktop-session"], everything),
                (["/usr/lib/systemd/user/psl-shell.service"], everything),
                (["/etc/psl/compositor/sway.d/60-psl-shell.conf"], everything),
                (["/etc/psl/desktop/desktop.env", "/usr/bin/psl-shell"], everything),
                # started anew every time they are used
                (["/usr/bin/psl-spacectl", "/usr/bin/psl-desktopctl", "/usr/lib/psl-desktop/displays.sh"], []),
                ([], [])):
            got = subprocess.run(["bash", "-c", 'uctl() { echo "$*"; }; screen() { echo screen; }\n%s\nrestart_users'
                                  % self.function("restart_users")],
                                 input="".join(f + "\n" for f in files), stdout=subprocess.PIPE, universal_newlines=True, check=True)
            self.assertEqual(got.stdout.splitlines(), want, files)


if __name__ == "__main__":
    unittest.main()
