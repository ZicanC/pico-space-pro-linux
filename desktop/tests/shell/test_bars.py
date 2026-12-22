# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the bars under the windows, menus, questions, the power panel, messages, volume, the dots and the palm
button. fakespaced.py stands in for psl-spaced, small scripts for systemctl and the mixer, threads for logind and sway.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_bars.py [-v] [name of a test]

Nothing is shut down: PSL_SHELL_SYSTEMCTL names the script. Contract: desktop/docs/05-shell.md 3.2, 3.6, 3.7, 5.4, 9.6, 9.7.
"""
import json, os, random, select, shutil, socket, struct, subprocess, sys, tempfile, threading, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import Shell

EXE = os.environ.get("PSL_SHELL") or shutil.which("psl-shell") or "/usr/lib/psl-desktop/psl-shell"
KNOB_ENOUGH = 118  # dp: let go here or further out, and it happens

SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$(dirname "$0")/systemctl.log"
[ -f "$(dirname "$0")/refuse" ] || exit 0
cat "$(dirname "$0")/refuse" >&2
exit 1
"""
WPCTL = """#!/bin/sh
d=$(dirname "$0")
case $1 in
get-volume) [ -f "$d/volume" ] && cat "$d/volume" ;;
set-volume) v=${3%\\%}; echo "$v" >> "$d/wpctl.log"; printf 'Volume: %d.%02d\\n' $((v / 100)) $((v % 100)) > "$d/volume" ;;
esac
"""


class FakeLogind(threading.Thread):
    """A system bus with nothing but logind's Inhibit on it, for one client. calls: the arguments of every call;
    lock: the reading end of the lock it has given away."""

    def __init__(self, path, refuse=False):
        super().__init__(daemon=True)
        self.calls, self.lock, self.refuse = [], None, refuse
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(1)
        self.start()

    def run(self):
        conn, _ = self.server.accept()
        self.server.close()
        with conn:
            self.serve(conn)

    def serve(self, conn):
        data = b""
        while b"BEGIN\r\n" not in data:
            data += conn.recv(4096)
        conn.sendall(b"DATA\r\nOK 0123456789abcdef0123456789abcdef\r\nAGREE_UNIX_FD\r\n")
        data = data.split(b"BEGIN\r\n", 1)[1]
        while True:
            while len(data) < 16 or len(data) < self.length(data):
                more = conn.recv(4096)
                if not more:
                    return
                data += more
            n = self.length(data)
            self.answer(conn, data[:n])
            data = data[n:]

    @staticmethod
    def length(data):
        body, _, fields = struct.unpack("<III", data[4:16])
        return 16 + (fields + 7 & ~7) + body

    @staticmethod
    def string(data, at):
        at = at + 3 & ~3
        n, = struct.unpack("<I", data[at:at + 4])
        return data[at + 4:at + 4 + n].decode(), at + 5 + n

    def answer(self, conn, data):
        body, serial, _ = struct.unpack("<III", data[4:16])
        if b"Hello\0" in data:
            name = b":1.7\0"
            conn.sendall(self.reply(2, serial, b"s", struct.pack("<I", len(name) - 1) + name))
            return
        args, at = [], len(data) - body
        for _ in range(4):
            s, at = self.string(data, at)
            args.append(s)
        self.calls.append(args)
        if self.refuse:
            text = b"Access denied\0"
            conn.sendall(self.reply(3, serial, b"s", struct.pack("<I", len(text) - 1) + text))
            return
        self.lock, theirs = os.pipe()
        socket.send_fds(conn, [self.reply(2, serial, b"h", struct.pack("<I", 0), fds=1)], [theirs])
        os.close(theirs)

    @staticmethod
    def reply(kind, serial, signature, body, fds=0):
        fields = b"\x05\x01u\0" + struct.pack("<I", serial) + b"\x08\x01g\0" + bytes([len(signature)]) + signature + b"\0"
        if kind == 3:
            name = b"org.freedesktop.DBus.Error.AccessDenied"
            fields += b"\0" * (-len(fields) % 8) + b"\x04\x01s\0" + struct.pack("<I", len(name)) + name + b"\0"
        if fds:
            fields += b"\0" * (-len(fields) % 8) + b"\x09\x01u\0" + struct.pack("<I", fds)
        head = struct.pack("<BBBBIII", ord("l"), kind, 1, 1, len(body), serial + 100, len(fields)) + fields
        return head + b"\0" * (-len(head) % 8) + body

    def released(self):
        """The other end of the lock has been closed."""
        r, _, _ = select.select([self.lock], [], [], 0)
        return bool(r) and os.read(self.lock, 1) == b""


