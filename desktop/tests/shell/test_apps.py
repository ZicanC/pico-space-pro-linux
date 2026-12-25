# SPDX-License-Identifier: BSL-1.0
"""psl-shell: applications, windows, the library and the dock. fakespaced.py stands in for psl-spaced, a small script
for psl-desktopctl, a thread for sway; the .desktop files, launcher.conf and icons are made up.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_apps.py [-v] [name of a test]

Contract: desktop/docs/05-shell.md 3.4, 7, 9.1, 9.2 and 10.
"""
import json, math, operator, os, random, re, select, shutil, signal, socket, struct, subprocess, sys, tempfile, threading, time, unittest, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import EXCLUSIVE, MODAL, Patience, Shell

EXE = os.environ.get("PSL_SHELL") or shutil.which("psl-shell") or "/usr/lib/psl-desktop/psl-shell"

# Writes down what it was called with, in one piece, since several may run at a time, and in which language; ends when
# the test says so, with the status the test gives.
DESKTOPCTL = """#!/bin/sh
d=$(dirname "$0")
echo "$1 $2 LANG=$LANG LANGUAGE=$LANGUAGE LC_MESSAGES=$LC_MESSAGES LC_ALL=$LC_ALL" >> "$d/languages"
line=$(printf '%s\\037' "$@")
printf '%s\\n' "$line" >> "$d/calls"
while [ -d "$d" ] && [ ! -f "$d/end-$1-$2" ]; do sleep 0.02; done
end=$(cat "$d/end-$1-$2"); rm "$d/end-$1-$2"
exit "$end"
"""
# Prints its arguments: for the command lines.
ARGS = """#!/bin/sh
for a; do printf '%s\\0' "$a"; done
"""


def png(path, rgb, size=48):
    row = b"\0" + bytes(rgb) * size
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    write(path, b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) +
          chunk(b"IDAT", zlib.compress(row * size)) + chunk(b"IEND", b""))


def svg(path, rgb):
    write(path, '<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"><rect width="48" height="48" fill="#%02x%02x%02x"/></svg>' % rgb)


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(text if isinstance(text, bytes) else text.encode())
    os.chmod(path, mode)


def desktop(name, exec="args", **more):
    lines = ["[Desktop Entry]", "Type=Application", "Name=" + name, "Exec=" + exec]
    return "\n".join(lines + ["%s=%s" % (k.replace("__", "[") + "]" if "__" in k else k, v) for k, v in more.items()]) + "\n"


