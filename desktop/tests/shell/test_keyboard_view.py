# SPDX-License-Identifier: BSL-1.0
"""Typing Chinese on the real desktop of test_view.py (docs/05-shell.md 9.8), on the screen and with a real keyboard: sway, a
terminal and applications with GTK say what has arrived. The words are those of fakepinyin.py. About a minute.

    python3 -B test_keyboard_view.py [-v] [name of a test]

What test_view.py needs. One test is left out without Thunar, one without a C compiler and GTK 3 with its headers.
"""
import os, random, re, select, shutil, signal, subprocess, sys, tempfile, time, tty, unittest

from fakepinyin import WORDS, Pinyin
from test_view import LEFT, SHOTS, SPACED, W, Session, ctl, nodes, seen, until, where

HERE = os.path.dirname(os.path.abspath(__file__))
LETTERS = "ffffffffffffffff ffffffffffffffff"  # the keys that the kernel says a keyboard has
GTK = shutil.which("cc") and shutil.which("pkg-config") and subprocess.run(["pkg-config", "--exists", "gtk+-3.0"]).returncode == 0


def in_terminal(path):
    """An application: what arrives is added to a file, and what comes out of a pipe goes to the terminal. "end" ends it."""
    tty.setraw(0)
    say, got = os.open(path + ".say", os.O_RDWR), b""
    with open(path, "ab", buffering=0) as f:
        while got != b"end":
            for fd in select.select([0, say], [], [])[0]:
                got = os.read(fd, 4096)
                f.write(got) if fd == 0 else os.write(1, got)


def window(app):
    """The one of an application. It has another name while the shell still remembers the last one."""
    return next((id for id, n in nodes().items() if re.fullmatch(app + r"(-\d+)?", id) and n["visible"]), None)