class FakeSway(threading.Thread):
    """As much of sway's IPC as psl-shell needs to know the windows and to ask one to close: every window is alone in its
    workspace and belongs to a process that does not listen. commands: what was asked."""

    def __init__(self, path, ids):
        super().__init__(daemon=True)
        self.commands, self.told = [], False
        self.windows = {i: subprocess.Popen(["sleep", "600"]) for i in ids}
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(2)
        self.start()

    def run(self):
        links = [self.server]
        while links:
            for s in select.select(links, [], [])[0]:
                try:
                    if s is self.server:
                        links.append(s.accept()[0])
                    else:
                        self.serve(s)
                except OSError:  # psl-shell has gone, or end()
                    links.remove(s)
                    s.close()

    def serve(self, s):
        head = s.recv(14, socket.MSG_WAITALL)
        if len(head) < 14:
            raise ConnectionError
        size, kind = struct.unpack("=II", head[6:])
        text = json.dumps(self.answer(kind, s.recv(size, socket.MSG_WAITALL).decode() if size else "")).encode()
        s.sendall(b"i3-ipc" + struct.pack("=II", len(text), kind) + text)

    def answer(self, kind, text):
        if kind != 4:  # not the tree
            self.commands += [text] if kind == 0 else []
            return [{"success": True}] if kind == 0 else {"success": True}
        self.told = True
        return {"id": 1, "type": "root", "name": "root", "nodes": [
            {"id": 10 + n, "type": "output", "name": "HEADLESS-%d" % (n + 2), "nodes": [
                {"id": 100 + n, "type": "workspace", "name": "desk-" + id, "focus": [200 + n], "nodes": [
                    {"id": 200 + n, "type": "con", "name": "Window " + id, "app_id": id, "pid": p.pid}]}]}
            for n, (id, p) in enumerate(self.windows.items())]}

    def end(self):
        """After psl-shell has ended."""
        self.server.shutdown(socket.SHUT_RDWR)
        self.join(5)
        for p in self.windows.values():
            p.kill()
            p.wait()


