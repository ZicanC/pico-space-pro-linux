# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the on-screen keyboard, and Chinese with it and with a real one. fakespaced.py stands in for psl-spaced,
fakepinyin.py for psl-pinyin, FakeCompositor for sway and the application with the text field, fakesway.py for what sway says
about its windows.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_keyboard.py [-v] [name of a test]

Contract: desktop/docs/05-shell.md 3.8, 4, 9.7, 9.8.
"""
import fcntl, mmap, os, random, re, select, shutil, signal, socket, struct, sys, tempfile, termios, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fakepinyin import MARKS, WORDS, Pinyin
from fakespaced import Patience, Shell
from fakesway import FakeSway

EXE = os.environ.get("PSL_SHELL") or shutil.which("psl-shell") or "/usr/lib/psl-desktop/psl-shell"
WIDTH, KEYS, KEYS_END, HEIGHT = 744, 64, 408, 464  # dp; above the keys there are the words, below them the bar

# evdev numbers of the keys of a US keyboard: their names, or what they type without and with shift
US = {28: "Enter", 14: "Backspace", 15: "Tab", 1: "Esc", 105: "Left", 106: "Right", 103: "Up", 108: "Down", 102: "Home",
      107: "End", 104: "PageUp", 109: "PageDown", 111: "Delete", 57: (" ", " "), 42: "Shift", 29: "Ctrl", 56: "Alt", 125: "Super",
      58: "CapsLock", 63: "F5", 70: "ScrollLock", 83: "KPDot", 96: "KPEnter", 99: "Print", 119: "Pause"}
US.update((code, "KP" + digit) for code, digit in zip((71, 72, 73, 75, 76, 77, 79, 80, 81, 82), "7894561230"))
for first, plain, upper in ((2, "1234567890-=", "!@#$%^&*()_+"), (16, "qwertyuiop[]", "QWERTYUIOP{}"), (30, "asdfghjkl;'`", 'ASDFGHJKL:"~'),
                            (43, "\\zxcvbnm,./", "|ZXCVBNM<>?")):
    US.update(enumerate(zip(plain, upper), first))
CODES = {name: code for code, key in US.items() for name in ([key] if isinstance(key, str) else key)}
SHIFT, CAPS, CTRL, ALT, NUM, SUPER = 1, 2, 4, 8, 16, 64  # bits of the modifiers

# Names of the keys that are not called what they type
NAMES = {"!": "exclam", "@": "at", "#": "numbersign", "$": "dollar", "%": "percent", "^": "asciicircum", "&": "ampersand",
         "*": "asterisk", "(": "parenleft", ")": "parenright", "~": "asciitilde", "`": "grave", "_": "underscore", "-": "minus",
         "/": "slash", ":": "colon", ";": "semicolon", "'": "apostrophe", '"': "quotedbl", "?": "question", "[": "bracketleft",
         "]": "bracketright", "{": "braceleft", "}": "braceright", "=": "equal", "+": "plus", "<": "less", ">": "greater",
         "\\": "backslash", "|": "bar", ",": "comma", ".": "period", " ": "space", "\n": "enter"}

TERMINAL, PASSWORD, NUMBER = 13, 8, 3  # purposes of a text field
LETTERS = "10000 7 ff800000000007ff febeffdfffefffff fffffffffffffffe"  # the keys of a real keyboard, as the kernel says them
MARK = 48, 48  # the language at the cursor of a real keyboard
OURS = ("Enter", "Backspace", "Delete", "Tab", "Esc", "Left", "Right", "Up", "Down", "Home", "End", "PageUp", "PageDown")


def u(*values):
    return struct.pack("=%dI" % len(values), *values)


def text(s):
    data = (s if isinstance(s, bytes) else s.encode()) + b"\0"
    return u(len(data)) + data + b"\0" * (-len(data) % 4)


class Board:
    """A virtual keyboard that the client has made"""

    def __init__(self):
        self.keymap, self.down = None, set()
        self.names = US  # what is on its keys
        self.maps = 0  # so many times it has been given a keymap

    def set_keymap(self, data):
        self.keymap, self.names = data, US
        self.maps += 1
        if b'xkb_symbols "made"' in data:  # every key is a character
            codes = {k: int(v) - 8 for k, v in re.findall(rb"<(\w+)> = (\d+);", data)}
            syms = re.findall(rb"key <(\w+)> { \[ (\w+) \] };", data)
            self.names = {codes[k]: {b"eacute": "\u00e9"}.get(name) or chr(int(name[1:], 16)) for k, name in syms}


class FakeCompositor:
    """So much of a Wayland compositor that one client can type: a seat, virtual keyboards, input methods, and one text
    field that has the focus or not; and a real keyboard and a pointer that a test uses.

    got: what has been typed: keys by name ("a", "A", "C-c", "S-Left"), text as ("text",). preedit: what the field shows of
    what is being composed, and the place of the cursor in it. lost: text that came with an old serial. raw: every key that has
    reached the application, as (name, pressed)."""

    def __init__(self, path, taken=False):
        self.path, self.taken = path, taken  # taken: there is another input method
        self.got, self.lost, self.raw, self.faults = [], [], [], []
        self.preedit, self.preedits = None, []  # the last one, and all of them
        self.meanwhile = []  # what the application does while text is on its way: one of these for every text
        self.behind, self.kept = [], {}  # so many texts come just when it says something: it takes them with the next one, as foot does
        self.conn = self.im = self.field = self.grab = self.bar = None
        self.active, self.kind = False, (0, 0)
        self.cursor = 0, 0  # and where the selection begins, in bytes. A test may change it without telling psl-shell
        self.asked = 0  # so many times a new input method has come while a field had the focus: the application says it all again
        self.slow = False  # or it does not, before the test calls answer()
        self.real_keymap, self.real_down, self.real_mods = None, set(), (0, 0, 0, 0)
        self.mods = 0  # as the application knows them
        self.repeat = 25, 600
        self.boards, self.last = {}, None  # the last one that something has happened on: the application has its keymap
        self.out, self.out_fds = b"", []  # events; those that belong together leave together
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(1)

    def stop(self):
        self.hang_up()
        self.server.close()
        self.server = None
        os.unlink(self.path)

    def hang_up(self):
        if self.conn:
            self.conn.close()
        self.conn = self.im = self.grab = self.bar = None
        self.active = False

    def flush(self):
        out, fds, self.out, self.out_fds = self.out, self.out_fds, b"", []
        if self.conn and out:
            try:
                sent = socket.send_fds(self.conn, [out], fds)
                self.conn.sendall(out[sent:])
            except (BrokenPipeError, ConnectionResetError):
                pass  # read() notices
        for fd in fds:
            os.close(fd)

    def read(self):
        """When there is something to read: from the client, or a client that connects"""
        if not self.conn:
            self.conn, _ = self.server.accept()
            self.objects, self.fds, self.data, self.out = {1: "wl_display"}, [], b"", b""
            self.boards, self.pools, self.buffers, self.surfaces, self.pending = {}, {}, {}, {}, {}
            self.pointer = self.popup = self.over = None
            return
        try:
            more, fds, _, _ = socket.recv_fds(self.conn, 65536, 8)
        except ConnectionResetError:
            more, fds = b"", []
        if not more:
            down = [b.down for b in self.boards.values() if b.down]
            if down or self.mods & ~self.real_mods[0] & ~(CAPS | NUM):
                self.faults.append("still pressed: %s %d" % (down, self.mods))
            self.hang_up()
            return
        self.fds += fds
        self.data += more
        while len(self.data) >= 8 and len(self.data) >= struct.unpack("=H", self.data[6:8])[0]:
            id, op, size = struct.unpack("=IHH", self.data[:8])
            body, self.data = self.data[8:size], self.data[size:]
            self.request(self.objects.get(id), id, op, body)

    def event(self, id, op, body=b"", fd=None):
        self.out += struct.pack("=IHH", id, op, 8 + len(body)) + body
        if fd is not None:
            self.out_fds.append(fd)

    def request(self, kind, id, op, body):
        if kind == "zwp_input_method_v2" and op in (0, 1):  # text, preedit: its size, its text, the cursor
            size = struct.unpack("=I", body[:4])[0]
            words = body[4:4 + size - 1].decode()
            self.pending["text" if op == 0 else "preedit"] = words if op == 0 else (words, *struct.unpack("=2i", body[-8:]))
            return
        v = struct.unpack("=%dI" % (len(body) // 4), body)
        what = kind, op
        if what == ("wl_display", 0):  # sync: the client asks for it in front of every text
            if self.meanwhile:
                self.meanwhile.pop(0)()
            self.event(v[0], 0, u(0))
            self.event(1, 1, u(v[0]))
        elif what == ("wl_display", 1):  # get_registry
            self.objects[v[0]] = "wl_registry"
            for name, interface in enumerate(("wl_seat", "wl_other", "zwp_virtual_keyboard_manager_v1", "zwp_input_method_manager_v2",
                                              "wl_compositor", "wl_shm")):
                self.event(v[0], 0, u(name) + text(interface) + u(9))
        elif what == ("wl_registry", 0):  # bind
            interface = body[8:].split(b"\0")[0].decode()
            self.objects[v[-1]] = interface
            if interface == "wl_seat":
                self.event(v[-1], 0, u(3))
        elif what == ("zwp_virtual_keyboard_manager_v1", 0):
            self.objects[v[1]] = "zwp_virtual_keyboard_v1"
            self.boards[v[1]] = Board()
        elif what == ("zwp_virtual_keyboard_v1", 0):
            fd = self.fds.pop(0)
            self.boards[id].set_keymap(os.pread(fd, v[1] + 1, 0))
            os.close(fd)
            if not self.real_keymap:
                self.real_keymap = self.keymap
        elif what == ("zwp_virtual_keyboard_v1", 1):
            self.last = id
            self.on_key(self.boards[id], v[1], v[2])
        elif what == ("zwp_virtual_keyboard_v1", 2):
            self.mods, self.last = v[0] | v[2], id
        elif what == ("zwp_input_method_manager_v2", 0):
            self.objects[v[1]] = "zwp_input_method_v2"
            if self.taken:
                self.event(v[1], 6)
            else:
                again, self.im, self.serial, self.active = self.active, v[1], 0, False
                self.asked += again
                if again and not self.slow:
                    self.answer()
        elif what == ("zwp_input_method_v2", 3):
            self.on_commit(v[0])
        elif what == ("zwp_input_method_v2", 4):
            self.objects[v[0]], self.popup = "zwp_input_popup_surface_v2", v[1]
        elif what == ("zwp_input_method_v2", 5):
            self.objects[v[0]], self.grab = "zwp_input_method_keyboard_grab_v2", v[0]
            self.told = self.told_keymap = None
            self.tell_mods()
        elif what == ("wl_seat", 0):
            self.objects[v[0]], self.pointer = "wl_pointer", v[0]
        elif what == ("wl_compositor", 0):
            self.objects[v[0]], self.surfaces[v[0]] = "wl_surface", None
        elif what == ("wl_shm", 0):
            self.objects[v[0]], self.pools[v[0]] = "wl_shm_pool", mmap.mmap(self.fds[0], v[1])
            os.close(self.fds.pop(0))
        elif what == ("wl_shm_pool", 0):
            self.objects[v[0]], self.buffers[v[0]] = "wl_buffer", (self.pools[id], *v[1:4])
        elif what == ("wl_surface", 1):
            self.surfaces[id] = v[0]
        elif what == ("wl_surface", 6):
            self.on_picture(self.surfaces[id])
        elif what != ("wl_surface", 2):  # damage
            if what == ("zwp_input_method_v2", 6) and (self.grab or self.popup):
                self.faults.append("the input method goes before what belongs to it")
            if what in (("zwp_virtual_keyboard_v1", 3), ("zwp_input_method_v2", 6), ("zwp_input_method_manager_v2", 1),
                        ("zwp_input_popup_surface_v2", 0), ("zwp_input_method_keyboard_grab_v2", 0), ("wl_shm_pool", 1),
                        ("wl_surface", 0), ("wl_buffer", 0)):  # it is not needed any more
                del self.objects[id]
                self.event(1, 1, u(id))
                if id == self.grab:
                    self.grab, self.mods = None, self.real_mods[0] | self.real_mods[2]
                if kind == "zwp_input_popup_surface_v2":
                    self.popup = self.bar = None
                if kind == "zwp_virtual_keyboard_v1":
                    del self.boards[id]
            else:
                self.faults.append("request %d of %s: %r" % (op, kind, v))

    @property
    def keymap(self):
        """That of the first keyboard"""
        return next((b.keymap for b in self.boards.values()), None)

    def on_key(self, board, code, pressed):
        if pressed == (code in board.down) or not board.keymap:
            self.faults.append("key %d: %d" % (code, pressed))
        (board.down.add if pressed else board.down.discard)(code)
        self.to_application(board.names, code, pressed)

    def to_application(self, names, code, pressed):
        key = names.get(code, "key %d" % code)
        self.raw.append((key[0] if isinstance(key, tuple) else key, pressed))
        if pressed and self.preedit and not self.mods & CTRL and (isinstance(key, tuple) or key in OURS):
            self.faults.append("%s comes while the pinyin is shown that was typed behind it" % (key,))
        if pressed and self.bar and key not in ("Shift", "Ctrl", "Alt", "Super", "CapsLock"):
            self.faults.append("%s may close the window, and sway 1.12 ends when there is still a small bar" % (key,))
        if pressed and key not in ("Shift", "Ctrl", "Alt", "Super", "CapsLock"):
            shift = bool(self.mods & SHIFT)
            if isinstance(key, tuple):
                name = key[shift != bool(self.mods & CAPS and key[0].isalpha())]
            else:
                name = "S-" * (shift and names is US) + key
            self.got.append("C-" * bool(self.mods & CTRL) + "A-" * bool(self.mods & ALT) + name)

    def on_commit(self, serial):
        new, self.pending = self.pending, {}
        words = new.get("text")
        if serial != self.serial or not self.active:
            self.lost.append(words)
            return
        if self.behind:
            self.kept.update(new)
            self.behind[0] -= 1
            if not self.behind[0]:
                self.behind.pop(0)
                self.done()
            return
        new, self.kept = {**self.kept, **new}, {}
        words, before, self.preedit = new.get("text"), self.preedit, new.get("preedit")
        self.preedits.append(self.preedit)
        if words is not None:
            self.got.append((words,))
            if self.field is not None:
                self.say(self.field + words)
        elif self.field is not None and self.preedit != before:
            self.done()  # it says where its cursor is

    def on_picture(self, buffer):
        """The small bar: (width, height, premultiplied BGRA bytes)"""
        if not buffer:
            self.faults.append("there is a small bar that nobody can see: sway 1.12 ends when a dialog closes")
            return
        pool, at, w, h = self.buffers[buffer]
        self.bar = w, h, pool[at:at + w * h * 4]
        self.event(buffer, 0)

    def done(self):
        self.event(self.im, 5)
        self.serial += 1

    # ---- the application

    def say(self, field, cursor=None, anchor=None):
        """The text in the field is this; None: it does not tell."""
        self.field = field
        if field is not None:
            size = len(field if isinstance(field, bytes) else field.encode())
            cursor = size if cursor is None else cursor
            self.cursor = cursor, cursor if anchor is None else anchor
            self.event(self.im, 2, text(field) + u(*self.cursor))
            self.event(self.im, 3, u(0))
        self.event(self.im, 4, u(*self.kind))
        self.done()

    def enter(self, field="", purpose=0, hint=0):
        self.active, self.kind, self.preedit = True, (hint, purpose), None
        self.event(self.im, 0)
        self.say(field)

    def leave(self, done=True):
        self.active, self.preedit = False, None
        self.event(self.im, 1)
        if done:
            self.done()

    def answer(self):
        """There is a new input method: the application leaves its field and enters it again. GTK 3 does it like that."""
        self.event(self.im, 1)
        self.event(self.im, 3, u(1))
        self.done()
        self.active, self.preedit = True, None
        self.event(self.im, 0)
        self.say(self.field, *self.cursor)

    # ---- the real keyboard. As sway does it: its keys go into the grab when there is one, and a key is let go where it was
    # pressed

    def tell_mods(self):
        now = self.real_mods, self.real_keymap
        if now == self.told:
            return
        self.told = now
        if self.told_keymap != self.real_keymap:
            self.told_keymap = self.real_keymap
            fd = os.memfd_create("keymap")
            os.write(fd, self.real_keymap)
            self.event(self.grab, 0, u(1, len(self.real_keymap)), fd)
            self.event(self.grab, 3, u(*self.repeat))
        self.event(self.grab, 2, u(0, *self.real_mods))

    def real(self, name, pressed, bound=False):
        """bound: sway has something to do when it is pressed"""
        code = CODES[name]
        if self.grab:
            self.tell_mods()
        if pressed and self.grab and not bound:
            self.event(self.grab, 1, u(0, 0, code, 1))
        elif pressed and not bound:
            self.real_down.add(code)
            self.to_application(US, code, 1)
        elif not pressed and code in self.real_down:
            self.real_down.discard(code)
            self.to_application(US, code, 0)
        elif not pressed and self.grab:
            self.event(self.grab, 1, u(0, 0, code, 0))
        bit = {"Shift": SHIFT, "Ctrl": CTRL, "Alt": ALT, "Super": SUPER}.get(name)
        if bit:
            self.real_mods = (self.real_mods[0] | bit if pressed else self.real_mods[0] & ~bit, *self.real_mods[1:])
        elif name == "CapsLock" and pressed:
            self.real_mods = (self.real_mods[0], 0, self.real_mods[2] ^ CAPS, 0)
        if self.grab:
            self.tell_mods()
        else:
            self.mods = self.real_mods[0] | self.real_mods[2]

    # ---- the pointer, over the small bar

    def point(self, x, y):
        where = struct.pack("=2i", int(x * 256), int(y * 256))
        if self.over != self.popup:
            self.over = self.popup
            self.event(self.pointer, 0, u(0, self.popup) + where)
        self.event(self.pointer, 2, u(0) + where)

    def button(self, pressed):
        self.event(self.pointer, 3, u(0, 0, 0x110, pressed))

    def point_away(self):
        self.over = None
        self.event(self.pointer, 1, u(0, self.popup))


class Both(Shell):
    """psl-spaced and the compositor, for the same psl-shell"""
    comp = None

    def sockets(self):
        """The ones that can be read"""
        return [s for s in (self.sock, self.comp and (self.comp.conn or self.comp.server)) if s]

    def pump(self, seconds=0.0):
        end = time.monotonic() + seconds
        while True:
            if self.comp:
                self.comp.flush()
            left = end - time.monotonic()
            ready, _, _ = select.select(self.sockets(), [], [], max(0.0, left))
            if self.sock in ready:
                self._receive()
            if any(s is not self.sock for s in ready):
                self.comp.read()
            if not ready and left <= 0:
                return

    def asleep(self):
        """psl-shell and what it has started: how often each of them has gone to sleep. None: one of them does something."""
        pids, times = [self.proc.pid], []
        for pid in pids:
            try:
                with open("/proc/%d/status" % pid) as f:
                    status = f.read()
                with open("/proc/%d/task/%d/children" % (pid, pid)) as f:
                    pids += map(int, f.read().split())
            except (FileNotFoundError, ProcessLookupError):
                continue  # it has just ended
            if not re.search("\nState:\t[ST]", status):  # T: a test makes it stand still
                return None
            times.append((pid, re.search(r"voluntary_ctxt_switches:\t(\d+)", status)[1]))
        return times

    def settle(self):
        """Until psl-shell has done everything it was told, and sleeps. What it does later by itself is not waited for."""
        def idle():
            before = self.asleep()
            told = [fcntl.ioctl(s, termios.TIOCOUTQ, bytes(4)) for s in (self.sock, self.comp.conn) if s]
            busy = any(map(any, told)) or self.comp.out or select.select(self.sockets(), [], [], 0)[0]
            time.sleep(0.002)  # who waits for a file sleeps too, but not as long
            return before and not busy and self.asleep() == before
        self.wait(idle, text="psl-shell sleeps")

    def _on_commit(self, m, pairs, fds):
        self.drawn = m["id"], int(m["w"]), int(m["h"])
        super()._on_commit(m, pairs, fds)


class Case(unittest.TestCase):
    taken = False
    pinyin = None  # what makes words of letters: nothing

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="test-keyboard-")
        self.path = os.path.join(self.dir, "wayland")
        self.s = Both(EXE, start=False, env={
            "WAYLAND_DISPLAY": self.path,
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
            "PSL_SHELL_CONF": "/nonexistent",
            "PSL_SHELL_SYSROOT": self.dir,
            "PSL_SHELL_PINYIN": os.path.join(self.dir, "psl-pinyin"),
            "FAKEPINYIN": self.dir,
            "XDG_DATA_HOME": self.dir,
            "XDG_DATA_DIRS": self.dir,
            "LC_ALL": "C.UTF-8",
        })
        os.makedirs(os.path.join(self.dir, "dev/input"))
        if self.pinyin:
            with open(os.path.join(self.dir, "psl-pinyin"), "w") as f:
                f.write("#!/bin/sh\nexec '%s' -S -B '%s'\n" % (sys.executable, self.pinyin))
            os.chmod(f.name, 0o755)
        self.s.windows["app"] = dict(id="app", output="HEADLESS-2", w=1280, h=800, visible=1, min=0, locked=0, only=0, focus=1)
        self.begin()

    def begin(self):
        self.compositor()
        self.s.start()
        self.s.wait(lambda: self.comp.keymap and (self.taken or self.comp.im), text="it is a client of the compositor")
        self.drawn()
        # On a slow machine the library opens by itself before psl-shell has heard of the window (10.1), and the keyboard makes room.
        self.s.wait(lambda: self.s.mode in ("shut", "setup") or self.s.shown("bar:app"), text="it knows the window")
        if self.s.shown("library"):
            self.s.cmd("close library")
            self.s.wait_hidden("library")

    def compositor(self):
        """There is a new one."""
        self.s.comp = FakeCompositor(self.path, self.taken)

    def drawn(self):
        self.s.wait(lambda: "keyboard" in self.s.panels and self.s.panels["keyboard"].commits, text="there is a keyboard")

    def tearDown(self):
        rc, err = self.s.stop()
        while self.comp.conn:
            self.comp.read()
        self.comp.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Sanitizer", err)
        self.assertNotIn("runtime error", err)
        self.assertNotIn("too many", err)
        self.assertEqual(self.comp.faults, [])

    # ---- helpers

    @property
    def comp(self):
        return self.s.comp

    @property
    def regions(self):
        return self.s.panels["keyboard"].regions

    @property
    def up(self):
        return self.s.shown("keyboard")

    def call(self):
        self.s.cmd("keyboard")
        self.s.wait_shown("keyboard")

    def key(self, *names):
        for name in names:
            self.s.click("keyboard", "key:" + name)

    def switch(self, name, sample):
        """To another layer, where there is a key called sample"""
        self.assertNotIn("key:" + sample, self.regions)
        self.key(name)
        self.s.wait_region("keyboard", "key:" + sample)

    def by_hand(self, words):
        """As somebody types who looks for every key, on another layer when it is not on this one."""
        for c in words:
            name = NAMES.get(c, c.lower())
            if "key:" + name not in self.regions:
                self.switch("letters" if c.isalnum() else "signs", name)
            if c.isupper():
                self.key("shift")
            self.key(name)

    def plug(self, name, bus, keys):
        """The kernel has a new input device"""
        d = os.path.join(self.dir, "sys/class/input", name, "device")
        for path, text in (("id/bustype", bus), ("capabilities/key", keys)):
            os.makedirs(os.path.dirname(os.path.join(d, path)), exist_ok=True)
            with open(os.path.join(d, path), "w") as f:
                f.write(text + "\n")
        open(os.path.join(self.dir, "dev/input", name), "w").close()

    def unplug(self, name):
        shutil.rmtree(os.path.join(self.dir, "sys/class/input", name))
        os.unlink(os.path.join(self.dir, "dev/input", name))

    def press(self, name):
        """The key goes down. Returns what the messages about it say."""
        return self.s._press("keyboard", "key:" + name)[1]

    def let_go(self, where):
        self.s.send("click", *where)

    def typed(self, *want):
        """This has come since the last time, and nothing else."""
        self.s.wait(lambda: len(self.comp.got) >= len(want), text="%r is typed, so far %r" % (want, self.comp.got))
        self.s.settle()
        got, self.comp.got = self.comp.got, []
        self.assertEqual(got, list(want))

    def look_of(self, region, panel="keyboard"):
        """The pixels of a region, when nothing is pointed at"""
        self.s.look()
        self.s.settle()
        w, _, px = self.s.pixels(panel)
        r = self.s.panels[panel].regions[region]
        return b"".join(px[(y * w + int(r.x)) * 4:(y * w + int(r.x + r.w)) * 4] for y in range(int(r.y), int(r.y + r.h)))


class Keys(Case):
    """No text field: everything goes through the virtual keyboard."""

    def setUp(self):
        super().setUp()
        self.call()

    def test_regions(self):
        """Every point above the bar belongs to one key, and every key can be hit."""
        p = self.s.panels["keyboard"]
        self.assertEqual((p.kind, p.w, p.h), ("keyboard", WIDTH, HEIGHT))
        for layer, sample in ("letters", "q"), ("signs", "slash"), ("digits", "5"):
            if layer != "letters":
                self.switch(layer, sample)
            keys = [r for r in self.regions.values() if r.name.startswith("key:")]
            self.assertTrue(all(r.kind == "button" and r.w >= 56 and r.h >= 48 for r in keys), layer)
            self.assertTrue(all(r.x >= 0 and r.y >= KEYS and r.x + r.w <= WIDTH and r.y + r.h <= KEYS_END for r in keys), layer)
            self.assertEqual(sum(r.w * r.h for r in keys), WIDTH * (KEYS_END - KEYS), layer)
            for i, a in enumerate(keys):
                for b in keys[i + 1:]:
                    self.assertFalse(a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h, (layer, a.name, b.name))
            strip = [self.regions[name] for name in ("settings", "text", "move", "hide")]
            self.assertEqual([r.kind for r in strip], ["button", "area", "move", "button"])
            for r, next in zip(strip, strip[1:] + [None]):
                self.assertEqual((r.y, r.h), (KEYS_END, HEIGHT - KEYS_END))
                self.assertGreaterEqual(r.w, 56)
                self.assertLessEqual(r.x + r.w, next.x if next else WIDTH, r.name)
            self.assertEqual(strip[0].mid[0], WIDTH - strip[-1].mid[0], "one opposite the other")
        self.assertNotIn("key:language", self.regions)  # there is no psl-pinyin

    def test_layers(self):
        self.switch("signs", "slash")
        self.switch("digits", "5")
        self.switch("signs", "question")
        self.switch("letters", "q")
        # After a sign and a space, letters follow; a space alone changes nothing.
        self.switch("signs", "slash")
        self.key("space")
        self.s.settle()
        self.assertIn("key:slash", self.regions)
        self.key("comma", "space")
        self.s.wait_region("keyboard", "key:q")
        self.typed(" ", ",", " ")
        # It begins with the letters.
        self.switch("signs", "slash")
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.call()
        self.s.wait_region("keyboard", "key:q")

    def test_all_characters(self):
        words = "".join(chr(c) for c in range(32, 127))
        self.by_hand(words)
        self.typed(*words)
        self.s.cmd("type " + words[1:])
        self.typed(*words[1:])

    def test_other_keys(self):
        self.key("tab", "esc", "enter", "backspace", "left", "right", "signs", "up", "down", "home", "end", "page-up", "page-down", "delete")
        self.typed("Tab", "Esc", "Enter", "Backspace", "Left", "Right", "Up", "Down", "Home", "End", "PageUp", "PageDown", "Delete")

    def test_keymap(self):
        self.assertTrue(self.comp.keymap.startswith(b"xkb_keymap"))
        self.assertEqual(self.comp.keymap.find(b"\0"), len(self.comp.keymap) - 1, "the size counts the zero at the end")

    def test_shift(self):
        plain, digit, shift = (self.look_of("key:" + k) for k in ("q", "1", "shift"))
        self.key("shift")
        self.assertNotEqual((self.look_of("key:q"), self.look_of("key:shift")), (plain, shift))
        self.key("a", "a", "shift", "1", "1")
        self.typed("A", "a", "!", "1")
        self.assertEqual((self.look_of("key:q"), self.look_of("key:shift")), (plain, shift))
        # Twice quickly: until it is pressed again, and only for letters.
        self.key("shift", "shift")
        self.assertNotEqual(self.look_of("key:q"), plain)
        self.assertEqual(self.look_of("key:1"), digit)
        self.key("a", "b", "1", "signs", "letters", "c", "shift", "d")
        self.typed("A", "B", "1", "C", "d")
        # Twice slowly: on and off.
        self.key("shift")
        self.s.pump(0.9)
        self.key("shift", "a")
        self.typed("a")

    def test_ctrl(self):
        plain = self.look_of("key:ctrl")
        self.key("ctrl")
        self.assertNotEqual(self.look_of("key:ctrl"), plain)
        self.key("c", "c", "ctrl", "ctrl", "c", "ctrl", "shift", "c", "shift", "left", "left", "ctrl", "right", "ctrl", "backspace")
        self.typed("C-c", "c", "c", "C-C", "S-Left", "Left", "C-Right", "C-Backspace")
        self.key("shift", "shift", "ctrl", "c", "c")
        self.typed("C-c", "C")
        self.key("ctrl", "signs", "backslash")
        self.typed("C-\\")

    def test_repeat(self):
        """The first time after half a second, and then ten times a second (9.8)"""
        for name, stroke in ("backspace", "Backspace"), ("left", "Left"):
            before = time.monotonic()
            where = self.press(name)
            self.s.settle()
            times, start = [], time.monotonic()  # psl-shell has seen it go down between the two, also when it had other things to do
            while len(times) < 21:
                self.s.pump(0.005)
                times += [time.monotonic() - start] * (len(self.comp.got) - len(times))
                self.assertLess(time.monotonic() - start, 5, times)
            self.s.send("long", *where)
            self.s.send("up", *where, ("long", 1))
            self.s.settle()
            n = len(self.comp.got)
            self.assertLess(times[0], 0.65, times)
            self.assertGreaterEqual(times[0] + start - before, 0.49)
            self.assertGreaterEqual(times[20] + start - before, 2.47)
            self.assertLess(times[20] - times[0], 2.35, times)
            self.s.pump(0.4)
            self.typed(*[stroke] * n)
        # Let go before it repeats: once.
        where = self.press("backspace")
        self.s.pump(0.3)
        self.let_go(where)
        self.s.pump(0.7)
        self.typed("Backspace")

    def test_repeat_ends(self):
        """Also when nobody says that the key is let go."""
        for end in "moved", "hidden", "disconnected":
            where = self.press("right")
            self.s.pump(0.3)
            if end == "moved":
                self.s.send("up", *where, ("long", 0))
            elif end == "hidden":
                self.s.hide("keyboard", "outside")
            else:
                self.s.sock.close()
                self.s.accept()
                self.s.wait_shown("keyboard")  # by itself: "keyboard" would put it away again
            self.s.pump(0.8)
            self.assertEqual(self.comp.got, [], end)
            if not self.up:
                self.call()

    def test_let_go_while_psl_shell_is_busy(self):
        """A held key has come once. When the time comes for the second one, that it has been let go is waiting to be read."""
        for name, stroke in ("backspace", "Backspace"), ("left", "Left"):
            quick = False
            while not quick:  # else the machine has been so slow that the second one may have come before
                self.comp.got = []
                where = self.press(name)
                start = time.monotonic()
                self.s.wait(lambda: self.comp.got, text="it comes by itself")
                self.s.proc.send_signal(signal.SIGSTOP)
                quick = time.monotonic() - start < 0.59
                self.let_go(where)
                time.sleep(0.3)
                self.s.proc.send_signal(signal.SIGCONT)
                self.s.pump(0.4)
            self.typed(stroke)

    def test_shift_and_repeat(self):
        """Shift counts for all of it: the selection grows."""
        self.key("shift")
        where = self.press("left")
        self.s.wait(lambda: len(self.comp.got) > 2, text="it repeats")
        self.let_go(where)
        self.s.settle()
        self.assertEqual(set(self.comp.got), {"S-Left"})
        self.comp.got = []
        self.key("a")
        self.typed("a")

    def test_slow_pinch(self):
        """A letter does not repeat, and a slow pinch types it as well."""
        where = self.press("a")
        self.s.pump(1.0)
        self.assertEqual(self.comp.got, [])
        self.let_go(where)
        self.typed("a")
        self.s.hold("keyboard", "key:b")
        self.typed("b")

    def test_glance(self):
        """What is looked at is drawn again, and no more than that."""
        def now():
            self.s.settle()
            return self.s.pixels("keyboard")[2]
        plain = self.look_of("key:g")
        self.s.look("keyboard", "key:g")
        lit = now()
        self.s.look("keyboard", "key:h")
        self.assertNotEqual(now(), lit)
        id, w, h = self.s.drawn
        self.assertEqual(id, "keyboard")
        self.assertLessEqual(w * h, (2 * 66 + 16) * (64 + 16))
        self.assertEqual(self.look_of("key:g"), plain)
        where = self.press("g")
        pressed = now()
        self.assertNotEqual(pressed, lit)
        self.s.send("up", *where, ("long", 0))
        self.assertEqual(now(), lit)
        self.assertEqual(self.look_of("key:g"), plain)
        self.assertEqual(self.comp.got, [])

    def test_no_window(self):
        """What nobody sees is not typed into: sway leaves the focus with a window that has been minimised."""
        self.s.window("app", visible=0, min=1, focus=0)
        self.key("a")
        self.s.wait_shown("toast")
        self.s.settle()
        self.assertEqual(self.comp.got, [])
        self.s.window("app", visible=1, min=0, focus=1)
        self.key("a")
        self.typed("a")

    def test_not_on_the_keyboard(self):
        """Without a text field these are pressed on a keyboard that is made for them; afterwards the usual one is used."""
        many = "".join(chr(0x4e00 + i) for i in range(50))
        self.s.cmd("type a\u00e9\u4e2db" + many + "!")
        self.typed(*"a\u00e9\u4e2db" + many + "!")
        self.assertEqual(self.comp.boards[self.comp.last].names, US)
        self.s.cmd("type a\x01b")  # nobody can type that
        self.typed("a", "b")
        self.assertIn("1 characters", self.s.output())

    def test_move(self):
        """The handle belongs to psl-spaced; a click on it types nothing."""
        self.s.click("keyboard", "move")
        self.s.look("keyboard", "move")
        self.s.settle()
        self.assertEqual(self.comp.got, [])
        self.assertTrue(self.up)

    def test_control_centre(self):
        """It takes the place of the keyboard, and shows whether that is there, also when that changes while it is open."""
        self.s.cmd("open control")
        self.s.wait_shown("control")
        self.assertFalse(self.up)
        off = self.look_of("keyboard", "control")
        self.call()
        on = self.look_of("keyboard", "control")
        self.assertNotEqual(on, off)
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.assertEqual(self.look_of("keyboard", "control"), off)

    def conf(self, key):
        """What the file with the settings says"""
        try:
            with open(os.path.join(self.s.dir, "config/psl-desktop/shell.conf")) as f:
                return next((line.split("=")[1].strip() for line in f if line.startswith(key + "=")), None)
        except FileNotFoundError:
            return None

    def test_distance(self):
        """How far away the user has put it is kept, but not that it was far away (3.8). psl-spaced gets it with the settings."""
        self.assertEqual(self.s.settings["keyboard_distance"], "0.45")
        for told, kept in ("0.62", "0.62"), ("1.4", "1"), ("0.3", "0.3"), ("0.7", "0.7"), ("0.2", "0.3"), ("0.45", None):
            self.s.send("moved", ("id", "keyboard"), ("distance", told))
            self.s.wait(lambda: self.conf("keyboard_distance") == kept, text="it is kept that it was at %s" % told)
            self.assertEqual(float(self.s.settings["keyboard_distance"]), float(kept or 0.45))  # that is not in the file
        # Something else has been moved, or it is where it was.
        n = len(self.s.sent("set"))
        for m in (("id", "app"), ("distance", "0.8")), (("id", "dock"), ("distance", "0.8")), (("id", "keyboard"),), \
                (("id", "keyboard"), ("distance", "0.45")), (("id", "keyboard"), ("distance", "far")):
            self.s.send("moved", *m)
        self.s.pump(0.7)
        self.assertEqual((len(self.s.sent("set")), self.conf("keyboard_distance")), (n, None))

    def test_no_settings(self):
        """They are not installed: it says so, and nothing else happens."""
        self.s.click("keyboard", "settings")
        self.s.wait_shown("toast")
        self.assertTrue(self.up)
        self.assertEqual(self.s.sent("expect"), [])
        self.assertFalse(os.path.exists(os.path.join(self.s.dir, "psl-desktop/settings-page")))


class ByHand(Case):
    """Somebody has written into the file with the settings."""

    def begin(self):
        os.makedirs(os.path.join(self.s.dir, "config/psl-desktop"))
        with open(os.path.join(self.s.dir, "config/psl-desktop/shell.conf"), "w") as f:
            f.write("keyboard_distance=1.3\n")
        super().begin()

    def test_distance(self):
        """The keyboard opens 0.30 to 1.0 m away. What is nearer or farther counts as that (3.8), what is no number as nothing."""
        self.assertEqual(float(self.s.settings["keyboard_distance"]), 1)
        for said, told in ("0.1", 0.3), ("0.8", 0.8), ("far", 0.8), ("-2", 0.3), ("nan", 0.3), ("7", 1), ("inf", 1), ("0.45", 0.45), \
                ("1 m", 0.45):
            self.s.cmd("set keyboard_distance " + said)
            self.s.settle()
            self.assertEqual(float(self.s.settings["keyboard_distance"]), told, said)


class WithSettings(Case):
    def begin(self):
        os.makedirs(os.path.join(self.dir, "applications"))
        with open(os.path.join(self.dir, "applications/psl-settings.desktop"), "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Settings\nExec=true\n")
        super().begin()

    def test_settings(self):
        """The sign opposite the one that puts it away: the settings open in front of the user at the page of the keyboard, which
        makes room for them. It is put away as with the other one."""
        self.comp.enter("text")
        self.s.wait_shown("keyboard")
        self.s.click("keyboard", "settings")
        self.s.wait_hidden("keyboard")
        self.assertNotIn("now", self.s.sent("hide", id="keyboard")[-1], "it fades out")
        self.assertEqual([m["id"] for m in self.s.sent("expect")], ["psl-settings"])
        self.assertNotIn("from", self.s.sent("expect")[0])
        with open(os.path.join(self.s.dir, "psl-desktop/settings-page")) as f:
            self.assertEqual(f.read().split(), ["keyboard"])
        self.comp.leave()
        self.s.settle()
        self.comp.enter("text")
        self.s.pump(0.3)
        self.assertFalse(self.up)


class Fields(Case):
    """With a text field that has the focus."""

    def test_comes_and_goes(self):
        """Soon after the field has been left it is not there any more. It fades out only when the user puts it away."""
        self.assertFalse(self.up)
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        start = time.monotonic()
        self.comp.leave()
        self.s.wait_hidden("keyboard")
        self.assertGreater(time.monotonic() - start, 0.14)
        self.assertLess(time.monotonic() - start, 0.27)
        self.assertEqual(self.s.sent("hide", id="keyboard")[-1].get("now"), "1")
        for put_away in lambda: self.s.click("keyboard", "hide"), lambda: self.s.cmd("keyboard"):
            self.comp.enter("some text")
            self.s.wait_shown("keyboard")
            put_away()
            self.s.wait_hidden("keyboard")
            self.assertNotIn("now", self.s.sent("hide", id="keyboard")[-1])
            self.comp.leave()
            self.comp.enter("other")
            self.s.wait_shown("keyboard")
            self.comp.leave()
            self.s.wait_hidden("keyboard")
        # From field to field it stays.
        self.comp.enter()
        self.s.wait_shown("keyboard")
        for _ in range(3):
            quick = False
            while not quick:  # else the machine has been so slow that the keyboard may have gone before
                hides, start = len(self.s.sent("hide", id="keyboard")), time.monotonic()
                self.comp.leave()
                self.s.settle()
                self.comp.enter()
                self.comp.flush()
                quick = time.monotonic() - start < 0.1
                self.s.pump(0.4)
            self.assertEqual(len(self.s.sent("hide", id="keyboard")), hides)

    def test_the_next_field_while_psl_shell_is_busy(self):
        """It has come in time, but is read later than that. The keyboard stays all the same."""
        quick = False
        while not quick:  # else the machine has been so slow that the keyboard may have gone before
            self.comp.enter("some text")
            self.s.wait_shown("keyboard")
            self.s.settle()
            hides, start = len(self.s.sent("hide", id="keyboard")), time.monotonic()
            self.comp.leave()
            self.s.settle()
            self.s.proc.send_signal(signal.SIGSTOP)
            quick = time.monotonic() - start < 0.1
            self.comp.enter("other")
            self.comp.flush()
            time.sleep(0.3)
            self.s.proc.send_signal(signal.SIGCONT)
            self.s.settle()
        self.assertTrue(self.up)
        self.assertEqual(len(self.s.sent("hide", id="keyboard")), hides)

    def test_a_panel_opens(self):
        """It takes the place of the keyboard (3.4), which does not come back by itself when the panel closes."""
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        hides = len(self.s.sent("hide", id="keyboard"))
        self.s.cmd("open notes")
        self.s.wait_shown("notes")
        self.assertFalse(self.up)
        self.s.cmd("close notes")
        self.s.wait_hidden("notes")
        self.s.pump(0.5)
        self.assertFalse(self.up)
        self.comp.leave()
        self.s.settle()
        self.comp.enter("some text")  # as after the user has put it away
        self.s.pump(0.4)
        self.assertFalse(self.up)
        self.assertEqual(len(self.s.sent("hide", id="keyboard")), hides, "psl-spaced has done it")
        self.s.tap("app", 300, 200)
        self.comp.say("some text")
        self.s.wait_shown("keyboard")
        # When it had been called it is the same.
        self.s.cmd("keyboard")
        self.s.wait_hidden("keyboard")
        self.call()
        self.s.home()
        self.s.wait_shown("library")
        self.assertFalse(self.up)
        self.s.home()
        self.s.wait_hidden("library")
        self.s.pump(0.4)
        self.assertFalse(self.up)

    def test_a_panel_is_quicker(self):
        """The user opens a panel just when a window has come up, before the cursor is in the field of it: the keyboard makes room (3.4),
        whichever of the two was asked for first. It does not come when the panel closes, but when the field is clicked."""
        texts = iter(range(100))

        def opened(panel, *steps):
            text = "text %d" % next(texts)
            for step in steps:
                {"panel": lambda: self.s.cmd("open " + panel), "there": lambda: self.s.wait_shown(panel),
                 "field": lambda: self.comp.enter(text)}[step]()
            self.s.wait_shown(panel)
            self.s.pump(0.4)
            self.assertFalse(self.up)
            self.assertTrue(self.s.shown(panel))
            self.s.cmd("close " + panel)
            self.s.wait_hidden(panel)
            self.s.pump(0.3)
            self.assertFalse(self.up)
            self.s.tap("app", 300, 200)
            self.comp.say(text)
            self.s.wait_shown("keyboard")
            self.comp.leave()
            self.s.wait_hidden("keyboard")
        for panel in "library", "control", "tasks", "notes", "spaces":
            for steps in ("panel", "there", "field"), ("panel", "field"), ("field", "panel"):
                with self.subTest(panel=panel, steps=steps):
                    opened(panel, *steps)

    def comes_up(self, new):
        """psl-spaced tells of a window when it comes up. It has the focus from then on, and both are told in one go"""
        self.s.busy = True
        for id in [w["id"] for w in self.s.windows.values() if w["focus"]]:
            self.s.window(id, focus=0)
        self.s.window(new)
        self.s.busy = False

    def test_quicker_than_its_window(self):
        """An application has its cursor in a field before psl-spaced knows of its window: the field belongs to that all the same,
        not to the window that has the focus until then."""
        for panel in None, "library":
            with self.subTest(panel=panel):
                new = "new" + (panel or "")
                if panel:
                    self.s.cmd("open " + panel)
                    self.s.wait_shown(panel)
                self.comp.enter(None, TERMINAL)
                if panel:
                    self.s.settle()
                    self.assertFalse(self.up)
                    self.s.hide(panel, "window")
                else:
                    self.s.wait_shown("keyboard")
                self.comes_up(new)
                self.s.settle()
                self.s.wait_shown("keyboard")
                self.s.click("keyboard", "hide")
                self.s.wait_hidden("keyboard")
                self.s.tap(new, 300, 200)
                self.s.wait_shown("keyboard")
                self.comp.leave()
                self.s.wait_hidden("keyboard")

    def test_only_when_asked(self):
        """keyboard=asked: somebody has a real one. Called, it stays until it is put away."""
        self.s.cmd("set keyboard asked")
        self.s.settle()
        self.comp.enter("some text")
        self.s.pump(0.4)
        self.assertFalse(self.up)
        self.call()
        self.comp.leave()
        self.s.pump(0.4)
        self.assertTrue(self.up)
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.comp.enter("other")
        self.s.pump(0.4)
        self.assertFalse(self.up)
        self.comp.leave()
        self.s.settle()
        self.s.cmd("set keyboard auto")  # psl-shell asks where the cursor is, if there is one
        self.s.settle()
        self.comp.enter("third")
        self.s.wait_shown("keyboard")

    def told(self):
        return [m["physical_keyboard"] for m in self.s.sent("set")]

    def test_a_real_one(self):
        """By USB or Bluetooth, with letters: then this one does not come by itself, and psl-spaced is told (5.7)."""
        self.assertEqual(set(self.told()), {"0"})
        for name, bus, keys in (("event0", "0019", "40 0 10000000000000 0"),  # keys of the headset
                                ("event1", "0006", LETTERS),                    # one that a program has made
                                ("event2", "0003", "70000 0 0 0 0"),            # a mouse
                                ("mouse0", "0003", LETTERS)):                   # not an event device
            self.plug(name, bus, keys)
        self.s.pump(0.4)
        self.assertEqual(set(self.told()), {"0"})
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        for bus in ("0003", "0005"):
            self.plug("event7", bus, LETTERS)
            self.s.wait_hidden("keyboard")
            self.assertEqual(self.told()[-1], "1")
            self.comp.leave()
            self.s.settle()
            self.comp.enter("other text " + bus)
            self.s.pump(0.4)
            self.assertFalse(self.up)
            self.call()  # it comes when it is called, and stays when another one is plugged in
            self.plug("event8", bus, LETTERS)
            self.s.pump(0.4)
            self.assertTrue(self.up)
            self.s.click("keyboard", "hide")
            self.s.wait_hidden("keyboard")
            self.unplug("event8")
            self.s.pump(0.3)
            self.assertEqual(self.told()[-1], "1")
            self.unplug("event7")
            self.s.wait(lambda: self.told()[-1] == "0", text="psl-spaced is told that it is gone")
            self.s.settle()  # psl-shell asks where the cursor is
            self.comp.leave()
            self.s.settle()
            self.comp.enter("third text " + bus)
            self.s.wait_shown("keyboard")

    def test_menu_of_a_window(self):
        """The keyboard comes when it is there already, and begins right below the bar: the menu goes above it, and stays there."""
        self.s.wait_shown("bar:app")
        self.s.click("bar:app", "move")
        self.assertEqual(self.s.wait_shown("menu").at[1:3], (107, "below"))
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        self.s.wait(lambda: self.s.panels["menu"].at[1:3] == (24, "above"), text="the menu is above the bar")
        self.comp.leave()
        self.s.wait_hidden("keyboard")
        self.assertTrue(self.s.shown("menu"))
        self.assertEqual(self.s.panels["menu"].at[1:3], (24, "above"))

    def test_put_away(self):
        """Then it comes by itself only in another field."""
        self.comp.enter("zero")
        self.s.wait_shown("keyboard")
        for _ in range(2):  # the second time there is nothing to be closed
            self.s.cmd("close keyboard")
            self.s.wait_hidden("keyboard")
            self.comp.leave()
            self.s.settle()
            self.comp.enter("zero")
            self.s.pump(0.2)
            self.assertFalse(self.up, "the same field")
        self.comp.leave()
        self.comp.enter("one")
        self.s.wait_shown("keyboard")
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.comp.say("one two")
        self.comp.leave()
        self.s.settle()
        self.comp.enter("one two")
        self.s.settle()
        self.assertFalse(self.up, "the same field")
        self.comp.leave()
        self.comp.enter("three")
        self.s.wait_shown("keyboard")
        self.comp.leave()
        self.comp.enter("one two")
        self.s.pump(0.4)
        self.assertTrue(self.up)
        # The same with fields that are empty: from one to the next there is no pause.
        for pause, up in (0.2, False), (0, True):
            self.comp.leave()
            self.comp.enter("")
            self.s.settle()
            self.s.cmd("keyboard")
            self.s.wait_hidden("keyboard")
            self.comp.leave()
            if pause:
                self.s.pump(pause)
            self.comp.enter("")
            self.s.settle()
            self.assertEqual(self.up, up, pause)
            self.comp.leave()
            self.comp.enter("other")
            self.s.wait_shown("keyboard")

    def test_the_next_window(self):
        """An application that is opened again gets the name that its window had (10.3). What is in it is another field, however alike
        they look: the keyboard comes, although it has been put away in the one before."""
        def by_a_panel():
            self.s.cmd("open notes")
            self.s.wait_shown("notes")
            self.s.cmd("close notes")
            self.s.wait_hidden("notes")

        def opened():
            self.s.window("app", focus=1)
            self.comp.enter(None, TERMINAL)
            self.s.wait_shown("keyboard")
        opened()
        self.s.window("other", focus=0)
        for put_away in lambda: self.s.click("keyboard", "hide"), by_a_panel:
            for other in False, True:  # it has the focus next
                for first in self.comp.leave, lambda: self.s.gone("app"):
                    with self.subTest(put_away=put_away, other=other, first=first):
                        put_away()
                        self.s.wait_hidden("keyboard")
                        first()
                        if other:
                            self.s.window("other", focus=1)
                        self.s.settle()
                        (self.comp.leave if "app" not in self.s.windows else lambda: self.s.gone("app"))()
                        self.s.settle()
                        self.s.window("other", focus=0)
                        opened()

    def test_the_button_when_it_has_just_gone(self):
        """It goes with its field while the click on its button is on the way: that does not bring it back."""
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        _, where = self.s._press("keyboard", "hide")
        self.comp.leave()
        self.s.wait_hidden("keyboard")
        self.s.send("click", *where)
        self.s.pump(0.5)
        self.assertFalse(self.up)

    def test_same_field_again(self):
        """Applications enter the field they are in once more, without leaving it: nothing changes."""
        self.comp.enter("text")
        self.s.wait_shown("keyboard")
        self.switch("signs", "slash")
        self.comp.enter("text")
        self.s.pump(0.5)
        self.assertTrue(self.up)
        self.assertIn("key:slash", self.regions)
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.comp.enter("text")
        self.s.settle()
        self.assertFalse(self.up)

    def test_called(self):
        """What the user has called stays until they put it away."""
        self.call()
        self.comp.enter("text")
        self.s.settle()
        self.comp.leave()
        self.s.pump(0.6)
        self.assertTrue(self.up)
        self.s.cmd("keyboard")
        self.s.wait_hidden("keyboard")
        self.comp.enter("text")
        self.s.wait_shown("keyboard")

    def test_minimised(self):
        """The field is not left, but it is out of sight."""
        self.comp.enter("text")
        self.s.wait_shown("keyboard")
        self.s.window("app", visible=0, min=1, focus=0)
        self.s.wait_hidden("keyboard")
        self.s.window("app", visible=1, min=0, focus=1)
        self.s.wait_shown("keyboard")
        self.key("a")
        self.typed(("a",))
        # A field that is entered out of sight has to wait.
        self.s.window("app", visible=0, min=1, focus=0)
        self.comp.leave()
        self.s.wait_hidden("keyboard")
        self.comp.enter("text")
        self.s.settle()
        self.assertFalse(self.up)
        self.s.window("app", visible=1, min=0, focus=1)
        self.s.wait_shown("keyboard")

    def test_types(self):
        self.comp.enter("")
        self.s.wait_shown("keyboard")
        words = "Hello, world: 42"
        for c in words:  # one at a time: what is typed while another one is on its way comes in one piece
            self.by_hand(c)
            self.typed((c,))
        self.assertEqual(self.comp.field, words)
        # What is not text goes there as keys.
        self.key("backspace", "enter", "left", "ctrl", "a", "tab")
        self.typed("Backspace", "Enter", "Left", "C-a", "Tab")
        self.s.cmd("type one\ntwo caf\u00e9 \u4e2d\u6587")
        self.typed(("one",), "Enter", ("two caf\u00e9 \u4e2d\u6587",))

    def test_too_late(self):
        """The application says something while text is on its way: it comes once, and in order."""
        self.comp.enter("")
        self.s.wait_shown("keyboard")
        self.comp.meanwhile = [self.comp.done] * 3
        self.s.cmd("type first\nsecond")
        self.typed(("first",), "Enter", ("second",))
        self.assertEqual(self.comp.lost[:3], ["first"] * 3)
        self.comp.meanwhile = [self.comp.done]
        for c in "quick":
            self.let_go(self.press(c))
        self.s.settle()
        self.assertEqual("".join(t for t, in self.comp.got), "quick")

    def test_left_while_typing(self):
        """What has not arrived when the field is left goes to what has the focus then, as from any keyboard."""
        self.comp.enter("")
        self.s.wait_shown("keyboard")
        self.comp.meanwhile = [self.comp.leave]
        self.s.cmd("type ab")
        self.typed("a", "b")
        self.assertEqual(self.comp.lost, ["ab"])

    def test_terminal(self):
        """It gets keys. Only what no key has comes as text."""
        self.comp.enter(None, TERMINAL)
        self.s.wait_shown("keyboard")
        self.key("l", "s", "enter")
        self.typed("l", "s", "Enter")
        self.s.cmd("type a\u4e2db")
        self.typed("a", ("\u4e2d",), "b")

    def test_digits_first(self):
        for purpose in range(14):
            self.comp.enter("%d" % purpose, purpose)
            self.s.wait_shown("keyboard")
            self.s.settle()
            self.assertEqual("key:q" in self.regions, purpose not in (2, 3, 4, 9, 10, 11, 12), purpose)
            self.comp.leave()
        self.comp.enter("again")
        self.s.wait_region("keyboard", "key:q")

    def test_preview(self):
        """The text in front of the cursor is shown, but not when it is secret."""
        self.comp.enter(None)
        self.s.wait_shown("keyboard")
        empty = self.look_of("text")
        seen = []
        for words, cursor in ("", None), ("word", None), ("word", 2), ("line\nword", None), ("x" * 500 + " end", None), ("\u4e2d" * 200, None):
            self.comp.say(words, cursor)
            seen.append(self.look_of("text"))
            self.assertNotEqual(seen[-1], empty, words)
        self.assertEqual(seen[1], seen[3], "only the line with the cursor")
        self.assertEqual(len(set(seen)), 5)
        for hint, purpose in (0, PASSWORD), (0, 9), (0x40, 0), (0x80, 0), (0xc0, NUMBER):
            self.comp.leave()
            self.comp.enter("secret", purpose, hint)
            self.s.settle()
            key = "a" if purpose in (0, PASSWORD) else "1"
            self.key(key)
            self.typed((key,))
            self.assertEqual(self.look_of("text"), empty, (hint, purpose))

    def test_nothing_is_written(self):
        """What is typed never gets into the log."""
        self.comp.enter("", PASSWORD, 0x40)
        self.s.wait_shown("keyboard")
        self.by_hand("Tr0ub4dor")
        self.s.cmd("type correct horse \u4e2d\u6587 battery")
        self.comp.leave()
        self.s.settle()
        self.s.cmd("type staple \u4e2d\u6587 wire")
        self.s.settle()
        log = self.s.output().lower()
        for word in "tr0ub", "correct", "horse", "battery", "staple", "wire", "\u4e2d":
            self.assertNotIn(word, log)

    def test_strange_fields(self):
        """Whatever the application says, psl-shell goes on."""
        rnd = random.Random(7)
        for i in range(400):
            words = bytes(rnd.choice((0x41, 0x0a, 0xe4, 0xb8, 0xad, 0xff, 0x80, 0xf0)) for _ in range(rnd.choice((0, 1, 5, 127, 128, 129, 3000))))
            self.comp.kind = rnd.choice((0, 0x40, 0xffffffff)), rnd.choice((0, 3, 8, 13, 99, 0xffffffff))
            what = rnd.random()
            if what < 0.2:
                self.comp.enter(words, *self.comp.kind)
            elif what < 0.3:
                self.comp.leave()
            elif what < 0.4:
                self.comp.event(self.comp.im, rnd.choice((0, 1)))
                self.comp.event(self.comp.im, rnd.choice((0, 1)))
            else:
                self.comp.say(words, rnd.choice((0, 1, 126, len(words), len(words) + 1, 0xffffffff)))
            if i % 10 == 0:
                self.s.pump(0.02)
        self.comp.leave()
        self.comp.enter("fine")
        self.s.settle()
        self.assertTrue(self.up)
        self.key("a")
        self.typed(("a",))


class Sway:
    """In front of a Case: sway is there as well."""

    def begin(self):
        path = self.s.env["SWAYSOCK"] = os.path.join(self.dir, "sway")
        self.sway = FakeSway(path)
        self.addCleanup(self.sway.stop)
        self.sway.add("app", "app", "The window")
        super().begin()
        self.s.wait(lambda: self.sway.listeners, text="it listens to sway")


class Held(Sway, Case):
    """Backspace is held, and something else comes to the front: there it deletes nothing (9.8). The same with a real keyboard."""

    def other_window(self):
        front = "other" if self.s.windows["app"]["focus"] else "app"
        self.s.window("app" if front == "other" else "other", focus=0)
        self.s.window(front, focus=1)

    def dialog(self):
        """It opens or closes."""
        self.sway.dialog("app")

    def test_somewhere_else(self):
        self.call()
        for begun in False, True:
            for what in self.other_window, self.other_window, self.dialog, self.dialog:
                where = self.press("backspace")
                if begun:
                    self.s.wait(lambda: len(self.comp.got) > 1, 2, "it repeats")
                else:
                    self.s.pump(0.1)
                what()
                self.s.settle()
                self.assertEqual(bool(self.comp.got), begun)
                self.comp.got = []
                self.s.pump(0.7)
                self.s.send("long", *where)
                self.s.send("up", *where, ("long", 1))
                self.typed()
                self.key("backspace")
                self.typed("Backspace")


class Clicking(Case):
    """The user has put the keyboard away."""

    def field(self, words="some text", purpose=0, hint=0):
        """It has the focus, and the keyboard has been put away in it."""
        if self.comp.active:
            self.comp.leave()
        self.comp.enter(words, purpose, hint)
        self.s.wait_shown("keyboard")
        self.s.settle()  # it may be there since the field before this one
        self.put_away()

    def put_away(self):
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.s.settle()
        self.comp.asked = 0

    def queued(self):
        """So long psl-shell and this program have had something to do and got no processor, in seconds"""
        waited = 0
        for pid in os.getpid(), self.s.proc.pid:
            try:
                with open("/proc/%d/schedstat" % pid) as f:
                    waited += int(f.read().split()[1])
            except FileNotFoundError:
                pass  # not every kernel counts it
        return waited / 1e9

    def click(self, window="app"):
        self.at, self.waited = time.monotonic(), self.queued()
        self.s.tap(window, 300, 200)

    def comes(self, first, last):
        """Not sooner and not later after the click. When the machine stands still or has other things to do, that does not count as
        being late."""
        now, still = self.at, 0
        while not self.up and now - self.at < 30:
            self.s.pump(0.01)
            before, now = now, time.monotonic()
            still += max(0, now - before - 0.05)
        self.assertTrue(self.up)
        self.assertGreater(now - self.at, first)
        self.assertLess(now - self.at - max(still, self.queued() - self.waited), last)
        self.s.settle()
        self.assertEqual([w for w in self.comp.lost if w is not None], [])  # pinyin is only said once more

    def stays_away(self):
        self.s.pump(0.7)
        self.assertFalse(self.up)

    def asked_twice(self):
        """Or more often: when the machine is busy, some of the answers are late, and they do not count."""
        self.assertIn(self.comp.asked, range(2, 10))


class Clicks(Clicking):
    """A click into the text field brings it back, one beside it does not (9.8). What the application says about a click is what
    GTK 3, Thunar, NetSurf and foot say."""

    def test_told(self):
        """Where the cursor is already, behind the end of the text and in an empty field the application says the same once more,
        with the click. It is not asked. Which of the two comes here first does not matter."""
        for words, purpose, hint in ("some text", 0, 0), ("", 0, 0), ("\u25cf\u25cf\u25cf", PASSWORD, 0xc0):
            for click_first in True, False:
                self.field(words, purpose, hint)
                if click_first:
                    self.click()
                self.comp.say(words)
                self.comp.flush()
                if not click_first:
                    self.click()
                self.comes(0, 0.12)
                self.assertEqual(self.comp.asked, 0)

    def test_entered(self):
        """The focus was with something else in the window, a list for instance: the click takes it back to the same field."""
        self.field()
        for slowly in False, True:
            self.comp.leave()
            self.s.settle()
            self.click()
            if slowly:
                self.s.pump(0.2)
            self.comp.enter("some text")
            self.comes(0, 0.35)
            self.put_away()
        # When the application enters it by itself, or that late, it was not the click.
        for clicked in False, True:
            self.comp.leave()
            self.s.settle()
            if clicked:
                self.click()
                self.s.pump(0.4)
            self.comp.enter("some text")
            self.stays_away()

    def test_moved(self):
        """Farther away in the text of the same field: GTK 3 says nothing. It is asked where the cursor is now, and that is all
        that comes of it."""
        for words, cursor, purpose, hint in ("some text", (2, 2), 0, 0), ("some text", (0, 9), 0, 0), \
                ("\u25cf\u25cf\u25cf", (3, 3), PASSWORD, 0xc0):  # a word is marked, by two quick clicks for instance
            self.field(words, purpose, hint)
            self.click()
            self.comp.cursor = cursor
            self.comes(0.14, 0.4)
            self.assertEqual(self.comp.asked, 1)
            self.key("a")
            self.typed(("a",))
            self.assertEqual(self.comp.lost, [])

    def test_a_panel_opens(self):
        """The user opens a panel before it is known that the click was for the field: no keyboard beside the panel (3.4), and none
        when that closes. The next click brings it."""
        for i, panel in enumerate(("library", "control", "tasks", "notes", "spaces")):
            self.field()
            self.click()
            self.s.cmd("open " + panel)
            self.s.wait_shown(panel)
            self.comp.cursor = i, i
            self.stays_away()
            self.s.cmd("close " + panel)
            self.s.wait_hidden(panel)
            self.stays_away()
            self.click()
            self.comp.cursor = 9 - i, 9 - i
            self.comes(0.14, 0.4)

    def test_a_panel_opens_while_the_fingers_are_closed(self):
        """The click comes when they open. A pinch that begins later closes the panel first, and then the keyboard comes."""
        for i, panel in enumerate(("library", "control", "tasks", "notes", "spaces")):
            self.field()
            self.s.cmd("open " + panel)
            self.s.wait_shown(panel)
            self.click()
            self.comp.cursor = i, i
            self.stays_away()
            self.assertTrue(self.s.shown(panel))
            self.s.cmd("close " + panel)
            self.s.wait_hidden(panel)
            self.stays_away()
            self.click()
            self.comp.cursor = 9 - i, 9 - i
            self.comes(0.14, 0.4)

    def test_moved_before(self):
        """The cursor has been moved with the keyboard, which the application need not say: that is known before the click."""
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        self.comp.cursor = 4, 4
        self.put_away()
        self.click()
        self.stays_away()
        self.click()
        self.comp.cursor = 5, 5
        self.comes(0.14, 0.4)

    def test_another_line(self):
        """Of a text with several paragraphs the application tells only the one with the cursor."""
        for words, line, cursor in ("one line", "two lines", 8), ("one line", "one", 3), ("one line", "one li", 6), ("one line", "", 0), \
                ("", "two lines", 9):
            self.field(words)
            self.click()
            self.comp.field, self.comp.cursor = line, (cursor, cursor)
            self.comes(0.14, 0.4)

    def test_beside(self):
        """A button, a word, an empty place: the field keeps the focus, and the application says nothing. It is asked twice for every
        click, and the field goes on as before."""
        for words in "some text", "":
            self.field(words)
            for _ in range(2):
                self.comp.asked = 0
                self.click()
                self.stays_away()
                self.asked_twice()
            self.s.cmd("type b")
            self.typed(("b",))
            self.assertEqual(self.comp.lost, [])
        # A list takes the focus.
        self.field()
        self.click()
        self.comp.leave()
        self.stays_away()
        self.assertEqual(self.comp.asked, 0)

    def test_a_button_changes_the_text(self):
        """As the one of NetSurf does that goes back: another address stands in the field."""
        self.field("http://one/")
        self.click()
        self.comp.say("http://two/")
        self.stays_away()
        self.click()
        self.comp.say("http://two/")
        self.comes(0, 0.12)

    def test_the_text_changes_and_nobody_says_so(self):
        """That is how GTK 3 does it. After a new text the cursor is in front of it, and what is added behind the cursor leaves it
        there; a button that types or deletes moves it by one character. A pinch into that text is still found."""
        for words, at, new, cursor in ("http://one/", 11, "http://two/", 0), ("http://one/", 0, "http://two/", 0), \
                ("one two", 3, "one two three", 3), ("one two", 7, "one two three", 7), ("", 0, "7", 1), ("7", 1, "78", 2), \
                ("78", 2, "7", 1), ("\u4f60", 3, "\u4f60\u597d", 6), ("\u4f60\u597d", 6, "\u4f60", 3):
            for clicked in True, False:  # that did it, or it has happened before
                self.comp.enter(words)
                self.s.wait_shown("keyboard")
                self.comp.cursor = at, at
                self.put_away()
                if clicked:
                    self.click()
                self.comp.field, self.comp.cursor = new, (cursor, cursor)
                if not clicked:
                    self.click()
                self.stays_away()
                self.asked_twice()
                self.click()
                self.comp.field, self.comp.cursor = "text \u2014 " + new, (4, 4)
                self.comes(0.14, 0.4)
                self.comp.leave()
                self.s.wait_hidden("keyboard")

    def test_it_comes_by_itself_again(self):
        """While it did not, the cursor was somewhere else and nobody has asked for it. That is not taken for a pinch."""
        for begin, end in (lambda: self.plug("event0", "0003", LETTERS), lambda: self.unplug("event0")), \
                (lambda: self.s.cmd("set keyboard asked"), lambda: self.s.cmd("set keyboard auto")):
            self.field()
            begin()
            self.s.pump(0.5)
            self.comp.cursor = 2, 2
            self.comp.asked = 0
            end()
            self.s.wait(lambda: self.comp.asked == 1, 2, "it is asked")
            self.click()
            self.stays_away()
            self.click()
            self.comp.cursor = 3, 3
            self.comes(0.14, 0.4)

    def test_the_window_gets_the_focus(self):
        """With the pinch, before the click: then it enters its field again, whatever is clicked."""
        self.field()
        for cursor in None, (3, 3):
            self.comp.leave()
            self.s.window("app", focus=0)
            self.s.window("other", focus=1)
            self.s.settle()
            self.s.window("other", focus=0)
            self.s.window("app", focus=1)
            self.comp.enter("some text")
            self.s.settle()
            self.s.pump(0.1)
            self.assertFalse(self.up)
            self.click()
            if cursor:
                self.comp.cursor = cursor
                self.comes(0.14, 0.4)
            else:
                self.stays_away()

    def test_a_pinch_gives_the_focus(self):
        """There are two windows with fields, and the keyboard has been put away in the other one. A pinch into this one gives it the
        focus, and its application enters its field once more: that brings no keyboard, only a pinch into the field does. When the
        focus comes from the dock, or the cursor goes into another field afterwards, it comes by itself."""
        def here(pinched):
            self.s.window("app", focus=0)
            self.s.window("other", focus=1)
            self.field(None, TERMINAL)
            self.comp.leave()
            self.s.window("other", focus=0)
            self.s.window("app", focus=1, pinched=pinched)
            self.comp.enter("some text")

        def another_field():
            self.comp.leave()
            self.comp.enter("another text")
            self.s.wait_shown("keyboard")
            self.put_away()
        for cursor in None, (3, 3), None:
            here(True)
            self.s.pump(0.2)
            self.assertFalse(self.up)
            self.click()
            if cursor:
                self.comp.cursor = cursor
                self.comes(0.14, 0.4)
                self.put_away()
            else:
                self.stays_away()
            another_field()
            here(False)
            self.s.wait_shown("keyboard")
            self.put_away()
        here(True)  # the hand holds on, and pulls: there is no click
        self.s.pump(1.2)
        self.assertFalse(self.up)
        another_field()

    def test_the_click_comes_before_the_focus(self):
        """The same with a quick pinch, or with an application that is busy: it hears of the click and of the focus at once, and enters
        its field because of the focus after psl-shell has heard of the click. That does not count, what follows it does."""
        def focus(id, **keys):
            self.s.window("other" if id == "app" else "app", focus=0)
            self.s.window(id, focus=1, **keys)
            self.s.settle()
            if self.comp.active:
                self.comp.leave()

        def pinch(words="some text", purpose=0, late=0.0, field=True):
            """In both windows the keyboard has been put away. field: the cursor was in one when the window lost the focus"""
            focus("other")
            self.field(None, TERMINAL)
            focus("app")
            self.field(words, purpose)
            if not field:
                self.comp.leave()
                self.s.settle()
            focus("other")
            self.field(None, TERMINAL)
            shown = len(self.s.sent("show", id="keyboard"))
            focus("app", pinched=True)
            self.click()
            self.s.pump(late)
            self.assertEqual(len(self.s.sent("show", id="keyboard")), shown)
            self.comp.enter(words, purpose)
            return shown
        for late in 0, 0.4:
            for words in "some text", "":
                shown = pinch(words, late=late)
                self.stays_away()
                self.assertEqual(len(self.s.sent("show", id="keyboard")), shown, "not even for a moment")
                pinch(words, late=late)
                self.comp.say(words)  # the click was into the field, where the cursor is
                self.comes(0, late + 0.12)
            pinch(late=late)
            self.comp.cursor = 2, 2  # and somewhere else in it
            self.comes(0.14, late + 0.45)
            for then in 0, 0.05:
                pinch(late=late)
                self.s.pump(then)
                self.comp.leave()  # NetSurf does that with every click into a field
                self.comp.enter("some text")
                self.comes(0, late + then + 0.12)
            pinch(None, TERMINAL, late)
            self.comes(0.14, late + 0.35)
        pinch(field=False)  # it has put the cursor there with the click
        self.comes(0, 0.12)
        pinch()  # what it enters by itself after that is another field
        self.s.pump(0.45)
        self.assertFalse(self.up)
        self.comp.leave()
        self.comp.enter("another text")
        self.s.wait_shown("keyboard")
        focus("other")  # one that is there comes along, and comes again when the application is that slow
        self.comp.enter(None, TERMINAL)
        self.s.wait_shown("keyboard")
        self.s.settle()
        focus("app", pinched=True)
        self.click()
        self.s.wait_hidden("keyboard")
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")

    def test_a_pinch_long_ago(self):
        """It has brought no keyboard, but the user has not put one away either: when the window is called from the dock later, the
        keyboard comes with its field. As long as the window keeps the focus, no menu that closes brings it."""
        def go(id, pinched=False):
            self.comp.leave()
            self.s.window("app" if id == "other" else "other", focus=0)
            self.s.window(id, focus=1, pinched=pinched)
            self.s.settle()
        self.s.window("app", focus=0)
        for words in "some text", "another text":
            go("app", True)
            self.comp.enter(words)
            self.s.pump(1.2)
            self.comp.leave()
            self.s.pump(0.3)
            self.comp.enter(words)
            self.s.pump(0.3)
            self.assertFalse(self.up)
            go("other", True)  # there is no field
            go("app")
            self.comp.enter(words)
            self.s.wait_shown("keyboard")
            self.put_away()  # and that is what counts from now on
            for pinched in False, True, False:
                go("other", True)
                go("app", pinched)
                self.comp.enter(words)
                self.s.pump(0.3)
                self.assertFalse(self.up)
            go("other", True)
        go("app", True)
        self.comp.enter("some text")
        self.s.pump(0.3)
        self.click()
        self.comp.say("some text")
        self.s.wait_shown("keyboard")
        self.put_away()  # the pinch had called for it, but now the user has put it away
        go("other", True)
        go("app")
        self.comp.enter("some text")
        self.s.pump(0.3)
        self.assertFalse(self.up)

    def test_terminal(self):
        """It never says anything, and all of it is one field. The same for an application that does not say what is in its fields."""
        for purpose in TERMINAL, 0:
            self.field(None, purpose)
            for _ in range(2):
                self.click()
                self.s.pump(0.1)
                self.assertFalse(self.up, "it may still say something")
                self.comes(0.14, 0.3)
                self.assertEqual(self.comp.asked, 0)
                self.put_away()

    def test_somewhere_else(self):
        """Another window, or one without a text field"""
        self.field()
        self.click("other")
        self.comp.say("some text")
        self.stays_away()
        self.comp.leave()
        self.s.settle()
        self.click()
        self.stays_away()
        self.assertEqual(self.comp.asked, 0)

    def test_only_when_asked(self):
        """keyboard=asked: no click brings it, and nobody is asked where the cursor is."""
        self.s.cmd("set keyboard asked")
        self.s.settle()
        self.comp.enter("some text")
        for told in True, False:
            self.click()
            if told:
                self.comp.say("some text")
            else:
                self.comp.cursor = 2, 2
            self.stays_away()
        self.assertFalse(self.s.shown("keyboard-call"))
        self.assertEqual(self.comp.asked, 0)

    def test_it_is_there(self):
        """Then a click is nothing to think about."""
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        self.click()
        self.s.pump(0.5)
        self.assertEqual(self.comp.asked, 0)
        self.assertTrue(self.up)

    def test_slow_application(self):
        """It says where the cursor is before it has got to the click, and more than once: it is asked again. Also when the text is
        another one."""
        for words in "some text", "other text":
            self.field()
            self.comp.slow = True
            self.click()
            for n in 1, 2, 3:
                self.s.wait(lambda: self.comp.asked == n, 1, "it is asked")
                self.s.pump(0.1)
                self.assertFalse(self.up)
                self.comp.field, self.comp.cursor = words, ((9, 9) if words == "some text" else (0, 0)) if n < 3 else (1, 1)
                self.comp.answer()
            self.comes(0.5, 1.2)
            self.comp.slow = False

    def test_the_answer_comes_before_the_click(self):
        """An application that was busy reads the click and the question in one go. GTK 3 answers first, quickly or not, and gets to
        the click only then: it says its field once more, or moves the cursor and says nothing."""
        for words, farther in ("", False), ("some text", False), ("some text", True):
            for pause in 0, 0.1:
                self.field(words)
                self.comp.slow = True
                self.click()
                self.s.wait(lambda: self.comp.asked == 1, 1, "it is asked")
                self.s.pump(pause)
                self.comp.answer()
                if farther:
                    self.comp.cursor = 3, 3
                    self.comp.slow = False
                else:
                    self.comp.say(words)
                self.comes(0.14, 0.6)
                self.assertGreater(self.comp.asked, farther)
                self.comp.slow = False

    def test_psl_shell_is_busy(self):
        """When the time comes to ask the application, what it has said about the click is waiting to be read. It would be lost."""
        for words in "", "some text":
            self.field(words)
            self.click()
            self.s.settle()
            self.s.proc.send_signal(signal.SIGSTOP)
            self.comp.say(words)
            self.comp.flush()
            time.sleep(0.25)
            self.s.proc.send_signal(signal.SIGCONT)
            self.comes(0.2, 0.6)

    def test_asked_before_the_click(self):
        """When the keyboard goes, the application is asked as well. Its answer comes after the click here, but says nothing about it:
        two more have to."""
        for words, into in ("some text", 0), ("other text", 2), ("some text", 3):
            self.comp.enter(words)
            self.s.wait_shown("keyboard")
            self.s.settle()  # it may be there since the field before this one
            self.comp.cursor = 4, 4
            self.comp.slow, self.comp.asked = True, 0
            self.s.click("keyboard", "hide")
            self.s.wait_hidden("keyboard")
            self.s.wait(lambda: self.comp.asked == 1, 1, "it is asked")
            self.click()
            self.s.settle()
            self.comp.answer()
            self.s.settle()
            for n in range(2, (into or 3) + 1):
                self.assertFalse(self.up)
                self.s.wait(lambda: self.comp.asked == n, 1, "it is asked again")
                self.comp.cursor = (5, 5) if into == n else (4, 4)
                self.comp.answer()
            if into:
                self.comes(0.14, 0.6)
            else:
                self.stays_away()
            self.comp.slow = False
            self.comp.leave()
            self.s.settle()

    def test_the_answer_comes_right_after_the_click(self):
        """It is a quick one, and it is still about the time before the click."""
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        self.s.pump(0.1)  # what the application says less than 0.03 s before a click counts for it, and it has just entered the field
        self.comp.slow = True
        _, where = self.s._press("keyboard", "hide")
        self.s.send("click", *where)
        self.click()
        self.s.wait(lambda: self.comp.asked == 1, 1, "it is asked")
        self.comp.answer()
        self.s.wait(lambda: self.comp.asked == 2, 1, "it is asked again")
        self.comp.cursor = 5, 5
        self.comp.answer()
        self.comes(0.14, 0.4)

    def test_always_too_slow(self):
        """Every answer takes so long that it may be about the time before the click. After a second nobody asks any more."""
        self.field()
        self.comp.slow = True
        for _ in range(5):
            self.comp.asked = answers = 0
            self.click()
            while time.monotonic() - self.at < 1.3:
                self.s.pump(0.01)
                if self.comp.asked > answers:
                    answers += 1
                    self.s.pump(0.06)
                    self.comp.answer()
            self.stays_away()
            self.assertEqual(self.comp.asked, answers)
            if answers > 1:
                break  # else the machine has stood still, and the second was over
        self.assertGreater(answers, 1)

    def test_text_is_on_its_way(self):
        """The time to ask where the cursor is comes when the application has not taken yet what has been typed. It gets that once."""
        self.field()
        self.click()
        self.s.cmd("type hello")
        time.sleep(0.25)  # the compositor does nothing either
        self.typed(("hello",))
        self.stays_away()
        self.assertGreater(self.comp.asked, 0)
        self.typed()
        self.assertEqual(self.comp.lost, [])

    def test_what_waits_behind_a_word(self):
        """What is typed behind a word waits until the application has said something about it, or a moment. This one says nothing, and in
        that moment there is a click."""
        self.field()
        self.comp.got, self.comp.field = [], None
        for word in "\u4f60", "\u597d":
            self.s.send("cmd", ("text", "type " + word))
        while not self.comp.got:
            self.s.pump(0.005)
        self.click()
        self.s.wait(lambda: self.comp.got == [("\u4f60",), ("\u597d",)], 1, "both of them")

    def test_no_answer(self):
        """The application does nothing any more for a while. Then its field is not there for that long; what is typed goes to
        whoever has the focus."""
        self.field()
        self.comp.slow = True
        self.click()
        self.s.pump(0.5)
        self.assertEqual(self.comp.asked, 1)
        self.s.cmd("type a")
        self.s.pump(0.3)
        self.assertEqual(self.comp.got, [], "it waits for the answer")
        self.typed("a")
        self.assertLess(time.monotonic() - self.at, 3, "but not for long")
        self.comp.answer()
        self.s.settle()
        self.s.cmd("type b")
        self.typed(("b",))
        self.assertFalse(self.up)
        self.assertEqual(self.comp.lost, [])

    def test_the_field_is_gone(self):
        """It is asked, and has no field any more."""
        self.field()
        self.comp.slow = True
        self.click()
        self.s.wait(lambda: self.comp.asked == 1, 1, "it is asked")
        self.comp.leave()
        self.s.cmd("type a")
        self.typed("a")
        self.assertLess(time.monotonic() - self.at, 2)
        self.stays_away()
        # Or another one: the keyboard comes for that as always.
        self.comp.slow = False
        self.field("other text")
        self.comp.slow = True
        self.click()
        self.s.wait(lambda: self.comp.asked == 1, 1, "it is asked")
        self.comp.leave()
        self.comp.enter("7", NUMBER)
        self.s.wait_shown("keyboard")
        self.s.wait_region("keyboard", "key:5")

    def test_keys_wait(self):
        """The keyboard is put away, and called and used at once, while the application is still being asked: nothing is lost, and
        the order is right."""
        self.comp.enter("")
        self.s.wait_shown("keyboard")
        self.comp.slow = True
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.s.wait(lambda: self.comp.asked == 1, 1, "it is asked")
        self.call()
        self.key("a", "b", "enter", "c")
        self.s.pump(0.1)
        self.assertEqual(self.comp.got, [])
        self.comp.answer()
        self.typed(("ab",), "Enter", ("c",))
        self.assertNotIn("ab", self.comp.lost)  # as it is when it goes to the old input method

    def test_many(self):
        """Clicks everywhere, faster than anybody can look: in the end it is up when the last one was in the field."""
        rnd = random.Random(3)
        self.field()
        for i in range(60):
            into = rnd.random() < 0.3
            self.click()
            if into:
                self.s.settle()  # while the application is being asked about the click before, nobody hears what it says by itself
                self.comp.say(self.comp.field)
            self.s.pump(rnd.choice((0.01, 0.1, 0.2, 0.4)))
            if into:
                self.s.wait_shown("keyboard")
            self.assertEqual(self.up, into, i)
            if self.up:
                self.put_away()
        self.assertEqual(self.comp.lost, [])


class ClicksAndDialogs(Sway, Clicking):
    """The keyboard goes from a window to its dialog and back. The application enters the field in the window once more then, and
    no click was for it."""

    def opens(self, words):
        """The click has opened a dialog. This is in the field behind it, which GTK 3 enters once more for less than a moment."""
        self.comp.leave()
        self.comp.flush()
        self.sway.dialog("app")
        self.comp.enter(words, *self.kind)
        self.comp.leave()
        self.comp.flush()

    def closes(self, words):
        self.comp.leave()
        self.comp.flush()
        self.sway.dialog("app")
        self.comp.enter(words, *self.kind)

    def click(self, window="app"):
        """psl-shell has heard of it before the application does anything, and has not made up its mind yet: that takes 0.15 s. On
        a machine that was too slow for this the user clicks once more."""
        while True:
            super().click(window)
            self.s.settle()
            if time.monotonic() - self.at < 0.08:
                return
            self.s.pump(0.5)
            if self.up:
                self.put_away()

    def fields(self):
        """Fields in which the keyboard has been put away: their words"""
        for words, *self.kind in ("some text", 0, 0), ("", 0, 0), ("\u25cf\u25cf\u25cf", PASSWORD, 0xc0), (None, 0, 0), \
                (None, TERMINAL, 0):
            self.field(words, *self.kind)
            yield words

    def put_away(self):
        super().put_away()
        self.shown = len(self.s.sent("show", id="keyboard"))

    def stays_away(self):
        super().stays_away()
        self.assertEqual(len(self.s.sent("show", id="keyboard")), self.shown, "not even for a moment")

    def test_the_window_closes(self):
        """It loses the keyboard for a moment, because of its menus (10.3), and the application enters its field once more. That brings
        nothing, also where the field does not say which one it is. When it opens a dialog to ask for a name, that is another one."""
        self.sway.stubborn = True  # or it would be gone after the first field
        for words in self.fields():
            self.sway.commands.clear()
            self.s.cmd("close-window")
            self.s.wait(lambda: [c for c in self.sway.commands if "kill" in c], text="it is asked to close")
            self.assertTrue(self.sway.commands[0].startswith("workspace"), self.sway.commands)
            self.comp.leave()
            self.comp.flush()
            self.comp.enter(words, *self.kind)
            self.s.pump(0.4)
            self.assertEqual(len(self.s.sent("show", id="keyboard")), self.shown, words)
        self.comp.leave()
        self.sway.dialog("app")
        self.comp.enter("a name")
        self.s.wait_shown("keyboard")

    def test_question(self):
        """A dialog without a text field"""
        for words in self.fields():
            for late in 0, 0.04:
                self.click()
                self.opens(words)
                self.stays_away()
                self.click()
                self.closes(words)
                if late:
                    self.s.pump(late)
                    self.comp.say(words)  # GTK 3 does that now and then when the window has the keyboard again
                self.stays_away()
            self.click()  # into the field
            if words is not None:
                self.comp.say(words)
            self.comes(0, 0.4)

    def test_psl_shell_is_busy(self):
        """It hears of all that at once. What sway says about it comes first, although it comes from somewhere else: also when
        there has been another sway in the meantime."""
        for again in False, True:
            if again:
                self.sway.hang_up()
                self.s.wait(lambda: self.sway.listeners, text="it listens to sway again")
                self.s.settle()
            for words in self.fields():
                for what in self.opens, self.closes:
                    self.s.proc.send_signal(signal.SIGSTOP)
                    self.s.tap("app", 300, 200)
                    what(words)
                    self.comp.flush()
                    self.s.proc.send_signal(signal.SIGCONT)
                    self.stays_away()

    def test_behind_a_dialog(self):
        """The user goes on in the window while its dialog stays. Whether the click was for the field shows where the cursor is."""
        self.kind = 0, 0
        self.field()
        self.click()
        self.opens("some text")
        self.stays_away()
        for cursor in (9, 9), (2, 2):
            self.click()
            self.sway.go_behind("app")
            self.comp.enter("some text")
            self.comp.cursor = cursor
            if cursor == (9, 9):
                self.stays_away()
                self.comp.leave()
                self.sway.go_back("app")
                self.s.settle()
            else:
                self.comes(0.14, 0.4)

    def test_the_cursor_moves(self):
        """The click takes the keyboard to the field behind the dialog, or back into that of the dialog. The application enters it
        with the cursor where it was, and then says by itself where the click has put it."""
        def into_it():
            self.comp.enter("some text", *self.kind)
            self.comp.say("some text")
            self.s.settle()
            self.assertFalse(self.up)
            self.comp.say("some text", 2)
            self.comes(0, 2)
            self.put_away()
            self.comp.leave()
        for self.kind in (0, 0), (PASSWORD, 0xc0):
            self.field("some text", *self.kind)
            self.click()
            self.opens("some text")
            self.stays_away()
            self.click()
            self.sway.go_behind("app")
            into_it()
            self.click()
            self.sway.go_back("app")
            self.comp.enter("some text", *self.kind)
            self.comes(0, 2)  # that is another field
            self.put_away()
            self.comp.leave()
            self.click()
            self.sway.go_behind("app")
            self.stays_away()
            self.click()
            self.sway.go_back("app")
            into_it()
            self.sway.dialog("app")

    def test_dialog_that_has_been_left(self):
        """A pinch on its button takes the keyboard back to it, and at that moment it closes. An empty field in the window is
        not another one because there was no pause."""
        for words in self.fields():
            self.click()
            self.opens(words)
            self.stays_away()
            self.click()  # beside the field
            self.sway.go_behind("app")
            self.comp.enter(words, *self.kind)
            self.stays_away()
            self.click()
            self.sway.go_back("app")
            self.closes(words)
            self.stays_away()

    def test_field_of_a_dialog(self):
        """It is another field, also when it looks like the one behind it, and however long it takes to come."""
        for words in self.fields():
            for pause in 0, 0.1:
                for what in self.opens, self.closes:
                    self.click()
                    what(words)
                    if what == self.opens:
                        self.s.pump(pause)
                        self.comp.enter(words, *self.kind)
                    self.comes(0, 0.5)
                    self.put_away()


class Call(Case):
    """With a real keyboard the one on the screen does not come by itself. A pinch into an empty text field brings a small round
    button that calls it (9.8)."""

    def begin(self):
        self.plug("event0", "0003", LETTERS)
        super().begin()

    def setUp(self):
        super().setUp()
        self.comp.enter("")
        self.s.pump(0.3)
        self.assertFalse(self.up)

    @property
    def there(self):
        return self.s.shown("keyboard-call")

    def click(self, x=300, y=200, words=""):
        self.s.tap("app", x, y)
        self.comp.say(words)
        self.s.settle()

    def goes(self):
        self.s.wait_hidden("keyboard-call", 1)

    def test_calls_it(self):
        """It hangs below the point that was clicked. The keyboard goes with the field."""
        self.click()
        self.assertTrue(self.there)
        p = self.s.panels["keyboard-call"]
        self.assertEqual((p.kind, p.w, p.h, p.parent, p.at), ("menu", 64, 64, "app", (300, 212, "below", 20)))
        r = p.regions["call"]
        self.assertEqual((r.kind, r.x, r.y, r.w, r.h), ("button", 0, 0, 64, 64))
        self.s.click("keyboard-call", "call")
        self.s.wait_shown("keyboard")
        self.goes()
        self.key("a")
        self.typed(("a",))
        self.comp.leave()
        self.s.wait_hidden("keyboard", 1)
        self.s.wait(lambda: "keyboard-call" not in self.s.panels, 4, "its picture takes no room any more")

    def test_put_away_before(self):
        """In the same field. The one that the button has called stays when the application enters the field once more."""
        self.call()
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.click()
        self.s.click("keyboard-call", "call")
        self.s.wait_shown("keyboard")
        self.comp.leave()
        self.s.pump(0.07)
        self.comp.enter("")
        self.s.pump(0.4)
        self.assertTrue(self.up)

    def test_place(self):
        """Inside the window. Above the point where there is no room below it"""
        for click, place in ((2, 200), (32, 212, "below", 20)), ((1279, 724), (1248, 736, "below", 20)), ((640, 725), (640, 713, "above", 20)):
            self.click(*click)
            self.assertEqual(self.s.panels["keyboard-call"].at, place)

    def test_only_when_it_is_empty(self):
        self.comp.say("a word")
        self.click(words="a word")
        self.s.pump(0.4)
        self.assertFalse(self.there)
        self.comp.say("")
        self.s.settle()
        self.click()
        self.assertTrue(self.there)
        self.comp.say("h")  # the first key: without Chinese the keys do not come here
        self.goes()
        self.comp.leave()
        self.comp.enter("", PASSWORD, 0xc0)  # nothing of it is kept, but that it is empty
        self.click()
        self.assertTrue(self.there)
        self.comp.say("\u25cf")
        self.goes()

    def test_beside_the_field(self):
        """Nobody is asked where the cursor is: an empty field says so when it is clicked."""
        self.s.tap("app", 300, 200)
        self.s.pump(0.5)
        self.assertFalse(self.there)
        self.assertEqual(self.comp.asked, 0)

    def test_goes(self):
        """After 5 s, with a pinch somewhere else, when a panel is opened, and with the field"""
        start = time.monotonic()
        self.click()
        self.s.wait_hidden("keyboard-call", 7)
        self.assertGreater(time.monotonic() - start, 4.9)
        self.assertLess(time.monotonic() - start, 6)
        for how in (lambda: self.s.tap("app", 500, 300), lambda: self.s.cmd("open control"), self.comp.leave,
                    lambda: self.s.window("app", visible=0, min=1, focus=0), lambda: self.s.cmd("keyboard"), lambda: self.unplug("event0")):
            if self.s.shown("control"):
                self.s.hide("control", "window")
            self.s.window("app", visible=1, min=0, focus=1)
            if not self.comp.active:
                self.comp.enter("")
            if self.up:  # the one before has called it
                self.s.cmd("keyboard")
                self.s.wait_hidden("keyboard")
            self.click()
            self.s.wait_shown("keyboard-call")
            how()
            self.goes()

    def test_held(self):
        """It does not go from under a pinch. A slow one calls the keyboard as well."""
        self.click()
        _, where = self.s._press("keyboard-call", "call")
        self.s.pump(5.6)
        self.assertTrue(self.there)
        self.s.send("long", *where)
        self.s.send("up", *where, ("long", 1))
        self.s.wait_shown("keyboard")
        self.goes()

    def test_again(self):
        """Another click takes it there."""
        for x in 300, 500, 100:
            self.click(x)
            self.s.wait(lambda: self.there and self.s.panels["keyboard-call"].at[0] == x, text="it is there")
        self.s.pump(2.5)  # and it is not taken away because it was hidden in between
        self.assertTrue(self.there)


class Compositor(Case):
    """It comes and goes too."""

    def test_restart(self):
        self.comp.enter("text")
        self.s.wait_shown("keyboard")
        self.comp.stop()
        self.s.wait_hidden("keyboard")
        # Until then the user is told, once, also when a key is held.
        self.call()
        where = self.press("backspace")
        self.s.wait_shown("toast")
        self.s.pump(0.5)
        self.let_go(where)
        self.key("a")
        self.s.settle()
        self.assertNotIn("not be typed", self.s.output())
        self.compositor()
        self.s.wait(lambda: self.comp.im, text="it has connected again")
        self.key("b")
        self.typed("b")
        self.comp.enter("text")
        self.s.settle()
        self.key("c")
        self.typed(("c",))
        self.assertEqual(self.s.output().count("the connection to the compositor has ended"), 1)

    def test_half_a_message(self):
        self.comp.conn.sendall(u(self.comp.im)[:3])
        self.comp.hang_up()
        self.s.wait(lambda: self.comp.im, text="it is there again")
        self.comp.enter("text")
        self.s.wait_shown("keyboard")

    def test_nonsense(self):
        before = self.comp.conn
        before.sendall(struct.pack("=IHH", 77, 3, 8))  # there is no such object: skipped
        self.s.settle()
        self.assertIs(self.comp.conn, before)
        before.sendall(struct.pack("=IHH", self.comp.im, 2, 16) + u(0xfffffff0, 1))  # a text longer than the message
        self.s.wait(lambda: self.comp.conn is not before and self.comp.im, text="it has connected again")
        self.comp.enter("text")
        self.s.wait_shown("keyboard")

    def test_seat_removed(self):
        registry = next(id for id, kind in self.comp.objects.items() if kind == "wl_registry")
        before = self.comp.conn
        self.comp.event(registry, 1, u(0))
        self.s.wait(lambda: self.comp.conn is not before and self.comp.im, text="it has connected again")
        self.call()
        self.key("a")
        self.typed("a")


class Slow(Case):
    """psl-spaced is slow, and the keyboard is asked for and sent away before it has answered."""

    def ask(self, times):
        for _ in range(times):
            self.s.send("cmd", ("text", "keyboard"))
            time.sleep(0.4)
        self.s.pump(0.3)

    def test_away_again(self):
        self.ask(2)
        self.assertFalse(self.up)
        self.comp.enter()
        self.s.wait_shown("keyboard", 3)
        self.comp.leave()
        self.s.wait_hidden("keyboard", 3)

    def test_there_again(self):
        self.ask(3)
        self.assertTrue(self.up)
        self.s.cmd("keyboard")
        self.s.wait_hidden("keyboard", 2)
        self.s.cmd("keyboard")
        self.s.wait_shown("keyboard", 2)


class Taken(Case):
    """Another input method was there first."""
    taken = True

    def test_taken(self):
        self.call()
        self.key("a")
        self.typed("a")
        self.assertIn("another input method", self.s.output())
        self.comp.taken = False  # it has ended
        self.s.wait(lambda: self.comp.im, text="it asks again")
        self.s.cmd("keyboard")
        self.s.wait_hidden("keyboard")
        self.comp.enter("text")
        self.s.wait_shown("keyboard")
        self.key("b")
        self.typed(("b",))


class Late(Case):
    """psl-shell was there before the compositor."""

    def begin(self):
        self.s.start()
        self.drawn()

    def test_late(self):
        self.s.pump(0.3)
        self.assertIn("no connection to the compositor", self.s.output())
        self.compositor()
        self.s.wait(lambda: self.comp.im, text="it has connected")
        self.comp.enter("text")
        self.s.wait_shown("keyboard")


class WithPinyin(Case):
    """fakepinyin.py makes words of letters."""
    pinyin = os.path.join(HERE, "fakepinyin.py")

    def requests(self):
        """What the program has been asked so far; "start" when it was started"""
        try:
            with open(os.path.join(self.dir, "log")) as f:
                return f.read().split("\n")[:-1]
        except FileNotFoundError:
            return []

    def asked(self):
        """What is new of that since the last time"""
        lines = self.requests()
        new = lines[getattr(self, "read", 0):]
        self.read = len(lines)
        return new

    def trouble(self, kind):
        """Something goes wrong with the program: see there"""
        with open(os.path.join(self.dir, "new"), "w") as f:
            f.write(kind)
        os.rename(f.name, os.path.join(self.dir, "trouble"))

    def no_trouble(self):
        os.unlink(os.path.join(self.dir, "trouble"))

    def quickly(self, *names):
        """One key after the other, without waiting for what they do"""
        for name in names:
            self.let_go(self.press(name))

    def typed(self, *want):
        """As in the others, but into how many pieces text is cut is not said."""
        def joined(strokes):
            out = []
            for s in strokes:
                if isinstance(s, tuple) and out and isinstance(out[-1], tuple):
                    s = (out.pop()[0] + s[0],)
                out.append(s)
            return out
        patience = Patience(5)
        while joined(self.comp.got) != joined(want) and not patience.over():
            self.s.pump(0.02)
        self.s.settle()
        got, self.comp.got = self.comp.got, []
        self.assertEqual(joined(got), joined(want))

    def words(self):
        """Numbers of the words that can be taken"""
        return sorted(int(r[9:]) for r in self.regions if r.startswith("key:word-"))

    def open_list(self):
        """All of them instead of the letters"""
        self.key("more")
        self.s.wait_region("keyboard", "key:words-on")
        self.s.settle()  # they come one answer later

    def bar_of(self, words, first=0, window=1280):
        """The small bar with the words from this one on, after 9.8: how many have room, and how wide it is. A character is as
        wide as it is high, 22, a word has 30 more, and at least 56. The arrows are as wide, and there are only those that lead
        somewhere."""
        room, rest = min(max(window // 2, 300), 740, window), words[first:]
        for n in range(min(len(rest), 7), 0, -1):
            width = 8 + sum(max(22 * len(w) + 30, 56) for w in rest[:n]) + 56 * ((first > 0) + (len(rest) > n))
            if width <= room or n == 1:
                return n, min(width, room)

    def expected(self, keys, real):
        """What these keys write, after the rules of 9.8. The words are those of the stand-in."""
        p, first, before, out = Pinyin(), 0, [], []
        for name in keys:
            key = {" ": "space", ",": "comma", "Enter": "Return", "Backspace": "BackSpace", "Esc": "Escape"}.get(name, name)
            p.commit, taken, words = "", True, p.words() if p.letters else []
            many = self.bar_of([w for w, _ in words], first)[0] if words else 0
            if not p.letters:
                taken = p.key(key, False)
            elif real and name == "=":  # further words
                if first + many < len(words):
                    before.append(first)
                    first += many
                continue
            elif real and name == "-":
                first = before.pop() if before else 0
                continue
            elif real and name.isdigit():
                if not 1 <= int(name) <= many:
                    continue
                p.pick(first + int(name) - 1)
            elif name == " " and words:
                p.pick(first)
            elif name == " ":
                p.key("Return", False)
            elif name in ("-", "=", ",", "Tab") or name.isdigit():  # behind the first word
                p.pick(first)
                p.settle()
                taken = p.key(key, False)
            else:
                taken = p.key(key, False)
            first, before = 0, []
            out += [(p.commit,)] * bool(p.commit)
            out += [(name,) if len(name) == 1 and not real else name] * (not taken)
        return out

    def anything(self, seed, real):
        """Some keys, and an application that says something all the time"""
        rnd = random.Random(seed)
        done, nothing = self.comp.done, lambda: None
        self.comp.meanwhile = [rnd.choice((done, nothing)) for _ in range(300)]
        some = ("n", "i", "ni", "hao", "ma", "shi", "shi", "nihao", "zhongwen", "nimen"), (*" " * 5, *"01378,-==", "Enter", "Esc", "Tab",
                *["Backspace"] * 3, "Left")
        return [k for i in range(60) for k in ([rnd.choice(some[1])] if i % 2 or rnd.random() < 0.3 else rnd.choice(some[0]))] + ["Esc"] * 2

    def shows(self, preedit, cursor=None):
        """This is what the application shows of what is being composed; None: nothing"""
        cursor = len((preedit or "").encode()) if cursor is None else cursor
        want = preedit and (preedit, cursor, cursor)
        self.s.settle()
        patience = Patience(5)
        while self.comp.preedit != want and not patience.over():
            self.s.pump(0.02)  # what makes words of letters has slept because of the disk, not because it is done
            self.s.settle()
        self.assertEqual(self.comp.preedit, want, "after %s" % self.requests()[-5:])


class Chinese(WithPinyin):
    """With the keys on the screen, in a text field"""

    def setUp(self):
        super().setUp()
        self.s.cmd("typing zh")
        self.comp.enter("")
        self.s.wait_shown("keyboard")
        self.s.wait_region("keyboard", "words")

    def test_regions(self):
        """As without Chinese, but for the key for the language, which the space bar makes room for. In English there is
        nothing above the keys, so that what is behind can be looked at."""
        p = self.s.panels["keyboard"]
        self.assertEqual((p.w, p.h), (WIDTH, HEIGHT))
        for language, top in ("zh", 0), ("en", KEYS):
            self.s.cmd("typing " + language)
            self.s.settle()
            plate = self.regions["plate"]
            self.assertEqual((plate.x, plate.y, plate.w, plate.h), (0, top, WIDTH, HEIGHT - top))
            self.assertTrue(all(r.y >= top for r in self.regions.values()))
            _, _, px = self.s.pixels("keyboard")
            self.assertEqual(any(px[:WIDTH * (KEYS - 1) * 4]), language == "zh")
            for layer, sample, first in ("letters", "q", "signs"), ("signs", "slash", "letters"), ("digits", "5", "letters"):
                if "key:" + sample not in self.regions:
                    self.switch(layer, sample)
                row = [self.regions["key:" + k] for k in (first, "language", "left", "right", "comma", "space", "period", "enter")]
                self.assertEqual([r.w for r in row], [105, 66, 66, 66, 66, 165, 66, 144], layer)  # the outer ones reach the edges
                self.assertEqual([r.x for r in row[1:]], [r.x + r.w for r in row[:-1]], layer)
                keys = [r for r in self.regions.values() if r.name.startswith("key:")]
                self.assertEqual(sum(r.w * r.h for r in keys), WIDTH * (KEYS_END - KEYS), layer)
            self.key("letters")

    def test_word(self):
        """Letters are shown at the cursor of the application, and space takes the first word."""
        self.quickly(*"nih")
        self.shows("ni h")
        self.quickly(*"ao")
        self.shows("ni hao")
        self.assertEqual(self.comp.got, [])
        self.key("space")
        self.typed(("\u4f60\u597d",))
        self.shows(None)
        self.assertEqual(self.words(), [])
        self.assertNotIn("key:more", self.regions)
        self.key("space")
        self.typed((" ",))

    def test_words(self):
        """They stand above the keys, one beside the other, the first one marked, and a pinch takes one."""
        self.quickly(*"nihao")
        self.shows("ni hao")
        words = [self.regions["key:word-%d" % i] for i in self.words()]
        self.assertGreater(len(words), 5)
        self.assertEqual([r.x for r in words], [12] + [r.x + r.w for r in words[:-1]])
        self.assertTrue(all(r.w >= 64 and (r.y, r.h) == (0, KEYS) for r in words))
        more = self.regions["key:more"]
        self.assertLessEqual(words[-1].x + words[-1].w, more.x)
        self.assertEqual((more.x + more.w, more.y, more.h), (WIDTH, 0, KEYS))
        ground = [self.look_of("key:word-%d" % i)[4 * int(30 * r.w + 8):][:4] for i, r in enumerate(words)]  # left of the word
        self.assertEqual((len(set(ground[1:])), ground[0] in ground[1:]), (1, False))
        # The third one stands for the first two letters only.
        self.key("word-2")
        self.shows("\u4f60hao")
        self.assertEqual(self.comp.got, [])
        self.key("word-1")
        self.typed(("\u4f60\u53f7",))
        self.shows(None)

    def test_list(self):
        """The arrow opens all words, page by page, in the place of the letters."""
        self.quickly(*"shi")
        self.s.wait_region("keyboard", "key:more")
        strip = self.words()
        self.open_list()
        seen, pages = list(strip), 0
        while True:
            page = [n for n in self.words() if n not in strip]
            if page[0] in seen:
                break
            pages += 1
            seen += page
            boxes = [self.regions["key:word-%d" % n] for n in page]
            self.assertTrue(all(r.w >= 64 and r.h == 64 and r.y >= KEYS for r in boxes))
            rest = [self.regions["key:" + k] for k in ("words-back", "words-on", "backspace", "letters", "more")]
            for i, a in enumerate(boxes):
                for b in boxes[i + 1:] + rest:
                    self.assertFalse(a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h, (a.name, b.name))
            self.key("words-on")
            self.s.settle()
        self.assertEqual(seen, list(range(len(WORDS["shi"]))))
        self.assertEqual(pages, 4)
        # There and back again, and further than there is something.
        self.key("words-back", "words-back")
        self.s.settle()
        self.assertIn("key:word-40", self.regions)
        self.key("words-back", "words-back", "words-back", "words-on")
        self.s.settle()
        self.key("word-40")
        self.typed((WORDS["shi"][40],))
        self.s.wait_region("keyboard", "key:q")

    def test_list_and_back(self):
        """What it lists changes with the pinyin. It closes when there is no more than what fits above the letters."""
        self.quickly(*"shimen")
        self.s.wait_region("keyboard", "key:more")
        for way in "letters", "more":
            self.open_list()
            self.assertNotIn("key:q", self.regions)
            self.key(way)
            self.s.wait_region("keyboard", "key:q")
            self.assertNotIn("key:words-on", self.regions)
        self.open_list()
        back = self.look_of("key:words-back")
        self.key("words-on")
        self.assertNotEqual(self.look_of("key:words-back"), back)
        self.key("backspace")
        self.shows("shi m e")
        self.assertIn("key:word-12", self.regions, "the first page again")
        self.assertEqual(self.look_of("key:words-back"), back)
        self.key("word-12")
        self.shows(WORDS["shi"][12] + "m e")
        self.s.wait_region("keyboard", "key:q")
        self.quickly("esc", *"shimen")
        self.s.wait_region("keyboard", "key:more")
        self.open_list()
        self.key("word-12")
        self.shows(WORDS["shi"][12] + "men")
        self.s.wait_region("keyboard", "key:q")
        self.assertEqual(self.words(), [0, 1, 2])

    def test_long_words(self):
        """They take several places, and those that do not fit above the letters are the first ones of the list."""
        self.quickly(*"yi")
        self.s.wait_region("keyboard", "key:more")
        strip = self.words()
        self.assertGreater(self.regions["key:word-2"].w, 100)
        self.open_list()
        self.assertEqual(self.words(), list(range(len(WORDS["yi"]))))
        self.assertGreater(len(WORDS["yi"]), len(strip))
        for i, word in enumerate(WORDS["yi"]):
            r = self.regions["key:word-%d" % i]
            self.assertGreaterEqual(r.w, 26 * len(word) + 8)
            self.assertLessEqual(r.x + r.w, WIDTH)
        # Whatever the words are, those above the letters end in front of the arrow.
        self.key("letters")
        for pinyin in WORDS:
            self.quickly("esc", *pinyin)
            self.s.settle()
            last = self.regions["key:word-%d" % self.words()[-1]]
            self.assertLessEqual(last.x + last.w, WIDTH - 12 - 64, pinyin)

    def test_long_pinyin(self):
        """More of it than there is room for: the place of the cursor can always be seen."""
        self.quickly(*"zhongwen" * 12)
        self.shows(" ".join(["zhong wen"] * 12))
        looks = [self.look_of("words")]
        for key in "n", "a", "left", "left":
            self.key(key)
            looks.append(self.look_of("words"))
        self.assertEqual(len(set(looks)), 5)

    def test_letters_as_they_are(self):
        self.quickly(*"nihao", "enter")
        self.typed(("nihao",))
        self.shows(None)
        self.key("enter")
        self.typed("Enter")
        # There is no word for this: space cannot take one.
        self.quickly(*"xx", "space")
        self.typed(("xx",))

    def test_backspace(self):
        """One letter less. The text in front of them has its turn when none is left."""
        self.quickly(*"nih")
        self.key("backspace")
        self.shows("ni")
        self.quickly("backspace", "backspace")
        self.shows(None)
        self.assertEqual(self.comp.got, [])
        self.key("backspace")
        self.typed("Backspace")

    def test_held_backspace(self):
        """It stops when no letter is left: how long it is held says nothing about the text in front of them."""
        self.quickly(*"nihao")
        where = self.press("backspace")
        self.s.pump(1.8)
        self.shows(None)
        self.let_go(where)
        self.s.settle()
        self.assertEqual(self.comp.got, [])
        where = self.press("backspace")
        self.s.pump(1.0)
        self.let_go(where)
        self.s.settle()
        self.assertGreater(len(self.comp.got), 3)

    def test_cursor(self):
        self.quickly(*"nihao")
        self.key("left", "left")
        self.shows("ni hao", 4)
        self.key("backspace")
        self.shows("ni a o", 3)
        self.key("right", "right", "space")
        self.assertEqual(self.comp.got, [])

    def test_other_keys(self):
        """Those that psl-pinyin has nothing to do with: the words come first."""
        self.quickly(*"nihao", "tab")
        self.typed(("\u4f60\u597d",), "Tab")
        self.quickly(*"ni", "signs")
        self.shows("ni")
        self.asked()
        self.key("up", "down", "page-up", "page-down")  # they do nothing now
        self.shows("ni")
        self.assertEqual((self.comp.got, self.asked()), ([], []))
        self.key("letters", "esc")
        self.quickly(*"ni", "ctrl", "a")  # but not with ctrl: nothing is typed by that
        self.typed("C-a")
        self.shows("ni")
        self.quickly("esc")
        self.shows(None)
        self.key("esc")
        self.typed("Esc")

    def test_capitals(self):
        """Shift and a letter is that letter, behind the word."""
        self.quickly(*"ni", "shift", "a", "b")
        self.typed(("\u4f60",), ("A",))
        self.shows("b")

    def test_digits(self):
        """The words have no numbers here, so digits are digits."""
        self.quickly(*"nihao", "2", "3")
        self.typed(("\u4f60\u597d23",))

    def test_marks(self):
        """What the keys show is what they type, full-width in Chinese, and after one of them the letters come back."""
        marks = {c: self.look_of("key:" + c) for c in ("comma", "period", "a", "z")}
        self.s.cmd("typing en")
        self.s.settle()
        self.assertEqual({c for c in marks if self.look_of("key:" + c) != marks[c]}, {"comma", "period"})
        self.s.cmd("typing zh")
        for name, mark in MARKS.items():
            layer = "letters" if name in ("comma", "period") else "signs"
            if layer == "signs":
                self.switch("signs", name)
            self.key(name)
            self.typed((mark,))
            self.assertIn("key:q", self.regions, name)
        self.quickly(*"ni", "comma")
        self.typed(("\u4f60\uff0c",))
        self.shows(None)
        # Quotes come in turns.
        for _ in range(4):
            self.switch("signs", "quotedbl")
            self.key("quotedbl")
            self.s.wait_region("keyboard", "key:q")
        self.typed(*[("\u201c",), ("\u201d",)] * 2)
        # Others are what they are, and after them the letters come back with the next space, as in English.
        self.switch("signs", "at")
        self.key("at")
        self.assertIn("key:at", self.regions)
        self.key("space")
        self.s.wait_region("keyboard", "key:q")
        self.typed(("@",), (" ",))
        # Behind a digit the full stop is a decimal point.
        self.key("3", "period", "period")
        self.typed(("3",), (".",), ("\u3002",))

    def test_mark_with_ctrl(self):
        plain = self.look_of("key:comma")
        self.key("ctrl")
        self.assertNotEqual(self.look_of("key:comma"), plain)
        self.key("comma")
        self.typed("C-,")

    def test_order(self):
        """However fast it is typed, and whatever the application says meanwhile"""
        done, nothing = self.comp.done, lambda: None
        self.comp.meanwhile = [done, nothing, done, done, nothing, nothing] * 9
        self.quickly(*"nihao", "space", "enter", *"zhongwen", "space", "comma", "left", *"ma", "enter", "backspace", *"ao", "shift", "a")
        self.typed(("\u4f60\u597d",), "Enter", ("\u4e2d\u6587\uff0c",), "Left", ("ma",), "Backspace", ("\u554a\u54e6A",))
        self.shows(None)

    def test_too_late(self):
        """What was shown with an old serial is shown again."""
        self.comp.meanwhile = [self.comp.done] * 5
        self.quickly(*"ni")
        self.shows("ni")
        self.comp.meanwhile = [self.comp.done] * 5
        self.quickly("space")
        self.typed(("\u4f60",))
        self.shows(None)
        self.assertEqual(self.comp.field, "\u4f60")
        # A key that is still on its way stands between the word and what is composed after it.
        self.comp.meanwhile = [self.comp.done] * 5
        self.quickly("m", "a", "space", "enter", "n", "i")
        self.typed(("\u5417",), "Enter")
        self.shows("ni")

    def test_kept_back(self):
        """The application says something just when text comes. foot takes that only with the next one, and of what it has kept the last
        only. The word is there without another key, none is lost, and nothing of the pinyin stays behind it."""
        def kept(*key):
            self.comp.behind = [1]
            self.quickly(*key)
        self.quickly("n")
        self.shows("n")
        kept("i", "space")  # the last letter, and the word is taken
        self.s.wait(lambda: self.comp.field == "\u4f60", text="the word")
        self.shows(None)
        self.quickly(*"ha")
        self.shows("h a")
        kept("o")
        self.shows("hao")
        kept("space")
        self.s.wait(lambda: self.comp.field == "\u4f60\u597d", text="the word")
        self.shows(None)
        self.quickly(*"ma")
        self.shows("ma")
        kept("space", "comma", *"ni", "space")  # the next one follows at once
        self.s.wait(lambda: self.comp.field == "\u4f60\u597d\u5417\uff0c\u4f60", text="all of them")
        self.shows(None)
        # A terminal does not say what is in it, and nothing when its cursor stays where it is.
        self.comp.leave()
        self.s.settle()
        self.comp.got = []
        self.comp.enter(None)
        self.s.settle()
        self.quickly("n")
        self.shows("n")
        self.comp.behind = [2]
        self.quickly("i")
        self.s.wait(lambda: self.comp.behind == [1], text="the last letter")
        self.quickly("space")
        self.typed(("\u4f60",))
        self.shows(None)
        self.quickly("n")
        self.shows("n")
        self.comp.behind = [1, 1]  # what has been deleted, and when that comes once more
        self.quickly("backspace")
        self.shows(None)

    def test_language_key(self):
        """It changes the setting. What was still pinyin is typed as it is."""
        zh = self.look_of("key:language")
        self.quickly(*"nihao")
        self.shows("ni hao")
        self.key("language")
        self.typed(("nihao",))
        self.shows(None)
        self.assertEqual(self.words(), [])
        self.assertNotEqual(self.look_of("key:language"), zh)
        self.assertNotIn("words", self.regions)
        path = os.path.join(self.s.dir, "config/psl-desktop/shell.conf")
        self.s.wait(lambda: os.path.exists(path), text="it is kept")
        with open(path) as f:
            self.assertIn("typing=en\n", f.read())
        self.key("a", "comma")
        self.typed(("a",), (",",))
        self.quickly("language", *"nihao", "space", "language", *"ok", "language", *"ma")
        self.typed(("\u4f60\u597dok",))
        self.shows("ma")

    def test_command(self):
        """typing: the other one; typing zh, typing en: this one"""
        for command, zh in ("typing", False), ("typing", True), ("typing zh", True), ("typing en", False), ("typing en", False), ("typing zh", True):
            self.s.cmd(command)
            self.s.settle()
            self.assertEqual("words" in self.regions, zh, command)
        self.s.cmd("typing fr")
        self.s.settle()
        self.assertIn("words", self.regions)

    def test_auto(self):
        """The language of the shell"""
        self.s.cmd("set typing auto")
        self.s.settle()
        self.assertNotIn("words", self.regions)
        self.s.cmd("set language zh")
        self.s.wait_region("keyboard", "words")

    def test_secret(self):
        """In these fields letters are never pinyin, and psl-pinyin does not see them."""
        self.quickly("n")
        self.s.settle()
        for purpose, hint in (PASSWORD, 0), (9, 0), (0, 0x40), (0, 0x80):
            self.comp.leave()
            self.comp.enter("", purpose, hint)
            self.s.settle()
            self.asked()
            self.assertNotIn("words", self.regions)
            if "key:q" not in self.regions:
                self.switch("letters", "q")
            grey = self.look_of("key:language")
            self.key("language", "q", "space")
            self.typed(("q",), (" ",))
            self.assertEqual(self.look_of("key:language"), grey)
            self.assertEqual([line for line in self.asked() if line != "clear"], [])
        self.comp.leave()
        self.comp.enter("")
        self.s.wait_region("keyboard", "words")
        self.assertNotEqual(self.look_of("key:language"), grey)
        # That key says nothing about the other fields either.
        self.key("language")
        for hint in 0x40, 0:
            self.comp.leave()
            self.comp.enter("", 0, hint)
            self.s.settle()
            self.assertNotIn("words", self.regions)
            self.key("language")
        self.s.wait_region("keyboard", "words")

    def test_addresses(self):
        """Addresses, commands and numbers begin in English. There the key counts until the field is left."""
        for purpose, hint in (5, 0), (6, 0), (TERMINAL, 0), (NUMBER, 0), (0, 0x100):
            self.comp.leave()
            self.comp.enter("", purpose, hint)
            self.s.settle()
            self.assertNotIn("words", self.regions, purpose)
            self.key("language")
            self.s.wait_region("keyboard", "words")
            self.comp.leave()
            self.comp.enter("", purpose, hint)
            self.s.wait(lambda: "words" not in self.regions, text="it begins in English again")
        for purpose in 0, 7:
            self.comp.leave()
            self.comp.enter("", purpose)
            self.s.wait_region("keyboard", "words")

    def test_terminal(self):
        """Words are text, everything else is keys."""
        self.comp.leave()
        self.comp.enter(None, TERMINAL)
        self.s.settle()
        self.key("language")
        self.quickly(*"nihao", "space", "enter", "shift", "l", "1", *"ni", "enter")
        self.typed(("\u4f60\u597d",), "Enter", "L", "1", "n", "i")
        self.quickly(*"ni")
        self.shows("ni")

    def test_left(self):
        """What has not been decided when the field is left is gone, and nothing of it stays behind."""
        self.quickly(*"nihao")
        self.shows("ni hao")
        self.comp.leave()
        self.comp.enter("other")
        self.s.settle()
        self.assertEqual((self.words(), self.comp.preedit, self.comp.got), ([], None, []))
        self.quickly(*"ma", "space")
        self.typed(("\u5417",))
        # The same field again, as some applications do it: nothing has happened.
        self.quickly(*"ni")
        self.shows("ni")
        self.comp.enter(self.comp.field)
        self.shows("ni")
        self.quickly("space")
        self.typed(("\u4f60",))
        # What is no pinyin counts although it had to wait behind it.
        self.trouble("hang")
        self.quickly("n", "language")
        self.s.settle()
        self.assertIn("words", self.regions)
        self.comp.leave()
        self.comp.enter("other")
        self.s.settle()
        self.assertNotIn("words", self.regions)

    def test_put_away(self):
        """The application must not go on showing it."""
        for how in "key", "keyboard", "close keyboard", "a panel", "moved on":
            self.quickly(*"ni")
            self.shows("ni")
            if how == "key":
                self.s.click("keyboard", "hide")
            elif how.endswith("keyboard"):
                self.s.cmd(how)
            elif how == "a panel":
                self.s.cmd("open control")
                self.s.wait_shown("control")
                self.assertFalse(self.up)
            else:
                self.s.window("app", focus=0)
                self.s.window("other")
            self.shows(None)
            self.assertEqual(self.comp.got, [], how)
            if not self.up:
                self.call()
            self.assertEqual(self.words(), [])

    def test_text_in_front_of_the_cursor(self):
        """It goes on with what is being composed."""
        self.comp.say("abc")
        plain = self.look_of("text")
        self.quickly(*"ni")
        self.s.settle()
        composed = self.look_of("text")
        self.assertNotEqual(composed, plain)
        self.key("left")
        self.assertNotIn(self.look_of("text"), (plain, composed))
        self.key("esc")
        self.assertEqual(self.look_of("text"), plain)

    def test_anything(self):
        keys = {"Enter": "enter", "Backspace": "backspace", "Left": "left", "Esc": "esc", "Tab": "tab", " ": "space", ",": "comma"}
        for seed in range(4):
            typed = [k for k in self.anything(seed, False) if k not in "-="]
            self.quickly(*[keys.get(k, k) for k in typed])
            self.typed(*self.expected(typed, False))
            self.shows(None)

    def test_as_it_is(self):
        """The command for tests types what it is told, whatever the language is."""
        self.quickly(*"ni")
        self.s.cmd("type nihao, ma")
        self.typed(("\u4f60",), ("nihao, ma",))


class WithoutField(WithPinyin):
    """A window that has no text field: words are pressed on a keyboard that is made for them."""

    def setUp(self):
        super().setUp()
        self.s.cmd("typing zh")
        self.call()
        self.s.wait_region("keyboard", "words")

    def test_words(self):
        self.quickly(*"nihao")
        self.s.wait_region("keyboard", "key:word-0")
        self.assertEqual(self.comp.got, [])
        self.key("space")
        self.typed(*"\u4f60\u597d")
        self.assertEqual(self.comp.boards[self.comp.last].names, US)
        self.quickly(*"zhongwen", "comma", "enter", *"ma", "enter")
        self.typed(*"\u4e2d\u6587\uff0c", "Enter", "m", "a")

    def test_another_window(self):
        """What was being composed stays behind with the window."""
        self.quickly(*"ni")
        self.s.wait_region("keyboard", "key:word-0")
        self.s.window("app", focus=0)
        self.s.window("other")
        self.s.settle()
        self.assertEqual(self.words(), [])
        self.quickly(*"ma", "space")
        self.typed("\u5417")

    def test_a_field_comes(self):
        """What was being composed for the window does not get into it."""
        self.quickly(*"nihao")
        self.s.wait_region("keyboard", "key:word-0")
        self.comp.enter("")
        self.s.settle()
        self.assertEqual((self.words(), self.comp.preedit), ([], None))


class Program(WithPinyin):
    """psl-pinyin is not needed, not ready, not well."""

    def begin(self):
        super().begin()
        self.asked()

    def enter(self, language="zh"):
        self.s.cmd("typing " + language)
        self.comp.enter("")
        self.s.wait_shown("keyboard")
        self.s.settle()

    def test_only_for_chinese(self):
        """It runs when Chinese is about to be typed, and not before."""
        self.enter("en")
        self.key("a")
        self.typed(("a",))
        self.assertEqual(self.asked(), [])
        self.key("language")
        self.s.wait(lambda: self.asked() == ["start"], text="it is started")
        for _ in range(3):
            self.key("language")
        self.quickly(*"a")
        self.s.settle()
        self.assertEqual(self.asked(), [])

    def test_with_the_keyboard(self):
        """When Chinese is what is set, it starts with the first keyboard that comes up."""
        self.s.cmd("typing zh")
        self.s.pump(0.3)
        self.assertEqual(self.asked(), [])
        self.call()
        self.s.wait(lambda: self.asked() == ["start"], text="it is started")

    def test_not_ready(self):
        """What is typed meanwhile is not lost. After half a second the keyboard says what it waits for."""
        self.trouble("slow")
        self.enter()
        empty, start = self.look_of("words"), time.monotonic()
        self.quickly(*"nihao", "space", "comma", "enter", *"ma")
        self.s.wait(lambda: self.look_of("words") != empty, text="it says so")
        self.assertGreater(time.monotonic() - start, 0.5)
        self.assertEqual((self.comp.got, self.comp.preedit), ([], None))
        self.no_trouble()
        self.s.wait(lambda: self.comp.preedit, text="it is ready")
        self.typed(("\u4f60\u597d\uff0c",), "Enter")
        self.shows("ma")

    def test_not_ready_in_english(self):
        """Nobody has to wait who does not type Chinese."""
        self.trouble("slow")
        self.enter()
        self.quickly(*"ni", "enter")
        self.s.settle()
        self.assertEqual(self.comp.got, [])
        self.key("language")
        self.typed(("ni",), "Enter")
        self.key("a")
        self.typed(("a",))
        self.key("language", "m")
        self.no_trouble()
        self.s.wait(lambda: self.comp.preedit, text="it is ready")
        self.shows("m")

    def goes_on(self):
        """The next letters are pinyin again."""
        self.s.wait_shown("toast")
        self.shows(None)
        self.quickly(*"nihao", "space")
        self.typed(("\u4f60\u597d",))
        self.assertIn("start", self.asked())

    def test_stuck(self):
        """After three seconds the letters are typed as they are."""
        self.enter()
        self.quickly(*"ni")
        self.shows("ni")
        self.trouble("hang")
        self.quickly(*"ha", "enter")
        self.s.pump(2.5)
        self.assertEqual(self.comp.got, [])
        self.typed(("niha",), "Enter")
        self.assertIn("does not answer", self.s.output())
        self.goes_on()

    def signal(self, number):
        """To the program"""
        with open("/proc/%d/task/%d/children" % (self.s.proc.pid, self.s.proc.pid)) as f:
            os.kill(int(f.read()), number)

    def test_ends(self):
        """What has been typed by then comes as it is. It stands still until all of that is there: a letter after its end begins a
        new word."""
        self.enter()
        for kind in "die", "nonsense":
            self.quickly(*"ni")
            self.shows("ni")
            self.trouble(kind)
            self.signal(signal.SIGSTOP)
            self.quickly(*"hao", "space")
            self.s.settle()
            self.signal(signal.SIGCONT)
            self.typed(("nihao ",))
            self.goes_on()

    def test_killed(self):
        """While nothing is asked"""
        self.enter()
        self.quickly(*"ni")
        self.shows("ni")
        self.signal(signal.SIGKILL)
        self.typed(("ni",))
        self.goes_on()

    def test_never_done(self):
        """It is asked for words again and again as long as letters are left. That has an end, too."""
        self.enter()
        self.quickly(*"ni")
        self.shows("ni")
        self.trouble("stubborn")
        self.quickly("language", "a")
        self.typed(("a",))
        self.shows(None)
        self.key("language")
        self.quickly(*"ma", "space")
        self.typed(("\u5417",))

    def test_says_too_much(self):
        """An answer that nobody has asked for"""
        self.enter()
        self.quickly("n")
        self.shows("n")
        self.trouble("early")
        self.quickly("i")
        self.typed(("ni",))
        self.goes_on()

    def test_cannot(self):
        """librime is not there after all: the keyboard is as without it."""
        self.trouble("slow")
        self.enter()
        self.quickly(*"ni", "space")
        self.s.settle()
        self.trouble("no")  # it turns out when there are letters already
        self.typed(("ni ",))
        self.s.wait_shown("toast")
        self.assertNotIn("key:language", self.regions)
        self.assertNotIn("words", self.regions)
        self.assertEqual(self.regions["key:space"].w, 231)
        self.asked()
        self.s.cmd("typing zh")
        self.quickly("n")
        self.typed(("n",))
        self.assertEqual(self.asked(), [])

    def test_nothing_is_written(self):
        """Neither when it goes wrong"""
        self.enter()
        for kind in "nonsense", "die", "early", None:
            if kind:
                self.trouble(kind)
            self.quickly(*"zhongwen", "space")
            self.s.settle()
        self.assertEqual(self.comp.got[-1], ("\u4e2d\u6587",))
        log = self.s.output()
        for word in "zhong", "\u4e2d", "key z":
            self.assertNotIn(word, log)


class WithKeyboard(WithPinyin):
    """A real keyboard: its keys come to psl-shell first while Chinese can be typed."""

    def begin(self):
        self.plug("event0", "0003", LETTERS)
        super().begin()

    def setUp(self):
        super().setUp()
        self.s.cmd("typing zh")
        self.comp.enter("")
        self.s.wait(lambda: self.comp.grab, text="the keys come to psl-shell")
        self.s.wait(self.requests, text="what makes words of letters has been started")
        self.s.settle()

    def hit(self, *names):
        """Keys are pressed and let go, one after the other. "Shift+a": the first one is held meanwhile"""
        for name in names:
            *held, last = name.split("+") if len(name) > 1 else [name]
            for key in [*held, last]:
                self.comp.real(key, 1)
            for key in [last, *held]:
                self.comp.real(key, 0)


class Real(WithKeyboard):
    """The words stand in a small bar at the cursor."""

    def click(self, x, y=25):
        """On the small bar. Words of one character are 56 wide and begin at 4, behind them there are the arrows"""
        self.comp.point(x, y)
        self.comp.button(1)
        self.comp.button(0)
        self.s.settle()

    def test_only_for_chinese(self):
        """Otherwise the keys go straight to the application."""
        def look(grabbed, why):
            self.s.settle()
            self.assertEqual(bool(self.comp.grab), grabbed, why)
            self.comp.raw = []
            self.hit("n")
            self.s.settle()
            self.assertEqual(self.comp.raw, [] if grabbed else [("n", 1), ("n", 0)], why)
            self.hit(*["Esc"] * grabbed)

        look(True, "a field")
        self.s.cmd("typing en")
        look(False, "English")
        self.s.cmd("typing zh")
        look(True, "Chinese")
        self.comp.leave()
        look(False, "no field")
        for purpose, hint in (PASSWORD, 0), (0, 0x40), (TERMINAL, 0), (5, 0):
            self.comp.enter("", purpose, hint)
            look(False, "field %d %d" % (purpose, hint))
            self.comp.leave()
        self.comp.enter("")
        look(True, "a field")
        self.s.window("app", visible=0, min=1, focus=0)
        look(False, "out of sight")
        self.s.window("app", visible=1, min=0, focus=1)
        look(True, "there again")
        self.unplug("event0")
        self.s.wait(lambda: not self.comp.grab, text="there is no real keyboard any more")
        look(False, "no keyboard")
        self.assertFalse(self.comp.bar)

    def test_other_keys(self):
        """What is not for the pinyin reaches the application: every key goes down and up once."""
        for name in ("Enter", "Backspace", "Tab", "Left", "F5", "KP2", "KPEnter", "Shift+Left", "Ctrl+a", "Alt+a", "Ctrl+Shift+n", "1", "=",
                     "/", "Shift+n", " "):
            self.hit(name)
            self.s.settle()
            keys = name.split("+") if len(name) > 1 else [name]
            self.assertEqual(self.comp.raw, [(k, 1) for k in keys] + [(k, 0) for k in keys[-1:] + keys[:-1]], name)
            self.comp.raw = []
        self.typed("Enter", "Backspace", "Tab", "Left", "F5", "KP2", "KPEnter", "S-Left", "C-a", "A-a", "C-N", "1", "=", "/", "N",
                   " ")
        self.assertFalse(self.comp.bar)

    def test_words(self):
        """The pinyin stands at the cursor and the words in the bar, space is the first one."""
        self.hit(*"nihao")
        self.shows("ni hao")
        self.assertTrue(self.comp.bar)
        self.assertEqual((self.comp.got, self.comp.raw), ([], []))
        self.hit(" ")
        self.typed(("\u4f60\u597d",))
        self.shows(None)
        self.assertFalse(self.comp.bar)
        self.hit(",", "Enter")
        self.typed(("\uff0c",), "Enter")
        self.hit(*"nihao", "Enter")
        self.typed(("nihao",))
        self.hit(*"ni", "Esc", "Esc")
        self.typed("Esc")
        self.hit(*"ni", "Backspace")
        self.shows("n")
        self.hit("Backspace", "Backspace")
        self.typed("Backspace")
        self.assertEqual(self.comp.raw, [(k, d) for k in ("Enter", "Esc", "Backspace") for d in (1, 0)])

    def test_numbers(self):
        """1 to 7 take one of the seven words. The other digits are not typed by mistake."""
        for i in range(7):
            self.hit(*"shi", str(i + 1))
            self.typed((WORDS["shi"][i],))
        self.hit(*"shi", "8", "9", "0")
        self.shows("shi")
        self.comp.real_mods = 0, 0, NUM, 0
        self.hit("KP2")
        self.typed((WORDS["shi"][1],))
        self.hit(*"men", "4")
        self.shows("men")  # there are three
        self.hit("Esc")
        self.shows(None)
        self.assertEqual((self.comp.got, self.comp.raw), ([], []))

    def test_pages(self):
        """Seven more words, and back"""
        for on, back in ("=", "-"), ("Down", "Up"), ("PageDown", "PageUp"):
            self.hit(*"shi", on)
            self.hit("2")
            self.typed((WORDS["shi"][8],))
            self.hit(*"shi", *[on] * 3, back, " ")
            self.typed((WORDS["shi"][14],))
            self.hit(*"shi", back, on, back, back, "3")
            self.typed((WORDS["shi"][2],))
            self.hit(*"ni", on, on, on, on, "2")  # there are ten
            self.typed((WORDS["ni"][8],))
        self.hit(*"shi", *["="] * 23, "1")  # and here one for the last page
        self.typed((WORDS["shi"][119],))
        # With the next letter they are the first ones again, and so is the word that a mark takes.
        self.hit(*"zhon", "g", "=", "Backspace", "g", "1")
        self.typed((WORDS["zhong"][0],))
        self.hit(*"shi", "=", ",")
        self.typed((WORDS["shi"][7] + "\uff0c",))
        self.assertEqual(self.comp.raw, [])
        self.hit(*"shi", "=", "Tab")
        self.typed((WORDS["shi"][7],), "Tab")

    def test_pages_of_long_words(self):
        """Fewer have room then. The next page begins with the first one that had none, and the way back is the same."""
        words = WORDS["yi"]
        for window in 1280, 1000, 600:
            self.s.window("app", w=window)
            starts = [0]
            while starts[-1] + self.bar_of(words, starts[-1], window)[0] < len(words):
                starts.append(starts[-1] + self.bar_of(words, starts[-1], window)[0])
            self.assertGreater(len(starts), 2)
            self.assertNotEqual([b - a for a, b in zip(starts, starts[1:])], [7] * (len(starts) - 1))
            for i, first in enumerate(starts):
                many, width = self.bar_of(words, first, window)
                for number in range(1, many + 1):
                    self.hit(*"yi", *["="] * i, str(number))
                    self.typed((words[first + number - 1],))
                self.hit(*"yi", *["="] * i)
                self.s.settle()
                self.assertEqual(self.comp.bar[:2], (width, 50), (window, i))
                self.hit(*[str(n) for n in range(many + 1, 10)])  # there is no such word to be seen
                self.shows("yi")
                self.hit("=", *["-"] * (i + (i < len(starts) - 1)), "2")  # to the end and back to the beginning
                self.typed((words[1],))

    def test_bar(self):
        """What it looks like, and what the pointer does with it"""
        self.hit(*"shi")
        self.s.settle()
        w, h, plain = self.comp.bar
        self.assertEqual((w, h), (4 + 7 * 56 + 56 + 4, 50))  # there is no way back on the first page
        looks = []
        for y in 25, 1, 49:  # a word is as high as the bar
            self.comp.point(88, y)
            self.s.settle()
            looks.append(self.comp.bar[2])
        self.assertNotEqual(looks[0], plain)
        self.assertEqual(looks, looks[:1] * 3)
        self.comp.point(2, 25)  # the edge is nothing to press
        self.s.settle()
        self.assertEqual(self.comp.bar[2], plain)
        self.comp.point(88, 25)
        self.comp.point_away()
        self.s.settle()
        self.assertEqual(self.comp.bar[2], plain)
        self.click(88)
        self.typed((WORDS["shi"][1],))
        self.assertFalse(self.comp.bar)
        # The arrows
        self.hit(*"shi")
        self.s.settle()
        self.click(424)
        self.assertEqual(self.comp.bar[0], 4 + 7 * 56 + 2 * 56 + 4)
        self.click(480)
        self.click(424)
        self.click(200)
        self.typed((WORDS["shi"][10],))
        # Pressed and let go in different places: nothing
        self.hit(*"shi")
        self.s.settle()
        self.comp.point(32, 25)
        self.comp.button(1)
        self.comp.point(88, 25)
        self.comp.button(0)
        self.shows("shi")
        self.comp.button(1)
        self.comp.point_away()
        self.comp.point(88, 25)
        self.comp.button(0)
        self.shows("shi")
        self.hit(" ")
        self.typed((WORDS["shi"][0],))
        # Without other words there are no arrows.
        self.hit(*"men")
        self.s.settle()
        self.assertEqual(self.comp.bar[0], 4 + 3 * 56 + 4)
        self.hit("Esc")
        # There is no bar without a word.
        self.hit("x")
        self.shows("x")
        self.assertFalse(self.comp.popup)
        self.hit("Esc")

    def test_no_pinyin_in_it(self):
        """That stands in the text field already: only the words say what the bar looks like."""
        self.hit(*"zhongwen")
        self.s.settle()
        before = self.comp.bar
        self.hit(*"zhongwen" * 3)
        self.shows(" ".join(["zhong wen"] * 4))
        self.assertEqual(self.comp.bar, before)

    def test_width(self):
        """It has to have room on one side of the cursor, so it is never wider than half the window, or 740; but 300 even in a
        narrow window, and never wider than that. What has no room is behind the arrow."""
        for window, widest in (1920, 740), (1280, 640), (1000, 500), (600, 300), (400, 300), (200, 200):
            self.s.window("app", w=window)
            self.hit(*"yi")
            self.s.settle()
            many, width = self.bar_of(WORDS["yi"], 0, window)
            self.assertLessEqual(width, widest)
            self.assertEqual(self.comp.bar[:2], (width, 50), window)
            self.click(width - 32)  # the last thing in it is the arrow
            self.shows("yi")
            self.hit("1")
            self.typed((WORDS["yi"][many],))

    def test_a_word_that_is_too_long(self):
        """It stands there alone, as wide as the bar may be, and there is room for the arrows. All of it is typed."""
        for window, widest in (1920, 740), (1280, 640), (300, 300):
            self.s.window("app", w=window)
            for page in range(3):
                self.hit(*"chang")
                for n in range(page + 1):
                    self.s.settle()
                    self.assertEqual(self.comp.bar[:2], (widest, 50), (window, n))
                    self.click(widest - 32 if n < page else 100)
                self.typed((WORDS["chang"][page],))

    def test_shift(self):
        """Alone it is English for the moment, and Chinese again. The setting stays."""
        self.hit(*"nihao", " ", "Shift", *"ab", "Shift", *"ma", "Shift", ",", "Shift", *"ni", " ")
        self.typed(("\u4f60\u597d",), "a", "b", ("ma",), ",", ("\u4f60",))
        self.assertTrue(self.comp.grab)
        # It stands at the cursor for a second, or until the next key.
        looks = []
        for _ in range(2):
            start = time.monotonic()
            self.hit("Shift")
            self.s.settle()
            looks.append(self.comp.bar)
            self.s.wait(lambda: not self.comp.popup, text="it goes by itself")
            self.assertGreater(time.monotonic() - start, 0.95)
        self.assertEqual([look[:2] for look in looks], [MARK] * 2)
        self.assertNotEqual(*looks)
        self.hit("Shift")
        self.s.settle()
        self.assertEqual(self.comp.bar, looks[0])
        self.comp.real("Enter", 1)
        self.s.settle()
        self.assertFalse(self.comp.popup)
        self.comp.real("Enter", 0)
        self.hit("Shift", "n", "Enter")
        self.typed("Enter", ("n",))
        self.assertFalse(self.comp.bar)
        self.hit("Shift")
        self.s.settle()
        self.s.cmd("typing en")
        self.s.settle()
        self.assertFalse(self.comp.popup)  # the next key does not come here
        self.s.cmd("typing zh")
        self.s.settle()
        # Not when it is held for something else, or for long.
        self.hit("Shift+n")
        self.typed("N")
        self.comp.real("Shift", 1)
        self.s.pump(0.6)
        self.comp.real("Shift", 0)
        self.comp.real("Ctrl", 1)
        self.hit("Shift")
        self.comp.real("Ctrl", 0)
        self.hit(*"ni")
        self.shows("ni")
        self.hit("Esc")
        # It ends with the field.
        self.hit("Shift")
        self.s.settle()
        self.assertEqual(self.comp.bar, looks[0])
        self.comp.leave()
        self.comp.enter("other")
        self.s.settle()
        self.hit(*"ni", " ")
        self.typed(("\u4f60",))
        self.assertEqual([r for r in self.comp.raw if r[0] == "Shift"], [("Shift", 1), ("Shift", 0)] * 13)

    def test_english_in_between(self):
        """Behind a number a full stop is a point, but not when something else has been typed since then."""
        self.hit("5", ".", "5", "Shift", *"kg", "Shift", ".")
        self.typed("5", ".", "5", "k", "g", ("\u3002",))
        self.hit("5")
        self.typed("5")
        for language, key, comes in ("en", "k", "k"), ("zh", ".", ("\u3002",)):
            self.s.cmd("typing " + language)
            self.s.settle()
            self.hit(key)
            self.typed(comes)

    def test_keys_of_no_interest(self):
        """The pinyin stays as it is. The bar goes, because nobody knows what such a key does, and comes back with the next one."""
        self.hit(*"ni", "Pause", "ScrollLock", "F5", "Ctrl+c")
        self.typed("Pause", "ScrollLock", "F5", "C-c")
        self.shows("ni")
        self.assertFalse(self.comp.bar)
        self.hit(*"hao")
        self.shows("ni hao")
        self.assertTrue(self.comp.bar)
        self.hit(" ")
        self.typed(("\u4f60\u597d",))
        # That may also be one which changes nothing: men has three words, and no others.
        for letters, key, shown in *(("men", key, ("men",)) for key in ("4", "=", "-", "Down", "PageUp")), \
                ("zhongwen", "Left", ("zhong wen", 8)):
            self.hit(*letters, "F5")
            self.typed("F5")
            self.s.wait(lambda: not self.comp.bar, text="it is gone")
            self.hit(key)
            self.s.wait(lambda: self.comp.bar, text="it is back after " + key)
            self.shows(*shown)
            self.hit("Esc")

    def test_no_words(self):
        """There is no bar then, only the pinyin in the field. It comes with the words, and goes with them."""
        for key, bar in ("m", False), ("e", False), ("n", True), ("Left", False), ("Right", True), ("Backspace", False):
            self.hit(key)
            self.s.settle()
            self.assertTrue(self.comp.preedit)
            self.s.wait(lambda: bool(self.comp.popup) == bar, text="after " + key + (": the bar" if bar else ": no bar"))
        self.hit("2", " ")  # nothing has the number 2, and space takes the letters as they are
        self.typed(("me",))

    def test_language(self):
        """Super and space is a command of sway."""
        self.comp.real("Super", 1)
        self.comp.real(" ", 1, bound=True)
        self.s.settle()
        self.s.cmd("typing")
        self.s.wait_shown("toast")
        self.assertFalse(self.comp.grab or self.comp.popup)
        self.comp.real(" ", 0)
        self.comp.real("Super", 0)
        self.s.settle()
        self.assertEqual(self.comp.raw, [("Super", 1), ("Super", 0)])
        self.s.cmd("typing")
        self.s.settle()
        self.hit(*"ni")
        self.shows("ni")
        # The keys come here until what they have typed so far has arrived.
        self.comp.raw = []
        self.comp.meanwhile = [lambda: (self.comp.done(), self.hit("a"))]
        self.s.cmd("typing en")
        self.typed(("ni",), "a")
        self.assertFalse(self.comp.grab)
        self.assertEqual(self.comp.raw, [("a", 1), ("a", 0)])

    def test_held_at_the_edges(self):
        """A key that is held when the keys begin or cease to come here is let go once, and nothing repeats for ever."""
        self.comp.leave()
        self.s.settle()
        self.comp.real("Down", 1)
        self.comp.enter("")
        self.s.settle()
        self.assertTrue(self.comp.grab)
        self.hit("n")
        self.comp.real("Down", 0)
        self.shows("n")
        self.assertEqual(self.comp.raw, [("Down", 1), ("Down", 0)])
        self.hit("Esc")
        self.comp.raw = []
        # For the application: it is told, although the release does not come here.
        self.comp.real("Ctrl", 1)
        self.comp.real("Tab", 1)
        self.comp.real("n", 1)
        self.s.settle()
        self.comp.leave()
        self.s.settle()
        self.assertFalse(self.comp.grab)
        self.assertEqual(sorted(self.comp.raw), sorted((k, d) for k in ("Ctrl", "Tab", "n") for d in (0, 1)))
        self.assertEqual(self.comp.mods, CTRL)
        self.comp.enter("")
        self.s.settle()
        for key in "n", "Tab", "Ctrl":
            self.comp.real(key, 0)
        self.s.settle()
        self.assertEqual(len(self.comp.raw), 6)
        self.assertEqual(self.comp.mods, 0)
        # For the pinyin: the application has not seen it at all.
        self.comp.raw = []
        self.hit("n")
        self.comp.real("Backspace", 1)
        self.s.settle()
        self.comp.leave()
        self.s.settle()
        self.comp.real("Backspace", 0)
        self.s.pump(0.8)
        self.assertEqual(self.comp.raw, [])

    def test_overlap(self):
        """Fast hands press the next key before they have let go of the last one."""
        keys = [*"nihao", " ", "Enter", "Left", *"ma", " "]
        for key, next in zip([None] + keys, keys + [None]):
            if next:
                self.comp.real(next, 1)
            if key:
                self.comp.real(key, 0)
        self.typed(("\u4f60\u597d",), "Enter", "Left", ("\u5417",))
        self.assertEqual(self.comp.raw, [("Enter", 1), ("Left", 1), ("Enter", 0), ("Left", 0)])

    def test_repeat(self):
        """What is held for the application repeats there, what is held for the pinyin does so here, until none is left."""
        self.comp.leave()
        self.comp.repeat = 10, 500
        self.comp.told = self.comp.told_keymap = None  # psl-shell keeps the keyboard when it reads both in one go: it is told anyway
        self.comp.enter("")
        self.s.settle()
        self.hit(*"nihao")
        start = time.monotonic()
        self.comp.real("Backspace", 1)
        self.shows("ni h a")
        self.s.wait(lambda: self.comp.preedit != ("ni h a", 6, 6), text="it repeats")
        self.assertGreater(time.monotonic() - start, 0.49)
        self.s.wait(lambda: not self.comp.preedit, text="none is left")
        self.assertGreater(time.monotonic() - start, 0.79)  # three more
        self.s.pump(0.3)
        self.comp.real("Backspace", 0)
        self.s.settle()
        self.assertEqual((self.comp.got, self.comp.raw), ([], []))
        # Another key ends it. Letters do not repeat.
        self.hit(*"zhongwen")
        self.shows("zhong wen")
        self.comp.real("Left", 1)
        self.s.wait(lambda: self.comp.preedit[1] < len("zhong"), text="it goes back by some letters")
        self.comp.real("a", 1)
        self.s.settle()
        shown = self.comp.preedit
        self.s.pump(0.8)
        self.assertEqual(self.comp.preedit, shown)
        self.comp.real("Left", 0)
        self.assertEqual(shown[0].count("a"), 1)
        self.assertLess(shown[0].replace(" ", "").index("a"), len("zhong"))
        self.comp.real("a", 0)
        self.hit("Esc")
        self.comp.real("Backspace", 1)
        self.s.pump(0.8)
        self.assertEqual(self.comp.raw, [("Backspace", 1)])
        self.comp.real("Backspace", 0)
        self.s.settle()
        self.assertEqual(self.comp.raw, [("Backspace", 1), ("Backspace", 0)])

    def test_caps_lock(self):
        """Capital letters are no pinyin."""
        self.hit("CapsLock", *"ni", "Enter", "CapsLock", *"ni")
        self.shows("ni")
        self.typed("N", "I", "Enter")

    def test_layout(self):
        """The letters are those of the keyboard that is there, and the application gets its keymap."""
        self.comp.real_keymap = b"""xkb_keymap {
            xkb_keycodes { include "evdev" };
            xkb_types { include "complete" };
            xkb_compat { include "complete" };
            xkb_symbols { include "pc+de" };
        };\0"""
        self.hit(*"yhongwen")  # y and z have changed places
        self.shows("zhong wen")
        self.hit(" ", "Enter")
        self.typed(("\u4e2d\u6587",), "Enter")
        board = self.comp.boards[self.comp.last]
        self.assertEqual(board.keymap, self.comp.real_keymap)
        # The keymap comes with every text field. The application is not given it again as long as it is the same.
        maps = board.maps
        for _ in range(3):
            self.comp.leave()
            self.s.wait(lambda: not self.comp.grab, text="the keys go to the application")
            self.comp.enter("")
            self.s.wait(lambda: self.comp.grab, text="the keys come here")
            self.hit("Left")
            self.typed("Left")
        self.assertIs(self.comp.boards[self.comp.last], board)
        self.assertEqual(board.maps, maps)

    def test_order(self):
        """However fast it is typed, and whatever the application says meanwhile"""
        done, nothing = self.comp.done, lambda: None
        self.comp.meanwhile = [done, nothing, done, done, nothing, nothing] * 9
        self.hit(*"nihao", " ", "Enter", *"zhongwen", " ", ",", "Left", *"ma", "Enter", "Backspace", *"ao", "Shift+a", "Ctrl+c", *"ni", "Tab")
        self.typed(("\u4f60\u597d",), "Enter", ("\u4e2d\u6587\uff0c",), "Left", ("ma",), "Backspace", ("\u554a\u54e6",), "A", "C-c",
                   ("\u4f60",), "Tab")
        self.shows(None)

    def test_anything(self):
        for seed in range(8):
            typed = self.anything(seed, True)
            self.hit(*typed)
            self.typed(*self.expected(typed, True))
            self.shows(None)
            self.assertFalse(self.comp.bar)
        self.assertEqual(self.comp.raw[::2], [(k, 1) for k, _ in self.comp.raw[::2]])
        self.assertEqual(self.comp.raw[1::2], [(k, 0) for k, _ in self.comp.raw[::2]])

    def test_the_button_for_the_other_one(self):
        """The round one of the class Call goes with the first key, also with one that the application does not get, and does not come
        while there is pinyin: the field is still empty then, if the application is asked."""
        def click_into_it():
            self.s.tap("app", 300, 200)
            self.comp.say("")

        for first in "F5", "n":
            click_into_it()
            self.s.wait_shown("keyboard-call")
            self.hit(first)
            self.s.wait_hidden("keyboard-call", 1)
        self.typed("F5")
        self.shows("n")
        click_into_it()
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("keyboard-call"))
        self.hit("i")
        self.shows("ni")
        self.hit("Esc")
        self.shows(None)
        click_into_it()
        self.s.wait_shown("keyboard-call")

    def test_with_the_screen(self):
        """Both at once: the words are where the last key was."""
        self.call()
        self.hit(*"ni")
        self.shows("ni")
        self.assertTrue(self.comp.bar)
        self.quickly(*"hao")
        self.shows("ni hao")
        self.assertFalse(self.comp.bar)
        self.key("word-1")
        self.typed(("\u62df\u597d",))
        self.quickly(*"ni")
        self.shows("ni")
        self.assertFalse(self.comp.bar)
        self.hit(*"hao")
        self.shows("ni hao")
        self.assertTrue(self.comp.bar)
        # A key on the screen may close the window, too.
        self.key("ctrl", "w")
        self.typed("C-w")
        self.assertFalse(self.comp.bar)
        self.shows("ni hao")
        # The list on the screen closes when the words are at the cursor again, whatever the key does.
        for key, shown in ("8", "shi"), ("Down", "shi"), ("a", "shi a"):
            self.quickly("esc", *"shi")
            self.shows("shi")
            self.open_list()
            self.key("words-on")
            self.hit(key)
            self.s.wait(lambda: self.comp.bar, text="the small bar")
            self.shows(shown)
            self.assertNotIn("key:words-on", self.regions)
        self.hit("Esc", *"shi", "Down", "2")
        self.typed((WORDS["shi"][8],))
        self.quickly(*"shi")
        self.shows("shi")
        self.open_list()
        self.key("words-on")
        self.hit("2")  # that is the second one at the cursor, not on this page of the list
        self.typed((WORDS["shi"][1],))
        self.hit(*"nihao")
        # Putting it away says nothing about what comes from the other one.
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.shows("ni hao")
        self.hit(" ")
        self.typed(("\u4f60\u597d",))

    def test_not_ready(self):
        """The keys wait here, and the bar says why. None is lost."""
        self.hit(*"ni")
        self.shows("ni")
        self.trouble("slow")
        with open("/proc/%d/task/%d/children" % (self.s.proc.pid, self.s.proc.pid)) as f:
            os.kill(int(f.read()), 9)
        self.typed(("ni",))
        start = time.monotonic()
        self.hit(*"nihao", " ", "Enter")
        self.s.wait(lambda: self.comp.bar, text="it says so")
        self.assertGreater(time.monotonic() - start, 0.5)
        self.assertEqual((self.comp.got, self.comp.raw), ([], []))
        self.no_trouble()
        self.typed(("\u4f60\u597d",), "Enter")
        self.assertFalse(self.comp.bar)

    def test_program_ends(self):
        for kind in "die", "nonsense", "hang":
            self.hit(*"ni")
            self.shows("ni")
            self.trouble(kind)
            self.hit(*"hao", " ", "Enter")
            self.typed(("ni",), "h", "a", "o", " ", "Enter")
            self.assertFalse(self.comp.bar)
            self.hit(*"nihao", "2")
            self.typed(("\u62df\u597d",))

    def test_window_closes(self):
        """The small bar goes at the first sign of it."""
        self.hit(*"ni")
        self.shows("ni")
        self.assertTrue(self.comp.popup)
        self.comp.leave(done=False)
        self.s.settle()
        self.assertFalse(self.comp.popup)
        self.comp.enter("")  # it was the same field once more
        self.shows("ni")
        self.assertTrue(self.comp.bar)

    def test_field_left(self):
        """What has not been decided is gone. What was typed behind it reaches the application."""
        self.hit(*"nihao")
        self.shows("ni hao")
        self.comp.meanwhile = [self.comp.leave]
        self.hit("Backspace", " ", "Enter")
        self.s.settle()
        self.assertFalse(self.comp.grab)
        self.assertFalse(self.comp.bar)
        self.assertEqual(self.comp.preedit, None)
        self.comp.enter("")
        self.s.wait(lambda: self.comp.grab, text="the keys come here again")
        self.hit(*"ni")
        self.shows("ni")
        self.comp.got, self.comp.raw = [], []
        self.trouble("hang")
        self.hit("Backspace", "Ctrl+c", "F5", "a")
        self.s.settle()
        self.assertEqual(self.comp.raw, [])
        self.comp.leave()
        self.typed("C-c", "F5")

    def test_compositor_restarts(self):
        self.hit(*"ni")
        self.comp.real("Down", 1)
        self.s.settle()
        self.comp.stop()
        self.s.pump(0.3)
        self.compositor()
        self.s.wait(lambda: self.comp.im, text="it has connected again")
        self.comp.enter("")
        self.s.wait(lambda: self.comp.grab, text="the keys come here")
        self.hit(*"nihao", " ", "Enter")
        self.typed(("\u4f60\u597d",), "Enter")
        self.assertEqual(self.comp.raw, [("Enter", 1), ("Enter", 0)])


class ClicksWithKeyboard(Clicking, WithKeyboard):
    """A real keyboard, and clicks into the text field"""

    def test_it_goes_in_the_middle(self):
        """One without a cable falls asleep while pinyin is being composed. What nobody can go on with is gone, and the next click
        brings the keyboard on the screen."""
        for on_screen in False, True:
            self.comp.enter("some text")
            if on_screen:  # both of them are used
                self.call()
            self.hit("n", "i")
            self.shows("ni")
            self.unplug("event0")
            self.s.wait(lambda: not self.comp.grab, text="there is no real keyboard any more")
            if on_screen:
                self.shows("ni")
                self.put_away()
            self.shows(None)
            self.s.pump(0.1)  # what the application has said about that is not about the click
            self.comp.asked = 0
            self.click()
            self.comp.cursor = 2, 2
            self.comes(0.14, 0.4)
            self.assertEqual(self.words(), [])
            self.key("n")
            self.shows("n")
            self.plug("event0", "0003", LETTERS)
            self.s.wait_hidden("keyboard")
            self.comp.leave()
            self.s.settle()


class WithSway(Sway, WithKeyboard):
    """What only sway knows: whether the keyboard is with a dialog in front of the window, and which keys it has used itself"""

    def dialog(self):
        """It opens or closes, and the field in it or behind it gets the keyboard."""
        self.comp.leave()
        self.sway.dialog("app")
        self.comp.enter("")
        self.s.pump(0.1)

    def stands(self, preedit, words=None):
        """The application shows this pinyin, with these words behind it when there is no small bar for them."""
        line = preedit + "".join("  %d%s" % w for w in enumerate(words or (), 1))
        want = (line, len(preedit), len(preedit)), words is None
        patience = Patience(5)
        while (self.comp.preedit, bool(self.comp.bar)) != want and not patience.over():
            self.s.pump(0.02)
        self.assertEqual((self.comp.preedit, bool(self.comp.bar)), want)

    def test_dialog(self):
        """The words stand behind the pinyin: sway 1.12 may end when a dialog closes on which something of psl-shell hangs."""
        self.hit(*"ni")
        self.stands("ni")
        self.hit("Esc")
        self.dialog()
        shi = WORDS["shi"]
        self.hit(*"shi")
        self.stands("shi", shi[:7])
        self.hit("=")
        self.stands("shi", shi[7:14])
        self.hit("=", "-", "2")
        self.typed((shi[8],))
        self.hit(*"men")
        self.stands("men", WORDS["men"])
        self.hit("Left")
        self.s.settle()
        self.assertEqual(self.comp.preedit[0][:3], "men")
        self.assertEqual(self.comp.preedit[1:], (2, 2))
        self.hit("End", " ")
        self.typed((WORDS["men"][0],))
        self.assertEqual(self.comp.preedit, None)
        self.dialog()
        self.hit(*"ni")
        self.stands("ni")
        # With the keys on the screen they stand there.
        self.hit("Esc")
        self.dialog()
        self.call()
        self.quickly(*"ni")
        self.shows("ni")
        self.hit(*"hao")
        self.stands("ni hao", [*WORDS["nihao"], *WORDS["ni"]][:7])
        self.quickly("backspace")
        self.shows("ni h a")

    def test_unexpected_dialog(self):
        """sway may say later than the application that it is one."""
        self.hit(*"ni")
        self.stands("ni")
        self.sway.dialog("app")
        self.stands("ni", WORDS["ni"][:7])
        # In the window behind it as well: when that one closes, it is the dialog that gets the keyboard at once.
        self.sway.go_behind("app")
        self.s.settle()
        self.stands("ni", WORDS["ni"][:7])
        self.sway.dialog("app")
        self.stands("ni")
        # The language of the moment does not stand at the cursor either.
        self.s.wait_hidden("toast")
        self.hit("Esc", "Shift")
        self.s.wait(lambda: self.comp.bar and self.comp.bar[:2] == MARK, text="the language")
        shown = time.monotonic()
        self.sway.dialog("app")
        self.s.wait(lambda: not self.comp.popup, text="it is gone")
        self.assertLess(time.monotonic() - shown, 0.9, "it went by itself")
        self.hit("Shift")
        self.s.wait_shown("toast")
        self.assertFalse(self.comp.popup)
        self.hit(*"ma", " ")
        self.typed(("\u5417",))

    def test_window_closes(self):
        """What hangs on it goes before sway hears of it."""
        self.hit(*"ni")
        self.stands("ni")
        self.s.cmd("close-window")
        patience = Patience(5)
        kill = lambda: [c for c in self.sway.commands if "kill" in c]  # it has been told something about Esc before (10.4)
        while not kill() and not patience.over():
            time.sleep(0.01)  # and nothing else is looked at meanwhile
        self.assertTrue(kill())
        self.s.pump()
        self.assertFalse(self.comp.popup)

    def test_key_of_sway_while_busy(self):
        """Then both are waiting, on two connections: what sway has said, and that Shift has been let go."""
        self.addCleanup(self.s.proc.send_signal, signal.SIGCONT)
        self.hit(*"ni")
        self.s.settle()
        self.s.proc.send_signal(signal.SIGSTOP)
        self.comp.real("Shift", 1)
        self.comp.real("Print", 1, bound=True)
        self.sway.event("run", kind=5)
        self.comp.real("Shift", 0)
        self.comp.real("Print", 0)
        self.s.proc.send_signal(signal.SIGCONT)
        self.hit(*"hao", " ")
        self.typed(("\u4f60\u597d",))

    def test_key_right_after_the_field(self):
        """psl-shell is busy when the field goes. What is pressed meanwhile has come to it, and the application gets it."""
        self.addCleanup(self.s.proc.send_signal, signal.SIGCONT)
        self.s.proc.send_signal(signal.SIGSTOP)
        self.comp.leave()
        self.hit("Ctrl+Shift+n", "Enter")
        self.s.proc.send_signal(signal.SIGCONT)
        self.typed("C-N", "Enter")
        self.s.wait(lambda: not self.comp.grab, text="the keyboard is given back")

    def test_key_right_after_the_language(self):
        """The same when it has heard that English is wanted: that comes another way than the keys."""
        self.addCleanup(self.s.proc.send_signal, signal.SIGCONT)
        self.s.proc.send_signal(signal.SIGSTOP)
        self.s.cmd("typing en")
        self.hit("Ctrl+c", "Enter")
        self.s.proc.send_signal(signal.SIGCONT)
        self.typed("C-c", "Enter")
        self.s.wait(lambda: not self.comp.grab, text="the keyboard is given back")

    def test_key_of_sway(self):
        """Shift with one is no Shift alone, whichever is let go first, and when sway says late that it has used it."""
        for first, second, late in ("Print", "Shift", False), ("Shift", "Print", False), ("Print", "Shift", True):
            self.hit(*"ni")
            self.comp.real("Shift", 1)
            self.comp.real("Print", 1, bound=True)
            self.s.settle()
            if not late:
                self.sway.event("run", kind=5)
                self.s.pump(0.1)
            self.comp.real(first, 0)
            self.comp.real(second, 0)
            self.hit(*"hao", " ")
            self.typed(("\u4f60\u597d",))


class LessonStep:
    """The step of the lessons about typing (6.10). What it shows is in test_setup.py."""

    def begin_step(self):
        self.s.cmd("lessons")
        self.s.wait_shown("lesson")
        for _ in range(5):
            self.s.click("lesson", "skip")
        self.s.wait(lambda: self.up and "settings" not in self.regions, text="the keyboard is there for the lesson")

    def ends(self):
        """It was done right: the keyboard goes, and nothing has reached the application."""
        self.s.wait_hidden("keyboard")
        self.s.settle()
        self.assertEqual((self.comp.got, self.comp.raw, self.comp.preedit), ([], [], None))
        self.s.pump(0.5)
        self.assertFalse(self.up)


class Lesson(LessonStep, WithPinyin):
    def test_nothing_reaches_the_application(self):
        """There is a text field behind it. It has its keyboard back with the next click into it."""
        self.s.cmd("typing zh")
        self.comp.enter("text")
        self.s.wait_shown("keyboard")
        self.begin_step()
        self.quickly(*"ni", "space", "enter", "backspace", "a")
        self.ends()
        self.assertEqual(self.comp.field, "text")
        self.s.click("lesson", "stop")
        self.s.tap("app", 300, 200)
        self.comp.say("text")
        self.s.wait_shown("keyboard")
        self.assertIn("settings", self.regions)
        self.quickly(*"ni", "space")
        self.typed(("\u4f60",))

    def test_only_when_asked(self):
        """Here it comes all the same. It was there before, or not: afterwards it is gone."""
        self.s.cmd("set keyboard asked")
        self.s.settle()
        for called in False, True:
            if called:
                self.call()
            self.begin_step()
            self.key("a", "b")
            self.ends()
            self.s.click("lesson", "stop")
            self.s.wait_hidden("lesson")


class LessonWithKeyboard(LessonStep, WithKeyboard):
    def test_real_keys(self):
        """The keyboard on the screen comes although there is a real one. What is typed on that goes nowhere either, and it is not what
        the lesson is about."""
        self.begin_step()
        self.hit(*"nihao", " ", "Enter", "a", "Backspace", "Ctrl+a", "Left")
        self.s.pump(1.5)
        self.assertTrue(self.up)
        self.key("a", "b")
        self.ends()
        self.s.click("lesson", "stop")
        self.s.wait(lambda: self.comp.grab, text="the keys come here, for the field")
        self.hit(*"ni", " ", "Enter")
        self.typed(("\u4f60",), "Enter")


if __name__ == "__main__":
    unittest.main()
