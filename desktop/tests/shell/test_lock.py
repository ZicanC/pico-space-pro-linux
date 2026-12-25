# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the lock, the PIN and the pad on which it is typed. fakespaced.py stands in for psl-spaced, fakesway.py for sway,
the FakeCompositor of test_keyboard.py for the compositor with a real keyboard. What the pad says is compared with the pictures
that psl-shell --shots draws of the same states.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_lock.py [-v] [name of a test]

PSL_SHELL_PICTURES=DIR: when the pad does not say what it should, that is where a picture of it goes.
Contract: desktop/docs/05-shell.md 6.8, 6.9, 9.3, 9.12, 10.1. The whole desktop, locked: test_locked.py.
"""
import contextlib, ctypes, glob, os, re, shutil, signal, stat, struct, subprocess, sys, tempfile, time, unittest, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_keyboard
from fakespaced import Shell, encode
from fakesway import FakeSway
from test_bars import WPCTL
from test_panels import Bus
from test_spaces import Naming

EXE = os.environ.get("PSL_SHELL") or shutil.which("psl-shell") or "/usr/lib/psl-desktop/psl-shell"
# Whoever runs the tests as root may do everything with every file. psl-shell may not then: it is an ordinary program.
START = [EXE] if os.getuid() else ["setpriv", "--bounding-set=-dac_override,-dac_read_search", EXE]
PICTURES = os.environ.get("PSL_SHELL_PICTURES")
PIN, OTHER = "7391", "7392"
SHAKE = 0.4  # s
ROW = 1, 2, 4, 10, 30, 60  # the waits, as parts of the first one
W, SCALE = 420, 2
DIGIT_KEYS = {"key:%d" % i for i in range(10)}
SHOTS = tempfile.mkdtemp(prefix="test-lock-shots-")

CRYPT = ctypes.CDLL("libcrypt.so.2")
CRYPT.crypt_gensalt.restype = CRYPT.crypt.restype = ctypes.c_char_p


def setUpModule():
    subprocess.run([EXE, "--shots", SHOTS, "lock"], check=True, stdout=subprocess.DEVNULL, env=dict(os.environ, PSL_SHELL_LANGUAGE="en"))


def tearDownModule():
    shutil.rmtree(SHOTS)


def hashed(digits, cost=1):
    """cost: 1 is quick, 5 what psl-shell uses, every further one takes twice as long"""
    return CRYPT.crypt(digits.encode(), CRYPT.crypt_gensalt(b"$y$", ctypes.c_ulong(cost), None, 0)).decode()


def right(digits, hash):
    return CRYPT.crypt(digits.encode(), hash.encode()).decode() == hash


LIGHT = bytes(int(v > 128) for v in range(256))


def light_in_png(path, y0, y1):
    """Which pixels of these rows are light: those of the letters. For what cairo writes: 8 bits, red green blue alpha"""
    with open(path, "rb") as f:
        data = f.read()
    at, idat = 8, b""
    while at < len(data):
        n, kind = struct.unpack(">I4s", data[at:at + 8])
        if kind == b"IHDR":
            w, _, bits, colour = struct.unpack(">IIBB", data[at + 8:at + 18])
        elif kind == b"IDAT":
            idat += data[at + 8:at + 8 + n]
        at += 12 + n
    assert (bits, colour) == (8, 6), (bits, colour)
    raw, out, last = zlib.decompress(idat), b"", bytes(w)
    for y in range(y1):  # only the green ones: each of the four is packed by itself
        kind, line = raw[y * (4 * w + 1)], bytearray(raw[y * (4 * w + 1) + 2:(y + 1) * (4 * w + 1)][::4])
        for x in range(w):
            a, b, c = line[x - 1] if x else 0, last[x], last[x - 1] if x else 0
            paeth = min((abs(b - c), 0, a), (abs(a - c), 1, b), (abs(a + b - 2 * c), 2, c))[2]
            line[x] = (line[x] + (0, a, b, (a + b) // 2, paeth)[kind]) & 255
        last = bytes(line)
        out += last if y >= y0 else b""
    return out.translate(LIGHT)


class Pad:
    """What the tests do with the pad: for a Shell in self.s"""
    known = {}  # the letters in the pictures

    @property
    def conf(self):
        return os.path.join(self.s.env["XDG_CONFIG_HOME"], "psl-desktop")

    def write_pin(self, digits, cost=1, text=None):
        os.makedirs(self.conf, exist_ok=True)
        with open(self.conf + "/pin", "w") as f:
            f.write("hash=%s\n" % hashed(digits, cost) if text is None else text)

    def write_tries(self, n):
        with open(self.conf + "/pin-tries", "w") as f:
            f.write("tries=%04d\n" % n)

    def tries(self):
        with open(self.conf + "/pin-tries") as f:
            return int(f.readline().partition("=")[2])

    def hash(self):
        with open(self.conf + "/pin") as f:
            return f.read().partition("=")[2].strip()

    def lock(self):
        self.s.cmd("lock")
        self.s.wait_shown("pin")

    @property
    def locked(self):
        return self.s.mode == "shut" and self.s.shown("pin")

    def opened(self):
        self.s.wait(lambda: self.s.mode == "open" and not self.s.shown("pin"), text="it is open")

    def click(self, *names):
        for name in names:
            self.s.click("pin", name)

    def type(self, digits):
        self.ready()
        self.click(*("key:" + d for d in digits))

    def light(self, x, y):
        w, _, px = self.s.pixels("pin")
        return px[(int(y * SCALE) * w + int(x * SCALE)) * 4 + 1]

    @property
    def dots(self):
        return sum(self.light(150 + 40 * i, 132) > 128 for i in range(4))

    @property
    def grey(self):
        """The digits: they do not count now"""
        w, _, px = self.s.pixels("pin")
        return max(max(px[(y * w + 170 * SCALE) * 4 + 1:(y * w + 250 * SCALE) * 4:4]) for y in range(264 * SCALE, 304 * SCALE)) < 200

    def ready(self, timeout=10):
        self.s.wait(lambda: self.s.shown("pin") and not self.grey, timeout, "a digit counts")

    def says(self, name, small=True):
        """The words of the pad are those in the picture of this name. small: also the small ones below the title"""
        y1 = (100 if small else 60) * SCALE
        if (name, y1) not in self.known:
            self.known[name, y1] = light_in_png("%s/pin%s.png" % (SHOTS, name and "-" + name), 28 * SCALE, y1)
        want, now = self.known[name, y1], self.s.pixels("pin")[2][28 * SCALE * W * SCALE * 4 + 1:y1 * W * SCALE * 4:4].translate(LIGHT)
        differs = bin(int.from_bytes(want, "big") ^ int.from_bytes(now, "big")).count("1")
        return differs < 80  # some edges come out a little lighter; other words differ in thousands

    def wait_says(self, name, small=True):
        try:
            self.s.wait(lambda: self.s.shown("pin") and self.says(name, small), text="the pad says what is in pin-%s.png" % name)
        except AssertionError:
            if PICTURES and self.s.shown("pin"):
                self.s.png("pin", "%s/%s-not-%s.png" % (PICTURES, self.id(), name))
            raise

    def modes(self):
        return [m["name"] for m in self.s.sent("mode")]

    def in_view(self):
        return [p.id for p in self.s.panels.values() if p.shown and p.kind != "cursor"]


class Case(unittest.TestCase, Pad):
    pin = PIN    # None: there is none
    first = 30   # s, the first wait
    env = {}
    has_bus = has_sway = False
    window = True

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="test-lock-")
        for name, text in ("psl-spacectl", "#!/bin/sh\nexit 1\n"), ("psl-desktopctl", "#!/bin/sh\n"):
            with open(os.path.join(self.dir, name), "w") as f:
                f.write(text)
            os.chmod(f.name, 0o755)
        env = {
            "PATH": self.dir + ":" + os.environ["PATH"],
            "PSL_SHELL_SYSROOT": self.dir,
            "PSL_SHELL_CONF": "/nonexistent",
            "PSL_SHELL_PIN_WAIT": str(self.first),
            "PSL_DESKTOP_LAUNCHER": "/nonexistent",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + self.dir + "/bus",
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent",
            "XDG_DATA_HOME": self.dir,
            "XDG_DATA_DIRS": self.dir,
            "LC_ALL": "C.UTF-8",
        }
        self.bus = Bus(self.dir + "/bus") if self.has_bus else None
        self.sway = FakeSway(self.dir + "/sway") if self.has_sway else None
        if self.sway:
            env["SWAYSOCK"] = self.dir + "/sway"
        self.given = dict(env, **self.env)
        self.s = Shell(START[0], args=START[1:], env=self.given, scale=SCALE, start=False)
        self.s.mode = "open"
        if self.window:
            self.s.windows["app"] = dict(id="app", output="HEADLESS-2", w=1280, h=800, visible=1, min=0, locked=0, only=0, focus=1)
        if self.pin:
            self.write_pin(self.pin)
        self.begin()

    def begin(self):
        self.s.start()
        self.s.wait_shown("dock")

    def tearDown(self):
        rc, err = self.s.stop()
        for helper in self.bus, self.sway:
            if helper:
                helper.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
        self.assertEqual(rc, 0, err)
        for trouble in "Sanitizer", "runtime error", "too many":
            self.assertNotIn(trouble, err)
        self.assertNotIn(PIN, err)

    def spaced_again(self):
        """psl-spaced ends, and is started again"""
        self.s.log.clear()
        self.s.again()
        self.s.wait(lambda: self.s.sent("hello"), text="psl-shell finds the new one")

    def again(self, how=signal.SIGKILL):
        """psl-shell ends, and is started again"""
        self.s.proc.send_signal(how)
        self.s.proc.wait(10)
        self.s.errors.close()
        self.s.sock.close()
        self.s.panels.clear()
        self.s.told = {}
        self.s.log.clear()
        self.s.start()


class Begin(Case):
    """The table in 10.1: what psl-shell says before its first panel."""

    def begin(self):
        pass

    def said(self, mode, pin, setup, space=0):
        s = self.s
        shutil.rmtree(self.conf, ignore_errors=True)
        os.makedirs(self.conf)
        if pin:
            self.write_pin(PIN)
        with open(self.conf + "/shell.conf", "w") as f:
            f.write("setup=%d\nlock_after=7\n" % setup)
        s.mode, s.space = mode, space
        if s.proc:
            self.again()
        else:
            s.start()
        s.wait(lambda: s.sent("panel"), text="the first panel")
        before = s.log[:[v for v, _ in s.log].index("panel")]
        if s.mode == "shut":
            s.wait_shown("pin")
            s.pump(0.2)
            self.assertEqual(self.in_view(), ["pin"])
        return [v if v != "mode" and v != "space" else (v, m.get("name") or m["id"]) for v, m in before], dict(before)["set"]["lock_after"]

    def test_table(self):
        for mode, pin, setup, says in (("none", 1, 0, "shut"), ("none", 1, 1, "shut"), ("none", 0, 0, "open"),
                                       ("shut", 1, 0, None), ("shut", 1, 1, None), ("shut", 0, 0, "open"), ("setup", 0, 0, "open"),
                                       ("open", 0, 0, None), ("open", 1, 0, None), ("open", 1, 1, None)):
            with self.subTest(mode=mode, pin=pin, setup=setup):
                got, after = self.said(mode, pin, setup)
                self.assertEqual(got, ["hello"] + ([("mode", says)] if says else []) + [("space", "1"), "set", "immersion"])
                self.assertEqual(after, "7" if pin else "-1", "without a PIN nothing locks itself")
        for mode in "none", "shut":
            self.assertEqual(self.said(mode, 0, 1)[0][:2], ["hello", ("mode", "setup")])
        self.assertNotIn("space", [m[0] for m in self.said("open", 1, 0, space=2)[0]], "psl-spaced knows the one in view")

    def test_first_use(self):
        """It has not been finished: when the lock opens, it is what comes, and not the desktop."""
        for way in "the digits", "a computer":
            with self.subTest(way):
                self.said("none", 1, 1)
                self.s.action("home")
                if way == "the digits":
                    self.type(PIN)
                else:
                    os.unlink(self.conf + "/pin")
                    self.s.cmd("pin removed")
                self.s.wait(lambda: self.modes()[1:] and not self.s.shown("pin"), text="the pad goes")
                self.assertEqual(self.modes()[:2], ["shut", "setup"])


class NothingOpen(Case):
    """10.1: where nothing is open the library comes by itself: when somebody has unlocked the headset, and only the first time."""
    window = False

    def begin(self):
        self.s.mode = "none"
        self.s.start()
        self.s.wait_shown("pin")

    def test_once(self):
        self.s.pump(0.6)
        self.assertEqual(self.in_view(), ["pin"])
        self.type(PIN)
        self.s.wait_shown("library")
        self.s.click("library", "close")
        self.s.wait_hidden("library")
        self.lock()
        self.type(PIN)
        self.s.wait_shown("dock")
        self.s.pump(1.0)
        self.assertFalse(self.s.shown("library"))

    def test_a_window_while_it_is_locked(self):
        """What counts is what is there when it is open."""
        self.s.pump(0.6)
        self.s.window("text")
        self.type(PIN)
        self.s.wait_shown("dock")
        self.s.pump(1.0)
        self.assertFalse(self.s.shown("library"))


class Unlock(Case):
    def test_right(self):
        self.lock()
        p = self.s.panels["pin"]
        self.assertEqual((p.kind, p.w, p.h), ("pin", W, 508))
        self.assertEqual(set(p.regions), DIGIT_KEYS | {"key:back", "dots", "plate"}, "nothing leads away from it")
        self.assertTrue(all((r.w, r.h) == (108, 64) for n, r in p.regions.items() if n.startswith("key:")))
        self.wait_says("")
        self.assertFalse(self.s.shown("dock"))
        self.assertEqual(self.modes(), ["shut"])
        for n, d in enumerate(PIN[:3], 1):
            self.type(d)
            self.s.wait(lambda: self.dots == n, text="%d dots" % n)
        self.assertEqual(self.modes(), ["shut"])
        self.type(PIN[3])
        self.opened()
        self.s.wait_shown("dock")
        self.assertEqual(self.modes(), ["shut", "open"])
        self.assertEqual(self.tries(), 0)
        self.s.wait(lambda: "pin" not in self.s.panels, 5, "nobody needs its picture any more")

    def test_wrong(self):
        self.lock()
        self.type(OTHER)
        self.wait_says("wrong")
        self.assertTrue(self.grey)
        self.click("key:7", "key:3")  # the dots still shake
        self.assertEqual(self.tries(), 1)
        self.ready()
        self.assertEqual(self.dots, 0)
        self.assertTrue(self.says("wrong"), "until the next digit")
        self.type(PIN[0])
        self.wait_says("hint")
        self.type(PIN[1:])
        self.opened()
        self.assertEqual(self.tries(), 0)

    def test_taken_back(self):
        self.lock()
        self.click("key:back")  # there is nothing
        self.type("74")
        self.click("key:back")
        self.s.wait(lambda: self.dots == 1, text="one dot")
        self.type(PIN[1:])
        self.opened()

    def test_a_slow_pinch(self):
        self.lock()
        for d in PIN:
            self.s.hold("pin", "key:" + d)
        self.opened()

    def test_looked_at(self):
        """Only a key that does something lights up."""
        self.lock()
        edge = lambda: self.light(210, 252 + 1.5)  # of the 5, in the middle of its ring
        plain = edge()
        self.s.look("pin", "key:5")
        self.s.wait(lambda: edge() > plain + 40, text="the ring")
        self.s.look()
        self.type(OTHER)
        self.wait_says("wrong")
        self.s.look("pin", "key:5")
        self.s.pump(0.1)
        self.assertTrue(self.grey)
        self.assertLess(edge(), plain + 10)

    def test_crown(self):
        """A press of the crown is a press of the key that is lit."""
        self.lock()
        self.s.action("choose")
        self.s.action("next")
        self.s.action("previous")
        self.assertEqual(self.dots, 0)
        for d in PIN:
            self.s.look("pin", "key:" + d)
            self.s.action("choose")
        self.opened()
        self.s.wait_shown("dock")

    def test_crown_and_the_power_panel(self):
        """The crown closes that panel and does not press a key behind it (6.8)."""
        self.lock()
        self.s.look("pin", "key:" + PIN[0])
        self.s.cmd("power")
        self.s.wait_shown("power")
        self.s.action("choose")
        self.s.wait_hidden("power")
        self.assertEqual(self.dots, 0)
        self.s.look("pin", "key:" + PIN[0])
        self.s.action("choose")
        self.s.wait(lambda: self.dots == 1, text="now it is for the pad again")

    def test_nobody_types(self):
        """After 10 s it says how to press a key without hands, and half a PIN is forgotten."""
        self.lock()
        self.s.pump(5)
        self.type(OTHER[:2])
        begin = time.monotonic()
        self.s.pump(6)
        self.assertEqual(self.dots, 2)
        self.assertTrue(self.says(""))
        self.s.wait(lambda: self.dots == 0, 6, "the digits are gone")
        self.assertTrue(9 < time.monotonic() - begin < 11.5, time.monotonic() - begin)
        self.wait_says("hint")
        self.assertEqual(self.modes(), ["shut"])
        self.type(PIN)
        self.opened()

    def test_locked_already(self):
        self.lock()
        self.type(PIN[:2])
        self.s.cmd("lock")
        self.assertEqual(self.dots, 2)
        self.type(PIN[2:])
        self.opened()

    def test_control_centre(self):
        self.s.cmd("open control")
        self.s.click("control", "lock")
        self.s.wait_shown("pin")
        self.assertEqual(self.modes(), ["shut"])
        self.type(PIN)
        self.opened()
        self.assertFalse(self.s.shown("control"), "it was closed")


class NoPin(Case):
    pin = None

    def test_nothing_to_lock(self):
        self.assertEqual(self.s.settings["lock_after"], "-1")
        self.s.cmd("lock")
        self.s.wait_shown("toast")
        self.assertNotIn("pin", self.s.panels)
        self.assertEqual(self.modes(), [])

    def test_locked_all_the_same(self):
        """psl-spaced did not know that there is no PIN any more."""
        self.s.locks()
        self.opened()
        self.s.wait_shown("dock")


class Tries(Case):
    """Wrong ones in a row, and how long the next digit has to wait."""
    first = 0.5

    def begin(self):
        pass

    def start(self, tries):
        self.write_tries(tries)
        self.s.start()
        self.s.wait_shown("dock")
        self.lock()

    def waits(self, digits=OTHER):
        """After these: how long it takes until a digit counts, at least and at most: it has begun between two looks"""
        looks = [time.monotonic()]

        def wrong():
            looks.append(time.monotonic())
            return self.says("wrong", False)
        self.type(digits)
        self.s.wait(wrong, text="it is wrong")
        self.ready(40)
        return time.monotonic() - looks[-1], time.monotonic() - looks[-2]

    def assertWaits(self, got, want):
        want = max(want, SHAKE)
        self.assertTrue(got[0] < 1.5 * want + 0.35 and got[1] > want - 0.1, "%.2f to %.2f s, not %.2f" % (*got, want))

    def test_first_ones(self):
        self.start(0)
        for n in range(1, 5):
            self.assertWaits(self.waits(), SHAKE)
            self.assertEqual(self.tries(), n)
        for part in ROW[:3]:
            self.assertWaits(self.waits(), self.first * part)
        self.type(PIN)
        self.opened()
        self.assertEqual(self.tries(), 0)
        self.lock()
        self.assertWaits(self.waits(), SHAKE)  # from the beginning

    def test_further_ones(self):
        self.s.env["PSL_SHELL_PIN_WAIT"] = "0.05"
        self.start(7)
        for part in ROW[3:] + ROW[-1:]:
            self.assertWaits(self.waits(), 0.05 * part)
        self.assertEqual(self.tries(), 11)

    def test_while_it_waits(self):
        self.s.env["PSL_SHELL_PIN_WAIT"] = "30"
        self.start(4)
        self.type(OTHER)
        self.wait_says("wrong", small=False)
        self.wait_says("wait")
        self.assertTrue(self.grey)
        self.click(*("key:" + d for d in PIN))
        self.s.wait(lambda: not self.says("wait"), 3, "a second less")
        self.assertEqual((self.dots, self.modes()), (0, ["shut"]))
        self.assertEqual(self.tries(), 5)

    def test_long_wait(self):
        """The time is written in minutes, and is there again when the pad comes for something else."""
        self.s.env["PSL_SHELL_PIN_WAIT"] = "870"
        self.start(4)
        self.type(OTHER)
        self.wait_says("wait-long")
        os.unlink(self.conf + "/pin")
        self.s.cmd("pin removed")
        self.opened()
        self.write_pin(PIN)
        self.lock()
        self.ready()

    def test_begins_afresh(self):
        self.s.env["PSL_SHELL_PIN_WAIT"] = "5"
        self.start(4)
        self.type(OTHER)
        self.wait_says("wrong", small=False)
        self.s.pump(1.0)
        begin = time.monotonic()
        self.again()
        self.s.wait_shown("pin")
        self.assertTrue(self.grey)
        self.ready(30)
        self.assertGreater(time.monotonic() - begin, 5)
        self.assertEqual(self.tries(), 5, "it is not a wrong one more")
        self.type(PIN)
        self.opened()

    def test_counted_before(self):
        """The battery is pulled out as soon as the PIN has been typed."""
        self.s.env["PSL_SHELL_PIN_WAIT"] = "30"
        self.write_pin(PIN, cost=9)
        self.start(4)
        self.click(*("key:" + d for d in OTHER))
        self.s.wait(lambda: self.tries() == 5, text="it has been counted")
        self.assertTrue(self.grey and self.dots == 4 and self.says(""), "and there is no answer so far")
        self.again()
        self.s.wait_shown("pin")
        self.assertTrue(self.grey, "that was the fifth one")

    def test_spoilt_number(self):
        with open(self.conf + "/pin-tries", "w") as f:
            f.write("nothing of the kind")
        self.s.env["PSL_SHELL_PIN_WAIT"] = "5"
        self.s.mode = "shut"
        self.s.start()
        self.s.wait_shown("pin")
        self.assertTrue(self.grey)
        self.type(PIN)
        self.opened()

    def test_large_number(self):
        """Nobody has got that far: it does not count, and it is not counted on from there."""
        self.start(2 ** 31 - 1)
        self.assertWaits(self.waits(), 1.0)
        self.assertEqual(self.tries(), 6)
        self.type(PIN)
        self.opened()

    def test_no_number(self):
        """It cannot be written, so that nobody would know it after the next start: every wrong one costs at least the first wait."""
        self.s.env["PSL_SHELL_PIN_WAIT"] = "0.9"
        self.write_tries(0)
        os.chmod(self.conf + "/pin-tries", 0o400)
        self.s.start()
        self.s.wait_shown("dock")
        self.lock()
        for _ in range(5):
            self.assertWaits(self.waits(), 0.9)
        self.assertWaits(self.waits(), 1.8)
        self.type(PIN)
        self.opened()

    def test_no_room(self):
        """The disk is full. The right PIN leaves no file without a number behind: the next time nobody has to wait for it."""
        os.symlink("/dev/full", self.conf + "/pin-tries")
        self.s.start()
        self.s.wait_shown("dock")
        self.lock()
        self.type(PIN)
        self.opened()
        self.assertFalse(os.path.lexists(self.conf + "/pin-tries"))
        self.lock()
        self.assertWaits(self.waits(), SHAKE)
        self.assertEqual(self.tries(), 1)

    def test_other_pads(self):
        """Wrong ones on the pad for a new PIN count as well."""
        self.start(3)
        self.type(PIN)
        self.opened()
        self.write_tries(4)
        self.again()
        self.s.wait_shown("dock")
        self.s.cmd("pin set")
        self.wait_says("present")
        self.assertWaits(self.waits(), 0.5)
        self.click("key:cancel")
        self.s.wait_hidden("pin")
        self.lock()
        self.assertWaits(self.waits(), 1.0)


class Files(Case):
    """The file is gone, or is not what it should be."""

    def test_removed(self):
        self.lock()
        os.unlink(self.conf + "/pin")
        self.s.cmd("pin removed")
        self.opened()
        self.s.wait(lambda: self.s.settings["lock_after"] == "-1", text="it does not lock itself any more")

    def test_not_removed(self):
        self.lock()
        self.s.cmd("pin removed")
        self.s.pump(0.3)
        self.assertTrue(self.locked)

    def test_next_digit(self):
        """Nobody has said that it is gone."""
        self.lock()
        os.unlink(self.conf + "/pin")
        self.s.pump(0.3)
        self.assertTrue(self.locked)
        self.type("1")
        self.opened()

    def test_while_it_compares(self):
        self.write_pin(PIN, cost=9)
        self.lock()
        self.type(OTHER)
        os.unlink(self.conf + "/pin")
        self.s.wait(lambda: self.says("wrong"), text="that one was read before")
        self.type("1")
        self.opened()

    def test_broken(self):
        good = hashed(PIN)
        for text in "", "hash=\n", "hash=1234\n", "hash=$y$\n", "hash=%s\n" % good[:-3], good + "\n", "hash=" + "x" * 5000, None:
            with self.subTest(text=text and text[:60]):
                self.write_pin(PIN, text="hash=x\n" if text is None else text)
                os.chmod(self.conf + "/pin", 0o600 if text is not None else 0)
                self.lock()
                self.type(PIN)
                self.wait_says("damaged")
                self.ready()
                self.assertEqual(self.dots, 0)
                self.assertTrue(self.locked)
                self.assertEqual(self.tries() if os.path.exists(self.conf + "/pin-tries") else 0, 0, "that was not a wrong one")
                os.unlink(self.conf + "/pin")
                self.s.cmd("pin removed")
                self.opened()
        self.write_pin(PIN, text="# a note\nhash=%s\n" % good)
        self.lock()
        self.type(PIN)
        self.opened()

    def test_broken_at_once(self):
        """What is plain to see is said before anything has been typed, also when a new PIN is wanted."""
        self.write_pin(PIN, text="\n")
        self.lock()
        self.wait_says("damaged")
        os.unlink(self.conf + "/pin")
        self.s.cmd("pin removed")
        self.opened()
        self.write_pin(PIN, text="\n")
        self.s.cmd("pin set")
        self.wait_says("damaged")
        self.click("key:cancel")
        self.s.wait_hidden("pin")


class Locked(Case):
    """What goes on while it is locked."""

    def test_commands(self):
        """Hardly any does something: not what the keys are bound to, and not what else 8.5 knows."""
        self.lock()
        self.s.pump(0.2)
        self.s.log.clear()
        refused = ["%s %s" % (verb, panel) for verb in ("open", "toggle", "close") for panel in ("library", "control", "tasks", "notes", "spaces")]
        refused += ["close pin", "close keyboard", "close-panel", "launch psl-settings", "dock", "keyboard", "notify 12", "set dnd 1", "set lock_after 3600",
                    "minimise", "close-window", "only", "screenshot", "screenshot window", "screenshot view", "typing", "typing en", "type 12",
                    "space next", "space 1", "pin set", "pin remove", "pin " + PIN, "pin set " + PIN, "setup", "eyes", "lessons"]
        for text in refused + ["lock"]:
            self.s.cmd(text)
        self.s.pump(0.3)
        self.assertEqual([m for m in self.s.log if m[0] not in ("panel",)], [])
        self.assertEqual(re.findall(r"not while it is locked, or during the first use: (.*)", self.s.output()), [t.split()[0] for t in refused])
        self.assertEqual(self.in_view(), ["pin"])
        self.assertTrue(self.says(""))
        self.s.cmd("power")
        self.s.wait_shown("power")
        self.s.click("power", "close")
        self.s.wait_hidden("power")
        self.type(PIN)
        self.opened()

    def test_messages(self):
        """Only those that are not about anything in there"""
        self.lock()
        self.s.action("pointing")
        self.s.pump(0.3)
        self.assertNotIn("toast", [p.id for p in self.s.panels.values() if p.wanted], "nor when it is opened a moment later")
        self.assertEqual(self.s.settings["pointing"], "head", "it was done all the same")
        self.s.send("safety", ("on", 1))
        self.s.wait_shown("toast")
        self.s.wait_hidden("toast", 6)
        self.s.look_at_the_room(True)  # how to come back (6.3)
        self.s.wait_shown("toast")
        self.assertEqual(self.in_view(), ["toast"])

    def test_picture(self):
        """One of the view that was asked for a moment before: it is saved, but nothing says its name."""
        self.s.view = None  # it takes psl-spaced a while
        self.s.cmd("screenshot view")
        self.s.wait(lambda: self.s.sent("picture"), text="psl-shell asks for it")
        self.lock()
        raw, folder = self.s.sent("picture")[0]["file"], os.path.join(self.s.dir, "Pictures")
        with open(raw, "wb") as f:
            f.write(b"P6\n2 1\n255\n" + bytes(range(6)))
        self.s.send("picture", ("file", raw), ("ok", 1))
        self.s.wait(lambda: os.path.isdir(folder) and [n for n in os.listdir(folder) if n.endswith(".png")], text="the file")
        self.s.pump(0.5)
        self.assertEqual(self.in_view(), ["pin"])

    def test_picture_of_the_pad(self):
        """It is locked, or the first use begins, while the control centre goes out of the way of the picture: there is none."""
        for command, panel in ("lock", "pin"), ("setup", "setup"):
            with self.subTest(command):
                self.s.cmd("set picture view")
                self.s.cmd("open control")
                self.s.click("control", "screenshot")
                self.s.wait_hidden("control")
                self.s.cmd(command)
                self.s.wait_shown(panel)
                self.s.pump(1.3)
                self.assertEqual(self.s.sent("picture"), [])
                self.assertEqual(self.in_view(), [panel])
                if command == "lock":
                    self.type(PIN)
                else:
                    self.s.click("setup", "cancel")
                self.opened()
        self.s.cmd("screenshot view")  # the next one is not in the way of anything
        self.s.wait(lambda: self.s.sent("picture"), text="psl-shell asks for it")

    def test_window(self):
        """One that comes up meanwhile"""
        self.lock()
        self.s.window("new")
        self.s.pump(0.3)
        self.assertEqual(self.in_view(), ["pin"])
        self.type(PIN)
        self.opened()
        self.s.wait_shown("bar:new")

    def test_question(self):
        """It waits, and is not answered by the lock."""
        for id in "b", "c":
            self.s.window(id)
        self.s.cmd("open tasks")
        self.s.click("tasks", "close_all")
        self.s.wait_shown("dialog")
        self.s.cmd("lock")
        self.s.wait_shown("pin")
        self.s.wait_hidden("dialog")
        self.type(PIN)
        self.opened()
        self.s.wait_shown("dialog")

    def test_by_psl_spaced(self):
        """The headset has been off for long enough: psl-spaced locks by itself."""
        self.assertEqual(self.s.settings["lock_after"], "5")
        self.s.cmd("open control")
        self.s.wait_shown("control")
        self.s.wear(False)
        self.s.locks()
        self.s.wait_shown("pin")
        self.assertEqual(self.modes(), [], "it is told by nobody")
        self.s.wear(True, 6)
        self.type(PIN)
        self.opened()

    def test_psl_spaced_again(self):
        """It ends and is started again: nothing is lost, not even the digits."""
        self.lock()
        self.type(PIN[:2])
        self.spaced_again()
        self.s.wait_shown("pin")
        self.assertEqual(self.dots, 2)
        self.assertFalse(self.s.shown("dock"))
        self.type(PIN[2:])
        self.opened()

    def test_psl_spaced_has_not_heard_it(self):
        """It ends in the moment in which it is told, and comes back with what it knew before: the desktop, or the first use.
        Or it has heard it, but could not write it down."""
        for was, heard in ("open", False), ("setup", False), ("open", True), ("none", True):
            with self.subTest(was, heard=heard):
                if was == "setup":
                    self.s.cmd("setup")
                    self.s.wait_shown("setup")
                self.s.log.clear()
                answer, self.s._on_mode = self.s._on_mode, lambda *_: None
                self.s.cmd("lock")
                self.s.wait(lambda: self.modes() == ["shut"], text="psl-shell says it")
                self.s._on_mode = answer
                if heard:
                    self.s.change_mode("shut")
                    self.s.pump(0.2)
                    self.s.mode = was
                self.assertEqual(self.s.mode, was)
                self.spaced_again()
                self.s.wait_shown("pin")
                self.s.pump(0.2)
                self.assertEqual((self.modes(), self.in_view()), (["shut"], ["pin"]))
                self.type(PIN)
                self.opened()

    def test_psl_shell_again(self):
        self.lock()
        self.type(PIN[:2])
        self.again()
        self.s.wait_shown("pin")
        self.assertEqual((self.dots, self.modes()), (0, []))
        self.type(PIN)
        self.opened()
        self.again()
        self.s.wait_shown("dock")
        self.assertEqual(self.modes(), [], "open it stays open")

    def test_pad_taken_away(self):
        """Whatever does that: there is no other way in."""
        self.lock()
        self.s.hide("pin", "outside")
        self.s.wait_shown("pin")
        self.type(PIN)
        self.opened()

    def test_settings(self):
        self.s.cmd("set lock_after 0")
        self.s.wait(lambda: self.s.settings["lock_after"] == "0", text="at once")
        self.s.cmd("set lock_after 60")
        self.s.wait(lambda: self.s.settings["lock_after"] == "60", text="after a minute")
        eyes = "15,0.35,-0.35,-15,0,0.1"
        self.s.cmd("set eyes " + eyes)
        self.s.wait(lambda: self.s.settings["eyes"] == eyes, text="a calibration")
        self.s.log.clear()
        for value in "3601", "-1", "5s", "1.5":
            self.s.cmd("set lock_after " + value)
        for value in "15.1,0,0,0,0,0", "0,0,0,-16,0,0", "0,0.36,0,0,0,0", "0,0,0,0,0,-0.4", "1,2,3", "nan,0,0,0,0,0", "1,0,0,0,0,0,0":  # 4.6
            self.s.cmd("set eyes " + value)
        self.s.cmd("set lock_after 3600")
        self.s.wait(lambda: self.s.settings["lock_after"] == "3600", text="after an hour")
        self.assertEqual({(m["lock_after"], m["eyes"]) for v, m in self.s.log if v == "set"}, {("3600", eyes)}, "nothing of the others")


class Volume(Case):
    """6.8: how loud it is can be changed while it is locked too, and is shown."""

    def begin(self):
        for name, text in ("wpctl", WPCTL), ("volume", "Volume: 0.40\n"):
            with open(os.path.join(self.dir, name), "w") as f:
                f.write(text)
            os.chmod(f.name, 0o755)
        super().begin()

    def asked(self, log):
        """What the program for it was asked to do"""
        try:
            with open(os.path.join(self.dir, log + ".log")) as f:
                return f.read().split("\n")[:-1]
        except FileNotFoundError:
            return []

    def test_the_keys(self):
        self.s.wait(lambda: self.asked("asked"), text="psl-shell asks how loud it is")
        self.s.pump(0.3)
        self.lock()
        self.s.action("volume_up")
        self.s.wait_shown("volume")
        self.s.wait(lambda: self.asked("wpctl") == ["45"], text="5 % more")
        self.s.action("volume_down")
        self.s.wait(lambda: self.asked("wpctl") == ["45", "40"], text="and 5 % less")
        self.assertEqual(sorted(self.in_view()), ["pin", "volume"])


@unittest.skipUnless(shutil.which("dbus-daemon") and shutil.which("gdbus"), "needs dbus-daemon and gdbus")
class Notes(Case):
    """Notifications that come while it is locked"""
    has_bus = True

    def begin(self):
        super().begin()

        def there():
            try:
                return self.bus.call("GetCapabilities")
            except RuntimeError:
                return None
        self.s.wait(there, text="psl-shell shows the notifications")

    def test_ordinary(self):
        self.lock()
        self.bus.notify("The first one", "with a body")
        self.bus.notify("The last one")
        self.bus.notify("Only for a moment", "with a body", hints="{'transient': <true>}")
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("popup"))
        self.type(PIN)
        self.opened()
        self.s.wait_shown("popup")
        self.assertEqual(self.s.panels["popup"].h, 72, "the last one, without a body")
        self.s.cmd("open notes")
        self.s.wait_shown("notes")
        self.s.wait(lambda: len([r for r in self.s.panels["notes"].regions if r.startswith("note:")]) == 2, text="two are in the list")

    def test_urgent(self):
        self.lock()
        hot = "{'urgency': <byte 2>}"
        a = self.bus.notify("Fire", hints=hot)
        b = self.bus.notify("Water", "in the cellar", hints=hot)
        self.bus.notify("Something else", "with a body")
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("popup"))
        self.type(PIN)
        self.opened()
        self.s.wait_shown("popup")
        self.assertEqual(self.s.panels["popup"].h, 72)
        self.bus.call("CloseNotification", a)
        self.s.wait(lambda: self.s.shown("popup") and self.s.panels["popup"].h == 88, text="the second one")
        self.bus.call("CloseNotification", b)
        self.s.wait_hidden("popup")

    def test_in_view(self):
        """One that is in view when it is locked"""
        self.bus.notify("Hello", "with a body")
        self.s.wait_shown("popup")
        self.s.cmd("lock")
        self.s.wait_shown("pin")
        self.s.wait_hidden("popup")


class SetOne(Case):
    """The first PIN"""
    pin = None

    def test_all_of_it(self):
        self.s.cmd("open control")
        self.s.click("control", "lock")
        self.s.wait_shown("pin")
        self.s.wait_hidden("control")
        self.assertEqual(set(self.s.panels["pin"].regions), {"plate", "go", "key:cancel"}, "no computer gets in")
        self.click("go")
        self.s.wait_region("pin", "key:0")
        self.wait_says("new")
        self.type(PIN)
        self.wait_says("again")
        self.type(OTHER)
        self.wait_says("different")
        self.assertFalse(os.path.exists(self.conf + "/pin"))
        self.type(PIN)
        self.wait_says("again")
        self.type(PIN)
        self.s.wait_hidden("pin")
        self.s.wait_shown("toast")
        self.assertTrue(right(PIN, self.hash()))
        self.assertTrue(self.hash().startswith("$y$"))
        for name in "pin", "pin-tries":
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.conf, name)).st_mode), 0o600)
        self.assertEqual((self.tries(), sorted(os.listdir(self.conf))), (0, sorted({"pin", "pin-tries"} | {f for f in os.listdir(self.conf) if f.endswith(".conf")})))
        self.s.wait(lambda: self.s.settings["lock_after"] == "5", text="it locks itself from now on")
        self.assertEqual(self.modes(), [])
        self.lock()
        self.type(PIN)
        self.opened()

    def test_somebody_gets_in(self):
        for name, text in (("etc/ssh/authorized_keys.d/" + os.popen("id -un").read().strip(), "ssh-ed25519 AAAA test\n"),
                           ("etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf", ""),
                           (".ssh/authorized_keys", "\n# a note\nssh-ed25519 AAAA test\n")):
            path = os.path.join(self.s.env["HOME"] if name.startswith(".") else self.dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            for content in ("# a note\n\n", text) if text else (text,):
                with open(path, "w") as f:
                    f.write(content)
                self.s.cmd("pin set")
                self.s.wait_shown("pin")
                with self.subTest(name=name, content=content):
                    self.assertEqual("go" in self.s.panels["pin"].regions, content != text)
                self.click("key:cancel")
                self.s.wait_hidden("pin")
            os.unlink(path)
        self.assertFalse(os.path.exists(self.conf + "/pin"))

    def test_words_afterwards(self):
        """When nothing says whether the headset is worn, the message says when it locks."""
        sizes = []
        for worn in False, True:
            if worn:
                self.s.wear(True)
            self.s.cmd("pin set")
            self.s.click("pin", "go")
            self.type(PIN + PIN)
            self.s.wait_shown("toast")
            sizes.append(self.s.panels["toast"].w)
            os.unlink(self.conf + "/pin")
            self.s.cmd("pin removed")
            self.s.wait_hidden("toast")
        self.assertGreater(sizes[0], sizes[1] + 60)


class ChangeIt(Case):
    """There is one, and another one is wanted, or none"""

    def test_change(self):
        old = self.hash()
        self.s.cmd("pin set")
        self.wait_says("present")
        self.assertIn("key:cancel", self.s.panels["pin"].regions)
        self.type(OTHER)
        self.s.wait(lambda: self.says("wrong", False), text="that was not the old one")
        self.type(PIN)
        self.wait_says("new")
        self.type("0246")
        self.wait_says("again")
        self.assertEqual(self.hash(), old)
        self.type("0246")
        self.s.wait_hidden("pin")
        self.s.wait_shown("toast")
        self.assertTrue(right("0246", self.hash()))
        self.lock()
        self.type(PIN)
        self.wait_says("wrong")
        self.type("0246")
        self.opened()

    def test_cancelled(self):
        old = self.hash()
        for how in "key:cancel", "home":
            for typed in "", PIN, PIN + "02", PIN + "0246", PIN + "024602":
                with self.subTest(how=how, typed=typed):
                    self.s.cmd("pin set")
                    self.wait_says("present")
                    self.type(typed[:4])
                    if typed:
                        self.wait_says("new")
                        self.type(typed[4:])
                    if how == "home":
                        self.s.hide("pin", "home")
                    else:
                        self.click(how)
                    self.s.wait_hidden("pin")
                    self.s.pump(0.1)
                    self.assertFalse(self.s.shown("pin"))
                    self.assertEqual(self.hash(), old)
        self.lock()
        self.type(PIN)
        self.opened()

    def test_remove(self):
        self.s.cmd("pin remove")
        self.wait_says("present")
        self.type(OTHER)
        self.s.wait(lambda: self.says("wrong", False), text="that was wrong")
        self.assertTrue(os.path.exists(self.conf + "/pin"))
        self.type(PIN)
        self.s.wait_hidden("pin")
        self.s.wait_shown("toast")
        self.assertEqual([f for f in os.listdir(self.conf) if f.startswith("pin")], [])
        self.assertEqual(self.s.settings["lock_after"], "-1")
        self.s.wait_hidden("toast")
        self.s.cmd("pin remove")
        self.s.wait_shown("toast")
        self.assertFalse(self.s.shown("pin"))

    def test_gone_meanwhile(self):
        for what in "set", "remove":
            self.write_pin(PIN)
            self.s.cmd("pin " + what)
            self.wait_says("present")
            os.unlink(self.conf + "/pin")
            self.type("1")
            self.s.wait_hidden("pin")

    def no_writing(self, on):
        os.chmod(self.conf, 0o500 if on else 0o700)

    def test_not_saved(self):
        """The old one counts then."""
        self.write_tries(0)
        old = self.hash()
        self.s.cmd("pin set")
        self.type(PIN)
        self.wait_says("new")
        self.no_writing(True)
        self.type("02460246")
        self.s.wait(lambda: self.says("failed", False), text="it says so")
        self.assertEqual(self.hash(), old)
        self.no_writing(False)
        self.type("02460246")
        self.s.wait_hidden("pin")
        self.assertTrue(right("0246", self.hash()))
        self.assertNotIn("0246", self.s.output())
        self.assertNotIn("pin.new", os.listdir(self.conf))

    def test_not_removed(self):
        self.write_tries(0)
        self.s.cmd("pin remove")
        self.wait_says("present")
        self.no_writing(True)
        self.type(PIN)
        self.wait_says("not-removed")
        self.no_writing(False)
        self.assertEqual(self.s.settings["lock_after"], "5")
        self.type(PIN)
        self.s.wait_hidden("pin")
        self.assertFalse(os.path.exists(self.conf + "/pin"))

    def test_left_over_file(self):
        """The battery was empty while a PIN was being saved. Others may read what is left of it."""
        with open(self.conf + "/pin.new", "w") as f:
            f.write("hash=" + "x" * 1000)
        os.chmod(f.name, 0o644)
        self.s.cmd("pin set")
        self.type(PIN)
        self.wait_says("new")
        self.type("02460246")
        self.s.wait_hidden("pin")
        self.assertTrue(right("0246", self.hash()))
        self.assertEqual(stat.S_IMODE(os.stat(self.conf + "/pin").st_mode), 0o600)

    def test_locked_meanwhile(self):
        """The pad is another one from one moment to the next. A click that was meant for the one before must not open anything,
        nor may what is typed become a new PIN."""
        old = self.hash()
        self.s.cmd("pin set")
        self.type(PIN)
        self.wait_says("new")
        self.type("02")
        self.s.locks()
        self.s.send("click", ("id", "pin"), ("region", "key:cancel"), ("x", 80), ("y", 440), ("by", "eyes"))
        self.s.send("click", ("id", "pin"), ("region", "go"), ("x", 80), ("y", 400), ("by", "eyes"))
        self.s.wait(lambda: "key:cancel" not in self.s.panels["pin"].regions, text="the pad of the lock")
        self.wait_says("")
        self.assertEqual(self.dots, 0)
        self.assertTrue(self.locked)
        self.type("0246")
        self.wait_says("wrong")
        self.type("0246")
        self.wait_says("wrong")
        self.assertTrue(self.locked)
        self.assertEqual((self.hash(), self.tries()), (old, 2))
        self.type(PIN)
        self.opened()

    def test_answer_that_comes_late(self):
        """The right PIN for a new one is being compared while psl-spaced locks: that does not open the lock."""
        self.write_pin(PIN, cost=9)
        self.write_tries(0)
        self.s.cmd("pin set")
        self.type(PIN)
        self.s.wait(lambda: self.tries() == 1, text="it is being compared")
        self.s.locks()
        self.wait_says("")
        self.assertTrue(self.grey, "one after the other")
        self.ready()
        self.assertEqual(self.tries(), 0)
        self.s.pump(0.2)
        self.assertTrue(self.locked)
        self.assertEqual(self.dots, 0)
        self.assertTrue(self.says(""))

    def test_saved_all_the_same(self):
        """The pad is closed in the moment in which the new PIN is saved."""
        self.s.cmd("pin set")
        self.type(PIN)
        self.wait_says("new")
        self.type("0246024")
        self.click("key:6")
        self.s.hide("pin", "home")
        self.s.wait_shown("toast")
        self.assertTrue(right("0246", self.hash()))
        self.assertFalse(self.s.shown("pin"))


class Secret(Case):
    """The digits are nowhere but in the pad."""
    pin = None

    def everything(self):
        """What others can see: what psl-shell sends and writes, its arguments and those of the programs it starts, its files"""
        yield "messages", b" ".join(encode(v, *m.items()) for v, m in self.s.log)
        yield "output", self.s.output().encode()
        for pid in [self.s.proc.pid, *self.children()]:
            for name in "cmdline", "environ", "comm":
                with contextlib.suppress(OSError), open("/proc/%d/%s" % (pid, name), "rb") as f:
                    yield name, f.read()
        for folder, _, files in os.walk(self.s.dir):
            for path in (os.path.join(folder, name) for name in files):
                if os.path.isfile(path):
                    with open(path, "rb") as f:
                        yield path, f.read()

    def children(self):
        for path in glob.glob("/proc/[0-9]*/status"):
            with contextlib.suppress(OSError), open(path) as f:
                if "\nPPid:\t%d\n" % self.s.proc.pid in f.read():
                    yield int(path.split("/")[2])

    def assertSecret(self):
        for name, text in self.everything():
            for digits in PIN, OTHER:
                self.assertNotIn(digits.encode(), text, name)

    def test_secret(self):
        self.s.cmd("pin set")
        self.click("go")
        self.type(PIN)
        self.type(OTHER)
        self.wait_says("different")
        self.type(PIN)
        self.type(PIN)
        self.s.wait_hidden("pin")
        self.assertSecret()
        self.lock()
        self.type(OTHER)
        self.wait_says("wrong")
        self.assertSecret()
        self.type(PIN)
        self.opened()
        for text in "pin " + PIN, "pin set " + PIN, "pin remove " + PIN, "pin removed " + PIN:
            self.s.cmd(text)
        self.s.pump(0.2)
        self.assertFalse(self.s.shown("pin"))
        self.assertIn("only typed on the pad", self.s.output())
        self.assertSecret()

    def test_other_words(self):
        """Commands that do not exist, with a PIN in them: whoever is locked out may try whatever comes to their mind"""
        self.write_pin(OTHER)
        self.s.cmd("pin removed")  # it looks at the file
        for locked in False, True:
            for text in "unlock " + PIN, "passcode " + PIN, "unlock=" + PIN, PIN, "set pin " + PIN, "set pin=" + PIN:
                self.s.cmd(text)
            self.s.pump(0.2)
            if not locked:
                for text in "unlock ####", "set pin=####":
                    self.assertIn("unknown command: %s\n" % text, self.s.output())
                self.lock()
        self.assertSecret()

    def test_no_names(self):
        """A key has no tooltip, and the dots are all that is seen of a digit."""
        self.s.cmd("pin set")
        self.click("go")
        self.wait_says("new")
        for d in "1", "0":
            self.type(d)
            self.s.look("pin", "key:" + d)
            self.s.pump(1)
            self.assertFalse(self.s.shown("tip"))
            self.click("key:back")


class Sway(Case):
    """sway is told what 6.9 says, again and again."""
    has_sway = True
    SHUT = "mode psl-shut; input type:touch events disabled; input type:tablet_tool events disabled"
    OPEN = "mode psl-shell; input type:touch events enabled; input type:tablet_tool events enabled"

    def begin(self):
        super().begin()
        self.sway.add("app", "editor", "Editor")
        self.sway.focus("app")
        self.s.wait(lambda: any("focus" in c for c in self.sway.commands) or self.sway.at == "app", text="the window has the keyboard")
        self.mouse_over("app")

    def mouse_over(self, id):
        self.sway.pointer = self.sway.display(self.sway.cons[id])["y"] + 400
        self.assertEqual(self.sway.under(), id)

    def rests(self):
        self.s.wait(lambda: self.sway.mode == "psl-shut" and self.sway.at == "", text="no window is reached")

    def works(self):
        self.s.wait(lambda: self.sway.mode == "psl-shell" and self.sway.at == "app", text="the window has the keyboard again")

    def mouse(self, id):
        self.s.wait(lambda: self.sway.under() == id, text="the mouse is over " + (id or "no window"))

    def test_there_and_back(self):
        self.lock()
        self.rests()
        self.mouse("")
        self.assertIn(self.SHUT, self.sway.commands)
        self.sway.commands.clear()
        self.type(PIN)
        self.opened()
        self.works()
        self.mouse("app")
        self.assertIn(self.OPEN, self.sway.commands)

    def test_late_step(self):
        """What psl-spaced has done to the pointer in its last step reaches sway only after the mouse was put aside."""
        command, late = self.sway.command, []

        def told(text):
            command(text)
            if text.startswith("seat") and not late:
                late.append(self.mouse_over("app"))

        self.sway.command = told
        self.lock()
        self.s.wait(lambda: late, text="it was put aside")
        self.mouse("")

    def test_mouse_without_a_window(self):
        """The only one is minimised. The mouse belongs to the first window that gets the keyboard, whatever moves it before."""
        self.s.window("app", visible=0, min=1, focus=0)
        self.s.wait(lambda: self.sway.at == "", text="nothing has the keyboard")
        self.lock()
        self.mouse("")
        self.type(PIN)
        self.opened()
        self.s.pump(0.3)
        self.mouse("")
        self.mouse_over("app")
        self.lock()
        self.mouse("")
        self.type(PIN)
        self.opened()
        self.s.window("app", visible=1, min=0, focus=1)
        self.mouse("app")

    def test_reload(self):
        """sway reads its configuration again: it forgets the mode, and that nothing is to be touched."""
        self.lock()
        self.rests()
        self.sway.commands.clear()
        self.sway.reload()
        self.s.wait(lambda: self.SHUT in self.sway.commands, text="it is told again")
        self.rests()
        self.mouse("")
        self.type(PIN)
        self.opened()
        self.works()
        self.sway.commands.clear()
        self.sway.reload()
        self.s.pump(0.5)
        self.assertEqual(self.sway.mode, "psl-shell")
        self.assertNotIn(self.SHUT, self.sway.commands)

    def test_somebody_changes_it(self):
        self.lock()
        self.rests()
        for mode in "default", "psl-shell":
            self.sway.binding(mode)
            self.rests()
        self.sway.focus("app")
        self.rests()
        self.assertTrue(self.locked)

    def test_a_window_comes(self):
        """Its picture belongs on a display of its own, also now. The keyboard does not go with it."""
        self.lock()
        self.rests()
        self.sway.add("other", "mail", "Mail")
        self.sway.focus("other")
        self.s.window("other")
        self.rests()
        self.type(PIN)
        self.opened()
        self.s.wait(lambda: self.sway.mode == "psl-shell" and self.sway.at == "other", text="the window has the keyboard now")

    def test_sway_again(self):
        """It goes, and another one is there: that is a new session for it."""
        self.lock()
        self.rests()
        self.sway.stop()
        os.unlink(self.dir + "/sway")
        for conn in list(self.sway.listeners):
            conn.shutdown(2)
        self.s.pump(0.5)
        self.sway = FakeSway(self.dir + "/sway")
        self.sway.mode = "psl-shell"
        self.sway.add("app", "editor", "Editor")
        self.mouse_over("app")
        self.s.wait(lambda: self.SHUT in self.sway.commands, 10, "the new one is told")
        self.mouse("")
        self.assertTrue(self.locked)
        self.type(PIN)
        self.opened()

    def test_escape(self):
        """It closes a panel (10.4). While it is locked nothing is said about that, for it would be said in the other binding
        mode: not when the panel goes, and not by another psl-shell either. When it is opened the key is given back."""
        self.s.cmd("open control")
        self.s.wait(lambda: self.sway.bound, text="it closes the panel")
        self.lock()
        self.rests()
        self.sway.binding("default")
        self.rests()
        self.again()
        self.s.wait(lambda: self.locked, text="it is still locked")
        self.s.pump(0.5)
        self.rests()
        since = self.sway.commands[self.sway.commands.index(self.SHUT):]
        self.assertEqual([c for c in since if "psl-shell" in c], [])
        self.assertLessEqual(set(self.sway.bound), {("psl-shell", "Escape")})
        self.type(PIN)
        self.opened()
        self.works()
        self.s.wait(lambda: not self.sway.bound, text="it belongs to the window")

    def test_new_pin(self):
        """The same while one is chosen on the desktop."""
        self.s.cmd("pin set")
        self.wait_says("present")
        self.rests()
        self.mouse("")
        self.type(PIN)
        self.wait_says("new")
        self.assertEqual(self.sway.mode, "psl-shut")
        self.click("key:cancel")
        self.works()
        self.mouse("app")

    def test_new_pin_and_psl_shell_again(self):
        """The pad is not there any more. What has been taken for it is given back."""
        self.s.cmd("pin set")
        self.wait_says("present")
        self.rests()
        self.mouse("")
        self.again()
        self.works()
        self.mouse("app")
        self.assertIn(self.OPEN, self.sway.commands)

    def test_psl_shell_again(self):
        self.lock()
        self.rests()
        self.sway.binding("psl-shell")  # whatever has happened in between
        self.mouse_over("app")
        self.again()
        self.s.wait_shown("pin")
        self.rests()
        self.mouse("")
        self.type(PIN)
        self.opened()
        self.works()
        self.mouse("app")


class Real(test_keyboard.Case, Pad):
    """With a real keyboard: its digits come to the pad and to nobody else."""

    def begin(self):
        self.s.scale = SCALE
        self.s.mode = "open"
        self.write_pin(PIN)
        super().begin()

    def hit(self, *names):
        for name in names:
            self.comp.real(name, True)
            self.comp.real(name, False)
            self.s.pump(0.03)

    def opened_silently(self):
        self.opened()
        self.s.settle()
        self.assertEqual((self.comp.got, self.comp.raw), ([], []), "no application has seen anything")

    def lock(self):
        super().lock()
        self.s.wait(lambda: self.comp.grab, text="the keys come here")

    def test_digits(self):
        self.lock()
        self.hit("7", "a", "4", "Backspace", "3", "Enter", "9", "Esc", "Tab")
        self.s.wait(lambda: self.dots == 3, text="three dots")
        self.assertTrue(self.locked)
        self.hit("1")
        self.opened_silently()

    def test_number_pad(self):
        """Num Lock may be on or off, and that is not seen in a headset."""
        for num in 0, test_keyboard.NUM:
            self.comp.real_mods = 0, 0, num, 0
            self.lock()
            self.hit("KP7", "KP3", "KP9", "KP1")
            self.opened_silently()
        keys = "1234567890"
        self.write_pin(keys[:4])
        for digits in keys[:4], keys[4:8], keys[8:] + keys[:2]:
            self.write_pin(digits)
            self.comp.real_mods = 0, 0, 0, 0
            self.lock()
            self.hit(*("KP" + d for d in digits))
            self.opened_silently()

    def test_with_ctrl(self):
        """That is a shortcut, whatever it is for."""
        self.lock()
        self.comp.real("Ctrl", True)
        self.hit(*PIN)
        self.comp.real("Ctrl", False)
        self.s.settle()
        self.assertEqual(self.dots, 0)
        self.hit(*PIN)
        self.opened_silently()

    def test_out_of_sight(self):
        """The user looks at the room: nobody can see how many there are."""
        self.lock()
        self.s.panels["pin"].wanted = False
        self.s._update("room")
        self.hit(*PIN)
        self.s.settle()
        self.assertEqual(self.s.mode, "shut")
        self.s.panels["pin"].wanted = True
        self.s._update("room")
        self.s.settle()
        self.assertEqual(self.dots, 0)
        self.hit(*PIN)
        self.opened_silently()

    def test_psl_spaced_away(self):
        """Nobody can see how many there are, and that they are right would not be known afterwards."""
        self.lock()
        self.hit(*PIN[:2])
        self.s.wait(lambda: self.dots == 2, text="two dots")
        self.s.sock.close()
        self.s.sock, self.s.told = None, {}
        self.s.wait(lambda: "no connection" in self.s.output(), text="psl-shell knows it")
        self.hit(*PIN[2:])
        self.s.accept()
        self.s.wait_shown("pin")
        self.s.settle()
        self.assertEqual((self.dots, self.s.mode), (2, "shut"))
        self.hit(*PIN[2:])
        self.opened_silently()

    def test_first_use_begins(self):
        """The pad for a new PIN is not there in it. It must not keep the keys, nor come back afterwards."""
        self.s.cmd("pin set")
        self.s.wait_shown("pin")
        self.s.wait(lambda: self.comp.grab, text="the keys come here")
        for mode in "setup", "open":  # it is told by nobody: psl-shell hears it from psl-spaced
            self.s._on_mode({"name": mode}, (), ())
            self.s.settle()
        self.assertFalse(self.s.shown("pin"))
        self.s.wait(lambda: not self.comp.grab, text="the keys go to the window again")

    def test_new_pin(self):
        self.s.cmd("pin set")
        self.s.wait_shown("pin")
        self.s.wait(lambda: self.comp.grab, text="the keys come here")
        self.hit(*PIN)
        self.wait_says("new")
        self.hit("0", "2", "4", "6")
        self.wait_says("again")
        self.hit("Esc")
        self.s.wait_hidden("pin")
        self.s.wait(lambda: not self.comp.grab, text="the keys go to the window again")
        self.assertTrue(right(PIN, self.hash()))
        self.assertEqual(self.comp.raw, [])
        self.hit("x")
        self.typed("x")

    def test_makes_room(self):
        """A new PIN is begun, and then the user asks for something else: the pad goes and nothing is kept (3.7)"""
        self.s.cmd("pin set")
        self.s.wait_shown("pin")
        self.hit(*PIN)
        self.wait_says("new")
        self.hit("0", "2")
        self.s.action("control")
        self.s.wait_shown("control")
        self.assertFalse(self.s.shown("pin"))
        self.s.wait(lambda: not self.comp.grab, text="the keys go to the window again")
        self.assertTrue(right(PIN, self.hash()))
        self.s.cmd("pin set")
        self.s.wait_shown("pin")
        self.wait_says("present")

    def test_text_field(self):
        """An application asks for the keyboard on the screen while it is locked. What was being typed stays where it was."""
        self.comp.enter("text")
        self.s.wait_shown("keyboard")
        self.s.cmd("lock")
        self.s.wait_shown("pin")
        self.s.wait_hidden("keyboard")
        self.comp.leave()
        self.comp.enter("another field")
        self.s.settle()
        self.assertFalse(self.s.shown("keyboard"))
        self.hit(*PIN)
        self.opened_silently()
        self.assertEqual(self.comp.field, "another field")


class RealTaken(Real):
    """Another input method has the keys. The pad works all the same, only not with them."""
    taken = True

    def lock(self):
        Pad.lock(self)

    def test_clicks(self):
        self.lock()
        self.hit("7", "3")  # the focus is where no window is; that is sway's part
        self.s.pump(0.2)
        self.assertEqual(self.dots, 0)
        self.type(PIN)
        self.opened()

    test_digits = test_number_pad = test_with_ctrl = test_out_of_sight = test_psl_spaced_away = test_new_pin = None
    test_first_use_begins = test_text_field = test_makes_room = None


class WhileNaming(Naming, Pad, test_keyboard.WithKeyboard):
    """It is locked while a space gets another name (9.11). What is typed while the pad is there goes to the pad and nowhere else,
    and afterwards the keys come back to the field."""

    def test_a_name(self):
        self.rename(2)
        self.hit("1")
        self.s.settle()
        self.write_pin(PIN)
        self.lock()
        self.s.wait_hidden("dialog")
        self.hit("x", "Enter", *PIN)
        self.opened()
        self.s.wait_shown("dialog")
        self.s.settle()
        self.hit("2", "Enter")
        self.is_called(2, "Cinema12")

    def test_letters_that_are_no_text_yet(self):
        """They are dropped."""
        self.s.cmd("typing zh")
        self.rename(2)
        self.hit("Home", *"ni", " ", *"hao")
        self.s.settle()
        self.write_pin(PIN)
        self.lock()
        self.hit(*PIN)
        self.opened()
        self.s.wait_shown("dialog")
        self.s.settle()
        self.hit(*"ma", " ", "Enter")
        self.is_called(2, "\u4f60\u5417Cinema")


class WhileNamingOnScreen(Naming, Pad, test_keyboard.WithPinyin):
    def test_a_name(self):
        """The keyboard goes with the dialog and comes back with it."""
        self.rename(4)
        self.s.wait_shown("keyboard")
        self.key("s")
        self.s.settle()
        self.write_pin(PIN)
        self.lock()
        self.s.wait_hidden("dialog")
        self.s.wait_hidden("keyboard")
        self.click(*("key:" + digit for digit in PIN))
        self.opened()
        self.s.wait_shown("keyboard")
        self.key("s", "enter")
        self.is_called(4, "Workspacess")

    def test_question(self):
        """The panel of the spaces is closed by the lock, and with it goes what it has asked."""
        self.ask(3)
        self.write_pin(PIN)
        self.lock()
        self.s.wait_hidden("spaces")
        self.click(*("key:" + digit for digit in PIN))
        self.opened()
        self.unfold()
        self.assertEqual(self.on_page(), [1, 2, 3, 4, "add"])


if __name__ == "__main__":
    unittest.main()