class Case(unittest.TestCase):
    volume = 0.4  # None: there is no sound device
    scale = 1

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="test-bars-")
        for name, text in ("systemctl", SYSTEMCTL), ("wpctl", WPCTL):
            path = os.path.join(self.dir, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        if self.volume is not None:
            self.write("volume", "Volume: %.2f\n" % self.volume)
        self.bus = os.path.join(self.dir, "bus")
        env = {
            "PATH": self.dir + ":" + os.environ["PATH"],
            "PSL_SHELL_SYSTEMCTL": os.path.join(self.dir, "systemctl"),
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=" + self.bus,
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
            "PSL_SHELL_CONF": "/nonexistent",
            "PSL_SHELL_SYSROOT": self.dir,
            "XDG_DATA_HOME": self.dir,
            "XDG_DATA_DIRS": self.dir,
            "LC_ALL": "C.UTF-8",
        }
        self.prepare(env)
        self.s = Shell(EXE, env=env, scale=self.scale)

    def prepare(self, env):
        """Before psl-shell is started."""

    def tearDown(self):
        rc, err = self.s.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Sanitizer", err)
        self.assertNotIn("runtime error", err)

    # ---- helpers

    def assertAlike(self, a, b, text=None):
        """The same picture. Where the part that is drawn anew begins, edges may be smoothed a little differently."""
        self.assertLessEqual(max(abs(x - y) for x, y in zip(a, b)), 16, text)

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    def lines(self, name):
        """What the script of this name was asked to do."""
        try:
            with open(os.path.join(self.dir, name + ".log")) as f:
                return f.read().split("\n")[:-1]
        except FileNotFoundError:
            return []

    def bar(self, id, **keys):
        """A window; returns its bar."""
        self.s.window(id, **keys)
        return self.s.wait(lambda: next((p for p in self.s.panels.values() if p.kind == "bar" and p.parent == id and p.shown), None),
                           text="the bar of " + id)

    def bars(self):
        return [p for p in self.s.panels.values() if p.kind == "bar"]

    def wakes(self):
        """How often psl-shell has gone to sleep so far."""
        with open("/proc/%d/status" % self.s.proc.pid) as f:
            return int(f.read().split("\nvoluntary_ctxt_switches:")[1].split()[0])

    def settled(self, id):
        """The picture of a panel once it does not change any more."""
        last, since = None, time.monotonic()
        while time.monotonic() - since < 0.3:
            self.s.pump(0.02)
            now = self.s.pixels(id)[2]
            if now != last:
                last, since = now, time.monotonic()
        return last

    def color(self, id, x, y):
        """(r, g, b, alpha) at a point (dp)"""
        w, _, px = self.s.pixels(id)
        k = (int(y * self.s.panels[id].scale) * w + int(x * self.s.panels[id].scale)) * 4
        return px[k + 2], px[k + 1], px[k], px[k + 3]

    def menu_of(self, bar):
        """Opens the menu of a bar."""
        before = len(self.s.sent("show", id="menu"))
        self.s.click(bar.id, "move")
        self.s.wait(lambda: len(self.s.sent("show", id="menu")) > before and self.s.shown("menu") and
                    self.s.panels["menu"].parent == bar.id, text="the menu of " + bar.id)
        return self.s.panels["menu"]

    def choose(self, bar, n):
        """Clicks item n of the menu of a bar."""
        self.menu_of(bar)
        self.s.click("menu", "item:%d" % n)
        self.s.wait_hidden("menu")

    def tap(self, id, region):
        """A click while psl-spaced is busy: what psl-shell sends then is only read later."""
        r = self.s.panels[id].regions[region]
        self.s.send("click", ("id", id), ("region", region), ("x", r.mid[0]), ("y", r.mid[1]), ("by", "eyes"))
        time.sleep(0.1)

    def did(self, id, do):
        self.s.wait(lambda: self.s.sent("win", id=id, do=do), text="%s: %s" % (id, do))


class Bars(Case):
    def test_come_and_go(self):
        a, b = self.bar("term"), self.bar("editor")
        self.assertEqual((a.id, a.w, a.h, a.at), ("bar:term", 300, 104, (0, 0, "below", 0)))
        self.assertEqual({r.name: (r.kind, r.x, r.y, r.w, r.h) for r in a.regions.values()},
                         {"move": ("move", 102, 24, 96, 56), "close": ("button", 0, 24, 102, 56), "min": ("button", 198, 24, 102, 56)})
        self.s.gone("term")
        self.s.wait(lambda: a.id not in self.s.panels, text="the bar is dropped")
        self.assertTrue(b.shown)
        self.assertNotEqual(self.bar("term"), a)

    def test_minimise_and_back(self):
        b = self.bar("term")
        shows = len(self.s.sent("show", id=b.id))
        self.s.click(b.id, "min")
        self.did("term", "min")
        self.s.wait_hidden(b.id)
        self.s.window("term", visible=1, min=0)
        self.s.wait_shown(b.id)
        self.assertEqual(len(self.s.sent("show", id=b.id)), shows, "psl-spaced shows it again by itself")

    def test_long_names(self):
        ids = ["w" * 24, "w" * 23 + "x", "v" * 31, "v" * 30 + "1", "v" * 30 + "2", "v" * 30]
        bars = [self.bar(i) for i in ids]
        self.assertEqual(len({b.id for b in bars}), len(ids))
        self.assertTrue(all(len(b.id.encode()) <= 31 for b in bars), [b.id for b in bars])
        self.s.click(bars[3].id, "min")
        self.did(ids[3], "min")
        self.s.gone(ids[2])
        self.s.wait(lambda: bars[2].id not in self.s.panels)
        self.bar("v" * 30 + "3")
        self.assertEqual(len(self.bars()), len(ids))

    def test_sixteen(self):
        for i in range(16):
            self.s.window("w%d" % i)
        self.s.wait(lambda: sum(b.shown for b in self.bars()) == 16, text="16 bars")
        for i in range(0, 16, 2):
            self.s.gone("w%d" % i)
        self.s.wait(lambda: len(self.bars()) == 8, text="8 bars")
        self.assertEqual({b.parent for b in self.bars()}, {"w%d" % i for i in range(1, 16, 2)})
        for i in range(16, 24):
            self.s.window("w%d" % i)
        self.s.wait(lambda: sum(b.shown for b in self.bars()) == 16, text="16 bars again")

    def test_grows_when_looked_at(self):
        b = self.bar("term")
        quiet = self.settled(b.id)
        edge = (86 - 18, 52)  # of a dot of 40, outside of one of 28
        self.assertEqual(self.color(b.id, *edge)[3], 0)
        commits = b.commits
        self.s.look(b.id, "close")
        self.settled(b.id)
        self.assertEqual(self.color(b.id, *edge)[3], 255)
        self.assertLessEqual(b.commits - commits, 6, "a few steps, not a film")
        self.s.look(b.id, "move")
        self.settled(b.id)
        self.s.look(b.id, "min")
        self.s.look()
        self.assertAlike(self.settled(b.id), quiet, "nothing is left over")
        commits, wakes = b.commits, self.wakes()
        self.s.pump(1.0)
        self.assertEqual(b.commits, commits, "nothing is drawn while nobody looks")
        self.assertLess(self.wakes() - wakes, 10)

    def test_lock_is_seen(self):
        b = self.bar("term")
        plain = self.settled(b.id)
        self.s.window("term", locked=1)
        self.assertNotEqual(self.settled(b.id), plain)
        r, g, blue, a = self.color(b.id, 150 + 28 - 8, 52 + 16)
        self.assertTrue(blue > 2 * r and a == 255, "the badge is in the accent colour")
        self.s.window("term", locked=0)
        self.assertAlike(self.settled(b.id), plain)

    def test_names(self):
        b = self.bar("term")
        for region in "close", "min", "move":
            self.s.look(b.id, region)
            tip = self.s.wait_shown("tip")
            self.assertEqual(tip.parent, b.id)
            self.s.look()
            self.s.wait_hidden("tip")


class Menus(Case):
    def test_items(self):
        b = self.bar("term")
        m = self.menu_of(b)
        self.assertEqual((m.kind, m.at, m.h), ("menu", (150, 80, "below", 20), 5 * 56 + 16))
        self.assertTrue(200 <= m.w <= 480)
        self.assertEqual([r.name for r in m.regions.values() if r.kind == "button"], ["item:%d" % i for i in range(5)])
        self.assertTrue(all(r.h == 56 for r in m.regions.values() if r.kind == "button"))
        self.s.hide("menu", "outside")
        for n, do, after in (1, "lock", "locked"), (1, "unlock", "locked"), (2, "only", "only"), (2, "unonly", "only"), (4, "min", "min"):
            self.choose(b, n)
            self.did("term", do)
            self.assertEqual(int(self.s.windows["term"][after]), int(not do.startswith("un")))

    def test_keyboard(self):
        b = self.bar("term")
        self.choose(b, 0)
        self.s.wait_shown("keyboard")
        self.choose(b, 0)
        self.s.wait_hidden("keyboard")

    def test_ways_to_close(self):
        b = self.bar("term")
        for why in "outside", "home", "window":
            self.menu_of(b)
            self.s.hide("menu", why)
            self.s.pump(0.1)
            self.assertFalse(self.s.shown("menu"))
        self.menu_of(b)
        self.s.window("term", visible=0, min=1)  # the bar goes away and the menu with it
        self.s.wait_hidden("menu")
        self.s.window("term", visible=1, min=0)
        self.s.wait_shown(b.id)
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("menu"), "it does not come back with its bar")
        self.menu_of(b)
        self.s.gone("term")
        self.s.wait(lambda: "menu" not in self.s.panels, text="the menu is dropped a moment later")
        self.assertEqual(self.s.sent("win"), [], "nothing was chosen")

    def test_another_one_replaces_it(self):
        a, b = self.bar("term"), self.bar("editor")
        self.menu_of(a)
        self.menu_of(b)
        self.s.click("menu", "item:1")
        self.did("editor", "lock")
        self.assertEqual(self.s.sent("win", id="term"), [])

    def test_chosen_once(self):
        b = self.bar("term")
        self.menu_of(b)
        where = (("id", "menu"), ("region", "item:1"), ("x", 100.0), ("y", 92.0), ("by", "eyes"))
        for _ in range(3):
            self.s.send("click", *where)
        self.s.wait_hidden("menu")
        self.s.pump(0.2)
        self.assertEqual([v for v, _ in self.s.log if v in ("hide", "win")], ["hide", "win"], "the menu is gone before anything happens")
        self.assertEqual(len(self.s.sent("win", do="lock")), 1)
        self.s.send("click", *where)
        self.s.pump(0.2)
        self.assertEqual(len(self.s.sent("win")), 1)

    def test_long_pinch_and_slips(self):
        b = self.bar("term")
        self.menu_of(b)
        for region in "plate", "item:77", "item:-1", "item:", "item:99999999999999", "":
            self.s.send("click", ("id", "menu"), ("region", region), ("x", 1.0), ("y", 1.0), ("by", "eyes"))
        self.s.pump(0.2)
        self.assertTrue(self.s.shown("menu"))
        self.assertEqual(self.s.sent("win"), [])
        self.s.hold("menu", "item:1")
        self.did("term", "lock")

    def test_quick_hands(self):
        """That the old menu is hidden may be confirmed when the next one has been opened already."""
        b = self.bar("term")
        self.menu_of(b)
        self.tap("menu", "item:1")
        self.tap(b.id, "move")
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("menu"))
        self.s.click("menu", "item:1")
        self.did("term", "unlock")


