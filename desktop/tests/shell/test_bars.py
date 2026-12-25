# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the bars under the windows, menus, questions, the power panel, messages, volume, the drop at a corner, the dot and
the palm button. fakespaced.py stands in for psl-spaced, small scripts for systemctl and the mixer, threads for logind and sway.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_bars.py [-v] [name of a test]

Nothing is shut down: PSL_SHELL_SYSTEMCTL names the script. Contract: desktop/docs/05-shell.md 3.2, 3.6, 3.7, 3.13, 5.4, 9.6,
9.7.
"""
import fcntl, json, os, random, select, shutil, socket, struct, subprocess, sys, tempfile, termios, threading, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import Patience, Shell, png_read

EXE = os.environ.get("PSL_SHELL") or shutil.which("psl-shell") or "/usr/lib/psl-desktop/psl-shell"
KNOB_ENOUGH = 118  # dp: let go here or further out, and it happens
RING = (0x3D, 0x86, 0xF5)  # around what is looked at, and around what can be joined
# Of the bar with so many icons (9.6): where they are taken hold of, from and to, and the middles of the two discs
PLACES = {1: (102, 198, 90, 210), 2: (88, 212, 76, 224), 3: (74, 226, 62, 238)}
MID = 52  # the height of all these middles
MENU = (150, 107, "below", 20)  # where the menu of a bar hangs
ROW = 48  # of a menu

SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$(dirname "$0")/systemctl.log"
[ -f "$(dirname "$0")/refuse" ] || exit 0
cat "$(dirname "$0")/refuse" >&2
exit 1
"""
WPCTL = """#!/bin/sh
d=$(dirname "$0")
case $1 in
get-volume) echo >> "$d/asked.log"; [ -f "$d/volume" ] && cat "$d/volume" ;;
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
    workspace and belongs to a process that does not listen. commands: what was asked. titles: of some of the windows."""

    def __init__(self, path, ids, titles=None):
        super().__init__(daemon=True)
        self.commands, self.told, self.titles = [], False, titles or {}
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
                    {"id": 200 + n, "type": "con", "name": self.titles.get(id, "Window " + id), "app_id": id, "pid": p.pid}]}]}
            for n, (id, p) in enumerate(self.windows.items())]}

    def asked(self):
        """The windows that were asked to close, in this order"""
        ids = ["[con_id=%d] kill" % (200 + n) for n in range(len(self.windows))]
        return [list(self.windows)[ids.index(c)] for c in self.commands if c in ids]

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
        """The picture of a panel once it does not change any more. Only the time counts in which psl-shell waits for something
        to happen: when the machine is busy it may just not have come to it."""
        def waits():
            with open("/proc/%d/stat" % self.s.proc.pid) as f:
                return f.read().rsplit(")", 1)[1].split()[0] == "S"
        patience, quiet, last = Patience(20), 0.0, None
        while quiet < 0.3:
            self.assertFalse(patience.over(), "it goes on changing")
            self.s.pump(0.02)
            now = self.s.pixels(id)[2]
            quiet = 0.0 if now != last else quiet + 0.02 if waits() else quiet
            last = now
        return last

    def color(self, id, x, y):
        """(r, g, b, alpha) at a point (dp)"""
        w, _, px = self.s.pixels(id)
        k = (int(y * self.s.panels[id].scale) * w + int(x * self.s.panels[id].scale)) * 4
        return px[k + 2], px[k + 1], px[k], px[k + 3]

    def extent(self, id):
        """Where something is drawn on a panel: left, upper, right, lower edge in dp; None: nowhere"""
        w, h, px = self.s.pixels(id)
        seen = [(i % w, i // w) for i, a in enumerate(px[3::4]) if a > 12]
        k = self.s.panels[id].scale
        return (min(x for x, _ in seen) / k, min(y for _, y in seen) / k, (max(x for x, _ in seen) + 1) / k,
                (max(y for _, y in seen) + 1) / k) if seen else None

    def discs(self, bar, n=1):
        """How wide the two discs of a bar with so many icons are, close and minimise, when nothing moves any more. 0: not there"""
        self.settled(bar.id)
        k = bar.scale
        return tuple(round(sum(self.color(bar.id, x + i / k, MID)[3] > 40 for i in range(-24 * k, 24 * k)) / k) for x in PLACES[n][2:])

    def menu_of(self, bar):
        """Opens the menu of a bar."""
        if self.s.shown("menu"):  # with the same icon the first pinch would only close it (3.6)
            self.s.hide("menu", "outside")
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

    def lines_of(self, bar):
        """Opens the menu of a bar; returns how many lines it has."""
        m = self.menu_of(bar)
        self.assertEqual((m.kind, m.at), ("menu", MENU))
        self.assertTrue(160 <= m.w <= 480)
        n = len([r for r in m.regions.values() if r.kind == "button" and r.h == ROW])
        self.assertEqual(m.h, n * ROW + 16)
        return n

    def go_on(self, bar, n):
        """Clicks item n of the menu of a bar, which opens another menu at the same place; returns how many lines that has."""
        self.menu_of(bar)
        shows = len(self.s.sent("show", id="menu"))
        self.s.click("menu", "item:%d" % n)
        self.s.wait(lambda: len(self.s.sent("show", id="menu")) > shows and self.s.shown("menu"), text="the second menu")
        m = self.s.panels["menu"]
        self.assertEqual((m.parent, m.at), (bar.id, MENU))
        self.assertTrue(160 <= m.w <= 480)
        return round((m.h - 16) / ROW)

    def tap(self, id, region):
        """A click while psl-spaced is busy: what psl-shell sends then is only read later."""
        r = self.s.panels[id].regions[region]
        self.s.send("click", ("id", id), ("region", region), ("x", r.mid[0]), ("y", r.mid[1]), ("by", "eyes"))
        time.sleep(0.1)

    def did(self, id, do):
        self.s.wait(lambda: self.s.sent("win", id=id, do=do), text="%s: %s" % (id, do))

    def louder(self):
        """The key for it, pressed when psl-shell knows how loud it is"""
        self.s.wait(lambda: self.lines("asked"), text="psl-shell asks how loud it is")
        self.s.wait_shown("library")  # it has drawn everything for the first time, and has time for the answer
        self.s.pump(0.3)
        self.s.action("volume_up")


class Bars(Case):
    def test_come_and_go(self):
        a, b = self.bar("term"), self.bar("editor")
        self.assertEqual((a.id, a.w, a.h, a.at), ("bar:term", 300, 104, (0, 0, "below", 0)))
        self.assertEqual([(r.name, r.kind, r.x, r.y, r.w, r.h) for r in a.regions.values()],
                         [("bar", "area", 0, 0, 300, 104), ("move", "move", 102, 0, 96, 104), ("close", "button", 0, 24, 102, 56),
                          ("min", "button", 198, 24, 102, 56)], "in this order: what is above the first one comes after it")
        self.s.gone("term")
        self.s.wait(lambda: a.id not in self.s.panels, text="the bar is dropped")
        self.assertTrue(b.shown)
        self.assertNotEqual(self.bar("term"), a)

    def test_psl_spaced_hangs_and_ends(self):
        """It takes nothing any more, so messages have to wait. The one after it hears none of them: it is told everything from the
        beginning."""
        self.bar("term")
        for i in range(2000):  # each says two things, and there is room for about 1400 of them on the way
            self.s.send("cmd", ("text", "set motion %d" % (i % 2)))
        there = lambda what: struct.unpack("i", fcntl.ioctl(self.s.sock, what, bytes(4)))[0]
        patience = Patience(20)
        while there(termios.TIOCOUTQ) and not patience.over():  # it has not read all of that yet
            time.sleep(0.02)
        self.assertLess(there(termios.FIONREAD), 4000 * 40, "there is no more room")
        self.s.log.clear()
        self.s.again()
        self.s.wait_shown("bar:term")
        self.assertEqual(self.s.log[0][0], "hello")
        self.assertEqual(len(self.s.sent("set")), 1)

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
        edge = (90 - 18, MID)  # of a disc of 40, outside of one of 28
        self.assertEqual(self.color(b.id, *edge)[3], 0)
        commits = b.commits
        self.s.look(b.id, "close")
        self.settled(b.id)
        self.assertEqual(self.color(b.id, *edge), RING + (255,))
        self.assertLessEqual(b.commits - commits, 10, "a few steps, not a film")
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
        r, g, blue, a = self.color(b.id, 165 + 7, 67)  # beside the sign in it
        self.assertTrue(blue > 2 * r and a == 255, "the badge is in the accent colour")
        self.assertEqual(self.extent(b.id)[:2], (150 - 21, MID - 21), "it is within the lower right part of the icon")
        self.assertLessEqual(max(self.extent(b.id)[2] - 150, self.extent(b.id)[3] - MID), 26)
        self.s.window("term", locked=0)
        self.assertAlike(self.settled(b.id), plain)

    def test_no_names(self):
        """Nothing comes up at a bar, however long it is looked at, neither of one window nor of a group (9.6)."""
        b, _ = self.bar("term"), self.bar("editor")
        for others in [], ["editor"]:
            self.s.group("term", *others)
            for region in "bar", "close", "min", "move":
                self.s.look(b.id, region)
                self.s.pump(0.8)
        self.assertEqual(self.s.sent("show", id="tip"), [])
        self.s.look("dock", "spaces")
        self.s.wait_shown("tip")


class Look(Case):
    """How the bar looks while nobody looks there, and when somebody does (9.6)"""
    scale = 2

    def test_only_the_icon(self):
        """Nobody looks: there is the round icon, 40 dp, without any ground. Its edge is light inside and dark outside, so that one of
        them can be seen whatever is behind it."""
        b = self.bar("term")
        self.settled(b.id)
        self.assertEqual(self.extent(b.id), (150 - 21, MID - 21, 150 + 21, MID + 21))
        self.assertGreater(min(self.color(b.id, 150 - 19.4, MID)[:3]), 180, "the light edge")
        dark = self.color(b.id, 150 - 20.6, MID)
        self.assertTrue(max(dark[:3]) < 60 < dark[3], ("the dark one", dark))

    def test_discs(self):
        """Any part of the bar will do, and both come out: 28 dp, 60 beside the middle, light and see-through, with their signs. The one
        that is looked at becomes white and 40 dp wide."""
        b = self.bar("term")
        for region, want in ("bar", (28, 28)), ("move", (28, 28)), ("close", (40, 28)), ("min", (28, 40)), (None, (0, 0)):
            self.s.look(b.id, region) if region else self.s.look()
            self.assertEqual(self.discs(b), want, region)
            for i, (part, x) in enumerate((("close", 90), ("min", 210))):
                if not region:
                    continue
                r, g, blue, a = self.color(b.id, x, MID)
                self.assertGreater(a, 250, "the sign of " + part)
                self.assertTrue(r > 2 * g and r > 2 * blue if part == "close" else max(r, g, blue) < 60, (part, r, g, blue))
                ground = self.color(b.id, x, MID - want[i] / 2 + 5)
                self.assertTrue(ground[3] == 255 and min(ground) > 235 if want[i] == 40 else 110 < ground[3] < 150, (region, part, ground))
        self.s.look(b.id, "bar")
        self.settled(b.id)
        self.assertNotIn(RING, {self.color(b.id, x / 2, MID)[:3] for x in range(600)}, "nothing of it has the ring: a pinch does nothing")

    def test_icon_grows(self):
        """To 1.1 of its size, with a ring around it"""
        b = self.bar("term")
        self.s.look(b.id, "bar")
        self.settled(b.id)
        self.assertEqual(self.color(b.id, 150 - 23, MID)[3], 0)
        self.s.look(b.id, "move")
        self.settled(b.id)
        self.assertEqual(self.color(b.id, 150 - 23, MID), RING + (255,))
        self.assertGreater(min(self.color(b.id, 150 - 1.1 * 18.9, MID)[:3]), 150, "its edge is further out")

    def test_quick_to_come_quicker_to_go(self):
        """0.13 s and 0.05 s; the one that is looked at has its size after 0.16 s"""
        b = self.bar("term")
        self.settled(b.id)
        took = {"bar": [], "close": [], None: []}
        for _ in range(4):  # the machine may be busy now and then
            for region, times in took.items():
                began = time.monotonic()
                self.s.look(b.id, region) if region else self.s.look()
                self.settled(b.id)
                times.append(self.s.when["commit", b.id] - began)
        for times, least, most in zip(took.values(), (0.09, 0.12, 0.03), (0.19, 0.22, 0.09)):
            self.assertTrue(least < min(times) < most, took)

    def test_moved(self):
        """While the window is moved or gets another size there is only the icon: psl-spaced says that nothing is looked at (4.3)."""
        b = self.bar("term")
        quiet = self.settled(b.id)
        self.s.look(b.id, "move")
        where = (("id", b.id), ("region", "move"), ("x", 150.0), ("y", 52.0), ("by", "eyes"))
        self.s.send("down", *where)
        self.assertEqual(self.discs(b), (28, 28), "it is not moved yet")
        self.s.look()
        self.assertAlike(self.settled(b.id), quiet)
        self.s.look(b.id, "move")
        self.s.send("up", *where, ("long", 0))
        self.assertEqual(self.discs(b), (28, 28), "let go: what is looked at counts again")


class Still(Case):
    """With the setting that nothing moves"""

    def prepare(self, env):
        os.makedirs(os.path.join(self.dir, "psl-desktop"))
        self.write("psl-desktop/shell.conf", "motion=0\n")
        env["XDG_CONFIG_HOME"] = self.dir

    def test_at_once(self):
        b = self.bar("term")
        self.settled(b.id)
        for region, want in ("bar", (28, 28)), ("close", (40, 28)), ("move", (28, 28)), (None, (0, 0)):
            commits = b.commits
            self.s.look(b.id, region) if region else self.s.look()
            self.assertEqual(self.discs(b), want)
            self.assertEqual(b.commits - commits, 1, region)


class Menus(Case):
    def test_items(self):
        b = self.bar("term")
        self.assertEqual(self.lines_of(b), 6)  # nobody is there to join it with
        self.assertEqual([r.name for r in self.s.panels["menu"].regions.values() if r.kind == "button"], ["item:%d" % i for i in range(6)])
        self.s.hide("menu", "outside")
        for n, do, after in (1, "lock", "locked"), (1, "unlock", "locked"), (2, "only", "only"), (2, "unonly", "only"), (5, "min", "min"):
            self.choose(b, n)
            self.did("term", do)
            self.assertEqual(int(self.s.windows["term"][after]), int(not do.startswith("un")))

    def test_keyboard(self):
        """While it is there, it is where the menu would be: that opens above the bar then"""
        b = self.bar("term")
        self.choose(b, 0)
        self.s.wait_shown("keyboard")
        self.assertEqual(self.menu_of(b).at[1:3], (24, "above"), "the keyboard would hide its lines")
        self.s.hide("menu", "outside")
        self.choose(b, 0)
        self.s.wait_hidden("keyboard")
        self.assertEqual(self.menu_of(b).at[1:3], (107, "below"))

    def test_size(self):
        """Of words only, which begin 24 dp from the edge in every line; as wide as the longest one, but not less than 160 (9.7)"""
        b = self.bar("term")
        m = self.menu_of(b)
        self.assertEqual(m.h, 6 * 48 + 16)
        self.assertEqual([(r.name, r.x, r.y, r.w, r.h) for r in m.regions.values() if r.kind == "button"],
                         [("item:%d" % i, 8, 8 + 48 * i, m.w - 16, 48) for i in range(6)])
        self.settled("menu")
        ends = []
        for i in range(6):
            ink = [x for x in range(4, int(m.w) - 4) if any(self.color("menu", x, 8 + 48 * i + y)[0] > 120 for y in range(12, 36))]
            self.assertTrue(23 <= ink[0] <= 28, (i, ink[0]))
            ends.append(ink[-1])
        self.assertTrue(m.w > 160 and m.w - 24 - 4 <= max(ends) <= m.w - 24, (m.w, ends))
        self.s.look("menu", "item:2")
        self.settled("menu")
        self.assertEqual(self.color("menu", 10, 8 + 2 * 48 + 24), RING + (255,))
        ground, others = (self.color("menu", 18, 8 + i * 48 + 24) for i in (2, 3))
        self.assertGreater(min(ground[:3]), max(others[:3]) + 20, "the line that is looked at has a lighter ground")
        self.bar("x")
        self.go_on(b, 3)
        self.assertEqual(self.s.panels["menu"].w, 160)

    def test_same_icon_again(self):
        """The pinch that opens a menu closes it the next time and does nothing else, and opens it the time after that (3.6). The
        same when a line of it has led to another menu"""
        a, b = self.bar("term"), self.bar("editor")
        for open in self.menu_of, lambda b: self.go_on(b, 3), lambda b: self.go_on(b, 4):
            for _ in range(2):
                open(b)
                shows = len(self.s.sent("show", id="menu"))
                self.s.click(b.id, "move")
                self.s.pump(0.3)
                self.assertFalse(self.s.shown("menu"))
                self.assertEqual(len(self.s.sent("show", id="menu")), shows)
        self.menu_of(b)
        self.s.hide("menu", "outside")  # a pinch where nothing is; the next one is a new one
        self.menu_of(b)
        self.menu_of(a)  # the icon of another bar opens its own menu with the same pinch
        self.assertEqual(self.s.sent("win"), [])

    def test_other_button(self):
        """While a menu is open every other button does what it does with the first pinch (3.6)."""
        a, b = self.bar("term"), self.bar("editor")
        self.menu_of(b)
        self.s.click(b.id, "min")
        self.did("editor", "min")
        self.menu_of(a)
        self.s.click("dock", "tasks")
        self.s.wait_shown("tasks")
        self.assertFalse(self.s.shown("menu"))

    def test_ways_to_close(self):
        b = self.bar("term")
        for why in "outside", "home", "window":
            self.menu_of(b)
            self.s.hide("menu", why)
            self.s.pump(0.1)
            self.assertFalse(self.s.shown("menu"))
        self.menu_of(b)
        self.s.send("action", ("name", "control"), ("by", "key"))  # a panel that a key has opened closes it, too
        self.s.wait_shown("control")
        self.assertFalse(self.s.shown("menu"))
        self.s.hide("control", "outside")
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

    def test_no_names_on_top_of_it(self):
        """The name of a button beside the menu would hide some of its lines. It comes when the menu has gone"""
        b = self.bar("term")
        for region in "library", "spaces":
            self.menu_of(b)
            self.s.look("dock", region)
            self.s.pump(1)
            self.assertFalse(self.s.shown("tip"), region)
            self.s.hide("menu", "outside")
            self.assertEqual(self.s.wait_shown("tip").parent, "dock")
            self.s.look()
            self.s.wait_hidden("tip")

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
        where = (("id", "menu"), ("region", "item:1"), ("x", 100.0), ("y", 80.0), ("by", "eyes"))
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


class Together(Case):
    """What the tests of several windows have in common"""

    def windows(self, ids):
        """Opened one after the other; returns their bars."""
        self.bar_of = {id: self.bar(id, focus=0) for id in ids}
        return self.bar_of

    def icons(self, bar, n):
        """The colours of its icons in their order: high up in each of them, where neither the letter nor the next icon is"""
        self.settled(bar.id)
        return [self.color(bar.id, 150 + 28 * i - 14 * (n - 1), 37)[:3] for i in range(n)]

    def laid_out(self, bar, n):
        """Everything is where it belongs with so many icons."""
        left, right, _, _ = PLACES[n]
        want = {"bar": ("area", 0, 0, 300, 104), "move": ("move", left, 0, right - left, 104), "close": ("button", 0, 24, left, 56),
                "min": ("button", right, 24, 300 - right, 56)}
        self.s.wait(lambda: {r.name: (r.kind, r.x, r.y, r.w, r.h) for r in bar.regions.values()} == want, text="a bar with %d icons" % n)

    def in_view(self):
        """The windows whose bars can be seen"""
        return "".join(sorted(id for id, b in self.bar_of.items() if self.s.shown(b.id)))


class Groups(Together):
    """Windows that stand together (3.13): one bar with the icons of all of them. They have no applications here, so an icon
    is the first letter of the window's name, on a colour that is made of the name."""

    def test_one_bar_for_all(self):
        bars = self.windows("abc")
        own = {id: self.icons(b, 1)[0] for id, b in bars.items()}
        alone = {id: self.settled(b.id) for id, b in bars.items()}
        self.assertEqual(len(set(own.values())), 3)
        a, log = bars["a"], len(self.s.log)
        for others, stacked, order, seen in ("b", 0, "ab", "ac"), ("bc", 0, "cab", "a"), ("bc", 1, "cab", "a"), ("b", 1, "ba", "ac"):
            commits = a.commits
            self.s.group("a", *others, stacked=stacked)
            self.laid_out(a, len(order))
            self.assertEqual(self.icons(a, len(order)), [own[id] for id in order], (others, stacked))
            self.assertEqual(self.in_view(), seen)
            self.assertLessEqual(a.commits - commits, 1, "in one step")
            half = 21 + 14 * (len(order) - 1)
            self.assertEqual(self.extent(a.id), (150 - half, MID - 21, 150 + half, MID + 21), "only the icons, each on the one before")
            for i in range(1, len(order)):  # a light edge between two icons, on the left of the upper one
                self.assertGreater(min(self.color(a.id, 150 + 28 * i - 14 * (len(order) - 1) - 19.5, MID)[:3]), 180)
            self.s.look(a.id, "bar")
            self.assertEqual(self.discs(a, len(order)), (28, 28), "the discs give way")
            self.s.look()
            self.settled(a.id)
            for id in others:  # nobody sees these now; they are ready for the moment in which the group falls apart
                self.laid_out(bars[id], 1)
        self.s.group("a")
        for id, b in bars.items():
            self.laid_out(b, 1)
            self.assertAlike(self.settled(b.id), alone[id])
        self.assertEqual(self.in_view(), "abc")
        self.assertEqual(self.s.log[log:], [], "psl-spaced shows and hides them, and a bar never changes its size")

    def test_the_main_window_goes(self):
        for stacked, next, order in (0, "c", "cb"), (1, "b", "cb"):
            bars = self.windows("abc")
            own = {id: self.icons(b, 1)[0] for id, b in bars.items()}
            self.s.group("a", "b", "c", stacked)
            self.laid_out(bars["a"], 3)
            self.s.gone("a")
            self.laid_out(bars[next], 2)
            self.assertEqual(self.icons(bars[next], 2), [own[id] for id in order])
            self.s.wait(lambda: self.in_view() == next, text="only the bar of " + next)
            self.s.gone(next)
            self.s.wait(lambda: len(self.bars()) == 1, text="one bar")
            for id in list(self.s.windows):
                self.laid_out(bars[id], 1)
                self.s.gone(id)

    def test_connection_breaks(self):
        """A new psl-spaced knows the group, and tells of it when it tells of the windows. The second menu is open again."""
        self.windows("abc")
        self.s.group("a", "b", "c")
        order = self.icons(self.bar_of["a"], 3)
        self.s.again()
        self.s.wait_shown("bar:a")
        self.laid_out(self.s.panels["bar:a"], 3)
        self.assertEqual(self.icons(self.s.panels["bar:a"], 3), order)
        self.assertEqual(self.in_view(), "a")
        self.s.group("a", "b")
        self.go_on(self.s.panels["bar:a"], 2)
        self.s.again()
        self.s.click("menu", "item:0")
        self.did("c", "join")

    def test_looked_at(self):
        """The discs and the icons grow at their new places, and nothing of it is left over."""
        self.windows("abc")
        for n, others in (2, "b"), (3, "bc"):
            self.s.group("a", *others)
            quiet = self.settled("bar:a")
            for region, x in ("close", PLACES[n][2] - 18), ("min", PLACES[n][3] + 17), ("move", 150 - 1.1 * (21 + 14 * (n - 1))):
                self.assertEqual(self.color("bar:a", x, 52)[3], 0, (n, region))
                self.s.look("bar:a", region)
                self.settled("bar:a")
                self.assertAlike(self.color("bar:a", x, 52), RING + (255,), (n, region))
                self.s.look()
                self.assertAlike(self.settled("bar:a"), quiet, (n, region))

    def test_grows_while_looked_at(self):
        """The group changes while somebody looks at its bar: the discs are at their new places at once."""
        a = self.windows("abc")["a"]
        self.s.look("bar:a", "bar")
        for others in "b", "bc", "":
            self.s.group("a", *others)
            self.laid_out(a, 1 + len(others))
            self.assertEqual(self.discs(a, 1 + len(others)), (28, 28), others)

    def test_minimise_and_back(self):
        """One message is enough, all of them go and come back together."""
        self.windows("abc")
        for others in "b", "bc":
            self.s.group("a", *others)
            self.s.log.clear()
            self.s.click("bar:a", "min")
            self.did("a", "min")
            self.s.wait_hidden("bar:a")
            self.assertEqual([w["min"] for w in self.s.windows.values()], [int(id in "a" + others) for id in "abc"])
            self.s.cmd("open tasks")
            self.s.click("tasks", "win:b")
            self.did("b", "raise")
            self.s.wait_shown("bar:a")
            self.assertEqual([w["min"] for w in self.s.windows.values()], [0, 0, 0])
            self.assertEqual([m["do"] for m in self.s.sent("win")], ["min", "raise"])

    def test_menu(self):
        """What it offers for one window, two and three, and what each line does"""
        bars = self.windows("abc")
        a = bars["a"]
        for others, lines in ("", ["keyboard", "lock", "only", "join", "space", "close", "min"]), \
                ("b", ["keyboard", "only", "join", "stack", "split", "space", "close", "min"]), \
                ("bc", ["keyboard", "only", "stack", "split", "space", "close", "min"]):
            self.s.group("a", *others)
            self.assertEqual(self.lines_of(a), len(lines), others)
            self.choose(a, 0)
            self.s.wait_shown("keyboard")
            self.choose(a, 0)
            self.s.wait_hidden("keyboard")
            self.s.log.clear()
            if "lock" in lines:
                self.choose(a, 1)
                self.did("a", "lock")
                self.assertEqual(self.lines_of(a), 6, "it cannot be joined while it is locked")
                self.choose(a, 1)
                self.did("a", "unlock")
            for do in "only", "unonly":
                self.choose(a, lines.index("only"))
                self.did("a", do)
            if "join" in lines:
                self.assertEqual(self.go_on(a, lines.index("join")), 3 - len("a" + others))
                self.s.hide("menu", "outside")
            if "stack" in lines:
                for do in "stack", "row":
                    self.choose(a, lines.index("stack"))
                    self.did("a", do)
                    self.assertEqual({w["stacked"] for id, w in self.s.windows.items() if id in "a" + others}, {int(do == "stack")})
                self.choose(a, lines.index("split"))
                self.did("a", "split")
                self.s.wait(lambda: self.in_view() == "abc", text="every one has its own bar")
                self.s.group("a", *others)
            self.assertEqual(self.go_on(a, lines.index("space")), 3)
            self.s.hide("menu", "outside")
            self.choose(a, lines.index("min"))
            self.did("a", "min")
            self.assertEqual({m["id"] for m in self.s.sent("win")}, {"a"}, "psl-spaced takes the others along")
            self.s.window("a", visible=1, min=0)
            for id in others:
                self.s.window(id, visible=1, min=0)

    def test_only_from_another_one(self):
        """The focus view may be about another window of the group; it is left all the same."""
        self.windows("ab")
        self.s.group("a", "b")
        self.s.window("b", only=1)
        self.choose(self.bar_of["a"], 1)
        self.did("b", "unonly")

    def test_join(self):
        """The window whose menu it is stays, the other one comes to it: the one used last is offered first."""
        self.windows("abcd")
        self.s.window("b", focus=1)
        self.s.window("b", focus=0)
        self.assertEqual(self.go_on(self.bar_of["a"], 3), 3)
        self.s.click("menu", "item:0")
        self.did("b", "join")
        self.assertEqual(self.s.sent("win"), [{"id": "b", "do": "join", "with": "a"}])
        self.laid_out(self.bar_of["a"], 2)
        self.assertFalse(self.s.shown("menu"))
        self.assertEqual(self.go_on(self.bar_of["a"], 2), 2)
        self.s.click("menu", "item:1")
        self.did("c", "join")
        self.laid_out(self.bar_of["a"], 3)
        self.s.wait(lambda: self.in_view() == "ad", text="the bars")
        self.assertEqual(self.lines_of(self.bar_of["a"]), 7, "there is no room for a fourth one")
        self.s.hide("menu", "outside")
        self.assertEqual(self.lines_of(self.bar_of["d"]), 6, "nor can it have anybody of a group")

    def test_two_clicks_in_a_row(self):
        """The second one, on a line of the first menu, may come when the other menu has been opened. It is not for that one."""
        self.windows("abcdef")
        self.menu_of(self.bar_of["a"])
        self.tap("menu", "item:3")
        self.tap("menu", "item:3")
        self.s.wait(lambda: self.s.panels["menu"].h == 5 * ROW + 16 and self.s.shown("menu"), text="the second menu")
        self.s.pump(0.2)
        self.assertEqual(self.s.sent("win"), [])
        self.s.click("menu", "item:3")
        self.did("c", "join")

    def test_eight_at_most(self):
        """Many windows: only the ones used last"""
        self.windows("abcdefghijkl")
        self.assertEqual(self.go_on(self.bar_of["a"], 3), 8)
        self.s.click("menu", "item:7")
        self.did("e", "join")
        self.assertEqual(self.go_on(self.bar_of["a"], 2), 8)
        self.s.click("menu", "item:0")
        self.did("l", "join")

    def test_who_cannot_be_joined(self):
        """3.13: minimised, in another space, out of sight, locked, or in a group already"""
        self.windows("abcdefghi")
        self.s.window("b", visible=0, min=1)
        self.s.window("c", space=2)
        self.s.window("d", visible=0)
        self.s.window("e", locked=1)
        self.s.group("f", "g")
        self.assertEqual(self.go_on(self.bar_of["a"], 3), 2)  # h and i
        self.s.click("menu", "item:1")
        self.did("h", "join")
        self.assertEqual(self.go_on(self.bar_of["f"], 2), 1)
        self.s.click("menu", "item:0")
        self.did("i", "join")
        self.assertEqual(self.lines_of(self.bar_of["a"]), 7, "nobody is left")

    def test_things_change_meanwhile(self):
        """What was offered is not possible any more when it is chosen: nothing happens."""
        self.windows("abcd")
        a = self.bar_of["a"]
        for change in lambda: self.s.gone("b"), lambda: self.s.window("b", visible=0, min=1), lambda: self.s.window("b", locked=1), \
                lambda: self.s.window("b", space=3), lambda: self.s.group("c", "b"), lambda: self.s.window("a", locked=1), \
                lambda: self.s.group("a", "c", "d"):
            self.bar("b", visible=1, min=0, locked=0, space=self.s.space, focus=1)
            self.s.window("b", focus=0)
            self.go_on(a, 3)
            change()
            self.assertTrue(self.s.shown("menu"))
            self.s.click("menu", "item:0")
            self.s.wait_hidden("menu")
            self.s.pump(0.1)
            self.assertEqual(self.s.sent("win"), [])
            self.s.window("a", locked=0)
            for id in "ac":
                self.s.group(id)
        self.go_on(a, 3)
        self.s.gone("a")  # and now its own window
        self.s.wait(lambda: "menu" not in self.s.panels, text="the menu is dropped")
        self.assertEqual(self.s.sent("win"), [])

    def test_falls_apart_under_its_menu(self):
        """The other window goes while the menu of the group is open: what is chosen then is only about the one that is left."""
        self.windows("ab")
        for item, do in (2, "stack"), (3, "split"), (6, "min"):
            self.bar("b", focus=0)
            self.s.group("a", "b")
            self.assertEqual(self.lines_of(self.bar_of["a"]), 7)
            self.s.gone("b")
            self.laid_out(self.bar_of["a"], 1)
            self.s.click("menu", "item:%d" % item)
            self.did("a", do)
            self.laid_out(self.bar_of["a"], 1)
        self.assertEqual([m["do"] for m in self.s.sent("win")], ["stack", "split", "min"])

    def test_ways_to_close_the_second_menu(self):
        def mode(name):  # what psl-spaced does then
            self.s.hide("menu", "mode")
            self.s.mode = name
            self.s._tell_all("mode")
        self.windows("ab")
        a = self.bar_of["a"]
        for item in 3, 4:
            for why in "outside", "home":
                self.go_on(a, item)
                self.s.hide("menu", why)
                self.s.pump(0.1)
                self.assertFalse(self.s.shown("menu"))
            for leave, back in (lambda: self.s.window("a", visible=0, min=1), lambda: self.s.window("a", visible=1, min=0)), \
                    (lambda: self.s.cmd("space 2"), lambda: self.s.cmd("space 1")), (lambda: mode("shut"), lambda: mode("open")):
                self.go_on(a, item)
                leave()
                self.s.wait_hidden("menu")
                self.s.wait_hidden(a.id)
                back()
                self.s.wait_shown(a.id)
                self.s.pump(0.2)
                self.assertFalse(self.s.shown("menu"), "it does not come back with its bar")
        self.assertEqual(self.lines_of(a), 7, "and it begins with the first one again")
        self.assertEqual(self.s.sent("win"), [])

    def test_another_space(self):
        self.windows("abc")
        self.assertEqual(self.go_on(self.bar_of["c"], 4), 3)
        self.s.click("menu", "item:1")  # the one in view is not among them: 2, 3, 4
        self.did("c", "space")
        self.assertEqual(self.s.sent("win"), [{"id": "c", "do": "space", "space": "3"}])
        self.s.wait_shown("toast")
        self.s.wait_hidden("bar:c")
        self.s.group("a", "b")
        self.assertEqual(self.go_on(self.bar_of["a"], 4), 3)  # c is not here any more, and cannot be joined
        self.s.click("menu", "item:0")
        self.did("a", "space")
        self.s.wait(lambda: not self.in_view(), text="both are in the other one")
        self.assertEqual([w["space"] for w in self.s.windows.values()], [2, 2, 3])

    def test_pulled_together(self):
        """While a window is held beside the bar of another one, both show that they can be joined; until they cannot."""
        bars = self.windows("abc")
        edge, icon = (150 - 22, MID), (150, 37)  # outside of the icon, inside of its ring

        def hold():
            self.s.look("bar:a", "move")
            self.s.send("down", ("id", "bar:a"), ("region", "move"), ("x", 150.0), ("y", 52.0), ("by", "eyes"))
            self.s.look()  # it is moved (4.3)
        hold()
        before = {id: self.settled(b.id) for id, b in bars.items()}
        own = {id: self.color("bar:" + id, *icon) for id in "abc"}

        def ready(with_):
            self.s.send("join", ("id", "a"), ("with", with_), ("on", 1))
            now = {id: self.settled(b.id) for id, b in bars.items() if b.id in self.s.panels}
            for id in now:
                ring = self.color("bar:" + id, *edge)
                self.assertAlike(ring, RING + (255,) if id in "a" + with_ else (0, 0, 0, 0), "the ring of " + id)
                self.assertEqual(self.color("bar:" + id, *icon) != own[id], id == "a", "the icon of the one that is held")

        def nothing(*ids):
            for id in ids:
                self.assertAlike(self.settled("bar:" + id), before[id], "the bar of " + id)
        ready("b")
        self.s.send("join", ("id", "a"), ("with", "b"), ("on", 0))
        nothing("a", "b", "c")
        ready("c")
        self.s.gone("c")
        nothing("a", "b")
        ready("b")
        self.s.again()
        self.s.wait_shown("bar:b")
        nothing("b")
        hold()
        nothing("a")
        ready("b")
        self.s.gone("a")
        nothing("b")


class InSpaces(Case):
    """With a file that says which spaces there are, in the order of their panel; the first one is in view."""
    spaces = ()

    def prepare(self, env):
        os.makedirs(os.path.join(self.dir, "psl-desktop"))
        self.write("psl-desktop/spaces.conf", "current=%d\n" % self.spaces[0] + "".join(
            "%d.kind=default\n" % id if id == 1 else "%d.kind=own\n%d.name=%s\n" % (id, id, "空" * 24) for id in self.spaces))
        env["XDG_CONFIG_HOME"] = self.dir


class OneSpace(InSpaces):
    spaces = 1,

    def test_nowhere_to_go(self):
        """The menu does not offer to move a window when there is no other space."""
        self.assertEqual(self.lines_of(self.bar("a")), 5)


class TenSpaces(InSpaces):
    spaces = 40, 7, 1, 4, 12, 3, 99, 15, 2, 31  # there cannot be more

    def test_there_and_back(self):
        b = self.bar("a")
        for here, line, there in (40, 8, 31), (31, 0, 40), (40, 5, 99):
            self.assertEqual(self.go_on(b, 3), 9)
            self.s.click("menu", "item:%d" % line)
            self.s.wait(lambda: self.s.windows["a"]["space"] == there, text="the window goes from %d to %d" % (here, there))
            self.assertLessEqual(self.s.wait_shown("toast").w, 320)
            self.s.cmd("space %d" % there)
            self.s.wait_shown(b.id)


class Closing(Together):
    """With sway, which knows the titles and closes the windows."""
    titles = {"a": "Notes", "b": "", "c": "很长很长的标题" * 3, "d": "很长很长的标题" * 12, "e": "A document with a very long title " * 4,
              "f": "عنوان طويل جدا " * 9, "g": "\N{WINDOW}" * 40, "h": "é" * 63 + "ü", "i": "<b>&amp;\t%s\N{RIGHT-TO-LEFT OVERRIDE}"}

    def prepare(self, env):
        env["SWAYSOCK"] = os.path.join(self.dir, "sway")
        self.sway = FakeSway(env["SWAYSOCK"], self.titles, self.titles)
        self.addCleanup(self.sway.end)

    def setUp(self):
        super().setUp()
        self.s.wait(lambda: self.sway.told, text="psl-shell has asked sway")

    def asked(self, *ids):
        """These and no others are asked to close; they do so."""
        self.s.wait(lambda: len(self.sway.asked()) >= len(ids), text="%s are asked to close, not %s" % (ids, self.sway.asked()))
        self.s.pump(0.2)
        self.assertEqual(sorted(self.sway.asked()), sorted(ids))
        for id in ids:
            self.s.gone(id)
        self.sway.commands.clear()

    def test_two(self):
        """The disc closes all windows of the group, and so does the menu. Two of them without a question"""
        for item in None, 6:  # keyboard, focus view, join, stack, split, space, close
            self.windows("abc")
            self.s.group("a", "b")
            if item:
                self.choose(self.bar_of["a"], item)
            else:
                self.s.click("bar:a", "close")
            self.asked("a", "b")
            self.assertFalse(self.s.shown("dialog"))

    def test_three(self):
        """More than two only after a question; a way out of it that is no answer closes nothing."""
        self.windows("abcd")
        self.s.group("a", "b", "c")
        for item in None, 5:  # keyboard, focus view, stack, split, space, close
            for end in lambda: self.s.click("dialog", "button:0"), lambda: self.s.hide("dialog", "home"):
                if item:
                    self.choose(self.bar_of["a"], item)
                else:
                    self.s.click("bar:a", "close")
                self.s.wait_shown("dialog")
                end()
                self.s.wait(lambda: "dialog" not in self.s.panels, text="the question is gone")
                self.assertEqual(self.sway.asked(), [])
        self.assertTrue(self.s.shown("bar:a"))
        self.s.click("bar:a", "close")
        self.s.wait_shown("dialog")
        self.s.gone("a")  # one of them ends by itself: the answer is about the others
        self.s.click("dialog", "button:1")
        self.asked("b", "c")
        self.assertEqual(self.in_view(), "d")

    def test_two_clicks_in_a_row(self):
        """They ask once, not twice, and may do so again later."""
        self.windows("abc")
        self.s.group("a", "b", "c")
        for asked in 1, 2:
            self.tap("bar:a", "close")
            self.tap("bar:a", "close")
            self.s.click("dialog", "button:0")
            self.s.wait(lambda: "dialog" not in self.s.panels, text="the question is gone")
            self.s.pump(1.0)
            self.assertEqual(len(self.s.sent("show", id="dialog")), asked)

    def test_one_alone(self):
        """close-window, which is also Super + W, is about the window with the focus. The others stay together (3.13)."""
        self.windows("abc")
        self.s.group("a", "b", "c")
        self.s.window("b", focus=1)
        self.s.cmd("close-window")
        self.asked("b")
        self.laid_out(self.bar_of["a"], 2)

    def test_titles(self):
        """What is chosen is what was read. The title of c just fits into its line, that of d is cut where the line ends."""
        def wide(line):  # how far its words go
            y = 8 + ROW * line
            return max(x for x in range(8, 472) if any(self.color("menu", x, y + k)[0] > 120 for k in range(12, 36)))
        self.windows("abcdefghi")
        for item, lines, first in (3, 8, "i"), (2, 7, "h"):
            self.assertEqual(self.go_on(self.bar_of["a"], item), lines)
            self.assertEqual(self.s.panels["menu"].w, 480)
            self.settled("menu")
            c, d = (wide(lines + ord("a") - ord(id)) for id in "cd")
            self.assertTrue(24 + 16 * 20 < c < 24 + 16 * 21 and 440 < d <= 456, (c, d))
            self.s.click("menu", "item:0")
            self.did(first, "join")
        self.s.wait(lambda: self.in_view() == "abcdefg", text="one bar for the three")
        for word in "WARNING", "CRITICAL", "Invalid":
            self.assertNotIn(word, self.s.output())


class Marks(unittest.TestCase):
    """The lessons show where the icon is, or the disc that closes (6.10): the ring is on it. While the disc has not come out it is on
    the icon, for there one has to look first. Offline, by the pictures that psl-shell makes of itself."""

    def test_marks(self):
        dir = tempfile.mkdtemp(prefix="test-marks-")
        self.addCleanup(shutil.rmtree, dir)
        env = dict(os.environ, LC_ALL="C.UTF-8", HOME=dir)
        subprocess.run([EXE, "--shots", dir, "bars"], env=env, check=True, stdout=subprocess.DEVNULL)
        for name, marked in ("", ""), ("-looked-at", ""), ("-mark-move", "icon"), ("-mark-close", "icon"), \
                ("-mark-close-move", "icon disc"), ("-two", ""):
            w, h, rows = png_read(os.path.join(dir, "bar:browser%s.png" % name))
            self.assertEqual((w, h), (600, 208))
            for part, x in ("icon", 150 - 22), ("disc", 90 - 12):  # in the ring around it, 4 dp wide
                self.assertEqual(tuple(rows[104][8 * x:8 * x + 4]) == RING + (255,), part in marked, (name, part))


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
        self.all_asked = time.monotonic() + 5.5  # by then every one has had its 5 s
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
        self.assertTrue(all(r.h == 48 and r.y + r.h == d.h - 32 for r in self.buttons()))
        left, right = sorted(self.buttons(), key=lambda r: r.x)
        self.assertEqual((left.x, right.x - left.x - left.w, right.x + right.w), (32, 8, 480 - 32))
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

    def test_comes_first(self):
        """Behind a question nobody could reach what opens: it does not open until there is an answer (3.7)"""
        self.bar("w0")
        self.s.pump(0.5)  # when psl-shell has begun without a window, the library has opened by itself
        self.s.cmd("close library")
        self.s.wait_hidden("library")
        self.ask("w0")
        for text in "open library", "toggle notes", "toggle control":
            self.s.cmd(text)
        self.s.action("control")
        self.s.pump(0.5)
        self.assertEqual([p for p in ("library", "control", "tasks", "notes", "spaces") if self.s.shown(p)], [])
        self.assertTrue(self.s.shown("dialog"))
        self.s.click("dialog", "button:0")
        self.s.wait_hidden("dialog")
        self.s.action("control")
        self.s.wait_shown("control")

    def test_confirmed_late(self):
        """That the first question is hidden may be confirmed when the second one is there already."""
        self.ask("w0", "w1")
        self.s.pump(max(self.all_asked - time.monotonic(), 0))
        self.tap("dialog", "button:0")
        time.sleep(0.5)
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("dialog"), "it still waits for its own answer")
        self.s.click("dialog", "button:0")
        self.s.wait(lambda: "dialog" not in self.s.panels, text="the last one is answered")

    def test_end_it(self):
        self.ask("w3", "w4")
        self.s.click("dialog", "button:1")
        self.assertEqual(self.sway.windows["w3"].wait(60), -9)
        self.next(2)
        self.assertIsNone(self.sway.windows["w4"].poll())

    def test_not_more_than_nine(self):
        self.ask(*self.sway.windows)
        self.s.pump(max(self.all_asked - time.monotonic(), 0))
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
        done = []
        for region, dx, verb in ("knob", KNOB_ENOUGH, "poweroff"), ("knob", -KNOB_ENOUGH, "reboot"), ("off", -400, "reboot"), ("restart", 400, "poweroff"):
            self.open()
            self.s.drag("power", region, [(dx / 3, 0), (dx, 5)])
            self.s.wait_hidden("power")
            done.append(verb)  # the same one twice in a row: all of them are looked at, not only the last
            self.s.wait(lambda: self.lines("systemctl") == done, text=" ".join(done))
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

    def test_held_first(self):
        """The hand has come some way before the drag begins (8.3): the knob goes on from the middle, and as far as always."""
        self.open()
        for dx, done in (KNOB_ENOUGH - 1, []), (KNOB_ENOUGH, ["poweroff"]):
            _, where = self.s._press("power", "knob")
            self.s.send("long", *where)
            for phase, x in ("begin", 50), ("move", 50 + dx), ("end", 50 + dx):
                self.s.send("drag", *where, ("phase", phase), ("dx", float(x)), ("dy", 0.0), ("held", 1))
            self.s.send("up", *where, ("long", 0))
            self.s.wait(lambda: self.lines("systemctl"), text="it is done") if done else self.s.pump(0.5)
            self.assertEqual((self.s.shown("power"), self.lines("systemctl")), (not done, done))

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
        self.s.send("drag", *where, ("phase", "end"), ("dx", -60.0), ("dy", 0.0), ("held", 0))  # changed their mind
        self.s.send("up", *where, ("by", "eyes"), ("long", 0))
        self.s.pump(0.2)
        self.assertEqual(self.lines("systemctl"), [])

    def test_refused(self):
        for n, text in enumerate(("Call to PowerOff failed: Interactive authentication required.\n", "Something else.\n", ""), 1):
            self.write("refuse", text)
            self.open()
            self.s.drag("power", "knob", [(130, 0)])
            self.s.wait(lambda: self.lines("systemctl") == ["poweroff"] * n, text="it is asked for once more")
            self.s.wait_shown("toast")
            self.s.wait(lambda: (text.strip() or "failed") in self.s.output(), text="the reason is in the log")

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

    def test_makes_room(self):
        """The panel does not stand in front of what the user asks for: it goes, and what was open behind it stays (3.7)"""
        self.open()
        self.s.action("control")
        self.s.wait_shown("control")
        self.assertFalse(self.s.shown("power"))
        self.open()  # by the power key, in front of the control centre
        self.assertTrue(self.s.shown("control"))
        self.s.action("control")
        self.s.wait_hidden("power")
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("control"))
        self.s.action("control")
        self.s.wait_hidden("control")
        self.s.wait(lambda: "power" not in self.s.panels, text="it is dropped")
        self.assertEqual(self.lines("systemctl"), [])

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
        self.s.cmd("launch " + "x" * 150)  # there is none of that name
        t = self.s.wait_shown("toast")
        self.assertEqual(t.w, 320, "it is not wider")
        self.assertTrue(46 < t.h <= 80, "but has two lines: %s" % t.h)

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
        self.louder()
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
        self.louder()
        self.s.wait_shown("toast")
        self.assertNotIn("volume", self.s.panels)
        self.assertEqual(self.lines("wpctl"), [])


