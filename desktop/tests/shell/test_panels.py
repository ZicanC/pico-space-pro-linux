# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the control centre, the tasks, the notifications and the state of the system. fakespaced.py stands in for
psl-spaced, small scripts for psl-spacectl, psl-desktopctl and the mixer, a thread for sway, made-up files for /sys and
/proc. The notifications come over a session bus of their own (dbus-daemon and gdbus).

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_panels.py [-v] [name of a test]

PSL_SHELL_PICTURES=DIR keeps pictures of some panels. Contract: desktop/docs/05-shell.md 3.4, 6.6, 6.7, 7, 8.8, 9.3 to 9.5, 10.1.
"""
import os, random, re, shutil, signal, struct, subprocess, sys, tempfile, threading, time, unittest, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import Shell, png_read
from fakesway import FakeSway

EXE = os.environ.get("PSL_SHELL") or shutil.which("psl-shell") or "/usr/lib/psl-desktop/psl-shell"
PICTURES = os.environ.get("PSL_SHELL_PICTURES")
ACCENT, TILE, TILE_HOT = (0x1F, 0x5F, 0xBF), (0x2A, 0x3B, 0x38), (0x3D, 0x52, 0x4E)

WPCTL = """#!/bin/sh
d=$(dirname "$0")
case $1 in
get-volume) cat "$d/volume" 2>/dev/null ;;
set-volume) v=${3%\\%}; echo "$v" >> "$d/wpctl.log"; printf 'Volume: %d.%02d\\n' $((v / 100)) $((v % 100)) > "$d/volume" ;;
esac
"""
SPACECTL = """#!/bin/sh
d=$(dirname "$0")
echo "$*" >> "$d/psl-spacectl.log"
[ -f "$d/refuse" ] && { cat "$d/refuse"; exit 1; }
cp "$d/window.ppm" "$3" && echo OK
"""
DESKTOPCTL = """#!/bin/sh
echo "$*" >> "$(dirname "$0")/psl-desktopctl.log"
"""


class Bus:
    """A session bus, and a program that sends notifications."""
    NAME, PATH = "org.freedesktop.Notifications", "/org/freedesktop/Notifications"

    def __init__(self, path):
        self.path, self.address, self.monitor, self.lines = path, "unix:path=" + path, None, []
        self.start()

    def start(self):
        self.daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--nopidfile", "--address=" + self.address],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while not os.path.exists(self.path):
            time.sleep(0.01)

    def stop(self):
        for p in self.daemon, self.monitor:
            if p:
                p.kill()
                p.wait()
        if self.monitor:
            self.monitor.stdout.close()
            self.monitor = None
        if os.path.exists(self.path):
            os.unlink(self.path)

    def listen(self):
        self.monitor = subprocess.Popen(["gdbus", "monitor", "--address", self.address, "--dest", self.NAME], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True)
        threading.Thread(target=self._read, args=(self.monitor.stdout,), daemon=True).start()

    def _read(self, out):
        for line in out:
            self.lines.append(line.strip())

    def signals(self, name):
        """The arguments of the signals of this name so far."""
        found = [re.search(r"\.%s \(uint32 (\d+), (?:uint32 )?(.*)\)$" % name, line) for line in list(self.lines)]
        return [(int(m.group(1)), m.group(2).strip("'")) for m in found if m]

    def call(self, method, *args):
        done = subprocess.run(["gdbus", "call", "--address", self.address, "--timeout", "10", "--dest", self.NAME, "--object-path", self.PATH,
                               "--method", self.NAME + "." + method, "--"] + [str(a) for a in args], capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError(done.stderr.strip())
        return done.stdout.strip()

    def notify(self, title, body="", app="test", replaces=0, icon="", actions=(), hints="{}", timeout=-1):
        words = "[%s]" % ", ".join("'%s'" % a for a in actions)
        return int(re.match(r"\(uint32 (\d+),\)", self.call("Notify", app, replaces, icon, title, body, words, hints, timeout)).group(1))


def png_write(path, w, h, color):
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                chunk(b"IDAT", zlib.compress((b"\0" + bytes(color) * w) * h)) + chunk(b"IEND", b""))


def alike(a, b):
    """Nobody can tell these pixels from each other. Cairo draws the edge of a letter, and a picture that is made smaller, a little
    differently when it draws only a part."""
    def far(i):
        return a[i:i + 4] != b[i:i + 4] and max(abs(x - y) for x, y in zip(a[i:i + 4], b[i:i + 4])) > 2
    return a == b or len(a) == len(b) and sum(far(i) for i in range(0, len(a), 4)) < 20


class Case(unittest.TestCase):
    volume = "Volume: 0.40\n"  # None: there is no sound device
    bus = sway = None
    has_bus = has_sway = False
    scale = 1
    begins = "library"  # what comes up by itself. This one does when there is no window, and would close the others

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="test-panels-")
        for name, text in ("wpctl", WPCTL), ("psl-spacectl", SPACECTL), ("psl-desktopctl", DESKTOPCTL):
            self.write("bin/" + name, text)
            os.chmod(self.path("bin/" + name), 0o755)
        if self.volume is not None:
            self.write("bin/volume", self.volume)
        for id, name in ("editor", "Editor"), ("mail", "Mail"), ("term", "Terminal"):
            self.write("data/applications/%s.desktop" % id, "[Desktop Entry]\nType=Application\nName=%s\nExec=true\n" % name)
        os.makedirs(self.path("root/sys/class/net"))
        self.env = {
            "PATH": self.path("bin") + ":" + os.environ["PATH"],
            "PSL_SHELL_SYSROOT": self.path("root"),
            "PSL_SHELL_CONF": "/nonexistent",
            "PSL_DESKTOP_LAUNCHER": "/nonexistent",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + self.path("bus"),
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent",
            "XDG_DATA_HOME": self.path("data"),
            "XDG_DATA_DIRS": self.path("data"),
            "LC_ALL": "C.UTF-8",
        }
        if self.has_bus:
            self.bus = Bus(self.path("bus"))
        if self.has_sway:
            self.sway = FakeSway(self.path("sway"))
            self.env["SWAYSOCK"] = self.path("sway")
        self.prepare()
        self.s = Shell(EXE, env=self.env, scale=self.scale)
        self.s.wait_shown(self.begins)

    def prepare(self):
        """Before psl-shell is started."""

    def tearDown(self):
        rc, err = self.s.stop()
        for helper in self.bus, self.sway:
            if helper:
                helper.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Sanitizer", err)
        self.assertNotIn("runtime error", err)
        self.assertNotIn("too many regions", err)

    # ---- helpers

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text):
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        with open(self.path(name), "wb" if isinstance(text, bytes) else "w") as f:
            f.write(text)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def lines(self, name):
        """What the script of this name was asked to do."""
        return self.read("bin/%s.log" % name).split("\n")[:-1] if os.path.exists(self.path("bin/%s.log" % name)) else []

    def color(self, id, x, y):
        """(r, g, b) at a point (dp)"""
        w, _, px = self.s.pixels(id)
        k = (int(y * self.s.panels[id].scale) * w + int(x * self.s.panels[id].scale)) * 4
        return px[k + 2], px[k + 1], px[k]

    def edge(self, id, region):
        """The ground of a button, away from its icon, text and ring."""
        r = self.s.wait_region(id, region)
        side = r.x + (r.w - 56) / 2 if r.w < 100 else r.x
        return self.color(id, side + 8, r.mid[1])

    def wait_ground(self, id, region, color):
        self.s.wait(lambda: self.edge(id, region) == color, text="%s: %r, not %r" % (region, color, self.edge(id, region)))

    def second_line(self, region):
        """What the small line of a tile of the control centre looks like"""
        self.s.look()
        self.s.pump(0.2)
        r, k, (w, _, px) = self.s.wait_region("control", region), self.s.panels["control"].scale, self.s.pixels("control")
        x0, x1 = int((r.x + 40) * k), int((r.x + r.w - 10) * k)
        return b"".join(px[(y * w + x0) * 4:(y * w + x1) * 4] for y in range(int((r.y + 30) * k), int((r.y + 50) * k)))

    def did(self, verb, **keys):
        """A message that psl-shell sends; it is forgotten then."""
        m = self.s.wait(lambda: self.s.sent(verb, **keys), text="%s %r" % (verb, keys))[0]
        self.s.log.remove((verb, m))
        return m

    def message(self, region, panel="control"):
        """A click shows a message."""
        before = self.picture("toast")
        self.s.click(panel, region)
        self.new_picture("toast", before)

    def saved(self, text, without="\0"):
        """The file of the user has this line some time later."""
        path = os.path.join(self.s.dir, "config/psl-desktop/shell.conf")

        def look():
            if os.path.exists(path):
                with open(path) as f:
                    now = f.read()
                return text in now and without not in now
        self.s.wait(look, text="%s in %s" % (text, path))

    def picture(self, id):
        """Something that changes with every picture of a panel; the toast is there only while there is something to say"""
        p = self.s.panels.get(id)
        return (p, p.w, p.h, p.commits) if p and p.commits else None

    def new_picture(self, id, before):
        self.s.wait(lambda: self.s.shown(id) and self.picture(id) not in (None, before), text="a new picture of " + id)

    def keep(self, id, name):
        if PICTURES:
            self.s.pump(0.1)
            self.s.png(id, os.path.join(PICTURES, name + ".png"))

    def open(self, id):
        if not self.s.shown(id):
            self.s.cmd("open " + id)
        return self.s.wait_shown(id)

    def draw_anew(self):
        """Something that has the control centre and the notifications drawn as a whole, and ends where it began"""
        for language in "en", "auto":  # both are English here
            self.s.cmd("set language " + language)

    def in_full(self, id, seconds):
        """What is seen is what comes out when everything is drawn anew: no part of a highlight was forgotten."""
        self.s.pump(seconds)
        minute, (_, _, before), commits = time.localtime().tm_min, self.s.pixels(id), self.s.panels[id].commits
        self.draw_anew()
        self.s.wait(lambda: self.s.panels[id].commits > commits, text="everything is drawn anew")
        self.s.pump(seconds)
        after = self.s.pixels(id)[2]
        if time.localtime().tm_min != minute:
            return True  # the clock may show another time
        return alike(after, before)

    def highlight(self, id, region, seconds):
        """Looks at it, presses it and lets it go; returns after which of these something was not drawn."""
        r = self.s.wait_region(id, region)
        where = ("id", id), ("region", region), ("x", r.mid[0]), ("y", r.mid[1])
        self.s.look(id, region)
        wrong = [] if self.in_full(id, seconds) else ["look"]
        self.s.send("down", *where)
        wrong += [] if self.in_full(id, seconds) else ["press"]
        self.s.send("up", *where, ("cancel", 1), ("long", 0))
        return wrong + ([] if self.in_full(id, seconds) else ["let go"])

    def look_and_press(self, id, regions):
        last = None
        for region in regions:
            if self.highlight(id, region, 0.1):  # the same again with more time: it may only have been slow
                self.s.look(*(last and (id, last) or ()))
                self.in_full(id, 1)
                self.assertEqual(self.highlight(id, region, 1), [], "%s of %s" % (region, id))
            last = region
        self.s.look()
        self.assertTrue(self.in_full(id, 0.3), "nothing is looked at any more")

    def scroll(self, id, region, dy, steps=6):
        self.s.drag(id, region, [(0, dy * (i + 1) / steps) for i in range(steps)])

    def buttons(self, id, start=""):
        return [n for n, r in self.s.panels[id].regions.items() if r.kind == "button" and n.startswith(start)]


class Machine(Case):
    """A machine that has everything."""
    battery, charging, online, bars, rfkill = 76, "Discharging", True, -48, 0

    def prepare(self):
        self.machine()

    def machine(self):
        power, net, proc = "root/sys/class/power_supply/", "root/sys/class/net/", "root/proc/net/"
        for name, text in {
            power + "battery/type": "Battery\n", power + "battery/capacity": "%d\n" % self.battery,
            power + "battery/status": self.charging + "\n",
            power + "usb/type": "USB\n",
            power + "mouse/type": "Battery\n", power + "mouse/scope": "Device\n", power + "mouse/capacity": "3\n",
            net + "wlan0/wireless/x": "", net + "wlan0/operstate": "up\n", net + "wlan0/flags": "0x1003\n",
            net + "lo/operstate": "unknown\n",
            "root/sys/class/rfkill/rfkill0/type": "wlan\n", "root/sys/class/rfkill/rfkill0/soft": "%d\n" % self.rfkill,
            "root/sys/class/rfkill/rfkill0/hard": "0\n",
            "root/dev/rfkill": "", "root/dev/input/event0": "",
            "root/sys/class/backlight/panel/brightness": "120\n", "root/sys/class/backlight/panel/max_brightness": "255\n",
            proc + "wireless": "Inter-| sta-|   Quality        |\n face | tus | link level noise |\n"
                               " wlan0: 0000   60.  %d.  -256        0\n" % self.bars,
            proc + "route": "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n" +
                            ("wlan0\t00000000\t0100A8C0\t0003\t0\t0\t600\t00000000\n" if self.online else "") +
                            "wlan0\t0000A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\n",
            proc + "ipv6_route": "00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
                                 "00000000000000000000000000000000 ffffffff 00000001 00000000 00200200       lo\n",
        }.items():
            self.write(name, text)

    def look_again(self):
        """Has psl-shell read its files again: at once when an input device goes, otherwise within half a minute."""
        os.remove(self.path("root/dev/input/event0"))
        self.write("root/dev/input/event0", "")


class Control(Machine):
    def setUp(self):
        super().setUp()
        self.open("control")

    def test_regions(self):
        kinds = {n: r.kind for n, r in self.s.panels["control"].regions.items()}
        self.assertEqual(kinds.pop("plate"), "area")
        self.assertEqual({n for n, k in kinds.items() if k == "slider"}, {"volume", "light", "immersion"})
        self.assertEqual({n for n, k in kinds.items() if k == "button"},
                         {"notes", "settings", "power", "wifi", "recenter", "room", "dnd", "bluetooth", "screenshot", "pointing",
                          "window_size", "environment", "keyboard", "pinch", "language", "spaces", "lock", "eyes", "lessons", "home",
                          "close"})
        for name, x, y in ("home", 370, 484), ("close", 370, 548):
            r = self.s.panels["control"].regions[name]
            self.assertEqual((r.mid, r.w, r.h), ((x, y), 64, 56))
        self.keep("control", "control")

    def test_highlights(self):
        self.look_and_press("control", [n for n, r in self.s.panels["control"].regions.items() if r.kind != "area"])

    def test_ways_out(self):
        self.s.click("control", "close")
        self.s.wait_hidden("control")
        self.s.action("control")
        self.s.wait_shown("control")
        self.assertIsNone(self.s.panels["control"].shown_from)
        self.s.action("control")
        self.s.wait_hidden("control")
        for region, panel in ("home", "library"), ("notes", "notes"):
            self.open("control")
            self.s.click("control", region)
            self.s.wait_shown(panel)
            self.assertEqual(self.s.panels[panel].shown_from, "control")
            self.s.wait_hidden("control")
        self.open("control")
        self.s.click("control", "power")
        self.s.wait_shown("power")
        self.s.wait_hidden("control")

    def test_wifi(self):
        self.wait_ground("control", "wifi", ACCENT)
        self.s.click("control", "wifi")
        self.s.look()
        self.wait_ground("control", "wifi", TILE)
        self.assertEqual(self.event(), (0, 1, 3, 1, 0))
        self.s.click("control", "wifi")
        self.s.look()
        self.wait_ground("control", "wifi", ACCENT)
        self.assertEqual(self.event(), (0, 1, 3, 0, 0))

    def event(self):
        """The last one that was written to /dev/rfkill: index, type, operation, soft, hard"""
        with open(self.path("root/dev/rfkill"), "rb") as f:
            return struct.unpack("=IBBBB", f.read()[-8:])

    def test_wifi_cannot_be_switched(self):
        os.unlink(self.path("root/dev/rfkill"))
        self.message("wifi")
        self.s.look()
        self.wait_ground("control", "wifi", ACCENT)

    def test_what_psl_spaced_does(self):
        self.s.click("control", "recenter")
        self.did("do", name="recenter")
        self.s.click("control", "room")
        self.did("do", name="room_on")
        self.assertEqual(self.edge("control", "room"), TILE_HOT, "it is on when psl-spaced says so")
        self.s.look()
        self.s.action("room_on")
        self.s.wait_shown("toast")
        self.wait_ground("control", "room", ACCENT)
        self.s.click("control", "room")
        self.did("do", name="room_off")
        self.s.action("room_off")
        self.s.wait_hidden("toast")
        self.s.look()
        self.wait_ground("control", "room", TILE)
        # Whatever has been missed: what is in view is not hidden by the view of the room.
        self.s.action("room_on")
        self.wait_ground("control", "room", ACCENT)
        self.s.hide("control", "room")
        self.s.cmd("open control")
        self.s.wait_shown("control")
        self.wait_ground("control", "room", TILE)

    def test_do_not_disturb(self):
        self.s.click("control", "dnd")
        self.s.look()
        self.wait_ground("control", "dnd", ACCENT)
        self.saved("dnd=1")
        self.s.click("control", "dnd")
        self.s.look()
        self.wait_ground("control", "dnd", TILE)
        self.saved("# psl-shell", "dnd")

    def test_settings(self):
        for region, values in {"pointing": ("head", "eyes"), "window_size": ("medium", "small", "large"),
                               "pinch": ("firm", "light", "standard")}.items():
            for value in values:
                before = self.s.pixels("control")[2]
                self.s.click("control", region)
                self.s.wait(lambda: self.s.settings.get(region) == value, text="%s: %s" % (region, value))
                self.s.wait(lambda: self.s.pixels("control")[2] != before, text="%s is drawn" % region)
        for value in "zh", "en", "auto":
            self.s.click("control", "language")
            self.saved("language=" + value if value != "auto" else "# psl-shell", "language=auto")

    def test_sliders(self):
        self.s.drag("control", "volume", [(10, 0), (30, 0), (54, 0)])
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["90"], text="the volume")
        self.s.drag("control", "volume", [(-500, 0)])
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["0"], text="silence")
        light = lambda: int(self.read("root/sys/class/backlight/panel/brightness"))
        self.s.drag("control", "light", [(-500, 0)])
        self.s.wait(lambda: light() == 1, text="the lowest brightness, not quite dark")
        self.s.click("control", "light")  # in its middle
        self.s.wait(lambda: light() == 128, text="the brightness of the middle")
        self.s.drag("control", "immersion", [(27, 0)])
        self.immersion("0.25")
        self.s.drag("control", "immersion", [(27, 0)])
        self.immersion("0.5")  # it goes on where it was
        self.keep("control", "control-sliders")

    def immersion(self, value):
        """The last value that was sent"""
        self.s.wait(lambda: self.s.sent("immersion") and self.s.sent("immersion")[-1]["value"] == value, text="immersion " + value)

    def test_a_slider_that_is_held(self):
        """Its own value counts, and it is not sent more than 30 times a second."""
        r = self.s.wait_region("control", "immersion")
        where = lambda dx, phase: (("id", "control"), ("region", "immersion"), ("phase", phase), ("x", r.mid[0] + dx), ("y", r.mid[1]),
                                   ("dx", float(dx)), ("dy", 0.0), ("held", 0))
        self.s.look("control", "immersion")
        self.s.log.clear()
        self.s.send("down", *where(0, "begin")[:2], ("x", r.mid[0]), ("y", r.mid[1]))
        begin = time.monotonic()
        # Beginning with the way the hand has made before it counted as a movement.
        self.s.send("drag", *where(40, "begin"))
        for i in range(108):
            self.s.send("drag", *where(40 + i, "move"))
            if i % 10 == 5:
                self.s.send("immersion", ("value", 0.0), ("phase", "move"))  # an old value comes back
            self.s.pump(0.01)
        took = time.monotonic() - begin
        values = [float(m["value"]) for m in self.s.sent("immersion")]
        self.assertEqual(values, sorted(values), "it never goes back")
        self.assertLess(values[0], 0.1)
        self.assertLess(len(values), took * 30 + 3)
        self.assertGreater(len(values), took * 10)
        self.s.send("drag", *where(40 + 54, "end"))
        self.immersion("0.5")

    def test_psl_spaced_starts_anew(self):
        """In the middle of a drag and with a view of the room, of which nobody hears the end."""
        self.s.action("room_on")
        self.wait_ground("control", "room", ACCENT)
        r = self.s.wait_region("control", "volume")
        self.s.look("control", "volume")
        for phase, dx in ("begin", 0.0), ("move", 54.0):
            self.s.send("drag", ("id", "control"), ("region", "volume"), ("phase", phase), ("x", r.mid[0] + dx), ("y", r.mid[1]),
                        ("dx", dx), ("dy", 0.0), ("held", 0))
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["90"], text="the volume")
        self.s.sock.close()
        self.s.accept()
        self.s.wait_shown("control")
        self.wait_ground("control", "room", TILE)
        before = self.s.pixels("control")[2]
        self.s.action("volume_down")
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["85"], text="the volume key")
        self.s.wait(lambda: self.s.pixels("control")[2] != before, text="the slider follows")

    def test_volume_keys(self):
        for name, value in ("volume_up", "45"), ("volume_up", "50"), ("volume_down", "45"):
            self.s.action(name)
            self.s.wait(lambda: self.lines("wpctl")[-1:] == [value], text="volume " + value)
        self.assertFalse(self.s.shown("volume"), "the control centre shows it")
        self.s.click("control", "close")
        self.s.wait_hidden("control")
        self.s.action("volume_up")
        self.s.wait_shown("volume")
        for i in range(24):
            self.s.action("volume_up")
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["100"], text="the highest volume")

    def test_what_does_not_exist(self):
        self.message("bluetooth")

    def test_holding_is_clicking(self):
        self.s.hold("control", "recenter")
        self.did("do", name="recenter")

    def test_keyboard(self):
        self.s.window("editor")
        self.s.click("control", "keyboard")
        if "keyboard" in self.s.panels:
            self.s.wait_shown("keyboard")
            self.s.wait_hidden("control")

    def test_battery_and_time(self):
        """What the machine says is drawn when it changes, and nothing is drawn when nothing changes."""
        self.s.pump(1)
        if time.localtime().tm_sec < 50:
            before = self.s.panels["control"].commits
            self.s.pump(3)
            self.assertEqual(self.s.panels["control"].commits, before)
        before = self.s.pixels("control")[2]
        self.battery, self.charging, self.online = 12, "Charging", False
        self.machine()
        self.look_again()
        self.s.wait(lambda: self.s.pixels("control")[2] != before, 35, "the battery")
        self.keep("control", "control-charging-offline")


class Scenery(Machine):
    """The tile for the scenery, and the immersion that goes with it (6.6)."""

    def setUp(self):
        super().setUp()
        self.open("control")

    def told(self, environment, immersion):
        """What psl-spaced was told last"""
        now = lambda: (self.s.settings.get("environment"), self.s.sent("immersion")[-1]["value"])
        self.s.wait(lambda: now() == (environment, immersion), text="%s, not %s" % ((environment, immersion), now()))

    def pinch(self, environment, immersion, color):
        self.s.click("control", "environment")
        self.s.look()
        self.told(environment, immersion)
        self.wait_ground("control", "environment", color)

    def rows(self):
        """The rows of the menu that is open: (its mark, whether it is faint)"""
        self.s.wait_shown("menu")
        self.s.look()
        self.s.pump(0.2)
        regions, found = self.s.panels["menu"].regions, []
        for i in range(sum(n.startswith("item:") for n in regions)):
            r = regions["item:%d" % i]
            bright = lambda x0, x1: max(max(self.color("menu", x0 + k / 2, r.y + 14 + j / 2)) for k in range(2 * (x1 - x0)) for j in range(56))
            found.append((bright(24, 48) > 80, bright(62, 100) < 160))
        return found

    def test_on_and_off(self):
        self.wait_ground("control", "environment", TILE)
        self.pinch("lake", "0.5", ACCENT)
        lake = self.second_line("environment")
        self.saved("environment=lake")
        self.saved("immersion=0.5")
        self.keep("control", "control-scenery")
        self.pinch("none", "0", TILE)
        self.saved("# psl-shell", "environment")
        self.s.cmd("set environment night")
        self.told("night", "0.5")
        self.wait_ground("control", "environment", ACCENT)
        self.assertNotEqual(self.second_line("environment"), lake)
        self.pinch("none", "0", TILE)
        self.pinch("night", "0.5", ACCENT)

    def test_immersion(self):
        """It goes back to what it was before, and is not touched when there is something to see already."""
        self.s.cmd("set immersion 0.2")
        self.told("none", "0.2")
        self.pinch("lake", "0.2", ACCENT)
        self.s.send("immersion", ("value", 0.9), ("phase", "end"))  # the crown
        self.s.cmd("set environment studio")
        self.told("studio", "0.9")
        self.s.cmd("set environment none")
        self.told("none", "0.2")
        self.pinch("studio", "0.2", ACCENT)
        self.s.cmd("set immersion 0")
        self.told("studio", "0")
        self.s.cmd("set environment clouds")
        self.told("clouds", "0.5")

    def test_almost_no_immersion(self):
        """The crown and the slider seldom stop at exactly 0. Nobody would see anything of the scenery they have just chosen."""
        for value, then in ("0.01", "0.5"), ("0.09", "0.5"), ("0.1", "0.1"):
            self.s.cmd("set environment none")
            self.s.cmd("set immersion " + value)
            self.told("none", value)
            self.pinch("lake", then, ACCENT)
            self.pinch("none", value, TILE)
        self.s.send("immersion", ("value", 0.05), ("phase", "move"))
        self.s.send("immersion", ("value", 1.4e-17), ("phase", "end"))
        self.pinch("lake", "0.5", ACCENT)

    def test_getting_ready(self):
        """The picture of a scenery is computed first. Until it is there the tile says so."""
        self.pinch("lake", "0.5", ACCENT)
        lake = self.second_line("environment")
        for end in lambda: self.s.send("surroundings", ("ready", 1)), self.s.again:  # a new psl-spaced begins from the start
            self.s.send("surroundings", ("ready", 0))
            self.s.wait(lambda: self.second_line("environment") != lake, text="another line")
            self.assertEqual(self.edge("control", "environment"), ACCENT)
            self.keep("control", "control-scenery-getting-ready")
            end()
            self.s.wait_shown("control")
            self.s.wait(lambda: self.second_line("environment") == lake, text="its name")

    def test_the_next_start(self):
        """What is in the file is not changed, and the scenery there is the last one"""
        for immersion in "0", "0.7":
            self.s.stop()
            self.write("config/psl-desktop/shell.conf", "environment=night\nimmersion=%s\n" % immersion)
            self.s = Shell(EXE, env=dict(self.env, XDG_CONFIG_HOME=self.path("config")))
            self.s.wait_shown("library")
            self.told("night", immersion)
        self.open("control")
        self.pinch("none", "0", TILE)
        self.pinch("night", "0.5", ACCENT)

    def test_menu(self):
        self.s.cmd("set environment clouds")
        self.told("clouds", "0.5")
        r = self.s.wait_region("control", "environment")
        where = ("id", "control"), ("region", "environment"), ("x", r.mid[0]), ("y", r.mid[1])
        self.s.look("control", "environment")
        self.s.send("down", *where)
        self.s.send("long", *where)
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("menu"), "not before the pinch is over: its end would choose something")
        self.s.send("up", *where, ("long", 1))
        menu = self.s.wait_shown("menu")
        self.assertEqual((menu.parent, menu.at[0], menu.at[2]), ("control", r.mid[0], "below"))
        self.assertGreaterEqual(menu.at[1], r.y + r.h)
        self.assertEqual(self.rows(), [(i == 1, False) for i in range(5)])
        self.keep("menu", "menu-scenery")
        self.s.click("menu", "item:2")
        self.s.wait_hidden("menu")
        self.told("night", "0.5")
        self.assertTrue(self.s.shown("control"))
        self.s.hold("control", "environment")
        self.s.wait_shown("menu")
        self.s.hold("menu", "item:4")
        self.told("none", "0")
        self.wait_ground("control", "environment", TILE)
        self.s.hold("control", "environment")
        self.assertEqual(self.rows(), [(i == 4, False) for i in range(5)])

    def test_it_cannot_be_drawn(self):
        """The tile is faint and says why. A scenery that is chosen all the same does not make the room dark."""
        usual, reasons = self.edge("control", "environment"), set()
        self.pinch("lake", "0.5", ACCENT)
        self.s.cmd("set immersion 0")
        for battery, word in enumerate(("no", "cpu")):
            self.s.surroundings = word
            self.s.log.clear()
            self.s.again()
            self.did("set")  # all of the settings, as after every connection
            self.s.wait_shown("control")
            self.s.wait(lambda: self.edge("control", "environment") not in (usual, ACCENT), text="a faint tile: " + word)
            faint = self.edge("control", "environment")
            self.keep("control", "control-scenery-" + word)
            before = self.picture("control")
            self.write("root/sys/class/power_supply/battery/capacity", "%d\n" % battery)
            self.look_again()
            self.new_picture("control", before)
            self.assertEqual(self.edge("control", "environment"), faint, "it knows this from psl-spaced, not from the machine")
            self.message("environment")
            reasons.add(self.s.pixels("toast")[2])
            before = self.picture("toast")
            self.s.hold("control", "environment")
            self.new_picture("toast", before)
            self.assertFalse(self.s.shown("menu"))
            self.assertEqual(self.s.sent("set"), [])
            self.s.cmd("set environment night")
            self.s.cmd("set environment lake")
            self.told("lake", "0")
        self.assertEqual(len(reasons), 2)
        self.s.surroundings = None  # one that says nothing about it
        self.s.again()
        self.s.wait_shown("control")
        self.wait_ground("control", "environment", ACCENT)


class Safety(Machine):
    def test_walking_away(self):
        """It is said once each time."""
        say = lambda on: (self.s.send("safety", ("on", on)), self.s.pump(0.3))
        say(1)
        self.s.wait_shown("toast")
        self.keep("toast", "toast-safety")
        first = self.picture("toast")
        say(1)
        say(0)
        self.assertEqual(self.picture("toast"), first)
        say(1)
        self.new_picture("toast", first)
        self.s.again()
        self.s.wait_shown("library")
        self.s.pump(0.3)
        before = self.picture("toast")
        say(1)  # by a new psl-spaced
        self.new_picture("toast", before)


class Lock(Case):
    def test_it_did_not_know_yet(self):
        """8.2: psl-spaced has locked by itself, and what psl-shell has just said is about the time before: it finds out"""
        hello = self.s._on_hello

        def and_locks(*what):
            hello(*what)
            self.s.mode = "shut"
            self.s.send("mode", ("name", "shut"))
        self.s._on_hello, self.s.mode = and_locks, "setup"
        self.s.log.clear()
        self.s.again()
        self.assertEqual(self.did("mode"), {"name": "open", "from": "setup"})
        self.s.wait(lambda: self.s.mode == "open", text="psl-shell knows that it is locked, and there is no PIN")
        self.s.wait_shown("library")


class Snapshots(Machine):
    def prepare(self):
        super().prepare()
        self.write("bin/window.ppm", b"P6\n3 2\n255\n" + bytes(range(10, 28)))

    def files(self):
        folder = os.path.join(self.s.dir, "Pictures")
        return sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".png")) if os.path.isdir(folder) else []

    def test_snapshot(self):
        self.s.window("editor", focus=0)
        self.s.window("mail")
        self.open("control")
        self.message("screenshot")
        self.assertRegex(self.files()[0], r"/window-\d{4}-\d\d-\d\d-\d{6}\.png$")
        self.assertEqual(png_read(self.files()[0]), (3, 2, [bytes(range(10, 19)), bytes(range(19, 28))]))
        self.assertRegex(self.lines("psl-spacectl")[0], r"^dump mail /\S+\.ppm$")
        for i in range(2, 5):  # some of them in the same second
            self.s.action("screenshot")
            self.s.wait(lambda: len(self.files()) == i, text="%d pictures" % i)
        self.assertFalse(os.path.exists(self.lines("psl-spacectl")[0].split()[-1]))

    def test_nothing_to_take(self):
        self.open("control")
        self.message("screenshot")
        self.s.window("mail", focus=0)
        self.message("screenshot")
        self.assertEqual(self.lines("psl-spacectl"), [])
        self.s.window("mail", focus=1)
        self.write("bin/refuse", "ERR window mail has no picture\n")
        self.message("screenshot")
        os.unlink(self.path("bin/refuse"))
        for rubbish in b"", b"P6\n3 2\n255\n123", b"P5\n1 1\n255\n1", b"P6\n99999 99999\n255\n", b"P6\n0 5\n255\n", b"P6 -1 -1 255 ":
            self.write("bin/window.ppm", rubbish)
            self.message("screenshot")
        os.unlink(self.path("bin/window.ppm"))
        self.message("screenshot")
        self.assertEqual(self.files(), [])

    def start_again(self):
        """psl-shell has ended, and is started again in the same session"""
        self.s.sock.close()
        self.s.errors.close()
        self.s.panels = {}
        self.s.start()
        self.s.wait_shown("library")

    def raw(self):
        """The files that psl-spaced has written for it and that are still there"""
        return [f for f in os.listdir(self.s.dir) if f.startswith("psl-shell-picture")]

    def view(self, n, kind="view"):
        """The newest of n files is a picture of the whole view"""
        self.s.wait(lambda: len(self.files()) == n, text="%d pictures" % n)
        new = max(self.files(), key=os.path.getmtime)
        self.assertRegex(new, r"/%s-\d{4}-\d\d-\d\d-\d{6}(-\d)?\.png$" % kind)
        self.s.wait(lambda: not self.raw(), text="the raw picture is removed")
        if kind == "view":
            self.assertEqual(png_read(new), (2, 1, [bytes(range(6))]))

    def test_the_whole_view(self):
        """Chosen from the menu it is taken at once, when the control centre is really gone, and is what is taken from now on"""
        self.s.window("mail")
        self.open("control")
        self.s.hold("control", "screenshot")
        menu = self.s.wait_shown("menu")
        r = self.s.panels["control"].regions["screenshot"]
        self.assertEqual((menu.parent, menu.at[0], menu.at[2]), ("control", r.mid[0], "below"))
        self.assertEqual(Scenery.rows(self), [(True, False), (False, False)])
        self.keep("menu", "menu-picture")
        name = self.second_line("screenshot")
        self.s.click("menu", "item:1")
        self.s.wait_hidden("control")
        self.view(1)
        self.assertGreater(self.s.when["picture", None] - self.s.when["hide", "control"], 0.4)
        self.s.wait_shown("toast")
        self.saved("picture=view")
        self.s.pump(1)
        self.assertEqual([p.id for p in self.s.panels.values() if p.shown and p.kind in ("library", "control", "menu")], [])
        self.open("control")
        self.assertNotEqual(self.second_line("screenshot"), name)
        self.keep("control", "control-picture-view")
        self.s.click("control", "screenshot")
        self.s.wait_hidden("control")
        self.view(2)
        self.assertGreater(self.s.when["picture", None] - self.s.when["hide", "control"], 0.4)
        self.open("control")
        self.s.hold("control", "screenshot")
        self.assertEqual(Scenery.rows(self), [(False, False), (True, False)])
        self.s.click("menu", "item:0")
        self.view(3, "window")
        self.saved("# psl-shell", "picture")
        self.assertTrue(self.s.shown("control"))
        self.assertEqual(len(self.s.sent("picture")), 2)

    def test_a_view_of_a_slow_one(self):
        """The time begins when psl-spaced says that the control centre goes away"""
        self.s.cmd("set picture view")
        self.open("control")
        update, self.s._update = self.s._update, lambda why: None
        self.s.click("control", "screenshot")
        self.did("hide", id="control")
        self.s.pump(0.8)
        self.assertEqual(self.s.sent("picture"), [])
        self.s._update, gone = update, time.monotonic()
        update("asked")
        self.view(1)
        self.assertGreater(self.s.when["picture", None] - gone, 0.4)

    def test_a_large_view(self):
        """The panels do not have to wait until all of it is in the PNG. The thread that writes it, and those of libraries, do
        not take the signals that end the program: the loop would not wake up."""
        side = 3000
        self.s.view = b"P6\n%d %d\n255\n" % (side, side) + os.urandom(3 * side * side)
        self.s.cmd("screenshot view")
        self.did("picture")
        begin = time.monotonic()
        self.open("control")
        opened = time.monotonic()
        pid, takes = str(self.s.proc.pid), {}
        for thread in os.listdir("/proc/%s/task" % pid):
            with open("/proc/%s/task/%s/status" % (pid, thread)) as f:
                blocked = int(re.search(r"SigBlk:\s*(\w+)", f.read()).group(1), 16)
            takes[thread] = [n for n in (signal.SIGINT, signal.SIGTERM) if not blocked >> n - 1 & 1]
        self.assertFalse(self.s.shown("toast"))
        self.assertGreater(len(takes), 1)
        self.assertEqual([t for t in takes if takes[t] and t != pid], [])
        self.s.wait(lambda: self.s.shown("toast"), 60, "the message that it is saved")
        self.assertGreater(time.monotonic() - opened, opened - begin)
        with open(self.files()[0], "rb") as f:
            self.assertEqual(struct.unpack(">2I", f.read(24)[16:]), (side, side))

    def test_the_end_in_the_middle(self):
        """psl-shell ends while it is saving a picture. It still gets three seconds: then it is all there, or nothing is"""
        folder = os.path.join(self.s.dir, "Pictures")

        def end():
            self.s.wait(lambda: os.path.isdir(folder) and os.listdir(folder), text="the beginning of the file")
            self.assertEqual(self.files(), [], "it has its name already: the picture is too small for this test")
            begin = time.monotonic()
            self.s.proc.terminate()
            self.assertEqual(self.s.proc.wait(10), 0)
            self.assertEqual(self.raw(), [])
            return time.monotonic() - begin
        # One that is soon through
        side = 1200
        self.s.view = b"P6\n%d %d\n255\n" % (side, side) + os.urandom(3 * side * side)
        self.s.cmd("screenshot view")
        self.did("picture")
        end()
        self.assertEqual(len(os.listdir(folder)), 1)
        with open(self.files()[0], "rb") as f:
            data = f.read()
        self.assertEqual((struct.unpack(">2I", data[16:24]), data[-8:-4]), ((side, side), b"IEND"))
        # One that is not: with only four values in it, all of it is short repetitions, and that takes longest
        shutil.rmtree(folder)
        self.start_again()
        side = 4500
        self.s.view = b"P6\n%d %d\n255\n" % (side, side) + os.urandom(3 * side * side).translate(bytes(i & 3 for i in range(256)))
        self.s.cmd("screenshot view")
        self.did("picture")
        self.assertGreater(end(), 2.9)
        self.assertEqual(os.listdir(folder), [])

    def test_what_a_crash_has_left(self):
        """The raw picture is large, and in a folder that is in the memory"""
        self.s.view = None
        self.s.cmd("screenshot view")
        name = self.did("picture")["file"]
        with open(name, "wb") as f:
            f.write(b"P6\n2 1\n255\n" + bytes(range(6)))
        self.s.proc.kill()
        self.s.proc.wait()
        self.assertEqual(self.raw(), [os.path.basename(name)])
        # Half a PNG that has no name yet. What only looks similar is somebody else's.
        others = ["view-2026-12-22-101112.png", "holiday.png.part", "window-seat.png.part", "window-2026-12-22.png.part"]
        folder = os.path.join(self.s.dir, "Pictures")
        os.makedirs(folder)
        for name in "view-2026-12-22-101112.png.part", "window-2026-12-22-101112-2.png.part", *others:
            open(os.path.join(folder, name), "w").close()
        self.start_again()
        self.assertEqual(self.raw(), [])
        self.assertEqual(sorted(os.listdir(folder)), sorted(others))

    def test_keys_and_commands(self):
        """What is not said is as the setting says; nothing is closed for it."""
        self.s.window("mail")
        self.open("control")
        self.s.cmd("screenshot view")
        self.view(1)
        self.s.action("screenshot")
        self.view(2, "window")
        self.s.cmd("set picture view")
        for i, ask in enumerate((lambda: self.s.action("screenshot"), lambda: self.s.cmd("screenshot"))):
            ask()
            self.view(3 + i)
        self.s.cmd("screenshot window")
        self.view(5, "window")
        self.assertTrue(self.s.shown("control"))
        for words in "screenshot room", "screenshot view now":
            self.s.cmd(words)
            self.s.wait(lambda: "unknown command: " + words in self.s.output(), text=words)
        self.assertEqual((len(self.files()), len(self.s.sent("picture"))), (5, 3))

    def test_a_view_without_a_window(self):
        self.open("control")
        faint = self.edge("control", "screenshot")
        self.assertNotEqual(faint, TILE)
        self.s.hold("control", "screenshot")
        self.assertEqual(Scenery.rows(self), [(True, True), (False, False)])
        self.s.click("menu", "item:0")
        self.s.pump(0.3)
        self.assertTrue(self.s.shown("menu"))
        self.s.click("menu", "item:1")
        self.view(1)
        self.open("control")
        self.s.look()
        self.wait_ground("control", "screenshot", TILE)

    def test_a_view_that_fails(self):
        self.s.cmd("set picture view")
        for what in "the last picture is not written yet", b"", b"P6\n2 1\n255\n123", b"P6\n0 1\n255\n":
            self.open("control")
            self.s.view = what
            self.message("screenshot")
            self.s.pump(0.1)
            self.assertEqual((self.files(), self.raw()), ([], []))
        self.s.view = b"P6\n2 1\n255\n" + bytes(range(6))
        self.write("nowhere", "a file in the place of the folder")
        self.s.stop()
        self.s = Shell(EXE, env=dict(self.env, XDG_PICTURES_DIR=self.path("nowhere")))
        self.s.wait_shown("library")
        before = self.picture("toast")
        self.s.cmd("screenshot view")
        self.new_picture("toast", before)
        self.assertEqual(self.raw(), [])

    def test_a_view_that_does_not_come(self):
        """psl-spaced does not answer, or too late, or ends"""
        self.s.view = None
        self.s.cmd("screenshot view")
        first = self.did("picture")["file"]
        self.message_of(lambda: self.s.cmd("screenshot view"))  # one at a time
        self.message_of(lambda: self.s.cmd("screenshot"))
        self.assertEqual(self.s.sent("picture"), [])
        before = self.picture("toast")
        self.s.again()  # the one that was asked is gone
        self.new_picture("toast", before)
        begin = time.monotonic()
        self.s.cmd("screenshot view")
        second = self.did("picture")["file"]
        self.assertNotEqual(first, second)
        self.s.pump(18)
        before = self.picture("toast")
        self.s.wait(lambda: self.picture("toast") not in (None, before), 5, "it gives up")
        self.assertTrue(19 < time.monotonic() - begin < 23)
        self.s.cmd("screenshot view")
        third = self.did("picture")["file"]
        for name in second, third:
            with open(name, "wb") as f:
                f.write(b"P6\n2 1\n255\n" + bytes(range(6)))
        self.s.send("picture", ("file", second), ("ok", 1), ("w", 2), ("h", 1))
        self.s.wait(lambda: not os.path.exists(second), text="too late: it is thrown away")
        self.assertEqual(self.files(), [])
        self.s.send("picture", ("file", third), ("ok", 1), ("w", 2), ("h", 1))
        self.view(1)

    def message_of(self, act):
        before = self.picture("toast")
        act()
        self.new_picture("toast", before)


class Bare(Case):
    """A machine that has nothing."""
    volume = None

    def test_reasons(self):
        self.open("control")
        self.keep("control", "control-bare")
        for region in "wifi", "volume", "light", "bluetooth", "screenshot":
            self.message(region)
        before = self.picture("toast")
        self.s.drag("control", "volume", [(20, 0), (40, 0)])
        self.new_picture("toast", before)
        self.s.action("volume_up")
        self.s.pump(0.3)
        self.assertEqual(self.lines("wpctl"), [])

    def test_who_may_read_it(self):
        """6.9: a message about the room is seen also while it is locked. Any other one is not, and has a panel of its own"""
        for _ in range(2):
            self.s.log.clear()
            self.s.send("safety", ("on", 0))
            self.s.send("safety", ("on", 1))
            self.assertEqual(self.did("show", id="toast").get("always"), "1")
            self.s.log.clear()
            self.s.action("volume_up")  # there is no sound device
            self.assertIsNone(self.did("show", id="toast").get("always"))
            self.did("drop", id="toast")


class Cable(Machine):
    def prepare(self):
        super().prepare()
        shutil.rmtree(self.path("root/sys/class/net/wlan0"))

    def test_network_without_wifi(self):
        self.open("control")
        self.wait_ground("control", "wifi", TILE)
        self.message("wifi")
        self.keep("control", "control-cable")


class Tasks(Case):
    has_sway = True

    def windows(self, *ids):
        for id in ids:
            self.sway.add(id, id, "The title of " + id)
            for other in self.s.windows:
                self.s.window(other, focus=0)
            self.s.window(id)
        self.cards(reversed(ids))

    def cards(self, ids):
        ids = ["win:" + i for i in ids]
        self.s.wait(lambda: self.buttons("tasks", "win:") == ids, text="the cards %s, not %s" % (ids, self.buttons("tasks", "win:")))

    def test_cards(self):
        self.windows("editor", "mail", "term")
        self.open("tasks")
        self.keep("tasks", "tasks")
        regions = self.s.panels["tasks"].regions
        self.assertEqual({n: r.kind for n, r in regions.items() if r.kind != "button"}, {"plate": "area"})
        a, b, c = (regions["win:" + i] for i in ("term", "mail", "editor"))
        self.assertEqual((a.y, a.x + 216, a.x), (b.y, b.x, c.x))
        self.assertEqual((a.w, a.h, regions["close:term"].w), (160, 72, 48))
        self.s.window("term", focus=0, visible=0, min=1)
        self.s.window("editor", focus=1)
        self.cards(["editor", "term", "mail"])
        self.s.click("tasks", "win:term")
        self.did("win", id="term", do="raise")
        self.s.wait_hidden("tasks")  # it makes way for the window
        self.cards(["term", "editor", "mail"])
        self.open("tasks")
        self.s.hold("tasks", "win:mail")
        self.assertEqual(self.did("win", id="mail", do="raise")["from"], "tasks")

    def draw_anew(self):
        for title in "Another title", "The title of editor":
            commits = self.s.panels["tasks"].commits
            self.sway.title("editor", title)
            self.s.wait(lambda: self.s.panels["tasks"].commits > commits, text="the cards with " + title)

    def test_highlights(self):
        self.windows("editor", "mail", "term")
        self.open("tasks")
        self.look_and_press("tasks", self.buttons("tasks"))

    def test_close(self):
        self.windows("editor", "mail")
        self.open("tasks")
        kill = "[con_id=%d] kill" % self.sway.cons["mail"]["id"]
        top = self.s.panels["tasks"].regions["plate"].y
        self.s.click("tasks", "close:mail")
        self.s.wait(lambda: kill in self.sway.commands, text=kill)
        self.s.gone("mail")
        self.cards(["editor"])
        self.assertEqual(self.s.panels["tasks"].regions["plate"].y, top, "the cards stay where they are")
        self.assertIn("editor", self.sway.cons)
        self.s.gone("editor")
        self.s.wait(lambda: set(self.buttons("tasks")) == {"home", "close"}, text="no cards")
        self.keep("tasks", "tasks-empty")

    def test_group(self):
        """Windows that stand together have a card each: it calls all of them, but closes only its own (3.13)."""
        self.windows("editor", "mail", "term")
        self.s.group("editor", "mail", "term")
        self.open("tasks")
        self.cards(["term", "mail", "editor"])
        self.s.click("tasks", "close:mail")
        self.s.wait(lambda: "mail" not in self.sway.cons, text="it was asked to close")
        self.s.gone("mail")
        self.cards(["term", "editor"])
        self.assertEqual(set(self.sway.cons), {"editor", "term"})
        self.assertEqual([w["host"] for w in self.s.windows.values()], ["editor", "editor"], "the others are still together")
        self.assertFalse(self.s.shown("dialog"))
        self.s.click("bar:editor", "min")
        self.did("win", id="editor", do="min")
        self.s.click("tasks", "win:term")
        self.did("win", id="term", do="raise")
        self.s.wait(lambda: all(w["visible"] for w in self.s.windows.values()), text="both are back")

    def test_close_all(self):
        self.windows("editor", "mail", "term")
        self.open("tasks")
        self.s.click("tasks", "close_all")
        self.s.wait_shown("dialog")
        self.keep("dialog", "tasks-close-all")
        self.s.click("dialog", "button:0")
        self.s.wait_hidden("dialog")
        self.s.pump(0.3)
        self.assertEqual(len(self.sway.cons), 3)
        self.s.click("tasks", "close_all")
        self.s.wait_shown("dialog")
        self.s.click("dialog", "button:1")
        self.s.wait(lambda: not self.sway.cons, text="all windows are asked to close")
        for id in "editor", "mail", "term":
            self.s.gone(id)
        self.windows("editor", "mail")
        shown = len(self.s.sent("show", id="dialog"))
        self.s.click("tasks", "close_all")
        self.s.wait(lambda: not self.sway.cons, text="both are asked to close")
        self.assertEqual(len(self.s.sent("show", id="dialog")), shown, "without a question")

    def test_ways_out(self):
        self.open("tasks")
        self.s.click("tasks", "home")
        self.assertEqual(self.s.wait_shown("library").shown_from, "tasks")
        self.open("tasks")
        self.s.click("tasks", "close")
        self.s.wait_hidden("tasks")

    def test_many(self):
        ids = ["editor", "mail", "term", "w" * 31, "w" * 30 + "x"] + ["window-%d" % i for i in range(11)]
        for i, id in enumerate(ids):
            self.s.window(id, focus=int(i == 15))
        self.s.wait(lambda: len(self.buttons("tasks", "win:")) == 12, text="12 cards")
        self.open("tasks")
        first = self.buttons("tasks", "win:")
        self.assertEqual(self.s.panels["tasks"].regions["list"].kind, "scroll")
        self.scroll("tasks", first[8], -500)
        self.s.wait(lambda: "win:editor" in self.buttons("tasks"), text="the last cards")
        self.keep("tasks", "tasks-many")
        self.scroll("tasks", "list", 500)
        self.s.wait(lambda: "win:editor" not in self.buttons("tasks"), text="the first cards again")
        self.scroll("tasks", "list", -500)
        self.s.wait(lambda: "win:editor" in self.buttons("tasks"), text="the last cards again")
        long = [n for n in self.buttons("tasks", "win:") if n.startswith("win:#")]
        self.assertEqual(len(long), 2)
        self.s.click("tasks", long[1])
        self.did("win", id="w" * 31, do="raise")
        for id in ids[3:]:
            self.s.gone(id)
        self.cards(["term", "mail", "editor"])

    def test_a_look_at_the_room(self):
        """It is out of sight for a while, and then as it was (8.3)."""
        ids = ["window-%d" % i for i in range(16)]
        for id in ids:
            self.s.window(id)
        self.open("tasks")
        self.s.wait(lambda: len(self.buttons("tasks", "win:")) == 12, text="12 cards")
        self.scroll("tasks", self.buttons("tasks", "win:")[8], -500)
        self.s.wait(lambda: "win:" + ids[0] in self.buttons("tasks"), text="the last cards")
        self.s.look_at_the_room(True)
        self.s.wait_hidden("tasks")
        self.s.look_at_the_room(False)
        self.s.wait_shown("tasks")
        self.s.pump(0.3)
        self.assertIn("win:" + ids[0], self.buttons("tasks"))

    def test_name_of_the_next_button(self):
        """Two buttons with the same name: it moves on to the one that is looked at now."""
        def under(region):
            r = self.s.panels["tasks"].regions[region]
            return self.s.panels["tip"].at[0] == r.x + r.w / 2
        self.windows("editor", "mail")
        self.open("tasks")
        self.s.look("tasks", "close:editor")
        self.s.wait_shown("tip")
        self.assertTrue(under("close:editor"))
        self.s.look("tasks", "close:mail")
        self.s.pump(1.0)
        self.assertTrue(self.s.shown("tip") and under("close:mail"))
        self.s.look()
        self.s.wait_hidden("tip")
        self.s.look("tasks", "close:editor")
        self.s.pump(0.3)  # not there yet
        self.s.look("tasks", "close:mail")
        self.s.wait_shown("tip")
        self.assertTrue(under("close:mail"))

    def test_window_in_between(self):
        """psl-spaced closes the panel for a window while psl-shell opens it once more: its close button works."""
        self.windows("editor")
        self.open("tasks")
        real = self.s._on_show

        def crossing(m, pairs, fds):
            if m["id"] == "tasks":
                self.s.panels["tasks"].wanted = False
                self.s._update("window")
                time.sleep(0.1)
            real(m, pairs, fds)
        self.s._on_show = crossing
        self.s.cmd("open tasks")
        self.s._on_show = real
        self.s.pump(0.3)
        self.assertTrue(self.s.shown("tasks"))
        self.s.click("tasks", "close")
        self.s.wait_hidden("tasks", 1)

    def test_opened_by_the_rules(self):
        """psl-spaced begins anew and does not know yet where the user is. What its rules open is told later, as "asked"."""
        self.open("library")
        self.s.cmd("close library")
        self.s.wait_hidden("library")
        self.s.sock.close()
        self.s.panels = {}
        self.s.accept()
        self.s.wait(lambda: "library" in self.s.panels and self.s.panels["library"].regions, text="told again")
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("library"))
        self.s.panels["library"].wanted = True
        self.s._update("asked")
        self.s.pump(0.2)
        self.assertTrue(self.s.shown("library"))
        self.s.cmd("close library")
        self.s.wait_hidden("library", 1)


@unittest.skipUnless(shutil.which("dbus-daemon") and shutil.which("gdbus"), "needs dbus-daemon and gdbus")
class Notes(Case):
    has_bus = True

    def setUp(self):
        super().setUp()
        self.owned()
        self.bus.listen()
        self.s.wait(lambda: any("is owned by" in line for line in self.bus.lines), text="gdbus monitor")

    def owned(self):
        def ask():
            done = subprocess.run(["gdbus", "call", "--address", self.bus.address, "--dest", "org.freedesktop.DBus", "--object-path", "/",
                                   "--method", "org.freedesktop.DBus.NameHasOwner", self.bus.NAME], capture_output=True, text=True)
            return "true" in done.stdout
        self.s.wait(ask, text="psl-shell has the name")

    def cards(self):
        """The numbers of the cards that can be clicked, from the top"""
        return [int(n[5:]) for n in self.buttons("notes", "note:")]

    def wait_cards(self, ids):
        self.s.wait(lambda: self.cards() == list(ids), text="the cards %s, not %s" % (list(ids), self.cards()))

    def closed(self, id, why):
        self.s.wait(lambda: (id, str(why)) in self.bus.signals("NotificationClosed"),
                    text="%d closed because of %d: %s" % (id, why, self.bus.signals("NotificationClosed")))

    def test_service(self):
        self.assertEqual(self.bus.call("GetServerInformation"), "('psl-shell', 'PICO Space Linux', '1', '1.2')")
        self.assertEqual(self.bus.call("GetCapabilities"), "(['actions', 'body', 'icon-static', 'persistence'],)")

    def test_popup(self):
        id = self.bus.notify("Only a title")
        begin = time.monotonic()
        p = self.s.wait_shown("popup")
        self.assertEqual((p.kind, p.w, p.h, p.regions["popup"].kind), ("popup", 400, 72, "button"))
        other = self.bus.notify("The next one", "with a body")
        self.s.wait(lambda: self.s.panels["popup"].h == 88, text="the next one takes its place")
        self.keep("popup", "popup")
        self.assertTrue(self.s.shown("popup"))
        self.s.wait_hidden("popup")
        self.assertTrue(4.8 < time.monotonic() - begin < 7, time.monotonic() - begin)
        self.wait_cards([other, id])
        self.assertEqual(self.bus.signals("NotificationClosed"), [])
        # It opens the panel, and waits while it is looked at.
        self.bus.notify("Look")
        self.s.wait_shown("popup")
        self.s.look("popup", "popup")
        self.s.pump(6)
        self.assertTrue(self.s.shown("popup"))
        self.s.look()
        self.s.wait_hidden("popup")
        self.bus.notify("Click", actions=("default", "Open"))
        self.s.click("popup", "popup")
        self.s.wait_shown("notes")
        self.s.wait_hidden("popup")
        self.assertEqual(self.bus.signals("ActionInvoked"), [])

    def test_urgent(self):
        self.s.cmd("set dnd 1")
        quiet = self.bus.notify("Nobody is disturbed")
        self.wait_cards([quiet])
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("popup"))
        urgent = self.bus.notify("Fire", "in the kitchen", hints="{'urgency': <byte 2>}")
        self.s.wait_shown("popup")
        self.keep("popup", "popup-urgent")
        before = self.s.pixels("popup")[2]
        self.s.cmd("set dnd 0")
        self.bus.notify("Something else")
        self.s.pump(5.5)
        self.assertTrue(self.s.shown("popup"), "it stays until it is clicked")
        self.assertEqual(self.s.pixels("popup")[2], before)
        self.bus.call("CloseNotification", urgent)
        self.s.wait_hidden("popup")
        self.closed(urgent, 3)
        self.s.cmd("set dnd 1")
        urgent = self.bus.notify("Fire", hints="{'urgency': <byte 2>}")
        self.s.wait_shown("popup")
        self.assertEqual(self.bus.notify("It is out", replaces=urgent), urgent)
        self.s.wait_hidden("popup", 3)
        self.s.cmd("set dnd 0")
        self.bus.notify("Not urgent")
        self.s.wait_shown("popup")
        self.s.cmd("set dnd 1")
        self.s.wait_hidden("popup", 3)

    def test_two_urgent_ones(self):
        """One that stays does not keep the next one of its kind from being seen: that one comes when the first has gone."""
        hot = "{'urgency': <byte 2>}"
        a = self.bus.notify("Fire", hints=hot)
        self.s.wait_shown("popup")
        first = self.picture("popup")
        self.bus.notify("Not urgent, with a body", "that is the reason why it would be higher")
        b = self.bus.notify("Water", "in the cellar", hints=hot, timeout=1000)
        c = self.bus.notify("Smoke", hints="{'urgency': <byte 2>, 'transient': <true>}")
        self.s.pump(1.5)
        self.assertEqual(self.picture("popup"), first)
        self.assertNotIn(b, [i for i, _ in self.bus.signals("NotificationClosed")], "nobody has seen it")
        self.bus.call("CloseNotification", a)
        self.s.wait(lambda: self.s.shown("popup") and self.s.panels["popup"].h == 88, text="the second one, not the one that is not urgent")
        self.bus.call("CloseNotification", b)
        self.s.wait(lambda: self.s.shown("popup") and self.s.panels["popup"].h == 72, text="the third one")
        self.bus.call("CloseNotification", c)
        self.s.wait_hidden("popup")
        # Clicked, one that is not kept in the panel makes room for the next one as well.
        self.bus.notify("Smoke", hints="{'urgency': <byte 2>, 'transient': <true>}")
        self.s.wait_shown("popup")
        b = self.bus.notify("Water", "in the cellar", hints=hot)
        self.s.click("popup", "popup")
        self.s.wait(lambda: self.s.shown("popup") and self.s.panels["popup"].h == 88, text="the second one")
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("popup"))
        self.bus.call("CloseNotification", b)
        self.s.wait_hidden("popup")
        # In the panel all of them can be seen: afterwards none of them comes up again.
        a, b = self.bus.notify("Fire", hints=hot), self.bus.notify("Water", hints=hot)
        self.s.wait_shown("popup")
        self.open("notes")
        self.s.wait_hidden("popup")
        self.s.click("notes", "close")
        self.s.wait_hidden("notes")
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("popup"))
        # In the time in which nobody is to be disturbed the same.
        self.s.cmd("set dnd 1")
        a, b = self.bus.notify("Fire", hints=hot), self.bus.notify("Water", "in the cellar", hints=hot)
        self.s.wait_shown("popup")
        self.bus.call("CloseNotification", a)
        self.s.wait(lambda: self.s.panels["popup"].h == 88, text="the second one")

    def test_unread(self):
        """The bell in the control centre has a number until the panel has been opened."""
        self.open("control")
        self.s.pump(0.2)
        plain = self.color("control", 496 + 16 - 7, 56 - 16)
        self.bus.notify("One")
        self.s.wait(lambda: self.color("control", 496 + 16 - 7, 56 - 16) == (0xC4, 0x39, 0x2C), text="the number")
        self.s.click("control", "notes")
        self.s.wait_shown("notes")
        self.s.wait(lambda: self.color("control", 496 + 16 - 7, 56 - 16) == plain, text="no number")
        self.bus.notify("Another one, seen at once")
        self.s.pump(0.3)
        self.assertEqual(self.color("control", 496 + 16 - 7, 56 - 16), plain)
        self.assertFalse(self.s.shown("popup"), "the panel shows it already")

    def test_replace(self):
        a = self.bus.notify("10 %")
        b = self.bus.notify("Something else")
        self.wait_cards([b, a])
        self.assertEqual(self.bus.notify("20 %", replaces=a), a)
        self.wait_cards([a, b])
        self.s.wait_shown("popup")
        before = self.s.pixels("popup")[2]
        self.assertEqual(self.bus.notify("30 %", replaces=a), a)
        self.s.wait(lambda: self.s.pixels("popup")[2] != before, text="the popup follows")
        self.assertEqual(self.bus.notify("A number of its own", replaces=1234), 1234)
        self.wait_cards([1234, a, b])
        self.assertEqual(self.bus.signals("NotificationClosed"), [])

    def test_actions(self):
        id = self.bus.notify("A letter", "Read it?", actions=("yes", "Yes", "no", "No", "default", "Open"))
        self.open("notes")
        self.keep("notes", "notes-actions")
        self.assertEqual(self.buttons("notes", "act:"), ["act:%d:0" % id, "act:%d:1" % id])
        self.s.click("notes", "act:%d:1" % id)
        self.closed(id, 2)
        self.assertEqual(self.bus.signals("ActionInvoked"), [(id, "no")])
        self.wait_cards([])
        id = self.bus.notify("A letter", actions=("default", "Open"))
        self.wait_cards([id])
        self.s.click("notes", "note:%d" % id)
        self.closed(id, 2)
        self.assertIn((id, "default"), self.bus.signals("ActionInvoked"))
        id = self.bus.notify("A letter", actions=("default", "Open"), hints="{'resident': <true>}")
        self.wait_cards([id])
        self.s.click("notes", "note:%d" % id)
        self.s.wait(lambda: (id, "default") in self.bus.signals("ActionInvoked"), text="the default action")
        self.s.pump(0.2)
        self.assertEqual(self.cards(), [id], "it stays")
        self.assertNotIn(id, [i for i, _ in self.bus.signals("NotificationClosed")])

    def test_its_application(self):
        """A click brings the application to the front."""
        self.s.window("mail", focus=0)
        self.s.window("editor")
        a = self.bus.notify("By its entry", app="x", hints="{'desktop-entry': <'mail'>}")
        b = self.bus.notify("By its name", app="Mail")
        c = self.bus.notify("Nobody", app="nobody")
        self.open("notes")
        self.keep("notes", "notes-applications")
        for id in a, b:
            self.s.click("notes", "note:%d" % id)
            self.assertEqual(self.did("win", id="mail", do="raise")["from"], "notes")
            self.closed(id, 2)
            self.s.wait_hidden("notes")  # it makes way for the window
            self.open("notes")
        self.s.click("notes", "note:%d" % c)
        self.closed(c, 2)
        self.assertEqual(self.s.sent("win"), [])

    def test_time_runs_out(self):
        id = self.bus.notify("Short", app="x", actions=("a", "A"), timeout=1)
        self.assertEqual(self.bus.signals("NotificationClosed"), [], "it can be read, and its program knows its number")
        self.s.wait_shown("popup")
        self.closed(id, 1)
        self.s.wait_hidden("popup", 3)
        self.s.wait(lambda: not self.buttons("notes", "act:"), text="no actions: its program does not listen any more")
        self.wait_cards([id])
        never = self.bus.notify("Never", timeout=0)
        self.s.wait_shown("popup")
        self.s.wait_hidden("popup")
        looked_at = self.bus.notify("Looked at", timeout=1200)
        self.s.wait_shown("popup")
        self.s.look("popup", "popup")
        self.s.pump(2)
        self.assertTrue(self.s.shown("popup"))
        self.assertNotIn((looked_at, "1"), self.bus.signals("NotificationClosed"))
        self.s.look()
        self.closed(looked_at, 1)
        self.s.wait_hidden("popup")
        self.assertNotIn((never, "1"), self.bus.signals("NotificationClosed"))
        self.bus.call("CloseNotification", id)
        self.wait_cards([looked_at, never])

    def test_transient(self):
        id = self.bus.notify("Volume", hints="{'transient': <true>}", timeout=1000)
        self.s.wait_shown("popup")
        self.assertEqual(self.cards(), [])
        self.s.wait_hidden("popup", 3)
        self.closed(id, 1)
        a = self.bus.notify("One", hints="{'transient': <true>}")
        b = self.bus.notify("Two")
        self.closed(a, 1)
        self.wait_cards([b])
        self.s.cmd("set dnd 1")
        c = self.bus.notify("Three", hints="{'transient': <uint32 1>}")
        self.closed(c, 1)
        self.assertEqual(self.cards(), [b])
        self.s.cmd("set dnd 0")
        d = self.bus.notify("Four", hints="{'transient': <true>}", actions=("default", "Open"))
        self.s.click("popup", "popup")
        self.closed(d, 2)
        self.assertEqual(self.bus.signals("ActionInvoked"), [(d, "default")])
        self.s.wait_hidden("popup")
        self.assertFalse(self.s.shown("notes"), "it would not be there")

    def test_close(self):
        a, b = self.bus.notify("a"), self.bus.notify("b")
        self.bus.call("CloseNotification", b)
        self.closed(b, 3)
        self.wait_cards([a])
        self.s.wait_hidden("popup", 3)
        with self.assertRaisesRegex(RuntimeError, "no notification 77"):
            self.bus.call("CloseNotification", 77)

    def test_highlights(self):
        self.bus.notify("Without a button", "but with a body")
        self.bus.notify("Two buttons", actions=("a", "One", "b", "Two"))
        self.bus.notify("Four buttons", actions=("a", "One", "b", "Two", "c", "Three", "d", "Four"), hints="{'urgency': <byte 2>}")
        self.open("notes")
        self.look_and_press("notes", self.buttons("notes"))

    def test_clear(self):
        ids = [self.bus.notify("Number %d" % i) for i in range(4)]
        self.open("notes")
        asks = lambda: self.s.panels["notes"].regions["clear"].w > 56
        self.s.click("notes", "clear")
        self.s.wait(asks, text="the question")
        self.keep("notes", "notes-clear")
        self.s.wait(lambda: not asks(), text="it has forgotten the click")
        self.s.click("notes", "clear")
        self.s.wait(asks, text="the question again")
        self.assertEqual(len(self.cards()), 4)
        self.s.click("notes", "clear")
        for id in ids:
            self.closed(id, 2)
        self.wait_cards([])
        self.s.wait(lambda: "clear" not in self.s.panels["notes"].regions, text="nothing to clear")
        self.keep("notes", "notes-empty")

    def test_delete(self):
        a, b = self.bus.notify("a"), self.bus.notify("b")
        self.open("notes")
        self.s.hold("notes", "note:%d" % a)
        menu = self.s.wait_shown("menu")
        self.assertEqual(menu.parent, "notes")
        self.s.click("menu", "item:0")
        self.closed(a, 2)
        self.wait_cards([b])

    def test_ways_out(self):
        self.open("notes")
        self.s.click("notes", "home")
        self.assertEqual(self.s.wait_shown("library").shown_from, "notes")
        self.open("notes")
        self.s.click("notes", "close")
        self.s.wait_hidden("notes")

    def test_scroll(self):
        ids = [self.bus.notify("Number %d" % i, "with a body") for i in range(14)][::-1]
        self.open("notes")
        self.s.wait(lambda: "list" in self.s.panels["notes"].regions, text="more than fits")
        shown = self.cards()
        self.assertEqual(shown, ids[:len(shown)])
        self.assertTrue(5 < len(shown) < 10, shown)
        view = self.s.panels["notes"].regions["list"]
        self.scroll("notes", "note:%d" % ids[4], -60, 10)
        at = self.s.panels["notes"].regions["note:%d" % ids[4]].y
        self.s.pump(1)
        self.assertLess(self.s.panels["notes"].regions["note:%d" % ids[4]].y, at - 5, "it goes on for a while")
        for _ in range(4):
            self.scroll("notes", "list", -400)
        self.s.pump(1.5)
        shown = self.cards()
        self.assertEqual(shown, ids[-len(shown):])
        for r in self.s.panels["notes"].regions.values():
            if r.name.startswith("note:"):
                self.assertTrue(view.y - 0.01 <= r.y and r.y + r.h <= view.y + view.h + 0.01, r.name)
        # A new one does not move what is being read.
        last = self.s.panels["notes"].regions["note:%d" % ids[-2]].y
        self.bus.notify("A new one")
        self.s.pump(0.3)
        self.assertAlmostEqual(self.s.panels["notes"].regions["note:%d" % ids[-2]].y, last)
        self.s.click("notes", "close")
        self.s.wait_hidden("notes")
        self.s.wait(lambda: self.cards()[1:3] == ids[:2], text="it begins at the top the next time")

    def test_a_look_at_the_room(self):
        """It is out of sight for a while, and then as it was (8.3)."""
        ids = [self.bus.notify("Number %d" % i, "with a body") for i in range(14)]
        self.open("notes")
        self.s.wait(lambda: "list" in self.s.panels["notes"].regions, text="more than fits")
        for _ in range(4):
            self.scroll("notes", "list", -400)
        self.s.pump(1.5)
        before = self.s.pixels("notes")[2]
        shown = self.cards()
        self.s.click("notes", "clear")
        asks = lambda: self.s.panels["notes"].regions["clear"].w > 56
        self.s.wait(asks, text="the question")
        self.s.look_at_the_room(True)
        self.s.wait_hidden("notes")
        self.s.look_at_the_room(False)
        self.s.wait_shown("notes")
        self.s.pump(0.3)
        self.assertEqual((self.cards(), asks()), (shown, True))
        self.s.wait(lambda: not asks(), text="it has forgotten the click")
        self.s.look()
        self.s.wait(lambda: alike(self.s.pixels("notes")[2], before), text="the same cards, those that are new marked as before")

    def test_no_more_than_100(self):
        for i in range(104):
            self.s.cmd("notify number %d" % i)
        self.s.wait(lambda: self.bus.signals("NotificationClosed") == [(i, "1") for i in range(1, 5)], text="the oldest ones go")
        self.wait_cards([104 - i for i in range(len(self.cards()))])
        self.open("notes")
        self.s.click("notes", "clear")
        self.s.click("notes", "clear")
        self.wait_cards([])
        self.s.wait(lambda: len(self.bus.signals("NotificationClosed")) == 104, text="104 signals")

    def test_pictures(self):
        pixels = "<(int32 2, int32 2, int32 8, true, int32 8, int32 4, [%s])>" % ", ".join("byte %d" % b for b in (200, 30, 40, 255) * 4)
        self.bus.notify("Pixels", hints="{'image-data': %s}" % pixels)
        self.s.wait_shown("popup")
        self.s.wait(lambda: self.color("popup", 36, 36) == (200, 30, 40), text="the picture in the place of the icon")
        png_write(self.path("red.png"), 30, 20, (10, 200, 30))
        for how in {"hints": "{'image-path': <'file://%s'>}" % self.path("red.png")}, {"icon": self.path("red.png")}:
            self.bus.notify("nothing")
            self.s.wait(lambda: self.color("popup", 36, 36) != (10, 200, 30), text="no picture")
            self.bus.notify("A file", **how)
            self.s.wait(lambda: self.color("popup", 36, 36) == (10, 200, 30), text="the picture of a file: %s" % how)
        os.unlink(self.path("red.png"))
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24"><path d="M0 0h24v24H0z" fill="#0a14ff"/></svg>'
        self.write("data/icons/Adwaita/symbolic/status/mail-unread-symbolic.svg", svg)
        self.bus.notify("A name", icon="mail-unread")
        self.s.wait(lambda: self.color("popup", 36, 36) == (10, 20, 255), text="the icon of this name")
        self.write("data/icons/Adwaita/symbolic/status/mail-read-symbolic.svg", svg.replace("0a14ff", "ff140a"))
        self.bus.notify("Two names", hints="{'image-path': <'mail-read-symbolic'>}", icon="mail-unread")
        self.s.wait(lambda: self.color("popup", 36, 36) == (255, 20, 10), text="the hint counts, not the icon of the application")
        self.open("notes")
        self.keep("notes", "notes-pictures")

    def test_rubbish(self):
        """Whatever programs send: nothing breaks, and what can be read is shown."""
        huge = self.path("huge.png")
        png_write(huge, 3000, 10, (1, 2, 3))
        self.write("text.png", "not a picture")
        os.mkfifo(self.path("fifo"))
        self.write("broken.svg", "<svg")
        bytes4 = "[byte 1, byte 2, byte 3, byte 4]"
        for hints in ("{'image-data': <(int32 %d, int32 %d, int32 %d, true, int32 %d, int32 %d, %s)>}" % v for v in (
                (2, 2, 8, 8, 4, bytes4), (-1, 1, 4, 8, 4, bytes4), (1, 1, 2147483647, 8, 4, bytes4), (1, 2, 2147483647, 8, 4, bytes4),
                (1, 1, 4, 16, 4, bytes4), (1, 1, 4, 8, 5, bytes4), (1, 1, 1, 8, 3, bytes4), (100000, 100000, 400000, 8, 4, bytes4),
                (0, 0, 0, 0, 0, "@ay []"), (1, 1, -4, 8, 4, bytes4))):
            self.bus.notify("Bad pixels", hints=hints)
        for name in (huge, self.path("text.png"), self.path("fifo"), self.path("broken.svg"), "/", "/dev/zero", "file:", "file:///%00", "../../etc", "x" * 5000):
            self.bus.notify("Bad icon", icon=name)
            self.bus.notify("Bad path", hints="{'image-path': <'%s'>}" % name)
        for hints in ("{'urgency': <'high'>}", "{'urgency': <uint32 9>}", "{'transient': <'yes'>}", "{'desktop-entry': <3>}", "{'image-data': <3>}",
                      "{'image-path': <[1, 2]>}", "{'whatever': <{'a': <(1, 'b')>}>}", "{'desktop-entry': <'%s.desktop'>}" % ("y" * 300)):
            self.bus.notify("Odd hints", hints=hints)
        for text in ("", " ", "<", "<b", "</b>", "&", "&#0;", "&#xD800;", "&#99999999;", "&amp", "a < b && c > d", "<b><i>x</i></b>" * 500,
                     "\n\n\n", "a\n\n\nb\tc\r\n", "é" * 3000, "👩‍👩‍👧‍👦" * 200, "\u202e right to left", "\u2028\u2029"):
            self.bus.notify(text, text, app=text)
        self.bus.notify("Odd actions", actions=("lonely",))
        self.bus.notify("Many actions", actions=sum(((str(i), "Number %d" % i) for i in range(20)), ()))
        self.bus.notify("Long key", actions=("k" * 200, "Long", "", "Empty", "b", ""))
        self.open("notes")
        self.s.wait(lambda: len(self.buttons("notes", "act:")) == 1 + 4, text="the actions that can be used")
        self.keep("notes", "notes-rubbish")
        self.bus.notify("Still there")

    def test_markup(self):
        """A body with markup looks like the same text without it."""
        def popup(body):
            before = self.picture("popup")
            self.bus.notify("Title", body)
            self.new_picture("popup", before)
            self.s.pump(0.1)
            return self.s.pixels("popup")[2]
        plain = popup("x < y & bold; é <user@example.org> 1")
        self.assertEqual(popup("x &lt; y &amp; <b>bold</b>; &#233; &lt;user@example.org&gt; <a href=\"x\">1</a><img src='x'/>"), plain)
        self.assertEqual(popup("x < y & <u>bold</u>; &#xe9;  <user@example.org><br/>1"), plain)
        self.assertNotEqual(popup("x < y"), plain)

    def test_bus_goes_and_comes(self):
        a = self.bus.notify("Before", actions=("a", "A"))
        self.wait_cards([a])
        self.bus.stop()
        self.s.wait(lambda: not self.buttons("notes", "act:"), text="the bus is gone, and with it who has sent this")
        self.s.cmd("notify without a bus")
        self.s.wait(lambda: len(self.cards()) == 2, text="it works without a bus")
        self.bus.start()
        self.owned()
        b = self.bus.notify("After")
        self.wait_cards([b, a + 1, a])

    def test_another_one_has_the_name(self):
        with Shell(EXE, env=self.env) as second:
            second.wait(lambda: "another program" in second.output(), text="the second has to wait")
            self.bus.notify("For the first")
            self.s.wait_shown("popup")
            self.s.stop()
            second.wait(lambda: "psl-shell" in self.bus.call("GetServerInformation"), text="the second takes over")
            self.bus.notify("For the second")
            second.wait_shown("popup")
        self.s = Shell(EXE, env=self.env)
        self.s.wait_shown("library")

    @unittest.skipUnless(shutil.which("notify-send"), "needs notify-send")
    def test_notify_send(self):
        env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=self.bus.address)
        p = subprocess.Popen(["notify-send", "--wait", "-u", "critical", "-A", "one=One", "-A", "two=Two", "Title", "Body"], env=env,
                             stdout=subprocess.PIPE, text=True)
        self.s.wait_shown("popup")
        self.s.click("popup", "popup")
        self.s.wait_shown("notes")
        self.s.click("notes", self.buttons("notes", "act:")[1])
        self.assertEqual(p.communicate(timeout=10)[0].strip(), "two")


class NoBus(Case):
    def test_shell_itself(self):
        """Without a session bus the shell's own notifications still come."""
        self.s.cmd("notify The battery is almost empty")
        self.s.wait_shown("popup")
        self.keep("popup", "popup-shell")
        self.s.hide("popup", "home")  # psl-spaced takes it away
        self.s.pump(0.2)
        self.s.cmd("notify Another one")
        self.s.wait_shown("popup")
        self.assertIn("no notifications without a session bus", self.s.output())


