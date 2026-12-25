# SPDX-License-Identifier: BSL-1.0
"""Typing Chinese on the real desktop of test_view.py (docs/05-shell.md 9.8), on the screen and with a real keyboard: sway, a
terminal, applications with GTK and the pages of the browser say what has arrived. The words are those of fakepinyin.py. Four or
five minutes.

    python3 -B test_keyboard_view.py [-v] [name of a test]

What test_view.py needs. One test is left out without Thunar, one without the browser, and those that need a C compiler and GTK 3
with its headers without these.
"""
import os, random, re, select, shutil, signal, subprocess, sys, tempfile, time, tty, unittest, urllib.parse

from fakepinyin import WORDS, Pinyin
from test_programs import cons
from test_view import LEFT, SHOTS, SPACED, W, Session, ctl, nodes, seen, until, where

HERE = os.path.dirname(os.path.abspath(__file__))
BROWSER = "/usr/lib/psl-desktop/psl-browser"
LETTERS = "ffffffffffffffff ffffffffffffffff"  # the keys that the kernel says a keyboard has
GTK = shutil.which("cc") and shutil.which("pkg-config") and subprocess.run(["pkg-config", "--exists", "gtk+-3.0"]).returncode == 0


def in_terminal(path):
    """An application: what arrives is added to a file, and what comes out of a pipe goes to the terminal. "end" ends it."""
    tty.setraw(0)
    with open(path, "ab", buffering=0) as f:
        say, got = os.open(path + ".say", os.O_RDWR), b""  # whoever says something waits for this: the file is there then
        while got != b"end":
            for fd in select.select([0, say], [], [])[0]:
                got = os.read(fd, 4096)
                f.write(got) if fd == 0 else os.write(1, got)


