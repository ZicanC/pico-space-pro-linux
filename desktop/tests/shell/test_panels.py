# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the control centre, the tasks, the notifications and the state of the system. fakespaced.py stands in for
psl-spaced, small scripts for psl-spacectl, psl-desktopctl and the mixer, a thread for sway, made-up files for /sys and
/proc. The notifications come over a session bus of their own (dbus-daemon and gdbus).

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_panels.py [-v] [name of a test]

PSL_SHELL_PICTURES=DIR keeps pictures of some panels. Contract: desktop/docs/05-shell.md 3.4, 7, 9.3 to 9.5, 10.1.
"""
import json, os, random, re, shutil, socket, struct, subprocess, sys, tempfile, threading, time, unittest, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import Shell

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


class FakeSway(threading.Thread):
    """So much of sway's IPC that windows have names and can be closed: one window in every workspace desk-<id>."""

    def __init__(self, path):
        super().__init__(daemon=True)
        self.cons, self.commands, self.listeners, self.next = {}, [], [], 10
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(8)
        self.start()

    def run(self):
        with self.server:
            try:
                while True:
                    threading.Thread(target=self.serve, args=(self.server.accept()[0],), daemon=True).start()
            except OSError:
                pass  # stop()

    def stop(self):
        self.server.shutdown(socket.SHUT_RDWR)
        self.join()

    def serve(self, conn):
        with conn, conn.makefile("rb") as f:
            for head in iter(lambda: f.read(14), b""):
                size, kind = struct.unpack("=II", head[6:])
                self.answer(conn, kind, f.read(size).decode())

    def answer(self, conn, kind, text):
        if kind == 0:
            self.commands.append(text)
            self.say(conn, 0, [{"success": True}])
            kill = re.match(r"\[con_id=(\d+)\] kill", text)
            if kill:
                self.cons = {k: c for k, c in self.cons.items() if c["id"] != int(kill.group(1))}
                self.event("close")
        elif kind == 2:
            self.say(conn, 2, {"success": True})
            self.listeners.append(conn)
        elif kind == 4:
            self.say(conn, 4, self.tree())

    @staticmethod
    def say(conn, kind, what):
        text = json.dumps(what).encode()
        conn.sendall(b"i3-ipc" + struct.pack("=II", len(text), kind) + text)

    def event(self, change, con={}):
        for conn in self.listeners:
            self.say(conn, 0x80000003, {"change": change, "container": con})

    def add(self, id, app_id, title):
        self.next += 1
        # No process has such a number: whatever goes wrong, nothing is killed.
        self.cons[id] = {"type": "con", "id": self.next, "pid": 2 ** 22 + self.next, "app_id": app_id, "name": title}
        self.event("new")

    def title(self, id, title):
        self.cons[id]["name"] = title
        self.event("title", self.cons[id])

    def tree(self):
        return {"type": "root", "name": "root", "id": 1, "nodes": [
            {"type": "output", "name": "HEADLESS-%d" % c["id"], "id": 1000 + c["id"], "nodes": [
                {"type": "workspace", "name": "desk-" + id, "id": 2000 + c["id"], "nodes": [c], "focus": [c["id"]]}]}
            for id, c in self.cons.items()]}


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