class Placed(Case):
    """What psl-spaced shows by itself: psl-shell only draws it."""

    def test_drop(self):
        """At the corner of a window: a drop for the lower right one, with the tip at the corner. The other corners get the same one,
        turned, so there is nothing in it that is only right for this one. Held it is a little smaller, and see-through."""
        self.s.wait(lambda: "corner" in self.s.panels and self.s.panels["corner"].commits, text="the drop")
        self.settled("corner")
        self.assertEqual(self.color("corner", 20, 20), (0xF1, 0xF3, 0xF2, 255))
        x0, y0, x1, y1 = self.extent("corner")
        self.assertTrue(2 <= x0 == y0 <= 4 and 33 <= x1 == y1 <= 34, (x0, y0, x1, y1))
        for x, y in (30, 20), (20, 30), (27, 27), (6, 6):
            self.assertEqual(self.color("corner", x, y)[3], 255, (x, y))
        for x, y in (30, 30), (30, 10), (10, 30), (4, 16), (16, 4), (1, 1):  # beside the round end, beside the tip
            self.assertEqual(self.color("corner", x, y)[3], 0, (x, y))
        for x in range(40):
            for y in range(x):
                self.assertAlike(self.color("corner", x, y), self.color("corner", y, x), (x, y))
        dark = self.color("corner", 32, 20)
        self.assertTrue(max(dark[:3]) < 200 and dark[3] > 60, ("its edge", dark))
        self.s.send("down", ("id", "corner"), ("region", "dot"), ("x", 0.0), ("y", 0.0), ("by", "eyes"))
        self.settled("corner")
        self.assertAlmostEqual(self.color("corner", 20, 20)[3], 0.6 * 255, delta=2)
        held = self.extent("corner")
        self.assertAlmostEqual(held[2] - 20, (x1 - 20) / 1.1, delta=1)
        self.assertAlmostEqual(20 - held[0], (20 - x0) / 1.1, delta=1)

    def test_dots_and_palm(self):
        for id, w, h, regions in ("corner", 40, 40, ["dot"]), ("cursor", 16, 16, []), ("palm", 96, 72, ["home"]):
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