class Dialogs(Case):
    """An application that does not close in 5 s: the user is asked whether to end it."""

    def prepare(self, env):
        env["SWAYSOCK"] = os.path.join(self.dir, "sway")
        self.sway = FakeSway(env["SWAYSOCK"], ["w%d" % i for i in range(14)])
        self.addCleanup(self.sway.end)

    def ask(self, *ids):
        self.s.wait(lambda: self.sway.told, text="psl-shell has asked sway")
        for i in ids:
            self.s.click(self.bar(i).id, "close")
        d = self.s.wait_shown("dialog", 12)
        self.assertEqual((d.kind, d.w), ("dialog", 480))
        self.assertIn("plate", d.regions)
        return d

    def buttons(self):
        return [r for r in self.s.panels["dialog"].regions.values() if r.name.startswith("button:")]

    def next(self, count):
        """Waits until dialog number count is shown. It does not follow at once: a second pinch must not hit it."""
        self.s.wait(lambda: len(self.s.sent("show", id="dialog")) >= count and self.s.shown("dialog"), text="dialog %d" % count)

    def test_in_a_row(self):
        d = self.ask("w0", "w1", "w2")
        self.assertEqual(len(self.buttons()), 2)
        self.assertTrue(all(r.h == 56 and r.y + r.h == d.h - 32 for r in self.buttons()))
        self.s.click("dialog", "button:0")
        self.s.wait_hidden("dialog", 1)
        began = time.monotonic()
        self.next(2)
        self.assertGreater(time.monotonic() - began, 0.15)
        self.s.hide("dialog", "home")  # goes away without an answer: the next one comes all the same
        self.next(3)
        self.s.click("dialog", "button:0")
        self.s.wait(lambda: "dialog" not in self.s.panels, text="the last one is answered")
        self.assertEqual(len(self.s.sent("show", id="dialog")), 3)
        self.assertEqual([p.poll() for p in self.sway.windows.values()], [None] * 14, "nobody was ended")

    def test_confirmed_late(self):
        """That the first question is hidden may be confirmed when the second one is there already."""
        self.ask("w0", "w1")
        self.s.pump(1.0)  # both have asked by now
        self.tap("dialog", "button:0")
        time.sleep(0.5)
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("dialog"), "it still waits for its own answer")
        self.s.click("dialog", "button:0")
        self.s.wait(lambda: "dialog" not in self.s.panels, text="the last one is answered")

    def test_end_it(self):
        self.ask("w3", "w4")
        self.s.click("dialog", "button:1")
        self.assertEqual(self.sway.windows["w3"].wait(5), -9)
        self.next(2)
        self.assertIsNone(self.sway.windows["w4"].poll())

    def test_not_more_than_nine(self):
        self.ask(*self.sway.windows)
        self.s.pump(1.0)  # all of them have asked by now
        n = 0
        while "dialog" in self.s.panels:
            if self.s.shown("dialog"):
                n += 1
                self.s.click("dialog", "button:0")
            self.s.pump(0.05)
        self.assertEqual(n, 9, "one is shown, 8 wait")

    def test_clicks_that_are_none(self):
        self.ask("w0")
        for region in "plate", "button:7", "button:", "button:-1", "":
            self.s.send("click", ("id", "dialog"), ("region", region), ("x", 1.0), ("y", 1.0), ("by", "eyes"))
        self.s.pump(0.3)
        self.assertTrue(self.s.shown("dialog"))

    def test_stays_when_the_connection_breaks(self):
        self.ask("w0")
        self.s.sock.close()
        self.s.panels = {}
        self.s.accept()
        self.s.wait_shown("dialog")
        self.s.click("dialog", "button:0")
        self.s.wait(lambda: "dialog" not in self.s.panels, text="answered")


