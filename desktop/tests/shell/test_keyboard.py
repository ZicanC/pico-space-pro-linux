# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the on-screen keyboard. fakespaced.py stands in for psl-spaced, FakeCompositor for sway and the application
with the text field.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_keyboard.py [-v] [name of a test]

Contract: desktop/docs/05-shell.md 3.8, 4, 9.7, 9.8.
"""
import fcntl, os, random, select, shutil, socket, struct, sys, tempfile, termios, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakespaced import Shell

EXE = os.environ.get("PSL_SHELL") or shutil.which("psl-shell") or "/usr/lib/psl-desktop/psl-shell"
WIDTH, KEYS_END, HEIGHT = 744, 344, 400  # dp; below the keys there is the bar

# evdev numbers of the keys of a US keyboard: their names, or what they type without and with shift
KEYS = {28: "Enter", 14: "Backspace", 15: "Tab", 1: "Esc", 105: "Left", 106: "Right", 103: "Up", 108: "Down", 102: "Home",
        107: "End", 104: "PageUp", 109: "PageDown", 111: "Delete", 57: (" ", " ")}
for first, plain, upper in ((2, "1234567890-=", "!@#$%^&*()_+"), (16, "qwertyuiop[]", "QWERTYUIOP{}"), (30, "asdfghjkl;'`", 'ASDFGHJKL:"~'),
                            (43, "\\zxcvbnm,./", "|ZXCVBNM<>?")):
    KEYS.update(enumerate(zip(plain, upper), first))
SHIFT, CTRL = 1, 4  # bits of the modifiers

# Names of the keys that are not called what they type
NAMES = {"!": "exclam", "@": "at", "#": "numbersign", "$": "dollar", "%": "percent", "^": "asciicircum", "&": "ampersand",
         "*": "asterisk", "(": "parenleft", ")": "parenright", "~": "asciitilde", "`": "grave", "_": "underscore", "-": "minus",
         "/": "slash", ":": "colon", ";": "semicolon", "'": "apostrophe", '"': "quotedbl", "?": "question", "[": "bracketleft",
         "]": "bracketright", "{": "braceleft", "}": "braceright", "=": "equal", "+": "plus", "<": "less", ">": "greater",
         "\\": "backslash", "|": "bar", ",": "comma", ".": "period", " ": "space", "\n": "enter"}

TERMINAL, PASSWORD, NUMBER = 13, 8, 3  # purposes of a text field


def u(*values):
    return struct.pack("=%dI" % len(values), *values)


def text(s):
    data = (s if isinstance(s, bytes) else s.encode()) + b"\0"
    return u(len(data)) + data + b"\0" * (-len(data) % 4)


class FakeCompositor:
    """So much of a Wayland compositor that one client can type: a seat, virtual keyboards, input methods, and one text
    field that has the focus or not. got: what has been typed: keys by name ("a", "A", "C-c", "S-Left"), text as
    ("text",). lost: text that came with an old serial."""

    def __init__(self, path, taken=False):
        self.path, self.taken = path, taken  # taken: there is another input method
        self.got, self.lost, self.faults = [], [], []
        self.meanwhile = []  # what the application does while text is on its way: one of these for every text
        self.conn = self.keymap = self.im = self.field = None
        self.active, self.kind = False, (0, 0)
        self.out = b""  # events; those that belong together leave together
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
        self.conn = self.im = None

    def flush(self):
        out, self.out = self.out, b""
        if self.conn and out:
            try:
                self.conn.sendall(out)
            except (BrokenPipeError, ConnectionResetError):
                pass  # read() notices

    def read(self):
        """When there is something to read: from the client, or a client that connects"""
        if not self.conn:
            self.conn, _ = self.server.accept()
            self.objects, self.fds, self.down, self.mods, self.data, self.out = {1: "wl_display"}, [], set(), 0, b"", b""
            return
        try:
            more, fds, _, _ = socket.recv_fds(self.conn, 65536, 8)
        except ConnectionResetError:
            more, fds = b"", []
        if not more:
            if self.down or self.mods:
                self.faults.append("still pressed: %s %d" % (self.down, self.mods))
            self.hang_up()
            return
        self.fds += fds
        self.data += more
        while len(self.data) >= 8 and len(self.data) >= struct.unpack("=H", self.data[6:8])[0]:
            id, op, size = struct.unpack("=IHH", self.data[:8])
            body, self.data = self.data[8:size], self.data[size:]
            self.request(self.objects.get(id), id, op, body)

    def event(self, id, op, body=b""):
        self.out += struct.pack("=IHH", id, op, 8 + len(body)) + body

    def request(self, kind, id, op, body):
        if kind == "zwp_input_method_v2" and op == 0:
            self.pending = body[4:].split(b"\0")[0].decode()
            return
        v = struct.unpack("=%dI" % (len(body) // 4), body)
        if (kind, op) == ("wl_display", 0):  # sync: the client asks for it in front of every text
            if self.meanwhile:
                self.meanwhile.pop(0)()
            self.event(v[0], 0, u(0))
            self.event(1, 1, u(v[0]))
        elif (kind, op) == ("wl_display", 1):  # get_registry
            self.objects[v[0]] = "wl_registry"
            for name, interface in enumerate(("wl_seat", "wl_other", "zwp_virtual_keyboard_manager_v1", "zwp_input_method_manager_v2")):
                self.event(v[0], 0, u(name) + text(interface) + u(9))
        elif (kind, op) == ("wl_registry", 0):  # bind
            interface = body[8:].split(b"\0")[0].decode()
            self.objects[v[-1]] = interface
            if interface == "wl_seat":
                self.event(v[-1], 0, u(2))
        elif (kind, op) == ("zwp_virtual_keyboard_manager_v1", 0):
            self.objects[v[1]] = "zwp_virtual_keyboard_v1"
        elif (kind, op) == ("zwp_virtual_keyboard_v1", 0):
            fd = self.fds.pop(0)
            self.keymap = os.pread(fd, v[1] + 1, 0)
            os.close(fd)
        elif (kind, op) == ("zwp_virtual_keyboard_v1", 1):
            self.on_key(v[1], v[2])
        elif (kind, op) == ("zwp_virtual_keyboard_v1", 2) and v[1:] == (0, 0, 0):
            self.mods = v[0]
        elif (kind, op) == ("zwp_input_method_manager_v2", 0):
            self.objects[v[1]] = "zwp_input_method_v2"
            if self.taken:
                self.event(v[1], 6)
            else:
                self.im, self.serial, self.active = v[1], 0, False
        elif (kind, op) == ("zwp_input_method_v2", 3):
            self.on_text(v[0])
        elif (kind, op) in (("zwp_virtual_keyboard_v1", 3), ("zwp_input_method_v2", 6), ("zwp_input_method_manager_v2", 1)):
            del self.objects[id]
            self.event(1, 1, u(id))
        else:
            self.faults.append("request %d of %s: %r" % (op, kind, v))

    def on_key(self, code, pressed):
        if pressed == (code in self.down) or not self.keymap:
            self.faults.append("key %d: %d" % (code, pressed))
        if not pressed:
            self.down.discard(code)
            return
        self.down.add(code)
        key = KEYS.get(code, "key %d" % code)
        shift = bool(self.mods & SHIFT)
        self.got.append(("C-" if self.mods & CTRL else "") + (key[shift] if isinstance(key, tuple) else "S-" * shift + key))

    def on_text(self, serial):
        if serial != self.serial or not self.active:
            self.lost.append(self.pending)
            return
        self.got.append((self.pending,))
        if self.field is not None:
            self.say(self.field + self.pending)

    def done(self):
        self.event(self.im, 5)
        self.serial += 1

    # ---- the application

    def say(self, field, cursor=None):
        """The text in the field is this; None: it does not tell."""
        self.field = field
        if field is not None:
            size = len(field if isinstance(field, bytes) else field.encode())
            cursor = size if cursor is None else cursor
            self.event(self.im, 2, text(field) + u(cursor, cursor))
            self.event(self.im, 3, u(0))
        self.event(self.im, 4, u(*self.kind))
        self.done()

    def enter(self, field="", purpose=0, hint=0):
        self.active, self.kind = True, (hint, purpose)
        self.event(self.im, 0)
        self.say(field)

    def leave(self):
        self.active = False
        self.event(self.im, 1)
        self.done()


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

    def settle(self):
        """Until psl-shell has done everything it was told, and sleeps. What it does later by itself is not waited for."""
        def idle():
            told = [fcntl.ioctl(s, termios.TIOCOUTQ, bytes(4)) for s in (self.sock, self.comp.conn) if s]
            with open("/proc/%d/stat" % self.proc.pid) as f:
                state = f.read().rpartition(") ")[2][0]
            return not any(map(any, told)) and state == "S" and not self.comp.out and not select.select(self.sockets(), [], [], 0)[0]
        self.wait(idle, text="psl-shell sleeps")

    def _on_commit(self, m, pairs, fds):
        self.drawn = m["id"], int(m["w"]), int(m["h"])
        super()._on_commit(m, pairs, fds)


class Case(unittest.TestCase):
    taken = False

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="test-keyboard-")
        self.path = os.path.join(self.dir, "wayland")
        self.s = Both(EXE, start=False, env={
            "WAYLAND_DISPLAY": self.path,
            "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
            "PSL_SHELL_CONF": "/nonexistent",
            "PSL_SHELL_SYSROOT": self.dir,
            "XDG_DATA_HOME": self.dir,
            "XDG_DATA_DIRS": self.dir,
            "LC_ALL": "C.UTF-8",
        })
        os.makedirs(os.path.join(self.dir, "dev/input"))
        self.s.windows["app"] = dict(id="app", output="HEADLESS-2", w=1280, h=800, visible=1, min=0, locked=0, only=0, focus=1)
        self.begin()

    def begin(self):
        self.compositor()
        self.s.start()
        self.s.wait(lambda: self.comp.keymap and (self.taken or self.comp.im), text="it is a client of the compositor")
        self.drawn()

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
            self.assertTrue(all(r.x >= 0 and r.y >= 0 and r.x + r.w <= WIDTH and r.y + r.h <= KEYS_END for r in keys), layer)
            self.assertEqual(sum(r.w * r.h for r in keys), WIDTH * KEYS_END, layer)
            for i, a in enumerate(keys):
                for b in keys[i + 1:]:
                    self.assertFalse(a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h, (layer, a.name, b.name))
            for name, kind in ("move", "move"), ("hide", "button"):
                r = self.regions[name]
                self.assertEqual((r.kind, r.y, r.h), (kind, KEYS_END, HEIGHT - KEYS_END))
                self.assertGreaterEqual(r.w, 56)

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
        for name, stroke in ("backspace", "Backspace"), ("left", "Left"):
            where = self.press(name)
            self.s.pump(0.3)
            self.assertEqual(self.comp.got, [], "not yet")
            self.s.pump(1.2)  # 0.5 s and then 12 a second: 13 are due
            self.s.send("long", *where)
            self.s.send("up", *where, ("long", 1))
            self.s.settle()
            n = len(self.comp.got)
            self.assertIn(n, range(8, 15))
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
            self.s.pump(0.8)
            self.assertEqual(self.comp.got, [], end)
            if not self.up:
                self.call()

    def test_shift_and_repeat(self):
        """Shift counts for all of it: the selection grows."""
        self.key("shift")
        where = self.press("left")
        self.s.pump(0.9)
        self.let_go(where)
        self.s.settle()
        self.assertGreaterEqual(len(self.comp.got), 3)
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
        """Without a text field there is no way for these; the others are typed."""
        self.s.cmd("type a\u00e9\u4e2db")
        self.typed("a", "b")
        self.assertIn("2 characters", self.s.output())

    def test_move(self):
        """The handle belongs to psl-spaced; a click on it types nothing."""
        self.s.click("keyboard", "move")
        self.s.look("keyboard", "move")
        self.s.settle()
        self.assertEqual(self.comp.got, [])
        self.assertTrue(self.up)

    def test_control_centre(self):
        """It shows whether the keyboard is there, also when that changes while it is open."""
        self.s.cmd("open control")
        self.s.wait_shown("control")
        on = self.look_of("keyboard", "control")
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.assertNotEqual(self.look_of("keyboard", "control"), on)
        self.call()
        self.assertEqual(self.look_of("keyboard", "control"), on)


class Fields(Case):
    """With a text field that has the focus."""

    def test_comes_and_goes(self):
        self.assertFalse(self.up)
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        self.comp.leave()
        self.s.wait_hidden("keyboard")
        # From field to field it stays.
        self.comp.enter()
        self.s.wait_shown("keyboard")
        hides = len(self.s.sent("hide", id="keyboard"))
        for _ in range(3):
            self.comp.leave()
            self.s.settle()
            self.comp.enter()
            self.s.pump(0.4)
        self.assertEqual(len(self.s.sent("hide", id="keyboard")), hides)

    def test_only_when_asked(self):
        """keyboard=asked: somebody has a real one. Called, it stays until it is put away."""
        self.s.cmd("set keyboard asked")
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
        self.s.cmd("set keyboard auto")
        self.comp.enter("third")
        self.s.wait_shown("keyboard")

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

    def told(self):
        return [m["physical_keyboard"] for m in self.s.sent("set")]

    def test_a_real_one(self):
        """By USB or Bluetooth, with letters: then this one does not come by itself, and psl-spaced is told (5.7)."""
        letters = "10000 7 ff800000000007ff febeffdfffefffff fffffffffffffffe"
        self.assertEqual(set(self.told()), {"0"})
        for name, bus, keys in (("event0", "0019", "40 0 10000000000000 0"),  # keys of the headset
                                ("event1", "0006", letters),                    # one that a program has made
                                ("event2", "0003", "70000 0 0 0 0"),            # a mouse
                                ("mouse0", "0003", letters)):                   # not an event device
            self.plug(name, bus, keys)
        self.s.pump(0.4)
        self.assertEqual(set(self.told()), {"0"})
        self.comp.enter("some text")
        self.s.wait_shown("keyboard")
        for bus in ("0003", "0005"):
            self.plug("event7", bus, letters)
            self.s.wait_hidden("keyboard")
            self.assertEqual(self.told()[-1], "1")
            self.comp.leave()
            self.s.settle()
            self.comp.enter("other text " + bus)
            self.s.pump(0.4)
            self.assertFalse(self.up)
            self.call()  # it comes when it is called, and stays when another one is plugged in
            self.plug("event8", bus, letters)
            self.s.pump(0.4)
            self.assertTrue(self.up)
            self.s.click("keyboard", "hide")
            self.s.wait_hidden("keyboard")
            self.unplug("event8")
            self.s.pump(0.3)
            self.assertEqual(self.told()[-1], "1")
            self.unplug("event7")
            self.s.wait(lambda: self.told()[-1] == "0", text="psl-spaced is told that it is gone")
            self.comp.leave()
            self.s.settle()
            self.comp.enter("third text " + bus)
            self.s.wait_shown("keyboard")

    def test_put_away(self):
        """Then it comes by itself only in another field."""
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
        """What the user has called stays until he puts it away."""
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
        self.by_hand(words)
        self.typed(*[(c,) for c in words])
        self.assertEqual((self.comp.field, self.comp.lost), (words, []))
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
        self.assertIn("2 characters", log)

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


if __name__ == "__main__":
    unittest.main()
