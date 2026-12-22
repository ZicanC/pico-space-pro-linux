"""Unit tests for what the launcher of the interactive simulator (interactive/launch.py) does about the two kinds of
desktop: start --shell and --classic, what the guest is told, how a session is recorded, replayed and shut down.

No QEMU is started. The rest of the launcher is tested in devtools/tests/unit/test_launch_gui.py.
Run from simulator/: python3 -m unittest discover -s tests
"""
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

LAUNCH = Path(__file__).resolve().parent.parent / "interactive" / "launch.py"
spec = importlib.util.spec_from_file_location("interactive_launch", str(LAUNCH))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

# psl-spacectl list with the shell: one application, and the panels of the shell
WINDOWS = """OK
window id=foot anchor=room pinned=0 pos=0.000000,1.558926,-1.148934 width=1.921625 pixels=1280x800 output=HEADLESS-1
panel id=dock kind=dock pixels=420x148 commits=7 uploads=7
panel id=bar:foot kind=bar pixels=300x104 commits=43 uploads=40
"""


class Stop(Exception):
    pass


class FakeQmp:
    sent = []

    def __init__(self, path, timeout=30.0):
        pass

    def cmd(self, name, **args):
        self.sent.append(name)

    def close(self):
        pass


class LauncherTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)

    def session(self, full=False, **options):
        """A session without a QEMU, with the files of a build tree that these tests need."""
        s = L.Session.__new__(L.Session)
        a = dict(cmd="start", mode="full" if full else "fast", size="1280x720", smp=4, mem=3072, link="bypass",
                 accel="hvf", no_tap=False, frame_hash=False, frame_dump=0)
        s.args = SimpleNamespace(**dict(a, **options))
        s.full, s.work, s.out, s.tmp = full, self.dir, self.dir / "out", self.dir / "tmp"
        s.share, s.serial, s.qmp_path = s.out / "share", s.out / "serial.log", s.tmp / "qmp.sock"
        s.art = {"kernel": "Image", "initrd": "initrd", "rootfs": "rootfs"}
        s.kernel, s.initrd, s.qemu, s.state = "Image", "initrd", "qemu", s.out / "full"
        s.rel, s.moddir, s.export = "6.12", self.dir / "modules", self.dir
        s.be = {"qemu_args": ["-device", "vivian-ep,slam-rate-hz=500", "-device", "virtio-gpu-pci,xres=3552,yres=3840"],
                "monado_env": {"PICO_SWAN_SOURCE": "device"}}
        s.fc = {"display_tool": "psl-vst-ap", "display_on": ["72", "--bypass"]}
        for d in (s.share / "results", s.share / "cmd", s.moddir, self.dir / "bin"):
            d.mkdir(parents=True, exist_ok=True)
        for f in ("modules-b8.list", "psl-vst-ap"):
            (self.dir / f).write_text("")
        return s

    def desktop(self, *argv):
        """What launch.py start decides for these options."""
        got = []
        with mock.patch.object(sys, "argv", ["launch.py", "start", *argv]), \
                mock.patch.object(L, "find_work"), mock.patch.object(L, "take_lock"), \
                mock.patch.object(L, "cmd_start", lambda args: got.append(args.desktop)), \
                contextlib.redirect_stderr(io.StringIO()):
            L.main()
        return got[0]

    def test_options(self):
        self.assertIn(L.DESKTOP, ("shell", "classic"))
        self.assertEqual(self.desktop(), L.DESKTOP)
        self.assertEqual(self.desktop("--shell", "--mode", "full"), "shell")
        self.assertEqual(self.desktop("--classic"), "classic")
        with self.assertRaises(SystemExit):
            self.desktop("--shell", "--classic")

    def test_only_the_shell_changes_the_kernel_command_line(self):
        def append(full, **options):
            with mock.patch.object(L, "free_udp_port", return_value=1):
                argv = self.session(full, **options).qemu_argv("none")
            i = argv.index("-append") + 1
            return argv[i].split(), argv[:i] + argv[i + 1:]
        for full in (False, True):
            with self.subTest(full=full):
                classic, rest = append(full, desktop="classic")
                shell, rest_shell = append(full, desktop="shell")
                self.assertEqual(rest_shell, rest)
                self.assertNotIn("psl.simshell", classic)
                self.assertEqual([x for x in shell if x != "psl.simshell"], classic)
                self.assertEqual(shell.count("psl.simshell"), 1)
                for cmd in ("smoke", "profile"):            # they have neither option
                    self.assertNotIn("psl.simshell", append(full, cmd=cmd)[0])

    def test_full_mode_opens_the_queue_of_the_buttons(self):
        def env(**options):
            s = self.session(True, **options)
            s.stage_share(self.dir / "bin")
            return dict(l.split("=", 1) for l in (s.share / "full" / "monado.env").read_text().splitlines())
        e = env()
        self.assertEqual([e["PICO_SWAN_" + k] for k in ("SOURCE", "HOST_CLOCK", "TIMESYNC")], ["sim", "qtimer", "on"])
        self.assertNotIn("LD_PRELOAD", e)
        self.assertEqual(env(cmd="profile", env=["PICO_SWAN_SOURCE=device"])["PICO_SWAN_SOURCE"], "device")

    def test_recording_names_what_the_guest_started(self):
        s = self.session(desktop="shell")
        res = s.share / "results"
        (res / "record.txt").write_text("# psl-simdrive record 1 start_ns=1 mode=view\n")
        for text, desktop in ((None, "classic"), ("classic\n", "classic"), ("shell\n", "shell")):
            if text:
                (res / "desktop.txt").write_text(text)
            self.assertEqual(json.loads((s.save_recording() / "meta.json").read_text())["desktop"], desktop)

    def test_replay_starts_the_same_desktop(self):
        (self.dir / "record.txt").write_text("2000000000 k 1 30 1\n")
        (self.dir / "ready.txt").write_text("1.0\n")
        for meta, desktop in (({}, "classic"), ({"desktop": "classic"}, "classic"), ({"desktop": "shell"}, "shell")):
            (self.dir / "meta.json").write_text(json.dumps(meta))
            args = SimpleNamespace(cmd="replay", dir=str(self.dir), size="1280x720")
            with mock.patch.object(L, "find_work", return_value=self.dir), \
                    mock.patch.object(L, "Session", side_effect=Stop), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(Stop):
                L.cmd_replay(args)
            self.assertEqual(args.desktop, desktop)

    def test_power_off(self):
        # the shell takes the power button for itself: there the guest is asked as well
        for desktop in ("classic", "shell"):
            s = self.session()
            (s.share / "results" / "desktop.txt").write_text(desktop + "\n")
            FakeQmp.sent = []
            with mock.patch.object(L, "Qmp", FakeQmp):
                s.power_off()
            self.assertEqual(FakeQmp.sent, ["system_powerdown"])
            scripts = {f.name: f.read_text() for f in (s.share / "cmd").iterdir()}
            self.assertEqual(scripts, {"poweroff.sh": "systemctl poweroff\n"} if desktop == "shell" else {})

    def test_panels_are_not_windows(self):
        f = self.dir / "windows.txt"
        f.write_text(WINDOWS)
        self.assertEqual(list(L.parse_windows(f)), ["foot"])
        self.assertEqual([w["id"] for w in L.live_windows(f)], ["foot"])
        self.assertEqual(L.parse_windows(self.dir / "missing.txt"), {})


if __name__ == "__main__":
    unittest.main()
