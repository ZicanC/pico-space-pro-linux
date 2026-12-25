# SPDX-License-Identifier: BSL-1.0
"""The browser, the files and the terminal (NetSurf, Thunar, foot) on the real desktop of test_view.py: what the browser begins
with and where it puts what is downloaded, that dialogs fit into their windows, that the first letters of the terminal can be
read (docs/05-shell.md 10.3), and that what is scrolled stays under the hand (4.5). And the keys of a real keyboard for the
shell, with a real sway (10.4). Four or five minutes.

    python3 -B test_programs.py [-v] [name of a test]
"""
import collections, json, os, random, re, shutil, subprocess, time, unittest

from test_view import APP, LEFT, RIGHT, SHELL, Session, ctl, nodes, seen, told, until, where

BROWSER = "/usr/lib/psl-desktop/psl-browser"
CHINESE = {"LANG": "zh_CN.UTF-8", "LANGUAGE": "zh_CN"}
MARGIN = 16  # dp around a dialog
Con = collections.namedtuple("Con", "id desk title floats x y w h pid")  # a window of sway; x, y: in its display


def cons():
    found = []

    def look(n, desk, display):
        display = n["rect"] if n["type"] == "output" else display
        desk = n["name"] if n["type"] == "workspace" else desk
        if n.get("pid") and n.get("app_id") != "openxr":
            r = n["rect"]
            found.append(Con(n["id"], desk[len("desk-"):], n["name"], n["type"] == "floating_con", r["x"] - display["x"], r["y"] - display["y"],
                             r["width"], r["height"], n["pid"]))
        for k in n["nodes"] + n["floating_nodes"]:
            look(k, desk, display)
    look(json.loads(subprocess.run(["swaymsg", "-r", "-t", "get_tree"], stdout=subprocess.PIPE, text=True).stdout), None, None)
    return found


