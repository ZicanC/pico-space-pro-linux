# SPDX-License-Identifier: BSL-1.0
"""The whole desktop on an ordinary screen (src/psl-spaced/view.h): a real compositor, psl-spaced, psl-shell, psl-desktopctl
and an application, without a headset, a runtime and a recording. A mouse and a keyboard do what somebody does who works on
the desktop in the debugging mode of the simulator. About two minutes.

    python3 -B test_view.py [-v] [name of a test]

The package psl-desktop has to be installed, and sway, foot, dbus. PSL_SPACED and PSL_SHELL: other programs than the
installed ones. PSL_VIEW_SHOTS: a folder for pictures of what can be seen after each test. When something goes wrong, the end
of what the programs have said is printed, and the folder they have worked in stays (PSL_VIEW_KEEP=1: always).
"""
import json, math, os, re, shutil, signal, socket, struct, subprocess, sys, tempfile, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import decode, encode
from geometry import add, euler, qrot, sub
from wlkeyboard import Keyboard

HERE = os.path.dirname(os.path.abspath(__file__))
SPACED = os.environ.get("PSL_SPACED") or "psl-spaced"
SHELL = os.environ.get("PSL_SHELL") or "psl-shell"
SHOTS = os.environ.get("PSL_VIEW_SHOTS")
W, H = 1920, 1200
APP = "psl-probe"
LEFT, RIGHT, MIDDLE = 0x110, 0x111, 0x112
UP, DOWN = math.tan(math.radians(28.5)), math.tan(math.radians(48))  # what is seen above and below the horizon, 1 m away
SIZE = H / (UP + DOWN)  # pixels of a metre there
FIELDS = ((178, 60, 54), (44, 132, 86), (52, 96, 182), (196, 160, 60))  # what probe.py shows
BAR = "bar:" + APP

SWAY = """xwayland disable
swaybg_command -
default_border none
default_floating_border none
focus_follows_mouse no
focus_on_window_activation none
output HEADLESS-1 mode %dx%d position 0 0 scale 1
workspace xr output HEADLESS-1
assign [app_id="openxr"] workspace xr
for_window [app_id="openxr"] fullscreen enable
include /etc/psl/compositor/sway.d/*.conf
""" % (W, H)


