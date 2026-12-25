# SPDX-License-Identifier: BSL-1.0
"""The whole desktop on an ordinary screen (src/psl-spaced/view.h): a real compositor, psl-spaced, psl-shell, psl-desktopctl
and an application, without a headset, a runtime and a recording. A mouse and a keyboard do what somebody does who works on
the desktop in the debugging mode of the simulator. Four or five minutes.

    python3 -B test_view.py [-v] [name of a test]

The package psl-desktop has to be installed, and sway, foot, dbus. PSL_SPACED and PSL_SHELL: other programs than the
installed ones. PSL_VIEW_SHOTS: a folder for pictures of what can be seen after each test. When something goes wrong, the end
of what the programs have said is printed, and the folder they have worked in stays (PSL_VIEW_KEEP=1: always).
"""
import contextlib, json, math, os, re, shutil, signal, socket, struct, subprocess, sys, tempfile, time, unittest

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
UP, DOWN = math.tan(math.radians(29.5)), math.tan(math.radians(48))  # what is seen above and below the horizon, 1 m away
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
    """A session as systemd starts it, in a folder of its own. apps: name -> red, green and blue of its window; first_use: it
    begins with that (6.10)"""

    def __init__(self, apps, first_use):
        self.first_use = first_use
        self.dir = tempfile.mkdtemp(prefix="psl-view-")
        rt, home = self.path("rt"), self.path("home")
        os.mkdir(rt, 0o700)
        os.makedirs(home + "/.local/share/applications")
        self.write("home/.local/share/applications/%s.desktop" % APP, "[Desktop Entry]\nType=Application\nName=Probe\nIcon=utilities-terminal\n"
                   "Exec=foot --title Probe -e python3 -B %s/probe.py %s\n" % (HERE, self.path("probe.jsonl")))
        if apps:
            os.makedirs(home + "/.config/psl-desktop")
            self.write("colour.sh", "trap : WINCH\nwhile printf '\\033[48;2;%s;%s;%sm\\033[2J\\033[?25l' \"$@\"; do sleep 1000 & wait; done\n")
            self.write("home/.config/psl-desktop/launcher.conf", "".join("%s|560x400|0.6|foot --title 'Window %s' sh %s %d %d %d\n" % (
                id, id, self.path("colour.sh"), *rgb) for id, rgb in apps.items()))
        self.write("shell.conf", "first=%s\ndock=%s\nlanguage=en\nsetup=%d\n" % (APP, APP, first_use))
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
            until(lambda: seen("setup" if self.first_use else "dock"), "the shell")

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
        try:
            self.s.connect(os.environ["XDG_RUNTIME_DIR"] + "/psl-desktop/shell.sock")
        except OSError:
            self.s.close()
            raise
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


def until(test, what, seconds=15, every=0.03):
    end = time.monotonic() + seconds
    while True:
        got = test()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError("waited %g s for %s" % (seconds, what))
        time.sleep(every)


def frames():
    """How many pictures psl-spaced has made; -1: it is not there"""
    found = re.search(r" frames=(\d+) ", ctl("status"))
    return int(found[1]) if found else -1


def drawn():
    """One more picture is made from now on: what has just changed is in it, and in the files (8.9)"""
    n = frames()
    until(lambda: frames() > n, "a picture")