def png_read(path):
    """(width, height, rows of RGB) of a PNG with 8 bits"""
    with open(path, "rb") as f:
        data = f.read()
    at, idat = 8, b""
    while at < len(data):
        n, kind = struct.unpack(">I4s", data[at:at + 8])
        if kind == b"IHDR":
            w, h, bits, color = struct.unpack(">IIBB", data[at + 8:at + 18])
        elif kind == b"IDAT":
            idat += data[at + 8:at + 8 + n]
        at += 12 + n
    assert (bits, color) == (8, 2), (bits, color)
    raw, rows, last = zlib.decompress(idat), [], bytes(3 * w)
    for y in range(h):
        kind, line = raw[y * (3 * w + 1)], bytearray(raw[y * (3 * w + 1) + 1:(y + 1) * (3 * w + 1)])
        for x in range(3 * w):
            a, b, c = line[x - 3] if x > 2 else 0, last[x], last[x - 3] if x > 2 else 0
            paeth = min((abs(b - c), 0, a), (abs(a - c), 1, b), (abs(a + b - 2 * c), 2, c))[2]
            line[x] = (line[x] + (0, a, b, (a + b) // 2, paeth)[kind]) & 255
        rows.append(bytes(line))
        last = line
    return w, h, rows


def png_write(path, w, h, color):
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                chunk(b"IDAT", zlib.compress((b"\0" + bytes(color) * w) * h)) + chunk(b"IEND", b""))


class Case(unittest.TestCase):
    volume = "Volume: 0.40\n"  # None: there is no sound device
    bus = sway = None
    has_bus = has_sway = False
    scale = 1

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
        self.s.wait_shown("library")  # it opens by itself when there is no window, and would close the others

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
        # Cairo draws the edge of a letter a little differently when it draws only a part.
        return after == before or sum(after[i:i + 4] != before[i:i + 4] for i in range(0, len(after), 4)) < 20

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
            "root/dev/rfkill": "",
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
        """Has psl-shell read its files again: at once when a link changes, otherwise within half a minute."""
        subprocess.run("ip link set lo down; ip link set lo up", shell=True, stderr=subprocess.DEVNULL)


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
                          "window_size", "environment", "keyboard", "pinch", "language", "home", "close"})
        for name, x, y in ("home", 370, 412), ("close", 370, 476):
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

    def saved(self, text, without="\0"):
        """The file of the user has this line some time later."""
        path = os.path.join(self.s.dir, "config/psl-desktop/shell.conf")

        def look():
            if os.path.exists(path):
                with open(path) as f:
                    now = f.read()
                return text in now and without not in now
        self.s.wait(look, text="%s in %s" % (text, path))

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
        for region in "bluetooth", "environment":
            self.message(region)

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


class Snapshots(Machine):
    def prepare(self):
        super().prepare()
        self.write("bin/window.ppm", b"P6\n3 2\n255\n" + bytes(range(10, 28)))

    def files(self):
        folder = os.path.join(self.s.dir, "Pictures")
        return sorted(os.path.join(folder, f) for f in os.listdir(folder)) if os.path.isdir(folder) else []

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


class Bare(Case):
    """A machine that has nothing."""
    volume = None

    def test_reasons(self):
        self.open("control")
        self.keep("control", "control-bare")
        for region in "wifi", "volume", "light", "bluetooth", "environment", "screenshot":
            self.message(region)
        before = self.picture("toast")
        self.s.drag("control", "volume", [(20, 0), (40, 0)])
        self.new_picture("toast", before)
        self.s.action("volume_up")
        self.s.pump(0.3)
        self.assertEqual(self.lines("wpctl"), [])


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
        self.cards(["term", "editor", "mail"])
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
        long = [n for n in self.buttons("tasks", "win:") if n.startswith("win:#")]
        self.assertEqual(len(long), 2)
        self.s.click("tasks", long[1])
        self.did("win", id="w" * 31, do="raise")
        self.scroll("tasks", "list", 500)
        self.s.wait(lambda: "win:editor" not in self.buttons("tasks"), text="the first cards again")
        for id in ids[3:]:
            self.s.gone(id)
        self.cards(["term", "mail", "editor"])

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
        self.s.wait(lambda: self.s.panels["popup"].h == 88, text="the second one, not the one that is not urgent")
        self.assertTrue(self.s.shown("popup"))
        self.bus.call("CloseNotification", b)
        self.s.wait(lambda: self.s.panels["popup"].h == 72, text="the third one")
        self.assertTrue(self.s.shown("popup"))
        self.bus.call("CloseNotification", c)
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
            shown = [p for p in self.s.panels.values() if p.shown and p.id in ("control", "tasks", "notes", "popup", "menu", "dialog")]
            regions = [(p.id, r.name) for p in shown for r in p.regions.values() if r.kind != "area" and r.name not in ("power", "language")]
            what = rnd.random()
            if what < 0.12 or not regions:
                self.s.cmd("open " + rnd.choice(("control", "tasks", "notes")))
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
