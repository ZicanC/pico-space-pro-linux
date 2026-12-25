# SPDX-License-Identifier: BSL-1.0
"""Stands in for psl-spaced, so that psl-shell can be tested without OpenXR, Monado and sway.

It listens on the shell socket, keeps what psl-shell sends (panels, their regions, their canvases), answers as
psl-spaced does, and lets a test act as the user: look at a region, click it, hold it, drag it. The rules for what is
visible are only as good as the tests need them (one exclusive panel at a time, attached panels follow their parent, only
the windows of one space, less while it is locked); the real rules are in shell_core.c and have their own tests.

    with Shell("/path/to/psl-shell", env={...}) as s:
        s.wait_shown("dock")
        s.click("dock", "library")
        s.wait_shown("library")
        s.png("library", "/out/library.png")

Python 3.9 or newer, standard library only. Protocol: desktop/docs/05-shell.md 8.
"""
import mmap, os, re, select, shutil, socket, struct, subprocess, tempfile, time, zlib

EXCLUSIVE = ("library", "control", "tasks", "notes", "spaces")
MODAL = ("dialog", "power", "pin")
ATTACHED = ("bar", "menu", "tip")
OVER = EXCLUSIVE + ("menu", "tip")  # closed when the space changes
ALWAYS = ("power", "volume", "immersion", "toast", "cursor")  # to be seen in every mode, a toast only when it says so
MODES = ("open", "shut", "setup")
IN_ROOM = ("toast", "palm")  # to be seen also while the user looks at the room
NOWHERE = dict(space=0, host="", seat=0, stacked=0)  # a window in a space without a number, by itself


def encode(verb, *pairs):
    """encode("click", ("id", "dock"), ("x", 3.5)) -> one packet"""
    out = [verb]
    for k, v in pairs:
        if isinstance(v, bool):
            v = int(v)
        if isinstance(v, float):
            v = "%.10g" % v
        out.append("%s=%s" % (k, re.sub(rb"[^!-$&-<>-~]", lambda m: b"%%%02X" % m.group()[0], str(v).encode()).decode()))
    return " ".join(out).encode()