def surroundings():
    """What psl-spaced says about what is around the user. Without a program that asks: some look again and again, to miss nothing."""
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(os.environ["XDG_RUNTIME_DIR"] + "/psl-desktop/control.sock")
        s.sendall(b"status\n")
        status = b"".join(iter(lambda: s.recv(65536), b"")).decode()
    return dict(p.split("=") for p in re.search(r"^surroundings (.*)$", status, re.M)[1].split())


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
    apps = {}  # more applications
    first_use = False

    @classmethod
    def setUpClass(cls):
        cls.failed = True  # until all of this has worked
        cls.rig = Rig(cls.apps, cls.first_use)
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
        drawn()  # else what the test opens comes up in front of where the head was

    def tearDown(self):
        self.shot("")

    def shot(self, suffix):
        """For somebody who looks at it"""
        if SHOTS:
            if suffix:
                self.still()
            ctl("dump", "view", os.path.join(SHOTS, self.id().split(".")[-1] + suffix + ".ppm"))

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

    def pull(self, x0, y0, x1, y1, hold=0.05, rest=0.2):
        """The button is still down at the end."""
        self.go(x0, y0)
        time.sleep(rest)
        self.mouse.button(LEFT, True)
        time.sleep(hold)
        for i in range(1, 21):
            self.go(x0 + (x1 - x0) * i / 20, y0 + (y1 - y0) * i / 20)
            time.sleep(0.02)

    def drag(self, x0, y0, x1, y1, hold=0.05, rest=0.2):
        self.pull(x0, y0, x1, y1, hold, rest)
        time.sleep(0.15)
        self.mouse.button(LEFT, False)
        time.sleep(0.1)

    # what there is

    def ours(self, command):
        """The programs of this session with this in their command line. Another one on the same machine has another home."""
        def mine(pid):
            try:
                with open("/proc/%s/environ" % pid, "rb") as f:
                    return ("HOME=" + self.rig.path("home")).encode() in f.read().split(b"\0")
            except OSError:
                return False
        found = subprocess.run(["pgrep", "-f", command], stdout=subprocess.PIPE, text=True).stdout
        return [pid for pid in found.split() if mine(pid)]

    def reaped(self):
        """Nothing is left of a window that was there, or the next one would get another name."""
        until(lambda: not self.ours("psl-desktopctl reap"), "the end of the last one")
        time.sleep(0.3)

    def app(self):
        """The application is open, stands in front of the user and nothing else is in the way"""
        if APP not in nodes():
            self.reaped()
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
        if seen("keyboard"):  # it goes by itself when the application has just begun: probe.py says that it takes no text
            ctl("shell", "close keyboard")
            until(lambda: not seen("keyboard"), "the end of the keyboard")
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

    def computed(self, scenery, shows=None):
        """The picture of it is there. The threads that compute it stand back behind everything else that runs (6.6): that takes long
        when the machine is busy, but it goes on. shows: until then so much is seen of the one before it"""
        def used():
            """Their time so far"""
            ticks, tasks = 0, "/proc/%d/task" % self.rig.running["spaced"].pid
            for t in os.listdir(tasks):
                with contextlib.suppress(OSError), open("%s/%s/stat" % (tasks, t)) as f:  # it may just have ended
                    stat = f.read().rsplit(")", 1)[1].split()
                    ticks += int(stat[11]) if stat[16] == "10" else 0
            return ticks
        until(lambda: surroundings()["scenery"] == scenery, scenery)
        before, since = -1, 0
        while True:
            now = used()
            if now > before:
                before, since = now, time.monotonic()
            self.assertLess(time.monotonic() - since, 30, "nobody computes it")
            for _ in range(50):
                state = surroundings()
                if state["ready"] == "1":
                    return
                self.assertIn(shows, (None, float(state["seen"])))
                time.sleep(0.005)  # what comes next begins at once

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

    def test_23a_the_wheel_when_pictures_take_long(self):
        """No step of it is lost. A pull takes three of them: the hand closes, begins to move, goes the way. Before that something else may
        still be lit, and the other hand comes a moment after the button has gone down (5.6)."""
        x, y, w, h = self.app()
        spaced = self.rig.running["spaced"]
        self.addCleanup(spaced.send_signal, signal.SIGCONT)
        self.addCleanup(self.mouse.button, LEFT, False)

        def slowly(n):
            for _ in range(n):
                spaced.send_signal(signal.SIGSTOP)
                time.sleep(0.15)
                spaced.send_signal(signal.SIGCONT)
                time.sleep(0.005)
        n = len(self.events())
        for _ in range(4):
            self.point(BAR, "move")
            self.go(x - w / 5, y + h / 5)
            for _ in range(2):
                self.mouse.wheel(-1)
                slowly(7)
        until(lambda: self.scrolled(n)[1] > 7.5 * 60, "all of it")
        time.sleep(0.4)
        self.assertNear(self.scrolled(n), (0, 8 * 60), 8, "all steps of the wheel and nothing else")
        n = len(told(self.rig))
        zoom = lambda: [e["button"] for e in told(self.rig, n) if e["type"] == "mouse" and e["button"] >= 64]
        self.mouse.button(LEFT, True)
        time.sleep(0.03)
        self.mouse.wheel(1)
        time.sleep(0.03)  # it has seen that before a picture takes long; more than one, and the other hand would be too late (5.6)
        slowly(1)
        until(zoom, "the zoom")
        self.mouse.button(LEFT, False)
        time.sleep(0.4)
        self.assertEqual(zoom(), [80] * 3)  # the terminal makes three steps of each

    def test_23b_the_mouse_goes_on_right_after_the_wheel(self):
        """The wheel is for what the mouse was at, although it has left that before there is a picture (8.7)."""
        x, y, w, h = self.app()
        spaced = self.rig.running["spaced"]
        self.addCleanup(spaced.send_signal, signal.SIGCONT)
        self.addCleanup(self.mouse.button, LEFT, False)
        text, bar, nothing = (x - w / 5, y + h / 5), where(BAR, "move")[:2], (30, 60)

        def between_two_pictures(begin, *does, rest=0.4):
            """The mouse has been at begin for a while. A number is a step of the wheel, a pair a place, None the button."""
            self.go(*begin)
            time.sleep(rest)
            n = len(self.events())
            spaced.send_signal(signal.SIGSTOP)
            for what in does:
                if what is None:
                    self.mouse.button(LEFT, True)
                elif isinstance(what, int):
                    self.mouse.wheel(what)
                else:
                    self.go(*what)
            spaced.send_signal(signal.SIGCONT)
            return n
        for steps, *does in ((1, text, -1, bar), (1, bar, text, -1, bar), (2, text, -1, bar, text, -1, bar), (1, text, -1, nothing)):
            n = between_two_pictures(*does)
            until(lambda: self.scrolled(n)[1] > (steps - 0.5) * 60, "the wheel")
            time.sleep(0.4)
            self.assertNear(self.scrolled(n), (0, steps * 60), 8, "all steps of the wheel and nothing else")
            self.assertIn(" head=0.0,0.0 ", ctl("view"), "it was not for where the mouse is now")
        for begun in (False, True):  # the other hand comes before what is held is pulled (5.6)
            self.go(*text)
            time.sleep(0.4)
            if begun:
                self.mouse.button(LEFT, True)
                time.sleep(0.05)
            n = between_two_pictures(text, *(() if begun else (None,)), 1, (x, y), rest=0.15)  # half a second after the first one it is too late
            until(lambda: self.last("zoom").get("phase") == "move", "the other hand")
            time.sleep(0.4)
            self.mouse.button(LEFT, False)
            until(lambda: self.last("zoom").get("phase") == "end", "the end")
            self.assertEqual([e["do"] for e in self.events(n) if e["type"] == "pointer" and e["do"] != "move"], ["larger"])

    def test_23c_the_wheel_turns_back(self):
        """While what it has pulled is still held: that goes back as far, to the place where it was if need be."""
        x, y, w, h = self.app()
        self.go(x - w / 5, y + h / 5)
        for steps in (-1, 1), (-2, 3, -1), (3, -5), (1, -1, -1):
            time.sleep(0.4)
            n = len(self.events())
            for step in steps:
                self.mouse.wheel(step)
                time.sleep(0.06)  # less than the rest that ends it
            time.sleep(0.6)
            self.assertNear(self.scrolled(n), (0, -60 * sum(steps)), 8, "as far as the wheel has gone, %s" % (steps,))

    def test_23d_the_wheel_while_something_is_moved(self):
        """What is held stays under the mouse and is let go with the button, however slow the pictures are and however much the wheel turns
        meanwhile (8.7)."""
        self.app()
        spaced = self.rig.running["spaced"]
        self.addCleanup(spaced.send_signal, signal.SIGCONT)
        self.addCleanup(self.mouse.button, LEFT, False)
        before = seen(APP)["p"]
        for way in 1, -1:
            n = len(self.events())
            x, y = self.point(BAR, "move")
            self.mouse.button(LEFT, True)
            time.sleep(0.2)
            for i in range(20):
                spaced.send_signal(signal.SIGSTOP)
                for k in range(6):
                    x += 2 * way
                    self.go(x, y)
                    self.mouse.wheel(-1 if k % 2 else 1)
                time.sleep(0.08)
                spaced.send_signal(signal.SIGCONT)
                time.sleep(0.005)
            self.mouse.button(LEFT, False)
            begin = time.monotonic()
            until(lambda: [e for e in self.events(n) if e["type"] == "move" and e["phase"] == "end"], "the end")
            self.assertLess(time.monotonic() - begin, 0.8, "s until it is let go")
            time.sleep(0.3)
            self.assertNear(where(BAR, "move")[:2], (x, y), 16, "the bar under the mouse")
        self.assertNear(before, seen(APP)["p"], 0.05, "back at its place")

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
        for there in False, True:  # the menu of the bar is not under the keyboard: into the focus view, and out of it
            self.click(BAR, "move")
            until(lambda: seen("menu"), "the menu")
            self.shot("menu")
            self.click("menu", "item:2")
            until(lambda: bool(seen("dock")) == there, "the focus view" if not there else "its end")
        ctl("view", "look", 0, -10)  # it has come down with the window and has stayed there (3.8): the last row is below the picture
        self.click("keyboard", "hide")
        until(lambda: not seen("keyboard"), "the end of the keyboard")
        ctl("view", "look", 0, 0)

    def test_27a_the_menu_of_the_bar_above_the_keyboard(self):
        """Every line of it can be clicked"""
        self.app()
        self.keyboard.press("super", "k")
        until(lambda: seen("keyboard"), "the keyboard")
        self.still()
        self.click(BAR, "move")
        until(lambda: seen("menu"), "the menu")
        self.still()
        self.shot("menu")
        self.click("menu", [r[0] for r in seen("menu")["regions"] if r[0].startswith("item:")][-1])
        until(lambda: nodes()[APP]["min"], "it to be minimised")
        self.keyboard.press("super", "k")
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

    def test_28b_what_is_no_step_for_what_is_held(self):
        """The wheel that a finger turns by mistake in a click, and that of a trackpad that runs on from before the button went down (8.7)"""
        x, y, w, h = self.app()
        before = seen(APP)["p"]
        nothing = lambda n: self.assertFalse([e for e in self.events(n) if e["type"] in ("move", "zoom")])

        def menu(n):
            until(lambda: seen("menu"), "the menu of the bar")
            time.sleep(0.3)
            nothing(n)
            self.go(x - w / 4, y - h / 4)
            time.sleep(0.4)
            self.press()
            until(lambda: not seen("menu"), "the end of the menu")

        n = len(self.events())
        self.go(x - w / 4, y - h / 4)
        time.sleep(0.4)
        self.mouse.button(LEFT, True)
        time.sleep(0.02)
        self.mouse.wheel(1)
        self.go(x - w / 4 + 1, y - h / 4)
        time.sleep(0.02)
        self.mouse.button(LEFT, False)
        until(lambda: [e for e in self.events(n) if e["type"] == "click"], "the click into the window")
        time.sleep(0.5)
        nothing(n)
        self.assertNear(self.scrolled(n), (0, 0), 0.001, "and it has scrolled nothing")
        for seconds in 0.05, 0.25:  # of the bar as well: that is its menu (9.6)
            n = len(self.events())
            self.mouse.wheel(-1)
            self.go(*where(BAR, "move")[:2])
            time.sleep(0.02)
            self.mouse.button(LEFT, True)
            for _ in range(2):
                time.sleep(seconds / 2)
                self.mouse.wheel(-1)
            self.mouse.button(LEFT, False)
            menu(n)
        time.sleep(0.4)
        n = len(self.events())  # it runs on for longer, and all of that waits for the end of a long pinch: it has not stood still
        self.mouse.button(RIGHT, True)
        time.sleep(0.05)
        self.mouse.button(RIGHT, False)
        self.mouse.wheel(-1)
        self.go(*where(BAR, "move")[:2])
        self.mouse.button(LEFT, True)
        for _ in range(9):
            time.sleep(0.05)
            self.mouse.wheel(-1)
        self.mouse.button(LEFT, False)
        menu(n)
        self.assertEqual(seen(APP)["p"], before)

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

    def test_30a_what_is_at_the_sides_of_the_icon(self):
        """9.6: nothing, until somebody looks there. Then a red cross at the left and a dark line at the right, on light ground"""
        self.app()
        x, y, w, _ = where(BAR, "move")
        dp = w / 96
        self.go(x, y - 200)
        rest = self.still()
        self.point(BAR, "move")
        looked = self.still()
        for side in -1, 1:
            at = x + side * 60 * dp
            room, disc = (self.colour(p, at, y - 9 * dp, r=1) for p in (rest, looked))
            self.assertGreater(min(disc), max(room) + 20, side)
            for c in self.pixels(rest, at, y):
                self.assertNear(c, room, 12, "there was only the room")
            sign = self.pixels(looked, at, y)  # its lines are thin
            red, dark = max(r - max(g, b) for r, g, b in sign), min(max(c) for c in sign)
            self.assertTrue(red > 40 if side < 0 else red < 20 and dark < min(disc) - 25, (side, red, dark, disc))

    def held_off(self, *steps, rest=0.3):
        """The bar of the window is held and the wheel turns. How far that goes away, and what the rules have made of it"""
        head, n = (0, 1.6, 0), len(self.events())
        far = math.dist(seen(APP)["p"], head)
        self.point(BAR, "move")
        self.mouse.button(LEFT, True)
        time.sleep(0.3)
        for step in steps:
            self.mouse.wheel(step)
            time.sleep(min(rest, 0.05))
        time.sleep(rest)
        self.mouse.button(LEFT, False)
        until(lambda: [e for e in self.events(n) if e["type"] == "up"], "the end")
        return math.dist(seen(APP)["p"], head) - far, [e["type"] for e in self.events(n) if e["type"] in ("click", "move")]

    def test_31_the_wheel_brings_a_window_near(self):
        """By as much as it has turned, also when that is only one step, and when the button comes up at once (8.7)"""
        self.app()
        before = seen(APP)
        for rest in 0.3, 0:
            for steps in (-1, -1, -1), (1, 1, 1), (-1,), (1,), (2, -1), (-3, 2):
                way, does = self.held_off(*steps, rest=rest)
                self.assertAlmostEqual(way, 0.094 * sum(steps), delta=0.03, msg="%s, %s" % (steps, rest))  # the bar goes 0.1 m
                self.assertNotIn("click", does, "%s, %s" % (steps, rest))
        self.assertNear(before["p"], seen(APP)["p"], 0.05, "back at its place")

    def test_31b_no_nearer_than_that(self):
        """There a window stays under the mouse, and what the wheel has turned beyond that is forgotten (3.2, 8.7)."""
        self.app()
        head, before = (0, 1.6, 0), seen(APP)["p"]
        away = lambda: math.dist(seen(APP)["p"], head)
        self.addCleanup(self.mouse.button, LEFT, False)
        x, y = self.point(BAR, "move")
        self.mouse.button(LEFT, True)
        time.sleep(0.2)
        for _ in range(24):
            self.mouse.wheel(-1)
            time.sleep(0.03)
        self.mouse.wheel(-200)  # a wheel that spins
        time.sleep(0.5)
        near = away()
        self.assertAlmostEqual(near, 0.4, delta=0.03)
        self.assertNear(where(BAR, "move")[:2], (x, y), 4, "the bar under the mouse")
        for step in range(1, 4):
            self.mouse.wheel(1)
            time.sleep(0.5)
            self.assertAlmostEqual(away() - near, 0.094 * step, delta=0.03, msg="step %d back" % step)
        self.mouse.wheel(round((math.dist(before, head) - away()) / 0.094))
        time.sleep(0.8)
        self.mouse.button(LEFT, False)
        until(lambda: self.last("move").get("phase") == "end", "the end")
        self.assertNear(before, seen(APP)["p"], 0.08, "back at its place")

    def test_31c_the_wheel_is_the_stick_of_a_controller(self):
        """It pushes for as long as it turns (3.2, 8.7), up and down but not to a side, and in a click it does not count."""
        x, y, w, h = self.app()
        away = lambda: math.dist(seen(APP)["p"], (0, 1.6, 0))
        self.stands_for("controller")
        self.addCleanup(self.stands_for, "hand")
        self.addCleanup(self.mouse.button, LEFT, False)
        for up in 1, -1:
            far = away()
            self.point(BAR, "move")
            self.mouse.button(LEFT, True)
            time.sleep(0.3)
            for _ in range(8):
                self.mouse.wheel(up)
                time.sleep(0.02)
                self.mouse.wheel(0, 1)  # fingers do not go straight
                time.sleep(0.02)
            time.sleep(0.4)
            self.mouse.button(LEFT, False)
            until(lambda: self.last("move").get("phase") == "end", "the end")
            self.assertGreater((away() - far) * up, 0.3)
            time.sleep(0.3)
        far = away()
        self.point(BAR, "move")
        self.mouse.button(LEFT, True)
        time.sleep(0.3)
        self.mouse.wheel(1)
        for _ in range(20):  # and with these it does not go on
            time.sleep(0.04)
            self.mouse.wheel(0, 1)
        self.mouse.button(LEFT, False)
        until(lambda: self.last("move").get("phase") == "end", "the end")
        way = away() - far
        self.assertTrue(0.1 < way < 1, way)
        time.sleep(0.3)
        stands, n = seen(APP)["p"], len(self.events())
        self.point(BAR, "move")
        self.mouse.button(LEFT, True)
        time.sleep(0.02)
        self.mouse.wheel(1)
        time.sleep(0.02)
        self.mouse.button(LEFT, False)
        until(lambda: seen("menu"), "the menu of the bar")
        self.assertFalse([e for e in self.events(n) if e["type"] == "move"])
        self.assertEqual(seen(APP)["p"], stands)
        self.stands_for("hand")
        self.go(x - w / 4, y - h / 4)
        time.sleep(0.4)
        self.press()
        until(lambda: not seen("menu"), "the end of the menu")
        ctl("shell", "close-window")  # it opens again at its place
        until(lambda: APP not in nodes(), "the end of the window")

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
        for steps, words in ((2, -1), ["larger", "larger", "smaller"]), ((-2, 1), ["smaller", "smaller", "larger"]), ((1, -1), ["larger", "smaller"]):
            start = len(self.events())  # it turns back as well, and the button comes up at once: every step counts (8.7)
            self.go(x - w / 5, y + h / 5)
            time.sleep(0.4)
            self.mouse.button(LEFT, True)
            time.sleep(0.15)
            does = lambda: [e["do"] for e in self.events(start) if e["type"] == "pointer" and e["do"] != "move"]
            self.mouse.wheel(steps[0])
            until(lambda: does() == words[:abs(steps[0])], "the first steps")
            self.mouse.wheel(steps[1])
            self.mouse.button(LEFT, False)
            until(lambda: [e for e in self.events(start) if e["type"] == "zoom" and e["phase"] == "end"], "the end")
            self.assertEqual(does(), words)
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

    def test_33a_the_dock_is_moved(self):
        """9.2: by the round grip below it, and by what is empty of its plate"""
        self.app()
        before = seen("dock")
        for region, beside, dx in ("grip", 0, 120), ("plate", -0.46, -120):
            x, y, w, _ = where("dock", region)
            self.drag(x + beside * w, y, x + beside * w + dx, y)
            self.assertNear(where("dock", region)[:2], (x + dx, y), 16, region + " under the mouse")
            self.assertEqual((self.last("up").get("object"), self.last("up").get("region")), ("dock", region))
        self.assertNear(before["p"], seen("dock")["p"], 0.05, "back at its place")  # it turns towards the user on its way

    def test_33b_a_menu_while_the_button_is_held(self):
        """3.6, 4.4: it is there before the button is let go, and stays then. The same icon once more only closes it."""
        self.app()
        self.point("dock", "app:" + APP)
        self.mouse.button(LEFT, True)
        until(lambda: seen("menu"), "the menu")
        self.mouse.button(LEFT, False)
        time.sleep(0.5)
        self.assertTrue(seen("menu"))
        self.press()
        until(lambda: not seen("menu"), "its end")
        time.sleep(0.5)
        self.assertFalse(seen("menu"))
        self.press(seconds=1)
        until(lambda: seen("menu"), "the menu, now that it is closed")
        self.click("menu", "item:0")
        until(lambda: not seen("menu"), "its end")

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
        until(lambda: not seen("library"), "its end")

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
        self.still()
        self.assertGreater(where(APP)[0], x + 200)  # the head has turned to the left
        self.assertTrue(ctl("recenter").startswith("OK"))
        until(lambda: abs(where(APP)[0] - x) <= 2, "the window in front of the user again")
        ctl("view", "look", 0, 0)
        drawn()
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
        ctl("shell", "keyboard")
        keys = until(lambda: seen("keyboard"), "the keyboard")
        before = seen(APP)
        self.rig.kill("spaced")
        self.rig.start("spaced", SPACED)
        after = until(lambda: seen(APP), "the window", 20)
        self.assertNear(before["p"] + before["q"], after["p"] + after["q"], 0.002, "the place of the window")
        until(lambda: seen("dock"), "the dock")
        until(lambda: seen(BAR), "the bar")
        after = until(lambda: seen("keyboard"), "the keyboard")
        self.assertNear(keys["p"] + keys["q"], after["p"] + after["q"], 0.002, "it is below the bar, though that came after it")
        ctl("shell", "keyboard")
        until(lambda: not seen("keyboard"), "the keyboard to go")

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

    # parallel spaces

    def spaces(self):
        """The panel, and what is in it"""
        self.click("dock", "spaces")
        until(lambda: seen("spaces") and seen("spaces")["a"] == 1, "the panel")

    def change(self, id):
        """To this one, by its capsule"""
        self.spaces()
        self.click("spaces", "space:%d" % id)
        until(lambda: not seen("spaces"), "the panel to go")

    def test_52_a_space_and_back(self):
        """A window is only in its own one, and is still where it was when the user comes back."""
        self.app()
        before = seen(APP)
        self.change(2)
        until(lambda: APP in nodes() and not seen(APP) and not seen(BAR), "the window to be left behind")
        self.assertIn("immersion=1.000 ", ctl("status"), "this one has its own surroundings")
        self.change(1)
        until(lambda: seen(APP) and seen(BAR), "the window")
        self.assertIn("immersion=0.000 ", ctl("status"))
        self.assertNear(before["p"] + before["q"], seen(APP)["p"] + seen(APP)["q"], 0.002, "the place of the window")

    def no_window(self):
        """In any of them"""
        subprocess.run(["swaymsg", '[app_id="foot"] kill'], stdout=subprocess.DEVNULL)
        until(lambda: APP not in nodes(), "the window to close")
        self.reaped()

    def test_53_a_space_goes(self):
        """Its window comes to the default one, in front, and the panel makes way for it."""
        self.no_window()
        self.change(3)
        self.app()
        self.change(1)
        self.assertFalse(seen(APP))
        self.spaces()
        self.click("spaces", "more:3")
        until(lambda: seen("menu"), "the menu")
        self.click("menu", "item:1")
        until(lambda: "delete:3" in [r[0] for r in seen("spaces")["regions"]], "the question")
        self.click("spaces", "delete:3")
        until(lambda: seen(APP) and not seen("spaces"), "the window")
        x, y, _, _ = where(APP)
        self.assertNear((x,), (W / 2,), 1, "middle of the window")
        n = len(told(self.rig))
        self.click(APP)
        until(lambda: self.clicks(n), "the click")

    def test_54_a_window_comes_up_elsewhere(self):
        """The user has gone to another space since the application was opened. A card says so, and leads to the window."""
        self.no_window()
        ctl("shell", "launch " + APP)
        ctl("shell", "space next")
        until(lambda: seen("popup"), "the card")
        self.assertFalse(seen(APP))
        self.click("popup", "popup")
        until(lambda: seen(APP) and not seen("popup"), "the window")
        self.assertIn("immersion=0.000 ", ctl("status"), "the space it was opened in")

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
        x, y, w, h = self.app()
        at = x - 0.46 * w, y - 0.44 * h  # beside the library, or behind it
        ctl("room", "on")
        until(lambda: nodes()[APP]["a"] == 0, "the room")
        room = self.colour(self.picture(), *at)
        ctl("room", "off")
        until(lambda: seen(APP) and seen(APP)["a"] == 1, "the window")
        self.click("dock", "library")
        coming = self.watch("library")
        self.assertEqual(coming[-1], 1)
        self.assertEqual(coming, sorted(coming), "more and more of it")
        self.assertTrue([a for a in coming if 0.05 < a < 0.95], "nothing in between: %s" % coming)
        until(lambda: seen(APP)["a"] == 0.5, "the window behind it")
        now = nodes()
        self.assertEqual([now[id]["a"] for id in (BAR, "dock", "library")], [0.5, 0.5, 1])
        through = self.colour(self.still(), *at)
        self.assertNear(through, blend(FIELDS[0], room, 0.5), 3, "the room is seen through the window")
        self.click("library", "close")
        until(lambda: not seen("library"), "the library to go")
        going = self.watch(APP)
        self.assertEqual(going[-1], 1)
        self.assertEqual(going, sorted(going), "more and more of the window")
        self.assertLess(going[0], 0.55, "it waits until the library has gone")
        self.assertNear(self.colour(self.still(), *at), FIELDS[0], 3, "nothing is seen through it any more")

    def test_56_a_window_that_closes_fades(self):
        def much(c, behind):
            """How much of the window is in this colour. None: it is no mixture of it and of what is behind it"""
            k = sum((a - b) / (w - b) for a, w, b in zip(light(c), light(FIELDS[0]), light(behind))) / 3
            return k if max(abs(a - b) for a, b in zip(c, blend(FIELDS[0], behind, k))) < 1.5 else None
        seen_so_far = []
        for _ in range(6):  # what is left of it takes 0.3 s: a busy machine may make no picture in that time
            x, y, w, h = self.app()
            at = x - w / 4, y - h / 4
            self.go(20, 20)
            ctl("shell", "close-window")
            got, gone = [], None
            until(lambda: APP not in nodes() or got.append(self.colour(self.picture(), *at)), "the window to close")
            while gone is None or time.monotonic() < gone + 0.7:
                gone = gone or time.monotonic()
                got.append(self.colour(self.picture(), *at))
            self.assertGreater(max(abs(a - b) for a, b in zip(got[-1], FIELDS[0])), 12, "it is still there")
            left = [much(c, got[-1]) for c in got]
            self.assertNotIn(None, left, got)
            self.assertEqual(left, sorted(left, reverse=True), "less and less of it")
            if [k for k in left if 0.02 < k < 0.98]:
                return
            seen_so_far.append(left)
        self.fail("nothing in between: %s" % seen_so_far)

    def test_57_without_animations(self):
        self.app()
        ctl("shell", "set motion 0")
        try:
            self.click("dock", "library")
            self.assertEqual(set(self.watch("library")) - {0}, {1})
            self.assertEqual([seen(id)["a"] for id in (APP, BAR, "dock")], [0.5] * 3)
            self.click("library", "close")
            self.assertEqual(set(self.watch("library", gone=True)) - {1}, {0})
            self.assertEqual([seen(id)["a"] for id in (APP, BAR, "dock")], [1] * 3)
        finally:
            ctl("shell", "set motion 1")

    # what is around the user, and the picture of the whole view

    def scenery(self, name, v):
        """Chooses it, and how far it is open"""
        ctl("shell", "set environment", name)
        ctl("shell", "set immersion", v)
        until(lambda: "immersion=%.3f " % v in ctl("status"), "the immersion")
        self.computed(name)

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
            answer = ctl("view", "where", "dock", "status").split()
            clock = [float(a) for a in answer[1:5]] if answer[0] == "OK" else [-W, 0, 0, 0]  # not in view
            for i, j in spots:
                if math.dist((i, j), clock[:2]) < math.hypot(*clock[2:]) / 2:
                    continue  # the minute may have changed since the other pictures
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
        until(lambda: max(self.colour(self.picture(), 1500, 100)) < 0.6 * max(self.colour(room[0, 0], 1500, 100)), "the night")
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

        def left_out(**names):
            """They are on the screen, so much is seen of each, but they are not in the picture"""
            until(lambda: all(map(seen, names)), "all of " + " ".join(names))
            screen, picture = compare(APP, "glass")
            for name, much in names.items():
                a, b = both(spot(name, *(0.15, 0.85) if name == "knob" else ()))  # the dot may lie on the middle of it
                behind = self.colour(picture, *b, 2048)
                self.assertNear(self.colour(screen, *a), blend(pink, behind, much), 3, name)
                self.assertGreater(max(abs(i - j) for i, j in zip(behind, pink)), 100, name)

        def edge(picture):
            """Where the window begins on the left, from its brightness: what is beside it is black. And where it should."""
            (x0, y0), (x1, y1), (x, y) = (both(spot(APP, *at))[1] for at in ((0, 0.1), (0, 0.2), (0.2, 0.15)))
            row = picture[3 * 2048 * int(y):][:3 * int(x)]
            return int(x) - sum(light(row[::3])) / light(row[-3:])[0], x0 + (int(y) + 0.5 - y0) * (x1 - x0) / (y1 - y0)

        def corner(picture):
            """How far it is from the corner of a rectangle to the window with its round one, in dp"""
            n = seen(APP)
            (x0, y0), (x1, y1) = (both(spot(APP, d / 2 ** 0.5 / n["w"], d / 2 ** 0.5 / n["h"]))[1] for d in (0, 40))

            def shine(d):
                x, y = x0 + (x1 - x0) * d / 40 - 0.5, y0 + (y1 - y0) * d / 40 - 0.5
                at = 3 * (2048 * int(y) + int(x))
                up, down = ((1 - x % 1) * a + x % 1 * b for a, b in (light(picture[k:k + 4:3]) for k in (at, at + 3 * 2048)))
                return (1 - y % 1) * up + y % 1 * down
            return next(d / 5 for d in range(200) if shine(d / 5) > shine(40) / 2)

        ctl("view", "look", 10, -8)
        client.say("immersion", ("value", 0.5))
        until(lambda: max(self.colour(self.picture(), 60, 60)) < 0.9 * max(self.colour(room, 60, 60)), "a darker room")
        compare(APP)
        client.say("immersion", ("value", 1))
        until(lambda: self.colour(self.picture(), 60, 60) == (0, 0, 0), "the dark")
        _, picture = compare(APP)
        self.assertAlmostEqual(*edge(picture), delta=0.3)
        self.assertAlmostEqual(corner(picture), 32 * (2 ** 0.5 - 1), delta=1)  # 8.4: a radius of 32 dp
        # Something that is on its way to another place is where it is drawn, not yet where the rules have it already
        begin = edge(picture)[1]
        client.say("set", ("window_size", "small"))
        self.assertEqual(client.picture(path)["ok"], "1")
        got, end = edge(self.photo(path))
        self.assertGreater(end - begin, 30)
        self.assertLess(got - begin, 0.2 * (end - begin))
        client.say("set", ("window_size", "large"))
        # Behind this panel the windows are further away, and one can see through them
        client.show("glass", "library", 500, 300, (40, 30, 100, 128))
        until(lambda: seen("glass"), "the panel")
        _, picture = compare(APP, "glass")
        self.assertAlmostEqual(*edge(picture), delta=0.3)
        self.assertGreater(edge(picture)[1], begin + 5)
        # What only helps to point is left out
        client.say("set", ("environment", "clouds"))
        client.say("immersion", ("value", 0.45))
        self.computed("clouds")
        until(lambda: max(self.colour(self.picture(), 60, 60)) > 0, "the clouds")
        for name, kind, w, h in ("told", "toast", 40, 24), ("dot", "cursor", 16, 16), ("knob", "corner", 40, 40), ("hand", "palm", 96, 72):
            client.show(name, kind, w, h, (255, 0, 255, 255))
        self.addCleanup(ctl, "view", "type", "hand")
        self.addCleanup(ctl, "view", "palm", "off")
        ctl("view", "palm", "on")  # the eyes look at it then
        left_out(told=1, hand=1)
        ctl("view", "palm", "off")
        ctl("view", "type", "controller")
        self.go(*where(APP, "@3")[:2])
        left_out(told=1, dot=1, knob=0.5)  # the drop at the corner belongs to the window
        client.say("set", ("motion", 0))
        time.sleep(0.2)
        compare(APP, "glass")
        client.say("set", ("motion", 1))
        if SHOTS:
            shutil.copy(path, os.path.join(SHOTS, "photo.ppm"))
        # One can also see through a window that is held
        client.say("hide", ("id", "glass"))
        until(lambda: seen(APP)["a"] == 1, "all of the window")
        bright, corner = self.colour(self.still(), *both(spot(APP, 0.1, 0.2))[0]), where(APP, "@3")[:2]
        self.go(*corner)
        time.sleep(0.2)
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
            """Its program ends, not that of another session on this machine, and this is said. Returns when that was"""
            self.assertEqual(subprocess.run(["pkill", "-f", "foot --title Probe .*" + self.rig.path("probe.jsonl")]).returncode, 0)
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

    def test_59d_beside_a_panel(self):
        """The first pinch there only closes it: neither the application nor psl-shell hears of it (3.4). Any other click in a window
        is told to psl-shell as well (8.3), and a panel is gone at once when it asks for that (8.2)."""
        x, y, w, h = self.app()
        size = seen(APP)
        client, n = self.stand_in(), len(told(self.rig))

        def click(fx, fy):
            self.go(x + (fx - 0.5) * w, y + (fy - 0.5) * h)
            time.sleep(0.25)
            self.press()

        def tapped(fx, fy):
            got = client.hear("tap")
            self.assertEqual(got["id"], APP)
            self.assertNear((float(got["x"]), float(got["y"])), (fx * size["w"], fy * size["h"]), 3, "where")
        click(0.25, 0.7)
        tapped(0.25, 0.7)
        until(lambda: self.buttons(n) == ["b0+", "b0-"], "the click")
        for fx, fy, why in (0.04, 0.12, "window"), (None, None, "outside"):
            client.show("keys", "keyboard", 900, 360, (30, 30, 30, 255))
            until(lambda: seen("keys") and seen("keys")["a"] == 1, "the keyboard")
            client.show("glass", "library", 500, 300, (40, 30, 100, 128))
            self.assertEqual([client.hear("shown") for _ in range(2)], [{"id": "keys", "on": "0", "why": "replaced"},
                                                                       {"id": "glass", "on": "1", "why": "asked"}])
            drawn()
            self.assertEqual(nodes()["keys"]["a"], 0, "a part of the keyboard is still there")
            until(lambda: seen("glass")["a"] == 1, "the panel")
            n = len(told(self.rig))
            if fx:
                click(fx, fy)
            else:  # the wall
                self.go(W * 0.03, H * 0.3)
                time.sleep(0.25)
                self.press()
            self.assertEqual(client.hear("shown"), {"id": "glass", "on": "0", "why": why})
            until(lambda: seen(APP)["a"] == 1, "all of the window")
            click(0.33, 0.8)
            tapped(0.33, 0.8)
            until(lambda: self.buttons(n) == ["b0+", "b0-"], "one click")
            self.assertNear(self.clicks(n)[0][1:], (0.33 * size["w"], 0.8 * size["h"]), 3, "the second one")
        client.show("keys", "keyboard", 900, 360, (30, 30, 30, 255))
        until(lambda: seen("keys") and seen("keys")["a"] == 1, "the keyboard")
        client.say("hide", ("id", "keys"), ("now", 1))
        until(lambda: not seen("keys"), "its end")
        drawn()
        self.assertEqual(nodes()["keys"]["a"], 0, "a part of it is still there")

    def test_60_the_window_closes(self):
        self.app()
        self.click(BAR, "close")
        until(lambda: APP not in nodes(), "the window to close")

        def outputs():
            return re.findall(r"^Output (\S+)", subprocess.run(["swaymsg", "-p", "-t", "get_outputs"], stdout=subprocess.PIPE, text=True).stdout, re.M)
        until(lambda: outputs() == ["HEADLESS-1"], "its output to go")


