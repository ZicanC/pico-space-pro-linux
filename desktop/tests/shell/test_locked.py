# SPDX-License-Identifier: BSL-1.0
"""The lock on the whole desktop (desktop/docs/05-shell.md 6.8, 6.9): with a real compositor, psl-spaced, psl-shell and an
application, whose window is not seen and hears nothing of a keyboard or a mouse, whichever of the programs has just died.
Everything is as in test_view.py. The PIN and the pad by themselves: test_lock.py. Three minutes.

    python3 -B test_locked.py [-v] [name of a test]
"""
import os, re, struct, subprocess, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_modes import SHUT, status
from test_view import APP, BAR, FIELDS, H, HERE, SHELL, SHOTS, SPACED, W, Keyboard, Session, ctl, nodes, seen, told, until, where

PIN = "7391"
CAPS, NUM = 2, 16  # as the compositor counts the modifiers
# what a real keyboard can do while it is open (10.4)
KEYS = (("super", "h"), ("ctrl", "esc"), ("super", "d"), ("super", "c"), ("super", "n"), ("super", "tab"), ("super", "s"), ("super", "k"), ("super", "space"),
        ("super", "up"), ("super", "down"), ("super", "w"), ("super", "ctrl", "left"), ("super", "ctrl", "right"), ("print",), ("shift", "print"))


def sway(command):
    return subprocess.run(["swaymsg", "-q", command]).returncode


def binding():
    """The keys that count now: psl-shell or psl-shut"""
    return re.search(r'"name": *"([^"]*)"', subprocess.run(["swaymsg", "-r", "-t", "get_binding_state"], stdout=subprocess.PIPE, text=True).stdout)[1]


class Pad(Session):
    """What both need"""

    def file(self, name):
        return self.rig.path("home/.config/psl-desktop/" + name)

    def pad_ready(self):
        until(lambda: seen("pin") and seen("pin")["a"] == 1, "the pad")

    def type(self, digits):
        """With a real keyboard"""
        self.pad_ready()
        for d in digits:
            self.keyboard.press(d)

    def pinch(self, *keys):
        for key in keys:
            self.click("pin", "key:" + key)

    def digits_count(self):
        """They are not grey: nothing is being compared, nothing shakes and there is no wait."""
        x, y, w, h = where("pin", "key:8")
        return max(max(c) for c in self.pixels(self.picture(), x, y, r=round(h / 4))) > 200

    def dots(self):
        """How many digits there are"""
        x, y, w, _ = where("pin", "dots")
        picture = self.picture()
        return sum(max(map(max, self.pixels(picture, x + (i - 1.5) * 40 / 356 * w, y))) > 200 for i in range(4))

    def set_pin(self):
        ctl("shell", "pin", "set")
        self.pad_ready()
        if ctl("view", "where", "pin", "go").startswith("OK"):
            self.click("pin", "go")  # no computer can connect
        self.pinch(*PIN, *PIN)
        until(lambda: os.path.exists(self.file("pin")), "the PIN")
        until(lambda: not seen("pin"), "the pad to go")

    def wait_locked(self, seconds=15):
        until(lambda: status()["mode"] == "shut", "the lock", seconds)
        self.pad_ready()
        until(lambda: binding() == "psl-shut", "the other keys")

    def visible(self):
        return {name for name, n in nodes().items() if n["visible"]}