class Typing(Session):

    @classmethod
    def file(cls, name, text):
        path = os.path.join(cls.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="psl-typing-")
        cls.addClassCleanup(shutil.rmtree, cls.dir, True)
        pinyin = cls.file("psl-pinyin", "#!/bin/sh\nexec '%s' -B '%s/fakepinyin.py'\n" % (sys.executable, HERE))
        os.chmod(pinyin, 0o755)
        cls.written = os.path.join(cls.dir, "written")
        os.mkfifo(cls.written + ".say")
        cls.file("applications/writer.desktop", "[Desktop Entry]\nType=Application\nName=Writer\nIcon=utilities-terminal\n"
                 "Exec=foot --title Writer -e %s -B %s/test_keyboard_view.py --terminal %s\n" % (sys.executable, HERE, cls.written))
        cls.log = os.path.join(cls.dir, "log")
        if GTK:
            flags = subprocess.run(["pkg-config", "--cflags", "--libs", "gtk+-3.0"], stdout=subprocess.PIPE, text=True).stdout.split()
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", HERE + "/dialog.c", "-o", cls.dir + "/dialog", *flags], check=True)
            os.mkfifo(cls.log + ".say")
            cls.file("applications/dialog.desktop", "[Desktop Entry]\nType=Application\nName=Dialog\nIcon=utilities-terminal\n"
                     "Exec=%s/dialog %s.say %s\n" % (cls.dir, cls.log, cls.log))
        os.makedirs(os.path.join(cls.dir, "dev/input"))
        os.environ.update(PSL_SHELL_PINYIN=pinyin, FAKEPINYIN=cls.dir, PSL_SHELL_SYSROOT=cls.dir,
                          XDG_DATA_DIRS=cls.dir + ":/usr/local/share:/usr/share")
        super().setUpClass()

    def tearDown(self):
        super().tearDown()
        for app, file in ("writer", self.written), ("dialog", self.log):
            if window(app):
                self.say("end", file)
                until(lambda: not window(app), "the end of the " + app)
        if seen("keyboard"):
            ctl("shell", "keyboard")
        ctl("shell", "typing en")

    # what the user does

    def tap(self, *keys):
        """On the screen"""
        for key in keys:
            until(lambda: "key:" + key in self.regions(), key)
            self.click("keyboard", "key:" + key)

    def hit(self, *keys, pause=0.06):
        """On the real keyboard"""
        for key in keys:
            self.keyboard.press(*key.split("+"))
            time.sleep(pause)

    def plug(self):
        self.file("sys/class/input/event0/device/id/bustype", "0003\n")
        self.file("sys/class/input/event0/device/capabilities/key", LETTERS + "\n")
        self.file("dev/input/event0", "")
        self.addCleanup(self.unplug)
        time.sleep(0.5)

    def unplug(self):
        shutil.rmtree(os.path.join(self.dir, "sys/class/input"))
        os.unlink(os.path.join(self.dir, "dev/input/event0"))

    def open(self, app):
        """It is there, in front of the others, and has the focus."""
        ctl("shell", "launch " + app)
        self.win = until(lambda: window(app), app)
        until(lambda: seen("bar:" + self.win) and seen(self.win)["focus"], "the focus of " + app)

    def terminal(self, say=""):
        """A new terminal: say changes how it takes keys"""
        self.open("writer")
        self.say("\033[H" + say)
        time.sleep(0.3)
        self.arrived()

    # what comes of it

    def regions(self):
        return [r[0] for r in (seen("keyboard") or {"regions": []})["regions"]]

    def say(self, text, file=None):
        with open((file or self.written) + ".say", "w") as f:
            f.write(text)

    def arrived(self):
        """What the terminal has got since the last time"""
        with open(self.written, "rb") as f:
            f.seek(getattr(type(self), "read", 0))
            new = f.read()
            type(self).read = f.tell()
        return new.decode()

    def arrives(self, want):
        got = ""
        end = time.monotonic() + 5
        while len(got) < len(want) and time.monotonic() < end:
            got += self.arrived()
            time.sleep(0.03)
        time.sleep(0.15)
        self.assertEqual(got + self.arrived(), want)

    def lines(self):
        """What dialog.c has said"""
        with open(self.log) as f:
            return ["", *f.read().split("\n")[:-1]]

    def shows(self, want, why=None):
        """The last thing that dialog.c has said: what one of its fields shows"""
        end = time.monotonic() + 5
        while self.lines()[-1] != want and time.monotonic() < end:
            time.sleep(0.03)
        self.assertEqual(self.lines()[-1], want, why)

    def calm(self):
        """A picture to compare with: nothing is on its way, and no message stands in front of the window."""
        time.sleep(0.3)
        until(lambda: "toast" not in nodes(), "the end of the message")
        time.sleep(0.3)
        return self.picture()

    def change(self, before, but=(0, 0)):
        """Where the window has changed since that picture, in its own pixels: left, top, right, bottom; but not in these
        lines. None: nowhere"""
        now, (cx, cy, w, h), size = self.picture(), where(self.win), seen(self.win)
        x0, x1, found = round(cx - w / 2) + 4, round(cx + w / 2) - 4, []
        for y in range(round(cy - h / 2) + 4, round(cy + h / 2) - 4):
            at = 3 * (y * W + x0), 3 * (y * W + x1)
            a, b = now[slice(*at)], before[slice(*at)]
            if a != b and not but[0] <= (y - cy + h / 2) * size["h"] / h < but[1]:
                xs = [i // 3 for i in range(len(a)) if abs(a[i] - b[i]) > 8]
                found += [(x0 + x, y) for x in xs[:1] + xs[-1:]]
        if not found:
            return None
        xs, ys = zip(*found)
        return [round((v - c + s / 2) * size[k] / s) for v, c, s, k in
                ((min(xs), cx, w, "w"), (min(ys), cy, h, "h"), (max(xs) + 1, cx, w, "w"), (max(ys) + 1, cy, h, "h"))]

    def click_at(self, x, y):
        """In the window, in its own pixels"""
        (cx, cy, w, h), size = where(self.win), seen(self.win)
        self.go(cx + (x / size["w"] - 0.5) * w, cy + (y / size["h"] - 0.5) * h)
        time.sleep(0.3)
        self.press()
        time.sleep(0.3)

    def expected(self, keys):
        """What a program like psl-pinyin and the keys that it does not want make of it"""
        p, out = Pinyin(), ""
        names = {"space": "space", "enter": "Return", "comma": "comma", "dot": "period", "backspace": "BackSpace"}
        for k in keys:
            answer = p.request("pick %d" % (int(k) - 1) if k.isdigit() and p.letters else "key " + names.get(k, k))
            out += answer["commit"]
            if not answer["taken"]:
                out += {"space": " ", "enter": "\r", "backspace": "\x7f"}.get(k, k)
        return out

    def test_10_a_terminal(self):
        self.terminal()
        until(lambda: seen("keyboard"), "the keyboard")
        self.tap(*"ls", "space")
        self.arrives("ls ")
        self.tap("language")
        clean = self.calm()
        self.tap(*"nihao")
        self.assertTrue(self.change(clean), "the pinyin at the cursor")
        self.arrives("")
        self.tap("word-1")
        self.arrives("\u62df\u597d")
        self.assertIsNone(self.change(clean), "it does not stay")
        self.tap(*"zhongwen", "comma", *"ma", "space", "space", "period", "enter")
        self.arrives("\u4e2d\u6587\uff0c\u5417 \u3002\r")
        self.tap(*"ni", "backspace", "backspace", "backspace")
        self.arrives("\x7f")
        self.tap(*"ma", "esc")
        self.tap(*"shi", "more", "word-12")
        self.arrives(WORDS["shi"][12])
        self.tap(*"ni", "language")
        self.arrives("ni")
        self.tap("a")
        self.arrives("a")
        self.assertIsNone(self.change(clean))

    def test_11_a_window_without_a_text_field(self):
        """It takes nothing but keys: the words come from a keyboard that has them, and then the US one is back."""
        self.terminal("\033[?737769l")
        until(lambda: not seen("keyboard"), "the keyboard to go")
        ctl("shell", "keyboard")
        until(lambda: seen("keyboard"), "the keyboard")
        self.tap("language")
        clean = self.calm()
        self.tap(*"nihao")
        self.assertIsNone(self.change(clean), "it is only on the keyboard")
        self.tap("space", *"zhongwen", "comma", *"ma", "enter")
        self.arrives("\u4f60\u597d\u4e2d\u6587\uff0cma")
        self.tap("language", *"ok", "enter", "shift", "a")
        self.arrives("ok\rA")
        # More characters than one keyboard has room for
        many = "".join(chr(0x4e00 + 7 * i) for i in range(100))
        ctl("shell", "type a" + many + "b")
        self.arrives("a" + many + "b")

    def test_20_a_real_keyboard(self):
        self.terminal()
        until(lambda: seen("keyboard"), "the keyboard")
        self.plug()
        until(lambda: not seen("keyboard"), "the keyboard on the screen to go")
        self.hit(*"ls", "enter")
        self.arrives("ls\r")
        self.hit("super+space")  # sway knows this one
        until(lambda: seen("toast"), "the message")
        clean = self.calm()
        self.hit(*"nihao")
        time.sleep(0.2)
        self.assertTrue(self.change(clean))
        self.arrives("")
        self.hit("space")
        self.arrives("\u4f60\u597d")
        self.assertIsNone(self.change(clean), "it does not stay")
        keys = [*"zhongwen", "comma", *"ma", "space", "space", *"shi", "equal", "2", *"ni", *["backspace"] * 3, "dot", "enter", *"hao", "enter"]
        self.hit(*keys)
        self.arrives("\u4e2d\u6587\uff0c\u5417 " + WORDS["shi"][6] + "\x7f\u3002\rhao")
        self.hit(*"ma", "super+space")
        self.arrives("ma")
        self.hit("a", "comma")
        self.arrives("a,")

    def test_21_the_small_bar(self):
        """It is at the cursor and in the window, wherever the cursor is, and its words can be clicked."""
        self.terminal()
        self.plug()
        ctl("shell", "typing zh")
        self.say("\033[16t\033[18t")
        time.sleep(0.3)
        high, wide, rows, columns = map(int, re.fullmatch(r"\033\[6;(\d+);(\d+)t\033\[8;(\d+);(\d+)t", self.arrived()).groups())
        size = seen(self.win)
        for row, column in (1, 1), (5, columns // 2), (1, columns), (rows, columns), (rows, 1):
            self.say("\033[2J\033[%d;%dH" % (row, column))
            clean = self.calm()
            self.hit(*"shi")
            time.sleep(0.3)
            line = (row - 1) * high - 3, row * high + 6  # the pinyin and what is between it and the bar
            left, top, right, bottom = self.change(clean, line)
            if SHOTS:
                ctl("dump", "view", "%s/bar-%d-%d.ppm" % (SHOTS, row, column))
            above = row == rows
            self.assertLess(abs(bottom - (row - 1) * high if above else top - row * high), 12, (row, column))
            self.assertLess(abs(bottom - top - 82), 12)
            self.assertTrue(0 <= left < right <= size["w"], (left, right))
            self.assertLess(left, (column + 3) * wide)
            self.assertGreater(right, (column - 3) * wide)
            y = (bottom - 30 if above else top + 52)
            if column == 1:
                self.click_at(left + 390, y)  # further ones
                self.hit("3")
                self.arrives(WORDS["shi"][7])
            else:
                self.click_at(left + 96, y)
                self.arrives(WORDS["shi"][1])

    def test_22_every_key_once(self):
        """What the terminal hears of the real keys, also when they begin or end to come to the shell while one is held"""
        self.terminal("\033[>11u")
        self.plug()

        def language(which):
            ctl("shell", "typing " + which)
            time.sleep(0.3)

        def told():
            time.sleep(0.3)
            names = {"57441u": "shift", "57442u": "ctrl", "1D": "left"}
            return [text or names.get(code + end, chr(int(code))) + "+*-"[int(what or 1) - 1] for code, what, end, text in
                    re.findall(r"\033\[(\d+)(?:;\d+(?::(\d))?)?([A-Du])|([^\033]+)", self.arrived())]

        self.hit("a", "shift+b", "ctrl+c")
        same = ["a+", "a-", "shift+", "b+", "b-", "shift-", "ctrl+", "c+", "c-", "ctrl-"]
        self.assertEqual(told(), same)
        language("zh")
        self.hit("ctrl+c", "left", "shift+b", *"ni", "space", "left")
        self.assertEqual(told(), [*same[6:], "left+", "left-", *same[2:6], "\u4f60", "left+", "left-"])
        self.keyboard.down("left")
        time.sleep(1)
        self.keyboard.up("left")
        held = told()
        self.assertGreater(len(held), 6)
        self.assertEqual(held, ["left+", *["left*"] * (len(held) - 2), "left-"])
        for key in "a", "left", "shift", "ctrl":
            language("en")
            self.keyboard.down(key)
            time.sleep(0.2)
            language("zh")
            self.keyboard.up(key)
            self.hit(*"ni", "space")
            self.assertEqual([k for k in told() if k[-1] != "*"], [key + "+", key + "-", "\u4f60"])
            if key == "a":
                continue  # it is pinyin now
            self.keyboard.down(key)
            time.sleep(0.2)
            language("en")
            self.keyboard.up(key)
            self.hit("a")
            self.assertEqual([k for k in told() if k[-1] != "*"], [key + "+", key + "-", "a+", "a-"])

    def test_23_fast(self):
        """Faster than anybody types"""
        self.terminal()
        self.plug()
        ctl("shell", "typing zh")
        time.sleep(0.5)
        rnd = random.Random(1)
        for pause in 0.05, 0.02, 0:
            keys = []
            for _ in range(40):
                keys += [*rnd.choice(("ni", "hao", "ma", "nihao", "zhongwen", "nimen")), rnd.choice(("space", "space", "1", "2", "comma", "enter"))]
            self.hit(*keys, pause=pause)
            time.sleep(0.5)
            self.arrives(self.expected(keys))

    def test_24_two_hands(self):
        """What they do is still the wheel with Ctrl (5.6), although the keys go another way than the wheel."""
        self.terminal("\033[?1000h\033[?1006h")
        self.plug()
        ctl("shell", "typing zh")
        time.sleep(0.5)
        for steps, button in (1, 80), (-1, 81):  # 64 and 65 with Ctrl
            self.point(self.win)
            self.mouse.button(LEFT, True)
            time.sleep(0.1)
            for _ in range(8):
                self.mouse.wheel(steps)
                time.sleep(0.05)
            self.mouse.button(LEFT, False)
            time.sleep(0.5)
            got = re.findall(r"\033\[<(\d+);\d+;\d+M", self.arrived())
            self.assertGreaterEqual(len(got), 8)
            self.assertEqual(set(got), {str(button)})
        self.hit(*"ni", "space", "enter")  # Ctrl does not stay
        self.arrives("\u4f60\r")

    def test_25_a_key_of_sway(self):
        """Shift and Print is a picture, and no Shift alone."""
        self.terminal()
        self.plug()
        ctl("shell", "typing zh")
        time.sleep(0.5)
        for order in ("print", "shift"), ("shift", "print"):
            self.hit(*"ni")
            self.keyboard.down("shift", "print")
            time.sleep(0.05)
            self.keyboard.up(*order)
            time.sleep(0.3)
            self.hit(*"hao", "space")
            self.arrives("\u4f60\u597d")

    @unittest.skipUnless(shutil.which("thunar"), "there is no Thunar")
    def test_30_a_name(self):
        """GTK: a new folder gets the name. sway goes on when the dialog has closed, although words have just stood there."""
        def folder(name):
            until(lambda: name in os.listdir(self.rig.path("home")), "the folder " + name)

        self.open("thunar")
        self.hit("ctrl+shift+n")
        until(lambda: seen("keyboard"), "the keyboard")
        self.tap("language", *"nihao", "word-0", *"ma", "word-1", "enter")
        folder("\u4f60\u597d\u5988")
        self.plug()
        self.hit("ctrl+shift+n")
        time.sleep(1)
        self.hit(*"zhongwen", "space", *"ni", "2", "comma", "enter")
        folder("\u4e2d\u6587\u5462\uff0c")
        self.hit("ctrl+shift+n")
        time.sleep(1)
        self.hit(*"wen", "space", "shift", "dot", "a", "enter")
        folder("\u6587.a")
        for app in "writer", "thunar", "writer":
            self.open(app)
            time.sleep(0.2)
        self.arrived()
        self.hit("a", "enter")
        self.arrives("a\r")

    @unittest.skipUnless(GTK, "there is no C compiler, or no GTK 3 with its headers")
    def test_31_a_dialog(self):
        """When something of the shell still hangs on a dialog that closes, sway 1.12 ends as soon as the field behind it gets the
        keyboard. The shell sleeps meanwhile, so that it cannot be quicker than sway."""
        open(self.log, "w").close()
        self.open("dialog")
        self.plug()
        ctl("shell", "typing zh")
        time.sleep(0.5)
        size, shell = seen(self.win), self.rig.running["shell"]
        words = "dialog |ni" + "".join("  %d%s" % w for w in enumerate(WORDS["ni"][:5], 1))
        for n, way in enumerate(("button", "shut", "key", "at once", "behind it"), 1):
            if way == "behind it":
                self.hit(*"ni")
                self.shows("window %s|ni" % ("\u597d" * (n - 1)), way)
            self.say("open", self.log)
            if way == "at once":
                self.hit(*"ni")
            until(lambda: self.lines().count("open") == n, "the dialog")
            time.sleep(0.5)
            if way in ("button", "shut", "key"):
                self.hit(*"ni")
                self.shows(words, way)
            if SHOTS:
                ctl("dump", "view", "%s/dialog-%d.ppm" % (SHOTS, n))
            if way == "key":  # it goes through the shell
                self.hit("ctrl+w")
            else:
                shell.send_signal(signal.SIGSTOP)
                self.click_at(size["w"] / 2, size["h"] / 2 + 75) if way == "button" else self.say("shut", self.log)
            until(lambda: self.lines().count("shut") == n, "the end of the dialog")
            time.sleep(0.3)
            shell.send_signal(signal.SIGCONT)
            time.sleep(0.3)
            self.assertIsNone(self.rig.running["sway"].poll(), "sway has ended: " + way)
            self.hit(*"hao", "space")
            self.shows("window %s|" % ("\u597d" * n), way)

    @unittest.skipUnless(GTK, "there is no C compiler, or no GTK 3 with its headers")
    def test_32_a_dialog_that_stays(self):
        """The same the other way round: it does not block the window behind it, and gets the keyboard when that one closes."""
        self.plug()
        ctl("shell", "typing zh")
        words = "window |ni" + "".join("  %d%s" % w for w in enumerate(WORDS["ni"][:5], 1))
        for _ in range(3):
            open(self.log, "w").close()
            self.open("dialog")
            self.hit(*"ni")
            self.shows("window |ni")
            self.hit("esc")
            self.say("free", self.log)
            until(lambda: "open" in self.lines(), "the dialog")
            time.sleep(0.5)
            self.click_at(60, 20)  # in the field of the window, beside the dialog
            self.hit(*"ni")
            self.shows(words)
            self.rig.running["shell"].send_signal(signal.SIGSTOP)
            self.say("gone", self.log)
            until(lambda: "gone" in self.lines(), "the end of the window")
            time.sleep(0.3)
            self.rig.running["shell"].send_signal(signal.SIGCONT)
            time.sleep(0.3)
            self.assertIsNone(self.rig.running["sway"].poll(), "sway has ended")
            self.hit(*"hao", "space")
            self.shows("dialog \u597d|")
            self.say("end", self.log)
            until(lambda: not window("dialog"), "the end of the application")

    def rename(self, id, language):
        """The dialog for the name of this space"""
        ctl("shell", "open spaces")
        until(lambda: seen("spaces"), "the panel")
        self.click("spaces", "more:%d" % id)
        until(lambda: seen("menu"), "the menu")
        self.click("menu", "item:0")
        until(lambda: seen("dialog"), "the dialog")
        ctl("shell", "typing " + language)  # in the terminal it would count only there
        time.sleep(0.5)

    def name(self, id):
        """The one that somebody has given to it"""
        with open(self.rig.path("home/.config/psl-desktop/spaces.conf")) as f:
            return next((line.split("=", 1)[1][:-1] for line in f if line.startswith("%d.name=" % id)), None)

    def test_33_the_name_of_a_space(self):
        """A dialog of the shell with a field (9.7): what is typed is seen there and reaches no window. Then the terminal gets the
        keys again."""
        self.terminal()
        self.plug()
        for language, keys, want in (("en", (*["backspace"] * 6, "shift+m", "y", "space", *"room", "ctrl+c"), "My room"),
                                     ("zh", (*["backspace"] * 7, *"nihao", "space", *"ma", "enter"), "\u4f60\u597dma")):
            self.rename(2, language)
            self.hit(*keys)
            if SHOTS:
                ctl("dump", "view", "%s/name-%s.ppm" % (SHOTS, language))
            self.assertTrue(seen("dialog"))
            self.hit("enter")
            until(lambda: not seen("dialog"), "the end of the dialog")
            self.assertEqual((self.name(2), self.arrived()), (want, ""))
            self.hit("a", "enter")
            self.arrives("a\r")

    def test_34_the_field_keeps_the_keys(self):
        """Whatever happens around it: the space changes, a window is clicked, psl-spaced starts again."""
        self.terminal()
        self.plug()
        self.rename(4, "en")
        self.hit("1")
        ctl("shell", "space next")
        until(lambda: not seen(self.win), "the other space")
        self.hit("2")
        ctl("shell", "space previous")
        until(lambda: seen(self.win), "the window")
        self.hit("3")
        self.click(self.win)
        self.hit("4")
        self.rig.kill("spaced")
        self.rig.start("spaced", SPACED)
        until(lambda: seen("dialog"), "the dialog again", 20)
        self.hit("5", "enter")
        until(lambda: not seen("dialog"), "the end of the dialog")
        self.assertEqual((self.name(4), self.arrived()), ("Workspace12345", ""))
        self.hit("a")
        self.arrives("a")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--terminal"]:
        sys.exit(in_terminal(sys.argv[2]))
    unittest.main()
