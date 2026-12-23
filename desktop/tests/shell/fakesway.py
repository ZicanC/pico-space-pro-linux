# SPDX-License-Identifier: BSL-1.0
"""A stand-in for sway in the tests of psl-shell."""
import json, re, socket, struct, threading


class FakeSway(threading.Thread):
    """So much of sway's IPC that windows have names and can be closed: one window in every workspace desk-<id>, and perhaps a
    dialog in front of it."""

    def __init__(self, path):
        super().__init__(daemon=True)
        self.cons, self.dialogs, self.commands, self.listeners, self.next = {}, {}, [], [], 10
        self.mode, self.at = "psl-shell", ""  # the binding mode; the workspace with the keyboard, "": the one without windows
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
        if kill:
            self.cons = {k: c for k, c in self.cons.items() if c["id"] != int(kill.group(1))}
            self.event("close")
        elif focus:
            self.focus("".join(k for k, c in self.cons.items() if c["id"] == int(focus.group(1))))
        elif mode and mode.group(1) != self.mode:
            self.binding(mode.group(1))
        elif rest:
            self.focus("")

    def binding(self, mode):
        """The binding mode is another one now, whoever wanted that."""
        self.mode = mode
        for conn in list(self.listeners):
            self.say(conn, 0x80000002, {"change": mode, "pango_markup": False})

    def focus(self, id):
        """The keyboard goes to the workspace of this window, "": to the one without windows."""
        if id != self.at:
            self.at = id
            for conn in list(self.listeners):
                self.say(conn, 0x80000000, {"change": "focus", "current": {"type": "workspace", "name": "desk-" + id if id else "rest"}})

    def reload(self):
        """sway reads its configuration again: the binding mode is the usual one, then exec_always runs."""
        for conn in list(self.listeners):
            self.say(conn, 0x80000000, {"change": "reload", "current": None})
        self.binding("default")
        self.binding("psl-shell")

    @staticmethod
    def say(conn, kind, what):
        text = json.dumps(what).encode()
        conn.sendall(b"i3-ipc" + struct.pack("=II", len(text), kind) + text)

    def event(self, change, con={}, kind=3):
        """kind: 3 a window, 5 a key that sway uses itself"""
        for conn in list(self.listeners):
            self.say(conn, 0x80000000 + kind, {"change": change, "container": con})

    def con(self, app_id, title):
        self.next += 1
        # No process has such a number: whatever goes wrong, nothing is killed.
        return {"type": "con", "id": self.next, "pid": 2 ** 22 + self.next, "app_id": app_id, "name": title}

    def add(self, id, app_id, title):
        self.cons[id] = self.con(app_id, title)
        self.event("new")

    def dialog(self, id):
        """The window opens one, which gets the keyboard, or its dialog closes."""
        if self.dialogs.pop(id, None):
            self.event("close")
        else:
            self.dialogs[id] = self.con(self.cons[id]["app_id"], "A dialog")
            self.event("new")

    def title(self, id, title):
        self.cons[id]["name"] = title
        self.event("title", self.cons[id])

    def tree(self):
        rest = {"type": "output", "name": "DP-1", "id": 2, "current_workspace": "rest", "nodes": [
            {"type": "workspace", "name": "rest", "id": 3, "nodes": [], "floating_nodes": [], "focus": []}]}
        return {"type": "root", "name": "root", "id": 1, "nodes": [rest] + [
            {"type": "output", "name": "HEADLESS-%d" % c["id"], "id": 1000 + c["id"], "nodes": [
                {"type": "workspace", "name": "desk-" + id, "id": 2000 + c["id"], "nodes": [dict(c, focused=id == self.at)],
                 "floating_nodes": [d for i, d in self.dialogs.items() if i == id],
                 "focus": [self.dialogs.get(id, c)["id"], c["id"]]}]}
            for id, c in self.cons.items()]}
