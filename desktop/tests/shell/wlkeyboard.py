# SPDX-License-Identifier: BSL-1.0
"""A keyboard for the tests: a virtual one on a seat of the compositor. It speaks the Wayland protocol by itself, so nothing
has to be compiled. Only what is needed here."""
import os, socket, struct, time

KEYS = {"esc": 1, "enter": 28, "ctrl": 29, "shift": 42, "space": 57, "super": 125, "tab": 15,
        "home": 102, "up": 103, "pageup": 104, "end": 107, "down": 108, "pagedown": 109,
        **{c: 16 + i for i, c in enumerate("qwertyuiop")}, **{c: 30 + i for i, c in enumerate("asdfghjkl")},
        **{c: 44 + i for i, c in enumerate("zxcvbnm")}, **{c: 2 + i for i, c in enumerate("1234567890")}}
MODIFIERS = {"shift": 1, "ctrl": 4, "super": 64}
KEYMAP = b"""xkb_keymap {
	xkb_keycodes { include "evdev" };
	xkb_types { include "complete" };
	xkb_compat { include "complete" };
	xkb_symbols { include "pc+us" };
};\0"""


class Keyboard:
    def __init__(self, seat, display=None):
        path = os.path.join(os.environ["XDG_RUNTIME_DIR"], display or os.environ["WAYLAND_DISPLAY"])
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path)
        self.s.settimeout(5)
        self.buf, self.next, self.on, self.names = b"", 2, {}, {}
        self.on[1] = self._display
        found = []
        registry = self._new(lambda op, a: found.append((a.u(), a.s(), a.u())) if op == 0 else None)
        self._send(1, 1, struct.pack("=I", registry))
        self._sync()
        manager = None
        for name, interface, offered in found:
            if interface == "zwp_virtual_keyboard_manager_v1":
                manager = self._bind(registry, name, interface, 1, None)
            elif interface == "wl_seat" and offered >= 2:
                self._bind(registry, name, interface, 2, 1)
        self._sync()
        if manager is None or seat not in self.names:
            raise RuntimeError("the compositor has no virtual keyboards or no seat " + seat)
        self.id = self._new(None)
        self._send(manager, 0, struct.pack("=II", self.names[seat], self.id))
        fd = os.memfd_create("keymap")
        os.write(fd, KEYMAP)
        body = struct.pack("=II", 1, len(KEYMAP))  # keymap: format xkb_v1, fd, size
        socket.send_fds(self.s, [struct.pack("=II", self.id, (8 + len(body)) << 16) + body], [fd])
        os.close(fd)
        self._sync()

    def _display(self, op, a):
        if op == 0:
            raise RuntimeError("the compositor says: object %d, error %d: %s" % (a.u(), a.u(), a.s()))

    def _new(self, handler):
        n, self.next = self.next, self.next + 1
        self.on[n] = handler
        return n

    def _bind(self, registry, name, interface, version, name_event):
        """name_event: the event that tells the name of the object"""
        n = self._new(None)
        self.on[n] = lambda op, a: self.names.__setitem__(a.s(), n) if op == name_event else None
        text = interface.encode() + b"\0"
        self._send(registry, 0, struct.pack("=II", name, len(text)) + text + b"\0" * (-len(text) % 4) + struct.pack("=II", version, n))
        return n

    def _send(self, obj, op, body=b""):
        self.s.sendall(struct.pack("=II", obj, (8 + len(body)) << 16 | op) + body)

    def _sync(self):
        done = []
        self._send(1, 0, struct.pack("=I", self._new(lambda op, a: done.append(1))))
        while not done:
            while len(self.buf) >= 8:
                obj, what = struct.unpack_from("=II", self.buf)
                size = what >> 16
                if len(self.buf) < size:
                    break
                body, self.buf = self.buf[8:size], self.buf[size:]
                if self.on.get(obj):
                    self.on[obj](what & 0xffff, _Args(body))
            if not done:
                got = self.s.recv(65536)
                if not got:
                    raise RuntimeError("the compositor has closed the connection")
                self.buf += got

    def _ms(self):
        return int(time.monotonic() * 1000) & 0xffffffff

    def close(self):
        self.s.close()  # the device goes with it

    def _key(self, name, down):
        self._send(self.id, 1, struct.pack("=III", self._ms(), KEYS[name], 1 if down else 0))

    def press(self, *names):
        """All but the last one are held down meanwhile: press("super", "h")"""
        held = 0
        for n in names[:-1]:
            self._key(n, True)
            held |= MODIFIERS[n]
        self._send(self.id, 2, struct.pack("=IIII", held, 0, 0, 0))
        self._key(names[-1], True)
        self._sync()
        time.sleep(0.02)
        self._key(names[-1], False)
        for n in names[:-1]:
            self._key(n, False)
        self._send(self.id, 2, struct.pack("=IIII", 0, 0, 0, 0))
        self._sync()


class _Args:
    def __init__(self, body):
        self.b, self.at = body, 0

    def u(self):
        v = struct.unpack_from("=I", self.b, self.at)[0]
        self.at += 4
        return v

    def s(self):
        n = self.u()
        v = self.b[self.at:self.at + max(n - 1, 0)].decode()
        self.at += n + -n % 4
        return v
