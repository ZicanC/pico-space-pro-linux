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
ATTACHED = ("bar", "menu", "tip")
OVER = EXCLUSIVE + ("menu", "tip")  # closed when the space changes
ALWAYS = ("power", "volume", "immersion", "toast", "cursor")  # to be seen in every mode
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
        self.regions = {}
        self.commits = 0
        self.wanted = self.shown = False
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
        self.log = []  # every message psl-shell sent: (verb, {key: value}), without commit, regions
        self.when = {}  # (verb, id) -> the time of the last message of this kind
        self.settings = {}
        self.surroundings = "yes"  # whether it can draw a scenery: "yes", "no", "cpu"; None: it says nothing about it
        self.view = b"P6\n2 1\n255\n" + bytes(range(6))  # the whole view as a PPM; a text: why there is none; None: no answer
        self.mode = "none"  # "open", "shut", "setup"; "none": nobody has said anything yet, it is as "open"
        self.space = 0  # the one in view; 0: it has not been given a number yet
        self.room = 0
        self.worn = "none"  # 1, 0
        self.away = 0  # s since it was taken off
        self.told = {}  # panel or window -> whether it was in view when psl-shell was told last
        self.hot = None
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

    def accept(self, timeout=20):
        self.server.settimeout(timeout)
        self.sock, _ = self.server.accept()
        self.sock.setblocking(False)

    def stop(self):
        """Ends psl-shell; returns its exit status and what it wrote."""
        if self.proc:
            self.proc.terminate()
            try:
                self.rc = self.proc.wait(10)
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
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            r, _, _ = select.select([self.sock], [], [], max(0.0, left))
            if r:
                self._receive()
            elif left <= 0:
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
        getattr(self, "_on_" + verb)(m, pairs, fds)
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
        for w in self.windows.values():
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
        p.map = mmap.mmap(fds[0], size, mmap.MAP_SHARED, mmap.PROT_READ)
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
        p = self._panel(m)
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
        p.wanted, p.shown_from = True, m.get("from")
        if p.kind in EXCLUSIVE:
            for q in self.panels.values():
                if q is not p and q.kind in EXCLUSIVE and q.wanted:
                    q.wanted = False
                    self._update("replaced")
        self._update("asked")

    def _on_hide(self, m, pairs, fds):
        self._panel(m).wanted = False
        self._update("asked")

    def _on_drop(self, m, pairs, fds):
        self.panels.pop(self._panel(m).id)
        self._update("parent")

    def _on_set(self, m, pairs, fds):
        self.settings.update(m)

    def _on_expect(self, m, pairs, fds):
        pass

    _on_immersion = _on_do = _on_eyes = _on_expect

    def _on_mode(self, m, pairs, fds):
        """Closes what does not come back by itself (6.8), and answers"""
        name, leaves = m["name"], self.mode in ("none", "open") and m["name"] not in ("none", "open")
        if name not in ("open", "shut", "setup"):
            self._error("mode %r" % name)
        for p in self.panels.values():
            if (leaves and p.kind in OVER + ("power",)) or (name == "shut" and p.kind in ("toast", "volume", "immersion")):
                p.wanted = False
        self.mode = name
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
        """To the right of the other one, or to the left when somebody is there"""
        host = self.windows.get(m.get("with"))
        if not host or w["host"] or w is host or len(self._group(host)) > 2:
            self._error("these two cannot stand together: %r" % m)
        main = host["host"] or host["id"]
        taken = [o["seat"] for o in self._group(host)] if host["host"] else [0]
        self.window(host["id"], host=main, seat=host["seat"], stacked=host["stacked"])
        self.window(w["id"], host=main, seat=1 if 1 not in taken else -1, stacked=host["stacked"], focus=1)

    def _on_win(self, m, pairs, fds):
        """What can be done with a window: as the real one, but without places and pictures"""
        w, do = self.windows.get(m["id"]), m["do"]
        if not w:
            self._error("win about an unknown window: %r" % m)
        if do in ("raise", "restore"):
            for o in self.windows.values():
                if o["focus"] and o is not w and o["space"] == w["space"]:
                    self.window(o["id"], focus=0)
            self.window(w["id"], visible=1, min=0, focus=1)
        elif do == "space":
            for o in self._group(w):
                self.window(o["id"], space=int(m["space"]))
        elif do == "join":
            self._join(w, m)
        elif do == "split":
            for o in self._group(w):
                self.window(o["id"], host="", seat=0, stacked=0)
        elif do in ("stack", "row"):
            for o in self._group(w):
                self.window(o["id"], stacked=int(do == "stack"))
        elif do == "min":
            self.window(w["id"], visible=0, min=1, focus=0)
        elif do in ("lock", "unlock"):
            self.window(w["id"], locked=int(do == "lock"))
        elif do in ("only", "unonly"):
            self.window(w["id"], only=int(do == "only"))
        elif do != "vacant":
            self._error("win do=%s" % do)

    def in_view(self, w):
        """A window: w["visible"] is whether it would be, if its space were in view and nothing were locked"""
        return bool(int(w["visible"])) and w["space"] == self.space and self.mode in ("none", "open")

    def _is_shown(self, p, depth=0):
        if not p.wanted or depth > 4:
            return False
        if p.kind in ATTACHED:
            parent, w = self.panels.get(p.parent), self.windows.get(p.parent)
            if parent:
                return self._is_shown(parent, depth + 1)
            return bool(w and self.in_view(w) and w["host"] in ("", w["id"]))  # a group has only one bar
        if p.kind in ALWAYS:
            return True
        return self.mode == "setup" if p.kind == "setup" else self.mode != "setup" if p.kind == "pin" else self.mode in ("none", "open")

    def _tell(self, w):
        seen = self.in_view(w)
        m = dict(w, visible=int(seen), focus=int(bool(w["focus"]) and seen))
        self.send("window", *[(k, v) for k, v in m.items() if m["host"] or k not in ("host", "seat", "stacked")])

    def _tell_all(self, why):
        for w in self.windows.values():
            self._tell(w)
        self._update(why)

    def _update(self, why):
        now = {p.id: self._is_shown(p) for p in self.panels.values()}
        now.update((w["id"], self.in_view(w)) for w in self.windows.values())
        for p in list(self.panels.values()):
            if now[p.id] != p.shown:
                p.shown = now[p.id]
                follows = p.kind in ATTACHED and why != "mode" and now.get(p.parent) != self.told.get(p.parent)
                self.send("shown", ("id", p.id), ("on", p.shown), ("why", "parent" if follows else why))
        self.told = now

    # ---- what a test does

    def wait(self, what, timeout=10.0, text="condition"):
        """Pumps until what() is true and returns its value."""
        end = time.monotonic() + timeout
        while True:
            v = what()
            if v:
                return v
            if time.monotonic() > end:
                raise AssertionError("timeout: %s\npanels shown: %s\nlast messages: %s\n%s" % (
                    text, [p.id for p in self.panels.values() if p.shown], self.log[-12:], self.output()[-2000:]))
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
        r = self.wait_region(id, region)
        self.look(id, region)
        where = (("id", id), ("region", region), ("x", r.mid[0]), ("y", r.mid[1]), ("by", "eyes"))
        self.send("down", *where)
        return r, where

    def click(self, id, region):
        _, where = self._press(id, region)
        self.send("click", *where)
        self.pump(0.05)

    def hold(self, id, region):
        """Held still until the long press, then let go."""
        _, where = self._press(id, region)
        self.send("long", *where)
        self.send("up", *where, ("long", 1))
        self.pump(0.05)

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

    def window(self, id, **keys):
        """Creates a window or changes its state, and tells psl-shell."""
        w = self.windows.setdefault(id, dict(id=id, output="HEADLESS-%d" % (len(self.windows) + 2), w=1280, h=800, visible=1,
                                             min=0, locked=0, only=0, focus=1, **dict(NOWHERE, space=self.space)))
        w.update(keys)
        self._tell(w)
        self._update("parent")
        self.pump(0.02)

    def gone(self, id):
        self.windows.pop(id)
        self.send("gone", ("id", id))
        self._update("parent")
        self.pump(0.02)

    def hide(self, id, why):
        """psl-spaced hides a panel by itself: "home", "window", "away", "outside"."""
        self.panels[id].wanted = False
        self._update(why)
        self.pump(0.02)

    def again(self):
        """psl-spaced ends and starts anew. It still knows the mode and the space."""
        self.sock.close()
        self.told = {}
        self.accept()

    def wear(self, on, away=0):
        """Somebody puts the headset on, or takes it off."""
        self.worn, self.away = int(on), away
        self.send("worn", ("on", self.worn))
        self.pump(0.05)

    def action(self, name, by="key"):
        self.send("action", ("name", name), ("by", by))
        self.pump(0.05)

    def cmd(self, text):
        self.send("cmd", ("text", text))
        self.pump(0.05)

    # ---- pictures

    def pixels(self, id):
        """(width, height, premultiplied BGRA bytes) of a panel"""
        p = self.panels[id]
        return round(p.w * p.scale), round(p.h * p.scale), p.map[:]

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