class Locked(Pad):

    def setUp(self):
        for name, program in ("spaced", SPACED), ("shell", SHELL):
            if name not in self.rig.running:  # the test before this one has failed
                self.rig.start(name, program)
        super().setUp()
        if status()["mode"] == "shut":
            self.type(PIN)
        self.app()
        if not os.path.exists(self.file("pin")):
            self.set_pin()
        n = len(told(self.rig))
        self.click(APP)  # so that the pointer of sway is over the window, too
        until(lambda: self.buttons(n) == ["b0+", "b0-"], "the click")
        self.place = seen(APP)

    def lock(self):
        ctl("shell", "lock")
        self.wait_locked()

    def seen_of_it(self, picture):
        """How many pixels of the picture have a colour of the window; one in 16 is looked at"""
        return sum(any(abs(r - a) < 4 and abs(g - b) < 4 and abs(b_ - c) < 4 for a, b, c in FIELDS)
                   for r, g, b_ in zip(picture[0::48], picture[1::48], picture[2::48]))

    def spaced_again(self):
        """It is started, and none of its pictures has anything of the window. They are small until sway has said how large the
        view is."""
        self.rig.start("spaced", SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        path = self.rig.path("view.ppm")

        def whole():
            ctl("dump", "view", path)
            with open(path, "rb") as f:
                size = f.readline() + f.readline() + f.readline()
                self.assertLess(self.seen_of_it(f.read()), 100)
            return size == b"P6\n%d %d\n255\n" % (W, H)
        until(whole, "a picture of the usual size")

    def mouse_of_sway(self, *buttons):
        """A real mouse, which psl-spaced knows nothing of"""
        for b in buttons:
            self.assertEqual(sway("seat seat0 cursor press " + b), 0)
        for b in reversed(buttons):
            sway("seat seat0 cursor release " + b)

    def lock_key(self, mask):
        """Num Lock and Caps Lock, on or off"""
        self.keyboard._send(self.keyboard.id, 2, struct.pack("=IIII", 0, 0, mask, 0))
        self.keyboard._sync()

    def assertNothingGetsIn(self):
        """Somebody else has a keyboard and a mouse. The window hears nothing, and it is not seen."""
        n = len(told(self.rig))
        for keys in ("a",), ("space",), ("enter",), ("esc",), ("ctrl", "c"), *KEYS:
            self.keyboard.press(*keys)
        for mask in 0, NUM, CAPS:
            self.lock_key(mask)
            for buttons in ("button1",), ("button3",), ("button5",), ("button3", "button1"):
                self.mouse_of_sway(*buttons)
            sway("seat seat0 cursor move 300 200")
        self.lock_key(0)
        time.sleep(0.5)
        self.assertEqual([e for e in told(self.rig, n) if e["type"] != "size"], [])
        self.assertEqual([k for k in self.visible() if nodes()[k]["kind"] not in SHUT], [])

    def assertBack(self):
        until(lambda: seen(APP) and seen(BAR), "the window")
        self.assertNear(self.place["p"] + self.place["q"], seen(APP)["p"] + seen(APP)["q"], 0.002, "the place of the window")
        until(lambda: binding() == "psl-shell", "the usual keys")
        self.app()
        n = len(told(self.rig))
        self.keyboard.press("x")
        until(lambda: [e for e in told(self.rig, n) if e["type"] == "key"] == [{"type": "key", "bytes": "x"}], "the letter")
        self.click(APP)
        until(lambda: self.buttons(n) == ["b0+", "b0-"], "the click")

    # by itself

    def test_10_nothing_is_seen(self):
        self.assertGreater(self.seen_of_it(self.still()), 10000)
        ctl("shell", "lock")
        time.sleep(0.5)
        self.assertLess(self.seen_of_it(self.picture()), 100)
        self.wait_locked()
        if SHOTS:
            ctl("dump", "view", os.path.join(SHOTS, "locked.ppm"))
        self.assertNothingGetsIn()
        x, y, w, h = where("pin")
        n = len(told(self.rig))
        self.go(x - w, y)  # beside the pad, where the window was
        self.press()
        self.type(PIN)
        self.assertBack()
        self.assertEqual(self.clicks(n)[1:], [], "only the one of assertBack()")

    def test_11_opened_with_the_pad(self):
        self.lock()
        self.pinch(*"739")
        until(lambda: self.dots() == 3, "three dots")
        self.pinch("2")

        def tries():
            with open(self.file("pin-tries")) as f:
                return f.read()
        until(lambda: tries() == "tries=0001\n", "a wrong one")  # it is counted before it is compared
        self.go(20, 20)
        until(lambda: self.dots() == 0 and self.digits_count(), "the answer")
        self.assertEqual(status()["mode"], "shut")
        self.pinch(*PIN)
        self.assertBack()
        self.assertEqual(tries(), "tries=0000\n")

    def test_12_a_real_mouse_goes_on(self):
        """The pointer comes back to the window that has the keyboard, also when psl-shell has been started again meanwhile."""
        for again in False, True:
            self.lock()
            self.assertNothingGetsIn()
            if again:
                self.rig.kill("shell")
                self.rig.start("shell", SHELL)
                self.wait_locked()
            self.type(PIN)
            until(lambda: seen(APP) and binding() == "psl-shell", "the window")
            n = len(told(self.rig))
            time.sleep(0.3)
            sway("seat seat0 cursor move 200 100")
            self.mouse_of_sway("button1")
            got = until(lambda: self.clicks(n), "the click")
            self.assertNear(got[0], (0, 201, 101), 3)

    def test_13_a_window_that_comes_meanwhile(self):
        self.lock()
        other = self.rig.path("other.jsonl")
        opener = self.rig.run("open", "psl-desktopctl", "open", "other", "800x600", "--",
                              "foot --app-id %%APPID%% -e python3 -B %s/probe.py %s" % (HERE, other))
        until(lambda: os.path.exists(other) and "other" in nodes(), "the other window", 30)
        time.sleep(0.5)
        self.assertNothingGetsIn()
        with open(other) as f:
            self.assertEqual([l for l in f if '"size"' not in l], [])
        self.type(PIN)
        until(lambda: seen("other"), "the other window")
        subprocess.run(["psl-desktopctl", "close", "other"], stdout=subprocess.DEVNULL)
        until(lambda: "other" not in nodes(), "its end")
        opener.wait(20)
        self.assertBack()

    def test_14_with_the_keyboard_alone(self):
        """Super + Shift + L, and the PIN. The modifiers were still down when the keys began to go to the pad."""
        self.keyboard.press("super", "shift", "l")
        self.wait_locked()
        self.assertNothingGetsIn()
        self.type(PIN)
        self.assertBack()

    def test_15_with_the_crown(self):
        """No hand can be seen: the crown presses the key that is lit."""
        self.lock()
        for n, digit in enumerate(PIN, 1):
            self.point("pin", "key:" + digit)
            self.keyboard.press("crown")
            until(lambda: n == len(PIN) or self.dots() == n, "%d dots" % n)
        self.assertBack()

    def test_16_another_keyboard(self):
        """Plugged in while it is locked, when psl-shell is not there either: its letters reach nobody, its digits the pad."""
        self.lock()
        self.rig.kill("shell")
        self.keyboard = Keyboard("seat0")  # for this test
        self.addCleanup(self.keyboard.close)
        self.assertNothingGetsIn()
        self.rig.start("shell", SHELL)
        self.wait_locked()
        self.assertNothingGetsIn()
        self.type(PIN)
        self.assertBack()

    # the programs

    def test_20_sway_reads_its_configuration_again(self):
        self.lock()
        sway("reload")
        time.sleep(1)
        self.assertEqual(binding(), "psl-shut")
        self.assertNothingGetsIn()
        self.type(PIN)
        self.assertBack()
        sway("reload")
        time.sleep(1)
        self.assertBack()

    def test_21_psl_shell_dies(self):
        self.lock()
        self.rig.kill("shell")
        until(lambda: not seen("pin"), "the pad to go")
        self.assertNothingGetsIn()
        self.assertLess(self.seen_of_it(self.picture()), 100)
        sway("reload")
        time.sleep(1)
        self.assertEqual(binding(), "psl-shut")
        self.assertNothingGetsIn()
        self.rig.start("shell", SHELL)
        self.wait_locked()
        self.assertNothingGetsIn()
        self.type(PIN)
        self.assertBack()

    def test_22_psl_spaced_dies(self):
        self.lock()
        self.rig.kill("spaced")
        self.assertNothingGetsIn()
        self.spaced_again()
        self.wait_locked()
        self.assertNothingGetsIn()
        self.type(PIN)
        self.assertBack()

    def test_23_both_die(self):
        self.lock()
        self.rig.kill("shell")
        self.rig.kill("spaced")
        self.assertNothingGetsIn()
        self.spaced_again()
        self.assertNothingGetsIn()
        self.rig.start("shell", SHELL)
        self.wait_locked()
        self.type(PIN)
        self.assertBack()

    # taken off

    def test_30_taken_off(self):
        self.lock_after(3)
        ctl("worn", "on")
        ctl("worn", "off")
        since = time.monotonic()
        time.sleep(2)
        self.assertEqual(status()["mode"], "open")
        self.wait_locked()
        self.assertGreater(time.monotonic() - since, 3)
        ctl("worn", "on")
        self.assertNothingGetsIn()
        self.type(PIN)
        self.assertBack()

    def test_31_psl_spaced_dies_meanwhile(self):
        self.lock_after(3)
        ctl("worn", "on")
        ctl("worn", "off")
        since = time.monotonic()
        self.rig.kill("spaced")
        self.rig.start("spaced", SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        self.wait_locked()
        self.assertGreater(time.monotonic() - since, 3)
        ctl("worn", "on")
        self.type(PIN)
        self.assertBack()

    # what is left of it

    def test_40_no_core_file(self):
        """What has been typed is in the memory of psl-shell"""
        if os.getuid() == 0:
            self.skipTest("everything belongs to root")
        owner = os.stat("/proc/%d/environ" % self.rig.running["shell"].pid).st_uid  # root, if the kernel must not write one
        self.assertNotEqual(owner, os.getuid())

    def lock_after(self, seconds):
        ctl("shell", "set", "lock_after", seconds)  # as the settings application does it

        def said():
            with open(self.rig.path("rt/psl-desktop/shell-mode")) as f:
                return "lock_after %d\n" % seconds in f.read()
        until(said, "the setting")


class FirstUse(Pad):
    """The headset is taken off on every page of the first use (6.10), and there is a PIN"""

    first_use = True

    def page(self):
        """What it consists of. Some have the same, but never two in a row"""
        page = seen("setup")
        return sorted(r[0] for r in page["regions"] if r[0] != "plate") if page and page["a"] == 1 else []

    def comes(self, *page):
        until(lambda: status()["mode"] == "setup" and self.page() == sorted(page), "the page with " + " ".join(page))

    def tap(self, region, *page):
        ctl("view", "tap", "setup", region)
        self.comes(*page) if page else until(lambda: seen("library") and status()["mode"] == "open", "the desktop, with the library (6.10)")

    def pinch(self, *keys):
        """The head points until the eyes are measured, and here they never are"""
        for key in keys:
            ctl("view", "tap", "pin", "key:" + key)

    def off_and_on(self, *page, meanwhile=lambda: None):
        """Taken off and put on again: only the pad is there, and after the PIN this page"""
        n = len(told(self.rig))
        ctl("worn", "off")
        self.wait_locked()
        meanwhile()
        self.assertLessEqual({nodes()[k]["kind"] for k in self.visible()}, set(SHUT))
        ctl("worn", "on")
        self.pinch(*PIN) if "ring" in page else self.type(PIN)
        self.comes(*page)
        self.assertEqual({nodes()[k]["kind"] for k in self.visible()} - {"tip", "cursor"}, {"setup"})
        self.assertEqual(binding(), "psl-shut")
        self.keyboard.press("a")
        time.sleep(0.2)
        self.assertEqual(told(self.rig, n), [])

    def again(self, name, program):
        self.rig.kill(name)
        self.rig.start(name, program)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        self.wait_locked()

    def test_all_pages(self):
        pages = [("en", "back", "go"), ("go", "back", "go", "other"), ("other", "back", "other", "ring"),
                 ("other", "back", "other", "text"), ("other", "back", "go", "other"), ("go",)]  # nothing is measured or practised
        self.comes("en", "zh")
        for step in pages:
            self.tap(*step)
        self.app()
        self.set_pin()
        ctl("shell", "set", "lock_after", 0)
        place = seen(APP)["p"]
        # a new session begins, and the first use has not come to its end: the lock comes before it
        self.rig.kill("shell")
        self.rig.kill("spaced")
        os.unlink(self.rig.path("rt/psl-desktop/shell-mode"))
        with open(self.file("shell.conf"), "a") as f:
            f.write("setup=1\n")
        self.rig.start("spaced", SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        self.rig.start("shell", SHELL)
        self.wait_locked()
        self.assertFalse(seen("setup"))
        self.type(PIN)
        self.comes("en", "zh")
        self.off_and_on("en", "zh")
        for step in pages[:-1]:
            self.tap(*step)
            self.off_and_on(*step[1:])
        self.off_and_on(*pages[-2][1:], meanwhile=lambda: self.again("spaced", SPACED))
        self.off_and_on("en", "zh", meanwhile=lambda: self.again("shell", SHELL))  # it does not know the page any more
        for step in pages[:2]:
            self.tap(*step)
        self.tap("go", "dot")
        self.off_and_on(*pages[1][1:])  # the points are measured again from the first one on
        for step in pages[2:]:
            self.tap(*step)
        self.app()  # it steps back while the library is open (3.4)
        self.assertNear(seen(APP)["p"], place, 0.002, "the place of the window")
        with open(self.file("shell.conf")) as f:
            self.assertIn("\nsetup=0\n", "\n" + f.read())
        # from the desktop it is over with the lock
        ctl("shell", "setup")
        self.comes("cancel", "en", "zh")
        ctl("worn", "off")
        self.wait_locked()
        ctl("worn", "on")
        self.type(PIN)
        until(lambda: seen(APP) and status()["mode"] == "open", "the desktop")
        self.assertFalse(seen("setup"))


if __name__ == "__main__":
    unittest.main()