class Mouse:
    """What the kernel writes about a mouse that says where it is (as the one of QEMU), through a pipe"""

    def __init__(self, path):
        os.mkfifo(path)
        self.f = os.open(path, os.O_RDWR)  # so there is always a writer, and nobody has to wait for the reader

    def _events(self, *events):
        t = time.monotonic_ns() // 1000
        os.write(self.f, b"".join(struct.pack("@llHHi", t // 1000000, t % 1000000, *e) for e in (*events, (0, 0, 0))))

    def move(self, x, y, w, h):
        self._events((3, 0, math.ceil(x * 0x8000 / w)), (3, 1, math.ceil(y * 0x8000 / h)))

    def button(self, code, down):
        self._events((1, code, int(down)))

    def wheel(self, up, right=0):
        self._events(*([(2, 8, up)] if up else []), *([(2, 6, right)] if right else []))


class Rig:
    """A session as systemd starts it, in a folder of its own"""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="psl-view-")
        rt, home = self.path("rt"), self.path("home")
        os.mkdir(rt, 0o700)
        os.makedirs(home + "/.local/share/applications")
        self.write("home/.local/share/applications/%s.desktop" % APP, "[Desktop Entry]\nType=Application\nName=Probe\nIcon=utilities-terminal\n"
                   "Exec=foot --title Probe -e python3 -B %s/probe.py %s\n" % (HERE, self.path("probe.jsonl")))
        self.write("shell.conf", "first=%s\ndock=%s\nlanguage=en\n" % (APP, APP))
        self.write("sway.conf", SWAY)
        os.environ.update(XDG_RUNTIME_DIR=rt, HOME=home, SWAYSOCK=rt + "/sway-ipc.sock", WLR_BACKENDS="headless", WLR_RENDERER="pixman",
                          WLR_LIBINPUT_NO_DEVICES="1", PSL_SPACED_SHELL="1", PSL_SPACED_VIEW="1", PSL_SHELL_CONF=self.path("shell.conf"),
                          PSL_SPACED_EVENTS=self.path("events.jsonl"), DBUS_SESSION_BUS_ADDRESS="unix:path=%s/bus" % rt)
        self.mouse = Mouse(self.path("mouse"))
        os.environ["PSL_SPACED_VIEW_MOUSE"] = self.path("mouse")
        self.running = {}

    def begin(self, shell=True):
        """shell: psl-shell runs in it"""
        rt = self.path("rt")
        self.start("sway", "sway", "-c", self.path("sway.conf"))
        until(lambda: os.path.exists(rt + "/sway-ipc.sock"), "sway")
        os.environ["WAYLAND_DISPLAY"] = next(n for n in sorted(os.listdir(rt)) if re.fullmatch(r"wayland-\d+", n))
        self.start("dbus", "dbus-daemon", "--session", "--address=" + os.environ["DBUS_SESSION_BUS_ADDRESS"], "--nofork")
        self.start("spaced", SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        if self.session("start") != 0:
            raise AssertionError("psl-desktop-session start")
        if shell:
            self.start("shell", SHELL)
            until(lambda: seen("dock"), "the dock")

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text):
        with open(self.path(name), "w") as f:
            f.write(text)

    def run(self, name, *argv, wait=False):
        with open(self.path(name + ".log"), "a") as log:
            p = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT)
        if wait:
            p.wait()
        return p

    def start(self, name, *argv):
        self.running[name] = self.run(name, *argv)

    def session(self, what):
        return self.run("session", "/usr/lib/psl-desktop/psl-desktop-session", what, wait=True).returncode

    def kill(self, name):
        p = self.running.pop(name)
        p.kill()
        p.wait()

    def end(self):
        try:
            self.session("stop")
        finally:  # also when there is no such program
            for name in ("shell", "spaced", "sway", "dbus"):
                p = self.running.pop(name, None)
                if p:
                    p.terminate()
                    try:
                        p.wait(10)
                    except subprocess.TimeoutExpired:
                        p.kill()

    def tell(self, lines=30):
        """The end of what the programs have said. In a container nobody can look at the files afterwards."""
        for name in ("sway", "dbus", "spaced", "session", "shell"):
            try:
                with open(self.path(name + ".log"), errors="replace") as f:
                    text = f.readlines()[-lines:]
            except OSError:
                continue
            print("\n---- %s.log\n%s" % (name, "".join(text).rstrip()), file=sys.stderr)


class Client:
    """In the place of psl-shell: shows panels of one colour and asks for pictures of the view"""

    def __init__(self):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.s.settimeout(15)
        self.s.connect(os.environ["XDG_RUNTIME_DIR"] + "/psl-desktop/shell.sock")
        self.say("hello", ("version", 1))
        self.hello = self.hear("hello")

    def say(self, verb, *pairs, fds=()):
        socket.send_fds(self.s, [encode(verb, *pairs)], fds)

    def hear(self, verb):
        """The next one of these messages"""
        while True:
            data = self.s.recv(16384)
            if not data:
                raise AssertionError("psl-spaced has closed the connection")
            got, pairs = decode(data)
            if got == verb:
                return dict(pairs)

    def show(self, name, kind, w, h, colour):
        """colour: b g r a, multiplied with a"""
        fd = os.memfd_create(name)
        os.write(fd, bytes(colour) * (w * h))
        self.say("panel", ("id", name), ("kind", kind), ("w", w), ("h", h), ("scale", 1), fds=[fd])
        os.close(fd)
        self.say("commit", ("id", name), ("n", 1), ("x", 0), ("y", 0), ("w", w), ("h", h))
        self.hear("done")
        self.say("show", ("id", name))

    def picture(self, file):
        self.say("picture", ("file", file))
        return self.hear("picture")


def ctl(*argv):
    return subprocess.run(["psl-spacectl", *map(str, argv)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout


def until(test, what, seconds=15):
    end = time.monotonic() + seconds
    while True:
        got = test()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError("waited %g s for %s" % (seconds, what))
        time.sleep(0.03)


def nodes():
    return {n["id"]: n for n in map(json.loads, (l for l in ctl("nodes").splitlines() if l.startswith("{")))}


def seen(name):
    n = nodes().get(name)
    return n if n and n["visible"] else None


def where(node, region=None):
    """The middle of something and how large it looks, in pixels of the screen"""
    answer = ctl("view", "where", node, *([region] if region else [])).split()
    if answer[0] != "OK":
        raise AssertionError(" ".join(answer))
    return tuple(map(float, answer[1:5]))


def mean(colours):
    return tuple(sum(c) / len(c) for c in zip(*colours))


def light(c):
    """Of a colour, 0 ... 255"""
    return tuple(v / 255 / 12.92 if v <= 10.3 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in c)


def blend(front, behind, k):
    """The colour of k of one light and the rest of the other one"""
    mixed = [k * a + (1 - k) * b for a, b in zip(light(front), light(behind))]
    return tuple(255 * (v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055) for v in mixed)


def told(rig, start=0):
    """What the application has been told"""
    try:
        with open(rig.path("probe.jsonl")) as f:
            return [json.loads(l) for l in f if l.endswith("\n")][start:]
    except OSError:
        return []


class Session(unittest.TestCase):
    """One session for all tests of a class; each begins with what it needs"""

    shell = True  # psl-shell runs in it

    @classmethod
    def setUpClass(cls):
        cls.failed = True  # until all of this has worked
        cls.rig = Rig()
        cls.addClassCleanup(cls.clear)  # whatever happens
        cls.rig.begin(cls.shell)
        cls.first = ctl("view")
        cls.mouse = cls.rig.mouse
        cls.keyboard = Keyboard("seat0")
        cls.addClassCleanup(cls.keyboard.close)
        cls.failed = False

    @classmethod
    def clear(cls):
        try:
            cls.rig.end()
        finally:
            if cls.failed:
                cls.rig.tell()
            if cls.failed or os.environ.get("PSL_VIEW_KEEP"):
                print("\nall of it is in %s" % cls.rig.dir, file=sys.stderr)
            else:
                shutil.rmtree(cls.rig.dir, ignore_errors=True)

    def run(self, result=None):
        result = super().run(result)
        type(self).failed = type(self).failed or not result.wasSuccessful()
        return result

    def setUp(self):
        ctl("view", "look", 0, 0)
        ctl("view", "zoom", 1)

    def tearDown(self):
        if SHOTS:
            ctl("dump", "view", os.path.join(SHOTS, self.id().split(".")[-1] + ".ppm"))

    # what a hand does

    def go(self, x, y):
        self.mouse.move(x, y, W, H)

    def point(self, node, region=None):
        x, y, _, _ = where(node, region)
        self.go(x, y)
        time.sleep(0.2)  # the eyes have to rest on it
        return x, y

    def click(self, node, region=None, button=LEFT):
        self.point(node, region)
        self.press(button)

    def press(self, button=LEFT, seconds=0.08):
        self.mouse.button(button, True)
        time.sleep(seconds)
        self.mouse.button(button, False)

    def drag(self, x0, y0, x1, y1, hold=0.05, rest=0.2):
        self.go(x0, y0)
        time.sleep(rest)
        self.mouse.button(LEFT, True)
        time.sleep(hold)
        for i in range(1, 21):
            self.go(x0 + (x1 - x0) * i / 20, y0 + (y1 - y0) * i / 20)
            time.sleep(0.02)
        time.sleep(0.15)
        self.mouse.button(LEFT, False)
        time.sleep(0.1)

    # what there is

    def app(self):
        """The application is open, stands in front of the user and nothing else is in the way"""
        if APP not in nodes():  # nor is anything left of the last one, or the next one gets another name
            until(lambda: subprocess.run(["pgrep", "-f", "psl-desktopctl reap"], stdout=subprocess.DEVNULL).returncode, "the end of the last one")
            time.sleep(0.3)
        if not seen(APP):
            if not seen("library"):
                ctl("home")
                until(lambda: seen("library"), "the library")
            self.click("library", "app:" + APP)
            until(lambda: seen(APP), "the window")
            until(lambda: any(e["type"] == "size" for e in told(self.rig)), "the application")
        for panel in ("library", "control", "tasks", "notes"):
            if seen(panel):
                self.click(panel, "close")
        if seen("keyboard"):
            self.click("keyboard", "hide")
        until(lambda: seen(BAR), "the bar")
        until(lambda: seen(APP) and seen(APP)["a"] == 1 and all(n["a"] in (0, 1) for n in nodes().values()), "all of it")
        return where(APP)

    def picture(self):
        path = self.rig.path("view.ppm")
        self.assertTrue(ctl("dump", "view", path).startswith("OK"))
        with open(path, "rb") as f:
            self.assertEqual(f.readline() + f.readline() + f.readline(), b"P6\n%d %d\n255\n" % (W, H))
            return f.read()

    def pixels(self, picture, x, y, w=W, r=2):
        """Those around a place: 5 x 5"""
        at = [3 * ((round(y) + j) * w + round(x) + i) for j in range(-r, r + 1) for i in range(-r, r + 1)]
        return [tuple(picture[k:k + 3]) for k in at]

    def colour(self, picture, x, y, w=W, r=2):
        """The mean of them"""
        return mean(self.pixels(picture, x, y, w, r))

    def still(self):
        """The picture when nothing moves in it any more"""
        got = [b""]
        until(lambda: time.sleep(0.1) or got.append(self.picture()) or got[-1] == got[-2], "the picture to stand still", 60)
        return got[-1]

    def events(self, start=0):
        """What the rules have made of it"""
        try:
            with open(self.rig.path("events.jsonl")) as f:
                return [json.loads(l) for l in f if l.endswith("\n")][start:]
        except OSError:
            return []

    def last(self, kind):
        return ([e for e in self.events() if e["type"] == kind] or [{}])[-1]

    def clicks(self, start):
        """Buttons the application has been told of: 0 left, 2 right; and where"""
        return [(e["button"], e["x"], e["y"]) for e in told(self.rig, start) if e["type"] == "mouse" and e["button"] in (0, 2) and e["down"]]

    def buttons(self, start):
        """What the application has been told about its buttons and its wheel since then, in short: b0+ b0- b65+ ..."""
        return ["b%d%s" % (e["button"], "+" if e["down"] else "-") for e in told(self.rig, start)
                if e["type"] == "mouse" and e["button"] in (0, 1, 2, 64, 65, 66, 67)]

    def scrolled(self, start):
        got = [e for e in self.events(start) if e["type"] == "pointer" and e["do"] == "scroll"]
        return sum(e["dx"] for e in got), sum(e["dy"] for e in got)

    def stands_for(self, kind):
        """The hand or the controller. Half a second after the controller has gone the eyes point again (4.1)."""
        ctl("view", "type", kind)
        time.sleep(0.7)

    def assertNear(self, a, b, delta, text=""):
        self.assertEqual(len(a), len(b))
        self.assertLessEqual(max(abs(x - y) for x, y in zip(a, b)), delta, "%s: %s instead of %s" % (text, a, b))


class Desktop(Session):

    def test_10_the_view_fills_the_screen(self):
        tree = subprocess.run(["swaymsg", "-r", "-t", "get_tree"], stdout=subprocess.PIPE, text=True).stdout
        found = []

        def look(n, workspace=None):
            workspace = n["name"] if n["type"] == "workspace" else workspace
            if n.get("app_id") == "openxr":
                found.append((workspace, n["fullscreen_mode"], n["rect"]["width"], n["rect"]["height"]))
            for k in n["nodes"] + n["floating_nodes"]:
                look(k, workspace)
        look(json.loads(tree))
        self.assertEqual(found, [("xr", 1, W, H)])
        self.assertIn("size=%dx%d" % (W, H), ctl("view"))
        self.assertIn(" x=%.1f y=%.1f " % (W / 2, SIZE * UP), self.first)  # nobody has moved the mouse yet

    def test_11_home_at_the_start(self):
        until(lambda: seen("library"), "the library")
        self.point("dock", "library")
        until(lambda: (self.last("hover").get("object"), self.last("hover").get("region")) == ("dock", "library"), "a lit button")
        x, y, w, _ = where("dock", "library")
        picture = self.picture()
        for side in (-1, 1):  # the ring of the lit button
            row = [picture[3 * (round(y) * W + round(x + side * (w / 2 + i))):][:3] for i in range(-6, 7)]
            self.assertTrue([c for c in row if c[2] > c[0] + 80], "no blue ring: %s" % [tuple(c) for c in row])

    def test_20_an_application_opens(self):
        x, y, w, h = self.app()
        self.assertFalse(seen("library"))
        self.assertNear((x,), (W / 2,), 1, "middle of the window")
        picture = self.picture()
        for i, want in enumerate(FIELDS):
            at = x + (w / 4 if i & 1 else -w / 4), y + (h / 4 if i & 2 else -h / 4)
            self.assertNear(self.colour(picture, *at), want, 3, "field %d" % i)

    def test_21_a_click_arrives_where_the_mouse_is(self):
        x, y, w, h = self.app()
        size = seen(APP)
        for fx, fy in ((0.1, 0.1), (0.5, 0.5), (0.93, 0.2), (0.33, 0.88)):
            n = len(told(self.rig))
            self.go(x + (fx - 0.5) * w, y + (fy - 0.5) * h)
            time.sleep(0.25)
            self.press()
            up = until(lambda: [e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == 0 and not e["down"]], "the click")
            self.assertNear((up[0]["x"], up[0]["y"]), (fx * size["w"], fy * size["h"]), 3, "click")
        self.go(x, y)
        time.sleep(0.3)
        for i, d in enumerate((4, 12, 21)):  # not quite right yet: a few pixels on, and at once
            n = len(told(self.rig))
            self.go(x + d, y)
            self.press()
            got = until(lambda: self.clicks(n), "the click")
            self.assertNear(got[0][1:], (size["w"] / 2 + d * size["w"] / w, size["h"] / 2), 3, "a click after a small correction")

    def test_22_the_right_button_is_the_right_button(self):
        x, y, w, h = self.app()
        n = len(told(self.rig))
        self.go(x + 40, y + 40)
        time.sleep(0.25)
        self.press(RIGHT)
        got = until(lambda: [e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == 2 and not e["down"]], "the click")
        self.assertEqual(len(got), 1)
        self.assertFalse([e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == 0], "a click of the left button as well")

    def test_23_the_wheel_scrolls(self):
        x, y, w, h = self.app()
        for steps, button in ((-3, 65), (3, 64)):  # towards the user: further down
            n = len(told(self.rig))
            self.go(x - w / 5, y + h / 5)
            time.sleep(0.25)
            self.mouse.wheel(steps)
            until(lambda: [e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == button], "the wheel")
            time.sleep(0.4)
            got = {e["button"] for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] in (0, 2, 64, 65)}
            self.assertEqual(got, {button})

    def test_24_hold_and_pull_marks_text(self):
        x, y, w, h = self.app()
        size = seen(APP)
        n = len(told(self.rig))
        self.drag(x - w / 4, y - h / 4, x + w / 4, y + h / 4, hold=0.8)
        until(lambda: [e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == 0 and not e["down"]], "the end")
        got = [e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] in (0, 32)]
        self.assertTrue(got[0]["down"] and got[0]["button"] == 0, got[0])
        self.assertNear((got[0]["x"], got[0]["y"]), (size["w"] / 4, size["h"] / 4), 4, "begin")
        self.assertNear((got[-1]["x"], got[-1]["y"]), (size["w"] * 3 / 4, size["h"] * 3 / 4), 6, "end")

    def test_25_quick_clicks(self):
        """Quicker than eyes and fingers can be: at once after the mouse has come, and over in no time"""
        x, y, w, h = self.app()
        size = seen(APP)
        for i, (fx, fy) in enumerate(((0.2, 0.3), (0.8, 0.7), (0.4, 0.8))):
            n = len(told(self.rig))
            self.go(x + (fx - 0.5) * w, y + (fy - 0.5) * h)
            for _ in range(2):  # a double click
                self.mouse.button(LEFT, True)
                self.mouse.button(LEFT, False)
            self.go(x, y - h / 3 * (i % 2))  # and away
            until(lambda: len([e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == 0 and not e["down"]]) == 2, "two clicks")
            for e in told(self.rig, n):
                if e["type"] == "mouse" and e["button"] == 0:
                    self.assertNear((e["x"], e["y"]), (fx * size["w"], fy * size["h"]), 3, "click")
        self.click("dock", "library")
        until(lambda: seen("library"), "the library")
        self.go(*where("library", "close")[:2])
        self.mouse.button(LEFT, True)
        self.mouse.button(LEFT, False)
        until(lambda: not seen("library"), "the library to close")

    def test_26_typing(self):
        self.app()
        self.click(APP)
        n = len(told(self.rig))
        for c in "psl":
            self.keyboard.press(c)
        until(lambda: "".join(e["bytes"] for e in told(self.rig, n) if e["type"] == "key") == "psl", "the letters")

    def test_27_the_keyboard_on_the_screen(self):
        self.app()
        self.click(APP)
        self.keyboard.press("super", "k")
        until(lambda: seen("keyboard"), "the keyboard")
        before = seen(APP)["p"]
        for dx, dy in (0, 0), (40, 0), (-40, 70), (0, -70):  # wherever the window is, and the keyboard with it
            x, y, _, _ = where(BAR, "move")
            if dx or dy:
                self.drag(x, y, x + dx, y + dy)
            n = len(told(self.rig))
            for key in "qpagzm":
                self.click("keyboard", "key:" + key)
            until(lambda: "".join(e["bytes"] for e in told(self.rig, n) if e["type"] == "key") == "qpagzm", "the letters, %d %d" % (dx, dy))
        self.assertNear(before, seen(APP)["p"], 0.03, "back at its place")
        self.click("keyboard", "hide")
        until(lambda: not seen("keyboard"), "the end of the keyboard")

    def test_28_a_click_while_the_wheel_runs_out(self):
        """The wheel is a pinch as well: the click comes after it, and what the wheel does later comes after the click"""
        x, y, w, h = self.app()
        size = seen(APP)
        self.go(x - w / 4, y - h / 4)
        time.sleep(0.25)
        self.press()
        time.sleep(0.2)
        self.go(x + w / 5, y + h / 5)
        time.sleep(0.25)
        n, e = len(told(self.rig)), len(self.events())
        for i in range(8):  # a touch pad after a flick
            self.mouse.wheel(-1)
            if i == 4:
                self.mouse.button(LEFT, True)
                self.mouse.button(LEFT, False)
            time.sleep(0.02)
        until(lambda: self.clicks(n), "the click")
        time.sleep(0.5)
        got = self.clicks(n)
        self.assertEqual([c[0] for c in got], [0])
        self.assertNear(got[0][1:], (0.7 * size["w"], 0.7 * size["h"]), 3, "the click")
        self.assertNear(self.scrolled(e), (0, 8 * 60), 8, "all steps of the wheel and nothing else")

    def test_28a_a_click_after_the_wheel(self):
        """The wheel of a trackpad runs on for a while, also between the two ends of a click."""
        x, y, w, h = self.app()
        size = seen(APP)
        for gap in (0, 0.05, 0.1, 0.2):
            n = len(told(self.rig))
            self.go(x - w / 4, y - h / 4)
            time.sleep(0.25)
            self.mouse.wheel(-1)
            time.sleep(gap)
            self.mouse.button(LEFT, True)
            self.mouse.wheel(-1)
            self.mouse.button(LEFT, False)
            self.mouse.wheel(-1)
            until(lambda: "b0-" in self.buttons(n), "the click %g s after the wheel" % gap)
            time.sleep(0.4)
            got = self.buttons(n)
            self.assertEqual([b for b in got if b[:2] == "b0"], ["b0+", "b0-"])
            self.assertNotIn("b64+", got, "not back")
            click = next(e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == 0)
            self.assertNear((click["x"], click["y"]), (size["w"] / 4, size["h"] / 4), 3, "click")

    def test_29_the_mouse_goes_on_after_a_right_click(self):
        """The right button is a pinch of nearly a second. The mouse and its other button do not wait for that."""
        x, y, w, h = self.app()
        size = seen(APP)
        places = (0.4, 0.6), (0.6, 0.4)
        for kind in ("hand", "controller"):
            self.stands_for(kind)
            try:
                self.go(x + (places[0][0] - 0.5) * w, y + (places[0][1] - 0.5) * h)
                time.sleep(0.4)
                n, e = len(told(self.rig)), len(self.events())
                self.mouse.button(RIGHT, True)
                self.mouse.button(RIGHT, False)
                time.sleep(0.1)
                self.go(x + (places[1][0] - 0.5) * w, y + (places[1][1] - 0.5) * h)
                self.mouse.button(LEFT, True)
                self.mouse.button(LEFT, False)
                got = until(lambda: len(self.clicks(n)) > 1 and self.clicks(n), "two clicks")
                self.assertEqual([c[0] for c in got], [2, 0], kind)
                for c, (fx, fy) in zip(got, places):
                    self.assertNear(c[1:], (fx * size["w"], fy * size["h"]), 3, kind)
                self.assertEqual(self.scrolled(e), (0, 0), kind)
            finally:
                self.stands_for("hand")

    def test_29a_on_after_the_right_button(self):
        """A long pinch takes its time. The mouse may go on meanwhile, and the next click waits."""
        x, y, w, h = self.app()
        size = seen(APP)
        for kind in ("hand", "controller"):
            ctl("view", "type", kind)
            try:
                for on in (0.05, 0.3):
                    n = len(told(self.rig))
                    self.go(x - w / 4, y - h / 4)
                    time.sleep(0.25)
                    self.press(RIGHT, 0.02)
                    time.sleep(on)
                    self.go(x + w / 4, y - h / 4)
                    time.sleep(0.2)
                    self.press(LEFT, 0.02)
                    until(lambda: "b0-" in self.buttons(n), "the click after it, %s" % kind)
                    self.assertEqual(self.buttons(n), ["b2+", "b2-", "b0+", "b0-"], kind)
                    clicks = [(e["x"], e["y"]) for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] in (0, 2) and e["down"]]
                    self.assertNear(clicks[0] + clicks[1], (size["w"] / 4, size["h"] / 4, size["w"] * 3 / 4, size["h"] / 4), 4, kind)
            finally:
                ctl("view", "type", "hand")
        where_it_is = seen(APP)["p"]
        x, y = self.point(BAR, "move")
        self.press(RIGHT, 0.02)
        self.go(x + 200, y)
        until(lambda: seen("menu"), "the menu of the window")
        self.assertNear(seen(APP)["p"], where_it_is, 0.001, "the window")
        self.go(W * 0.1, H * 0.3)
        time.sleep(0.2)
        self.press()
        until(lambda: not seen("menu"), "its end")

    def test_30_the_bar_moves_the_window(self):
        self.app()
        before = seen(APP)
        x, y, _, _ = where(BAR, "move")
        for dx, dy in ((420, -60), (-420, 60)):
            self.drag(x, y, x + dx, y + dy)
            x, y = x + dx, y + dy
            # not quite: the window turns towards the user on its way, and its bar turns with it
            self.assertNear(where(BAR, "move")[:2], (x, y), 16, "the bar under the mouse")
        after = seen(APP)
        head = (0, 1.6, 0)
        self.assertAlmostEqual(math.dist(before["p"], head), math.dist(after["p"], head), delta=0.02)
        self.assertNear(before["p"], after["p"], 0.03, "back at its place")

    def test_31_the_wheel_brings_a_window_near(self):
        self.app()
        head, before = (0, 1.6, 0), seen(APP)
        for steps, way in ((-3, -0.3), (3, 0.3)):
            far = math.dist(seen(APP)["p"], head)
            self.point(BAR, "move")
            self.mouse.button(LEFT, True)
            time.sleep(0.2)
            for _ in range(3):
                self.mouse.wheel(steps // 3)
                time.sleep(0.05)
            time.sleep(0.3)
            self.mouse.button(LEFT, False)
            until(lambda: self.last("move").get("phase") == "end", "the end")
            self.assertAlmostEqual(math.dist(seen(APP)["p"], head) - far, way, delta=0.08)
        self.assertNear(before["p"], seen(APP)["p"], 0.05, "back at its place")

    def test_31a_the_wheel_right_after_the_button(self):
        """The other hand pinches as well: larger and smaller, which is the wheel with Ctrl (5.6)"""
        x, y, w, h = self.app()
        size = seen(APP)
        for steps, button, word in ((3, 80, "larger"), (-3, 81, "smaller")) * 2:  # 64 and 65 with Ctrl
            n, start = len(told(self.rig)), len(self.events())
            self.go(x - w / 5, y + h / 5)
            time.sleep(0.25)
            self.mouse.button(LEFT, True)
            time.sleep(0.1)
            for _ in range(abs(steps)):
                self.mouse.wheel(steps // abs(steps))
                time.sleep(0.1)
            time.sleep(0.8)  # and this is no long pinch
            self.go(x, y)  # nor does the mouse pull anything
            time.sleep(0.2)
            self.mouse.button(LEFT, False)
            until(lambda: self.last("zoom").get("phase") == "end", "the end")
            time.sleep(0.2)
            got = [e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] in (0, 2, 32, 64, 65, 80, 81)]
            self.assertEqual([e["button"] for e in got], [button] * 9)  # the terminal makes three steps of each
            for e in got:
                self.assertNear((e["x"], e["y"]), (size["w"] * 0.3, size["h"] * 0.7), 4, "where the eyes were")
            does = [e["do"] for e in self.events(start) if e["type"] == "pointer" and e["do"] != "move"]
            self.assertEqual(does, [word] * 3)
            if word == "smaller" and not seen("keyboard"):  # once more with something else close to the hands
                ctl("shell", "keyboard")
                until(lambda: seen("keyboard") and seen("keyboard")["a"] == 1, "the keyboard")
        ctl("shell", "keyboard")
        until(lambda: not seen("keyboard"), "the end of the keyboard")
        n = len(told(self.rig))
        self.click(APP)  # and a click is a click again
        until(lambda: self.clicks(n), "the click")
        n = len(told(self.rig))
        self.mouse.button(LEFT, True)
        time.sleep(0.6)  # too late for the other hand
        self.mouse.wheel(1)
        time.sleep(0.3)
        self.mouse.button(LEFT, False)
        time.sleep(0.2)
        self.assertFalse([e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] in (64, 65, 80, 81)])

    def test_32_a_corner_changes_the_size(self):
        self.app()
        before = seen(APP)
        for dx, dy in ((-160, -90), (160, 90)):
            x, y, _, _ = where(APP, "@3")
            n = len(told(self.rig))
            self.drag(x, y, x + dx, y + dy)
            self.assertNear(where(APP, "@3")[:2], (x + dx, y + dy), 8, "the corner under the mouse")
            now = seen(APP)
            until(lambda: [e for e in told(self.rig, n) if e["type"] == "size" and abs(e["w"] - now["w"]) < 20], "the application's new size")
        self.assertNear((now["w"], now["h"]), (before["w"], before["h"]), 12, "the old size")

    def test_33_away_and_back_from_the_dock(self):
        self.app()
        self.click(BAR, "min")
        until(lambda: not seen(APP), "the window to go")
        self.click("dock", "app:" + APP)
        until(lambda: seen(APP), "the window to come back")

    def test_34_pulled_as_soon_as_the_mouse_is_there(self):
        """Pressed at once, pulled at once, and let go while the mouse still moves"""
        self.app()
        for kind in ("hand", "controller"):
            self.stands_for(kind)
            try:
                for pause, to in ((0.03, 300), (0.004, -300)):  # half a second, and a flick back
                    x, y, _, _ = where(BAR, "move")
                    self.go(x, y - 200)
                    time.sleep(0.4)
                    e = len(self.events())
                    self.go(x, y)
                    self.mouse.button(LEFT, True)
                    for i in range(1, 16):
                        self.go(x + to * i / 15, y)
                        time.sleep(pause)
                    self.mouse.button(LEFT, False)
                    until(lambda: [m for m in self.events(e) if m["type"] == "move" and m["phase"] == "end"], "the end")
                    time.sleep(0.2)
                    self.assertNear(where(BAR, "move")[:2], (x + to, y), 16, "the bar under the mouse, " + kind)
            finally:
                self.stands_for("hand")

    def test_34a_press_and_pull_at_once(self):
        """The mouse has hardly come when the button goes down, and it goes on at once: what was under it is held there."""
        self.app()
        before = seen(APP)
        for kind in ("hand", "controller"):
            ctl("view", "type", kind)
            try:
                for rest in (0, 0.05, 0.1):
                    for dx, dy in ((300, -40), (-300, 40)):
                        x, y, _, _ = where(BAR, "move")
                        self.go(W / 2, H * 0.2)
                        time.sleep(0.2)
                        self.drag(x, y, x + dx, y + dy, hold=0, rest=rest)
                        self.assertNear(where(BAR, "move")[:2], (x + dx, y + dy), 16, "%s, %g s" % (kind, rest))
            finally:
                ctl("view", "type", "hand")
        self.assertNear(before["p"], seen(APP)["p"], 0.05, "back at its place")

    def test_35_the_wheel_right_after_the_bar(self):
        """What is still lit is not what the wheel is for."""
        x, y, w, h = self.app()
        before = seen(APP)["p"]
        for gap in (0, 0.03, 0.06, 0.12):
            e = len(self.events())
            self.point(BAR, "move")
            self.go(x - w / 5, y + h / 5)
            time.sleep(gap)
            self.mouse.wheel(-2)
            time.sleep(0.6)
            self.assertNear(self.scrolled(e), (0, 2 * 60), 8, "the wheel %g s after the bar" % gap)
            self.assertNear(seen(APP)["p"], before, 0.001, "the window")

    def test_36_a_small_correction(self):
        """The last few pixels to a button are no trembling: the click is where the mouse is."""
        x, y, w, h = self.app()
        size = seen(APP)
        for off in (2, 4, 8):
            n = len(told(self.rig))
            self.go(x - w / 5, y - h / 5)
            time.sleep(0.4)
            self.go(x - w / 5 + off, y - h / 5)
            self.press()
            until(lambda: "b0-" in self.buttons(n), "the click")
            got = [e for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] == 0]
            self.assertNear((got[0]["x"],), (size["w"] * (0.3 + off / w),), 1.6, "%d pixels to the right" % off)

    def test_40_control_centre(self):
        self.app()
        self.click("dock", "status")
        until(lambda: seen("control"), "the control centre")
        self.click("control", "close")
        until(lambda: not seen("control"), "its end")
        self.keyboard.press("super", "c")
        until(lambda: seen("control"), "the control centre by the keyboard")
        self.keyboard.press("super", "c")
        until(lambda: not seen("control"), "its end by the keyboard")

    def test_41_palm_button(self):
        self.app()
        ctl("view", "palm", "on")
        until(lambda: seen("palm"), "the button")
        self.click("palm")
        until(lambda: seen("library"), "the library")
        ctl("view", "palm", "off")
        until(lambda: not seen("palm"), "the button to go")
        self.click("library", "close")

    def test_41a_everything_else_with_the_palm_raised(self):
        x, y, w, h = self.app()
        ctl("view", "palm", "on")
        try:
            until(lambda: seen("palm"), "the button")
            n, e = len(told(self.rig)), len(self.events())
            px, py, pw, _ = where("palm")
            self.go(px + pw, py)  # beside it, where it does not go away
            time.sleep(0.25)
            self.press()
            until(lambda: self.clicks(n), "the click")
            self.go(x + w / 5, y + h / 5)
            time.sleep(0.25)
            self.mouse.wheel(-2)
            time.sleep(0.5)
            self.assertEqual([c[0] for c in self.clicks(n)], [0])
            self.assertNear(self.scrolled(e), (0, 2 * 60), 8, "the wheel")
            bx, by, _, _ = where(BAR, "move")
            for x0, x1 in ((bx, bx + 200), (bx + 200, bx)):
                self.drag(x0, by, x1, by)
                self.assertNear(where(BAR, "move")[:2], (x1, by), 16, "the bar under the mouse")
            self.assertFalse(seen("library"))
        finally:
            ctl("view", "palm", "off")

    def test_42_controller(self):
        self.app()
        ctl("view", "type", "controller")
        try:
            self.point(APP)
            until(lambda: seen("cursor"), "the cursor")
            self.click("dock", "library")
            until(lambda: seen("library"), "the library")
            self.click("library", "close")
            until(lambda: not seen("library"), "its end")
        finally:
            ctl("view", "type", "hand")

    def test_43_the_head_turns(self):
        self.app()
        x, y, _, _ = where(APP)
        self.go(W / 2, H / 2)
        self.mouse.button(MIDDLE, True)
        for i in range(1, 11):
            self.go(W / 2 + 30 * i, H / 2)
            time.sleep(0.02)
        self.mouse.button(MIDDLE, False)
        time.sleep(0.1)
        self.assertGreater(where(APP)[0], x + 200)  # the head has turned to the left
        self.assertTrue(ctl("recenter").startswith("OK"))
        time.sleep(0.3)
        self.assertNear(where(APP)[:1], (x,), 2, "in front of the user again")
        ctl("view", "look", 0, 0)
        time.sleep(0.1)
        ctl("recenter")

    def test_44_the_wheel_turns_the_head(self):
        self.app()
        self.go(W * 0.1, H * 0.3)  # the wall
        time.sleep(0.2)
        self.mouse.wheel(2)
        self.mouse.wheel(0, 3)
        time.sleep(0.3)
        self.assertIn("head=-9.0,6.0", ctl("view"))

    def test_45_larger_and_back(self):
        self.app()
        self.point("dock", "library")
        small = where("dock", "library")
        ctl("view", "zoom", "toggle")
        time.sleep(0.2)
        large = where("dock", "library")
        self.assertGreater(large[2], 2.5 * small[2])
        self.assertAlmostEqual(large[0], W / 2, delta=8)  # that is where the head looks
        if SHOTS:
            ctl("dump", "view", os.path.join(SHOTS, "larger.ppm"))
        ctl("view", "zoom", "toggle")
        time.sleep(0.2)
        self.assertNear(where("dock", "library"), small, 0.5, "as before")

    def test_46_back_to_where_the_head_was(self):
        self.app()
        ctl("view", "look", 30, 10)
        ctl("view", "zoom", 2)
        ctl("view", "zoom", "toggle")
        self.assertIn("head=30.0,10.0 zoom=1.00", ctl("view"))

    def test_47_a_script_does_not_leave_the_picture(self):
        self.app()
        self.assertEqual(ctl("view", "drag", BAR, "move", "1e300", 0), "OK\n")
        until(lambda: ctl("view", "idle") == "OK\n", "the end")
        self.assertIn(" x=%d.0 " % (W - 1), ctl("view"))
        ctl("recenter")
        time.sleep(0.4)

    def test_48_the_hand_while_something_is_seen_larger(self):
        self.app()
        ctl("view", "look", 10, 5)
        ctl("view", "zoom", "toggle")
        ctl("view", "palm", "on")
        try:
            self.assertIn("head=10.0,5.0 zoom=1.00 palm=1", ctl("view"))
            until(lambda: seen("palm"), "the button")
            where("palm")  # it is in the picture
        finally:
            ctl("view", "palm", "off")

    def test_49_another_size(self):
        """The mouse is where it was on the screen, not where it was in pixels."""
        self.app()
        self.go(W * 0.75, H * 0.25)
        time.sleep(0.1)
        for w, h in ((1280, 800), (W, H)):
            subprocess.run(["swaymsg", "output HEADLESS-1 mode %dx%d" % (w, h)], stdout=subprocess.DEVNULL)
            until(lambda: "size=%dx%d x=%.1f y=%.1f " % (w, h, w * 0.75, h * 0.25) in ctl("view"), "the other size")

    def test_49a_events_are_missing(self):
        """The kernel drops events when nobody reads them for a while. The end of a press may be among them."""
        x, y, w, h = self.app()
        n = len(told(self.rig))
        self.go(x, y)
        time.sleep(0.25)
        self.mouse.button(LEFT, True)
        until(lambda: ctl("view", "idle").startswith("BUSY"), "the pinch")
        self.mouse._events((0, 3, 0), (3, 0, 0))  # SYN_DROPPED, and a remainder that means nothing
        until(lambda: ctl("view", "idle").startswith("OK"), "its end")
        until(lambda: self.buttons(n) == ["b0+", "b0-"], "the click")
        self.assertIn("x=%.1f " % where(APP)[0], ctl("view"))

    def test_50_psl_spaced_starts_again(self):
        self.app()
        before = seen(APP)
        self.rig.kill("spaced")
        self.rig.start("spaced", SPACED)
        after = until(lambda: seen(APP), "the window", 20)
        self.assertNear(before["p"] + before["q"], after["p"] + after["q"], 0.002, "the place of the window")
        until(lambda: seen("dock"), "the dock")
        until(lambda: seen(BAR), "the bar")

    def test_50a_psl_spaced_ends_in_the_middle_of_a_zoom(self):
        """Ctrl is down then, and an application keeps it when nobody releases it: every scrolling would be a zoom."""
        for how in signal.SIGTERM, signal.SIGKILL:
            x, y, w, h = self.app()
            wheel = lambda n: {e["button"] for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] >= 64}
            n = len(told(self.rig))
            self.go(x - w / 5, y + h / 5)
            time.sleep(0.25)
            self.mouse.button(LEFT, True)
            time.sleep(0.1)
            self.mouse.wheel(1)
            until(lambda: wheel(n) == {80}, "the zoom")
            spaced = self.rig.running.pop("spaced")
            spaced.send_signal(how)
            spaced.wait(10)
            self.rig.start("spaced", SPACED)
            until(lambda: seen(APP) and seen("dock"), "the desktop", 20)
            self.mouse.button(LEFT, False)
            time.sleep(0.5)
            n = len(told(self.rig))
            self.go(x + w / 5, y - h / 5)
            time.sleep(0.3)
            self.mouse.wheel(-1)
            until(lambda: wheel(n), "the wheel")
            time.sleep(0.2)
            self.assertEqual(wheel(n), {65}, "a plain one, after signal %d" % how)

    def test_51_the_shell_starts_again(self):
        self.app()
        self.rig.kill("shell")
        until(lambda: not seen("dock"), "the panels to go")
        self.assertTrue(seen(APP))
        self.rig.start("shell", SHELL)
        until(lambda: seen("dock") and seen(BAR), "the panels")

    # things come and go

    def watch(self, name, gone=False, seconds=4):
        """How much is seen of something, over and over, until it is all there (or gone)"""
        got, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            n = nodes().get(name)
            got.append(n["a"] if n and n["visible"] else 0)
            if got[-1] == (0 if gone else 1) and (gone or len(got) > 1):
                break
        return got

    def test_55_a_panel_comes_and_goes_bit_by_bit(self):
        self.app()
        self.click("dock", "library")
        coming = self.watch("library")
        self.assertEqual(coming[-1], 1)
        self.assertEqual(coming, sorted(coming), "more and more of it")
        self.assertTrue([a for a in coming if 0.05 < a < 0.95], "nothing in between: %s" % coming)
        until(lambda: seen(APP)["a"] == 1, "the window")
        x, y, w, h = where(APP)
        shaded = self.colour(self.picture(), x - 0.47 * w, y - 0.45 * h)  # beside the library, or behind it
        self.click("library", "close")
        until(lambda: not seen("library"), "the library to go")
        time.sleep(0.8)
        self.assertNear(self.colour(self.picture(), x - 0.47 * w, y - 0.45 * h), FIELDS[0], 3, "the window is bright again")
        self.assertLess(max(shaded), 0.6 * max(FIELDS[0]), "the window behind the library is dark")

    def test_56_a_window_that_closes_fades(self):
        x, y, w, h = self.app()
        at = x - w / 4, y - h / 4
        self.go(20, 20)
        ctl("shell", "close-window")
        got, gone = [], None
        until(lambda: APP not in nodes() or got.append(self.colour(self.picture(), *at)), "the window to close")
        while gone is None or time.monotonic() < gone + 0.7:  # what is left of it takes 0.3 s
            gone = gone or time.monotonic()
            got.append(self.colour(self.picture(), *at))

        def like(a, b):
            return max(abs(i - j) for i, j in zip(a, b)) < 12
        self.assertFalse(like(got[-1], FIELDS[0]), "it is still there")
        self.assertTrue([c for c in got if not like(c, got[-1]) and not like(c, FIELDS[0])], "nothing in between: %s" % got)

    def test_57_without_animations(self):
        self.app()
        ctl("shell", "set motion 0")
        try:
            self.click("dock", "library")
            self.assertEqual(set(self.watch("library")) - {0}, {1})
            self.click("library", "close")
            self.assertEqual(set(self.watch("library", gone=True)) - {1}, {0})
        finally:
            ctl("shell", "set motion 1")

    # what is around the user, and the picture of the whole view

    def scenery(self, name, v):
        """Chooses it, and how far it is open"""
        ctl("shell", "set environment", name)
        ctl("shell", "set immersion", v)
        until(lambda: "immersion=%.3f " % v in ctl("status"), "the immersion")

    def test_58_the_surroundings(self):
        """As far open as the immersion says, soft at the edge, the room beyond it. They stay where they are when the head turns."""
        x, y, w, h = self.app()
        self.go(20, 20)
        self.addCleanup(self.scenery, "none", 0)
        spots = [(i, j) for i in range(30, W, 60) for j in range(20, H, 45)]
        room, night, parts = {}, {}, set()

        def look(at):
            ctl("view", "look", *at)
            return self.still()

        def check(v, at):
            """Every place is as much of the night and of the room as 6.6 says"""
            got = look(at)
            for i, j in spots:
                d = qrot(euler(*at), ((i - W / 2) / SIZE, UP - j / SIZE, -1))
                angle, want = math.degrees(math.acos(-d[2] / math.hypot(*d))), []
                for row in (-0.1, 0.1):  # the edge may lie on the next row of the picture
                    s = min(max(((99 * v if v <= 0.9 else 89.1 + 909 * (v - 0.9)) - angle + row) / 12, 0), 1)
                    k = s * s * (3 - 2 * s)
                    want.append(mean([blend(a, b, k) for a, b in zip(self.pixels(night[at], i, j), self.pixels(room[at], i, j))]))
                parts.add(0 if k == 0 else 2 if k == 1 else 1)
                c = self.colour(got, i, j)
                self.assertTrue(all(min(a, b) - 1.5 <= m <= max(a, b) + 1.5 for m, a, b in zip(c, *want)),
                                "%g, looking to %s, at %d %d, %.3f of it: %s, not from %s to %s" % (v, at, i, j, k, c, *want))

        looks = ((40, -10), (-25, 20), (0, 0))
        for at in looks:
            room[at] = look(at)
        self.scenery("night", 1)
        until(lambda: max(self.colour(self.picture(), 1500, 100)) < 0.6 * max(self.colour(room[0, 0], 1500, 100)), "the night", 60)
        for at in looks:
            night[at] = look(at)
            self.assertGreater(sum(self.colour(night[at], *p) != self.colour(room[at], *p) for p in spots), len(spots) / 2)
        self.assertNear(self.colour(night[0, 0], x - w / 4, y - h / 4), FIELDS[0], 3, "the window in front of it")
        for v in (0.95, 0.3, 0.5):
            self.scenery("night", v)
            for at in looks:
                check(v, at)
        self.assertEqual(parts, {0, 1, 2})  # beyond the edge, in it, inside
        # The crown closes it a little, and while the user looks at the room there is nothing of it
        ctl("crown", -0.1)
        until(lambda: seen("immersion"), "the scale")
        until(lambda: not seen("immersion"), "its end")
        v = float(re.search(r"immersion=([\d.]+)", ctl("status")).group(1))
        self.assertLess(v, 0.45)
        check(v, (0, 0))
        inside = self.colour(self.picture(), 1440, 200)
        self.assertNotEqual(inside, self.colour(room[0, 0], 1440, 200))
        ctl("room", "on")
        until(lambda: self.colour(self.picture(), 1440, 200) == self.colour(room[0, 0], 1440, 200), "the room")
        ctl("room", "off")
        until(lambda: self.colour(self.picture(), 1440, 200) == inside, "the night again")
        self.scenery("none", 0)
        until(lambda: self.colour(self.picture(), 1440, 200) == self.colour(room[0, 0], 1440, 200), "the room")

    def stand_in(self):
        """Somebody else in the place of psl-shell, until the test is over"""
        self.rig.kill("shell")
        self.addCleanup(until, lambda: seen("dock"), "the dock")
        self.addCleanup(self.rig.start, "shell", SHELL)
        until(lambda: not seen("dock"), "the panels to go")
        client = Client()
        self.addCleanup(client.s.close)
        return client

    def photo(self, path):
        with open(path, "rb") as f:
            self.assertEqual(f.readline() + f.readline() + f.readline(), b"P6\n2048 1536\n255\n")
            picture = f.read()
        self.assertEqual(len(picture), 3 * 2048 * 1536)
        return picture

    def test_59_the_picture_of_the_view(self):
        """The same as on the screen, but always 90 degrees, and without what only helps to point"""
        self.app()
        self.go(20, 20)
        room = self.still()
        client, path, eye, pink = self.stand_in(), self.rig.path("photo.ppm"), euler(10, -8), (255, 0, 255)

        def both(d):
            """Where something in this direction is on the screen and in the picture"""
            x, y, z = qrot((-eye[0], -eye[1], -eye[2], eye[3]), d)
            return (W / 2 - SIZE * x / z, SIZE * (UP + y / z)), (1024 - 1024 * x / z, 768 + 1024 * y / z)

        def spot(name, x=0.5, y=0.5):
            """The direction of a place on a node"""
            n = seen(name)
            return sub(add(n["p"], qrot(n["q"], ((x - 0.5) * n["w_m"], (0.5 - y) * n["h_m"], 0))), (0, 1.6, 0))

        def compare(*names):
            screen = self.still()
            self.assertEqual(client.picture(path), {"file": path, "ok": "1", "w": "2048", "h": "1536"})
            picture = self.photo(path)
            for name in names:
                for x, y in ((x, y) for x in (0.05, 0.3, 0.7, 0.95) for y in (0.1, 0.35, 0.8)):
                    a, b = both(spot(name, x, y))
                    self.assertNear(self.colour(picture, *b, 2048), self.colour(screen, *a), 3, "%s, at %g %g" % (name, x, y))
            # One of them shows more of what is around the user than the other one: compare what is wide
            for x, y in ((-0.75, 0.3), (0.3, 0.51), (-0.8, -0.3), (0.65, -0.5), (0.92, 0.1)):
                a, b = both(qrot(eye, (x, y, -1)))
                self.assertNear(self.colour(picture, *b, 2048, 20), self.colour(screen, *a, W, 14), 3, "behind it all, at %g %g" % (x, y))
            return screen, picture

        def left_out(*names):
            """They are on the screen, but not in the picture"""
            until(lambda: all(map(seen, names)), "all of " + " ".join(names))
            screen, picture = compare(APP, "glass")
            for name in names:
                a, b = both(spot(name))
                self.assertNear(self.colour(screen, *a), pink, 3, name)
                self.assertGreater(max(abs(i - j) for i, j in zip(self.colour(picture, *b, 2048), pink)), 100, name)
            return screen

        def edge(picture):
            """Where the window begins on the left, from its brightness: what is beside it is black. And where it should."""
            (x0, y0), (x1, y1), (x, y) = (both(spot(APP, *at))[1] for at in ((0, 0.1), (0, 0.2), (0.2, 0.15)))
            row = picture[3 * 2048 * int(y):][:3 * int(x)]
            return int(x) - sum(light(row[::3])) / light(row[-3:])[0], x0 + (int(y) + 0.5 - y0) * (x1 - x0) / (y1 - y0)

        ctl("view", "look", 10, -8)
        client.say("immersion", ("value", 0.5))
        until(lambda: max(self.colour(self.picture(), 60, 60)) < 0.9 * max(self.colour(room, 60, 60)), "a darker room")
        compare(APP)
        client.say("immersion", ("value", 1))
        until(lambda: self.colour(self.picture(), 60, 60) == (0, 0, 0), "the dark")
        _, picture = compare(APP)
        self.assertAlmostEqual(*edge(picture), delta=0.3)
        self.assertEqual(self.colour(picture, *both(spot(APP, 0.002, 0.004))[1], 2048), (0, 0, 0), "the corner is not round")
        # Something that is on its way to another place is where it is drawn, not yet where the rules have it already
        begin = edge(picture)[1]
        client.say("set", ("window_size", "small"))
        self.assertEqual(client.picture(path)["ok"], "1")
        got, end = edge(self.photo(path))
        self.assertGreater(end - begin, 30)
        self.assertLess(got - begin, 0.2 * (end - begin))
        client.say("set", ("window_size", "large"))
        # Behind this panel the windows are further away, and dark
        client.show("glass", "library", 500, 300, (40, 30, 100, 128))
        until(lambda: seen("glass"), "the panel")
        _, picture = compare(APP, "glass")
        self.assertAlmostEqual(*edge(picture), delta=0.3)
        self.assertGreater(edge(picture)[1], begin + 5)
        # What only helps to point is left out
        client.say("set", ("environment", "clouds"))
        client.say("immersion", ("value", 0.45))
        until(lambda: max(self.colour(self.picture(), 60, 60)) > 0, "the clouds", 60)
        for name, kind, w, h in ("told", "toast", 40, 24), ("dot", "cursor", 16, 16), ("knob", "corner", 32, 32), ("hand", "palm", 96, 72):
            client.show(name, kind, w, h, (255, 0, 255, 255))
        self.addCleanup(ctl, "view", "type", "hand")
        self.addCleanup(ctl, "view", "palm", "off")
        ctl("view", "palm", "on")  # the eyes look at it then
        left_out("told", "hand")
        ctl("view", "palm", "off")
        ctl("view", "type", "controller")
        self.go(*where(APP, "@3")[:2])
        screen = left_out("told", "dot", "knob")
        client.say("set", ("motion", 0))  # then it is their pictures that are dark
        time.sleep(0.2)
        compare(APP, "glass")
        client.say("set", ("motion", 1))
        if SHOTS:
            shutil.copy(path, os.path.join(SHOTS, "photo.ppm"))
        # A window that is held can be seen through
        bright, corner = self.colour(screen, *both(spot(APP, 0.1, 0.2))[0]), where(APP, "@3")[:2]
        self.addCleanup(self.mouse.button, LEFT, False)
        self.mouse.button(LEFT, True)
        time.sleep(0.2)
        self.go(corner[0] + 40, corner[1] + 25)
        until(lambda: seen(APP)["a"] < 0.8, "the window to become clear")
        screen, _ = compare(APP)
        self.assertNotEqual(self.colour(screen, *both(spot(APP, 0.1, 0.2))[0]), bright)
        self.go(*corner)
        time.sleep(0.3)
        self.mouse.button(LEFT, False)
        # Of a panel that is gone the last picture still fades. It is not in there, either
        client.show("loud", "volume", 200, 60, (255, 0, 255, 255))
        until(lambda: seen("loud") and seen("loud")["a"] == 1 and seen(APP)["a"] == 1, "the panel")
        a, b = both(spot("loud"))
        self.assertNear(self.colour(self.picture(), *a), pink, 3, "the panel on the screen")
        client.say("drop", ("id", "loud"))
        self.assertEqual(client.picture(path)["ok"], "1")
        self.assertGreater(max(abs(i - j) for i, j in zip(self.colour(self.photo(path), *b, 2048), pink)), 100, "one that is gone")

    def test_59a_one_picture_at_a_time(self):
        self.app()
        client, folder = self.stand_in(), self.rig.path("pictures")
        os.mkdir(folder)
        first, second = os.path.join(folder, "a view, 100%.ppm"), os.path.join(folder, "二.ppm")
        # The answer to the second one does not wait for the first one
        client.say("picture", ("file", first))
        self.assertEqual(client.picture(second), {"file": second, "ok": "0", "w": "0", "h": "0", "why": "busy"})
        self.assertEqual(client.hear("picture"), {"file": first, "ok": "1", "w": "2048", "h": "1536"})
        self.assertEqual(os.listdir(folder), [os.path.basename(first)])
        self.photo(first)
        for bad in (os.path.join(folder, "no", "such.ppm"), folder, ""):
            self.assertEqual(client.picture(bad), {"file": bad, "ok": "0", "w": "0", "h": "0", "why": "write"})
        # Whoever has asked is gone before it is finished. The next one can ask again
        client.say("picture", ("file", second))
        self.assertEqual(client.picture(first)["why"], "busy")
        client.s.close()
        client = Client()
        self.addCleanup(client.s.close)
        until(lambda: os.path.exists(second), "the picture")
        time.sleep(0.2)  # it has its name a moment before it is finished
        self.photo(second)
        os.remove(first)
        client.say("picture", ("file", first))
        while client.hear("picture")["file"] != first:
            pass
        self.photo(first)
        # psl-spaced ends while it makes one: that one is whole, and nothing else is left
        os.remove(second)
        client.say("picture", ("file", second))
        self.assertEqual(client.picture(first)["why"], "busy")
        spaced = self.rig.running.pop("spaced")
        spaced.terminate()
        self.assertEqual(spaced.wait(10), 0)
        self.photo(second)
        self.assertEqual(sorted(os.listdir(folder)), sorted(map(os.path.basename, (first, second))))
        self.rig.start("spaced", SPACED)
        until(lambda: seen(APP), "the window", 20)

    def test_59b_the_view_without_a_runtime(self):
        """As with a headset, but there is no runtime, no head and no psl-shell yet"""
        folder, path = self.rig.path("other"), self.rig.path("nothing.ppm")
        os.mkdir(folder, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("PSL_SPACED_VIEW", "PSL_SPACED_VIEW_MOUSE", "PSL_SPACED_EVENTS")}
        env.update(XDG_RUNTIME_DIR=folder, WAYLAND_DISPLAY=os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"]))

        def ask(*argv):
            return ctl("--socket", folder + "/psl-desktop/control.sock", *argv)
        with open(self.rig.path("other.log"), "w") as log:
            p = subprocess.Popen([SPACED], env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            until(lambda: ask("status").startswith("OK"), "the second psl-spaced")
            self.assertEqual(ask("dump", "view", path), "OK 2048x1536\n")
            self.assertFalse(any(self.photo(path)), "it is not black")
            self.assertRegex(ask("dump", "view", self.rig.path("no/such.ppm")), r"^ERR .*\(write\): No such file")
            self.assertEqual(ask("dump", "view", path), "OK 2048x1536\n")
        finally:
            p.terminate()
            self.assertEqual(p.wait(10), 0)

    def test_59c_a_place_without_a_window(self):
        """An application has closed its window, and what is left is a black output. The last picture of the window stays for
        a moment, longer when psl-shell says that another window may come. A picture of the view waits until that is over."""
        x, y, w, h = self.app()
        at, path = (x - w / 4, y - h / 4), self.rig.path("place.ppm")

        def tidy():
            with open(self.rig.path("rt/psl-desktop/shell-apps")) as f:
                return APP not in nodes() and not f.read()
        self.addCleanup(until, tidy, "psl-shell to take the place away")
        client = self.stand_in()

        def closes(*words):
            """Its program ends, and this is said. Returns when that was"""
            self.assertEqual(subprocess.run(["pkill", "-f", "foot --title Probe"]).returncode, 0)
            if words:
                client.say("win", ("id", APP), ("do", *words))
            return time.monotonic()

        def bright():
            return max(abs(a - b) for a, b in zip(self.colour(self.picture(), *at), FIELDS[0])) < 12

        def opens():
            n = len(told(self.rig))
            subprocess.run(["swaymsg", "workspace desk-%s; exec foot --title Probe -e python3 -B %s/probe.py %s" % (
                APP, HERE, self.rig.path("probe.jsonl"))], stdout=subprocess.DEVNULL, check=True)
            until(lambda: len(told(self.rig)) > n, "another window")
        until(bright, "the window behind nothing")
        begin = closes()
        until(lambda: not bright(), "the last picture to go")
        self.assertTrue(0.9 < time.monotonic() - begin < 2.5, "it stayed for %.2f s" % (time.monotonic() - begin))
        self.assertEqual(self.colour(self.picture(), *at), (0, 0, 0))
        # A program shows a picture of itself while it starts, and then its window
        opens()
        until(bright, "the picture of the new one")
        begin = closes("vacant")
        while time.monotonic() < begin + 2:
            self.assertTrue(bright(), "after %.2f s" % (time.monotonic() - begin))
        opens()
        while time.monotonic() < begin + 4.5:  # a terminal is there a moment before what it shows, but it is not black
            self.assertGreater(max(self.colour(self.picture(), *at)), 30, "after %.2f s" % (time.monotonic() - begin))
        self.assertTrue(bright())
        # The picture of the view has the same as what is seen afterwards, not a black window that nobody has seen yet
        begin = closes("vacant")
        time.sleep(0.3)
        client.say("picture", ("file", path))
        self.assertEqual(client.picture(path + "2")["why"], "busy")
        self.assertEqual(client.hear("picture")["ok"], "1")
        self.assertTrue(2.8 < time.monotonic() - begin < 5, "it came after %.2f s" % (time.monotonic() - begin))
        self.assertFalse(bright())
        there = 1024 + 1024 * (at[0] - W / 2) / SIZE, 768 + 1024 * (at[1] / SIZE - UP)
        self.assertEqual(self.colour(self.photo(path), *there, 2048), (0, 0, 0))

    def test_60_the_window_closes(self):
        self.app()
        self.click(BAR, "close")
        until(lambda: APP not in nodes(), "the window to close")

        def outputs():
            return re.findall(r"^Output (\S+)", subprocess.run(["swaymsg", "-p", "-t", "get_outputs"], stdout=subprocess.PIPE, text=True).stdout, re.M)
        until(lambda: outputs() == ["HEADLESS-1"], "its output to go")


if __name__ == "__main__":
    unittest.main()