class Programs(Session):
    part = 0.25, 0.75  # of the width of a window: where follows() looks

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rnd = random.Random(4)
        word = lambda: "".join(rnd.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rnd.randint(4, 11)))
        line = lambda: "<div style='height:40px; width:5000px; font-size:24px'>%s</div>" % " ".join(word() for _ in range(200))
        cls.rig.write("long.html", "<html><body>%s</body></html>" % "".join(line() for _ in range(150)))
        cls.rig.write("page.html", "<html><body style='margin:0'><a href='thing.bin' style='display:block; height:200px; font-size:40px'>"
                      "a file</a></body></html>")
        cls.rig.write("frames.html", "<html><body>nothing</body></html>")
        cls.rig.write("thing.bin", "\0\1\2\3" * 5000)
        os.mkdir(cls.rig.path("many"))
        for _ in range(400):
            cls.rig.write("many/%s %s" % (word(), word()), "")

    def tearDown(self):
        super().tearDown()
        self.close_all()

    def close_all(self):
        def gone():
            for c in cons():
                subprocess.run(["swaymsg", "[con_id=%d] kill" % c.id], stdout=subprocess.DEVNULL)
            time.sleep(0.3)
            now = nodes()
            return not cons() and not [id for id in now if "bar:" + id in now]
        until(gone, "all windows to close", 30)
        self.reaped()

    def open(self, id, size, command, env={}):
        done = subprocess.run(["psl-desktopctl", "open", id, "%dx%d" % size, "--", command], env=dict(os.environ, **env), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout)
        until(lambda: seen("bar:" + id), "the window " + id)
        time.sleep(1.5)  # it shows something, but not all of it yet

    def at(self, id, x, y):
        """Where a point of a window is on the screen; x, y: 0 to 1"""
        cx, cy, w, h = where(id)
        return cx + (x - 0.5) * w, cy + (y - 0.5) * h

    def dialog(self, id):
        """The one in front of this window, when it has come to rest"""
        got = [None]

        def rests():
            time.sleep(0.2)
            got.append(next((c for c in cons() if c.floats and c.desk == id), None))
            return got[-1] and got[-1] == got[-2]
        until(rests, "a dialog")
        return got[-1]

    def assertFits(self, d, id):
        w, h = seen(id)["w"], seen(id)["h"]
        self.assertGreaterEqual(min(d.x, d.y, w - d.x - d.w, h - d.y - d.h), MARGIN, "%s in %gx%g" % (d, w, h))
        self.assertLessEqual(max(abs(2 * d.x + d.w - w), abs(2 * d.y + d.h - h)), 2, "%s in the middle of %gx%g" % (d, w, h))

    def inside(self, id):
        """What an application shows in its window: width, height, three bytes for every point"""
        path = self.rig.path("window.ppm")
        self.assertTrue(ctl("dump", id, path).startswith("OK"))
        with open(path, "rb") as f:
            self.assertEqual(f.readline(), b"P6\n")
            w, h = map(int, f.readline().split())
            f.readline()
            return w, h, f.read()

    def lines(self, id, across):
        """This part (0 to 1) of all lines of the picture of a window, or the middle of all columns; None: there is nothing in it"""
        w, h, p = self.inside(id)
        if across:
            got = [b"".join(p[3 * (y * w + x):3 * (y * w + x) + 3] for y in range(h * 3 // 10, h * 8 // 10, 4)) for x in range(w)]
        else:
            a, b = (int(part * w) for part in self.part)
            got = [p[3 * (y * w + a):3 * (y * w + b)] for y in range(h)]
        return [line if len(set(line)) > 3 else None for line in got]

    def rests(self, id, across):
        """What is in the window when nothing changes there any more"""
        got = [None]
        until(lambda: time.sleep(0.4) or got.append(self.lines(id, across)) or got[-1] == got[-2], "the window %s to come to rest" % id, 30)
        return got[-1]

    def follows(self, id, dx, dy):
        """The hand goes about so many dp. Returns how far what is in the window goes for each of them."""
        before, n, start = self.rests(id, dx), seen(id), len(self.events())
        self.pull(*self.at(id, 0.55 - dx / 2 / n["w"], 0.6 - dy / 2 / n["h"]), *self.at(id, 0.55 + dx / 2 / n["w"], 0.6 + dy / 2 / n["h"]))
        time.sleep(0.5)  # it is at rest: nothing goes on by itself afterwards
        self.mouse.button(LEFT, False)
        after, size = self.rests(id, dx), len(before)
        # Rows of icons look all alike, and bars stay where they are: what was there once and is no longer there tells how far it went.
        there = collections.Counter(before)
        gone = [i for i in range(size) if before[i] and there[before[i]] == 1 and before[i] != after[i]]
        same = lambda k: sum(1 for i in gone if 0 <= i + k < size and before[i] == after[i + k])
        went = max(range(40 - size, size - 40), key=same)
        self.assertGreater(same(went), 10, "the same lines at another place")
        hand = -sum(self.scrolled(start))  # what the application is told is against the hand
        self.assertGreater(hand * (dx + dy), 0)
        return went / hand

    def test_10_the_browser_begins(self):
        """From its icon: a page of this device, in a size of its own. The folder for downloads is there, and others can find it."""
        ctl("shell", "launch netsurf")
        n = until(lambda: seen("netsurf"), "the browser", 40)
        self.assertEqual((n["w"], n["h"]), (1440, 896))
        until(lambda: [c.title for c in cons()] == ["起始页 Start page - NetSurf"], "the page")
        with open(self.rig.path("home/.config/user-dirs.dirs")) as f:
            self.assertEqual(f.read(), 'XDG_DOWNLOAD_DIR="$HOME/Downloads"\n')
        self.assertTrue(os.path.isdir(self.rig.path("home/Downloads")))
        time.sleep(1.5)

    def begins(self, id, x0, x1):
        """How the lines of a menu between these columns of a window begin: of each a picture of the first two characters"""
        w, h, p = self.inside(id)
        row = lambda y, a, b: p[3 * (y * w + a):3 * (y * w + b)]
        ink = lambda y, a, b: [x for x in range(a, b) if row(y, x, x + 1) != row(y, a, a + 1)]
        lines, last = [], None
        for y in range(28, 440):
            if sum(row(y, x0, x0 + 1)) > 300 and ink(y, x0, x1):  # white, blue where it is chosen; the page around it is dark
                lines += [] if last == y - 1 else [[]]
                lines[-1].append(y)
                last = y
        for ys in lines:
            left = min(min(ink(y, x0, x1)) for y in ys)
            yield [row(y, left, left + 26) for y in ys if ink(y, left - 1, left + 26)]

    def test_15_the_words_of_its_menus(self):
        """NetSurf calls the menu "Edit" "quit" in Chinese, like the last line of the menu "File", and has "Stop" in English only."""
        def menu(line, left):
            """The menu behind the button at the right of the address, and what comes out of one of its lines, from this column on"""
            for x, y in (1416, 20), (1330, 41 + 31 * line):
                self.go(*self.at("web", x / 1440, y / 896))
                time.sleep(0.3)
                self.press()
                time.sleep(0.8)
            got = list(self.begins("web", 1290, 1400)), list(self.begins("web", left, 1180))
            self.shot("-%s-%d" % (words, line))
            self.keyboard.press("esc")
            self.keyboard.press("esc")
            return got
        said = {}
        for words in "ours", "none":  # with the library for the words, and as NetSurf is by itself
            lib = "" if words == "ours" else "env PSL_DESKTOP_LIB=/nowhere "
            self.open("web", (1440, 896), lib + BROWSER, CHINESE)
            said[words] = menu(0, 1032) + menu(3, 1000)
            self.close_all()
        (top, file, _, go), (top0, file0, _, go0) = said["ours"], said["none"]
        self.assertEqual((len(top), len(file), len(go)), (6, 8, 10))
        self.assertEqual(top0[1], file0[-1], "the wrong word")
        differ = lambda a, b: [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        self.assertEqual([differ(top, top0), differ(file, file0), differ(go, go0)], [[1], [], [2]])

    def test_15_the_words_of_its_windows(self):
        """Those for the history, the bookmarks, the cookies and the text of a page are in English only: GTK asks for each of their words
        without naming a library, and ours answers. And one of them on the desktop."""
        ask = "import ctypes, sys; f = ctypes.CDLL('/usr/lib/psl-desktop/psl-browser-words.so').g_dgettext; f.restype = ctypes.c_char_p; " \
              "print('\\n'.join(f(None, t.encode()).decode() for t in sys.argv[1:]))"
        for name in "globalhistory", "hotlist", "cookies", "viewdata":
            with open("/usr/share/netsurf/%s.ui" % name) as f:
                words = re.findall(r'<property name="(?:label|title)" translatable="yes">([^<]+)<', f.read())
            self.assertGreater(len(words), 3)
            for env, chinese in (CHINESE, True), ({"LANG": "C.UTF-8", "LANGUAGE": "en"}, False):
                said = subprocess.run(["python3", "-c", ask, *words], env=dict(os.environ, **env), stdout=subprocess.PIPE, text=True).stdout.split("\n")[:-1]
                self.assertEqual(len(said), len(words))
                self.assertEqual([w for w, s in zip(words, said) if (w != s) != chinese], [], name)
        self.open("web", (1440, 896), BROWSER, CHINESE)
        self.keyboard.press("ctrl", "shift", "h")
        until(lambda: "全局历史记录" in [c.title for c in cons()], "the window of the history")

    def address(self, page):
        return "file://" + self.rig.path(page)

    def write(self, text):
        signs = {":": ("shift", "semicolon"), "/": ("slash",), ".": ("dot",), "-": ("minus",), "_": ("shift", "minus")}
        for c in text:
            self.keyboard.press(*signs.get(c, ("shift", c.lower()) if c.isupper() else (c,)))

    def pinch(self, x, y, button=LEFT):
        """In the browser, x: 0 to 1, y: in dp. 20 is the line with the address."""
        time.sleep(0.5)  # not the second half of a double one
        self.go(*self.at("web", x, y / 720))
        time.sleep(0.3)
        self.press(button)
        time.sleep(0.5)

    def shows(self, page):
        until(lambda: page in cons()[0].title, "the page %s; there is %s" % (page, cons()[0].title), 15)

    def test_16_another_address(self):
        """The first pinch into the line with the address marks it: what is typed takes its place, and what is pasted from the menu.
        The next pinch puts the cursor where it hits. After Enter, when the cursor is still there, the first one marks again.
        The mark goes when the cursor goes into the page."""
        self.open("web", (1280, 720), "%s %s" % (BROWSER, self.address("page.html")))
        self.pinch(0.5, 360)
        plain = self.rests("web", False)[:40]
        self.pinch(0.2, 20)
        until(lambda: self.lines("web", False)[:40] != plain, "the mark")
        self.pinch(0.5, 360)
        until(lambda: self.rests("web", False)[:40] == plain, "the mark to go")
        self.pinch(0.2, 20)
        self.keyboard.press("ctrl", "c")
        self.write(self.address("long.html"))
        self.keyboard.press("enter")
        self.shows("long.html")
        self.pinch(0.6, 20)
        self.write(self.address("page.html"))
        self.keyboard.press("enter")
        self.shows("page.html")
        self.pinch(0.2, 20)
        self.pinch(0.6, 20)  # behind the address
        for _ in "page.html":
            self.keyboard.press("backspace")
        self.write("frames.html")
        self.keyboard.press("enter")
        self.shows("frames.html")
        self.pinch(0.5, 360)
        below = self.rests("web", False)[50:]
        self.pinch(0.2, 20, RIGHT)
        until(lambda: self.lines("web", False)[50:] != below, "the menu")
        self.rests("web", False)
        self.shot("-menu")
        for key in "down", "down", "down", "enter":  # cut, copy, paste
            self.keyboard.press(key)
            time.sleep(0.2)
        until(lambda: self.rests("web", False)[50:] == below, "the menu to go")
        self.keyboard.press("enter")
        self.shows("page.html")

    def test_17_the_list_below_the_address(self):
        """The addresses that go with what is typed. GTK 3 has the list beside the window when the display of that does not begin at
        the left edge of everything: nobody sees it then, and it takes the keys and the next pinch."""
        self.open("web", (1280, 720), "%s %s" % (BROWSER, self.address("frames.html")))
        self.pinch(0.2, 20)
        self.write(self.address("page.html"))
        self.keyboard.press("enter")
        self.shows("page.html")
        for again in False, True:  # sway has read its configuration again, and has forgotten where the display was
            with self.subTest(again=again):
                if again:
                    subprocess.run(["swaymsg", "reload"], stdout=subprocess.DEVNULL)
                    time.sleep(1)
                below = self.rests("web", False)[50:]
                self.pinch(0.2, 20)
                self.write("localhost" + self.rig.path("fra"))  # a file is on this computer, says NetSurf
                until(lambda: self.lines("web", False)[50:] != below, "the list")
                self.rests("web", False)
                self.shot("-list-again" if again else "-list")
                self.pinch(0.3, 53)
                self.shows("frames.html")
                self.pinch(0.2, 20)  # it is marked again
                self.write(self.address("page.html"))
                self.keyboard.press("enter")
                self.shows("page.html")

    def test_18_closed_with_a_menu_open(self):
        """GTK does not listen to sway while a menu is open: the shell sees to it that this goes first, also in full screen. The
        little window about the page, behind the sign in front of the address, is a menu for sway and not for NetSurf."""
        for name, command, full, x, y, button in ("web", BROWSER, False, 540, 360, RIGHT), ("files", "thunar", False, 540, 360, RIGHT), \
                ("full", BROWSER, True, 540, 360, RIGHT), ("about", BROWSER, False, 155, 20, LEFT):
            self.open(name, (900, 600), command)
            if full:
                subprocess.run(["swaymsg", "[con_id=%d] fullscreen enable" % cons()[0].id], stdout=subprocess.DEVNULL)
            before = self.rests(name, False)
            self.go(*self.at(name, x / 900, y / 600))
            time.sleep(0.3)
            self.press(button)
            until(lambda: self.lines(name, False) != before, "a menu of " + name)
            time.sleep(0.3)
            self.shot("-" + name)
            self.click("bar:" + name, "close")
            until(lambda: not cons(), "the window to close: " + name, 4)
            self.close_all()

    def test_19_an_arrow_key_and_no_line_is_marked(self):
        """In a list of NetSurf: by itself it ends then, with all its pages (10.3)"""
        search, below = 0.042, 0.8  # where they are in the window

        def opens(*keys):
            there = set(nodes())
            self.keyboard.press(*keys)
            id = until(lambda: next((id for id, n in nodes().items() if n["kind"] == "window" and n["visible"] and id not in there), None), "the list")
            time.sleep(1)
            return id

        def pinch(id, y):
            self.go(*self.at(id, 0.3, y))
            time.sleep(0.3)
            self.press()
            time.sleep(0.4)

        def looks(id, *what):
            for keys in what:
                self.keyboard.press(*keys.split("+"))
            time.sleep(0.5)
            return self.inside(id)
        self.open("web", (1280, 720), "%s %s" % (BROWSER, self.address("page.html")))
        id = opens("f9")  # the cookies: there are none
        looks(id, "down", "up", "left", "right", "keypad8")
        pinch(id, search)  # there the keys are for the text
        self.assertEqual(looks(id, "a", "b", "left", "c"), looks(id, "ctrl+a", "a", "c", "b", "left"))
        pinch(id, below)
        looks(id, "left", "down")
        self.click("bar:" + id, "close")
        until(lambda: [c.desk for c in cons()] == ["web"], "the list to close, and nothing else")
        time.sleep(0.5)
        id = opens("ctrl", "shift", "h")  # the history, with this page
        plain = looks(id, "left", "right")
        self.assertNotEqual(looks(id, "down"), plain, "a line is marked")
        pinch(id, search)
        looks(id, "p", "a", "g", "e")
        pinch(id, below)
        looks(id, "down", "up", "down", "down")
        self.assertEqual(len(cons()), 2, "the browser is there")

    def test_20_a_dialog_fits(self):
        self.open("web", (1280, 720), BROWSER)
        self.keyboard.press("ctrl", "o")
        d = self.dialog("web")
        self.assertEqual(d.title, "Open File")
        self.assertFits(d, "web")
        self.drag(*where("web", "@3")[:2], *self.at("web", 0.8, 0.8))
        until(lambda: seen("web")["w"] < 1200, "the window to become smaller")
        time.sleep(0.5)
        self.assertFits(self.dialog("web"), "web")

    def test_30_a_download(self):
        """In Chinese, by somebody who has no such folder yet"""
        shutil.rmtree(self.rig.path("home/Downloads"), ignore_errors=True)
        if os.path.exists(self.rig.path("home/.config/user-dirs.dirs")):
            os.unlink(self.rig.path("home/.config/user-dirs.dirs"))
        self.open("page", (1280, 720), "%s file://%s" % (BROWSER, self.rig.path("page.html")), CHINESE)
        self.go(*self.at("page", 0.05, 0.12))
        time.sleep(0.3)
        self.press()
        self.assertFits(self.dialog("page"), "page")
        self.shot("-question")
        self.keyboard.press("enter")
        until(lambda: "下载" in [c.title for c in cons()], "the list of downloads")
        path = self.rig.path("home/下载/thing.bin")
        until(lambda: os.path.exists(path) and os.path.getsize(path) == 20000, "the file")
        # The list lies in front of the page, and nothing else would take it away. The browser stays.
        d = self.dialog("page")
        self.assertEqual(d.title, "下载")
        self.shot("-list")
        self.go(*self.at("page", (d.x + d.w - 23) / 1280, (d.y + 23) / 720))
        time.sleep(0.3)
        self.press()
        until(lambda: not [c for c in cons() if c.floats], "the list to go")
        self.assertEqual([c.desk for c in cons()], ["page"])

    def test_35_a_page_from_the_files(self):
        """It comes up as if the browser had been opened from its icon. Without that NetSurf starts by itself: with some of its
        words in English, downloads in the home folder, and it asks the network for the picture of a search engine."""
        ctl("shell", "set sizes")  # another test may have pulled a window of the browser
        os.makedirs(self.rig.path("one"), exist_ok=True)
        shutil.copy(self.rig.path("page.html"), self.rig.path("one"))
        self.open("one", (900, 600), "thunar " + self.rig.path("one"), CHINESE)
        self.keyboard.press("down")  # to the only one
        time.sleep(0.3)
        self.keyboard.press("enter")
        n = until(lambda: seen("netsurf"), "a window of the browser", 40)
        self.assertEqual((n["w"], n["h"]), (1440, 896))
        time.sleep(1.5)
        self.keyboard.press("ctrl", "o")
        self.assertEqual(self.dialog("netsurf").title, "打开文件")
        # The same for everything NetSurf says it can show
        with open("/usr/share/applications/netsurf.desktop") as f:
            kinds = next(l for l in f if l.startswith("MimeType="))[9:].strip().strip(";").split(";")
        for kind in kinds:
            said = subprocess.run(["gio", "mime", kind], env=dict(os.environ, LC_ALL="C"), stdout=subprocess.PIPE, text=True).stdout
            self.assertRegex(said.split("\n")[0], "psl-browser", kind)

    def test_36_what_the_browser_starts(self):
        """Another program opens a link that the browser cannot. The library with the words is for the browser alone."""
        got, script, config = (self.rig.path("home/" + n) for n in ("got", "other.sh", ".config"))
        self.rig.write("home/other.sh", "cat /proc/$$/environ /proc/$$/maps > %s.new\nmv %s.new %s\n" % (got, got, got))
        os.makedirs(config, exist_ok=True)
        self.rig.write("home/.local/share/applications/other.desktop", "[Desktop Entry]\nType=Application\nName=Other\n"
                       "Exec=/bin/sh %s %%u\nMimeType=x-scheme-handler/pslx;\n" % script)
        self.rig.write("home/.config/mimeapps.list", "[Default Applications]\nx-scheme-handler/pslx=other.desktop\n")
        self.addCleanup(os.unlink, config + "/mimeapps.list")
        self.rig.write("link.html", "<html><body style='margin:0'><a href='pslx:thing' style='display:block; height:200px; font-size:40px'>"
                       "elsewhere</a></body></html>")
        self.open("page", (1280, 720), "%s file://%s" % (BROWSER, self.rig.path("link.html")))
        with open("/proc/%d/maps" % cons()[0].pid) as f:
            self.assertIn("psl-browser-words", f.read())
        self.go(*self.at("page", 0.05, 0.12))
        time.sleep(0.3)
        self.press()
        until(lambda: os.path.exists(got), "the other program")
        with open(got, errors="replace") as f:
            self.assertNotIn("psl-browser-words", f.read())

    def test_37_a_text_from_the_files(self):
        """The program for it is vim, which needs a terminal. GLib goes by the names of those it knows, and foot is not among them.
        It comes up as from its icon, and what is typed gets there."""
        ctl("shell", "set sizes")
        os.makedirs(self.rig.path("texts"), exist_ok=True)
        self.rig.write("texts/a b.txt", "one\ntwo\n")
        self.open("texts", (900, 600), "thunar " + self.rig.path("texts"), CHINESE)
        self.keyboard.press("down")
        time.sleep(0.3)
        self.keyboard.press("enter")
        n = until(lambda: seen("bar:foot") and seen("foot"), "a terminal", 40)
        self.assertEqual((n["w"], n["h"]), (1280, 720))
        with open("/proc/%d/cmdline" % next(c.pid for c in cons() if c.desk == "foot")) as f:
            line = f.read().split("\0")
        self.assertIn("--override=pad=12x12", line)
        self.assertIn(self.rig.path("texts/a b.txt"), line)
        time.sleep(1.5)
        self.shot("-text")
        for key in "zq":  # leaves it
            self.keyboard.press("shift", key)
        until(lambda: "foot" not in nodes(), "the program to end")

    def test_38_another_name(self):
        """The dialog for it says too late to which window it belongs: sway has to know it by its title, in both languages."""
        os.makedirs(self.rig.path("names"), exist_ok=True)
        self.rig.write("names/one", "")
        for name, words, old, new in ("english", {"LANG": "C.UTF-8", "LANGUAGE": "en"}, "one", "two"), ("chinese", CHINESE, "two", "three"):
            self.open(name, (900, 600), "thunar " + self.rig.path("names"), words)
            self.keyboard.press("down")
            time.sleep(0.3)
            self.keyboard.press("f2")
            d = self.dialog(name)
            self.assertIn(old, d.title)
            self.assertFits(d, name)
            self.assertLess(d.h, 180, "as large as it wants to be")
            self.shot("-" + name)
            for c in new:  # what is there is marked: it goes
                self.keyboard.press(c)
            self.keyboard.press("enter")
            until(lambda: os.listdir(self.rig.path("names")) == [new], "the file to have its new name")
            self.assertEqual([c.desk for c in cons() if not c.floats], [name])
            self.close_all()

    def test_38_there_is_one_already(self):
        """A file copied to where another one has its name. The question and the progress say too late as well where they belong. In windows of
        their own the progress stood in front of the question."""
        for name, words in ("english", {"LANG": "C.UTF-8", "LANGUAGE": "en"}), ("chinese", CHINESE):
            for folder, text in ("from", name), ("to", ""):
                os.makedirs(self.rig.path(folder), exist_ok=True)
                self.rig.write(folder + "/one", text)
            self.open("from", (900, 600), "thunar " + self.rig.path("from"), words)
            self.keyboard.press("ctrl", "a")
            time.sleep(0.3)
            self.keyboard.press("ctrl", "c")
            self.open("to", (900, 600), "thunar " + self.rig.path("to"), words)
            self.keyboard.press("ctrl", "v")
            until(lambda: len([c for c in cons() if c.floats]) == 2 or len(cons()) == 4, "the progress and the question")
            time.sleep(1)
            self.assertEqual([(c.desk, c.floats) for c in cons()], [("from", False), ("to", False), ("to", True), ("to", True)], cons())
            progress, question = cons()[-2:]
            self.assertLess(progress.h, question.h, "the question is in front")
            for d in progress, question:
                self.assertFits(d, "to")
            self.shot("-" + name)
            self.keyboard.press("alt", "r")
            until(lambda: len(cons()) == 2, "the copy to be over")
            with open(self.rig.path("to/one")) as f:
                self.assertEqual(f.read(), name)
            self.close_all()

    def test_39_a_terminal_from_the_files(self):
        """The entry in the menu of a folder is ours: the one that comes with Thunar looks for a program that is not here."""
        os.makedirs(self.rig.path("here and there"), exist_ok=True)
        self.open("folder", (900, 600), "thunar '%s'" % self.rig.path("here and there"), CHINESE)
        self.go(*self.at("folder", 0.6, 0.6))  # where nothing is
        time.sleep(0.3)
        self.press(RIGHT)
        time.sleep(1.0)
        self.shot("-menu")
        for key in "down", "down", "down", "enter":  # a new folder, a new document; there is nothing to paste
            self.keyboard.press(key)
            time.sleep(0.2)
        until(lambda: seen("bar:foot") and seen("foot"), "a terminal", 40)
        pid = next(c.pid for c in cons() if c.desk == "foot")
        shell = until(lambda: subprocess.run(["pgrep", "-P", str(pid)], stdout=subprocess.PIPE, text=True).stdout.split(), "its shell")[0]
        self.assertEqual(os.readlink("/proc/%s/cwd" % shell), self.rig.path("here and there"))

    def test_40_what_is_scrolled_stays_under_the_hand(self):
        for size, far in ((1280, 720), 200), ((1440, 896), 200), ((700, 500), 200), ((400, 300), 80):
            for name, command in ("web", "%s file://%s" % (BROWSER, self.rig.path("long.html"))), ("files", "thunar " + self.rig.path("many")):
                self.open(name, size, command)
                for dx, dy in ((0, -far), (0, far * 0.6)) + (((-far, 0),) if name == "web" else ()):
                    with self.subTest(program=name, size=size, dx=dx, dy=dy):
                        self.assertAlmostEqual(self.follows(name, dx, dy), 1, delta=0.1)
                self.close_all()

    def test_41_a_list_in_a_dialog(self):
        """It is much lower than its window, so it goes by the size of the dialog: the one it comes with, and the one it is pulled to."""
        folder = "/tmp/m%d" % os.getpid()
        os.symlink(self.rig.path("many"), folder)
        self.addCleanup(os.unlink, folder)
        self.open("web", (1440, 896), BROWSER)
        self.keyboard.press("ctrl", "o")
        self.dialog("web")
        self.keyboard.press("ctrl", "l")
        time.sleep(0.5)
        for c in folder + "/":
            self.keyboard.press("slash" if c == "/" else c)
        time.sleep(1)
        self.keyboard.press("enter")
        self.rests("web", False)
        d = self.dialog("web")
        for size in (d.w, d.h), (1100, 760):
            subprocess.run(["swaymsg", "[con_id=%d] resize set %d %d" % (d.id, *size)], stdout=subprocess.DEVNULL)
            until(lambda: abs(2 * self.dialog("web").x + size[0] - 1440) <= 2, "psl-shell to have seen it")  # it puts it in the middle
            d = self.dialog("web")
            self.assertEqual((d.w, d.h), size)
            self.part = (d.x + 200) / 1440, (d.x + 300) / 1440  # the beginnings of the names
            for dy in -90, 60:
                with self.subTest(dialog=size, dy=dy):
                    self.assertAlmostEqual(self.follows("web", 0, dy), 1, delta=0.1)
            self.shot("-list-%d" % size[0])

    def test_50_the_first_letters_of_the_terminal(self):
        """They would lie in the round corner of the window: from its icon it has a margin on every side."""
        ctl("shell", "launch foot")
        until(lambda: seen("bar:foot"), "the terminal")
        time.sleep(1.5)
        self.shot("-prompt")
        w, h, p = self.inside("foot")
        self.assertEqual((w, h), (1280, 720))
        at = lambda x, y: p[3 * (y * w + x):3 * (y * w + x) + 3]
        ground = at(w // 2, h // 2)
        ink = [(x, y) for y in range(200) for x in range(w) if at(x, y) != ground]
        self.assertGreater(len(ink), 100, "it says who and where the user is")
        left, top = min(x for x, y in ink), min(y for x, y in ink)
        self.assertGreaterEqual(min(left, top), 12)
        self.assertLess(max(left, top), 40)


class Keys(Session):
    """Esc belongs to the application, unless there is a panel that it closes. That is bound while sway runs."""

    def typed(self, start):
        return "".join(e["bytes"] for e in told(self.rig, start) if e["type"] == "key")

    def open(self, panel):
        ctl("shell", "open " + panel)
        until(lambda: seen(panel), panel)
        time.sleep(0.3)

    def assertArrives(self, text="the application gets it"):
        n = len(told(self.rig))
        self.keyboard.press("esc")
        until(lambda: self.typed(n) == "\x1b", text)

    def assertCloses(self, panel):
        n = len(told(self.rig))
        self.keyboard.press("esc")
        until(lambda: not seen(panel), "%s to close" % panel)
        time.sleep(0.3)
        self.assertEqual(self.typed(n), "", "that was for the panel alone")

    def test_10_escape(self):
        self.app()
        self.assertArrives()
        for panel in "control", "library", "tasks", "notes":
            self.open(panel)
            self.assertCloses(panel)
            self.assertArrives("the application gets the next one after " + panel)

    def test_11_after_the_configuration_was_read(self):
        self.app()
        for opened in True, False:  # before, or after
            if opened:
                self.open("control")
            subprocess.run(["swaymsg", "reload"], stdout=subprocess.DEVNULL)
            time.sleep(1)
            if not opened:
                self.open("control")
            self.assertCloses("control")
            self.assertArrives()

    def test_12_after_a_crash(self):
        """psl-shell ends while a panel is open: the first press gives the key back, or the next psl-shell does."""
        for pressed in True, False:
            with self.subTest(pressed=pressed):
                self.app()
                self.open("control")
                self.rig.kill("shell")
                until(lambda: not seen("control"), "the panels to go")
                if pressed:
                    self.keyboard.press("esc")
                    time.sleep(1)
                    self.assertArrives("the application gets the second one")
                self.rig.start("shell", SHELL)
                until(lambda: seen("dock"), "the next psl-shell")
                time.sleep(0.5)
                self.assertArrives()

    def test_20_home(self):
        self.app()
        n = len(told(self.rig))
        self.keyboard.press("ctrl", "esc")
        until(lambda: seen("library"), "the library")
        time.sleep(0.5)
        self.keyboard.press("ctrl", "esc")
        until(lambda: not seen("library"), "it to go again")
        self.assertEqual(self.typed(n), "")

    def test_21_alone(self):
        self.app()
        for only in True, False:
            self.keyboard.press("super", "up")
            until(lambda: nodes()[APP]["only"] == only, "alone: %s" % only)


if __name__ == "__main__":
    unittest.main()
