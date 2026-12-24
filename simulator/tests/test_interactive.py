"""Unit tests for what the launcher of the interactive simulator (interactive/launch.py) does about the two kinds of
desktop: start --shell and --classic, the first use (--setup), what the guest is told, how a session is recorded, replayed
and shut down; and for the keys of the input bridge (interactive/psl-simdrive.c).

No QEMU is started. The rest of the launcher is tested in devtools/tests/unit/test_launch_gui.py.
Run from simulator/: python3 -m unittest discover -s tests
"""
import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent.parent / "interactive"
spec = importlib.util.spec_from_file_location("interactive_launch", str(HERE / "launch.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
sys.path.insert(0, str(HERE))           # launch.py imports what stands beside it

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

    def test_only_a_wish_begins_with_the_first_use(self):
        """psl.simsetup on the kernel command line, in both modes; smoke and profile have no such option."""
        def append(full, **options):
            with mock.patch.object(L, "free_udp_port", return_value=1):
                argv = self.session(full, desktop="shell", **options).qemu_argv("none")
            return argv[argv.index("-append") + 1].split()
        for full in (False, True):
            with self.subTest(full=full):
                without = append(full, setup=False)
                self.assertNotIn("psl.simsetup", without)
                self.assertEqual(append(full), without)
                self.assertEqual(sorted(append(full, setup=True)), sorted(without + ["psl.simsetup"]))

    def test_what_is_said_when_it_is_ready(self):
        """How to get through the first use, which is not the same in every mode; and nothing of it otherwise."""
        def said(full=False, debug=False, desktop="shell", **options):
            s = self.session(full, desktop=desktop, **options)
            s.debug, s.desktop = debug, SimpleNamespace(dir="/x/desktop")
            (s.share / "results" / "desktop.txt").write_text(desktop + "\n")
            return L.how_to(s)
        for mode in ({}, {"full": True}, {"debug": True}):
            with self.subTest(**mode):
                plain, setup = said(**mode), said(setup=True, **mode)
                self.assertEqual(setup[:-1], plain)
                self.assertIn("首次设置：", setup[-1])
                self.assertNotIn("首次设置", "".join(plain))
        with mock.patch.object(L.Session, "has_shell", return_value=False):      # an image without psl-shell falls back
            self.assertNotIn("首次设置", "".join(said(setup=True)))
        self.assertIn("没有眼睛", said(full=True, setup=True)[-1])
        self.assertIn("停半秒", said(setup=True)[-1])
        self.assertIn("停半秒", said(debug=True, setup=True)[-1])
        self.assertIn("⌃⌥回车", said(debug=True, setup=True)[-1])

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
        self.assertIs(json.loads((s.save_recording() / "meta.json").read_text())["setup"], False)
        s = self.session(desktop="shell", setup=True)
        (s.share / "results" / "record.txt").write_text("# psl-simdrive record 1 start_ns=1 mode=view\n")
        self.assertIs(json.loads((s.save_recording() / "meta.json").read_text())["setup"], True)

    def test_replay_starts_the_same_desktop(self):
        (self.dir / "record.txt").write_text("2000000000 k 1 30 1\n")
        (self.dir / "ready.txt").write_text("1.0\n")
        for meta, desktop, setup in (({}, "classic", False), ({"desktop": "classic"}, "classic", False),
                                     ({"desktop": "shell"}, "shell", False), ({"desktop": "shell", "setup": True}, "shell", True)):
            (self.dir / "meta.json").write_text(json.dumps(meta))
            args = SimpleNamespace(cmd="replay", dir=str(self.dir), size="1280x720")
            with mock.patch.object(L, "find_work", return_value=self.dir), \
                    mock.patch.object(L, "Session", side_effect=Stop), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(Stop):
                L.cmd_replay(args)
            self.assertEqual((args.desktop, args.setup), (desktop, setup))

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


class BridgeKeysTest(unittest.TestCase):
    """The keys of psl-simdrive.c in view mode."""
    WALKING = "LEFTSHIFT RIGHTSHIFT W A S D E Q R F1 F2".split()
    LABELS = {"MINUS": "-", "EQUAL": "=", "LEFTBRACE": "[", "RIGHTBRACE": "]", "LEFT": "←", "RIGHT": "→"}

    def setUp(self):
        src = (HERE / "psl-simdrive.c").read_text()
        table = re.compile(r"static const struct \{[^}]*\} (\w+)\[\] = \{\n(.*?)\n\};", re.S)
        self.tables = {name: dict((k, " ".join(re.findall(r'"([^"]*)"', rest))) for k, rest in re.findall(r"\{ KEY_(\w+), ([^}]*)\}", rows))
                       for name, rows in table.findall(src)}
        start = src.index("static void headset_key(")
        self.used = re.findall(r"KEY_(\w+)", src[start:src.index("\n}\n", start)].replace("HEADSET_KEY_COUNT", ""))

    def test_what_they_send(self):
        """The words of psl-spacectl (05-shell.md 8.4, 8.5)."""
        self.assertEqual(self.tables, {
            "HEADSET_KEYS": {"H": "key crown", "J": "key function", "MINUS": "key volume_down", "EQUAL": "key volume_up"},
            "SHORTCUTS": {"X": "shell lock", "LEFT": "shell space previous", "RIGHT": "shell space next"}})

    def test_each_key_has_one_meaning_and_the_readme_names_it(self):
        keys = [k for t in self.tables.values() for k in t] + sorted(set(k for k in self.used if k != "S"))
        self.assertEqual(sorted(set(keys)), sorted(keys))
        self.assertEqual(set(keys) & set(self.WALKING), set())
        readme = (HERE / "README.md").read_text()
        part = readme[readme.index("\n| W / S / A / D |"):]
        rows = part[:part.index("\n\n")].strip().splitlines()
        named = [k.strip() for r in rows for k in r.split("|")[1].split(" / ")]
        self.assertEqual(sorted(k for k in named if k not in ("W", "S", "A", "D", "E", "Q", "R", "按住 Shift")),
                         sorted(self.LABELS.get(k, k) for k in keys))


if __name__ == "__main__":
    unittest.main()