class Power(Case):
    def open(self):
        self.s.cmd("power")
        p = self.s.wait_shown("power")
        self.assertEqual((p.kind, p.w, p.h), ("power", 306, 160))
        return p

    def test_both_ends(self):
        for region, dx, verb in ("knob", KNOB_ENOUGH, "poweroff"), ("knob", -KNOB_ENOUGH, "reboot"), ("off", -400, "reboot"), ("restart", 400, "poweroff"):
            self.open()
            self.s.drag("power", region, [(dx / 3, 0), (dx, 5)])
            self.s.wait_hidden("power")
            self.s.wait(lambda: self.lines("systemctl")[-1:] == [verb], text=verb)
            self.s.wait_shown("toast")
        self.assertEqual(len(self.lines("systemctl")), 4)

    def test_not_far_enough(self):
        self.open()
        rest = self.settled("power")
        for dx in KNOB_ENOUGH - 1, 1 - KNOB_ENOUGH:
            self.s.drag("power", "knob", [(dx * 2, 0), (dx, 0)])  # far enough for a moment: what counts is where it is let go
            self.s.look()
            self.assertAlike(self.settled("power"), rest, "the knob is back in the middle")
        self.s.drag("power", "knob", [(300, 0)], end="cancel")  # the hand was lost
        self.s.click("power", "knob")
        self.s.hold("power", "off")
        self.s.look()
        self.assertAlike(self.settled("power"), rest)
        self.s.click("power", "close")
        self.s.wait_hidden("power")
        self.assertEqual(self.lines("systemctl"), [])

    def test_says_what_will_happen(self):
        self.open()
        r = self.s.wait_region("power", "knob")
        where = (("id", "power"), ("region", "knob"), ("x", r.mid[0]), ("y", r.mid[1]))
        self.s.look("power", "knob")
        self.s.send("down", *where, ("by", "eyes"))
        colors = {}
        for dx in 0, 60, KNOB_ENOUGH, -KNOB_ENOUGH:
            self.s.send("drag", *where, ("phase", "move" if dx else "begin"), ("dx", float(dx)), ("dy", 0.0), ("held", 0))
            self.settled("power")
            colors[dx] = self.color("power", 306 - 12 if dx < 0 else 12, 32)
        self.assertGreater(colors[KNOB_ENOUGH][0], 180)  # red on the way to off
        self.assertGreater(colors[-KNOB_ENOUGH][2], 180)  # blue on the way to restart
        self.assertGreater(colors[60][0], colors[0][0])  # it comes slowly
        self.s.send("drag", *where, ("phase", "end"), ("dx", -60.0), ("dy", 0.0), ("held", 0))  # changed his mind
        self.s.send("up", *where, ("by", "eyes"), ("long", 0))
        self.s.pump(0.2)
        self.assertEqual(self.lines("systemctl"), [])

    def test_refused(self):
        for text in "Call to PowerOff failed: Interactive authentication required.\n", "Something else.\n", "":
            self.write("refuse", text)
            self.open()
            self.s.drag("power", "knob", [(130, 0)])
            self.s.wait_shown("toast")
            self.s.wait(lambda: (text.strip() or "failed") in self.s.output(), text="the reason is in the log")
        self.assertEqual(self.lines("systemctl"), ["poweroff"] * 3)

    def test_goes_away_by_itself(self):
        self.s.action("power")
        self.s.wait_shown("power")
        began = time.monotonic()
        self.s.pump(3)
        self.s.look("power", "knob")  # somebody is still there: it waits from here on
        self.s.wait(lambda: not self.s.shown("power"), 14, "the panel gives up")
        self.assertTrue(12.5 < time.monotonic() - began < 14.5, time.monotonic() - began)
        self.s.wait(lambda: "power" not in self.s.panels, text="it is dropped")
        self.open()

    def test_confirmed_late(self):
        self.open()
        self.tap("power", "close")
        self.s.send("cmd", ("text", "power"))
        time.sleep(0.1)
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("power"))

    def test_home_closes_it(self):
        self.open()
        r = self.s.wait_region("power", "knob")
        where = (("id", "power"), ("region", "knob"), ("x", r.mid[0]), ("y", r.mid[1]), ("dy", 0.0), ("held", 0))
        for phase, dx in ("begin", 0.0), ("move", 130.0):
            self.s.send("drag", *where, ("phase", phase), ("dx", dx))
        self.s.hide("power", "home")
        self.s.send("drag", *where, ("phase", "end"), ("dx", 130.0))  # far enough, but it is not there any more
        self.s.wait(lambda: "power" not in self.s.panels, text="it is dropped")
        self.assertEqual(self.lines("systemctl"), [])