class Groups(Session):
    """Windows that stand together (3.13) and have one bar (9.6)"""

    apps = {"one": (150, 64, 56), "two": (52, 120, 76), "three": (56, 84, 160)}

    def setUp(self):
        super().setUp()
        ctl("shell", "set keyboard asked")  # or it comes up with every window
        self.addCleanup(self.mouse.button, LEFT, False)

    def open(self, *ids):
        """These windows and no others, one behind the other in front of the user, the last one nearest"""
        subprocess.run(["swaymsg", '[app_id="foot"] kill'], stdout=subprocess.DEVNULL)
        until(lambda: not self.windows(), "the end of the windows from before")
        self.reaped()
        for id in ids:
            ctl("shell", "launch " + id)
            until(lambda: seen(id) and seen("bar:" + id), "the window " + id)
        self.still()

    def windows(self):
        return {id: n for id, n in nodes().items() if n["kind"] == "window"}

    def groups(self):
        """main window -> {seat: window}"""
        got = {}
        for id, n in self.windows().items():
            if "host" in n:
                got.setdefault(n["host"], {})[n["seat"]] = id
        return got

    def bars(self):
        """window -> how many icons its bar has. Only those in view"""
        found = {}
        for id, n in nodes().items():
            if n["kind"] == "bar" and n["visible"]:
                width = next(r[4] for r in n["regions"] if r[0] == "move")
                found[id[4:]] = (width - 68) / 28
        return found

    def shot(self, name):
        """A picture for whoever wants to look at it, when nothing moves any more"""
        self.still()
        if SHOTS:
            ctl("dump", "view", os.path.join(SHOTS, "group-%s.ppm" % name))

    def menu(self, lines):
        until(lambda: (seen("menu") or {"h": 0})["h"] == 48 * lines + 16, "a menu with %d lines" % lines)

    def choose(self, bar, lines, item):
        self.click("bar:" + bar, "move")
        self.menu(lines)
        self.click("menu", "item:%d" % item)

    def joins(self, start):
        """What was said while a window was pulled about: whether it could be joined now, and with which one"""
        return [(e["with"], e["on"]) for e in self.events(start) if e["type"] == "join"]

    def lit(self, id):
        """Its icon has the blue edge"""
        x, y, w, _ = where("bar:" + id, "move")
        picture = self.picture()
        row = [picture[3 * (round(y) * W + round(x - i * w / 96)):][:3] for i in range(20, 25)]
        return bool([c for c in row if c[2] > c[0] + 80])

    def test_10_pulled_together(self):
        self.open("one", "two", "three")
        x, y, _, _ = where("bar:three", "move")
        self.drag(x, y, x + 480, y)
        self.drag(x, y, x - 480, y)  # now this one is in front there
        self.assertEqual((self.groups(), self.bars()), ({}, {"one": 1, "two": 1, "three": 1}))
        n = len(self.events())
        self.pull(*where("bar:three", "move")[:2], x + 50, y + 20)
        until(lambda: self.joins(n) == [("one", True)], "three can be joined with one")
        self.shot("pulled")
        self.assertTrue(self.lit("one") and self.lit("three") and not self.lit("two"))
        self.go(x + 300, y)  # on, and nothing of it is left
        until(lambda: self.joins(n) == [("one", True), ("one", False)], "not any more")
        self.still()
        self.assertFalse(self.lit("one"))
        self.go(x + 50, y + 20)
        until(lambda: self.joins(n)[2:] == [("one", True)], "three can be joined again")
        self.mouse.button(LEFT, False)
        until(lambda: self.groups() == {"one": {0: "one", 1: "three"}}, "two together")
        until(lambda: self.bars() == {"one": 2, "two": 1}, "one bar for both")
        self.shot("two")
        n = len(self.events())
        self.pull(*where("bar:two", "move")[:2], x - 40, y)
        until(lambda: self.joins(n) == [("one", True)], "two can be joined with both")
        self.mouse.button(LEFT, False)
        until(lambda: self.groups() == {"one": {-1: "two", 0: "one", 1: "three"}}, "three together")
        until(lambda: self.bars() == {"one": 3}, "one bar for all")
        self.shot("three")

        before = self.windows()
        self.drag(x, y, x - 150, y + 40)
        after = self.windows()
        for a, b in ("one", "two"), ("one", "three"):
            self.assertGreater(math.dist(before[a]["p"], after[a]["p"]), 0.2)
            self.assertAlmostEqual(math.dist(before[a]["p"], before[b]["p"]), math.dist(after[a]["p"], after[b]["p"]), delta=0.02)
        for name, program in ("shell", SHELL), ("spaced", SPACED):  # they are together whatever happens to one of the two
            self.rig.kill(name)
            self.rig.start(name, program)
            until(lambda: self.bars() == {"one": 3}, "the bar after %s has begun anew" % name, 20)

        across = [where(id)[0] for id in ("two", "one", "three")]
        self.assertEqual(across, sorted(across))
        self.choose("one", 7, 2)
        until(lambda: all(n["stacked"] for n in self.windows().values()), "one above the other")
        self.shot("column")
        down = [where(id)[1] for id in ("two", "one", "three")]
        self.assertEqual(down, sorted(down))
        self.choose("one", 7, 2)
        until(lambda: not any(n["stacked"] for n in self.windows().values()), "side by side")
        self.click("bar:one", "min")
        until(lambda: not any(n["visible"] for n in self.windows().values()), "all of them to go")
        self.click("dock", "app:three")
        until(lambda: all(n["visible"] for n in self.windows().values()), "all of them to come back")
        self.still()
        self.choose("one", 7, 3)
        until(lambda: self.bars() == {"one": 1, "two": 1, "three": 1}, "every one with its own bar")
        self.assertEqual(self.groups(), {})
        self.shot("apart")

    def join(self, lines, item, others):
        """The item of the menu that joins, with so many windows to choose from; takes the first one"""
        self.choose("three", lines, item)
        self.menu(others)
        self.shot("choice-%d" % others)
        self.click("menu", "item:0")
        until(lambda: self.bars().get("three") == 4 - others, "one more")

    def test_20_joined_by_the_menu(self):
        self.open("one", "two", "three")
        self.join(7, 3, 2)
        self.choose("three", 8, 1)  # the focus view shows the group and nothing else
        until(lambda: self.bars() == {"three": 2} and not seen("dock"), "the focus view")
        self.shot("only")
        self.choose("three", 7, 1)
        until(lambda: self.bars() == {"three": 2, "one": 1} and seen("dock"), "its end")
        self.join(8, 2, 1)
        self.assertEqual(self.groups(), {"three": {0: "three", 1: "two", -1: "one"}})  # the one used last came first
        self.choose("three", 7, 4)
        self.menu(3)
        self.click("menu", "item:0")
        until(lambda: seen("toast") and not self.bars(), "all of them to go to the next space")
        self.shot("moved")
        ctl("shell", "space 2")
        self.addCleanup(ctl, "shell", "space 1")
        until(lambda: self.bars() == {"three": 3}, "the group in the other space")
        self.click("bar:three", "close")
        until(lambda: seen("dialog"), "the question")
        self.shot("close")
        self.click("dialog", "button:0")
        until(lambda: not seen("dialog"), "its end")
        time.sleep(0.5)
        self.assertEqual(self.bars(), {"three": 3})
        self.click("bar:three", "close")
        until(lambda: seen("dialog"), "the question again")
        self.click("dialog", "button:1")
        until(lambda: not self.windows(), "the end of all three")

    stand_in = Desktop.stand_in

    def test_30_what_gives_the_focus(self):
        """psl-shell hears whether that is a pinch into the window, at its bar or at a corner (8.3). The keyboard does not come by itself
        then (9.8)."""
        self.open("one", "two", "three")
        for id, dx, dy in ("three", 0, -480), ("two", 480, 0):
            x, y, _, _ = where("bar:" + id, "move")
            self.drag(x, y, x + dx, y + dy)
        self.still()
        client = self.stand_in()

        def focus(id):
            while True:
                got = client.hear("window")
                if (got["id"], got["focus"]) == (id, "1"):
                    return got.get("pinched")
        self.assertIsNone(focus("two"))
        client.show("bar", "bar", 300, 104, (90, 90, 90, 255))
        client.say("regions", ("id", "bar"), ("r", "move:move:102,24,96,56"))
        client.say("attach", ("id", "bar"), ("parent", "one"), ("x", 0), ("y", 0), ("align", "below"), ("lift", 0))
        until(lambda: seen("bar"), "the bar")
        x, y, w, _ = where("one")
        for x, y in (x - w / 4, y), where("one", "@2")[:2], where("bar", "move")[:2]:
            self.go(x, y)
            time.sleep(0.25)
            self.press()
            self.assertEqual(focus("one"), "1", (x, y))
            client.say("win", ("id", "two"), ("do", "raise"))
            self.assertIsNone(focus("two"))
        client.say("win", ("id", "three"), ("do", "join"), ("with", "one"))  # one bar for both (3.13)
        until(lambda: self.groups() == {"one": {0: "one", 1: "three"}}, "two together")
        self.still()
        self.go(*where("bar", "move")[:2])
        time.sleep(0.25)
        self.press()
        self.assertEqual(focus("one"), "1")


