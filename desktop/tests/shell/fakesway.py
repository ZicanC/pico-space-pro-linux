# SPDX-License-Identifier: BSL-1.0
"""A stand-in for sway in the tests of psl-shell."""
import contextlib, json, re, socket, struct, threading


class FakeSway(threading.Thread):
    """So much of sway's IPC that windows have names and can be closed: one window in every workspace desk-<id>, and perhaps a
    dialog in front of it."""
    REST = {"x": 0, "y": 2 ** 20, "width": 4320, "height": 2160}  # the display without windows, below all the others

    def __init__(self, path):
        super().__init__(daemon=True)
        self.cons, self.dialogs, self.commands, self.listeners, self.next = {}, {}, [], [], 10
        self.mode, self.at = "psl-shell", ""  # the binding mode; the workspace with the keyboard, "": the one without windows
        self.bound = {}  # (binding mode, key) -> what was bound to it while sway runs
        self.pointer = 0  # how far down the mouse is
        self.behind = ""  # the window that has the keyboard although its dialog is there
        self.stubborn = False  # no window closes when it is asked to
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
        with contextlib.suppress(ConnectionError), conn, conn.makefile("rb") as f:  # psl-shell may be killed at any time
            for head in iter(lambda: f.read(14), b""):
                size, kind = struct.unpack("=II", head[6:])
                self.answer(conn, kind, f.read(size).decode())

    def answer(self, conn, kind, text):
        if kind == 0:
            self.commands.append(text)
            self.say(conn, 0, [{"success": True}])
            for part in text.split("; "):
                self.command(part)
        elif kind == 2:
            self.say(conn, 2, {"success": True})
            self.listeners.append(conn)
        elif kind == 4:
            self.say(conn, 4, self.tree())
        elif kind == 12:
            self.say(conn, 12, {"name": self.mode})

    def command(self, text):
        kill = re.match(r"\[con_id=(\d+)\] kill", text)
        focus = re.match(r"\[con_id=(\d+)\] focus", text)
        mode = re.match(r"mode (\S+)$", text)
        rest = re.match(r'workspace "rest"$', text)
        cursor = re.match(r"seat \* cursor set 1 (\d+)$", text)
        bind = re.match(r"(un)?bindsym (?:--\S+ )*(\S+)(?: (exec .+))?$", text)
        if kill and self.stubborn:
            pass
        elif kill:
            self.cons = {k: c for k, c in self.cons.items() if c["id"] != int(kill.group(1))}
            self.event("close")
        elif focus:
            self.focus("".join(k for k, c in self.cons.items() if c["id"] == int(focus.group(1))))
        elif mode and mode.group(1) != self.mode:
            self.binding(mode.group(1))
        elif rest:
            self.focus("")
        elif cursor:
            self.pointer = self.top() + int(cursor.group(1))
        elif bind and bind.group(1):
            self.bound.pop((self.mode, bind.group(2)), None)
        elif bind:
            self.bound[self.mode, bind.group(2)] = bind.group(3)

    def binding(self, mode):
        """The binding mode is another one now, whoever wanted that."""
        self.mode = mode
        self.tell(2, {"change": mode, "pango_markup": False})

    def focus(self, id):
        """The keyboard goes to the workspace of this window, "": to the one without windows."""
        if id != self.at:
            self.at = id
            self.tell(0, {"change": "focus", "current": {"type": "workspace", "name": "desk-" + id if id else "rest"}})

    def reload(self):
        """sway reads its configuration again: the binding mode is the usual one, then exec_always runs."""
        self.bound.clear()
        self.tell(0, {"change": "reload", "current": None})
        self.binding("default")
        self.binding("psl-shell")

    @staticmethod
    def say(conn, kind, what):
        text = json.dumps(what).encode()
        conn.sendall(b"i3-ipc" + struct.pack("=II", len(text), kind) + text)

    def tell(self, kind, what):
        """To everybody who listens, and is still there"""
        for conn in list(self.listeners):
            try:
                self.say(conn, 0x80000000 + kind, what)
            except OSError:
                with contextlib.suppress(ValueError):  # another thread has found that out as well
                    self.listeners.remove(conn)

    def event(self, change, con={}, kind=3):
        """kind: 3 a window, 5 a key that sway uses itself"""
        self.tell(kind, {"change": change, "container": con})

    def con(self, app_id, title):
        self.next += 1
        # No process has such a number: whatever goes wrong, nothing is killed.
        return {"type": "con", "id": self.next, "pid": 2 ** 22 + self.next, "app_id": app_id, "name": title}

    def add(self, id, app_id, title):
        self.cons[id] = self.con(app_id, title)
        self.event("new")

    def dialog(self, id):
        """The window opens one, which gets the keyboard, or its dialog closes."""
        gone, self.behind = self.dialogs.pop(id, None), ""
        if gone:
            self.event("focus", self.cons[id])
            self.event("close", gone)
        else:
            self.dialogs[id] = self.con(self.cons[id]["app_id"], "A dialog")
            self.event("new", self.dialogs[id])
            self.event("focus", self.dialogs[id])

    def hang_up(self):
        """It has ended, and there is another one."""
        for conn in self.listeners:
            conn.shutdown(socket.SHUT_RDWR)
        self.listeners = []

    def go_behind(self, id):
        """The window gets the keyboard, and its dialog stays."""
        self.behind = id
        self.event("focus", self.cons[id])

    def go_back(self, id):
        """The dialog has it again."""
        self.behind = ""
        self.event("focus", self.dialogs[id])

    def title(self, id, title):
        self.cons[id]["name"] = title
        self.event("title", self.cons[id])

    @staticmethod
    def display(con):
        """Each window has one, thousands of pixels above the next (10.3)."""
        return {"x": 0, "y": 32768 + 8192 * con["id"], "width": 1280, "height": 800}

    def top(self):
        """Where the first display begins. The mouse is put so many pixels from there."""
        return min([self.display(c)["y"] for c in list(self.cons.values())] + [self.REST["y"]])

    def under(self):
        """The window whose display the mouse is on, "": it is on the one without windows."""
        places = [("", self.REST)] + [(id, self.display(c)) for id, c in list(self.cons.items())]
        return next((id for id, d in places if 0 <= self.pointer - d["y"] < d["height"]), None)

    def tree(self):
        rest = {"type": "output", "name": "DP-1", "id": 2, "rect": self.REST, "current_workspace": "rest", "nodes": [
            {"type": "workspace", "name": "rest", "id": 3, "nodes": [], "floating_nodes": [], "focus": []}]}
        return {"type": "root", "name": "root", "id": 1, "rect": {"x": 0, "y": self.top()}, "nodes": [rest] + [
            {"type": "output", "name": "HEADLESS-%d" % c["id"], "id": 1000 + c["id"], "rect": self.display(c), "nodes": [
                {"type": "workspace", "name": "desk-" + id, "id": 2000 + c["id"], "nodes": [dict(c, focused=id == self.at)],
                 "floating_nodes": [d for i, d in self.dialogs.items() if i == id],
                 "focus": [self.dialogs.get(id if id != self.behind else "", c)["id"], c["id"]]}]}
            for id, c in list(self.cons.items())]}