class PowerKey(Case):
    refuse = False

    def prepare(self, env):
        self.logind = FakeLogind(self.bus, self.refuse)

    def test_is_ours(self):
        self.s.wait(lambda: self.logind.lock is not None, text="the lock is taken")
        self.assertEqual([(c[0], c[1], c[3]) for c in self.logind.calls], [("handle-power-key", "psl-shell", "block")])
        self.s.pump(1.0)
        self.assertFalse(self.logind.released())
        self.s.stop()
        self.assertTrue(self.logind.released())
        os.close(self.logind.lock)


class PowerKeyRefused(Case):
    def prepare(self, env):
        self.logind = FakeLogind(self.bus, True)

    def test_goes_on_without(self):
        self.s.wait(lambda: "power key stays with logind: Access denied" in self.s.output(), text="it is in the log")
        self.bar("term")


class Messages(Case):
    def test_message(self):
        self.s.action("pointing")
        t = self.s.wait_shown("toast")
        self.assertEqual((t.kind, t.regions), ("toast", {}))
        self.assertTrue(t.w <= 320 and 46 <= t.h <= 80)
        first = self.settled("toast")
        self.s.pump(1.5)
        self.s.action("pointing")  # replaces the one before and begins anew
        self.s.pump(2.0)
        self.assertTrue(self.s.shown("toast"))
        self.assertNotEqual(self.s.pixels("toast")[2], first)
        self.s.wait(lambda: "toast" not in self.s.panels, 3, "the message is gone")
        self.assertLessEqual(len(self.s.sent("panel", id="toast")), 2, "one for each size")

    def test_immersion(self):
        self.s.send("immersion", ("value", 0.3), ("phase", "move"))
        p = self.s.wait_shown("immersion")
        self.assertEqual((p.kind, p.w, p.h, p.regions), ("immersion", 168, 96, {}))
        low = self.settled("immersion")
        for i in range(8):
            self.s.send("immersion", ("value", 0.3 + 0.05 * i), ("phase", "move"))
            self.s.pump(0.3)
        self.assertNotEqual(self.settled("immersion"), low)
        self.s.send("immersion", ("value", 0.7), ("phase", "end"))
        self.s.wait(lambda: "immersion" not in self.s.panels, 5, "it is gone")

    def test_volume(self):
        self.s.pump(0.5)
        self.s.action("volume_up")
        p = self.s.wait_shown("volume")
        self.assertEqual((p.kind, p.w, p.h, [r.kind for r in p.regions.values()]), ("volume", 242, 56, ["slider"]))
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["45"], text="5 % more")
        self.s.drag("volume", "volume", [(20, 0), (60, 0), (300, 0)])
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["100"], text="all the way up")
        self.s.drag("volume", "volume", [(-300, 0)])
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["0"], text="all the way down")
        self.s.click("volume", "volume")
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["50"], text="the middle")
        self.s.pump(3.5)
        self.assertTrue(self.s.shown("volume"), "it stays while it is looked at")
        self.s.look()
        self.s.wait(lambda: "volume" not in self.s.panels, 5, "it is gone")

    def test_volume_in_the_control_centre(self):
        self.bar("term")  # without a window the library would open, instead of what is open by then
        self.s.pump(1.0)
        self.s.action("control")
        self.s.wait_shown("control")
        self.s.action("volume_up")
        self.s.wait(lambda: self.lines("wpctl")[-1:] == ["45"], text="5 % more")
        self.s.pump(0.3)
        self.assertNotIn("volume", self.s.panels, "its slider shows it")

    def test_garbage(self):
        """Whatever psl-spaced sends, psl-shell goes on."""
        rnd = random.Random(5)
        self.bar("term")
        self.s.cmd("power")
        self.menu_of(self.s.panels["bar:term"])
        ids = ["bar:term", "menu", "power", "toast", "corner", "palm", "volume", "nobody", ""]
        regions = ["move", "close", "min", "item:0", "item:3", "knob", "off", "restart", "dot", "home", "x" * 200, "%00", ""]
        for i in range(3000):
            verb = rnd.choice(["down", "up", "click", "long", "drag", "hover", "shown", "done", "immersion", "action"])
            pairs = [("id", rnd.choice(ids)), ("region", rnd.choice(regions)), ("x", rnd.choice([0, -1e9, 1e300, 40.5])),
                     ("dx", rnd.choice(["nan", "inf", 5, -50, 60, ""])), ("dy", rnd.uniform(-900, 900)), ("long", rnd.randint(0, 1)),
                     ("on", rnd.randint(0, 1)), ("why", rnd.choice(["asked", "home", "parent", "outside", "room", ""])),
                     ("phase", rnd.choice(["begin", "move", "end", "cancel", "?"])), ("value", rnd.uniform(-2, 2)),
                     ("name", rnd.choice(["power", "pointing", "volume_up", "?"]))]
            self.s.send(verb, *rnd.sample(pairs, rnd.randint(0, len(pairs))))
            if i % 20 == 0:
                self.s.pump(0.01)
        self.s.pump(1.0)
        self.assertEqual(self.lines("systemctl"), [], "60 dp are not enough to shut down")
        self.assertIsNone(self.s.proc.poll())