def font(path, text):
    """A TrueType font in which every character of text is the same box."""
    u = lambda *v: struct.pack(">%dH" % len(v), *v)
    glyph = struct.pack(">hhhhh", 1, 0, 0, 800, 800) + u(3, 0) + bytes([1] * 4) + struct.pack(">8h", 0, 800, 0, -800, 0, 0, 800, 0)
    codes = sorted(set(ord(c) for c in text)) + [0xFFFF]
    n = len(codes)
    k = 1 << (n.bit_length() - 1)
    cmap = u(4, 16 + 8 * n, 0, 2 * n, 2 * k, k.bit_length() - 1, 2 * (n - k)) + u(*codes) + u(0) + u(*codes)
    cmap += u(*[(1 - c) % 65536 for c in codes[:-1]] + [1]) + u(*[0] * n)
    family = "Made up".encode("utf-16-be")
    tables = {
        b"cmap": u(0, 1, 3, 1, 0, 12) + cmap,
        b"glyf": glyph * 2,
        b"head": u(1, 0, 1, 0) + struct.pack(">II", 0, 0x5F0F3CF5) + u(3, 1000) + bytes(16) + u(0, 0, 800, 800, 0, 8, 2, 0, 0),
        b"hhea": u(1, 0, 900, 65336, 0, 1000, 0, 0, 800, 1, 0, 0, 0, 0, 0, 0, 0, 1),
        b"hmtx": u(1000, 0, 0),
        b"loca": u(0, len(glyph) // 2, len(glyph)),
        b"maxp": u(1, 0, 2, 4, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0),
        b"name": u(0, 2, 30) + b"".join(u(3, 1, 0x409, i, len(t), at) for i, t, at in
                                        ((1, family, 0), (2, "Regular".encode("utf-16-be"), len(family)))) + family + "Regular".encode("utf-16-be"),
        b"post": u(3, 0) + bytes(28),
    }
    head, body = u(0, 1, 0, 0)[:0] + u(1, 0, len(tables), 128, 3, 16 * len(tables) - 128), b""
    for tag in sorted(tables):
        data = tables[tag]
        head += tag + struct.pack(">III", 0, 12 + 16 * len(tables) + len(body), len(data))
        body += data + bytes(-len(data) % 4)
    write(path, head + body)


class FakeSway(threading.Thread):
    """As much of sway as psl-shell uses: outputs, workspaces and windows, its IPC socket, the commands. stubborn:
    windows that do not close when they are asked to; menus: those with a menu open, which do not listen before it has gone, and
    it goes with the keyboard. A window "openxr" on workspace 1 is the picture for the headset.

    A dialog floats. It has the size that its program wants ("own"), one that it does not get smaller than ("least"), the one it
    has been asked for ("asked"), the one its program draws ("drawn"), and the one it has for sway ("size")."""
    SIZE = (1280, 720)  # of a display that has not been given another one

    def __init__(self, path):
        super().__init__(daemon=True)
        self.path, self.lock = path, threading.RLock()
        self.desks = {"1": "HEADLESS-1"}  # workspace -> output
        self.views = {}  # output -> the workspace in view, when it is not the only one
        self.in_front = None  # the window in full screen on the headset's screen
        self.modes = {}  # output -> what it was set to
        self.limit = (math.inf, math.inf)  # floating_maximum_size
        self.asleep = set()  # dialogs that do not answer for the moment
        self.moods = {}  # dialog -> sizes that it takes one after the other, whatever it is asked for
        self.stubborn, self.menus = set(), set()
        self.cons, self.used = {}, []  # used: the ones that had the keyboard, the last one first
        self.commands, self.problems = [], []
        self.mode, self.bound = "psl-shell", {}  # the binding mode; (mode, flags and key) -> what was bound to it while sway runs
        self.next, self.rubbish, self.stopped = 100, None, False
        self.resting = False  # the keyboard is on a workspace without a window
        self.slow = 0.0  # s from making an answer about the tree to sending it
        self.just_before = None  # called once, before the next one that wants to be told of changes is told of them
        self.clients, self.server = {}, None  # socket -> [bytes read so far, is subscribed, trees it has got]
        self.listen()
        self.start()

    def listen(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path)
        s.listen(8)
        self.server = s

    def down(self):
        """It has crashed: every window is gone with it, and what it has been told."""
        with self.lock:
            for s in [self.server] + list(self.clients):
                s.close()
            os.unlink(self.path)
            self.clients, self.server = {}, None
            self.desks, self.cons, self.used = {"1": "HEADLESS-1"}, {}, []
            self.limit, self.bound = (math.inf, math.inf), {}

    def up(self):
        with self.lock:
            self.listen()

    def stop(self):
        self.stopped = True
        self.join()
        for s in [self.server] + list(self.clients):
            if s:
                s.close()

    def run(self):
        while not self.stopped:
            with self.lock:
                socks = [s for s in [self.server] + list(self.clients) if s]
            try:
                ready, _, _ = select.select(socks, [], [], 0.02)
            except (OSError, ValueError):
                continue  # closed in the meantime
            with self.lock:
                for s in ready:
                    try:
                        self.handle(s)
                    except OSError:
                        self.forget(s)

    def handle(self, s):
        if s is self.server:
            self.clients[s.accept()[0]] = [b"", False, 0]
            return
        c = self.clients.get(s)
        data = s.recv(65536) if c else b""
        if not data:
            self.forget(s)
            return
        c[0] += data
        while len(c[0]) >= 14:
            n, kind = struct.unpack("=II", c[0][6:14])
            if len(c[0]) < 14 + n:
                return
            text, c[0] = c[0][14:14 + n].decode(), c[0][14 + n:]
            if kind == 0:
                self.commands.append(text)
                self.say(s, 0, self.command(text))
            elif kind == 2:
                call, self.just_before = self.just_before, None
                if call:
                    call()
                c[1] = True
                self.say(s, 2, {"success": True})
            elif kind == 4:
                tree = self.tree()
                time.sleep(self.slow)
                self.say(s, 4, tree)
                c[2] += 1

    def forget(self, s):
        self.clients.pop(s, None)
        s.close()

    def say(self, s, kind, what):
        text = what if isinstance(what, bytes) else json.dumps(what).encode()
        s.sendall(b"i3-ipc" + struct.pack("=II", len(text), kind) + text)

    def event(self, change, con=None, kind=3, **more):
        what = {"change": change, **more}
        if con:
            what["container"] = self.node(con)
        for s in [s for s, c in self.clients.items() if c[1]]:
            try:
                self.say(s, 0x80000000 + kind, what)
            except OSError:
                pass  # psl-shell has gone

    def command(self, text):
        answers = [self.command1(one) for one in text.split("; ")]
        return [{"success": True} if a is True else {"success": False, "error": a or "No matching node."} for a in answers]

    def command1(self, text):
        """True, or what is wrong; False: there is no such window"""
        m = re.fullmatch(r"mode (psl-shell|psl-shut)", text)
        if m:
            self.mode = m.group(1)
            self.event(self.mode, kind=2)
            return True
        m = re.fullmatch(r"bindsym --no-repeat (--inhibited \w+) (exec .+)", text)
        if m:
            self.bound[self.mode, m.group(1)] = m.group(2)
            return True
        m = re.fullmatch(r"unbindsym (--inhibited (\w+))", text)
        if m:
            there = self.bound.pop((self.mode, m.group(1)), None)
            return bool(there) or "Could not find binding `%s` for the given flags" % m.group(2)
        m = re.fullmatch(r'\[app_id="\^openxr\$"\] (focus|fullscreen enable)', text)
        if m:
            picture = [c for c in self.cons.values() if c["app_id"] == "openxr"]
            for c in picture:
                if m.group(1) == "focus":
                    self.views["HEADLESS-1"] = "1"
                else:
                    self.in_front = c["id"]
            return bool(picture)
        m = re.fullmatch(r"\[con_id=(\d+)\] (kill|focus|move container to workspace (desk-[A-Za-z0-9_-]+))", text)
        if m:
            con = self.cons.get(int(m.group(1)))
            if con and m.group(2) == "kill" and con["id"] not in self.stubborn | self.menus:
                self.close(con["id"])
            elif con and m.group(2) == "focus":
                self.touch(con["id"])
            elif con and m.group(3):
                self.move(con["id"], m.group(3))
            return bool(con)
        m = re.fullmatch(r"\[con_id=(\d+)\] floating disable", text)
        if m:
            con = self.cons.get(int(m.group(1)))
            if con:
                con["dialog"] = False
                self.event("floating", con)
            return bool(con)
        if text == 'workspace "1"':
            self.resting = True
            self.menus.clear()
            return True
        m = re.fullmatch(r"floating_maximum_size (-1|\d+) x (-1|\d+)", text)
        if m:
            self.limit = tuple(math.inf if n == "-1" else int(n) for n in m.groups())
            return True
        m = re.fullmatch(r"\[con_id=(\d+)\] (resize set|move position) (\d+) px (\d+) px", text)
        if m:
            con, two = self.cons.get(int(m.group(1))), (int(m.group(3)), int(m.group(4)))
            if con and not con["dialog"]:
                self.problems.append(text)
            elif con and m.group(2) == "resize set":
                asked = tuple(map(min, two, self.limit))
                con["at"] = tuple(a + (old - new) // 2 for a, old, new in zip(con["at"], con["size"], asked))
                con["size"] = con["asked"] = asked
                self.answer(con["id"])
            elif con:
                con["at"] = two
            return bool(con)
        m = re.fullmatch(r"output ([A-Za-z0-9_-]+) mode (\d+)x(\d+)", text)
        if not m:
            self.problems.append(text)
            return False
        self.modes[m.group(1)] = (int(m.group(2)), int(m.group(3)))
        return True

    # ---- what a test does

    def desk(self, id):
        """psl-desktopctl has made a place for the window."""
        with self.lock:
            self.next += 1
            self.desks["desk-" + id] = "HEADLESS-%d" % self.next
            self.event("init", kind=0)
            return "HEADLESS-%d" % self.next

    def undesk(self, id):
        with self.lock:
            self.desks.pop("desk-" + id, None)
            self.event("empty", kind=0)

    def add(self, desk, app_id, title="", pid=None, dialog=False, size=(640, 480), least=(1, 1), asleep=False):
        """A window appears. No process has such a number as pid: whatever goes wrong, nothing is killed."""
        with self.lock:
            self.next += 1
            con = {"id": self.next, "pid": pid or 2 ** 22 + self.next, "app_id": app_id, "name": title, "workspace": desk, "full": 0,
                   "dialog": dialog, "at": (0, 0), "own": size, "size": size, "drawn": size, "least": least, "asked": size}
            self.cons[self.next] = con
            if asleep:
                self.asleep.add(self.next)
            if dialog:
                con["asked"] = tuple(map(min, size, self.limit))
                con["at"] = self.middle(desk, con["asked"])
                self.answer(self.next)
            self.used.append(self.next)
            self.event("new", con)
            return self.next

    def middle(self, desk, size):
        return tuple((a - b) // 2 for a, b in zip(self.modes.get(self.desks.get(desk), self.SIZE), size))

    def answer(self, id):
        """The program draws its dialog as it was asked to, but not smaller than it can. sway takes that over when it is not the
        size it was drawn in before. If it is, sway leaves it at what it has asked for, and cuts off the rest."""
        c = self.cons[id]
        if id in self.asleep:
            return
        mood = self.moods.get(id)
        self.draw(id, mood.pop(0) if mood else tuple(map(max, c["asked"], c["least"])))

    def draw(self, id, size):
        """The program draws it in another size. sway tells nobody."""
        with self.lock:
            c = self.cons[id]
            if size != c["drawn"]:
                c["drawn"] = c["size"] = size

    def wake(self, id):
        with self.lock:
            self.asleep.discard(id)
            self.answer(id)

    def place(self, id):
        """Where a dialog is in its window, and how large. Nothing of it may be cut off by sway, only by the window."""
        with self.lock:
            c = self.cons[id]
            return (*c["at"], *c["size"], *(["cut off"] if any(map(operator.gt, c["drawn"], c["size"])) else []))

    def reload(self):
        """sway reads its configuration again."""
        with self.lock:
            self.limit = (math.inf, math.inf)
            self.bound = {}
            self.event("reload", kind=0)

    def picture(self):
        """Monado's window, which every other one on its screen would cover."""
        self.in_front = self.add("1", "openxr", "Monado")
        return self.in_front

    def full_screen(self, id):
        """The window asks for full screen on the first screen, as programs do that name one."""
        with self.lock:
            self.cons[id]["workspace"], self.in_front = "1", id
            self.event("fullscreen_mode", self.cons[id])

    def unplug(self, id):
        """The display of this window goes, though there is a window on it: sway moves the workspace to the first screen."""
        with self.lock:
            self.desks["desk-" + id] = "HEADLESS-1"
            self.views["HEADLESS-1"] = "desk-" + id
            self.event("move", kind=0)

    def close(self, id):
        with self.lock:
            con = self.cons.pop(id)
            self.used.remove(id)
            self.event("close", con)

    def move(self, id, desk):
        with self.lock:
            self.cons[id]["workspace"] = desk
            self.event("move", self.cons[id])

    def touch(self, id):
        with self.lock:
            there = self.cons[self.used[0]]["workspace"] if not self.resting else None
            self.used.remove(id)
            self.used.insert(0, id)
            self.menus &= {id}
            self.resting = False
            if self.cons[id]["workspace"] != there:
                self.event("focus", kind=0, current={"type": "workspace", "name": self.cons[id]["workspace"]})
            self.event("focus", self.cons[id])

    def title(self, id, text):
        with self.lock:
            self.cons[id]["name"] = text
            self.event("title", self.cons[id])

    def of(self, id):
        """The windows in the place of this window."""
        with self.lock:
            return [c["id"] for c in self.cons.values() if c["workspace"] == "desk-" + id]

    def rect(self, output, at=(0, 0), size=None):
        """Every display has a place of its own, thousands of pixels above the next one (10.3)."""
        w, h = size or self.modes.get(output, self.SIZE)
        return {"x": at[0], "y": 8192 * int(output.rsplit("-", 1)[1]) + at[1], "width": w, "height": h}

    def node(self, c):
        return {"id": c["id"], "type": "floating_con" if c["dialog"] else "con", "pid": c["pid"], "app_id": c["app_id"], "name": c["name"],
                "rect": self.rect(self.desks.get(c["workspace"], "HEADLESS-1"), c["at"], c["size"]), "fullscreen_mode": c["full"],
                "geometry": {"x": 0, "y": 0, "width": c["own"][0], "height": c["own"][1]},
                "focused": self.used[:1] == [c["id"]] and not self.resting, "nodes": [], "floating_nodes": [], "focus": []}

    def tree(self):
        if self.rubbish is not None:
            return self.rubbish
        root, outputs = {"id": 1, "type": "root", "name": "root", "rect": {"x": 0, "y": 0}, "nodes": []}, {}
        for i, (desk, output) in enumerate(self.desks.items()):
            cons = [c for c in self.cons.values() if c["workspace"] == desk]
            if output not in outputs:
                outputs[output] = {"id": 2000 + i, "type": "output", "name": output, "rect": self.rect(output),
                                   "current_workspace": self.views.get(output, desk), "nodes": []}
                root["nodes"].append(outputs[output])
            outputs[output]["nodes"].append({
                "id": 3000 + i, "type": "workspace", "name": desk, "focused": False, "rect": self.rect(output),
                "nodes": [self.node(c) for c in cons if not c["dialog"]],
                "floating_nodes": [self.node(c) for c in cons if c["dialog"]],
                "focus": [k for k in self.used if self.cons[k]["workspace"] == desk]})
        return root


class Recorder(Shell):
    """Also keeps how much of a panel was drawn each time. Not the clock: it changes whatever a test does."""

    def __init__(self, *args, **more):
        self.drawn = []  # (panel, dp x dp)
        self.went = {}   # window -> when it was gone
        super().__init__(*args, **more)

    def gone(self, id):
        self.went[id] = time.monotonic()
        super().gone(id)

    def _on_win(self, m, pairs, fds):
        # The message may have crossed with the one that the window is gone.
        if m["id"] in self.windows or time.monotonic() - self.went.get(m["id"], 0) > 3:
            super()._on_win(m, pairs, fds)

    def _on_commit(self, m, pairs, fds):
        p = self.panels[m["id"]]
        x, y, w, h = (float(m[k]) / p.scale for k in "xywh")
        c = p.regions.get("status")
        if not (c and c.x - 9 <= x and c.y - 9 <= y and x + w <= c.x + c.w + 9 and y + h <= c.y + c.h + 9):
            self.drawn.append((p.id, w * h))
        super()._on_commit(m, pairs, fds)


class Case(unittest.TestCase):
    maxDiff = None
    launcher = ""
    conf = ""       # /etc/psl/desktop/shell.conf
    windows = {}    # that are there already
    sway = None
    wait_library = True

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="test-apps-")
        self.own, self.system = os.path.join(self.dir, "own"), os.path.join(self.dir, "system")
        self.config = os.path.join(self.dir, "config", "psl-desktop")
        self.runtime = os.path.join(self.dir, "run")
        self.bin = os.path.join(self.dir, "bin")
        for d in self.own + "/applications", self.system + "/applications", self.config, self.runtime:
            os.makedirs(d)
        for name, text in ("psl-desktopctl", DESKTOPCTL), ("args", ARGS), ("foot", ARGS):
            write(os.path.join(self.bin, name), text, 0o755)
        write(self.dir + "/shell.conf", self.conf)
        write(self.dir + "/launcher.conf", self.launcher)
        self.env = {
            "PATH": self.bin + ":" + os.environ["PATH"],
            "HOME": self.dir,
            "XDG_RUNTIME_DIR": self.runtime,
            "XDG_CONFIG_HOME": self.dir + "/config",
            "XDG_DATA_HOME": self.own,
            "XDG_DATA_DIRS": self.system + ":" + self.dir + "/nothing",
            "PSL_SHELL_CONF": self.dir + "/shell.conf",
            "PSL_DESKTOP_LAUNCHER_SYSTEM": self.dir + "/launcher.conf",
            "PSL_SHELL_SYSROOT": self.dir,
            "PSL_DESKTOP_LIB": self.dir + "/nothing",  # whatever is installed on this machine
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
            "LC_ALL": "C.UTF-8",
        }
        self.prepare()
        self.s = Recorder(EXE, env=self.env, start=False)
        self.s.windows.update({k: dict(v) for k, v in self.windows.items()})
        self.s.start()
        self.s.wait_shown("dock")
        if self.wait_library and not self.windows:
            self.s.wait_shown("library")

    def prepare(self):
        pass

    def tearDown(self):
        rc, err = self.s.stop()
        shutil.rmtree(self.dir)
        self.assertEqual(rc, 0, err)
        for word in "Sanitizer", "runtime error", "critical", "CRITICAL":
            self.assertNotIn(word, err)

    def app(self, id, text, own=False):
        write("%s/applications/%s.desktop" % (self.own if own else self.system, id), text)

    def restart(self):
        """psl-shell dies and is started again."""
        self.s.proc.kill()
        self.s.proc.wait()
        self.s.sock.close()
        self.s.errors.close()
        self.s.panels = {}
        self.s.start()
        self.s.wait_shown("dock")

    # ---- what can be seen

    def page(self, prefix="app:"):
        """The applications in view, row by row."""
        r = self.s.wait_shown("library").regions.values()
        return [x.name[len(prefix):] for x in sorted(r, key=lambda r: (r.y, r.x)) if x.name.startswith(prefix)]

    def wait_equal(self, get, want, timeout=10):
        patience = Patience(timeout)
        while get() != want and not patience.over():
            self.s.pump(0.02)
        self.assertEqual(get(), want)

    def wait_last(self, verb, want):
        """The last message of this kind, which may still be on its way."""
        self.wait_equal(lambda: self.s.sent(verb)[-1:], [want])

    def wait_page(self, want, prefix="app:"):
        self.wait_equal(lambda: self.page(prefix), want)

    def in_dock(self):
        r = [x for x in self.s.panels["dock"].regions.values() if x.name.startswith("app:")]
        return [x.name[4:] for x in sorted(r, key=lambda r: r.x)]

    def wait_dock(self, want):
        self.wait_equal(self.in_dock, want)

    def color(self, id, region, dx=0, dy=0):
        """Red, green, blue in the middle of a region, or so many dp beside it."""
        r = self.s.panels[id].regions[region]
        w, _, px = self.s.pixels(id)
        at = (int(r.mid[1] + dy) * w + int(r.mid[0] + dx)) * 4
        return px[at + 2], px[at + 1], px[at]

    def rest(self, seconds, id=None, timeout=10):
        """Waits until nothing has been drawn for so long, on this panel or at all. Only the time counts in which
        psl-shell waits for something to happen: when the machine is busy it may just not have come to it."""
        def waits():
            with open("/proc/%d/stat" % self.s.proc.pid) as f:
                return f.read().rsplit(")", 1)[1].split()[0] == "S"
        patience, quiet, last = Patience(timeout), 0.0, 0
        while quiet < seconds:
            self.assertFalse(patience.over(), "it goes on: %s" % self.s.drawn[-8:])
            self.s.pump(0.02)
            n = len([p for p, _ in self.s.drawn if id in (None, p)])
            quiet = 0.0 if n != last else quiet + 0.02 if waits() else quiet
            last = n

    def picture(self, id):
        """A panel after it has come to rest, without the clock."""
        self.rest(0.3, id)
        w, h, px = self.s.pixels(id)
        px, c = bytearray(px), self.s.panels[id].regions.get("status")
        for y in range(int(c.y), int(c.y + c.h)) if c else ():
            at = (y * w + int(c.x)) * 4
            px[at:at + int(c.w) * 4] = bytes(int(c.w) * 4)
        return w, h, bytes(px)

    def settings(self):
        """The settings file: it is written a moment after a change."""
        try:
            with open(self.config + "/shell.conf") as f:
                return dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line and line[0] != "#")
        except FileNotFoundError:
            return {}

    def wait_setting(self, key, want):
        self.wait_equal(lambda: self.settings().get(key), want)

    # ---- psl-desktopctl

    def calls(self, what=None):
        try:
            with open(self.bin + "/calls") as f:
                all = [line.split("\x1f")[:-1] for line in f if line.endswith("\n")]
        except FileNotFoundError:
            all = []
        return [c for c in all if what in (None, c[0])]

    def wait_call(self, what, n=1, timeout=10):
        """The n-th call of psl-desktopctl <what>."""
        self.s.wait(lambda: len(self.calls(what)) >= n, timeout, "psl-desktopctl %s; calls: %s" % (what, self.calls()))
        self.assertEqual(len(self.calls(what)), n)
        return self.calls(what)[n - 1]

    def end(self, call, status=0):
        """This call of psl-desktopctl ends. Written under another name first: it must not be read half."""
        path = "%s/end-%s-%s" % (self.bin, call[0], call[1])
        write(path + ".new", "%d\n" % status)
        os.rename(path + ".new", path)

    def comes_up(self, call, title="", **more):
        """The window psl-desktopctl open waits for appears. Returns sway's number for it."""
        id, (w, h), con, output = call[1], call[2].split("x"), None, "HEADLESS-9"
        if self.sway:
            with self.sway.lock:  # nobody is told in between that nothing stands there
                output = self.sway.desks.get("desk-" + id) or self.sway.desk(id)
                con = self.sway.add("desk-" + id, more.pop("app_id", "psl-" + id), title, **more)
        self.shown_window(id, output, int(w), int(h))
        self.end(call)
        return con

    def shown_window(self, id, output, w=1280, h=720):
        for o in list(self.s.windows):
            if self.s.windows[o]["focus"]:
                self.s.window(o, focus=0)
        self.s.window(id, output=output, w=w, h=h)
        for p in "library", "tasks", "control", "notes":
            if self.s.shown(p):
                self.s.hide(p, "window")

    def open(self, app, panel="library", n=None, **more):
        """Opens an application by its icon. Returns its window id, or that and sway's number for it."""
        n = n or len(self.calls("open")) + 1
        self.s.click(panel, "app:" + app)
        call = self.wait_call("open", n)
        con = self.comes_up(call, **more)
        return (call[1], con) if self.sway else call[1]

    def words(self, command):
        """The words sh -c makes of a command, without the first one."""
        out = subprocess.run(["sh", "-c", "exec " + command], stdout=subprocess.PIPE, env=dict(os.environ, **self.env), check=True).stdout
        return out.decode().split("\0")[:-1]


class List(Case):
    launcher = """# name|size|width|command
terminal|1024x768|0.6|foot --app-id %APPID%
broken|800x600
top|800x600|0.5|foot --app-id %APPID% -e top
Files|900x700|0.5|files --other
Files|901x701|0.5|files --again
"""
    conf = "first=zebra,top\nhide=never,terminal\ndock=apple,gone,never,top\n"

    def prepare(self):
        self.app("apple", desktop("apple"))
        self.app("Banana", desktop("Banana", NotShowIn="GNOME;"))
        self.app("cherry", desktop("cherry"))
        self.app("zebra", desktop("Zebra"))
        self.app("Files", desktop("Files", "files %U"))
        self.app("never", desktop("Never"))
        self.app("not1", desktop("Not 1", NoDisplay="true"))
        self.app("not2", desktop("Not 2", Hidden="true"))
        self.app("not3", desktop("Not 3", OnlyShowIn="XFCE;"))
        self.app("not4", desktop("Not 4", TryExec="/nonexistent/program"))
        self.app("not5", desktop("Not 5").replace("Application", "Link"))
        self.app("not6", "[Desktop Entry]\nType=Application\nName=Not 6\n")
        self.app("not7", desktop("Not 7", 'args "open'))
        self.app("not,8", desktop("Not 8"))
        self.app("not9", b"\xff\xfe\0\1[[[\n=\n\n====".decode("latin-1") * 100)
        self.app("not\n10", desktop("Not 10"))
        self.app("not\udcff11", desktop("Not 11"))  # a byte that is not UTF-8
        self.app("yes1", desktop("Yes 1", TryExec="args", NoDisplay="false"))
        self.app("yes2", desktop("Yes 2") + "[Desktop Action new]\nName=Another\nExec=other\nNoDisplay=true\n")
        self.app("kde/okular", desktop("Okular"))
        # The user's own files come first, also to take something away.
        self.app("cherry", desktop("My cherry"), own=True)
        self.app("gone", desktop("Gone"))
        self.app("gone", "[Desktop Entry]\nHidden=true\n", own=True)

    def test_list(self):
        self.assertEqual(self.page(), ["zebra", "top", "apple", "Banana", "Files", "cherry", "kde-okular", "yes1", "yes2"])
        self.wait_dock(["apple", "top"])
        # A hidden application can still be started by its name, and the first line of a name counts in launcher.conf.
        for n, (app, size, command) in enumerate((("Files", "900x700", "files --other"), ("terminal", "1024x768", "foot --app-id %APPID%"))):
            self.s.cmd("launch " + app)
            self.assertEqual(self.wait_call("open", n + 1), ["open", app, size, "--", command])

    def test_changes(self):
        """The list follows the files: a new one, one that goes, a directory that is new, the user's own launcher.conf."""
        self.app("almond", desktop("Almond"))
        self.wait_page(["zebra", "top", "Almond".lower(), "apple", "Banana", "Files", "cherry", "kde-okular", "yes1", "yes2"])
        os.unlink(self.system + "/applications/yes1.desktop")
        shutil.rmtree(self.own + "/applications")
        self.wait_page(["zebra", "top", "almond", "apple", "Banana", "cherry", "Files", "gone", "kde-okular", "yes2"])
        self.app("yes3", desktop("Yes 3"), own=True)
        write(self.config + "/launcher.conf", "calendar|640x480|0.5|cal -y\n")
        self.wait_page(["zebra", "almond", "apple", "Banana", "calendar", "cherry", "Files", "gone", "kde-okular", "yes2", "yes3"])
        write(self.dir + "/nothing/applications/late.desktop", desktop("Late"))
        self.s.wait(lambda: "late" in self.page(), text="an application in a directory that did not exist")

    def test_many_changes(self):
        """A big installation: the list is not read again for every file."""
        before = len(self.s.drawn)
        for i in range(150):
            self.app("many%03d" % i, desktop("Many %03d" % i))
            self.s.pump(0.01)
        self.s.wait(lambda: "many000" in self.page())
        self.s.pump(1.5)
        self.assertLess(len(self.s.drawn) - before, 12)


class Commands(Case):
    def prepare(self):
        for id, command in {
            "a1": 'args one "two  words" three\\\\ four',
            "a2": 'args "a \\\\"quote\\\\" and \\\\$HOME and \\\\`date\\\\` and \\\\\\\\" "it\'s"',
            "a3": 'args %U %f --file=%u 100%% "%c" %k %i',
            "a4": 'args ; rm -rf / & | $HOME * ~ (x) <y> !',
            "a5": 'args "" "%F" x',
        }.items():
            self.app(id, desktop("It's " + id, command, Icon="pic"))
        self.app("b1", desktop("Tom's \"top\" $1", 'top -d "1 2"', Terminal="true"))
        self.app("b2", desktop("In a place", "args x", Path="/tmp/a b"))
        self.app("b3", desktop("Own id", "args --class %APPID%"))
        self.app("b4", desktop("b4", "args " + "x" * 600))

    def test_commands(self):
        self.assertNotIn("b4", self.page())
        want = {
            "a1": ["one", "two  words", "three four"],
            "a2": ['a "quote" and $HOME and `date` and \\', "it's"],
            "a3": ["--file=", "100%", "It's a3", self.system + "/applications/a3.desktop", "--icon", "pic"],
            "a4": [";", "rm", "-rf", "/", "&", "|", "$HOME", "*", "~", "(x)", "<y>", "!"],
            "a5": ["", "x"],
            "b1": ["--app-id", "%APPID%", "-T", "Tom's \"top\" $1", "-e", "top", "-d", "1 2"],
            "b3": ["--class", "%APPID%"],
        }
        for i, (id, words) in enumerate(want.items()):
            self.s.click("library", "app:" + id)
            call = self.wait_call("open", i + 1)
            self.assertEqual(call[:4], ["open", id, "1280x720", "--"])
            self.assertEqual(self.words(call[4]), words, call[4])
        self.s.click("library", "app:b2")
        self.assertEqual(self.wait_call("open", len(want) + 1)[4], "env -C '/tmp/a b' args x")


class Icons(Case):
    RED, GREEN, BLUE = (200, 30, 30), (30, 200, 30), (30, 30, 200)

    def prepare(self):
        icons, own = self.system + "/icons", self.own + "/icons"
        pixmaps = self.system + "/pixmaps"
        want = self.want = {}

        def one(id, color, icon=None):
            self.app(id, desktop(id, Icon=icon or id))
            want[id] = color
        one("vector", self.RED)
        svg(icons + "/hicolor/scalable/apps/vector.svg", self.RED)
        png(icons + "/hicolor/256x256/apps/vector.png", self.BLUE, 256)
        one("biggest", self.RED)
        for n, c in (48, self.BLUE), (128, self.RED), (64, self.GREEN):
            png(icons + "/hicolor/%dx%d/apps/biggest.png" % (n, n), c, n)
        one("theme", self.GREEN)
        svg(icons + "/Other/apps/64/theme.svg", self.GREEN)
        one("hicolor-first", self.RED)
        png(icons + "/hicolor/48x48/apps/hicolor-first.png", self.RED)
        svg(icons + "/Other/scalable/apps/hicolor-first.svg", self.BLUE)
        one("not-tiny", self.GREEN)
        png(icons + "/hicolor/16x16/apps/not-tiny.png", self.RED, 16)
        png(icons + "/Other/48x48/apps/not-tiny.png", self.GREEN)
        one("pixmap", self.BLUE)
        png(pixmaps + "/pixmap.png", self.BLUE)
        write(pixmaps + "/pixmap.xpm", "/* XPM */")
        one("absolute", self.GREEN, self.dir + "/somewhere/pic.png")
        png(self.dir + "/somewhere/pic.png", self.GREEN)
        one("ending", self.RED, "ending.png")
        png(own + "/hicolor/48x48/apps/ending.png", self.RED)
        self.letters = ["broken", "missing", "xpm", "sound"]
        for id in self.letters:
            self.app(id, desktop(id, Icon=id))
        write(icons + "/hicolor/scalable/apps/broken.svg", "<svg")
        write(pixmaps + "/xpm.xpm", "/* XPM */")
        write(icons + "/hicolor/48x48/apps/sound.png", b"\x89PNG\r\n\x1a\nnot really")

    def test_icons(self):
        self.picture("library")
        near = lambda a, b: max(abs(x - y) for x, y in zip(a, b)) < 12
        for id, color in self.want.items():
            got = self.color("library", "app:" + id, dy=-23)  # the middle of the icon in the cell
            self.assertTrue(near(got, color), "%s: %s" % (id, got))
        for id in self.letters:
            got = self.color("library", "app:" + id, dx=-32, dy=-23)
            self.assertFalse(any(near(got, c) for c in (self.RED, self.GREEN, self.BLUE)), "%s: %s" % (id, got))
        # An icon that comes later than its .desktop file, as package managers do it.
        png(self.system + "/icons/hicolor/48x48/apps/missing.png", self.RED)
        self.app("new", desktop("New"))
        self.s.wait(lambda: "app:new" in self.s.panels["library"].regions)
        self.picture("library")
        self.assertTrue(near(self.color("library", "app:missing", dy=-23), self.RED))
        # One that was read while it was being written, and one that a new version of the package brings under the same name.
        png(self.system + "/icons/hicolor/48x48/apps/sound.png", self.BLUE)
        svg(self.system + "/icons/hicolor/scalable/apps/vector.svg", self.GREEN)
        self.app("newer", desktop("Newer"))
        self.s.wait(lambda: "app:newer" in self.s.panels["library"].regions)
        self.picture("library")
        self.assertTrue(near(self.color("library", "app:sound", dy=-23), self.BLUE))
        self.assertTrue(near(self.color("library", "app:vector", dy=-23), self.GREEN))
        # The same without any other change: it looks once more by itself.
        svg(self.system + "/icons/hicolor/scalable/apps/vector.svg", self.BLUE)
        self.s.wait(lambda: near(self.color("library", "app:vector", dy=-23), self.BLUE), 15)


class Speaking(Case):
    """Applications with English and Chinese names in a session that speaks German."""
    launcher = "cal|640x480|0.5|cal\n"
    conf = "names_zh=d=丁,cal=日,nobody=人\n"
    UNCHANGED = "LANG=de_DE.UTF-8 LANGUAGE=de:fr LC_MESSAGES=de_DE.UTF-8 LC_ALL=C.UTF-8"
    CHINESE = "LANG=zh_CN.UTF-8 LANGUAGE=zh_CN LC_MESSAGES= LC_ALL="
    ENGLISH = "LANG=en_US.UTF-8 LANGUAGE=en LC_MESSAGES= LC_ALL="

    def prepare(self):
        self.app("a", desktop("A", Name__zh_CN="七"))
        self.app("b", desktop("B", Name__zh="三", Name__de="Z"))
        self.app("c", desktop("C", Name__zh_CN="一", Name__zh_TW="鶴"))
        self.app("d", desktop("D"))
        self.app("e", desktop("E", Name__zh_CN="八"))
        font(self.own + "/fonts/made-up.ttf", "中文主页设置关闭")
        self.env.update(LANG="de_DE.UTF-8", LANGUAGE="de:fr", LC_MESSAGES="de_DE.UTF-8")

    def needs_locales(self):
        there = subprocess.run(["locale", "-a"], stdout=subprocess.PIPE, check=True).stdout.decode().split()
        if not {"zh_CN.utf8", "en_US.utf8"} <= set(there):
            self.skipTest("this system has only the locales " + " ".join(there))

    def set_language(self, setting):
        self.s.cmd("set language " + setting)
        self.wait_setting("language", setting if setting != "auto" else None)

    def check_opens(self, app, n, want):
        """The n-th application that is opened gets these variables."""
        self.s.cmd("launch " + app)
        self.wait_call("open", n)
        with open(self.bin + "/languages") as f:
            self.assertEqual(f.read().splitlines()[n - 1], "open %s %s" % (app, want))


class Language(Speaking):
    """The order is that of the names in the language in use, for Chinese ones that of pinyin."""

    def test_language(self):
        self.needs_locales()
        self.wait_page(["a", "b", "c", "cal", "d", "e"])
        self.s.cmd("set language zh")
        self.wait_page(["e", "d", "a", "cal", "b", "c"])  # ba, ding, qi, ri, san, yi
        self.s.cmd("set language en")
        self.wait_page(["a", "b", "c", "cal", "d", "e"])

    def test_applications(self):
        """What the shell opens speaks its language; with "auto" that is left to the system."""
        self.needs_locales()
        for n, (app, setting, want) in enumerate((("a", "auto", self.UNCHANGED), ("b", "zh", self.CHINESE),
                                                  ("c", "en", self.ENGLISH), ("d", "auto", self.UNCHANGED)), 1):
            self.set_language(setting)
            self.check_opens(app, n, want)


class WithoutFont(Speaking):
    """Chinese is chosen, but no font has it: everything is in English, also what the shell opens."""

    def prepare(self):
        super().prepare()
        font(self.dir + "/fonts/latin.ttf", "".join(chr(c) for c in range(32, 127)))
        write(self.dir + "/fonts.conf", "<fontconfig><dir>%s/fonts</dir><cachedir>%s/fonts/cache</cachedir></fontconfig>\n" % (self.dir, self.dir))
        self.env["FONTCONFIG_FILE"] = self.dir + "/fonts.conf"

    def test_without_font(self):
        self.needs_locales()
        self.set_language("zh")
        self.assertEqual(self.page(), ["a", "b", "c", "cal", "d", "e"])
        self.check_opens("a", 1, self.ENGLISH)


class WithoutLocale(Speaking):
    """The C library does not know the languages: applications are left as they are."""

    def prepare(self):
        super().prepare()
        os.mkdir(self.dir + "/locale")
        os.symlink("/usr/lib/locale/C.utf8", self.dir + "/locale/C.utf8")
        self.env["LOCPATH"] = self.dir + "/locale"

    def test_without_locale(self):
        for n, (app, setting) in enumerate((("a", "zh"), ("b", "en")), 1):
            self.set_language(setting)
            self.check_opens(app, n, self.UNCHANGED)


class Open(Case):
    conf = "dock=one,two\n"

    def prepare(self):
        for id in "one", "two", "org.example.Long_Name-of-an-application", "org.example.Long_Name-of-an-applicatioN":
            self.app(id, desktop(id))

    def test_open(self):
        self.s.click("library", "app:one")
        call = self.wait_call("open")
        self.assertEqual(call, ["open", "one", "1280x720", "--", "args"])
        verbs = [(v, m.get("id"), m.get("from")) for v, m in self.s.log if v in ("expect", "win")]
        self.assertEqual(verbs, [("expect", "one", "library")])
        # A second click does nothing while it is starting, also in the dock.
        self.s.click("library", "app:one")
        self.s.click("dock", "app:one")
        self.s.pump(0.3)
        self.assertEqual(len(self.calls()), 1)
        self.assertTrue(self.s.shown("library"))
        self.comes_up(call)
        self.s.pump(0.3)
        # It is open: it is brought to the front, a new window is made from the menu.
        self.s.click("dock", "app:one")
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "one", "do": "raise", "from": "dock"}])
        self.menu("one", 1)
        self.assertEqual(self.wait_call("open", 2)[1], "one-2")
        self.comes_up(self.calls()[1])
        self.s.wait(lambda: self.s.sent("expect", id="one-2") == [{"id": "one-2", "from": "dock", "space": "1"}])
        # Of several the one that was used last.
        self.s.click("dock", "app:one")
        self.wait_last("win", {"id": "one-2", "do": "raise", "from": "dock"})
        self.s.window("one-2", focus=0)
        self.s.window("one", focus=1)
        self.s.click("dock", "app:one")
        self.wait_last("win", {"id": "one", "do": "raise", "from": "dock"})
        self.assertEqual(len(self.calls()), 2)

    def menu(self, app, line):
        self.s.hold("dock", "app:" + app)
        self.s.wait_shown("menu")
        self.s.click("menu", "item:%d" % line)
        self.s.wait_hidden("menu")

    def test_ids(self):
        """Window ids: nothing but A-Za-z0-9_-, at most 24 characters, no two the same."""
        names = [r for r in self.page() if r.startswith("org")]
        self.assertEqual(len(set(names)), 2)
        for n, name in enumerate(names):
            self.s.click("library", "app:" + name)
            self.wait_call("open", n + 1)
        ids = [c[1] for c in self.calls()]
        self.assertEqual(ids, ["org-example-Long_Name-of", "org-example-Long_Name-2"])
        for c in self.calls():
            self.comes_up(c)
        self.s.hide("library", "asked") if self.s.shown("library") else None
        # The two are told apart although their ids look alike.
        self.wait_dock(["one", "two"] + names)
        self.s.click("dock", "app:" + names[0])
        self.s.click("dock", "app:" + names[1])
        self.wait_equal(lambda: [m["id"] for m in self.s.sent("win")], ids)

    def test_failing(self):
        self.s.click("library", "app:one")
        self.end(self.wait_call("open"), 1)
        self.s.wait_shown("toast")
        # It can be tried again, with the same id.
        self.s.click("library", "app:one")
        self.assertEqual(self.wait_call("open", 2)[1], "one")
        self.s.wait_hidden("toast")
        self.comes_up(self.calls()[1])
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("toast"))
        os.unlink(self.bin + "/psl-desktopctl")
        self.s.click("dock", "app:two")
        self.s.wait_shown("toast")
        self.assertNotIn("app:two:", " ".join(self.s.panels["dock"].regions))

    def test_until_it_is_seen(self):
        """psl-desktopctl ends when the program has a window, psl-spaced shows it when there is something in it: until then the
        icon says that it is opening, and a second click does nothing."""
        self.s.click("library", "app:one")
        call = self.wait_call("open")
        self.end(call)
        self.s.pump(1.0)
        n = len(self.s.drawn)
        self.s.click("library", "app:one")
        self.s.click("dock", "app:one")
        self.s.look()
        self.s.pump(2.0)
        self.assertGreater(len([p for p, _ in self.s.drawn[n:] if p == "library"]), 2, "the dots go on")
        self.assertEqual(len(self.calls("open")), 1)
        self.assertEqual(self.s.sent("hide", id="library"), [], "psl-spaced closes it when the window is there")
        self.shown_window("one", "HEADLESS-9")
        self.s.pump(0.3)
        self.s.click("dock", "app:one")
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "one", "do": "raise", "from": "dock"}])
        # psl-spaced has lost it: not for ever.
        self.s.click("dock", "app:two")
        self.end(self.wait_call("open", 2))
        self.s.pump(14.0)
        self.s.click("dock", "app:two")
        self.s.pump(0.3)
        self.assertEqual(len(self.calls("open")), 2)
        self.s.pump(1.5)
        self.s.click("dock", "app:two")
        self.wait_call("open", 3)

    def test_only_one(self):
        """Status 3: the program has ended and there is no window. When it is open already, that window comes to the front."""
        self.open("one")
        self.menu("one", 1)
        self.end(self.wait_call("open", 2), 3)
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "one", "do": "raise", "from": "dock"}])
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("toast"))
        self.menu("one", 1)
        self.assertEqual(self.wait_call("open", 3)[1], "one-2", "the id is free again")
        self.end(self.calls()[2], 3)
        self.s.click("dock", "app:two")
        self.end(self.wait_call("open", 4), 3)
        self.s.wait_shown("toast")

    def test_launch(self):
        self.s.cmd("launch two")
        self.comes_up(self.wait_call("open"))
        self.wait_equal(lambda: self.s.sent("expect"), [{"id": "two", "space": "1"}])
        self.s.cmd("launch two")
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "two", "do": "raise"}])
        self.s.cmd("launch three")
        self.s.wait_shown("toast")

    def test_psl_spaced_starts_anew(self):
        """The one that comes after it has not heard which windows are on their way, so it is told again, before all panels (10.1)."""
        self.s.click("library", "app:one")
        self.comes_up(self.wait_call("open"))
        self.s.click("dock", "app:two")
        call = self.wait_call("open", 2)
        self.s.log.clear()
        self.s.again()
        self.s.wait_shown("dock")
        self.assertEqual(self.s.sent("expect"), [{"id": "two", "from": "dock", "space": "1"}])
        verbs = [v for v, _ in self.s.log]
        self.assertLess(verbs.index("expect"), verbs.index("panel"))
        self.comes_up(call)

    def test_opening_quickly(self):
        """Most windows are there within half a second. Before that nothing says that one is awaited, on neither panel (9.1)."""
        def icons():
            return [self.color(id, "app:one", 0, dy) for id, dy in (("library", -48), ("dock", -20))]
        self.s.look()
        self.s.pump(0.3)
        usual = icons()
        self.s.click("library", "app:one")
        begin = time.monotonic()
        self.s.look()
        self.s.pump(0.35)
        self.assertEqual(icons(), usual)
        for i in range(2):
            self.s.wait(lambda: icons()[i] != usual[i], 2, "the icon of an application that is opening")
        self.assertTrue(0.4 < time.monotonic() - begin < 1.5, time.monotonic() - begin)
        self.comes_up(self.wait_call("open"))
        self.s.cmd("open library")
        self.s.wait(lambda: icons() == usual, text="the usual icons")

    def test_opening_is_calm(self):
        """The dots on the icon: twice a second, and only this icon is drawn."""
        self.picture("library")
        self.s.click("library", "app:one")
        self.wait_call("open")
        self.s.look()
        self.s.pump(1.0)
        n, start = len(self.s.drawn), time.monotonic()

        def drawn(id):
            return [area for p, area in self.s.drawn[n:] if p == id]
        for id, most in ("library", 160 * 160), ("dock", 100 * 100):
            self.s.wait(lambda: len(drawn(id)) >= 5)
            self.assertLess(max(drawn(id)), most)
        self.assertGreater(time.monotonic() - start, 1.5)
        self.comes_up(self.calls()[0])
        self.rest(1.5)

    def test_too_many(self):
        for i in range(16):
            self.s.window("other-%d" % i, output="HEADLESS-%d" % (i + 20), focus=0)
        self.s.click("dock", "app:one")
        self.s.wait_shown("toast")
        self.assertEqual(self.calls(), [])
        self.s.gone("other-3")
        self.s.click("dock", "app:one")
        self.wait_call("open")

    def test_size(self):
        """The size of a window that was pulled at its corner is used for the next one, also after a restart."""
        id = self.open("one")
        for w, h, phase in (1200, 700, "begin"), (1000, 600, "move"), (1002, 604, "end"):
            self.s.send("resize", ("id", id), ("w", w), ("h", h), ("phase", phase))
        self.wait_setting("sizes", "one=1002x604")
        self.s.gone(id)
        self.s.click("dock", "app:one")
        self.assertEqual(self.wait_call("open", 2)[1:3], ["one", "1002x604"])
        self.end(self.calls()[1], 1)
        self.s.wait_shown("toast")
        self.s.windows.clear()
        self.restart()
        self.s.click("dock", "app:one")
        self.assertEqual(self.wait_call("open", 3)[1:3], ["one", "1002x604"])

    def test_without_sway(self):
        id = self.open("one")
        self.s.cmd("minimise")
        self.wait_last("win", {"id": id, "do": "min"})
        self.s.click("dock", "app:one")
        self.wait_last("win", {"id": id, "do": "raise", "from": "dock"})
        self.s.cmd("close-window")
        self.s.wait_shown("toast")
        self.assertEqual(len(self.calls()), 1)