def decode(data):
    """One packet -> (verb, [(key, value)])"""
    words = data.decode("ascii").split(" ")
    pairs = []
    for w in words[1:]:
        k, _, v = w.partition("=")
        pairs.append((k, re.sub(rb"%([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), v.encode()).decode()))
    return words[0], pairs


def png_read(path):
    """(width, height, rows of RGB or RGBA) of a PNG with 8 bits"""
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
    assert bits == 8 and color in (2, 6), (bits, color)
    k = 3 if color == 2 else 4
    raw, rows, last = zlib.decompress(idat), [], bytes(k * w)
    for y in range(h):
        kind, line = raw[y * (k * w + 1)], bytearray(raw[y * (k * w + 1) + 1:(y + 1) * (k * w + 1)])
        for x in range(k * w):
            a, b, c = line[x - k] if x >= k else 0, last[x], last[x - k] if x >= k else 0
            paeth = min((abs(b - c), 0, a), (abs(a - c), 1, b), (abs(a + b - 2 * c), 2, c))[2]
            line[x] = (line[x] + (0, a, b, (a + b) // 2, paeth)[kind]) & 255
        rows.append(bytes(line))
        last = line
    return w, h, rows


class Patience:
    """So many seconds to wait. A machine with too much to do may stand still for a while, and then nobody gets anything done:
    of a longer pause only a tenth of a second counts."""
    def __init__(self, seconds):
        self.left, self.last = seconds, time.monotonic()

    def over(self):
        now = time.monotonic()
        self.left -= min(now - self.last, 0.1)
        self.last = now
        return self.left < 0


class Region:
    def __init__(self, text):
        self.name, self.kind, box = text.rsplit(":", 2)
        self.x, self.y, self.w, self.h = (float(v) for v in box.split(","))
        self.mid = (self.x + self.w / 2, self.y + self.h / 2)


class Panel:
    def __init__(self, id):
        self.id, self.kind = id, ""
        self.w = self.h = 0.0
        self.scale = 1
        self.map = None
        self.picture = b""  # what has been taken from there
        self.regions = {}
        self.commits = 0
        self.wanted = self.shown = False
        self.always = False  # a toast that everybody may read
        self.parent = None
        self.at = None  # (x, y, align, lift)
        self.shown_from = None


class Shell:
    def __init__(self, exe, env=None, scale=1, args=(), start=True):
        self.dir = tempfile.mkdtemp(prefix="fakespaced-")
        self.path = os.path.join(self.dir, "shell.sock")
        self.exe, self.args, self.scale = exe, list(args), scale
        self.env = dict(os.environ, XDG_RUNTIME_DIR=self.dir, PSL_SPACED_SHELL_SOCKET=self.path, HOME=self.dir,
                        XDG_CONFIG_HOME=os.path.join(self.dir, "config"))
        self.env.pop("SWAYSOCK", None)
        self.env.update(env or {})
        self.panels = {}
        self.windows = {}  # id -> dict of the keys of "window"
        self.past = {}  # id of a window that is no more -> since when
        self.used = []  # their names, the one that had the focus last at the end
        self.log = []  # every message psl-shell sent: (verb, {key: value}), without commit, regions
        self.when = {}  # (verb, id) -> the time of the last message of this kind
        self.settings = {}
        self.surroundings = "yes"  # whether it can draw a scenery: "yes", "no", "cpu"; None: it says nothing about it
        self.view = b"P6\n2 1\n255\n" + bytes(range(6))  # the whole view as a PPM; a text: why there is none; None: no answer
        self.mode = "none"  # "open", "shut", "setup"; "none": nobody has said anything yet, it is as "open"
        self.space = 0  # the one in view; 0: it has not been given a number yet
        self.expected = {}  # window that has not come up yet -> its space
        self.room = 0
        self.worn = "none"  # 1, 0
        self.away = 0  # s since it was taken off
        self.eyes = {}  # what has been said about their data (4.6): "seen": 1, "lost": 0 or 1
        self.point = None  # (n, panel, x, y): the user is to look there, and a pinch says that they do
        self.measured = set()  # the points that have been
        self.six = "-1.5,0,0,2,0,0"  # what comes out of all five
        self.misfits = []  # what the next answers to "fit" say instead: the number of a point, or "all"
        self.told = {}  # panel or window -> whether it was in view when psl-shell was told last
        self.hot = None
        self.held = None  # what is held by hold(let_go=False)
        self.pinched = 0  # when a pinch has only closed something
        self.busy = False  # with a message; the next one is read when it is done with this one
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.server.bind(self.path)
        self.server.listen(1)
        self.sock = None
        self.proc = None
        if start:
            self.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    def start(self):
        self.errors = open(os.path.join(self.dir, "stderr"), "ab+")
        self.proc = subprocess.Popen([self.exe] + self.args, env=self.env, stderr=self.errors, stdout=self.errors)
        self.accept()

    def accept(self, timeout=60):
        self.server.settimeout(timeout)
        self.sock, _ = self.server.accept()
        self.sock.setblocking(False)
        self.panels.clear()  # those were of the connection before

    def stop(self):
        """Ends psl-shell; returns its exit status and what it wrote."""
        if self.proc:
            self.proc.terminate()
            try:
                self.rc = self.proc.wait(60)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.rc = self.proc.wait()
            self.proc = None
            self.errors.seek(0)
            self.stderr = self.errors.read().decode(errors="replace")
            self.errors.close()
        for s in (self.sock, self.server):
            if s:
                s.close()
        self.sock = None
        shutil.rmtree(self.dir, ignore_errors=True)
        return self.rc, self.stderr

    def output(self):
        """What psl-shell has written so far."""
        with open(os.path.join(self.dir, "stderr"), "rb") as f:
            return f.read().decode(errors="replace")

    # ---- messages

    def send(self, verb, *pairs):
        self.sock.setblocking(True)
        self.sock.send(encode(verb, *pairs))
        self.sock.setblocking(False)

    def pump(self, seconds=0.0):
        """Handles what psl-shell sends, for so many seconds."""
        patience = Patience(seconds)
        while True:
            over = patience.over()
            r, _, _ = select.select([self.sock], [], [], 0 if over else min(patience.left, 0.05))
            if r:
                self._receive()
            elif over:
                return

    def _receive(self):
        data, fds, _, _ = socket.recv_fds(self.sock, 16384, 4)
        if not data:
            raise EOFError("psl-shell has closed the connection:\n" + self.output())
        verb, pairs = decode(data)
        m = dict(pairs)
        if verb not in ("commit", "regions"):
            self.log.append((verb, m))
        self.when[verb, m.get("id")] = time.monotonic()
        if not hasattr(self, "_on_" + verb):
            self._error("psl-spaced does not know %s %r" % (verb, m))
        self.busy = True
        getattr(self, "_on_" + verb)(m, pairs, fds)
        self.busy = False
        for fd in fds:
            os.close(fd)

    def _error(self, text):
        raise AssertionError("psl-shell: " + text)

    def _panel(self, m):
        p = self.panels.get(m.get("id"))
        if not p:
            self._error("message about an unknown panel: %r" % m)
        return p

    def _on_hello(self, m, pairs, fds):
        if m.get("version") != "1":
            self._error("version %r" % m.get("version"))
        self.panels.clear()
        self.send("hello", ("version", 1), ("scale", self.scale), ("mr", 1),
                  *([("surroundings", self.surroundings)] if self.surroundings else []),
                  ("mode", self.mode), ("space", self.space), ("room", self.room), ("worn", self.worn),
                  *([("away", self.away)] if self.worn == 0 else []))
        self._no_points()
        for k in "lost", "seen":
            if self.eyes.get(k):
                self.send("eyes", (k, 1))
        for w in sorted(self.windows.values(), key=lambda w: self.used.index(w["id"]) if w["id"] in self.used else -1):  # 8.3
            for k, v in dict(NOWHERE, space=self.space).items():
                w.setdefault(k, v)
            self._tell(w)

    def _on_panel(self, m, pairs, fds):
        p = self.panels.setdefault(m["id"], Panel(m["id"]))
        p.kind, p.w, p.h, p.scale = m["kind"], float(m["w"]), float(m["h"]), int(m["scale"])
        if len(fds) != 1:
            self._error("panel %s without a canvas" % p.id)
        size = round(p.w * p.scale) * round(p.h * p.scale) * 4
        if os.fstat(fds[0]).st_size < size:
            self._error("the canvas of %s is too small" % p.id)
        p.map, p.picture = mmap.mmap(fds[0], size, mmap.MAP_SHARED, mmap.PROT_READ), bytearray(size)
        p.regions = {}
        p.commits = 0

    def _on_regions(self, m, pairs, fds):
        p = self._panel(m)
        p.regions = {}
        for k, v in pairs:
            if k == "r":
                r = Region(v)
                p.regions[r.name] = r

    def _on_commit(self, m, pairs, fds):
        """Takes this part of it. After "done" psl-shell may draw there again."""
        p = self._panel(m)
        x, y, w, h = (int(m[k]) for k in "xywh")
        row = 4 * round(p.w * p.scale)
        for at in range(y * row + 4 * x, (y + h) * row + 4 * x, row):
            p.picture[at:at + 4 * w] = p.map[at:at + 4 * w]
        p.commits += 1
        self.send("done", ("id", p.id), ("n", int(m["n"])))

    def _on_attach(self, m, pairs, fds):
        p = self._panel(m)
        p.parent, p.at = m["parent"], (float(m["x"]), float(m["y"]), m["align"], float(m["lift"]))
        self._update("parent")

    def _on_show(self, m, pairs, fds):
        p = self._panel(m)
        if not p.commits:
            self._error("panel %s is shown before it was drawn" % p.id)
        if p.kind in EXCLUSIVE:
            self._put_away(lambda q: q.kind in ("power", "pin") and self.mode in ("none", "open"))  # behind them it could not be reached (3.7)
            self._make_way(p)
        elif p.kind in MODAL:
            self._put_away(lambda q: q.kind == "menu" and q.parent != p.id)
        p.wanted, p.shown_from, p.always = True, m.get("from"), m.get("always") == "1"
        self._update("asked")

    def _put_away(self, which):
        for q in self.panels.values():
            if q.wanted and which(q):
                q.wanted = False
                self._update("replaced")

    def _make_way(self, p):
        """An exclusive panel opens: another one closes, the keyboard as well (3.4), and every menu but that of the panel that was open
        until now (3.6). They have gone before it is there"""
        before = next((q.id for q in self.panels.values() if q.kind in EXCLUSIVE and q.shown), None)
        for q in self.panels.values():
            beside = q.kind == "keyboard" or q.kind == "menu" and q.parent != before
            if q is not p and q.wanted and (q.kind in EXCLUSIVE or beside and not p.shown):
                q.wanted = False
                self._update("replaced")

    def _on_hide(self, m, pairs, fds):
        self._panel(m).wanted = False
        self._update("asked")

    def _on_drop(self, m, pairs, fds):
        p = self.panels.pop(self._panel(m).id)
        if self.point and self.point[1] == p.id:
            self._no_points()
        self._update("parent")

    def _on_set(self, m, pairs, fds):
        self.settings.update(m)

    def _on_expect(self, m, pairs, fds):
        self.expected[m["id"]] = int(m.get("space", self.space))

    def _on_immersion(self, m, pairs, fds):
        pass

    _on_do = _on_immersion

    def _no_points(self):
        self.point, self.measured = None, set()

    def _on_eyes(self, m, pairs, fds):
        """The points for the eyes, and what comes of them (4.6). What a pinch at a point says is for pinch()"""
        if m["do"] == "look":
            p, n, x, y = self._panel(m), int(m["n"]), float(m["x"]), float(m["y"])
            if not (0 <= n <= 4 and 0 < x < p.w and 0 < y < p.h):
                self._error("there cannot be such a point: %r" % m)
            self.measured.discard(n)
            self.point = (n, p.id, x, y)
        elif m["do"] == "fit":
            wrong = "all" if len(self.measured) < 5 else self.misfits.pop(0) if self.misfits else None
            self.send("eyes", ("fit", wrong is None), ("worst", 0.4 if wrong is None else 4.2),
                      *([("p", self.six)] if wrong is None else [("n", wrong)] if wrong != "all" else []))
            if wrong in (None, "all"):
                self._no_points()
        elif m["do"] == "stop":
            self._no_points()
        else:
            self._error("eyes %r" % m)

    def _on_mode(self, m, pairs, fds):
        if m["name"] not in MODES or m.get("from") not in (None, *MODES):
            self._error("mode %r" % m)
        if m.get("from", self.mode) != self.mode:  # it did not know yet that the headset is locked
            self.send("mode", ("name", self.mode))
        else:
            self.change_mode(m["name"])

    def change_mode(self, name):
        """Closes what does not come back by itself (6.8), and says so. psl-spaced also does this by itself (6.9)"""
        leaves = self.mode in ("none", "open") and name != "open"
        for p in self.panels.values():
            if (leaves and p.kind in OVER + ("power",)) or (name == "shut" and p.kind in ("toast", "volume", "immersion")):
                p.wanted = False
        self.mode = name
        self._no_points()
        self.send("mode", ("name", name))
        self._tell_all("mode")

    def _on_space(self, m, pairs, fds):
        space = int(m["id"])
        if not 1 <= space <= 99:
            self._error("space %r" % m["id"])
        if not self.space:  # only a number for the one that is in view
            for w in self.windows.values():
                w["space"] = w["space"] or space
        elif space != self.space:
            for p in self.panels.values():
                p.wanted = p.wanted and p.kind not in OVER
        self.space = space
        self._tell_all("space")

    def _on_picture(self, m, pairs, fds):
        if isinstance(self.view, bytes):
            with open(m["file"], "wb") as f:
                f.write(self.view)
            w, h = (self.view.split(None, 3) + [0, 0, 0])[1:3]
            self.send("picture", ("file", m["file"]), ("ok", 1), ("w", int(w)), ("h", int(h)))
        elif self.view:
            self.send("picture", ("file", m["file"]), ("ok", 0), ("why", self.view))

    def _group(self, w):
        return [o for o in self.windows.values() if o is w or (w["host"] and o["host"] == w["host"])]

    def _join(self, w, m):
        """To the right of the other one, or to the left when somebody is there; into a column below it"""
        to = self.windows.get(m.get("with"))
        if not to or w["host"] or w is to or len(self._group(to)) > 2 or any(o["locked"] or not self.in_view(o) for o in (w, to)):
            self._error("these two cannot stand together: %r" % m)
        group, main = self._group(to), to["host"] or to["id"]
        for o in group:
            o.update(host=main, seat=-1 if o["stacked"] and o["seat"] else o["seat"])
        w.update(host=main, seat=-1 if 1 in [o["seat"] for o in group] else 1, stacked=to["stacked"])
        self._tell_all("group", group + [w])

    def _all_of(self, w, why="parent", **keys):
        """The same for a window and those that stand together with it, told in one go"""
        group = self._group(w)
        for o in group:
            o.update(keys)
        self._tell_all(why, group)

    def _raise(self, w):
        """To the front of its space. In the one in view a panel that is open makes way for it (3.4)."""
        for p in self.panels.values():
            p.wanted = p.wanted and (w["space"] != self.space or p.kind not in EXCLUSIVE)
        self._update("window")
        for o in self.windows.values():
            if o["focus"] and o is not w and o["space"] == w["space"]:
                self.window(o["id"], focus=0)
        self._all_of(w, visible=1, min=0)
        self.window(w["id"], focus=1)

    def _on_win(self, m, pairs, fds):
        """What can be done with a window: as the real one, but without places and pictures"""
        w, do = self.windows.get(m["id"]), m["do"]
        if not w and time.monotonic() - self.past.get(m["id"], -9) < 1:
            return  # psl-shell had not heard yet that it is gone
        if not w:
            self._error("win about an unknown window: %r" % m)
        if do in ("raise", "restore"):
            self._raise(w)
        elif do == "space":
            if w["space"] != int(m["space"]):
                self._all_of(w, space=int(m["space"]))
                if w["space"] == self.space:
                    self._raise(w)
        elif do == "join":
            self._join(w, m)
        elif do == "split":
            self._all_of(w, "group", host="", seat=0, stacked=0, only=0)
        elif do in ("stack", "row"):
            self._all_of(w, "group", stacked=int(do == "stack" and w["host"] != ""))
        elif do == "scroll":
            if m["law"] not in ("none", "gtk3", "netsurf") or not re.fullmatch(r"-?\d+,-?\d+,[1-9]\d*,[1-9]\d*", m.get("in", "0,0,1,1")):
                self._error("win %r" % m)
        elif do == "min":
            self._all_of(w, visible=0, min=1, focus=0)
        elif do in ("lock", "unlock"):
            self.window(w["id"], locked=int(do == "lock"))
        elif do in ("only", "unonly"):
            self.window(w["id"], only=int(do == "only"))
        elif do not in ("vacant", "fixed"):
            self._error("win do=%s" % do)

    def in_view(self, w):
        """A window: w["visible"] is whether it would be, if its space were in view and nothing were locked"""
        return bool(int(w["visible"])) and w["space"] == self.space and self.mode in ("none", "open") and not self.room

    def _is_shown(self, p, depth=0):
        if not p.wanted or depth > 4 or (self.room and p.kind not in IN_ROOM):
            return False
        if p.kind in ATTACHED:
            parent, w = self.panels.get(p.parent), self.windows.get(p.parent)
            if parent:
                return self._is_shown(parent, depth + 1)
            return bool(w and self.in_view(w) and w["host"] in ("", w["id"]))  # a group has only one bar
        if p.kind in ALWAYS:
            return p.kind != "toast" or p.always or self.mode != "shut"
        return self.mode == "setup" if p.kind == "setup" else self.mode != "setup" if p.kind == "pin" else self.mode in ("none", "open")

    def _tell(self, w, **more):
        seen = self.in_view(w)
        m = dict(w, visible=int(seen), focus=int(bool(w["focus"]) and seen), **more)
        if m["focus"]:
            self.used = [id for id in self.used if id != w["id"]] + [w["id"]]
        self.send("window", *[(k, v) for k, v in m.items() if m["host"] or k not in ("host", "seat", "stacked")])

    def _tell_all(self, why, windows=None):
        for w in windows or self.windows.values():
            self._tell(w)
        self._update(why)

    def _update(self, why):
        now = {p.id: self._is_shown(p) for p in self.panels.values()}
        now.update((w["id"], self.in_view(w)) for w in self.windows.values())
        for p in list(self.panels.values()):
            if now[p.id] != p.shown:
                p.shown = now[p.id]
                follows = p.kind in ATTACHED and why not in ("mode", "room") and now.get(p.parent) != self.told.get(p.parent)
                if self.point and self.point[1] == p.id and not p.shown:
                    self._no_points()
                self.send("shown", ("id", p.id), ("on", p.shown), ("why", "parent" if follows else why))
        self.told = now

    # ---- what a test does

    def wait(self, what, timeout=10.0, text="condition"):
        """Pumps until what() is true and returns its value. text may be a function, for what is only known in the end."""
        patience = Patience(timeout)
        while True:
            v = what()
            if v:
                return v
            if patience.over():
                raise AssertionError("timeout: %s\npanels shown: %s\nlast messages: %s\n%s" % (
                    text() if callable(text) else text, [p.id for p in self.panels.values() if p.shown], self.log[-12:], self.output()[-2000:]))
            self.pump(0.02)

    def shown(self, id):
        p = self.panels.get(id)
        return bool(p and p.shown)

    def wait_shown(self, id, timeout=10.0):
        self.wait(lambda: self.shown(id), timeout, "%s is shown" % id)
        return self.panels[id]

    def wait_hidden(self, id, timeout=10.0):
        self.wait(lambda: not self.shown(id), timeout, "%s is hidden" % id)

    def wait_region(self, id, region, timeout=10.0):
        self.wait(lambda: id in self.panels and region in self.panels[id].regions, timeout, "%s has a region %s" % (id, region))
        return self.panels[id].regions[region]

    def sent(self, verb, **keys):
        """The messages psl-shell has sent of this kind."""
        return [m for v, m in self.log if v == verb and all(m.get(k) == str(x) for k, x in keys.items())]

    def look(self, id=None, region=None):
        if id is None:
            self.send("hover")
        elif region is None:
            self.send("hover", ("id", id))
        else:
            self.wait_region(id, region)
            self.send("hover", ("id", id), ("region", region))
        self.hot = (id, region)

    def _press(self, id, region):
        self.wait_shown(id)
        if self.point:
            raise AssertionError("while a point is measured nothing can be clicked")
        self.pump(self.pinched + 0.3 - time.monotonic())  # no hand is faster than that
        r = self.wait_region(id, region)
        self.look(id, region)
        if id != "menu" and self.shown("menu"):  # it is closed first, and then the pinch does what it does (3.6)
            self.panels["menu"].wanted = False
            self._update("outside")
        where = (("id", id), ("region", region), ("x", r.mid[0]), ("y", r.mid[1]), ("by", "eyes"))
        self.send("down", *where)
        return r, where

    def click(self, id, region):
        _, where = self._press(id, region)
        self.send("click", *where)
        self.pump(0.05)

    def hold(self, id, region, let_go=True):
        """Held still until the long press, then let go; or that is still to come, with let_go()."""
        _, self.held = self._press(id, region)
        self.send("long", *self.held)
        if let_go:
            self.let_go()
        self.pump(0.05)

    def let_go(self):
        self.send("up", *self.held, ("long", 1))
        self.pump(0.05)

    def tap(self, window, x, y):
        """A click into the contents of a window (8.3). A menu has closed before (3.6)."""
        for p in self.panels.values():
            p.wanted = p.wanted and p.kind != "menu"
        self._update("outside")
        self.send("tap", ("id", window), ("x", float(x)), ("y", float(y)))

    def drag(self, id, region, points, end="end"):
        """points: [(dx, dy)] from the middle of the region"""
        r, where = self._press(id, region)
        for i, (dx, dy) in enumerate([(0.0, 0.0)] + list(points) + [points[-1]]):
            phase = "begin" if i == 0 else end if i == len(points) + 1 else "move"
            self.send("drag", ("id", id), ("region", region), ("phase", phase), ("x", r.mid[0] + dx), ("y", r.mid[1] + dy),
                      ("dx", float(dx)), ("dy", float(dy)), ("held", 0))
            self.pump(0.02)
        self.send("up", *where, ("long", 0))
        self.pump(0.05)

    def window(self, id, pinched=False, **keys):
        """Creates a window or changes its state, and tells psl-shell. pinched: that is why it gets the focus"""
        if id not in self.windows:
            space = self.expected.pop(id, self.space)
            self.windows[id] = dict(id=id, output="HEADLESS-%d" % (len(self.windows) + 2), w=1280, h=800, visible=1, min=0, locked=0,
                                    only=0, focus=1, **dict(NOWHERE, space=space))
        w = self.windows[id]
        w.update(keys)
        self._tell(w, **({"pinched": 1} if pinched else {}))
        self._update("parent")
        if not self.busy:
            self.pump(0.02)

    def gone(self, id):
        """A window is no more. The others of its group stay together; the left one takes the place of the main window, in a
        column the lowest one"""
        w = self.windows.pop(id)
        self.past[id] = time.monotonic()
        rest = sorted((o for o in self._group(w) if o is not w), key=lambda o: o["seat"])
        main = next((o for o in rest if o["host"] == o["id"]), rest[-1 if w["stacked"] else 0] if rest else None)
        for o in rest:
            o.update(dict(host=main["id"], seat=0 if o is main else o["seat"]) if len(rest) > 1 else dict(host="", seat=0, stacked=0))
        self.send("gone", ("id", id))
        self._update("parent")
        if rest:
            self._tell_all("group", rest)
        self.pump(0.02)

    def group(self, main, right=None, left=None, stacked=0):
        """From now on these stand together (3.13), and nobody else with them. Only the main window: it is alone. right is
        below in a column, left above; but a single one is above, whatever it was."""
        before = self._group(self.windows[main])
        for w in before:
            w.update(host="", seat=0, stacked=0)
        group = [(self.windows[id], seat) for id, seat in ((main, 0), (right, 1), (left, -1)) if id]
        for w, seat in group if len(group) > 1 else []:
            w.update(host=main, seat=seat, stacked=stacked)
        self._tell_all("group", before + [w for w, _ in group if w not in before])
        self.pump(0.02)

    def hide(self, id, why):
        """psl-spaced hides a panel by itself: "home", "window", "away", "outside" (a pinch where nothing is)."""
        self.panels[id].wanted = False
        self._update(why)
        self.pinched = time.monotonic() if why == "outside" else self.pinched
        self.pump(0.02)

    def again(self):
        """psl-spaced ends and starts anew. It still knows the mode and the space."""
        self.sock.close()
        self.told = {}
        self.accept()

    def look_at_the_room(self, on):
        """The user looks at the room, or has seen enough (6.3): what was there goes out of sight, and comes back as it was."""
        self.room = int(on)
        self.send("action", ("name", "room_on" if on else "room_off"), ("by", "key"))
        self._tell_all("room")
        self.pump(0.05)

    def wear(self, on, away=0):
        """Somebody puts the headset on, or takes it off."""
        self.worn, self.away = int(on), away
        self.send("worn", ("on", self.worn))
        self.pump(0.05)

    def locks(self):
        """It locks by itself: the headset has been off for long enough."""
        self._on_mode({"name": "shut"}, (), ())
        self.pump(0.05)

    def action(self, name, by="key"):
        self.send("action", ("name", name), ("by", by))
        self.pump(0.05)

    def cmd(self, text):
        self.send("cmd", ("text", text))
        self.pump(0.05)

    def home(self, by="palm"):
        """The house at the hand is pinched, or the crown pressed: what is open goes, or the home page comes (6.1)"""
        opened = [p for p in self.panels.values() if p.kind in EXCLUSIVE and p.wanted]
        self.send("action", ("name", "home"), ("by", by))
        for p in opened or [self.panels["library"]]:
            if not opened:
                self._make_way(p)
            p.wanted = not opened
        self._update("home")
        self.pump(0.05)

    def pinch(self, why="ok"):
        """The user pinches, or presses the crown, while a point is to be measured. Returns which one it was"""
        n = self.wait(lambda: self.point, text="a point to look at")[0]
        if why == "ok":
            self.measured.add(n)
            self.point = None
            self.send("eyes", ("ok", 1), ("n", n))
        else:
            self.send("eyes", ("ok", 0), ("n", n), ("why", why))
        self.pump(0.05)
        return n

    def eyes_are(self, **what):
        """eyes_are(seen=1): there are data from them for the first time; eyes_are(lost=1), eyes_are(lost=0)"""
        self.eyes.update(what)
        self.send("eyes", *what.items())
        self.pump(0.05)

    # ---- pictures

    def pixels(self, id):
        """(width, height, premultiplied BGRA bytes) of a panel"""
        p = self.panels[id]
        return round(p.w * p.scale), round(p.h * p.scale), bytes(p.picture)

    def png(self, id, path, ground=(120, 140, 130)):
        w, h, px = self.pixels(id)
        rows = bytearray()
        for y in range(h):
            rows.append(0)
            row = px[y * w * 4:(y + 1) * w * 4]
            for x in range(0, len(row), 4):
                b, g, r, a = row[x:x + 4]
                k = 255 - a
                rows += bytes((min(255, r + ground[0] * k // 255), min(255, g + ground[1] * k // 255), min(255, b + ground[2] * k // 255)))
        chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                    chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))