class NoSound(Case):
    volume = None

    def test_volume(self):
        self.s.pump(0.5)
        self.s.action("volume_up")
        self.s.wait_shown("toast")
        self.assertNotIn("volume", self.s.panels)
        self.assertEqual(self.lines("wpctl"), [])


class Placed(Case):
    """What psl-spaced shows by itself: psl-shell only draws it."""

    def test_dots_and_palm(self):
        for id, w, h, regions in ("corner", 32, 32, ["dot"]), ("cursor", 16, 16, []), ("palm", 96, 72, ["home"]):
            self.s.wait(lambda: id in self.s.panels and self.s.panels[id].commits, text=id)
            p = self.s.panels[id]
            self.assertEqual((p.kind, p.w, p.h, list(p.regions)), (id, w, h, regions))
        self.assertGreaterEqual(self.color("corner", 16, 16)[3], 250)
        self.assertGreaterEqual(self.color("cursor", 8, 8)[3], 250)
        self.assertEqual(self.color("palm", 2, 40)[3], 0, "it has no ground")
        for id, region, clock in ("palm", "home", 18), ("corner", "dot", 0):  # clock: so many dp at the top show the time
            p = self.s.panels[id]
            skip = round(clock * p.scale) * round(p.w * p.scale) * 4
            rest = self.settled(id)[skip:]
            self.s.send("down", ("id", id), ("region", region), ("x", 40.0), ("y", 40.0), ("by", "right"))
            self.assertNotEqual(self.settled(id)[skip:], rest, "pressed")
            self.s.send("up", ("id", id), ("region", region), ("x", 40.0), ("y", 40.0), ("by", "right"))
            self.assertAlike(self.settled(id)[skip:], rest)
        self.assertEqual([m for m in self.s.sent("show") + self.s.sent("hide") if m["id"] in ("corner", "cursor", "palm")], [])


if __name__ == "__main__":
    unittest.main()