class Dock(Case):
    conf = "dock=a,b,c\n"

    def prepare(self):
        for id in "abcdefghijklmnopqrstuvwxyz":
            self.app(id, desktop("App " + id))

    def width(self, items, lines=0):
        return min(max(40 + 76 * items + 20 * lines, 420), 1428)

    def test_places(self):
        """The row of icons, that of the buttons and below them the grip (9.2). What is empty above and below is not there for the
        user: nothing is drawn, nothing can be pointed at, and the middle of the two rows is the middle of the panel."""
        dock = self.s.panels["dock"]
        self.assertEqual((dock.kind, dock.w, dock.h), ("dock", 420, 292))
        self.assertEqual(sorted(k for k in dock.regions if ":" not in k), ["grip", "library", "notes", "plate", "spaces", "status", "tasks"])
        self.assertEqual(list(dock.regions)[0], "plate", "it is below everything else")
        box = lambda name: (dock.regions[name].kind, *(getattr(dock.regions[name], k) for k in ("x", "y", "w", "h")))
        self.assertEqual(box("plate"), ("move", 0, 76, 420, 88))
        self.assertEqual(box("grip"), ("move", 162, 241, 96, 48))
        for name in "library", "app:a", "app:b", "app:c":
            self.assertEqual((box(name)[0], box(name)[2:]), ("button", (82, 76, 76)), name)
        for name, x, w in ("spaces", 46, 56), ("tasks", 102, 56), ("status", 158, 160), ("notes", 318, 56):
            self.assertEqual(box(name), ("button", x, 168, w, 48))
        w, h, px = self.picture("dock")
        rows = [y for y in range(h) if any(px[(y * w + x) * 4 + 3] > 12 for x in range(w))]
        spans = [(y, next(v for v in range(y, h + 1) if v not in rows)) for y in rows if y - 1 not in rows]
        self.assertEqual(spans, [(76, 164), (174, 210), (245, 285)], "the plate, the buttons, the grip")

    def test_grip(self):
        """A disc of 40 dp, see-through, with a dot in the middle; 48 when it is looked at, and then with a ring"""
        def wide():  # at the height of its middle
            w, _, px = self.picture("dock")
            return len([x for x in range(210 - 30, 210 + 30) if px[(265 * w + x) * 4 + 3] > 12])
        rest = self.picture("dock")
        self.assertEqual(wide(), 40)
        alpha = lambda x, y: rest[2][(y * rest[0] + x) * 4 + 3]
        self.assertTrue(40 < alpha(210 - 13, 265) < 90 and alpha(210, 265) == 255, "see-through, but not the dot")
        self.s.look("dock", "grip")
        self.assertEqual(wide(), 48)
        self.assertEqual(self.color("dock", "grip", -22), (0x3D, 0x86, 0xF5))
        self.s.look("dock", "status")
        self.s.look()
        self.assertEqual(self.picture("dock"), rest)

    def test_pins(self):
        dock = self.s.panels["dock"]
        self.s.cmd("launch x")
        self.comes_up(self.wait_call("open"))
        self.wait_dock(["a", "b", "c", "x"])
        self.s.wait(lambda: dock.w == self.width(5, 1))
        self.open("b", "dock")
        self.wait_dock(["a", "b", "c", "x"])
        # Keep x, let go of a; b stays as long as it is open.
        self.choose("x", 2, 4)
        self.s.wait(lambda: dock.w == self.width(5))
        self.choose("a", 1, 2)
        self.choose("b", 2, 4)
        self.wait_dock(["c", "x", "b"])
        self.s.wait(lambda: dock.w == self.width(4, 1) or dock.w == 420)
        self.wait_setting("dock", "c,x")
        self.s.gone("b")
        self.wait_dock(["c", "x"])
        # The way back to the default is not written down.
        for app in "x", "c":
            self.choose(app, 2 if app == "x" else 1, 4 if app == "x" else 2)
        self.wait_setting("dock", "")
        self.restart()
        self.wait_dock(["x"])

    def choose(self, app, line, lines):
        """Holds an icon and clicks a line of its menu, which has so many."""
        self.s.hold("dock", "app:" + app)
        menu = self.s.wait_shown("menu")
        self.s.wait(lambda: len([r for r in menu.regions if r.startswith("item:")]) == lines, text=list(menu.regions))
        self.assertEqual((menu.parent, menu.at[1], menu.at[2]), ("dock", 78, "above"))
        r = self.s.panels["dock"].regions["app:" + app]
        self.assertAlmostEqual(menu.at[0], r.mid[0])
        self.s.click("menu", "item:%d" % line)
        self.s.wait_hidden("menu")
        self.s.pump(0.1)

    def test_menu(self):
        """One line for each window, then a new one, keep, close all."""
        for i in range(3):
            self.s.window("a-%d" % i if i else "a", focus=int(i == 2))
        self.s.pump(0.1)
        self.choose("a", 0, 6)
        self.wait_last("win", {"id": "a-2", "do": "raise", "from": "dock"})
        self.s.window("a", focus=1)
        self.choose("a", 0, 6)
        self.wait_last("win", {"id": "a", "do": "raise", "from": "dock"})
        self.choose("a", 3, 6)
        self.wait_call("open")

    def test_more_lines_than_there_is_room_for(self):
        """Twelve are in view. The others can be pulled there, and whole lines come to rest. What is not in view cannot be clicked."""
        for i in range(12):
            self.s.window("a-%d" % i if i else "a", focus=int(i == 11))
        self.s.pump(0.1)
        self.s.hold("dock", "app:a")
        menu = self.s.wait_shown("menu")
        lines = lambda: {r.name: r.y for r in menu.regions.values() if r.kind == "button"}
        rest = lambda first: {"item:%d" % (first + i): 8 + 48 * i for i in range(12)}
        self.wait_equal(lines, rest(0))
        self.assertEqual((menu.h, menu.regions["list"].kind), (592, "scroll"))

        def pull(dy, way=0, end="end"):
            _, where = self.s._press("menu", "list")
            for phase, y in ("begin", way), ("move", way + dy), (end, way + dy):
                self.s.send("drag", *where, ("phase", phase), ("dx", 0.0), ("dy", float(y)), ("held", int(way != 0)))
            self.s.send("up", *where, ("long", 0))
        pull(-60)
        self.wait_equal(lines, rest(1))
        pull(-40, -50, "cancel")  # it has been held first: the hand has come some way before the drag begins (8.3)
        self.wait_equal(lines, rest(2))
        pull(-500)
        self.wait_equal(lines, rest(3))
        self.s.click("menu", "item:11")  # the window used first
        self.wait_last("win", {"id": "a", "do": "raise", "from": "dock"})

    def test_while_held(self):
        """The menu opens while the pinch is still held, and that the hand opens then does nothing (4.4). The icon pinched again
        only closes it: the application is not called."""
        self.s.window("a", focus=0)
        self.s.pump(0.1)
        self.s.hold("dock", "app:a", let_go=False)
        self.s.wait_shown("menu")
        held = self.picture("dock")
        self.s.let_go()
        self.s.pump(0.3)
        self.assertTrue(self.s.shown("menu"))
        self.assertEqual(self.picture("dock"), held, "it was not drawn as pressed any more")
        for press in self.s.click, self.s.hold:
            self.assertTrue(self.s.shown("menu"))
            shows = len(self.s.sent("show", id="menu"))
            press("dock", "app:a")
            self.s.pump(0.3)
            self.assertFalse(self.s.shown("menu"))
            self.assertEqual(len(self.s.sent("show", id="menu")), shows)
            self.s.hold("dock", "app:a")
            self.s.wait_shown("menu")
        self.s.click("dock", "app:b")  # another one does what it does with the first pinch
        self.wait_call("open")
        self.assertFalse(self.s.shown("menu"))
        self.assertEqual(self.s.sent("win"), [])
        self.s.click("dock", "app:a")
        self.wait_last("win", {"id": "a", "do": "raise", "from": "dock"})

    def test_held_without_a_menu(self):
        """That is a click that took a little longer: it counts when the hand opens. What moves the dock does nothing else."""
        self.s.hold("dock", "tasks", let_go=False)
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("tasks"))
        self.s.let_go()
        self.s.wait_shown("tasks")
        self.s.click("dock", "tasks")
        self.s.wait_hidden("tasks")
        self.s.log.clear()
        for region in "grip", "plate":
            self.s.click("dock", region)
            self.s.hold("dock", region)
        self.s.pump(0.3)
        self.assertEqual([m for m in self.s.log if m[0] in ("show", "win", "do")], [])

    def test_which_was_used_last(self):
        """Also when psl-shell has started anew since: psl-spaced tells it of the windows in that order (8.3)."""
        for id in "a", "a-2", "a-3", "b":
            self.s.window(id, app="a" if id != "b" else "b")
        for id in "a-3", "a", "a-2", "b":
            self.s.window(id, focus=1)
            self.s.window(id, focus=0)
        for restart in False, True:
            if restart:
                self.restart()
                self.wait_dock(["a", "b", "c"])
            self.s.log.clear()
            self.s.click("dock", "app:a")
            self.wait_equal(lambda: self.s.sent("win"), [{"id": "a-2", "do": "raise", "from": "dock"}])
            self.s.window("a-2", focus=0)

    def test_one_menu_after_the_other(self):
        """The second one is as large as the first one. Until it has been drawn, which may take a while when psl-spaced is slow, the
        first one is not shown in its place."""
        self.s.window("a", focus=0)
        self.s.window("b")
        self.wait_dock(["a", "b", "c"])
        self.s.hold("dock", "app:a")
        self.s.wait_shown("menu")
        send, held = self.s.send, []
        self.s.send = lambda verb, *pairs: held.append(pairs) if (verb, *pairs[:1]) == ("done", ("id", "menu")) else send(verb, *pairs)
        self.s.look("menu", "item:0")
        self.s.wait(lambda: held, text="it is drawn anew")
        commits, shows = self.s.panels["menu"].commits, len(self.s.sent("show", id="menu"))
        self.s.hold("dock", "app:b")
        self.s.pump(0.3)
        self.assertEqual((self.s.panels["menu"].commits, len(self.s.sent("show", id="menu"))), (commits, shows))
        self.s.send = send
        send("done", *held[-1])
        self.s.wait(lambda: len(self.s.sent("show", id="menu")) == shows + 1, text="the second one")
        self.assertEqual((self.s.panels["menu"].commits, len(self.s.sent("panel", id="menu"))), (commits + 1, 1))

    def marked(self):
        """The applications with the small mark of a group: a disc of 16 dp at the upper right of the icon"""
        w, _, px = self.s.pixels("dock")
        accent, found = bytes((0xBF, 0x5F, 0x1F, 0xFF)), ""
        for app in self.in_dock():
            x, y = (int(v) for v in self.s.panels["dock"].regions["app:" + app].mid)
            disc = [px[(v * w + u) * 4:(v * w + u) * 4 + 4] for v in range(y - 30, y - 14) for u in range(x + 14, x + 30)]
            found += app if disc.count(accent) > 60 else ""
        return found

    def test_groups(self):
        """It has a mark while one of its windows in view stands together with others (3.13)."""
        for id in "a", "b", "b-2", "x":
            self.s.window(id, focus=0)
        self.wait_dock(["a", "b", "c", "x"])
        for group, marked in (("b-2", "x"), "bx"), (("b-2",), ""), (("a", "b", "x"), "abx"):
            self.s.group(*group)
            self.wait_equal(self.marked, marked)
        self.s.cmd("space 2")
        self.wait_equal(self.marked, "")
        self.s.cmd("space 1")
        self.wait_equal(self.marked, "abx")
        self.s.gone("a")
        self.wait_equal(self.marked, "bx")
        self.s.gone("x")
        self.wait_equal(self.marked, "")

    def test_order_of_open_ones(self):
        """The ones that are not kept stand in the order they were opened, whichever is used."""
        for id in "z", "y", "x":
            self.s.window(id, focus=1)
        self.wait_dock(["a", "b", "c", "z", "y", "x"])
        for id in "z", "x", "y":
            self.s.window(id, focus=1)
            self.s.pump(0.05)
        self.wait_dock(["a", "b", "c", "z", "y", "x"])
        self.s.gone("y")
        self.wait_dock(["a", "b", "c", "z", "x"])
        self.s.window("y", focus=1)
        self.wait_dock(["a", "b", "c", "z", "x", "y"])

    def test_many(self):
        """More than fit at their full size: they get smaller, and the ones that are open stay in it."""
        write(self.config + "/shell.conf", "dock=" + ",".join("abcdefghijklmnopqrstuvwxyz") + "\n")
        self.restart()
        dock = self.s.panels["dock"]
        self.assertEqual(dock.w, 1428)
        for r in dock.regions.values():
            self.assertTrue(r.x >= 0 and r.x + r.w <= dock.w)
            self.assertTrue(r.w >= 56 and r.h >= 48, r.name)
        for a, b in zip(self.boxes(), self.boxes()[1:]):
            self.assertLess(a.x + a.w, b.x + 0.01)
        write(self.config + "/shell.conf", "dock=" + ",".join("abcdefghijklmnopqrstuvw") + "\n")
        self.s.windows.update({"z": dict(id="z", output="HEADLESS-5", w=800, h=600, visible=1, min=0, locked=0, only=0, focus=1)})
        self.restart()
        self.s.wait(lambda: self.in_dock()[-1] == "z")

    def boxes(self):
        return sorted((r for r in self.s.panels["dock"].regions.values() if r.name.startswith("app:")), key=lambda r: r.x)

    def test_panels(self):
        for region, panel in ("tasks", "tasks"), ("status", "control"), ("notes", "notes"), ("library", "library"):
            self.s.click("dock", region)
            self.s.wait_shown(panel) if panel != "library" else self.s.wait_shown("library")
            self.assertEqual(self.s.panels[panel].shown_from, "dock")
            self.s.click("dock", region)
            self.s.wait_hidden(panel)

    def test_name(self):
        """Above the icons, where nothing of the dock is; below the buttons (9.7)"""
        for region, y, side in ("app:a", 78, "above"), ("library", 78, "above"), ("spaces", 220, "below"), ("tasks", 220, "below"), \
                ("status", 220, "below"), ("notes", 220, "below"):
            self.s.look("dock", region)
            tip = self.s.wait_shown("tip", 3)
            r = self.s.panels["dock"].regions[region]
            self.s.wait(lambda: tip.at == (r.mid[0], y, side, 10), text="the name of %s is at %r" % (region, tip.at))
        self.s.look("dock", "grip")
        self.s.wait_hidden("tip")
        self.s.pump(0.8)
        self.assertFalse(self.s.shown("tip"), "one sees what it is")
        self.s.wait_shown("library")  # there is no window, so it has opened by itself
        self.s.look("library", "tasks")
        r = self.s.panels["library"].regions["tasks"]
        self.assertLess(r.mid[1], self.s.panels["library"].h / 2)
        self.assertEqual(self.s.wait_shown("tip", 3).at, (r.mid[0], r.y + r.h + 4, "below", 10), "also in the upper half of a panel")

    def test_unknown_in_settings(self):
        """An application that is not installed at the moment keeps its place."""
        write(self.config + "/shell.conf", "dock=a,missing,b\nhidden=c,missing\n")
        self.restart()
        self.wait_dock(["a", "b"])
        self.app("missing", desktop("Missing"))
        self.wait_dock(["a", "missing", "b"])


