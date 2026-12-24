# SPDX-License-Identifier: BSL-1.0
"""psl-shell: applications, windows, the library and the dock. fakespaced.py stands in for psl-spaced, a small script
for psl-desktopctl, a thread for sway; the .desktop files, launcher.conf and icons are made up.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_apps.py [-v] [name of a test]

Contract: desktop/docs/05-shell.md 3.4, 7, 9.1, 9.2 and 10.
"""
import json, os, random, re, select, shutil, socket, struct, subprocess, sys, tempfile, threading, time, unittest, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import Shell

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
    windows that do not close when they are asked to. A window "openxr" on workspace 1 is the picture for the headset."""

    def __init__(self, path):
        super().__init__(daemon=True)
        self.path, self.lock = path, threading.RLock()
        self.desks = {"1": "HEADLESS-1"}  # workspace -> output
        self.views = {}  # output -> the workspace in view, when it is not the only one
        self.in_front = None  # the window in full screen on the headset's screen
        self.modes = {}  # output -> what it was set to
        self.cons, self.used, self.stubborn = {}, [], set()  # used: the ones that had the keyboard, the last one first
        self.commands, self.problems = [], []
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
        """It has crashed: every window is gone with it."""
        with self.lock:
            for s in [self.server] + list(self.clients):
                s.close()
            os.unlink(self.path)
            self.clients, self.server = {}, None
            self.desks, self.cons, self.used = {"1": "HEADLESS-1"}, {}, []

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
                ok = self.command(text)
                self.say(s, 0, [{"success": True}] if ok else [{"success": False, "error": "No matching node."}])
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

    def event(self, change, con=None, kind=3):
        what = {"change": change}
        if con:
            what["container"] = self.node(con)
        for s in [s for s, c in self.clients.items() if c[1]]:
            try:
                self.say(s, 0x80000000 + kind, what)
            except OSError:
                pass  # psl-shell has gone

    def command(self, text):
        return all([self.command1(one) for one in text.split("; ")])

    def command1(self, text):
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
            if con and m.group(2) == "kill" and con["id"] not in self.stubborn:
                self.close(con["id"])
            elif con and m.group(2) == "focus":
                self.touch(con["id"])
            elif con and m.group(3):
                self.move(con["id"], m.group(3))
            return bool(con)
        if text == 'workspace "1"':
            self.resting = True
            return True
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

    def add(self, desk, app_id, title="", pid=None, dialog=False, size=(640, 480)):
        """A window appears. No process has such a number as pid: whatever goes wrong, nothing is killed."""
        with self.lock:
            self.next += 1
            self.cons[self.next] = {"id": self.next, "pid": pid or 2 ** 22 + self.next, "app_id": app_id, "name": title, "workspace": desk,
                                    "dialog": dialog, "size": size}
            self.used.append(self.next)
            self.event("new", self.cons[self.next])
            return self.next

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
            self.used.remove(id)
            self.used.insert(0, id)
            self.resting = False
            self.event("focus", self.cons[id])

    def title(self, id, text):
        with self.lock:
            self.cons[id]["name"] = text
            self.event("title", self.cons[id])

    def of(self, id):
        """The windows in the place of this window."""
        with self.lock:
            return [c["id"] for c in self.cons.values() if c["workspace"] == "desk-" + id]

    def node(self, c):
        return {"id": c["id"], "type": "floating_con" if c["dialog"] else "con", "pid": c["pid"], "app_id": c["app_id"], "name": c["name"],
                "rect": {"x": 40, "y": 30, "width": c["size"][0], "height": c["size"][1]},
                "focused": self.used[:1] == [c["id"]] and not self.resting, "nodes": [], "floating_nodes": [], "focus": []}

    def tree(self):
        if self.rubbish is not None:
            return self.rubbish
        root, outputs = {"id": 1, "type": "root", "name": "root", "nodes": []}, {}
        for i, (desk, output) in enumerate(self.desks.items()):
            cons = [c for c in self.cons.values() if c["workspace"] == desk]
            if output not in outputs:
                outputs[output] = {"id": 2000 + i, "type": "output", "name": output, "current_workspace": self.views.get(output, desk), "nodes": []}
                root["nodes"].append(outputs[output])
            outputs[output]["nodes"].append({
                "id": 3000 + i, "type": "workspace", "name": desk, "focused": False, "nodes": [self.node(c) for c in cons if not c["dialog"]],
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
        end = time.monotonic() + timeout
        while get() != want and time.monotonic() < end:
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
        end, quiet, last = time.monotonic() + timeout, 0.0, 0
        while quiet < seconds:
            self.assertLess(time.monotonic(), end, "it goes on: %s" % self.s.drawn[-8:])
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
            output = self.sway.desks.get("desk-" + id) or self.sway.desk(id)
            con = self.sway.add("desk-" + id, more.pop("app_id", "psl-" + id), title, **more)
        self.shown_window(id, output, int(w), int(h))
        self.end(call)
        return con

    def shown_window(self, id, output, w=1280, h=800):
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
            self.assertEqual(call[:4], ["open", id, "1280x800", "--"])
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
        self.assertEqual(call, ["open", "one", "1280x800", "--", "args"])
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

    def test_pins(self):
        dock = self.s.panels["dock"]
        self.assertEqual((dock.kind, dock.w, dock.h), ("dock", 420, 148))
        self.assertEqual(sorted(k for k in dock.regions if ":" not in k), ["library", "notes", "plate", "spaces", "status", "tasks"])
        self.assertEqual(list(dock.regions)[0], "plate", "it is below everything else")
        self.assertEqual(dock.regions["plate"].kind, "move")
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
        self.assertEqual((menu.parent, menu.at[2]), ("dock", "above"))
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
        self.s.look("dock", "app:a")
        self.s.wait_shown("tip", 3)
        self.assertEqual(self.s.panels["tip"].parent, "dock")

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
        self.assertEqual(box("close"), (532, 716, 64, 64))
        self.assertEqual(p.regions["grid"].kind, "scroll")
        for r in p.regions.values():
            self.assertTrue(r.w >= 56 and r.h >= 48, r.name)
        self.assertTrue(148 <= p.regions["status"].y and p.regions["status"].y + p.regions["status"].h <= 204)

    def test_pages(self):
        self.assertEqual(self.page(), self.names(0, 15))
        p = self.s.panels["library"]
        self.assertNotIn("prev", p.regions)
        self.s.click("library", "next")
        self.wait_page(self.names(15, 30))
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
        r, where = self.s._press("library", "app:n00")
        say = lambda phase, dx: self.s.send("drag", ("id", "library"), ("region", "app:n00"), ("phase", phase), ("x", r.mid[0] + dx),
                                            ("y", r.mid[1]), ("dx", float(dx)), ("dy", 0.0), ("held", 0))
        say("begin", 0)
        n = len(self.s.drawn)
        say("move", -60)
        # Row 273 is the middle of the first icons: all of it moves by 60 pixels.
        row = lambda p, a, b: p[2][(273 * p[0] + a) * 4:(273 * p[0] + b) * 4]
        self.wait_equal(lambda: row(self.picture("library"), 340, 700) == row(rest, 400, 760), True)
        self.assertLess(max(area for p, area in self.s.drawn[n:] if p == "library"), 1128 * 520, "the rest is not drawn again")
        say("end", -60)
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


class Sway(Case):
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
        self.s.wait(lambda: text in self.sway.commands, text="command %s; there were %s" % (text, self.sway.commands))

    def focus_commands(self):
        return [int(re.search(r"\d+", c).group()) for c in self.sway.commands if c.endswith("focus")]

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

    def test_second_window(self):
        """Another ordinary window of an application gets a place of its own, a dialog does not."""
        id, con = self.open("files")
        pid = self.sway.cons[con]["pid"]
        self.sway.add("desk-" + id, "files", "Really?", pid, dialog=True)
        self.s.pump(0.6)
        self.assertEqual(self.calls("adopt"), [])
        second = self.sway.add("desk-" + id, "files", "Another", pid)
        call = self.wait_call("adopt")
        self.assertEqual(call, ["adopt", "files-2", "1280x800", str(second)])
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

    def adopted(self, call):
        output = self.sway.desk(call[1])
        self.sway.move(int(call[3]), "desk-" + call[1])
        self.shown_window(call[1], output)
        self.end(call)
        self.s.pump(0.3)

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
        # Over the window of another program it can be seen: that may be a dialog that a service shows for it.
        self.sway.add("desk-" + files, "portal", "Open a file", dialog=True)
        self.s.pump(0.6)
        self.assertEqual(len(self.calls("adopt")), 1)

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
        self.assertEqual(p.wait(5), -9)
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
        self.s.click("dock", "app:files")
        self.wait_last("win", {"id": files, "do": "raise", "from": "dock"})
        self.assertEqual(self.reaped(), text)
        self.wait_equal(self.pairs, "files up files\n")

    def test_sway_restarts(self):
        files, _ = self.open("files")
        self.sway.down()
        self.s.pump(0.5)
        self.assertEqual(self.calls("reap"), [], "nothing is known now")
        self.sway.up()
        self.assertEqual(self.reaped(), files)
        text, con = self.open("text", "dock")
        self.s.wait(lambda: con in self.focus_commands())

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
        self.assertTrue(all(re.fullmatch(r"output HEADLESS-3 mode 640x480|\[con_id=\d+\] focus", c) for c in self.sway.commands), self.sway.commands)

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

    def test_program_with_three_windows(self):
        """All three do not close. The program is ended at the first question, and the other two are about nothing."""
        p, cons = self.three(True)
        for w in list(self.s.windows):
            self.s.click("bar:" + w, "close")
        self.s.wait_shown("dialog", 7)
        self.s.pump(0.5)  # all three have asked by now
        self.s.click("dialog", "button:1")
        self.assertEqual(p.wait(5), -9)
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
    panels = "library dock control tasks notes popup menu dialog power toast volume immersion corner cursor palm keyboard tip".split()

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