def drawings(panel):
    """How often the shell has drawn it since it is there"""
    found = re.search(r"^panel id=%s .* commits=(\d+)" % panel, ctl("list"), re.M)
    return int(found[1]) if found else 0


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
        # Fields that are easy to hit: a line, and several further down. What was in the line is in the address of the next page.
        # And a link that leads nowhere. The same page in a frame of another one as well.
        cls.file("page.html", """<html><head><meta charset="utf-8"></head><body style="margin:0"><form action="sent.html">
                 <input type="text" name="q" style="width:900px; font-size:48px"></form><div style="height:200px">a text
                 <a href="#x" style="position:absolute; left:700px; top:150px; font-size:40px">a link</a></div>
                 <textarea rows="4" cols="20" style="font-size:36px"></textarea><div style="height:3000px">the end</div></body></html>""")
        cls.file("sent.html", "<html><body>It has arrived.</body></html>")
        cls.file("frame.html", '<body style="margin:0"><iframe src="page.html" width="1200" height="560" frameborder="0"></iframe></body>')
        for page in "page", "frame", "later":
            cls.file("applications/%s.desktop" % page, "[Desktop Entry]\nType=Application\nName=Page\nIcon=web-browser\n"
                     "Exec=%s file://%s/%s.html\n" % (BROWSER, cls.dir, page))
        os.makedirs(os.path.join(cls.dir, "dev/input"))
        cls.pinyin = os.path.join(cls.dir, "pinyin")
        os.mkdir(cls.pinyin)
        os.environ.update(PSL_SHELL_PINYIN=pinyin, FAKEPINYIN=cls.pinyin, PSL_SHELL_SYSROOT=cls.dir,
                          XDG_DATA_DIRS=cls.dir + ":/usr/local/share:/usr/share")
        super().setUpClass()

    def tearDown(self):
        super().tearDown()
        for app, file in ("writer", self.written), ("dialog", self.log):
            if window(app):
                self.say("end", file)
                until(lambda: not window(app), "the end of the " + app)
        if seen("keyboard"):  # it may be about to go with its field: "keyboard" alone would bring it back then
            ctl("shell", "close keyboard")
            until(lambda: not seen("keyboard"), "the end of the keyboard")
        ctl("shell", "typing en")

    # what the user does

    def tap(self, *keys):
        """On the screen. It has been done when this is over: the window that is called next would get the letter otherwise."""
        for key in keys:
            until(lambda: "key:" + key in self.regions(), key)
            n = len(self.events())
            self.click("keyboard", "key:" + key)
            until(lambda: any((e["type"], e["object"]) == ("click", "keyboard") for e in self.events(n)), "the pinch on " + key)

    def hit(self, *keys, pause=0.06):
        """On the real keyboard"""
        for key in keys:
            self.keyboard.press(*key.split("+"))
            time.sleep(pause)

    def plug(self, field=True):
        """field: there is one in the window, and one sees that the shell has noticed the keyboard: its own one goes (9.8)"""
        if field:
            until(lambda: seen("keyboard"), "the keyboard on the screen")
        self.file("sys/class/input/event0/device/id/bustype", "0003\n")
        self.file("sys/class/input/event0/device/capabilities/key", LETTERS + "\n")
        self.file("dev/input/event0", "")
        self.addCleanup(self.unplug)
        if field:
            until(lambda: not seen("keyboard"), "the keyboard on the screen to go")
        else:
            time.sleep(0.5)

    def language(self, which):
        """While there is no keyboard on the screen the shell says with a message that it has done it. sway has heard of it, too."""
        before = drawings("toast")

        def said():
            ctl("shell", "typing " + which)  # once more: the message may have gone in between, and the next one is a first one, too
            time.sleep(0.05)
            return drawings("toast") not in (0, before)
        until(said, "the message")
        subprocess.run(["swaymsg", "-t", "get_version"], stdout=subprocess.DEVNULL, check=True)

    def pinyin_begins(self):
        """What the real keyboard types is pinyin from now on: psl-pinyin has heard of a letter. For that the shell must have noticed
        the keyboard, the language and the field, and sway that the shell wants the keys. Nothing is left of the letter."""
        begin = len(self.asked())

        def heard():
            self.hit("n", "backspace")
            time.sleep(0.1)
            return "key n" in self.asked()[begin:]
        until(heard, "the keys to go through the shell")
        if self.win.startswith("writer"):  # what the terminal has got until then
            self.hit("enter")
            until(lambda: self.arrived().endswith("\r"), "the last of it")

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
        self.show("\033[H" + say)

    def show(self, text):
        """In the terminal. Returns its answer, when it has done all of it. What it gets after that is still to be read."""
        self.say(text + "\033[5n")
        got = [""]
        until(lambda: got.append(got[-1] + self.arrived()) or "\033[0n" in got[-1], "the terminal")
        answer, _, rest = got[-1].partition("\033[0n")
        type(self).read -= len(rest.encode())
        return answer

    # what comes of it

    def regions(self):
        return [r[0] for r in (seen("keyboard") or {"regions": []})["regions"]]

    def say(self, text, file=None):
        with open((file or self.written) + ".say", "w") as f:
            f.write(text)

    def asked(self):
        """What psl-pinyin has been asked"""
        try:
            with open(self.pinyin + "/log") as f:
                return f.read().split("\n")[:-1]
        except FileNotFoundError:
            return []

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
        until(lambda: "toast" not in nodes(), "the end of the message")
        return self.still()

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

    def put_away(self):
        self.click("keyboard", "hide")
        until(lambda: not seen("keyboard"), "the keyboard to go")
        time.sleep(0.4)  # and a click after this one is no double click

    def pinch(self, x, y, comes, what="keyboard"):
        """In the window, in its own pixels. Does that bring the keyboard?"""
        start = len(self.events())
        self.click_at(x, y)
        if comes:
            until(lambda: seen(what), "what a click at %d %d brings" % (x, y), 3)
        else:
            time.sleep(1.2)
            self.assertFalse(seen(what), (x, y))
            self.assertFalse([e for e in self.events(start) if e["type"] == "shown" and e["object"] == what and e["on"]],
                             "it has come and gone again, at %d %d" % (x, y))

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
        until(lambda: self.change(clean), "the pinyin at the cursor")
        self.arrives("")
        self.tap("word-1")
        self.arrives("\u62df\u597d")
        until(lambda: not self.change(clean), "its end")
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
        until(lambda: not self.change(clean), "the window as it was")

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

    def test_12_every_pinch_brings_it_back(self):
        """It has been put away, and the user looks into the text and pinches. A terminal says nothing about that (9.8)."""
        self.terminal()
        until(lambda: seen("keyboard"), "the keyboard")
        for x, y in (60, 60), (400, 300), (60, 60), (60, 60):
            self.put_away()
            self.pinch(x, y, True)
        self.tap(*"ls", "enter")
        self.arrives("ls\r")

    @unittest.skipUnless(GTK, "there is no C compiler, or no GTK 3 with its headers")
    def test_13_the_field_and_what_is_beside_it(self):
        """GTK says something about a click into its field only when the cursor stays where it is. When it does not the shell asks
        for the place of the cursor, and nobody notices anything of that."""
        open(self.log, "w").close()
        self.open("dialog")
        until(lambda: seen("keyboard"), "the keyboard")
        end, y, empty = seen(self.win)["w"] - 40, 20, (seen(self.win)["w"] / 2, seen(self.win)["h"] * 0.7)
        self.put_away()
        self.pinch(*empty, False)  # there is no text yet
        self.pinch(end, y, True)
        ctl("shell", "type some text that is long enough")
        self.shows("window some text that is long enough|")
        said = self.lines()
        for x in end, end, 160, 160, 12, 60, end, 12, 12:  # behind the text, in it, in front of it
            self.put_away()
            self.pinch(*empty, False)
            self.pinch(*empty, False)
            self.pinch(x, y, True)
        self.assertEqual(self.lines(), said)
        self.tap("a")
        self.shows("window asome text that is long enough|")
        # A panel has sent it away. It does not come back when that closes, but with the next pinch.
        ctl("shell", "open control")
        until(lambda: seen("control") and not seen("keyboard"), "the panel in its place")
        ctl("shell", "close control")
        until(lambda: not seen("control"), "the end of the panel")
        self.pinch(*empty, False)
        self.pinch(end, y, True)
        self.tap("b")
        self.shows("window asome text that is long enoughb|")

    def test_20_a_real_keyboard(self):
        self.terminal()
        self.plug()
        self.hit(*"ls", "enter")
        self.arrives("ls\r")
        self.hit("super+space")  # sway knows this one
        until(lambda: seen("toast"), "the message")
        clean = self.calm()
        self.hit(*"nihao")
        until(lambda: self.change(clean), "the pinyin at the cursor")
        self.arrives("")
        self.hit("space")
        self.arrives("\u4f60\u597d")
        until(lambda: not self.change(clean), "its end")
        keys = [*"zhongwen", "comma", *"ma", "space", "space", *"shi", "equal", "2", *"ni", *["backspace"] * 3, "dot", "enter", *"hao", "enter"]
        self.hit(*keys)
        self.arrives("\u4e2d\u6587\uff0c\u5417 " + WORDS["shi"][8] + "\x7f\u3002\rhao")
        self.hit(*"ma", "super+space")
        self.arrives("ma")
        self.hit("a", "comma")
        self.arrives("a,")

    def test_21_the_small_bar(self):
        """It is at the cursor and in the window, wherever the cursor is, and its words can be clicked."""
        self.terminal()
        self.plug()
        ctl("shell", "typing zh")
        self.pinyin_begins()
        high, wide, rows, columns = map(int, re.fullmatch(r"\033\[6;(\d+);(\d+)t\033\[8;(\d+);(\d+)t", self.show("\033[16t\033[18t")).groups())
        size = seen(self.win)
        for row, column in (1, 1), (5, columns // 2), (1, columns), (rows, columns), (rows, 1):
            self.show("\033[2J\033[%d;%dH" % (row, column))
            clean = self.calm()
            self.hit(*"shi")
            line = (row - 1) * high - 3, row * high + 6  # the pinyin and what is between it and the bar
            left, top, right, bottom = until(lambda: self.change(clean, line), "the bar")
            if SHOTS:
                ctl("dump", "view", "%s/bar-%d-%d.ppm" % (SHOTS, row, column))
            above = row == rows
            self.assertLess(abs(bottom - (row - 1) * high if above else top - row * high), 12, (row, column))
            self.assertLess(abs(bottom - top - 50), 12)
            self.assertTrue(0 <= left < right <= size["w"], (left, right))
            self.assertLess(left, (column + 3) * wide)
            self.assertGreater(right, (column - 3) * wide)
            self.assertLess(abs(right - left - 456), 12)  # seven words and an arrow
            y = (bottom - 25 if above else top + 25)
            if column == 1:
                self.click_at(left + 424, y)  # further ones
                self.hit("3")
                self.arrives(WORDS["shi"][9])
            else:
                self.click_at(left + 88, y)
                self.arrives(WORDS["shi"][1])

    def test_22_every_key_once(self):
        """What the terminal hears of the real keys, also when they begin or end to come to the shell while one is held"""
        self.terminal("\033[>11u")
        self.plug()

        def told(n):
            """What has arrived: so many, and what a key that is held repeats"""
            text, got, end = "", [], time.monotonic() + 5
            names = {"57441u": "shift", "57442u": "ctrl", "1D": "left"}
            while True:
                enough = len([k for k in got if k[-1] != "*"]) >= n or time.monotonic() > end
                time.sleep(0.15 if enough else 0.03)
                text += self.arrived()
                got = [text or names.get(code + end, chr(int(code))) + "+*-"[int(what or 1) - 1] for code, what, end, text in
                       re.findall(r"\033\[(\d+)(?:;\d+(?::(\d))?)?([A-Du])|([^\033]+)", text)]
                if enough:
                    return got

        self.hit("a", "shift+b", "ctrl+c")
        same = ["a+", "a-", "shift+", "b+", "b-", "shift-", "ctrl+", "c+", "c-", "ctrl-"]
        self.assertEqual(told(10), same)
        self.language("zh")
        self.hit("ctrl+c", "left", "shift+b", *"ni", "space", "left")
        self.assertEqual(told(13), [*same[6:], "left+", "left-", *same[2:6], "\u4f60", "left+", "left-"])
        self.keyboard.down("left")
        time.sleep(1)
        self.keyboard.up("left")
        held = told(2)
        self.assertGreater(len(held), 6)
        self.assertEqual(held, ["left+", *["left*"] * (len(held) - 2), "left-"])
        for key in "a", "left", "shift", "ctrl":
            self.language("en")
            self.keyboard.down(key)
            time.sleep(0.2)
            self.language("zh")
            self.keyboard.up(key)
            self.hit(*"ni", "space")
            self.assertEqual([k for k in told(3) if k[-1] != "*"], [key + "+", key + "-", "\u4f60"])
            if key == "a":
                continue  # it is pinyin now
            self.keyboard.down(key)
            time.sleep(0.2)
            self.language("en")
            self.keyboard.up(key)
            self.hit("a")
            self.assertEqual([k for k in told(4) if k[-1] != "*"], [key + "+", key + "-", "a+", "a-"])

    def test_23_fast(self):
        """Faster than anybody types"""
        self.terminal()
        self.plug()
        ctl("shell", "typing zh")
        self.pinyin_begins()
        rnd = random.Random(1)
        for pause in 0.05, 0.02, 0:
            keys = []
            for _ in range(40):
                keys += [*rnd.choice(("ni", "hao", "ma", "nihao", "zhongwen", "nimen")), rnd.choice(("space", "space", "1", "2", "comma", "enter"))]
            self.hit(*keys, pause=pause)
            time.sleep(0.5)
            self.arrives(self.expected(keys))

    def test_24_two_hands(self):
        """What they do is still the wheel with Ctrl (5.6). The keys go another way than the wheel, through the shell: in the view, where
        the first step comes at once, that one may arrive before Ctrl."""
        self.terminal("\033[?1000h\033[?1006h")
        self.plug()
        ctl("shell", "typing zh")
        self.pinyin_begins()
        for step, button, n in (1, "80", 8), (-1, "81", 3):  # 64 and 65 with Ctrl; the hands can come less far together than apart
            text = [""]

            def turn(pause):
                """One step. Returns what arrives of it"""
                begin = len(text[0])
                self.mouse.wheel(step)

                def got():
                    text[0] += self.arrived()
                    return re.findall(r"\033\[<(\d+);\d+;\d+M", text[0][begin:])
                until(got, "a step of the wheel")
                time.sleep(pause)
                return got()
            self.point(self.win)
            self.mouse.button(LEFT, True)
            time.sleep(0.1)
            until(lambda: set(turn(0.3)) == {button}, "Ctrl", 1)
            self.assertEqual([set(turn(0.05)) for _ in range(n)], [{button}] * n)
            self.mouse.button(LEFT, False)
            time.sleep(0.5)  # the wheel has to rest before the button, or no other hand comes
        self.hit(*"ni", "space", "enter")  # Ctrl does not stay
        self.arrives("\u4f60\r")

    def test_25_a_key_of_sway(self):
        """Shift and Print is a picture, and no Shift alone."""
        self.terminal()
        self.plug()
        ctl("shell", "typing zh")
        self.pinyin_begins()
        for order in ("print", "shift"), ("shift", "print"):
            self.hit(*"ni")
            self.keyboard.down("shift", "print")
            time.sleep(0.05)
            self.keyboard.up(*order)
            time.sleep(0.3)
            self.hit(*"hao", "space")
            self.arrives("\u4f60\u597d")

    @unittest.skipUnless(GTK, "there is no C compiler, or no GTK 3 with its headers")
    def test_26_the_small_button(self):
        """There is a real keyboard. A pinch into the empty field brings a button that calls the one on the screen, below the place
        that was pinched (9.8)."""
        self.plug(field=False)
        open(self.log, "w").close()
        self.open("dialog")
        time.sleep(0.5)
        size = seen(self.win)
        self.pinch(size["w"] / 2, size["h"] * 0.7, False, "keyboard-call")
        self.pinch(300, 20, True, "keyboard-call")
        self.assertFalse(seen("keyboard"))
        if SHOTS:
            time.sleep(0.5)
            ctl("dump", "view", SHOTS + "/call.ppm")
        (cx, cy, w, h), (x, y, _, _) = where(self.win), where("keyboard-call")
        self.assertLess(abs(x - cx - (300 / size["w"] - 0.5) * w), 12)
        self.assertLess(abs(y - cy - ((20 + 12 + 32) / size["h"] - 0.5) * h), 12)
        self.click("keyboard-call", "call")
        until(lambda: seen("keyboard") and not seen("keyboard-call"), "the keyboard")
        self.tap("a")
        self.shows("window a|")
        self.put_away()
        self.pinch(300, 20, False, "keyboard-call")  # there is text
        self.hit("backspace")
        self.shows("window |")
        self.pinch(300, 20, True, "keyboard-call")
        self.hit("b")
        self.shows("window b|")
        until(lambda: not seen("keyboard-call"), "it to go with the first key", 2)

    @unittest.skipUnless(shutil.which("thunar"), "there is no Thunar")
    def test_30_a_name(self):
        """GTK: a new folder gets the name. sway goes on when the dialog has closed, although words have just stood there."""
        def asks():
            self.hit("ctrl+shift+n")
            until(lambda: any(c.floats for c in cons()), "the dialog")

        def folder(name):
            until(lambda: name in os.listdir(self.rig.path("home")), "the folder " + name)
            until(lambda: not any(c.floats for c in cons()), "the end of the dialog")

        self.open("thunar")
        asks()
        until(lambda: seen("keyboard"), "the keyboard")
        self.tap("language", *"nihao", "word-0", *"ma", "word-1", "enter")
        folder("\u4f60\u597d\u5988")
        self.plug(field=False)
        asks()
        self.pinyin_begins()
        self.hit(*"zhongwen", "space", *"ni", "2", "comma", "enter")
        folder("\u4e2d\u6587\u5462\uff0c")
        asks()
        self.pinyin_begins()
        self.hit(*"wen", "space", "shift", "dot", "a", "enter")
        folder("\u6587.a")
        for app in "writer", "thunar", "writer":
            self.open(app)
            time.sleep(0.2)
        self.show("")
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
        self.pinyin_begins()
        size, shell = seen(self.win), self.rig.running["shell"]
        words = "dialog |ni" + "".join("  %d%s" % w for w in enumerate(WORDS["ni"][:7], 1))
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
        self.plug(field=False)
        ctl("shell", "typing zh")
        words = "window |ni" + "".join("  %d%s" % w for w in enumerate(WORDS["ni"][:7], 1))
        for _ in range(3):
            open(self.log, "w").close()
            self.open("dialog")
            self.pinyin_begins()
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
        self.language(language)  # in the terminal it would count only there

    def name(self, id):
        """The one that somebody has given to it"""
        with open(self.rig.path("home/.config/psl-desktop/spaces.conf")) as f:
            return next((line.split("=", 1)[1][:-1] for line in f if line.startswith("%d.name=" % id)), None)

    def loaded(self, address):
        """In the browser. A page has its address as its title, and the name of the browser behind it."""
        until(lambda: any(address + " " in (c.title or "") for c in cons()), "the page " + address, 5)

    def page(self):
        """The page with the fields, as it is at first: the test before may have pulled it, or have left another one there."""
        if window("page"):
            self.open("page")
            ctl("shell", "close-window")
            until(lambda: not window("page"), "the end of the browser")
        self.open("page")
        self.loaded("page.html")
        self.calm()

    def sent(self, want):
        """The page after the form. The cursor has gone, and the keyboard with it."""
        self.loaded("sent.html?q=" + urllib.parse.quote_plus(want))
        until(lambda: not seen("keyboard"), "the keyboard to go")

    @unittest.skipUnless(shutil.which("netsurf-gtk3") and os.path.exists(BROWSER), "there is no browser")
    def test_35_a_page(self):
        """NetSurf does not say that the cursor is in a field of a page: our library in it does (10.3)."""
        line, several, beside, bar, link, address = (300, 80), (100, 400), (900, 250), (1274, 70), (740, 216), (600, 20)

        self.open("page")
        until(lambda: self.change(self.calm()) is None, "the page")
        self.assertFalse(seen("keyboard"))
        self.pinch(*line, True)
        self.tap("a", "space", "b")
        for x, y in line, (700, 80), several, line:  # also right after it has been put away, in the same field and in another one
            self.put_away()
            self.pinch(x, y, True)
        for x, y in bar, link, beside:  # it does not come for a moment either
            self.put_away()
            self.pinch(x, y, False)
            self.pinch(*line, True)
        self.pinch(*beside, False)
        self.pinch(*line, True)
        for _ in range(2):  # the second time the cursor stands there already
            self.put_away()
            self.pinch(*address, True)
            self.pinch(*line, True)
        self.tap("enter")
        self.sent("a b")
        for real in False, True:
            with self.subTest(real=real):
                self.keyboard.press("alt", "left")
                self.loaded("page.html")
                self.still()
                self.pinch(*line, True)
                self.go(20, 20)
                ctl("shell", "typing zh")
                if real:
                    self.plug()
                    self.pinyin_begins()
                clean, hit = self.calm(), self.hit if real else self.tap

                def drawn():
                    """The pinyin at the cursor; with a real keyboard a row of words below it, else nothing else"""
                    new = self.change(clean)
                    return new and 40 < new[1] and (400 < new[2] < 760 and 140 < new[3] < 180 if real else new[2] < 400 and new[3] < 120)
                hit(*"nihao")
                until(drawn, "the pinyin")
                self.still()
                self.shot("-real" if real else "-screen")
                self.assertTrue(drawn(), self.change(clean))
                hit("2" if real else "word-1")
                hit(*"ni")
                self.click_at(*several)  # what is not a word yet does not go along into another field
                self.click_at(*line)
                hit(*"ma", "space", "enter")
                self.sent("\u62df\u597d\u5417")
                ctl("shell", "typing en")

    @unittest.skipUnless(shutil.which("netsurf-gtk3") and os.path.exists(BROWSER), "there is no browser")
    def test_36_a_page_is_pulled(self):
        """With the cursor in a field of it. The pinyin stands where the word goes then, with the row of words below it, and the
        cursor behind the word. NetSurf does not know that it has been pulled."""
        self.page()
        self.pinch(100, 400, True)
        ctl("shell", "typing zh")
        for real in False, True:
            with self.subTest(real=real):
                if real:
                    self.plug()
                    self.pinyin_begins()
                hit, before, (x, y, w, h) = self.hit if real else self.tap, self.calm(), where(self.win)
                self.drag(x + 0.3 * w, y + 0.3 * h, x + 0.3 * w, y + 0.18 * h)
                self.go(20, 20)
                clean = self.calm()
                self.assertGreater(self.change(before)[3], 300, "the page goes with the hand")
                hit(*"ni")
                until(lambda: self.change(clean), "the pinyin")
                time.sleep(0.3)  # and the row of words
                self.shot("-real" if real else "-screen")
                pinyin = self.change(clean)

                def alone():
                    new = self.change(clean)
                    return new and new[3] < pinyin[1] + 80 and new
                hit("space")
                time.sleep(0.3)
                word = until(alone, "the word without a row below it")
                self.assertTrue(all(abs(a - b) < 20 for a, b in zip(pinyin[:2], word)), (pinyin, word))
                self.assertLess(pinyin[3], word[1] + (130 if real else 60), (pinyin, word))
                self.assertLess(word[3], word[1] + 60, (pinyin, word))
        ctl("shell", "typing en")

    @unittest.skipUnless(shutil.which("netsurf-gtk3") and os.path.exists(BROWSER), "there is no browser")
    def test_37_a_cursor_that_is_not_shown(self):
        """NetSurf hides the cursor while words are selected, and in a frame until something is typed. The keys still go there."""
        line, beside, address = (300, 80), (900, 250), (600, 20)

        def stays():
            time.sleep(0.6)
            self.assertTrue(seen("keyboard"))
        self.open("frame")
        self.loaded("frame.html")
        self.calm()
        self.pinch(*line, True)
        stays()
        self.pinch(*beside, False)
        self.pinch(*line, True)
        self.put_away()
        self.pinch(*address, True)
        self.pinch(*line, True)
        stays()
        clean = self.calm()
        self.tap("a")
        until(lambda: self.change(clean), "the letter")
        self.page()
        self.pinch(*line, True)
        self.tap("a", "b", "ctrl", "a")
        stays()
        self.put_away()
        self.pinch(*beside, False)
        self.pinch(*line, True)
        self.tap("ctrl", "a")
        stays()
        self.tap("c", "enter")
        self.sent("c")
        self.page()
        self.pinch(*line, True)
        ctl("shell", "typing zh")
        self.plug()
        self.pinyin_begins()
        self.hit(*"ma", "space", "ctrl+a", *"ma", "space", "enter")  # with the first letter, too
        self.sent("\u5417")
        self.page()
        self.click_at(*line)
        self.hit(*"ma", "space", "ctrl+a", *"ni")
        self.click_at(*address)  # what is not a word yet does not go along
        self.hit(*"ma", "space", "ctrl+a", "ctrl+c")
        self.click_at(*line)
        self.hit("ctrl+a", "ctrl+v", "enter")
        self.sent("\u5417")
        ctl("shell", "typing en")

    @unittest.skipUnless(shutil.which("netsurf-gtk3") and os.path.exists(BROWSER), "there is no browser")
    def test_38_another_window_and_back(self):
        """NetSurf hides the cursor also when its window has lost the focus and has it again, after a menu, too."""
        line, beside, menu, address = (300, 80), (900, 250), (1268, 20), (600, 20)

        def another():
            self.open("writer")
            self.open("page")
        self.page()
        self.pinch(*line, True)
        self.tap("a")
        another()
        until(lambda: seen("keyboard"), "the keyboard")
        self.tap("b")
        another()
        until(lambda: seen("keyboard"), "the keyboard")
        self.pinch(*beside, False)
        another()
        time.sleep(1)
        self.assertFalse(seen("keyboard"), "the cursor had left the field before")
        self.pinch(*line, True)
        self.pinch(*address, True)
        another()
        until(lambda: seen("keyboard"), "the keyboard")
        self.put_away()
        self.pinch(*beside, False)  # the mark of the address goes then, and nobody takes that for a pinch into it
        self.pinch(*line, True)
        self.click_at(*menu)
        self.keyboard.press("esc")
        self.calm()
        self.assertTrue(seen("keyboard"))
        self.tap("c", "enter")
        self.sent("abc")
        self.page()
        self.pinch(*line, True)
        ctl("shell", "typing zh")
        self.plug()
        self.pinyin_begins()
        another()
        time.sleep(0.3)  # its application says a moment after it has the focus that it has a field. Nobody types so soon
        self.hit(*"ma", "space", "enter")  # with the first letter, too
        self.sent("\u5417")
        ctl("shell", "typing en")

    @unittest.skipUnless(shutil.which("netsurf-gtk3") and os.path.exists(BROWSER), "there is no browser")
    def test_39_the_known_addresses(self):
        """They come up below the address that one types on the screen. GTK shows them only when it knows the device that the letters
        come from, and those of an input method come from none. A pinch on one of them goes there, one beside them only closes them."""
        line, address, first, beside = (300, 80), (600, 20), (300, 53), (900, 250)
        self.page()
        self.pinch(*line, True)
        self.tap("a", "enter")
        self.sent("a")
        clean = self.calm()

        def below():
            """The window has changed there, behind the line with the address"""
            return self.change(clean, (0, 40))
        for again in False, True:  # then there are known ones for what is in the line already
            self.pinch(*address, True)
            time.sleep(0.5)
            self.assertIsNone(below(), "the address is only marked")
            ctl("shell", "type localhost%s/" % self.dir)  # NetSurf has the files of this computer there
            self.tap(*"pag")
            until(below, "the known addresses")
            if not again:
                self.shot("-list")
                self.click_at(*beside)
                until(lambda: not below(), "their end")
                self.pinch(*beside, False)
        self.calm()
        self.click_at(*first)
        self.loaded("page.html")

    @unittest.skipUnless(GTK, "there is no C compiler, or no GTK 3 with its headers")
    def test_40_the_bar_of_another_window(self):
        """That window gets the focus, and its application puts the cursor into its field again. The user only wants to move it, or to make
        it larger: no keyboard comes, not even for a moment (9.8)."""
        self.open("dialog")
        other = self.win
        x, y, _, _ = where("bar:" + other, "move")
        self.drag(x, y, x + 300, y)
        for hold in ("bar:" + other, "move"), (other, "@3"):
            self.open("writer")
            until(lambda: seen("keyboard"), "the keyboard for the terminal")
            self.put_away()
            start = len(self.events())
            x, y, _, _ = where(*hold)
            self.drag(x, y, x + 30, y - 40)
            until(lambda: seen(other)["focus"], "the focus")
            time.sleep(1.2)
            self.assertFalse([e for e in self.events(start) if e["type"] == "shown" and e["object"] == "keyboard" and e["on"]], hold)

    def test_41_the_cross(self):
        """A terminal in which the keyboard has been put away is closed: the keyboard does not come up once more."""
        def front():
            return next((id for id, n in nodes().items() if n["kind"] == "window" and n["focus"]), None)
        while front():  # it would get the focus then, and the keyboard for the field in it
            one = front()
            ctl("shell", "minimise")
            until(lambda: front() != one, "the end of " + one)
        self.open("writer")
        until(lambda: seen("keyboard"), "the keyboard for the terminal")
        self.put_away()
        start = len(self.events())
        self.click("bar:" + self.win, "close")
        until(lambda: not window("writer"), "the end of the terminal")
        time.sleep(0.3)
        self.assertFalse([e for e in self.events(start) if e["type"] == "shown" and e["object"] == "keyboard"])

    @unittest.skipUnless(shutil.which("netsurf-gtk3") and os.path.exists(BROWSER), "there is no browser")
    def test_42_another_page(self):
        """The cursor is in a field of the page, but NetSurf does not show it: all the words are selected, or another window has the
        focus. When another page comes then, NetSurf does not say that the cursor has gone with the field."""
        line = (300, 80)

        def shows(name):
            return any(name + " " in (c.title or "") for c in cons())

        def close():
            self.open("later")
            ctl("shell", "close-window")
            until(lambda: not window("later"), "the end of the browser")
        self.page()
        self.pinch(*line, True)
        self.tap("a", "ctrl", "a", "enter")
        self.sent("a")
        with open(os.path.join(self.dir, "page.html")) as f:
            page = f.read()
        for seconds in 8, 40:  # until it goes to another one by itself. The second time is for a machine that is too slow for the first
            self.file("later.html", page.replace("<head>", '<head><meta http-equiv="refresh" content="%d; url=sent.html">' % seconds))
            self.open("later")
            self.loaded("later.html")
            self.calm()
            self.pinch(*line, True)
            self.open("writer")
            if shows("later.html"):
                break
            close()
        until(lambda: shows("sent.html"), "the other page", seconds + 5)
        self.put_away()
        start = len(self.events())
        self.open("later")
        time.sleep(1)
        self.assertFalse([e for e in self.events(start) if e["type"] == "shown" and e["object"] == "keyboard" and e["on"]])
        close()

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