class FirstUse(Session):
    """The first use, the calibration and the lessons (6.10). The eyes are 3.6 degrees off, as they may be when nobody has
    calibrated them. After the first test, and for each of the others, the first use is over."""

    first_use = True

    def setUp(self):
        super().setUp()
        ctl("view", "eyes", 3, 0, 0, -2, 0, 0)
        if "test_10" not in self.id():
            if self.buttons() and "en" not in self.buttons():  # the test before this one has stopped in the middle
                self.rig.kill("shell")
                self.rig.start("shell", SHELL)
                until(lambda: self.buttons() or seen("dock"), "psl-shell")
            if self.buttons():
                for region in "en", "go", "other", "other", "other", "go":  # with the head, and without practising
                    self.tap(region)
                until(lambda: seen("library"), "the home page")
        self.desktop()

    def buttons(self):
        """What the page consists of, and where it is"""
        page = seen("setup")
        return {name: at for name, kind, *at in page["regions"] if name != "plate"} if page else {}

    def opens(self, what):
        """From the desktop. The head has to point before the first tap, which turns the head then and not the eyes"""
        ctl("shell", what)
        until(lambda: self.buttons() and nodes()["cursor"]["wanted"], "the first page")

    def tap(self, region, *then):
        """The user looks at it, or turns the head to it, and pinches. The next page has these buttons"""
        before = self.buttons()
        ctl("view", "tap", "setup", region)
        until(lambda: self.buttons() != before, "what comes after " + region)
        if then:
            self.assertEqual(sorted(self.buttons()), sorted(then))

    def dots(self, *page):
        """All five are measured, at the first try. Then there is this page"""
        n = len(self.events())
        for i in range(5):
            # From the next frame on the head does not point any more, and the mouse does not turn it to the point
            until(lambda: " measuring=1" in ctl("status") and not nodes()["cursor"]["wanted"], "the measuring")
            self.tap("dot", *(page if i == 4 else ["dot"]))
        self.assertEqual([e["why"] for e in self.events(n) if e["type"] == "dot"], ["ok"] * 5)

    def desktop(self):
        if not self.buttons():
            until(lambda: seen("dock") and " mode=open " in ctl("status"), "the desktop")

    def kept(self):
        """What the shell has written down"""
        try:
            with open(self.rig.path("home/.config/psl-desktop/shell.conf")) as f:
                return dict(l.rstrip("\n").split("=", 1) for l in f if l[0] != "#")
        except OSError:
            return {}

    def found(self, node, region):
        """The eyes go to it from somewhere else: does it light up?"""
        x, y, w, _ = where(node, region)
        self.go(20, 20)
        time.sleep(0.4)
        self.go(x, y)
        time.sleep(0.4)
        return (self.last("hover").get("object"), self.last("hover").get("region")) == (node, region)

    def test_10_all_pages(self):
        self.assertFalse(seen("dock") or seen("library"))
        self.assertEqual(sorted(self.buttons()), ["en", "zh"])
        self.shot("-language")
        self.tap("en", "back", "go")
        self.tap("go", "back", "go", "other")
        self.tap("go", "dot")
        self.shot("-dot")
        self.dots("back", "go", "other")
        self.tap("go", "back", "other", "ring")
        self.shot("-ring")
        self.tap("ring", "back", "other", "ring")
        self.tap("ring", "back", "other", "ring")
        self.tap("ring", "back", "other", "text")
        for _ in range(8):  # the hand goes up again and again, until all of it has been read
            if "go" not in self.buttons():
                x, y, _, _ = where("setup", "text")
                self.drag(x, y, x, y - 250)
        self.shot("-read")
        self.tap("go", "back", "go", "other")
        self.assertNotIn("setup", self.kept())  # who takes the headset off now begins again
        self.tap("go")
        self.desktop()
        until(lambda: seen("library"), "the home page")
        self.assertEqual(self.kept()["setup"], "0")
        self.assertNear([float(v) for v in self.kept()["eyes"].split(",")], (-3, 0, 0, 2, 0, 0), 0.1, "what puts the eyes right")

    def test_20_a_small_button(self):
        """64 dp wide: before the calibration the eyes miss it, afterwards they do not"""
        for setting in "pointing eyes", "eyes ":
            ctl("shell", "set " + setting)
        ctl("home") if not seen("library") else None
        until(lambda: seen("library") and seen("library")["a"] == 1, "the home page")
        self.assertEqual([r[4:] for r in seen("library")["regions"] if r[0] == "close"], [[64, 64]])
        self.assertFalse(self.found("library", "close"))
        self.opens("eyes")
        self.tap("go", "dot")
        self.dots("back", "go", "other")
        self.tap("go")
        self.desktop()
        ctl("home")
        until(lambda: seen("library") and seen("library")["a"] == 1, "the home page")
        self.assertTrue(self.found("library", "close"))
        self.press()
        until(lambda: not seen("library"), "it to close")

    def test_30_the_eyes_are_lost(self):
        """The card comes, and leads to the calibration as soon as they are there again"""
        ctl("shell", "set pointing eyes")
        ctl("view", "eyes", "off")
        until(lambda: seen("eyes"), "the card")
        self.shot("-card")
        ctl("view", "tap", "eyes", "go")
        until(self.buttons, "the calibration")
        self.assertEqual(sorted(self.buttons()), ["cancel", "go", "other"])  # without data there is nothing to measure
        self.assertFalse(seen("eyes"))
        ctl("view", "eyes", 3, 0, 0, -2, 0, 0)
        self.tap("other", "dot")
        self.dots("back", "go", "other")
        self.tap("go")
        self.desktop()

    def card(self, *known):
        """What the card of the lessons shows, unless it is one of these"""
        path = self.rig.path("card.pam")
        ctl("dump", "lesson", path)
        with open(path, "rb") as f:
            got = f.read()
        return got if got not in known else None

    def lesson(self, do, *args):
        """Does what the card says. It says "well done", and then what comes next"""
        todo = self.card()
        do(*args)
        done = until(lambda: self.card(todo), "well done")
        until(lambda: self.card(todo, done), "the next step")

    def test_40_the_lessons(self):
        """All seven, as somebody does it who does what the card says"""
        ctl("shell", "set pointing eyes")
        ctl("view", "eyes")
        ctl("view", "look", 0, 0)
        until(lambda: ctl("view", "idle") == "OK\n", "the head to look ahead")
        ctl("shell", "lessons")
        until(lambda: seen("lesson") and not seen("library"), "the card")
        _, y, _, h = where("lesson")
        self.assertGreater(y - h / 2, 0, "all of the card is seen")

        def home():
            ctl("view", "palm", "on")
            until(lambda: seen("palm"), "the button at the hand")
            self.click("palm")
        try:
            self.lesson(home)
        finally:
            ctl("view", "palm", "off")
        self.lesson(self.click, "library", "app:" + APP)
        until(lambda: seen(BAR), "the bar")
        self.shot("-move")
        x, y, _, _ = where(BAR, "move")
        self.lesson(self.drag, x, y, x + 150, y)
        x, y, _, _ = where(APP, "@3")
        self.lesson(self.drag, x, y, x - 120, y - 80)
        self.lesson(self.click, BAR, "close")
        self.assertTrue(seen("lesson"))
        until(lambda: seen("keyboard"), "the keyboard")
        self.shot("-typing")
        self.lesson(lambda: [self.click("keyboard", "key:" + key) for key in "hi"])
        until(lambda: not seen("keyboard"), "the keyboard to go")
        ctl("key", "crown", "down")
        until(lambda: not seen("lesson"), "the end of the lessons")
        ctl("key", "crown", "up")

    def test_50_the_programs_start_again(self):
        """In the middle of the pages: psl-spaced comes back to the same one. Without psl-shell all of it is over, because it had
        been opened from the desktop"""
        self.opens("setup")
        self.tap("en", "back", "go")
        self.tap("go", "back", "go", "other")
        page = self.buttons()
        self.rig.kill("spaced")
        self.rig.start("spaced", SPACED)
        until(lambda: self.buttons() == page, "the same page", 20)
        self.assertIn(" mode=setup ", ctl("status"))
        self.assertFalse(seen("dock"))
        self.rig.kill("shell")
        until(lambda: not seen("setup"), "the page to go")
        self.rig.start("shell", SHELL)
        self.desktop()
        self.assertFalse(seen("setup"))

    def test_60_the_crown_on_a_new_page(self):
        """The head points at the middle of "Skip". On the last page nothing is there, and pressing the crown means its main button"""
        self.opens("setup")
        for region in "en", "go", "other", "other":
            self.tap(region)
        self.tap("other", "back", "go", "other")
        until(lambda: not self.last("hover")["object"], "the place between the buttons")
        ctl("key", "crown", "down")
        ctl("key", "crown", "up")
        until(lambda: seen("library"), "the home page")
        self.desktop()
        self.assertFalse(seen("lesson"))


if __name__ == "__main__":
    unittest.main()