class Library(Case):
    conf = "dock=\n"

    def prepare(self):
        for i in range(40):
            self.app("n%02d" % i, desktop("N%02d" % i))

    def names(self, a, b):
        return ["n%02d" % i for i in range(a, b)]

    def test_layout(self):
        p = self.s.panels["library"]
        self.assertEqual((p.kind, p.w, p.h), ("library", 1128, 880))
        box = lambda name: tuple(getattr(p.regions[name], k) for k in ("x", "y", "w", "h"))
        for i in range(15):
            self.assertEqual(box("app:n%02d" % i), (168 + 168 * (i % 5), 229 + 144 * (i // 5), 120, 134))
        self.assertEqual(box("close"), (532, 740, 64, 64))
        # The buttons beside the line are 134 from the middle, and the line can be hit up to there. Here it is short: no battery, no WLAN.
        self.assertEqual([box(name) for name in ("tasks", "status", "notes")], [(402, 148, 56, 56), (458, 148, 212, 56), (670, 148, 56, 56)])
        self.assertEqual(p.regions["grid"].kind, "scroll")
        for r in p.regions.values():
            self.assertTrue(r.w >= 56 and r.h >= 48, r.name)
        self.assertTrue(148 <= p.regions["status"].y and p.regions["status"].y + p.regions["status"].h <= 204)
        # A round icon of 88, and the name below it.
        self.s.look()
        self.rest(0.3, "library")
        w, _, px = self.s.pixels("library")
        x, y = 168 + 168 + 60, 229 + 144 + 44
        self.assertEqual([px[(y * w + x + dx) * 4 + 3] > 250 for dx in (-46, -42, 42, 46)], [False, True, True, False])
        self.assertEqual([px[((y + dy) * w + x) * 4 + 3] > 250 for dy in (-46, -42, 42, 46)], [False, True, True, False])
        light = lambda at: min(px[at:at + 3]) > 150
        name = [dy for dy in range(46, 90) if any(light(((y + dy) * w + x + dx) * 4) for dx in range(-60, 60))]
        self.assertTrue(56 <= name[0] and name[-1] < 74 and abs((name[0] + name[-1]) / 2 - 65) < 2, name)

    def test_pages(self):
        self.assertEqual(self.page(), self.names(0, 15))
        p = self.s.panels["library"]
        self.assertNotIn("prev", p.regions)
        self.s.click("library", "next")
        self.wait_page(self.names(15, 30))
        for region in "prev", "next":
            self.s.look("library", region)
            r = self.s.wait_region("library", region)
            self.s.wait(lambda: self.s.shown("tip") and self.s.panels["tip"].at == (r.mid[0], r.y + r.h + 4, "below", 10), 3,
                        "the name of " + region)
        self.s.click("library", "next")
        self.wait_page(self.names(30, 40))
        self.s.wait(lambda: "next" not in p.regions and "prev" in p.regions)
        self.s.click("library", "prev")
        self.wait_page(self.names(15, 30))
        # It is still there after it was closed.
        self.s.click("library", "close")
        self.s.wait_hidden("library")
        self.s.click("dock", "library")
        self.assertEqual(self.page(), self.names(15, 30))

    def pull(self, dx, region="grid", end="end", steps=6):
        self.s.drag("library", region, [(dx * (i + 1) / steps, 0) for i in range(steps)], end)
        self.picture("library")

    def test_pulling(self):
        first = self.picture("library")
        self.pull(-420, "app:n07")
        self.wait_page(self.names(15, 30))
        self.assertEqual(self.calls(), [], "it was not a click")
        self.pull(300)
        self.wait_page(self.names(0, 15))
        self.s.look()
        self.assertEqual(self.picture("library"), first)
        self.pull(400)  # there is nothing on this side
        self.assertEqual(self.page(), self.names(0, 15))
        self.pull(-900)
        self.pull(-900)
        self.pull(-900)
        self.wait_page(self.names(30, 40))
        self.pull(500, end="cancel")
        self.assertIn(self.page(), (self.names(15, 30), self.names(30, 40)))

    def test_the_grid_follows_the_hand(self):
        rest = self.picture("library")
        # Row 273 is the middle of the first icons: all of it moves by 60 pixels.
        row = lambda p, a, b: p[2][(273 * p[0] + a) * 4:(273 * p[0] + b) * 4]
        for way in 0, 50:  # that the hand has come before, when it has been held first (8.3)
            r, where = self.s._press("library", "app:n00")
            say = lambda phase, dx: self.s.send("drag", ("id", "library"), ("region", "app:n00"), ("phase", phase), ("x", r.mid[0] + dx),
                                                ("y", r.mid[1]), ("dx", float(dx)), ("dy", 0.0), ("held", int(way > 0)))
            say("begin", way)
            n = len(self.s.drawn)
            say("move", way - 60)
            with self.subTest(way):
                self.wait_equal(lambda: row(self.picture("library"), 340, 700) == row(rest, 400, 760), True)
            self.assertLess(max(area for p, area in self.s.drawn[n:] if p == "library"), 1128 * 520, "the rest is not drawn again")
            say("end", way - 60)
            self.s.send("up", *where, ("long", 0))
            self.s.look()
            self.wait_equal(lambda: self.picture("library") == rest, True)

    def test_psl_spaced_ends_while_it_is_pulled(self):
        """Nobody hears the end of that: the panel is there again and can be used."""
        rest = self.picture("library")
        r, where = self.s._press("library", "app:n00")
        for phase, dx in ("begin", 0), ("move", -300):
            self.s.send("drag", ("id", "library"), ("region", "app:n00"), ("phase", phase), ("x", r.mid[0]), ("y", r.mid[1]), ("dx", dx),
                        ("dy", 0), ("held", 0))
        self.s.pump(0.05)
        self.s.again()
        self.s.wait_shown("library")
        self.s.look()
        with self.subTest("it is not between two pages"):
            self.wait_equal(lambda: self.picture("library") == rest, True)
        with self.subTest("the icons react"):
            self.s.click("library", "app:n00")
            self.s.wait(lambda: self.calls(), text="it is opened")

    def test_a_look_at_the_room(self):
        """It is out of sight for a while, and then as it was (8.3)."""
        self.s.hold("library", "app:n03")
        self.s.wait_region("library", "done")
        self.s.look_at_the_room(True)
        self.s.wait_hidden("library")
        self.s.look_at_the_room(False)
        self.s.wait_shown("library")
        self.s.pump(0.3)
        self.assertIn("done", self.s.panels["library"].regions)

    def test_editing(self):
        self.s.hold("library", "app:n03")
        self.wait_page(self.names(0, 15), "remove:")
        p = self.s.panels["library"]
        self.assertEqual(self.page(), [])
        self.assertTrue("done" in p.regions and "status" not in p.regions)
        self.s.click("library", "remove:n03")
        self.s.click("library", "remove:n01")
        self.wait_page(["n00", "n02"] + self.names(4, 17), "remove:")
        self.wait_setting("hidden", "n03,n01")
        # The hidden ones stand at the end, so that they can come back.
        self.s.click("library", "next")
        self.s.click("library", "next")
        self.wait_page(["n01", "n03"], "add:")
        self.picture("library")  # nothing can be clicked while the pages move
        self.s.click("library", "add:n03")
        self.wait_page(["n01"], "add:")
        self.s.click("library", "done")
        self.s.wait(lambda: "status" in p.regions)
        self.assertNotIn("n01", self.page())
        self.wait_setting("hidden", "n01")
        self.restart()
        self.s.wait_shown("library")
        self.assertEqual(self.page(), ["n00"] + self.names(2, 16))
        # Going away ends it.
        self.s.hold("library", "app:n00")
        self.wait_page(["n00"] + self.names(2, 16), "remove:")
        self.s.hide("library", "home")
        self.s.click("dock", "library")
        self.assertEqual(self.page(), ["n00"] + self.names(2, 16))

    def test_buttons(self):
        for region, panel in ("tasks", "tasks"), ("status", "control"), ("notes", "notes"):
            self.s.click("library", region)
            self.s.wait_shown(panel)
            self.assertEqual(self.s.panels[panel].shown_from, "library")
            self.s.click("dock", "library")
            self.s.wait_shown("library")

    def test_connection_again(self):
        """psl-spaced is started again: the library does not open by itself a second time."""
        self.s.click("library", "close")
        self.s.wait_hidden("library")
        self.s.sock.close()
        self.s.panels = {}
        self.s.accept()
        self.s.wait_shown("dock")
        self.s.pump(1.0)
        self.assertFalse(self.s.shown("library"))
        self.s.click("dock", "library")
        self.assertEqual(self.page(), self.names(0, 15))


class Empty(Case):
    conf = "dock=\n"

    def test_empty(self):
        """No applications at all; then one, which is hidden and shown again."""
        self.assertEqual(self.page(), [])
        nothing = self.picture("library")
        self.app("one", desktop("One"))
        self.wait_page(["one"])
        self.assertNotEqual(self.picture("library"), nothing)
        self.s.hold("library", "app:one")
        self.s.click("library", "remove:one")
        self.s.click("library", "done")
        self.s.click("library", "edit")
        self.s.click("library", "add:one")
        self.s.click("library", "done")
        self.wait_page(["one"])


class Kept(Case):
    def test_full_disk(self):
        """The old file of the settings stays whole. What could not be written is written with the next change, or at the end."""
        full = self.config + "/shell.conf.new"

        def fails(text):
            os.symlink("/dev/full", full)
            self.s.cmd("set " + text)
            self.wait_equal(lambda: os.path.lexists(full), False)  # it has been tried
        self.s.cmd("set motion 0")
        self.wait_setting("motion", "0")
        fails("window_size medium")
        self.assertEqual(self.settings(), {"motion": "0"})
        self.s.cmd("set pinch firm")
        self.wait_setting("pinch", "firm")
        self.assertEqual(self.settings()["window_size"], "medium")
        fails("window_size small")
        self.assertEqual(self.settings()["window_size"], "medium")
        self.s.proc.terminate()
        self.assertEqual(self.s.proc.wait(10), 0)
        self.assertEqual(self.settings()["window_size"], "small")
        self.restart()
        self.assertEqual(self.s.settings["window_size"], "small")


class Blanks(Case):
    """An application with a blank in the name of its file: somebody has written it by hand, or it is from another system."""
    conf = "dock=My Game\n"

    def prepare(self):
        self.app("My Game", desktop("My Game"))
        self.app("other", desktop("Other"))

    def test_by_its_name(self):
        """The settings application and psl-spacectl write it as it is: the rest of the line is one name, or one list."""
        self.wait_dock(["My Game"])
        self.s.cmd("set dock other")
        self.wait_dock(["other"])
        self.s.cmd("set dock other,My Game ")
        self.wait_dock(["other", "My Game"])
        self.assertEqual(self.page(), ["My Game", "other"])
        self.s.cmd("set hidden My Game")
        self.wait_page(["other"])
        self.s.cmd("set hidden")
        self.wait_page(["My Game", "other"])
        self.s.cmd("launch My Game")
        self.comes_up(self.wait_call("open"))
        self.wait_equal(lambda: self.s.sent("expect"), [{"id": "My-Game", "space": "1"}])
        self.assertNotIn("unknown command", self.s.output())


class WindowsAlready(Case):
    windows = {"one": dict(id="one", output="HEADLESS-3", w=800, h=600, visible=0, min=1, locked=0, only=0, focus=0)}

    def prepare(self):
        self.app("one", desktop("One"))

    def test_start(self):
        """There is a window, though a minimised one: the library stays closed."""
        self.s.pump(1.5)
        self.assertFalse(self.s.shown("library"))
        self.wait_dock(["one"])


class ComesFirst(Case):
    """10.1: the library opens by itself when there is no window. One that comes up before it is not covered."""
    wait_library = False

    def prepare(self):
        self.app("one", desktop("One"))

    def stays_away(self):
        self.s.wait_hidden("library")
        self.s.pump(1.0)
        self.assertFalse(self.s.shown("library"))
        self.s.click("dock", "library")  # who asks for it gets it, with the window behind it
        self.s.wait_shown("library")
        self.s.pump(1.0)
        self.assertTrue(self.s.shown("library"))

    def test_while_it_is_drawn(self):
        def commit(*message, take=self.s._on_commit):
            if "one" not in self.s.windows:  # it draws its panels for the first time, and has a lot to do
                os.kill(self.s.proc.pid, signal.SIGSTOP)
                self.s.window("one")
                time.sleep(0.4)
                os.kill(self.s.proc.pid, signal.SIGCONT)
            take(*message)
        self.s._on_commit = commit
        self.restart()
        self.stays_away()

    def test_while_it_says_so(self):
        """psl-spaced has the window in front when it hears that the library is to open."""
        def show(m, *more, take=self.s._on_show):
            if m["id"] == "library" and "one" not in self.s.windows:
                self.s.window("one")
            take(m, *more)
        self.s._on_show = show
        self.restart()
        self.s.wait(lambda: "one" in self.s.windows, text="the library to open")
        self.stays_away()


class OpeningAlready(Case):
    def prepare(self):
        self.app("one", desktop("One"))

    def test_start(self):
        """10.1: an application that is opened in the first moment has no window yet: the library stays closed all the same."""
        def hello(*message, told=self.s._on_hello):
            told(*message)
            self.s.send("cmd", ("text", "launch one"))  # psl-shell reads it together with the greeting
        self.s._on_hello = hello
        self.restart()
        call = self.wait_call("open")
        self.s.pump(1.0)
        self.assertFalse(self.s.shown("library"))
        self.end(call, 1)


class PanelAlready(Case):
    """10.1: the user has opened something in the first moment. The library comes neither in its place nor in front of it."""

    def first(self, command, panel):
        def hello(*message, told=self.s._on_hello):
            told(*message)
            self.s.send("cmd", ("text", command))
        self.s._on_hello = hello
        self.restart()
        self.s.wait_shown(panel)
        self.s.pump(1.0)
        self.assertEqual([p.id for p in self.s.panels.values() if p.wanted and p.kind in EXCLUSIVE + MODAL], [panel])

    def test_a_panel(self):
        self.first("open control", "control")

    def test_the_power_panel(self):
        self.first("power", "power")


class WithSway(Case):
    conf = "dock=files,text\n"

    def prepare(self):
        for id in "files", "text", "term":
            self.app(id, desktop(id.title()))
        self.sway = FakeSway(self.runtime + "/sway-ipc.sock")
        self.processes = []

    def tearDown(self):
        for p in self.processes:
            p.kill()
            p.wait()
        self.sway.stop()
        super().tearDown()
        self.assertEqual(self.sway.problems, [], "commands sway does not know")

    def restart(self):
        self.sway.commands.clear()
        super().restart()

    def wait_command(self, text):
        self.s.wait(lambda: text in self.sway.commands, text=lambda: "command %s; there were %s" % (text, self.sway.commands))

    def focus_commands(self):
        return [int(re.search(r"\d+", c).group()) for c in self.sway.commands if c.endswith("focus")]

    def adopted(self, call):
        output = self.sway.desk(call[1])
        self.sway.move(int(call[3]), "desk-" + call[1])
        self.shown_window(call[1], output)
        self.end(call)
        self.s.pump(0.3)


class Sway(WithSway):
    def test_focus(self):
        """The keyboard follows the focus of psl-spaced, once for every change."""
        a, con_a = self.open("files")
        self.s.wait(lambda: self.focus_commands() == [con_a])
        b, con_b = self.open("text", "dock")
        self.s.wait(lambda: self.focus_commands() == [con_a, con_b])
        self.s.window(b, w=1300)
        self.s.window(b, focus=0)
        self.s.window(a, focus=1)
        self.s.wait(lambda: self.focus_commands() == [con_a, con_b, con_a])
        # When a window is closed sway gives the keyboard to another one; psl-spaced has the last word.
        self.sway.touch(con_b)
        self.sway.close(self.sway.add("1", "openxr"))
        self.s.wait(lambda: self.focus_commands() == [con_a, con_b, con_a, con_a])
        self.s.pump(0.5)
        self.assertEqual(len(self.focus_commands()), 4)

    def test_no_window(self):
        """With no window to type into, the keyboard goes to a workspace without one, not to a window that is hidden."""
        a, con_a = self.open("files")
        self.s.wait(lambda: self.focus_commands() == [con_a])
        self.s.window(a, visible=0, min=1, focus=0)
        self.wait_command('workspace "1"')
        self.sway.add("1", "openxr")
        self.s.pump(0.8)
        self.assertEqual(self.sway.commands.count('workspace "1"'), 1)
        self.s.window(a, visible=1, min=0, focus=1)
        self.s.wait(lambda: self.focus_commands() == [con_a, con_a])
        # From one window to the other it does not go there in between.
        b, con_b = self.open("text", "dock")
        self.s.wait(lambda: self.focus_commands() == [con_a, con_a, con_b])
        self.s.pump(0.5)
        self.assertEqual(self.sway.commands.count('workspace "1"'), 1)

    def test_no_window_while_one_is_opening(self):
        """That may take a minute, and meanwhile nobody must type into a window that is hidden."""
        a, con_a = self.open("files")
        self.s.wait(lambda: self.focus_commands() == [con_a])
        self.s.click("dock", "app:text")
        call = self.wait_call("open", 2)
        self.s.window(a, visible=0, min=1, focus=0)
        self.wait_command('workspace "1"')
        con_b = self.comes_up(call)
        self.s.wait(lambda: self.focus_commands() == [con_a, con_b])

    def test_late_answers(self):
        """An answer that is older than a command says nothing about what the command has done."""
        a, con_a = self.open("files")
        self.s.wait(lambda: self.focus_commands() == [con_a])
        b, con_b = self.open("text", "dock")
        self.s.wait(lambda: self.focus_commands() == [con_a, con_b])
        self.s.pump(0.5)
        self.sway.slow = 0.4
        self.sway.add("1", "openxr")  # psl-shell asks what there is now
        self.s.pump(0.2)
        self.s.window(b, focus=0)
        self.s.window(a, focus=1)
        self.s.pump(1.5)
        self.assertEqual(self.focus_commands(), [con_a, con_b, con_a])

    def test_resize(self):
        id, _ = self.open("files")
        output = self.sway.desks["desk-" + id]
        self.s.send("resize", ("id", id), ("w", 1000), ("h", 602), ("phase", "move"))
        self.s.wait(lambda: self.sway.modes.get(output) == (1000, 602))
        self.s.send("resize", ("id", id), ("w", 1004), ("h", 604), ("phase", "end"))
        self.wait_setting("sizes", "files=1004x604")
        self.wait_equal(lambda: self.sway.modes[output], (1004, 604))
        for w, h in ("nan", 600), (-5, 600), (1e9, 5), (0, 0):
            self.s.send("resize", ("id", id), ("w", w), ("h", h), ("phase", "end"))
        self.s.pump(0.3)
        self.assertEqual(self.sway.modes[output], (1004, 604))

    def test_titles(self):
        """The menu of the dock names windows by their titles."""
        _, con = self.open("files", title="First")

        def menu():
            self.s.pump(0.5)
            self.s.hold("dock", "app:files")
            self.s.wait_shown("menu")
            self.s.look()
            p = self.picture("menu")
            self.s.hide("menu", "outside")
            return p
        first = menu()
        self.sway.title(con, "Second")
        self.wait_equal(lambda: menu() != first, True)
        self.sway.title(con, "First")
        self.wait_equal(lambda: menu() == first, True)
        self.sway.title(con, " \t")  # some have only a blank: that is no title either
        self.wait_equal(lambda: menu() != first, True)
        blank = menu()
        self.sway.title(con, "")
        self.s.pump(0.5)
        self.assertEqual(menu(), blank)

    def test_second_window(self):
        """Another ordinary window of an application gets a place of its own, a dialog does not."""
        id, con = self.open("files")
        pid = self.sway.cons[con]["pid"]
        self.sway.add("desk-" + id, "files", "Really?", pid, dialog=True)
        self.s.pump(0.6)
        self.assertEqual(self.calls("adopt"), [])
        second = self.sway.add("desk-" + id, "files", "Another", pid)
        call = self.wait_call("adopt")
        self.assertEqual(call, ["adopt", "files-2", "1280x720", str(second)])
        self.wait_last("expect", {"id": "files-2", "from": "files", "space": "1"})
        self.adopted(call)
        self.assertEqual(self.sway.of(id)[0], con)
        # The two belong to the same icon.
        self.s.click("dock", "app:files")
        self.wait_last("win", {"id": "files-2", "do": "raise", "from": "dock"})
        self.assertEqual(self.in_dock(), ["files", "text"])
        # It fails: the window stays where it is, and is left alone.
        self.sway.add("desk-" + id, "files", "Third", pid)
        call = self.wait_call("adopt", 2)
        self.assertEqual(call[1], "files-3")
        self.end(call, 1)
        self.sway.add("1", "openxr")
        self.s.pump(0.8)
        self.assertEqual(len(self.calls("adopt")), 2)

    def test_strangers(self):
        """sway puts new windows where the keyboard is: they are sorted out."""
        files, con = self.open("files")
        text, other = self.open("text", "dock")
        dialog = self.sway.add("desk-" + text, "files", "Save?", self.sway.cons[con]["pid"], dialog=True)
        self.s.wait(lambda: self.sway.cons[dialog]["workspace"] == "desk-" + files, text="the dialog is with its window")
        # A window of a program nobody has opened here.
        third = self.sway.add("desk-" + text, "unknown")
        call = self.wait_call("adopt")
        self.assertEqual((call[1], call[3]), ("window", str(third)))
        self.wait_last("expect", {"id": call[1], "from": text, "space": "1"})
        self.adopted(call)
        self.wait_dock(["files", "text"])
        # On the screen of the headset nothing stays but the picture itself, whether it is known here or not.
        self.sway.picture()
        self.sway.add("1", "term")
        call = self.wait_call("adopt", 2)
        self.assertEqual(call[1], "term")
        self.adopted(call)
        nobody = self.sway.add("1", "")
        call = self.wait_call("adopt", 3)
        self.assertEqual((call[1], call[3]), ("window-2", str(nobody)))
        self.adopted(call)
        self.s.pump(0.5)
        self.assertEqual(len(self.calls("adopt")), 3)

    def test_fixed_size(self):
        """For sway a window with a fixed size is a dialog. It gets a place when its program has no other window, as big as it is."""
        self.sway.picture()
        files, con = self.open("files")
        self.s.wait(lambda: con in self.focus_commands())
        pid = self.sway.cons[con]["pid"]
        dialog = self.sway.add("1", "files", "Save?", pid, dialog=True)
        self.s.wait(lambda: self.sway.cons[dialog]["workspace"] == "desk-" + files, text="a real one is with its window")
        game = self.sway.add("1", "game", "Game", dialog=True, size=(800, 500))
        call = self.wait_call("adopt")
        self.assertEqual(call[2:], ["800x500", str(game)])
        self.adopted(call)
        # As large as it wants to be, not as dialogs of the window with the keyboard may be; and never too large for a window.
        self.resize(call[1], 400, 300)
        self.wait_limit(call[1])
        for n, (size, least, want) in enumerate((((1300, 900), (100, 100), "1300x900"), ((3000, 100), (3000, 100), "2700x180"))):
            other = self.sway.add("1", "other%d" % n, "Other", dialog=True, size=size, least=least)
            call = self.wait_call("adopt", n + 2)
            self.assertEqual(call[2:], [want, str(other)])
            self.adopted(call)
        # Over the window of another program it can be seen: that may be a dialog that a service shows for it.
        self.sway.add("desk-" + files, "portal", "Open a file", dialog=True)
        self.s.pump(0.6)
        self.assertEqual(len(self.calls("adopt")), 3)

    def test_early_dialog(self):
        """A dialog comes before psl-spaced has shown the first window of the program: sway puts it where the keyboard is."""
        self.sway.picture()
        self.s.click("library", "app:files")
        call = self.wait_call("open")
        output, pid = self.sway.desk(call[1]), 2 ** 22 + 7
        self.sway.add("desk-" + call[1], "files", pid=pid)
        self.end(call)
        self.s.pump(0.3)
        dialog = self.sway.add("1", "files", "Which profile?", pid, dialog=True)
        self.s.pump(1.0)
        self.assertEqual(self.calls("adopt"), [], "its window will be told in a moment")
        self.shown_window(call[1], output)
        self.s.wait(lambda: self.sway.cons[dialog]["workspace"] == "desk-" + call[1], text="the dialog is with its window")

    # A dialog in its window: x, y, width, height

    def main_window(self, size=None, app="files", panel="library"):
        """A window with the focus, in which a dialog can be opened, and the number of its process"""
        id, con = self.open(app, panel)
        if size:
            self.resize(id, *size)
        self.wait_limit(id)
        return id, self.sway.cons[con]["pid"]

    def resize(self, id, w, h):
        self.s.send("resize", ("id", id), ("w", w), ("h", h), ("phase", "move"))
        self.s.wait(lambda: self.sway.modes.get(self.sway.desks["desk-" + id]) == (w, h))

    def wait_limit(self, id):
        """sway has been told how large a dialog may be that comes up in this window."""
        w, h = self.sway.modes.get(self.sway.desks["desk-" + id], self.sway.SIZE)
        self.wait_equal(lambda: self.sway.limit, (w - 32, h - 32))

    def wait_place(self, dialog, *want):
        self.wait_equal(lambda: self.sway.place(dialog), want)
        self.s.pump(0.5)  # by then psl-shell has looked at it once more
        self.assertEqual(self.sway.place(dialog), want)

    def asked(self, dialog):
        """What a dialog has been asked for by psl-shell"""
        return [c.split("; ")[0] for c in self.sway.commands if c.startswith("[con_id=%d] resize" % dialog)]

    def test_dialog_larger_than_its_window(self):
        """The one of GTK that asks for a file: 1203 x 949, and never smaller than 603 x 327"""
        files, pid = self.main_window()
        dialog = self.sway.add("desk-" + files, "files", "Open File", pid, dialog=True, size=(1203, 949), least=(603, 327))
        self.assertEqual(self.sway.place(dialog), (38, 16, 1203, 688), "it comes up as it stays: nothing jumps")
        self.wait_place(dialog, 38, 16, 1203, 688)
        self.assertEqual(self.asked(dialog), [])
        for size, place in ((900, 600), (16, 16, 868, 568)), ((400, 300), (0, 0, 603, 327)), ((640, 480), (16, 16, 608, 448)), \
                           ((1600, 1000), (198, 25, 1203, 949)):
            self.resize(files, *size)
            self.wait_place(dialog, *place)
        # The next one comes up in a window that has become too small for it.
        self.sway.close(dialog)
        self.resize(files, 400, 300)
        self.wait_limit(files)
        dialog = self.sway.add("desk-" + files, "files", "Open File", pid, dialog=True, size=(1203, 949), least=(603, 327))
        self.wait_place(dialog, 0, 0, 603, 327)
        self.assertEqual(self.asked(dialog), [], "it has said already that it does not get smaller")

    def test_dialog_while_a_corner_is_pulled(self):
        """The window gets a new size every 0.2 s, and the dialog answers in between that it does not get any smaller."""
        files, pid = self.main_window((1000, 800))
        dialog = self.sway.add("desk-" + files, "files", "Open File", pid, dialog=True, size=(1203, 949), least=(603, 327))
        self.wait_place(dialog, 16, 16, 968, 768)
        for i in range(11):
            self.resize(files, 1000 - 60 * i, 800 - 50 * i)
            self.s.pump(0.2)
        self.wait_place(dialog, 0, 0, 603, 327)
        for i in range(11):
            self.resize(files, 400 + 60 * i, 300 + 50 * i)
            self.s.pump(0.2)
        self.wait_place(dialog, 16, 16, 968, 768)

    def test_dialog_of_a_fixed_size(self):
        """It fits, though without the space around it: whoever asks it to be smaller has it cut off."""
        files, pid = self.main_window()
        dialog = self.sway.add("desk-" + files, "files", "Sure?", pid, dialog=True, size=(1270, 160), least=(1270, 160))
        self.wait_place(dialog, 5, 280, 1270, 160)
        self.resize(files, 1275, 700)
        self.wait_place(dialog, 2, 270, 1270, 160)
        self.assertEqual(self.asked(dialog), [])
        self.resize(files, 800, 600)  # no place for it
        self.s.wait(lambda: self.sway.place(dialog)[:2] == (16, 220), text="the beginning of it can be seen")
        self.resize(files, 1300, 600)
        self.wait_place(dialog, 15, 220, 1270, 160)

    def test_dialog_of_a_window_behind(self):
        """It comes up where the keyboard is, in a small window, and belongs to another one."""
        files, pid = self.main_window()
        text, con = self.open("text", "dock")
        self.resize(text, 400, 300)
        self.wait_limit(text)
        dialog = self.sway.add("desk-" + text, "files", "Open File", pid, dialog=True, size=(1203, 949), least=(603, 327))
        self.s.wait(lambda: self.sway.cons[dialog]["workspace"] == "desk-" + files, text="it is with its window")
        self.wait_place(dialog, 38, 16, 1203, 688)
        self.assertEqual(len(self.asked(dialog)), 1)
        self.wait_limit(text)  # still that of the window with the keyboard

    def test_dialog_that_takes_its_time(self):
        """It answers when psl-shell has seen it already, as large as it wanted to be."""
        for size, place in ((1203, 949), (38, 16, 1203, 688)), ((1270, 200), (16, 260, 1248, 200)):
            with self.subTest(size=size):
                if not self.s.windows:
                    files, pid = self.main_window()
                dialog = self.sway.add("desk-" + files, "files", "Open File", pid, dialog=True, size=size, asleep=True)
                self.s.pump(0.15)
                self.sway.wake(dialog)
                self.wait_place(dialog, *place)
                self.assertLessEqual(len(self.asked(dialog)), 1)
                self.resize(files, 1600, 1000)
                self.wait_place(dialog, (1600 - size[0]) // 2, (1000 - size[1]) // 2, *size)
                self.sway.close(dialog)
                self.resize(files, 1280, 720)
                self.wait_limit(files)
        # Later than psl-shell has waited for it, and it does not get as small as this window
        self.resize(files, 400, 300)
        self.wait_limit(files)
        dialog = self.sway.add("desk-" + files, "files", "Open File", pid, dialog=True, size=(1203, 949), least=(603, 327), asleep=True)
        self.s.pump(0.8)
        self.sway.wake(dialog)
        self.wait_place(dialog, 0, 0, 603, 327)

    def test_dialog_that_the_user_has_moved(self):
        files, pid = self.main_window()
        dialog = self.sway.add("desk-" + files, "files", "Sure?", pid, dialog=True, size=(400, 200))
        self.wait_place(dialog, 440, 260, 400, 200)
        self.sway.cons[dialog]["at"] = 1000, 20  # a part of it is outside
        self.sway.close(self.sway.add("1", "openxr"))
        self.wait_place(dialog, 1000, 20, 400, 200)
        self.sway.cons[dialog]["at"] = 20, 30
        self.restart()
        self.wait_limit(files)
        self.wait_place(dialog, 20, 30, 400, 200)
        self.resize(files, 1000, 700)
        self.wait_place(dialog, 300, 250, 400, 200)

    def test_dialog_that_was_there_before(self):
        """psl-shell starts when a dialog that is too large is open already."""
        files, pid = self.main_window()
        self.s.proc.kill()
        self.s.proc.wait()
        self.sway.limit = math.inf, math.inf
        dialog = self.sway.add("desk-" + files, "files", "Open File", pid, dialog=True, size=(1203, 949), least=(603, 327))
        self.assertEqual(self.sway.place(dialog), (38, -115, 1203, 949))
        self.restart()
        self.wait_place(dialog, 38, 16, 1203, 688)

    def test_dialog_that_changes_its_size(self):
        """By itself, and sway tells nobody."""
        files, pid = self.main_window()
        dialog = self.sway.add("desk-" + files, "files", "Sure?", pid, dialog=True, size=(400, 200))
        self.wait_place(dialog, 440, 260, 400, 200)
        for size, place in ((600, 300), (340, 210, 600, 300)), ((600, 900), (340, 16, 600, 688)), ((200, 100), (540, 310, 200, 100)):
            self.sway.draw(dialog, size)
            self.wait_place(dialog, *place)
        self.resize(files, 1300, 740)
        self.wait_place(dialog, 550, 320, 200, 100)  # it is not made larger than its program wants

    def test_dialog_with_a_mind_of_its_own(self):
        """Whatever it is asked for, it takes the size that it likes. It is not asked again and again."""
        files, pid = self.main_window((500, 400))
        self.s.pump(0.5)
        dialog = self.sway.add("desk-" + files, "files", "Open File", pid, dialog=True, size=(900, 700), least=(900, 700))
        self.sway.moods[dialog] = [(900 + i % 2, 700 - i % 3) for i in range(1, 400)]
        self.s.pump(3)
        self.assertEqual(len(self.asked(dialog)), 1)
        self.assertEqual(self.sway.place(dialog)[:2], (0, 0))
        n = len(self.sway.commands)
        self.s.pump(1)
        self.assertEqual(self.sway.commands[n:], [])

    def test_dialog_that_fills_the_screen(self):
        files, pid = self.main_window()
        dialog = self.sway.add("desk-" + files, "files", "A film", pid, dialog=True)
        self.sway.cons[dialog].update(full=1, size=(1280, 720), at=(0, 0))
        self.sway.event("fullscreen_mode", self.sway.cons[dialog])
        self.s.pump(0.6)
        self.assertEqual(self.sway.place(dialog), (0, 0, 1280, 720))
        self.assertEqual(self.asked(dialog), [])

    def test_how_large_dialogs_may_be(self):
        """sway knows one size for all windows: that of the one with the keyboard."""
        files, _ = self.main_window((1000, 700))
        text, _ = self.main_window(app="text", panel="dock")
        self.s.window(text, focus=0)
        self.s.window(files, focus=1)
        self.wait_limit(files)
        n = len(self.sway.commands)
        self.sway.reload()
        self.s.pump(0.3)
        self.wait_limit(files)
        self.assertEqual([c for c in self.sway.commands[n:] if not c.startswith("mode ")], ["floating_maximum_size 968 x 668"], "once is enough")

    def test_full_screen(self):
        """A program asks for full screen on the headset's screen: the picture there would stand still behind it."""
        picture = self.sway.picture()
        files, con = self.open("files")
        self.s.wait(lambda: con in self.focus_commands())
        self.sway.full_screen(con)
        self.s.wait(lambda: self.sway.of(files) == [con], text="it is back in its place")
        self.assertEqual(self.sway.in_front, picture)
        self.s.pump(0.5)
        self.assertEqual(self.calls("adopt") + self.calls("reap"), [])

    def test_unplugged_under_a_window(self):
        """A window comes up just when the display of its place is taken away: sway puts it in front of the headset's picture."""
        self.sway.picture()
        files, con = self.open("files")
        self.s.pump(5.2)
        self.sway.close(con)
        call = self.wait_call("reap")
        self.s.gone(files)
        new = self.sway.add("desk-" + files, "files", "Main window")
        self.sway.unplug(files)
        self.s.pump(0.3)
        self.assertEqual(self.sway.views["HEADLESS-1"], "desk-" + files, "psl-desktopctl is still at it")
        self.end(call)
        call = self.wait_call("adopt")
        self.assertEqual(self.sway.views["HEADLESS-1"], "1")
        self.assertEqual(call[3], str(new))
        self.adopted(call)

    def test_black_window(self):
        """psl-spaced tells of a window that has been empty for a while, as nobody here knew it: it does not stay for a minute."""
        output = self.sway.desk("other")
        self.s.pump(0.5)
        self.s.window("other", output=output)
        self.assertEqual(self.wait_call("reap", timeout=5)[1], "other")

    def test_a_program_that_runs_already(self):
        """New window: the running program opens it where the keyboard is, psl-desktopctl waits for it somewhere else."""
        files, con = self.open("files")
        self.s.hold("dock", "app:files")
        self.s.click("menu", "item:1")
        call = self.wait_call("open", 2)
        self.sway.desk(call[1])
        self.s.pump(0.2)
        new = self.sway.add("desk-" + files, "files", "New", self.sway.cons[con]["pid"])
        self.s.wait(lambda: self.sway.of(call[1]) == [new], text="it is where psl-desktopctl waits")
        self.shown_window(call[1], self.sway.desks["desk-" + call[1]])
        self.end(call)
        self.s.pump(0.5)
        self.assertEqual(self.calls("adopt"), [])
        self.assertEqual(self.calls("reap"), [])

    def pairs(self):
        """Which application every window belongs to: kept for the next start of psl-shell."""
        with open(self.runtime + "/psl-desktop/shell-apps") as f:
            return f.read()

    def vacant(self):
        """The places psl-spaced has been told of that they have no window for the moment"""
        return [m["id"] for m in self.s.sent("win") if m["do"] == "vacant"]

    def reaped(self, n=1, timeout=10):
        call = self.wait_call("reap", n, timeout)
        if call[1] in self.s.windows:
            self.s.gone(call[1])
        self.sway.undesk(call[1])
        self.end(call)
        self.s.pump(0.3)
        return call[1]

    def test_gone(self):
        files, con = self.open("files")
        self.sway.close(con)
        self.s.pump(0.6)
        self.assertEqual(self.calls("reap"), [], "there may be another one in a moment")
        self.assertEqual(self.vacant(), [files], "psl-spaced keeps its last picture for so long")
        splash = self.sway.add("desk-" + files, "files", "Main window")
        self.s.pump(2.0)
        self.assertEqual(self.calls("reap"), [])
        self.assertEqual(self.vacant(), [files])
        self.sway.close(splash)
        self.assertEqual(self.reaped(), files)
        self.assertEqual(self.vacant(), [files, files])
        self.wait_dock(["files", "text"])
        # The id is free again, once psl-desktopctl has ended and sway has said that the place is gone.
        self.wait_equal(self.pairs, "")
        self.s.pump(1.0)
        self.s.click("dock", "app:files")
        self.assertEqual(self.wait_call("open", 2)[1], files)

    def test_open_again_at_once(self):
        """A click on the icon right after the last window was closed opens the program, it does not call the dead window."""
        files, con = self.open("files")
        self.s.pump(5.2)
        self.sway.close(con)
        reap = self.wait_call("reap")
        self.assertEqual(self.vacant(), [], "it goes at once")
        self.s.click("dock", "app:files")
        self.assertEqual(self.wait_call("open", 2)[1], "files-2")
        self.assertEqual([m for m in self.s.sent("win") if m["do"] == "raise"], [])
        self.s.gone(files)
        self.sway.undesk(files)
        self.end(reap)

    def test_from_elsewhere(self):
        """A display that is nobody's place here, attached by hand: a click on the icon calls its window, and nothing is given back."""
        with self.sway.lock:
            self.sway.desks["7"] = "DP-7"
            self.sway.event("init", kind=0)
        self.shown_window("files", "DP-7")
        self.s.pump(5.5)
        self.s.window("files", focus=0)
        self.s.click("dock", "app:files")
        self.s.wait(lambda: [m["id"] for m in self.s.sent("win") if m["do"] == "raise"] == ["files"], text="the window is called")
        self.s.pump(1.0)
        self.assertEqual(self.calls(), [])

    def test_short_life(self):
        """A program crashes as soon as its window is there. psl-spaced may have the empty frame by then, or it never
        tells of it, because it only does so when there is a picture. The place does not stay in either case."""
        for n, told in (1, True), (2, False):
            self.s.click("dock", "app:files")
            call = self.wait_call("open", n)
            output = self.sway.desk(call[1])
            self.sway.close(self.sway.add("desk-" + call[1], "files"))
            self.s.pump(0.3)
            if told:
                self.shown_window(call[1], output)
            self.end(call)
            self.assertEqual(self.reaped(n), call[1])
            self.wait_equal(self.pairs, "")

    def test_closing(self):
        files, con = self.open("files")
        self.s.hold("dock", "app:files")
        self.s.click("menu", "item:3")
        self.wait_command("[con_id=%d] kill" % con)
        self.assertEqual(self.reaped(), files)
        self.assertFalse(self.s.shown("dialog"))

    def test_closing_with_a_menu(self):
        """An application does not listen while one of its menus is open: that has to go first. Only the window with the keyboard
        can have one, so the others are not given it for that."""
        text, other = self.open("text")
        files, con = self.open("files", "dock")
        self.wait_command("[con_id=%d] focus" % con)
        self.sway.menus.add(con)
        self.sway.commands.clear()
        self.s.cmd("close-window")
        self.assertEqual(self.reaped(), files)
        about = [c for c in self.sway.commands if "con_id=%d" % con in c]
        self.assertEqual(about, ['workspace "1"; [con_id=%d] focus' % con, "[con_id=%d] kill" % con])
        self.open("files", "dock")
        self.s.pump(0.3)
        self.sway.commands.clear()
        self.s.click("bar:" + text, "close")
        self.wait_command("[con_id=%d] kill" % other)
        self.assertEqual([c for c in self.sway.commands if c.startswith("workspace")], [])

    def test_closing_what_is_in_view(self):
        """The menu of an icon is about the windows in the space in view: it closes these and no others, together or not."""
        kills = lambda: sorted(int(re.search(r"\d+", c).group()) for c in self.sway.commands if c.endswith("kill"))
        cons = {"files": self.open("files")[1], "text": self.open("text", "dock")[1]}
        for id in "files-2", "files-3":
            output = self.sway.desk(id)
            cons[id] = self.sway.add("desk-" + id, "files", id)
            self.s.window(id, output=output, focus=0)
        self.s.window("files-3", space=2)
        self.s.group("text", "files", "files-2")
        self.sway.stubborn.update(cons.values())
        self.s.hold("dock", "app:files")
        self.s.click("menu", "item:4")  # two windows, a new one, keep it, close them
        self.wait_equal(kills, sorted([cons["files"], cons["files-2"]]))
        self.sway.commands.clear()
        self.s.cmd("space 2")
        self.s.hold("dock", "app:files")
        self.s.click("menu", "item:3")
        self.wait_equal(kills, [cons["files-3"]])

    def test_closing_at_once(self):
        """A window is closed before sway has said that it is there."""
        self.sway.slow = 0.5
        files, con = self.open("files")
        self.s.cmd("close-window")
        self.wait_command("[con_id=%d] kill" % con)
        self.assertEqual(self.calls("reap"), [], "only then")
        self.assertEqual(self.reaped(), files)

    def test_closing_before_it_is_known(self):
        """The same. Its place was there before the program had a window, and sway has said that nothing stands there."""
        trees = lambda: sum(c[2] for c in list(self.sway.clients.values()))
        self.s.click("library", "app:files")
        call, n = self.wait_call("open"), trees()
        self.sway.desk(call[1])
        self.s.wait(lambda: trees() > n, text="what sway has now")
        self.s.pump(0.2)
        self.sway.slow = 0.5
        con = self.comes_up(call)
        self.s.cmd("close-window")
        self.wait_command("[con_id=%d] kill" % con)
        self.assertEqual(self.calls("reap"), [], "only then")
        self.assertEqual(self.reaped(), call[1])

    def process(self):
        p = subprocess.Popen(["sleep", "1000"])
        self.processes.append(p)
        return p

    def test_a_program_that_does_not_answer(self):
        """After five seconds the user is asked; only then the process is ended, and no other one."""
        p, bystander = self.process(), self.process()
        files, con = self.open("files", pid=p.pid)
        self.open("text", "dock", pid=bystander.pid)
        self.s.window("text", focus=0)
        self.s.window("files", focus=1)
        self.sway.stubborn.add(con)
        self.s.cmd("close-window")
        self.s.pump(4.0)
        self.assertFalse(self.s.shown("dialog"))
        self.s.wait_shown("dialog")
        self.s.click("dialog", "button:0")  # wait
        self.s.pump(0.5)
        self.assertIsNone(p.poll())
        self.s.cmd("close-window")
        self.s.wait_shown("dialog")
        self.s.click("dialog", "button:1")  # end it
        self.assertEqual(p.wait(60), -9)
        self.sway.close(con)
        self.assertEqual(self.reaped(), files)
        self.assertIsNone(bystander.poll())

    def test_a_program_that_asks(self):
        """It shows a question of its own: nobody else asks, and a window that is out of sight comes back."""
        p = self.process()
        files, con = self.open("files", pid=p.pid)
        self.sway.stubborn.add(con)
        self.s.cmd("minimise")
        self.s.wait(lambda: self.s.windows[files]["min"])
        self.s.hold("dock", "app:files")
        self.s.click("menu", "item:3")
        self.wait_command("[con_id=%d] kill" % con)
        self.sway.add("desk-" + files, "files", "Save?", p.pid, dialog=True)
        self.s.wait(lambda: self.s.windows[files]["visible"], text="the window is back")
        self.s.pump(6.0)
        self.assertFalse(self.s.shown("dialog"))

    def test_a_program_that_has_asked(self):
        """The user has answered its question with "cancel", or the question has taken the place of another dialog: the program
        is all right, and the shell does not offer to end it."""
        files, con = self.open("files")
        text, other = self.open("text", "dock")
        pids = [self.sway.cons[c]["pid"] for c in (con, other)]
        self.sway.stubborn |= {con, other}
        tip = self.sway.add("desk-" + text, "text", "Tip of the day", pids[1], dialog=True)
        self.s.pump(0.3)
        self.s.cmd("close-window")
        self.s.window(text, focus=0)
        self.s.window(files, focus=1)
        self.s.cmd("close-window")
        self.wait_command("[con_id=%d] kill" % con)
        self.sway.close(tip)
        self.sway.add("desk-" + text, "text", "Save?", pids[1], dialog=True)
        self.sway.close(self.sway.add("desk-" + files, "files", "Save?", pids[0], dialog=True))
        question = self.sway.add("desk-" + files, "files", "Save?", pids[0], dialog=True)
        self.s.pump(1.5)
        self.sway.close(question)
        self.s.pump(5.0)
        self.assertFalse(self.s.shown("dialog"))

    def test_restart(self):
        """psl-shell is started again: it knows which window belongs to which application, and gives back what is empty."""
        files, _ = self.open("files", app_id="something-else")
        text, con = self.open("text", "dock")
        self.s.proc.kill()
        self.sway.close(con)
        self.restart()
        self.wait_dock(["files", "text"])
        self.s.log.clear()
        self.s.click("dock", "app:files")
        # It need not be the last one about a window: that the other one is empty is found out before this or after it.
        self.s.wait(lambda: {"id": files, "do": "raise", "from": "dock"} in self.s.sent("win"), text="it is called")
        self.assertEqual(self.reaped(), text)
        self.wait_equal(self.pairs, "files up files\n")

    def test_restart_and_a_click_at_once(self):
        """psl-shell is started again and the icon is clicked when sway has told once what is there, but is asked again because
        psl-spaced has named its windows in the meantime: the window is called, and no second one opens."""
        files, _ = self.open("files")
        before = self.connected()
        self.sway.slow = 0.6
        self.restart()
        self.connected(before)
        self.s.log.clear()
        self.s.click("dock", "app:files")
        self.s.wait(lambda: self.s.sent("win", id=files, do="raise") or self.s.sent("expect"), text="something happens")
        self.assertEqual(self.s.sent("expect"), [])
        self.assertEqual(len(self.calls("open")), 1)

    def test_sway_restarts(self):
        files, _ = self.open("files")
        self.sway.down()
        self.s.pump(0.5)
        self.assertEqual(self.calls("reap"), [], "nothing is known now")
        self.sway.up()
        self.assertEqual(self.reaped(), files)
        text, con = self.open("text", "dock")
        self.s.wait(lambda: con in self.focus_commands())
        self.wait_limit(text)

    def test_a_window_closes_while_psl_spaced_is_away(self):
        """The next psl-spaced tells only of the windows that are there: nobody says that this one has gone."""
        term, con = self.open("term")  # it stands in the dock only as long as it is open
        files, _ = self.open("files", "dock")
        self.wait_dock(["files", "text", "term"])
        self.s.wait_shown("bar:" + files)
        self.s.sock.close()
        self.sway.close(con)
        self.sway.undesk(term)
        del self.s.windows[term]
        self.s.again()
        self.s.wait_shown("bar:" + files)
        self.wait_dock(["files", "text"])
        self.assertNotIn("bar:" + term, self.s.panels)

    def connected(self, old=()):
        """psl-shell has made new connections to sway and has got the windows. Returns their sockets."""
        def ready():
            with self.sway.lock:
                now = {s: c[2] for s, c in self.sway.clients.items() if s not in old}
            return len(now) == 2 and any(now.values()) and set(now)
        return self.s.wait(ready, text="it is connected to sway")

    def both_say(self, socks, what):
        """Both connections say something. psl-shell can have hung up on the second one because of the first."""
        with self.sway.lock:
            for s in socks:
                try:
                    s.sendall(what)
                except OSError:
                    pass

    def test_rubbish(self):
        """sway says things that make no sense: psl-shell begins anew, and no window is given up because of it."""
        files, con = self.open("files")
        now = self.connected()

        def begins_anew():
            self.s.wait(lambda: not now & set(self.sway.clients), text="it has hung up")
            self.sway.rubbish = None
            return self.connected(now)
        for what in b"", b"[]", b'{"type":5}', b"\0\xff" * 100, b"[" * 5000:
            self.sway.rubbish = what
            self.sway.close(self.sway.add("1", "openxr"))
            now = begins_anew()
        for bad in b"i3-ipc\xff\xff\xff\xff\0\0\0\0", b"garbage garbage garbage":
            self.both_say(now, bad)
            now = begins_anew()
        self.assertEqual(self.calls("reap"), [])

        def closed():
            self.s.cmd("close-window")
            return self.sway.of(files) == []
        self.s.wait(closed)
        self.assertEqual(self.reaped(), files)
        # In the right form, but with nonsense in it.
        self.sway.rubbish = (b'{"type":"root","nodes":[5,null,{"nodes":[[[1]]]},'
                             b'{"type":"workspace","name":"desk-x","focus":["y"],"nodes":[{"pid":[]}]}]}')
        self.sway.close(self.sway.add("1", "openxr"))
        self.s.pump(0.3)
        self.assertEqual(self.connected(), now)

    def test_new_connection(self):
        """A window comes up in the moment in which psl-shell connects to sway: it is not missed."""
        files, _ = self.open("files")
        now = self.connected()
        self.sway.just_before = lambda: self.sway.add("desk-" + files, "text")
        self.both_say(now, b"garbage garbage garbage")
        self.assertEqual(self.wait_call("adopt")[1], "text")

    def test_crowd(self):
        """More windows than there is room for in the list: no place that has one is given back."""
        files, con = self.open("files")
        for i in range(130):
            self.sway.add("desk-" + files, "files", "Question %d" % i, self.sway.cons[con]["pid"], dialog=True)
        text, last = self.open("text", "dock")
        self.s.pump(2.5)
        self.assertEqual(self.calls("reap"), [])
        self.sway.close(last)
        self.assertEqual(self.reaped(), text)

    def test_no_place(self):
        """A program opens windows without end and no place can be made for them: others are still given back."""
        files, con = self.open("files")
        text, last = self.open("text", "dock")
        for i in range(30):
            self.sway.add("desk-" + files, "files", "More %d" % i, self.sway.cons[con]["pid"])
        done = []
        while len(done) < 24:
            self.s.wait(lambda: len(self.calls("adopt")) > len(done), text="another one after %d" % len(done))
            for call in self.calls("adopt")[len(done):]:
                self.end(call, 1)
                done.append(call)
        self.s.pump(1.0)
        self.assertEqual(len(self.calls("adopt")), 24, "it does not go on for ever")
        self.sway.close(last)
        self.assertEqual(self.reaped(), text)

    def test_names_from_outside(self):
        """Window ids and outputs become parts of commands: nothing but plain words gets there."""
        self.sway.desk("files")
        self.sway.add("desk-files", "files")
        for id in "", "a b", "x; exec bad", 'x"]', "x" * 200, "ü", "files\n":
            for output in "HEADLESS-3", "x; exec bad", "", "y" * 200:
                self.s.send("window", ("id", id or "ok"), ("output", output), ("w", 5), ("h", "x"), ("visible", 1), ("focus", 1))
                self.s.send("resize", ("id", id or "ok"), ("w", 640), ("h", 480), ("phase", "end"))
        self.s.pump(1.0)
        fine = (r"output HEADLESS-3 mode 640x480|\[con_id=\d+\] focus|floating_maximum_size \d+ x \d+|mode psl-shell; (un)?bindsym "
                r"(--no-repeat )?--inhibited Escape( exec psl-spacectl shell close-panel \|\| swaymsg -- unbindsym --inhibited Escape)?")
        self.assertTrue(all(re.fullmatch(fine, c) for c in self.sway.commands), self.sway.commands)

    def test_anything(self):
        """Much of everything in any order: it is still there and still right afterwards."""
        rnd = random.Random(5)
        apps = ["files", "text", "term"]
        for step in range(400):
            what = rnd.randrange(9)
            windows = list(self.s.windows)
            if what == 0 and len(windows) < 10:
                id = rnd.choice(apps) + "-%d" % rnd.randrange(2, 9)
                if id not in windows:
                    output = self.sway.desk(id)
                    self.sway.add("desk-" + id, rnd.choice(apps + ["", "psl-" + id]), "T%d" % step)
                    self.s.window(id, output=output, focus=rnd.randrange(2))
            elif what == 1 and windows:
                id = rnd.choice(windows)
                self.s.gone(id)
                for con in self.sway.of(id):
                    self.sway.close(con)
                self.sway.undesk(id)
            elif what == 2 and windows:
                self.s.window(rnd.choice(windows), focus=rnd.randrange(2), visible=rnd.randrange(2), min=rnd.randrange(2))
            elif what == 3 and self.sway.cons:
                self.sway.title(rnd.choice(list(self.sway.cons)), rnd.choice(["", "x" * 3000, "é\n\t", "%s%n"]))
            elif what == 4 and self.sway.cons:
                self.sway.close(rnd.choice(list(self.sway.cons)))
            elif what == 5 and windows:
                self.sway.add("desk-" + rnd.choice(windows), rnd.choice(apps), dialog=rnd.randrange(2) == 1)
            elif what == 6:
                self.s.send("hover", *rnd.choice([(), (("id", "dock"),), (("id", "dock"), ("region", "app:files")),
                                                  (("id", "no"), ("region", "no"))]))
            elif what == 7:
                self.s.cmd(rnd.choice(["minimise", "close-window", "launch files", "launch", "launch nothing", "toggle library"]))
            elif what == 8:
                for c in self.calls():
                    path = "%s/end-%s-%s" % (self.bin, c[0], c[1])
                    if not os.path.exists(path):
                        self.end(c, rnd.randrange(2))
            self.s.pump(0.01)
        self.assertIsNone(self.s.proc.poll())
        self.s.windows.clear()
        self.sway.problems.clear()

    def three(self, stubborn):
        """Three windows of one program."""
        p = self.process()
        id, con = self.open("files", pid=p.pid)
        cons = [con]
        for n in 1, 2:
            cons.append(self.sway.add("desk-" + id, "files", "Another %d" % n, p.pid))
            self.adopted(self.wait_call("adopt", n))
        if stubborn:
            self.sway.stubborn.update(cons)
        return p, cons

    def close_from_dock(self, windows):
        self.s.hold("dock", "app:files")
        self.s.wait_shown("menu")
        self.s.click("menu", "item:%d" % (windows + 2))

    def kills(self):
        return [c for c in self.sway.commands if c.endswith("kill")]

    def answered(self, asked):
        """No question is left, and so many have been asked."""
        self.s.wait(lambda: "dialog" not in self.s.panels, text="nothing else is asked")
        self.assertEqual(len(self.s.sent("show", id="dialog")), asked)

    def test_closes_after_all(self):
        """The window goes while the user is asked about it: the question goes as well."""
        files, con = self.open("files")
        self.sway.stubborn.add(con)
        self.s.cmd("close-window")
        self.s.wait_shown("dialog", 7)
        self.s.pump(0.2)
        self.sway.close(con)
        self.s.wait_hidden("dialog", 2)
        self.assertEqual(self.reaped(), files)
        self.answered(1)

    def test_a_dialog_stays(self):
        """The file manager is closed in the middle of a copy: the progress takes its place, and nobody asks whether it is to be ended."""
        files, con = self.open("files")
        progress = self.sway.add("desk-" + files, "files", "Progress", self.sway.cons[con]["pid"], dialog=True, size=(450, 108))
        self.s.pump(0.3)
        self.assertTrue(self.sway.cons[progress]["dialog"])
        self.s.cmd("close-window")
        self.s.wait(lambda: con not in self.sway.cons, text="the window to close")
        self.s.wait(lambda: not self.sway.cons[progress]["dialog"], text="the progress to take the place")
        self.s.pump(5.5)
        self.answered(0)
        self.assertEqual([c[0] for c in self.calls()], ["open"])
        self.sway.close(progress)
        self.assertEqual(self.reaped(), files)

    def test_program_with_three_windows(self):
        """All three do not close. The program is ended at the first question, and the other two are about nothing."""
        p, cons = self.three(True)
        for w in list(self.s.windows):
            self.s.click("bar:" + w, "close")
        self.s.wait_shown("dialog", 7)
        self.s.pump(0.5)  # all three have asked by now
        self.s.click("dialog", "button:1")
        self.assertEqual(p.wait(60), -9)
        for con in cons:
            self.sway.close(con)
        self.s.pump(1.5)
        self.answered(1)

    def two_questions(self):
        """Two programs that do not close. Returns their numbers in sway; the first one is asked about first."""
        a, con_a = self.open("files")
        b, con_b = self.open("text", "dock")
        self.sway.stubborn.update((con_a, con_b))
        self.s.click("bar:" + a, "close")
        self.s.click("bar:" + b, "close")
        return con_a, con_b

    def test_waiting_question(self):
        """The first question stays, the one behind it is about a window that is gone."""
        con_a, con_b = self.two_questions()
        self.s.wait_shown("dialog", 7)
        self.s.pump(0.5)
        self.sway.close(con_b)
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("dialog"))
        self.s.click("dialog", "button:0")
        self.answered(1)

    def test_next_question(self):
        """The first question is taken back before psl-spaced has said that it is there, and it says so late."""
        con_a, con_b = self.two_questions()
        real, first = self.s._on_show, []

        def slow(m, pairs, fds):
            if m["id"] == "dialog" and not first:
                first.append(1)
                self.sway.close(con_a)
                time.sleep(0.8)  # meanwhile the second question is asked
            real(m, pairs, fds)
        self.s._on_show = slow
        self.s.wait(lambda: first, 8)
        self.s.pump(1.0)
        self.assertTrue(self.s.shown("dialog"), "the second question waits for its answer")
        self.s.click("dialog", "button:0")
        self.answered(2)

    def test_question_put_away(self):
        """psl-spacectl shell close dialog: counts as no answer, and the next one comes."""
        self.two_questions()
        self.s.wait_shown("dialog", 7)
        self.s.pump(0.5)
        self.s.cmd("close dialog")
        self.s.wait_hidden("dialog", 1)
        self.s.wait(lambda: len(self.s.sent("show", id="dialog")) == 2 and self.s.shown("dialog"), text="the second one")
        self.s.cmd("close dialog")
        self.answered(2)

    def test_questions_without_sway(self):
        self.two_questions()
        self.s.wait_shown("dialog", 7)
        self.s.pump(0.5)
        self.sway.down()
        self.s.pump(0.5)
        self.sway.up()
        self.answered(1)  # all windows went with sway

    def test_close_three(self):
        """9.7: closing three windows at once from the dock is asked for."""
        self.three(False)
        self.close_from_dock(3)
        self.s.wait_shown("dialog", 2)
        self.s.click("dialog", "button:0")
        self.answered(1)
        self.assertEqual(self.kills(), [])
        self.close_from_dock(3)
        self.s.wait_shown("dialog", 2)
        self.s.click("dialog", "button:1")
        self.s.wait(lambda: len(self.kills()) == 3, text="all are asked to close")

    def test_close_two(self):
        id, con = self.open("files")
        self.sway.add("desk-" + id, "files", "Another", self.sway.cons[con]["pid"])
        self.adopted(self.wait_call("adopt"))
        self.close_from_dock(2)
        self.s.wait(lambda: len(self.kills()) == 2, text="both are asked to close")
        self.assertEqual(self.s.sent("show", id="dialog"), [])


class Told(WithSway):
    """What psl-spaced cannot find out about a window by itself, and what the shell knows better than the .desktop file (4.5, 10.3)"""
    conf = "dock=files,text\nsizes=psl-settings=1000x700,netsurf=1100x700,text=5000x900,huge=99999x5\n"
    launcher = "huge|4000x3000|0.5|args\nterm|640x480|0.5|args\n"

    def prepare(self):
        super().prepare()
        self.app("psl-settings", desktop("Settings"))
        self.app("netsurf", desktop("NetSurf", "/usr/bin/netsurf %u", StartupWMClass="NetSurf-bin"))
        self.lib = self.dir + "/our scripts"
        write(self.lib + "/psl-browser", ARGS, 0o755)
        self.env["PSL_DESKTOP_LIB"] = self.lib

    def loaded(self, *names):
        """The number of a process with these files in its memory, as libraries are"""
        for name in names:
            write(self.dir + "/lib/" + name, bytes(4096))
        p = subprocess.Popen([sys.executable, "-c", "import mmap, sys, time\nfiles = [open(f, 'rb') for f in sys.argv[1:]]\n"
                              "all = [mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ) for f in files]\ntime.sleep(1000)"]
                             + [self.dir + "/lib/" + name for name in names])
        self.processes.append(p)

        def there():
            with open("/proc/%d/maps" % p.pid) as f:
                text = f.read()
            return all("/lib/" + name in text for name in names)
        self.s.wait(there, text="it has them")
        return p.pid

    def laws(self, id):
        return [m["law"] for m in self.s.sent("win", id=id, do="scroll")]

    def test_how_they_scroll(self):
        """By what is loaded into the program. It is said once, and nothing about one that is like most."""
        want = {}
        for app, names, laws in (("files", ["libgtk-3.so.0.2404.32"], ["gtk3"]),
                                 ("netsurf", ["netsurf-gtk3", "libgtk-3.so.0"], ["netsurf"]),
                                 ("text", ["libgtk-4.so.1", "not-libgtk-3.so.0"], [])):
            self.s.cmd("launch " + app)
            call = self.wait_call("open", len(want) + 1)
            self.comes_up(call, pid=self.loaded(*names))
            want[call[1]] = laws
            self.s.pump(0.3)
        self.s.window("files", w=1000)
        self.sway.title(self.sway.of("files")[0], "Another title")
        self.s.pump(0.5)
        self.assertEqual({id: self.laws(id) for id in want}, want)
        # psl-spaced is another one: it knows nothing any more.
        self.s.log.clear()
        self.s.again()
        self.s.wait_shown("dock")
        self.s.pump(1.0)
        self.assertEqual({id: self.laws(id) for id in want}, want)

    def test_another_program_in_the_same_place(self):
        """The first window was a picture of a program that is starting; the real one belongs to something else."""
        id, con = self.open("files", pid=self.loaded("libgtk-3.so.0"))
        self.s.wait(lambda: self.laws(id) == ["gtk3"])
        self.sway.close(con)
        self.sway.add("desk-" + id, "files", pid=self.loaded("libc.so.6"))
        self.s.wait(lambda: self.laws(id) == ["gtk3", "none"])
        self.s.pump(0.3)
        self.assertEqual(self.laws(id), ["gtk3", "none"])

    def test_how_a_dialog_scrolls(self):
        """By its own size. Where it is is said again when that has changed, and when it has gone; of several it is the last one."""
        id, _ = self.open("files", pid=self.loaded("libgtk-3.so.0"))
        inside = lambda id: [(m["law"], m.get("in")) for m in self.s.sent("win", id=id, do="scroll")]
        want = []

        def says(place):
            want.append(("gtk3", place))
            self.wait_equal(lambda: inside(id), want)
        says(None)
        dialog = self.sway.add("desk-" + id, "files", "Open File", dialog=True)
        says("320,120,640,480")
        question = self.sway.add("desk-" + id, "files", "Replace it?", dialog=True, size=(300, 100))
        says("490,310,300,100")
        self.sway.close(question)
        says("320,120,640,480")
        with self.sway.lock:
            self.sway.cons[dialog]["at"] = (20, 40)  # pulled away by the user, and sway tells nobody
        says("20,40,640,480")
        self.s.log.clear()
        del want[:]
        self.s.again()  # another psl-spaced has to hear it as well, once
        says("20,40,640,480")
        self.sway.close(dialog)
        says(None)
        # Nobody knows how the dialogs of another toolkit scroll, no more than its windows.
        other, _ = self.open("text", "dock", 2)
        self.sway.add("desk-" + other, "text", "Open", dialog=True)
        self.s.pump(1.5)
        self.assertEqual(inside(other), [])

    def test_first_sizes(self):
        """The largest there is, the ones the shell knows, the last one the user gave; and nothing that makes no sense"""
        for n, (app, size) in enumerate((("psl-settings", "900x600"), ("netsurf", "1100x700"), ("text", "2700x900"), ("files", "1280x720"),
                                         ("huge", "2700x1800"), ("term", "640x480"))):
            self.s.cmd("launch " + app)
            self.assertEqual(self.wait_call("open", n + 1)[1:3], [app, size])

    def test_settings_keep_their_size(self):
        self.s.click("library", "app:psl-settings")
        call = self.wait_call("open")
        self.comes_up(call)
        self.open("files", "dock", 2)
        fixed = lambda: [m["id"] for m in self.s.sent("win", do="fixed")]
        self.s.wait(lambda: fixed() == ["psl-settings"])
        self.s.send("resize", ("id", "psl-settings"), ("w", 1200), ("h", 700), ("phase", "end"))
        self.s.send("resize", ("id", "files"), ("w", 1200), ("h", 700), ("phase", "end"))
        self.wait_setting("sizes", self.conf.split("sizes=")[1].strip() + ",files=1200x700")
        self.assertEqual(fixed(), ["psl-settings"], "once is enough")
        self.s.log.clear()
        self.s.again()
        self.s.wait(lambda: fixed() == ["psl-settings"], text="another psl-spaced has to hear it as well")

    def test_never_too_large(self):
        id, _ = self.open("files")
        output = self.sway.desks["desk-" + id]
        self.s.send("resize", ("id", id), ("w", 2900), ("h", 1700), ("phase", "move"))
        self.wait_equal(lambda: self.sway.modes.get(output), (2700, 1700))
        self.s.send("resize", ("id", id), ("w", 2600), ("h", 1900), ("phase", "end"))
        self.wait_equal(lambda: self.sway.modes.get(output), (2600, 1800))
        self.s.wait(lambda: self.settings().get("sizes", "").endswith(",files=2600x1800"), text="the same is kept")

    def test_a_page_that_another_program_opens(self):
        """The window belongs to the browser, though its .desktop file names those of an older edition. So does the user's own."""
        files, _ = self.open("files")
        page = self.sway.add("desk-" + files, "netsurf-gtk3", "A page")
        call = self.wait_call("adopt")
        self.assertEqual(call[1:], ["netsurf", "1100x700", str(page)])
        self.adopted(call)
        self.wait_dock(["files", "text", "netsurf"])
        self.app("netsurf", desktop("Mine", "/usr/bin/netsurf --private %u", StartupWMClass="NetSurf-bin"), own=True)
        self.app("some", desktop("Some"))
        self.s.cmd("open library")
        self.s.wait(lambda: "some" in self.page(), text="the list is read again")
        self.sway.add("desk-" + files, "netsurf-gtk3", "Another")
        self.assertEqual(self.wait_call("adopt", 2)[1], "netsurf-2")

    def test_browser(self):
        """It is started with our script, unless that is not there or the user has another command."""
        self.app("mine", desktop("Mine"))
        self.s.click("library", "app:netsurf")
        call = self.wait_call("open")
        self.assertEqual((call[1], self.words(call[4])), ("netsurf", []))
        self.assertIn("our scripts/psl-browser", call[4])
        self.end(call, 1)
        os.chmod(self.lib + "/psl-browser", 0o644)
        self.app("more", desktop("More"))
        self.s.wait(lambda: "more" in self.page(), text="the list is read again")
        self.s.click("library", "app:netsurf")
        call = self.wait_call("open", 2)
        self.assertEqual(call[4], "/usr/bin/netsurf")
        self.end(call, 1)
        os.chmod(self.lib + "/psl-browser", 0o755)
        self.app("netsurf", desktop("NetSurf", "/usr/bin/netsurf --private %u"), own=True)
        self.app("some", desktop("Some"))
        self.s.wait(lambda: "some" in self.page(), text="the list is read again")
        self.s.click("library", "app:netsurf")
        self.assertEqual(self.wait_call("open", 3)[4], "/usr/bin/netsurf --private")

    def test_terminal(self):
        """The terminal and what runs in one are started with our script, unless that is not there or the user has another command."""
        write(self.lib + "/psl-terminal", ARGS, 0o755)
        self.app("foot", desktop("Foot", "foot"))
        self.app("top", desktop("Top", "top -d 1", Terminal="true", Path="/tmp"))
        in_it = ["--app-id", "%APPID%", "-T", "Top", "-e", "top", "-d", "1"]

        def opened(n, app):
            self.s.click("library", "app:" + app)
            call = self.wait_call("open", n)
            self.assertEqual(call[:4], ["open", app, "1280x720", "--"])
            self.end(call, 1)
            return call[4]
        self.s.wait(lambda: "foot" in self.page() and "top" in self.page(), text="the list is read again")
        command = opened(1, "foot")
        self.assertIn("our scripts/psl-terminal", command)
        self.assertEqual(self.words(command), [])
        command = opened(2, "top")
        self.assertTrue(command.startswith("env -C /tmp '" + self.lib + "/psl-terminal' --app-id"), command)
        self.assertEqual(self.words(command), in_it)
        self.app("foot", desktop("Foot", "foot --fullscreen"), own=True)
        os.unlink(self.lib + "/psl-terminal")
        self.app("mine", desktop("Mine"))
        self.s.wait(lambda: "mine" in self.page(), text="the list is read again")
        self.assertEqual(opened(3, "foot"), "foot --fullscreen")
        command = opened(4, "top")
        self.assertTrue(command.startswith("env -C /tmp foot --app-id"), command)
        self.assertEqual(self.words(command), in_it)


class Keys(WithSway):
    """What the keys of a real keyboard do (10.4). Esc closes a panel, and belongs to the applications as long as there is none."""
    BOUND = {("psl-shell", "--inhibited Escape"): "exec psl-spacectl shell close-panel || swaymsg -- unbindsym --inhibited Escape"}

    def wait_escape(self, closes):
        self.s.wait(lambda: self.sway.bound == (self.BOUND if closes else {}), text=lambda: "Esc %s; bound: %s" % (closes, self.sway.bound))

    def test_escape(self):
        self.wait_escape(True)  # for the library
        for panel in "control", "tasks", "notes", "spaces", "library":
            for close in (lambda: self.s.cmd("close-panel"), lambda: self.s.click(panel, "close"), lambda: self.s.hide(panel, "window")):
                self.s.cmd("open " + panel)
                self.s.wait_shown(panel)
                self.wait_escape(True)
                close()
                self.s.wait_hidden(panel)
                self.wait_escape(False)
        n = len(self.s.log)
        self.s.cmd("close-panel")
        self.s.pump(0.3)
        self.assertEqual(self.s.log[n:], [], "there is nothing to close")
        # One takes the place of the other: that is the same for this key, also when the word that the one has gone comes alone.
        self.s.cmd("open control")
        self.wait_escape(True)
        n, update = len(self.sway.commands), self.s._update

        def slowly(why):
            update(why)
            if why == "replaced":
                time.sleep(0.2)
        self.s._update = slowly
        self.s.cmd("open notes")
        self.s.wait_shown("notes")
        self.s.pump(0.3)
        self.s._update = update
        self.assertEqual([c for c in self.sway.commands[n:] if "Escape" in c], [])
        # Nobody sees it while the user looks at the room, and it is not on its way either.
        self.s.look_at_the_room(True)
        self.wait_escape(False)
        self.s.look_at_the_room(False)
        self.s.wait_shown("notes")
        self.wait_escape(True)
        self.s.cmd("close-panel")
        self.s.wait_hidden("notes")
        self.assertNotIn("Could not find", self.s.output(), "it is not worth a line that nothing was bound before the first panel")

    def test_escape_while_a_text_is_typed(self):
        """In a dialog it belongs to that."""
        self.s.cmd("open spaces")
        self.s.click("spaces", "more:2")
        self.s.wait_shown("menu")
        self.wait_escape(True)
        self.s.click("menu", "item:0")
        self.s.wait_shown("dialog")
        self.wait_escape(False)
        self.s.cmd("close-panel")
        self.s.pump(0.3)
        self.assertTrue(self.s.shown("spaces") and self.s.shown("dialog"))
        self.s.click("dialog", "button:0")
        self.s.wait_hidden("dialog")
        self.wait_escape(True)

    def test_escape_behind_a_question(self):
        """Nothing behind it can be reached, so nothing there is closed. And it is not for the applications."""
        self.s.cmd("open notes")
        self.s.wait_shown("notes")
        self.s.cmd("power")
        self.s.wait_shown("power")
        self.s.pump(0.3)
        self.wait_escape(True)
        self.s.cmd("close-panel")
        self.s.pump(0.3)
        self.assertTrue(self.s.shown("notes") and self.s.shown("power"))
        self.s.click("power", "close")
        self.s.wait_hidden("power")
        self.s.cmd("close-panel")
        self.s.wait_hidden("notes")
        self.wait_escape(False)

    def test_escape_after_the_configuration_was_read(self):
        """sway forgets what was bound while it ran."""
        self.wait_escape(True)
        self.sway.reload()
        self.wait_escape(True)
        self.s.cmd("close-panel")
        self.wait_escape(False)
        n = len(self.sway.commands)
        self.sway.reload()
        self.s.pump(0.5)
        self.assertEqual(self.sway.bound, {})
        self.assertGreater(len(self.sway.commands), n)

    def test_escape_after_a_crash(self):
        """psl-shell ends while a panel is open. The next one gives the key back."""
        self.open("files")
        self.s.cmd("open control")
        self.s.wait_shown("control")
        self.wait_escape(True)
        self.restart()
        self.wait_escape(False)
        self.s.pump(0.5)
        self.assertEqual(self.sway.bound, {})

    def test_escape_without_psl_spaced(self):
        """Nothing can be seen then. When there is another one, the panel is there again."""
        self.wait_escape(True)
        self.s.sock.close()
        patience = Patience(10)
        while self.sway.bound and not patience.over():
            time.sleep(0.02)
        self.assertEqual(self.sway.bound, {})
        self.s.panels.clear()
        self.s.accept()
        self.s.wait_shown("library")
        self.wait_escape(True)

    def test_escape_without_sway(self):
        """Another sway has never heard of it."""
        self.wait_escape(True)
        self.sway.down()
        self.sway.bound = {}
        self.s.pump(0.5)
        self.sway.up()
        self.wait_escape(True)

    def test_only(self):
        """The window with the focus alone, and back; not behind an open panel, where nobody would see it."""
        files, _ = self.open("files")
        text, _ = self.open("text", "dock")
        did = lambda: [(m["id"], m["do"]) for m in self.s.sent("win") if m["do"] in ("only", "unonly")]
        self.s.cmd("only")
        self.wait_equal(did, [(text, "only")])
        self.s.cmd("only")
        self.wait_equal(did, [(text, "only"), (text, "unonly")])
        self.s.cmd("open control")
        self.s.wait_shown("control")
        self.s.cmd("only")
        self.s.pump(0.3)
        self.assertEqual(len(did()), 2)
        self.s.cmd("close-panel")
        self.s.wait_hidden("control")
        # The other one of its group is the one that is said to be alone.
        self.s.group(files, text)
        self.s.window(files, only=1)
        self.s.cmd("only")
        self.wait_equal(lambda: did()[2:], [(files, "unonly")])
        self.s.windows[files].update(visible=0, min=1)
        self.s.window(text, visible=0, min=1, focus=0)
        self.s.window(files)
        self.s.cmd("only")
        self.s.pump(0.3)
        self.assertEqual(len(did()), 3, "no window has the focus")

    def test_dock(self):
        self.s.cmd("dock")
        self.wait_last("do", {"name": "dock"})


class Many(Case):
    """As many windows as there can be"""

    def prepare(self):
        self.ids = ["app-%d" % i for i in range(16)]
        for id in self.ids:
            self.app(id, desktop(id))
        self.sway = FakeSway(self.runtime + "/sway-ipc.sock")

    def tearDown(self):
        self.sway.stop()
        super().tearDown()

    def test_all_at_once(self):
        """All are closed, and as many are opened before psl-desktopctl is through with the first: the end of every call counts"""
        old = ["old-%d" % i for i in range(16)]
        for id in old:
            output = self.sway.desk(id)
            self.sway.add("desk-" + id, "old")
            self.s.window(id, output=output, focus=0)
        self.s.pump(0.5)
        for id in old:
            self.sway.close(self.sway.of(id)[0])
        self.s.wait(lambda: len(self.calls("reap")) == 16, 20, "all places are given back")
        for id in old:
            self.s.gone(id)
        for n in 16, 32:
            for id in self.ids:
                self.s.cmd("launch " + id)
            self.s.wait(lambda: len(self.calls("open")) == n, 10, "%d applications are opened; calls: %s" % (n, self.calls("open")))
            for call in self.calls("reap" if n == 16 else "nothing") + self.calls("open")[n - 16:]:
                self.end(call, call[0] == "open")
            self.s.pump(1.0)  # none of them has come up: each can be tried again


class PanelNames(Case):
    """psl-spaced has one set of names for windows and panels: an application called like a panel gets a number."""
    panels = ("library dock control tasks notes popup menu dialog power toast volume immersion corner cursor palm keyboard keyboard-call "
              "tip").split()

    def prepare(self):
        for id in self.panels:
            self.app(id, desktop(id.title()))

    def test_all(self):
        for n, id in enumerate(self.panels):
            self.s.cmd("launch " + id)
            call = self.wait_call("open", n + 1)
            self.assertEqual(call[1], id + "-2")
            self.end(call, 1)
            self.s.pump(0.1)

    def test_two_windows(self):
        """The application is found again, and a second window gets the next number."""
        self.s.cmd("launch notes")
        a = self.wait_call("open")
        self.comes_up(a)
        self.s.pump(0.3)
        self.assertIn("app:notes", self.s.panels["dock"].regions)
        self.s.click("dock", "app:notes")
        self.wait_last("win", {"id": a[1], "do": "raise", "from": "dock"})
        self.s.hold("dock", "app:notes")
        self.s.click("menu", "item:1")
        self.assertEqual((a[1], self.wait_call("open", 2)[1]), ("notes-2", "notes-3"))
        self.comes_up(self.calls("open")[1])
        self.restart()
        self.s.wait(lambda: "app:notes" in self.s.panels["dock"].regions, text="known after a restart as well")


if __name__ == "__main__":
    unittest.main()