class Everything(Machine):
    has_bus, has_sway = shutil.which("dbus-daemon") is not None, True

    def test_random(self):
        """Somebody looks, clicks, holds and drags everywhere, and the world changes meanwhile."""
        rnd = random.Random(4)
        self.write("bin/window.ppm", b"P6\n2 2\n255\n" + bytes(12))
        for id in "editor", "mail", "term":
            self.sway.add(id, id, "Title")
            self.s.window(id)
        for step in range(700):
            shown = [p for p in self.s.panels.values() if p.shown and p.id in ("control", "tasks", "notes", "spaces", "popup", "menu", "dialog")]
            regions = [(p.id, r.name) for p in shown for r in p.regions.values() if r.kind != "area" and r.name not in ("power", "language")]
            what = rnd.random()
            if what < 0.12 or not regions:
                self.s.cmd("open " + rnd.choice(("control", "tasks", "notes", "spaces")))
            elif what < 0.2:
                self.s.cmd("notify " + " ".join(rnd.choice(("one", "two", "<b>", "&amp;", "ä", "\t")) for _ in range(rnd.randrange(1, 60))))
            elif what < 0.25:
                self.s.window(rnd.choice(("editor", "mail", "term", "x")), focus=rnd.randrange(2), min=rnd.randrange(2), visible=rnd.randrange(2))
            elif what < 0.28 and "x" in self.s.windows:
                self.s.gone("x")
            elif what < 0.32:
                self.s.action(rnd.choice(("volume_up", "volume_down", "room_on", "room_off", "screenshot", "control")))
            elif what < 0.55:
                self.s.click(*rnd.choice(regions))
            elif what < 0.65:
                self.s.hold(*rnd.choice(regions))
            elif what < 0.8:
                self.s.look(*rnd.choice(regions))
            else:
                id, region = rnd.choice(regions)
                points = [(rnd.uniform(-300, 300), rnd.uniform(-300, 300)) for _ in range(rnd.randrange(1, 5))]
                self.s.drag(id, region, points, rnd.choice(("end", "cancel")))
        self.open("control")


if __name__ == "__main__":
    unittest.main()
