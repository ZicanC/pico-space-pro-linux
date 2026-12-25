# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the parallel spaces. The file with them, how one is changed for another, the panel, how the user adds, renames
and deletes one, and what happens in a space that is not in view. The stand-ins are those of test_apps.py, test_panels.py and
test_keyboard.py.

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_spaces.py [-v] [name of a test]

Contract: desktop/docs/05-shell.md 3.12, 7, 9.5, 9.7, 9.11 and 10.3.
"""
import os, random, shutil, subprocess, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_apps, test_keyboard, test_panels
from fakepinyin import WORDS
from test_apps import desktop, png, write

# Number, kind, name, scenery and immersion of those that are there at first
BUILT_IN = [(1, "default", "", "none", 0), (2, "viewing", "", "studio", 1), (3, "meditation", "", "lake", 1),
            (4, "productivity", "", "clouds", 0.5)]
COLORS = {"files": (200, 40, 40), "text": (40, 200, 40), "term": (40, 40, 200), "mail": (200, 200, 40)}


def some(n, now=1):
    """A spaces.conf with n of them"""
    return "current=%d\n1.kind=default\n" % now + "".join("%d.kind=own\n%d.name=Space %d\n" % (i, i, i) for i in range(2, n + 1))


class Spaces:
    """What the user does with them, and what the file says. For a case that has a stand-in for psl-spaced, self.s."""

    @property
    def file(self):
        return self.s.env["XDG_CONFIG_HOME"] + "/psl-desktop/spaces.conf"

    def kept(self, key=None):
        """What the file says: all of it, or one line"""
        try:
            with open(self.file) as f:
                lines = dict(line.rstrip("\n").split("=", 1) for line in f if line[0] != "#")
        except FileNotFoundError:
            lines = {}
        return lines.get(key) if key else lines

    def listed(self):
        """The numbers of the spaces in the file"""
        return [int(k[:-5]) for k in self.kept() if k.endswith(".kind")]

    def wait_kept(self, key, want):
        self.s.wait(lambda: self.kept(key) == want, text="%s=%s, not %s" % (key, want, self.kept(key)))

    def go(self, id):
        self.s.cmd("space %d" % id)
        self.s.wait(lambda: self.s.space == id, text="space %d is in view" % id)

    @property
    def parts(self):
        """The regions of the panel"""
        return self.s.panels["spaces"].regions

    def unfold(self):
        """The panel is open."""
        if not self.s.shown("spaces"):
            self.s.cmd("open spaces")
        self.s.wait_shown("spaces")

    def on_page(self):
        """The numbers of the spaces on the page in view, and "add" where there is a place for one more"""
        there = sorted((r for r in self.parts.values() if r.name == "add" or r.name.startswith("space:")), key=lambda r: r.x)
        return [r.name if r.name == "add" else int(r.name[6:]) for r in there]

    def wait_page(self, want):
        self.s.wait(lambda: self.on_page() == want, text="%s on this page, not %s" % (want, self.on_page()))

    def still(self):
        """The pages have come to rest."""
        n, p = None, self.s.panels["spaces"]
        while p.commits != n:
            n = p.commits
            self.s.pump(0.15)

    def add(self):
        """One more, wherever the place for it is"""
        n = len(self.listed()) or len(BUILT_IN)
        while "add" not in self.parts:
            self.s.click("spaces", "next")
            self.still()
        self.s.click("spaces", "add")
        self.s.wait(lambda: len(self.listed()) == n + 1, text="%d of them" % (n + 1))

    def keep(self, id, name):
        """A picture for whoever wants to see it"""
        if test_panels.PICTURES:
            self.s.pump(0.1)
            self.s.png(id, os.path.join(test_panels.PICTURES, name + ".png"))

    def says(self, act):
        """This makes a message appear, or takes the place of the one that is there."""
        def now():
            p = self.s.panels.get("toast")
            return p and (p, p.w, p.h, p.commits)
        before = now()
        act()
        self.s.wait(lambda: self.s.shown("toast") and now() != before, text="a message")

    def choose(self, id, item):
        """In the menu of this space: the first one is to rename it, the second one to delete it"""
        self.s.click("spaces", "more:%d" % id)
        self.s.wait_shown("menu")
        self.s.click("menu", "item:%d" % item)
        self.s.wait_hidden("menu")

    def ask(self, id):
        """Until it asks whether this space is to be deleted"""
        self.unfold()
        self.choose(id, 1)
        self.s.wait_region("spaces", "delete:%d" % id)

    def delete(self, id):
        self.ask(id)
        self.s.click("spaces", "delete:%d" % id)
        self.s.wait(lambda: id not in self.listed(), text="space %d is gone" % id)


class Case(Spaces, test_apps.Case):
    """With applications and with sway"""
    conf = "dock=files,text,term\n"
    spaces = None  # spaces.conf
    maxDiff = None

    def prepare(self):
        for id, rgb in COLORS.items():
            png("%s/%s.png" % (self.dir, id), rgb)
            self.app(id, desktop(id.title(), Icon="%s/%s.png" % (self.dir, id)))
        if self.spaces:
            write(self.config + "/spaces.conf", self.spaces)
        self.sway = test_apps.FakeSway(self.runtime + "/sway-ipc.sock")
        self.processes = []

    def tearDown(self):
        for p in self.processes:
            p.kill()
            p.wait()
        self.sway.stop()
        super().tearDown()
        self.assertEqual(self.sway.problems, [], "commands sway does not know")

    def process(self):
        self.processes.append(subprocess.Popen(["sleep", "1000"]))
        return self.processes[-1]

    def login(self, spaces=None, shell=None):
        """psl-shell is started with these files, and psl-spaced knows of no space yet."""
        self.s.proc.kill()
        self.s.proc.wait()
        for name, text in ("spaces.conf", spaces), ("shell.conf", shell):
            if text is not None:
                write(self.config + "/" + name, text)
            elif os.path.exists(self.config + "/" + name):
                os.unlink(self.config + "/" + name)
        self.s.space = 0
        self.s.log.clear()
        self.restart()
        self.s.wait_shown("library")

    def shown_window(self, id, output, w=1280, h=800):
        """It comes up in the space it was opened for: the others notice nothing of it."""
        space = self.s.expected.get(id, self.s.space)
        for o, other in list(self.s.windows.items()):
            if other["focus"] and other["space"] == space:
                self.s.window(o, focus=0)
        self.s.window(id, output=output, w=w, h=h)
        for p in "library", "tasks", "control", "notes", "spaces":
            if space == self.s.space and self.s.shown(p):
                self.s.hide(p, "window")

    def another(self, id):
        """The program of this window opens another one by itself, and psl-shell makes a place for it. Returns its id."""
        con = self.sway.cons[self.sway.of(id)[0]]
        new = self.sway.add("desk-" + id, con["app_id"], "Another one", con["pid"])
        call = self.wait_call("adopt", len(self.calls("adopt")) + 1)
        output = self.sway.desk(call[1])
        self.sway.move(new, "desk-" + call[1])
        self.shown_window(call[1], output)
        self.end(call)
        return call[1]

    def scenery(self, name, immersion):
        """This is what psl-spaced has been told last."""
        def last():
            told = self.s.sent("immersion")[-1:]
            return self.s.settings.get("environment"), told and float(told[0]["value"])
        self.wait_equal(last, (name, immersion))

    def windows_in(self, space):
        return {id for id, w in self.s.windows.items() if w["space"] == space}


class File(Case):
    """~/.config/psl-desktop/spaces.conf (7)"""

    def made(self):
        """What psl-shell has made of the file, which it writes anew for this: the number of the one in view, and all of them"""
        self.s.cmd("set dock made")
        self.s.wait(lambda: self.kept("%s.dock" % self.kept("current")) == "made", text="it is written: %s" % self.kept())
        k = self.kept()
        return int(k["current"]), [(id, k["%d.kind" % id], k.get("%d.name" % id, ""), k["%d.environment" % id],
                                    float(k["%d.immersion" % id])) for id in self.listed()]

    def test_none(self):
        """Four of them, and there is no file before something is changed."""
        self.assertEqual(self.s.sent("space"), [{"id": "1"}])
        self.scenery("none", 0)
        self.assertEqual(self.kept(), {})
        self.unfold()
        self.assertEqual(self.on_page(), [1, 2, 3, 4, "add"])
        self.assertEqual(self.made(), (1, BUILT_IN))

    def test_before_there_were_spaces(self):
        """What the settings say is for the default space."""
        self.login(shell="environment=night\nimmersion=0.7\ndock=term\n")
        self.scenery("night", 0.7)
        self.wait_dock(["term"])
        self.go(3)
        self.scenery("lake", 1)
        self.wait_dock(["files", "text", "term"])
        self.go(1)
        self.scenery("night", 0.7)
        self.wait_dock(["term"])

    def test_it_counts(self):
        """More than the copy in shell.conf, which is brought up to date for the settings application."""
        self.login("current=3\n1.kind=default\n3.kind=own\n3.environment=night\n3.immersion=0.25\n3.dock=text\n",
                   "environment=studio\nimmersion=1\ndock=term\n")
        self.assertEqual(self.s.space, 3)
        self.scenery("night", 0.25)
        self.wait_dock(["text"])
        for key, value in ("environment", "night"), ("immersion", "0.25"), ("dock", "text"):
            self.wait_setting(key, value)

    def test_broken(self):
        """What can be read counts. There is always a default space, and there are never more than ten."""
        first = (1, "default", "", "none", 0)
        own = [(i, "own", "Space %d" % i, "none", 0) for i in range(2, 13)]
        eleven = some(12).replace("1.kind=default\n", "")
        for text, now, want in (
                (b"\0\1\xff garbage ===\n[x]\n\n#\n", 1, BUILT_IN),
                ("current=4\n", 4, BUILT_IN),
                ("5.kind=own\n5.name=Mine\n", 1, [first, (5, "own", "Mine", "none", 0)]),
                ("current=1\n1.kind=own\n", 1, [(2, *first[1:]), (1, "own", "", "none", 0)]),
                ("1.kind=default\n2.kind=default\n2.name=Second\n", 1, [first, (2, "own", "Second", "none", 0)]),
                ("1.kind=default\n3.kind=garden\n4.name=Only a name\n", 1, [first, (3, "own", "", "none", 0), (4, "own", "Only a name", "none", 0)]),
                ("1.kind=default\n1.environment=mars\n1.immersion=2\n1.immersion=nan\n1.immersion=0.5x\n1.colour=red\n1.\n1=2\n=\n0.kind=own\n"
                 "100.kind=own\n-1.kind=own\nx.kind=own\n4294967298.kind=own\n", 1, [first]),
                ("1.kind=default\n1.name=  \t \n2.name=  a\tb  \n3.name=%s\n4.name=%s\n" % ("W" * 40, "一二三四五六七八九十" * 4), 1,
                 [first, (2, "own", "a b", "none", 0), (3, "own", "W" * 24, "none", 0), (4, "own", ("一二三四五六七八九十" * 4)[:24], "none", 0)]),
                (b"1.kind=default\n2.kind=own\n2.name=\xff\xfe\n", 1, [first, (2, "own", "", "none", 0)]),
                (some(12), 1, [first] + own[:9]),
                (eleven, 1, [first] + own[:9]),
                ("current=77\n1.kind=default\n2.name=Two", 1, [first, (2, "own", "Two", "none", 0)]),
                ("current=2\r\n1.kind=default\r\n2.name=Two\r\n2.environment=night\r\n", 2, [first, (2, "own", "Two", "night", 0)]),
                ("current=2\n1.kind=default\n2.name=One\n2.name=Two\n", 2, [first, (2, "own", "Two", "none", 0)])):
            with self.subTest(text):
                self.login(text)
                self.assertEqual(self.made(), (now, want))
                self.assertEqual(self.s.space, now)

    def test_anything(self):
        """Whatever stands in it: there is something to look at."""
        rnd = random.Random(5)
        words = ["kind", "name", "environment", "immersion", "dock", "default", "own", "viewing", "night", "none", "0.5", "1", "=", ".", "", "\r",
                 "一二三四", "\xa0", "x" * 300, "-", "99", "%s%n", "current"]
        for _ in range(25):
            lines = ["%s.%s=%s" % (rnd.choice((1, 2, 3, 7, 50, 98, 99, 100, "", "x")), rnd.choice(words[:5]), rnd.choice(words)) if rnd.random() < 0.8 else
                     "".join(rnd.choice(words) for _ in range(rnd.randrange(8))) for _ in range(rnd.randrange(40))]
            text = "current=%s\n" % rnd.choice(words) + "\n".join(lines)
            with self.subTest(text):
                self.login(text)
                now, spaces = self.made()
                ids = [s[0] for s in spaces]
                self.assertIn(now, ids)
                self.assertEqual(self.s.space, now)
                self.assertTrue(1 <= len(ids) <= 10 and len(set(ids)) == len(ids) and all(1 <= i <= 99 for i in ids), ids)
                self.assertEqual([s[1] for s in spaces].count("default"), 1)
                self.assertTrue(all(len(s[2]) <= 24 and s[2] == s[2].strip() for s in spaces), spaces)
                self.unfold()

    def test_no_folder(self):
        shutil.rmtree(self.config)
        self.go(2)
        self.assertEqual(self.kept("current"), "2")

    def test_full_disk(self):
        """The old file stays whole. What could not be written is written with the next change, or at the end."""
        self.go(2)
        os.symlink("/dev/full", self.file + ".new")
        self.go(3)
        self.assertEqual(self.kept("current"), "2")
        self.go(4)
        self.assertEqual(self.kept("current"), "4")
        os.symlink("/dev/full", self.file + ".new")
        self.go(1)
        self.assertEqual(self.kept("current"), "4")
        self.s.proc.terminate()
        self.assertEqual(self.s.proc.wait(10), 0)
        self.assertEqual(self.kept("current"), "1")
        self.restart()

    def test_written_first(self):
        """When psl-spaced hears of something, it is in the file: whenever psl-shell ends, both are of one mind."""
        seen, space, set = [], self.s._on_space, self.s._on_set

        def on_space(m, pairs, fds):
            seen.append(m["id"] == self.kept("current"))
            space(m, pairs, fds)

        def on_set(m, pairs, fds):
            seen.append(m["environment"] == self.kept(self.kept("current") + ".environment"))
            set(m, pairs, fds)
        self.s._on_space, self.s._on_set = on_space, on_set
        for id in 2, 4, 1:
            self.go(id)
            for name in "night", "none":
                self.s.cmd("set environment " + name)
                self.s.wait(lambda: self.s.settings["environment"] == name, text="it is told")  # one after the other, or the file is ahead
        self.assertTrue(all(seen) and len(seen) >= 12, seen)


class WindowElsewhere(Case):
    def prepare(self):
        super().prepare()
        self.windows = {"mail": dict(id="mail", output=self.sway.desk("mail"), w=800, h=600, visible=1, min=0, locked=0, only=0, focus=0, space=2)}
        self.sway.add("desk-mail", "psl-mail", "Mail")

    def test_start(self):
        """10.1, 9.2: nothing is open in the space in view. The library opens by itself, once, and the dock has only what is
        kept in it."""
        kept = ["files", "text", "term"]
        self.s.wait_shown("library")
        self.wait_dock(kept)
        self.s.click("library", "close")
        self.s.wait_hidden("library")
        self.s.cmd("space 2")
        self.wait_dock(kept + ["mail"])
        self.s.cmd("space 3")
        self.wait_dock(kept)
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("library"))


class Change(Case):
    """From one space to another (3.12, 9.11)"""

    def test_round_the_ends(self):
        for command, want in ("next", 2), ("next", 3), ("next", 4), ("next", 1), ("previous", 4), ("previous", 3), ("1", 1), ("4", 4):
            self.s.cmd("space " + command)
            self.s.wait(lambda: self.s.space == want, text="%s: %d" % (command, want))
            self.assertEqual(self.kept("current"), str(want))
        self.s.log.clear()
        for command in "space", "space 4", "space 5", "space x", "space -1", "space 1x", "space 4294967297", "space next next":
            self.s.cmd(command)
        self.s.pump(0.2)
        self.assertEqual(self.s.sent("space"), [])

    def test_only_one(self):
        self.login("1.kind=default\n")
        self.s.log.clear()
        self.s.cmd("space next")
        self.s.cmd("space previous")
        self.s.pump(0.2)
        self.assertEqual(self.s.sent("space"), [])

    def test_it_is_said(self):
        """The name of the space, for three seconds, and what lies over the room is closed."""
        self.s.cmd("open control")
        self.s.wait_shown("control")
        self.says(lambda: self.go(2))
        first = self.s.pixels("toast")
        self.says(lambda: self.go(3))
        self.assertNotEqual(self.s.pixels("toast"), first)
        self.assertFalse(self.s.shown("control"))
        self.assertFalse(self.s.shown("library"))
        self.s.wait_hidden("toast", 5)

    def test_not_drawn_yet(self):
        """What was called just before and has no picture yet does not come up in the next space either."""
        if self.s.shown("library"):
            self.s.click("library", "close")
            self.s.wait_hidden("library")
        for panel in ("library", "control", "tasks", "notes", "spaces") * 3:
            there = self.s.space % 4 + 1
            self.s.send("cmd", ("text", "open " + panel))
            self.s.send("cmd", ("text", "space next"))
            self.s.wait(lambda: self.s.space == there, text="space %d is in view" % there)
            self.s.pump(0.15)
            self.assertFalse(self.s.shown(panel), panel)
        self.s.cmd("open control")
        self.s.wait_shown("control")

    def test_what_belongs_to_it(self):
        """Scenery, immersion and dock are changed for the space in view, and come back with it."""
        self.s.cmd("set environment night")
        self.s.cmd("set immersion 0.3")
        self.s.cmd("set dock term")
        self.go(2)
        self.scenery("studio", 1)
        self.wait_dock(["files", "text", "term"])
        for key, value in ("environment", "studio"), ("immersion", "1"), ("dock", None):
            self.wait_setting(key, value)
        self.s.cmd("set environment none")
        self.s.cmd("set dock text,files")
        self.go(1)
        self.scenery("night", 0.3)
        self.wait_dock(["term"])
        for key, value in ("environment", "night"), ("immersion", "0.3"), ("dock", "term"):
            self.wait_setting(key, value)
        self.go(2)
        self.assertEqual(self.s.settings["environment"], "none")
        self.wait_dock(["text", "files"])
        self.assertEqual([self.kept(k) for k in ("1.environment", "1.immersion", "1.dock", "2.environment", "2.dock", "3.environment", "3.dock")],
                         ["night", "0.3", "term", "none", "text,files", "lake", None])

    def test_what_it_was_before(self):
        """6.6 and 9.3: how dark it was without a scenery, and which one was the last, are remembered for every space."""
        self.s.cmd("set immersion 0.8")
        self.s.cmd("set environment night")
        self.go(3)
        self.s.cmd("open control")
        self.s.click("control", "environment")
        self.scenery("none", 0)
        self.go(1)
        self.s.cmd("open control")
        self.s.click("control", "environment")
        self.scenery("none", 0.8)
        self.s.click("control", "environment")
        self.scenery("night", 0.8)
        self.go(3)
        self.s.cmd("open control")
        self.s.click("control", "environment")
        self.scenery("lake", 0.5)

    def test_immersion_just_before(self):
        """The crown is still turning when the space is changed: what it has said belongs to the space it was said in."""
        self.s.send("immersion", ("value", 0.4), ("phase", "move"))
        self.s.cmd("space 2")
        self.s.wait(lambda: self.s.space == 2)
        self.assertEqual((self.kept("1.immersion"), self.kept("2.immersion")), ("0.4", "1"))
        self.scenery("studio", 1)
        self.go(1)
        self.scenery("none", 0.4)

    def test_psl_shell_starts_anew(self):
        """It is where the user is, and does not know less about the windows elsewhere."""
        self.open("files")
        self.go(2)
        self.open("text", "dock")
        self.s.log.clear()
        self.restart()
        self.scenery("studio", 1)
        self.assertEqual((self.s.space, self.s.sent("space")), (2, []))
        self.s.pump(1)  # it learns of the windows, and might want to put something right
        self.assertEqual((self.windows_in(1), self.windows_in(2), self.s.sent("win")), ({"files"}, {"text"}, []))
        self.s.click("dock", "app:text")
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "text", "do": "raise", "from": "dock"}])
        self.s.click("dock", "app:files")
        self.assertEqual(self.wait_call("open", 3)[1], "files-2", "the other one is not here")

    def test_psl_spaced_starts_anew(self):
        """It remembers the space. When it does not, or knows one that is not there any more, it is told."""
        files = self.open("files")[0]
        self.go(2)
        self.s.log.clear()
        self.s.again()
        self.scenery("studio", 1)
        self.assertEqual(self.s.sent("space"), [])
        self.s.space = 0
        self.s.again()
        self.wait_equal(lambda: self.s.space, 2)
        self.s.space = self.s.windows[files]["space"] = 9
        self.s.again()
        self.wait_equal(lambda: (self.s.space, self.s.windows[files]["space"]), (1, 1))
        self.scenery("none", 0)
        self.s.space = 3
        self.s.again()
        self.scenery("lake", 1)
        self.wait_kept("current", "3")


class Panel(Case):
    """The panel (9.11)"""
    TILE = (0x2A, 0x3B, 0x38)  # a capsule as long as its picture is not ready

    def pages(self):
        """What is on every page, from the first one on"""
        for _ in range(3):
            if "prev" in self.parts:
                self.s.click("spaces", "prev")
        out = []
        while self.on_page() not in out:
            out.append(self.on_page())
            if "next" in self.parts:
                self.s.click("spaces", "next")
                self.still()
        return out

    def icons(self, id, n):
        """The colours of the n small icons in this capsule, from the left"""
        return [self.color("spaces", "space:%d" % id, 29 * (i - (n - 1) / 2), 56) for i in range(n)]

    def begin_to_pull(self, dx, way=0):
        """The row is pulled so far and not let go. way: that the hand has come before. Returns where."""
        r = self.parts["row"]
        where = ("id", "spaces"), ("region", "row"), ("x", r.mid[0]), ("y", r.mid[1])
        self.s.send("down", *where, ("by", "eyes"))
        for phase, x in ("begin", way), ("move", way + dx):
            self.s.send("drag", *where, ("phase", phase), ("dx", x), ("dy", 0), ("held", int(way != 0)))
        self.s.pump(0.05)
        return where

    def test_regions(self):
        want = {"row": ("area", 64, 0, 760, 344), "close": ("button", 412, 364, 64, 56), "add": ("button", 665, 24, 126, 200)}
        for i in range(4):
            want["space:%d" % (i + 1)] = "button", 97 + 142 * i, 24, 126, 200
            want["more:%d" % (i + 1)] = "button", 132 + 142 * i, 280, 56, 48
        self.unfold()
        self.assertEqual({r.name: (r.kind, r.x, r.y, r.w, r.h) for r in self.parts.values()}, want)
        p = self.s.panels["spaces"]
        self.assertEqual((p.kind, p.w, p.h), ("spaces", 888, 424))
        self.s.look("spaces", "close")
        self.s.wait(lambda: min(self.color("spaces", "close", 17)) > 200, text="a pale disc")
        self.assertLess(max(self.color("spaces", "close")), 60, "with a dark cross")
        self.s.pump(0.8)
        self.assertFalse(self.s.shown("tip"))

    def test_ways_in_and_out(self):
        self.s.click("dock", "spaces")
        self.s.wait_shown("spaces")
        self.assertEqual(self.s.panels["spaces"].shown_from, "dock")
        self.assertFalse(self.s.shown("library"))
        self.s.click("spaces", "close")
        self.s.wait_hidden("spaces")
        for command, shown in ("toggle spaces", True), ("toggle spaces", False), ("open spaces", True), ("open control", False):
            self.s.cmd(command)
            self.wait_equal(lambda: self.s.shown("spaces"), shown)

    def test_click(self):
        """It leads there, and the panel closes. On the one in view it only closes."""
        self.unfold()
        self.s.click("spaces", "space:3")
        self.s.wait_hidden("spaces")
        self.assertEqual(self.s.space, 3)
        self.s.log.clear()
        self.unfold()
        self.s.click("spaces", "space:3")
        self.s.wait_hidden("spaces")
        self.assertEqual(self.s.sent("space"), [])
        self.unfold()
        self.s.hold("spaces", "space:2")
        self.s.wait_shown("menu")
        self.assertEqual(self.s.space, 3)
        self.assertEqual(set(self.s.panels["menu"].regions) & {"item:0", "item:1", "item:2"}, {"item:0", "item:1"})
        self.s.click("spaces", "close")
        self.s.wait_hidden("menu")
        self.unfold()
        self.s.hold("spaces", "space:1")
        self.s.wait_shown("menu")
        self.assertEqual(set(self.s.panels["menu"].regions) & {"item:0", "item:1"}, {"item:0"}, "the default space stays")

    def test_held(self):
        """The menu of a space opens while the pinch is still held. The same capsule once more only closes it (9.11)."""
        self.unfold()
        self.s.hold("spaces", "space:2", let_go=False)
        self.s.wait_shown("menu")
        self.s.let_go()
        self.s.pump(0.3)
        self.assertTrue(self.s.shown("menu") and self.s.shown("spaces"))
        self.s.click("spaces", "space:2")
        self.s.pump(0.3)
        self.assertEqual((self.s.shown("menu"), self.s.shown("spaces"), self.s.space), (False, True, 1))
        self.s.click("spaces", "space:2")
        self.s.wait_hidden("spaces")
        self.assertEqual(self.s.space, 2)

    def test_pictures(self):
        """They are computed when the panel is opened first, one after the other, while it can be used."""
        self.go(2)
        self.unfold()
        self.assertEqual(self.color("spaces", "space:3", 40, -20), self.TILE)
        self.s.wait(lambda: all(self.color("spaces", "space:%d" % i, 40, -20) != self.TILE for i in (2, 3, 4)), 60, "the pictures")
        self.assertEqual(self.color("spaces", "space:1", 40, -20), self.TILE, "it has no scenery")
        self.s.cmd("set environment none")
        self.s.wait(lambda: self.color("spaces", "space:2", 40, -20) == self.TILE, text="it has none any more")
        self.rest(0.5, "spaces")

    def test_icons(self):
        """What is open there: every application once, the one that was used last first, three at most."""
        for app in "files", "text", "term":
            self.open(app, "dock")
        self.go(4)
        self.unfold()
        self.wait_equal(lambda: self.icons(1, 3), [COLORS[a] for a in ("term", "text", "files")])
        self.go(1)
        self.s.click("dock", "app:text")
        self.another("files")
        self.unfold()
        self.wait_equal(lambda: self.icons(1, 3), [COLORS[a] for a in ("files", "text", "term")])
        self.s.cmd("open library")
        self.open("mail")
        self.unfold()
        self.wait_equal(lambda: self.icons(1, 3), [COLORS[a] for a in ("mail", "files", "text")])
        self.s.cmd("close spaces")
        for id in "mail", "text", "term":
            self.sway.close(self.sway.of(id)[0])
            self.s.gone(id)
        self.unfold()
        self.wait_equal(lambda: self.icons(1, 1), [COLORS["files"]])
        self.go(4)
        self.open("term", "dock")
        self.unfold()
        self.wait_equal(lambda: (self.icons(1, 1), self.icons(4, 1)), ([COLORS["files"]], [COLORS["term"]]))

    def test_names(self):
        """Those that are there at first follow the language, and a name the user has given does not."""
        self.login("1.kind=default\n2.kind=viewing\n3.kind=meditation\n3.name=Mine\n")
        self.unfold()

        def name(id):
            w, _, px = self.s.pixels("spaces")
            left = int(self.parts["space:%d" % id].x) - 4
            return b"".join(px[(y * w + left) * 4:(y * w + left + 134) * 4] for y in range(232, 272))
        english = [name(id) for id in (1, 2, 3)]
        self.s.cmd("set language zh")
        self.s.wait(lambda: name(2) != english[1], text="another name")
        self.still()
        self.assertEqual([name(id) == e for id, e in zip((1, 2, 3), english)], [False, False, True])

    def test_keyboard_rests(self):
        """While a name is typed the focus of sway is where there is no window. It comes back afterwards."""
        files, con = self.open("files")
        self.s.wait(lambda: self.sway.used[0] == con and not self.sway.resting, text="it is with the window")
        self.unfold()
        self.choose(2, 0)
        self.s.wait_shown("dialog")
        self.s.wait(lambda: self.sway.resting, text="it rests")
        self.s.click("dialog", "button:0")
        self.s.wait(lambda: self.sway.used[0] == con and not self.sway.resting, text="it is back")

    def test_psl_shell_starts_anew(self):
        """It dies while it is asked about a space, or while a name is typed: nothing has changed, and the window has the focus."""
        files, con = self.open("files")

        def name():
            self.choose(2, 0)
            self.s.wait_shown("dialog")
            self.s.wait(lambda: self.sway.resting, text="nothing has the focus")
        for state in (lambda: self.ask(3)), name:
            self.unfold()
            state()
            self.restart()
            self.s.wait(lambda: self.sway.used[0] == con and not self.sway.resting, text="it has the focus")
            self.assertEqual((self.kept(), self.s.space), ({}, 1))
            self.unfold()
            self.assertEqual(self.on_page(), [1, 2, 3, 4, "add"])

    def test_psl_spaced_starts_anew(self):
        """It ends while something is open: that is there again, also the menu of the panel, and can be used."""
        def there():
            return sorted(p.id for p in self.s.panels.values() if p.shown and p.kind not in ("toast", "tip"))

        def menu():
            self.s.click("spaces", "more:3")
            self.s.wait_shown("menu")

        def name():
            self.choose(4, 0)
            self.s.wait_shown("dialog")

        def keys():
            self.s.cmd("keyboard")
            self.s.wait_shown("keyboard")
        for state in self.unfold, menu, lambda: self.ask(3), name, keys:
            self.unfold()
            state()
            before = there()
            self.s.again()
            self.s.wait_shown("dock")
            self.s.pump(0.3)
            self.assertEqual(there(), before)
            if self.s.shown("dialog"):
                self.s.click("dialog", "button:0")
                self.s.wait_hidden("dialog")
            self.s.cmd("close spaces")
            self.s.wait_hidden("spaces")
            self.unfold()
            self.assertEqual(self.on_page(), [1, 2, 3, 4, "add"])
            to = self.s.space % 4 + 1
            self.s.click("spaces", "space:%d" % to)
            self.s.wait_hidden("spaces")
            self.assertEqual(self.s.space, to)

    def test_add(self):
        """Up to ten. It has the first scenery that nobody uses and the dock of the space in view, and the panel stays."""
        self.s.cmd("set dock term")
        self.unfold()
        self.s.click("spaces", "add")
        self.wait_page([1, 2, 3, 4, 5])
        self.assertEqual((self.s.space, self.s.shown("spaces"), self.listed()), (1, True, [1, 2, 3, 4, 5]))
        self.assertEqual([self.kept("5." + k) for k in ("kind", "name", "environment", "immersion", "dock")],
                         ["own", "New space", "night", "0.5", "term"])
        self.s.cmd("set language zh")
        for _ in range(5):
            self.add()
        self.assertEqual([self.kept("%d.name" % i) for i in range(5, 11)], ["New space", "新空间", "新空间 2", "新空间 3", "新空间 4", "新空间 5"])
        order = [self.kept("%d.environment" % i) for i in range(6, 11)]
        self.assertEqual((set(order[:4]), order[4]), ({"studio", "lake", "clouds", "night"}, order[0]), "from the front again")
        self.s.wait_hidden("toast", 5)
        self.assertEqual(self.pages(), [[1, 2, 3, 4, 5], [6, 7, 8, 9, 10], ["add"]])
        self.s.click("spaces", "add")
        self.s.wait_shown("toast")
        self.assertEqual(len(self.listed()), 10)
        # The smallest name that is free, but another number: psl-spaced still knows how the user stood in the one that is gone.
        self.s.click("spaces", "prev")
        self.still()
        for old, new in (7, 11), (11, 12):
            self.delete(old)
            self.add()
            self.assertEqual((self.listed()[-1], self.kept("%d.name" % new)), (new, "新空间 2"))
        self.go(12)
        self.wait_dock(["term"])

    def test_pages(self):
        """Five on a page. It opens where the space in view is."""
        for n, pages in (1, [[1, "add"]]), (5, [[1, 2, 3, 4, 5], ["add"]]), (6, [[1, 2, 3, 4, 5], [6, "add"]]):
            self.login(some(n, n))
            self.unfold()
            self.assertEqual(self.on_page(), pages[(n - 1) // 5])
            self.assertEqual("prev" in self.parts, len(pages) > 1)
            self.assertEqual(self.pages(), pages)
        r = self.parts
        self.assertEqual([(r[k].x, r[k].y, r[k].w, r[k].h) for k in ("prev", "next")], [(0, 124, 64, 96), (824, 124, 64, 96)])
        self.assertEqual(r["row"].kind, "scroll")
        self.s.click("spaces", "close")
        self.s.wait_hidden("spaces")
        self.go(2)
        self.unfold()
        self.assertEqual(self.on_page(), [1, 2, 3, 4, 5], "where the user is, not where the panel was")
        self.s.click("spaces", "next")
        self.still()
        self.s.click("spaces", "space:6")
        self.s.wait(lambda: self.s.space == 6)

    def test_pulling(self):
        """9.11: sideways, as in the library: a tenth of a page is enough, or a quick one."""
        self.login(some(10))
        self.unfold()

        def pull(*points, end="end"):
            self.s.drag("spaces", "row", [(x, 0) for x in points], end)
            self.still()
            return self.on_page()[0]
        slowly = [0] * 8  # so long it stays where it was pulled to
        self.assertEqual(pull(-150, -300, -500), 6)
        self.assertEqual(pull(*[-60 + x for x in slowly]), 6, "not far enough")
        self.assertEqual(pull(*[-90 + x for x in slowly]), "add")
        self.assertEqual(pull(-200, -400), "add", "there is nothing behind it")
        # On a machine that has much to do it may not have been quick.
        self.assertTrue(any(pull(75) == 6 for _ in range(5)), "a quick one")
        self.assertEqual(pull(*[90 + x for x in slowly], end="cancel"), 6)
        self.assertEqual(pull(200, 600, end="cancel"), 1)
        self.assertEqual(pull(300, 600), 1)

    def test_held_and_then_pulled(self):
        """The hand has come some way before the drag begins (8.3). The row goes on from where it is."""
        self.login(some(6))
        self.unfold()
        seen = []
        for way in 0, 50, -50:
            where = self.begin_to_pull(-60, way)
            self.still()
            seen.append(self.s.pixels("spaces"))
            self.s.send("drag", *where, ("phase", "cancel"), ("dx", way - 60), ("dy", 0), ("held", int(way != 0)))
            self.s.send("up", *where, ("long", 0))
            self.still()
        self.assertEqual([test_panels.alike(p[2], seen[0][2]) for p in seen], [True] * 3)

    def test_a_click_while_the_page_turns(self):
        """9.11: it does not count: a moment ago something else was there."""
        self.login(some(6))

        def quick():
            """On a machine that has much to do the page may be there already."""
            self.go(1)
            self.unfold()
            self.s.click("spaces", "next")
            self.s.click("spaces", "space:6")
            self.still()
            return self.s.shown("spaces") and self.s.space == 1
        self.assertTrue(any(quick() for _ in range(5)))

    def test_closed_while_it_is_pulled(self):
        self.login(some(10))
        for how in "close", "go":
            self.unfold()
            where = self.begin_to_pull(-300)
            self.s.cmd("close spaces") if how == "close" else self.go(8)
            self.s.wait_hidden("spaces")
            for phase in "move", "cancel":
                self.s.send("drag", *where, ("phase", phase), ("dx", -500), ("dy", 0), ("held", 0))
            self.s.send("up", *where, ("long", 0))
            self.unfold()
            self.still()
            self.assertEqual(self.on_page()[0], 1 if how == "close" else 6)
            self.s.cmd("close spaces")
            self.s.wait_hidden("spaces")

    def test_psl_spaced_ends_while_it_is_pulled(self):
        """Nobody hears the end of that: the panel is there again and can be used."""
        self.login(some(10))
        self.unfold()
        self.begin_to_pull(-300)
        self.s.again()
        self.s.wait_shown("spaces")
        self.still()
        self.assertEqual(self.on_page(), [1, 2, 3, 4, 5])
        self.s.click("spaces", "space:2")
        self.s.wait_hidden("spaces")
        self.assertEqual(self.s.space, 2)

    def test_a_look_at_the_room(self):
        """6.3, 8.3: it is out of sight for a while, and then as it was: the page, the menu, and what is asked."""
        self.login(some(7))
        self.unfold()

        def look():
            self.s.look_at_the_room(True)
            self.s.wait_hidden("spaces")
            self.s.look_at_the_room(False)
            self.s.wait_shown("spaces")
            self.still()
        self.s.click("spaces", "next")
        look()
        self.assertEqual(self.on_page(), [6, 7, "add"])
        self.s.click("spaces", "more:7")
        look()
        self.assertEqual((self.on_page(), self.s.shown("menu")), ([6, 7, "add"], True))
        self.s.click("menu", "item:1")
        self.s.wait_region("spaces", "delete:7")
        look()
        self.assertEqual(self.on_page(), [6, "add"])
        self.s.click("spaces", "delete:7")
        self.s.wait(lambda: 7 not in self.listed(), text="it is deleted")

    def test_the_whole_name(self):
        """What is cut below the capsule stands in a tip, up to its last character."""
        digits = "一二三四五六七八九十" * 3
        self.login("1.kind=default\n" + "".join("%d.name=%s\n" % (i, name) for i, name in
                                                ((2, digits[:16]), (3, digits[:20]), (4, digits[:23] + "左"), (5, digits[:23] + "右"))))
        self.unfold()
        self.s.look("spaces", "space:2")
        self.s.pump(1)
        self.assertFalse(self.s.shown("tip"), "it is there as a whole")
        pictures = []
        for i, wide in (3, 308), (4, 364), (5, 364):
            middle = self.s.wait_region("spaces", "space:%d" % i).mid[0]
            self.s.look("spaces", "space:%d" % i)
            self.s.wait(lambda: self.s.shown("tip") and self.s.panels["tip"].at[0] == middle, 3, "the name of %d" % i)
            self.s.pump(0.3)
            self.assertEqual(self.s.panels["tip"].w, wide)
            pictures.append(self.s.pixels("tip")[2])
        self.assertNotEqual(*pictures[1:], "the 24th character")


class Delete(Case):
    """A space goes, and nothing is lost with it (9.11)"""

    def test_question(self):
        """It is asked in place, and forgotten when the user does something else."""
        self.ask(3)
        self.assertEqual({r for r in self.parts if r.endswith(":3")}, {"delete:3", "keep:3"})
        self.s.click("spaces", "keep:3")
        self.s.wait_region("spaces", "space:3")
        self.ask(3)
        self.ask(4)
        self.assertIn("space:3", self.parts)
        for leave in (lambda: self.s.click("spaces", "close"), lambda: self.s.hide("spaces", "home"), lambda: self.s.cmd("open control")):
            leave()
            self.s.wait_hidden("spaces")
            self.unfold()
            self.assertEqual(self.on_page(), [1, 2, 3, 4, "add"])
            self.ask(4)
        self.assertEqual(self.kept(), {}, "nothing has been changed")
        self.s.click("spaces", "add")
        self.wait_page([1, 2, 3, 5])  # it still asks about this one
        self.s.click("spaces", "delete:4")
        self.wait_page([1, 2, 3, 5, "add"])

    def test_question_on_another_page(self):
        self.login(some(7))
        self.ask(3)
        self.s.click("spaces", "next")
        self.still()
        self.s.click("spaces", "prev")
        self.still()
        self.assertEqual(self.on_page(), [1, 2, 3, 4, 5])
        self.ask(3)
        self.s.drag("spaces", "row", [(-30, 0)] * 8)
        self.still()
        self.assertEqual(self.on_page(), [1, 2, 3, 4, 5])
        self.s.click("spaces", "next")
        self.still()
        self.delete(7)
        self.wait_page([6, "add"])
        self.delete(6)
        self.wait_page(["add"])
        self.s.click("spaces", "prev")
        self.still()
        self.delete(2)
        self.wait_page([1, 3, 4, 5, "add"])
        self.assertNotIn("prev", self.parts)

    def test_its_number(self):
        """No new space gets it, also when psl-shell has started anew since: psl-spaced still knows how the user stood in there."""
        self.unfold()
        self.add()
        self.delete(5)
        self.delete(4)
        for new in 6, 7:
            self.restart()
            self.s.wait_shown("library")
            self.unfold()
            self.add()
            self.assertEqual(self.listed()[-1], new)
        self.delete(7)
        self.login(some(3) + "last=99\n")
        self.unfold()
        self.add()
        self.assertEqual(self.listed(), [1, 2, 3, 4], "from the front again")
        for last in "0", "100", "-3", "x", "":
            with self.subTest(last):
                self.login("last=%s\n" % last + some(3))
                self.unfold()
                self.add()
                self.assertEqual(self.listed(), [1, 2, 3, 4])

    def test_in_view(self):
        """The one in view is left first, and with that the panel closes."""
        self.login(some(7, 7))
        self.delete(7)
        self.s.wait_hidden("spaces")
        self.assertEqual((self.s.space, self.kept("current"), self.listed()), (1, "1", [1, 2, 3, 4, 5, 6]))

    def test_windows(self):
        """They go to the default space before this one is forgotten: groups stay together, what is minimised stays so, and the
        one that was used last is in front."""
        mail = self.open("mail")[0]
        self.go(2)
        for app in "files", "text", "term":
            self.open(app, "dock")
        self.s.window("term", focus=0)
        self.s.window("files", host="files", focus=0)
        self.s.window("text", host="files", seat=1, focus=1)
        self.s.window("term", visible=0, min=1)
        self.s.log.clear()
        self.delete(2)
        self.wait_equal(lambda: self.windows_in(1), {"mail", "files", "text", "term"})
        self.assertEqual(self.s.log[[v for v, _ in self.s.log].index("space")], ("space", {"id": "1"}))
        self.assertLess(self.s.log.index(("space", {"id": "1"})), min(i for i, (v, m) in enumerate(self.s.log) if v == "win"))
        self.s.pump(0.3)
        w = self.s.windows
        self.assertEqual([(w[id]["min"], w[id]["host"], w[id]["focus"]) for id in ("files", "text", "term", mail)],
                         [(0, "files", 0), (0, "files", 1), (1, "", 0), (0, "", 0)])
        self.assertEqual((self.listed(), self.kept("current")), ([1, 3, 4], "1"))
        self.assertFalse(self.s.shown("popup"), "nothing has happened that the user does not know")

    def test_not_in_view(self):
        """The user stays here, and the windows go in the background."""
        self.go(3)
        self.open("files", "dock")
        self.go(2)
        self.open("text", "dock")
        self.s.log.clear()
        self.delete(3)
        self.wait_equal(lambda: (self.windows_in(1), self.windows_in(2)), ({"files"}, {"text"}))
        self.assertEqual((self.s.space, self.s.sent("space"), self.s.windows["text"]["focus"]), (2, [], 1))
        self.assertTrue(self.s.shown("spaces"))

    def test_its_windows_come_here(self):
        """The user is in the default space. What comes into view is in front, and the panel makes way for it (3.4, 3.12)."""
        self.go(3)
        self.open("files", "dock")
        self.go(1)
        self.open("text", "dock")
        self.delete(3)
        self.s.wait_hidden("spaces")
        self.wait_equal(lambda: [(id, w["space"], w["focus"]) for id, w in self.s.windows.items()], [("files", 1, 1), ("text", 1, 0)])
        self.assertEqual(self.listed(), [1, 2, 4])
        self.assertFalse(self.s.shown("popup"), "the user sees it")
        self.unfold()
        self.assertEqual(self.on_page(), [1, 2, 4, "add"])

    def test_while_something_is_opening(self):
        """It comes up in the default space."""
        self.go(2)
        self.s.click("dock", "app:files")
        call = self.wait_call("open")
        self.go(3)
        self.s.click("dock", "app:text")
        other = self.wait_call("open", 2)
        self.s.log.clear()
        self.delete(3)
        self.delete(2)
        self.wait_equal(lambda: self.s.sent("expect"), [{"id": "text", "from": "dock", "space": "1"}, {"id": "files", "from": "dock", "space": "1"}])
        self.comes_up(call)
        self.comes_up(other)
        self.assertEqual(self.windows_in(1), {"files", "text"})
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("popup"), "it comes up where the user is")

    def test_a_window_that_comes_late(self):
        """psl-spaced tells of a window in a space that has just been deleted."""
        self.delete(3)
        self.s.window("late", space=3, app="x")
        self.wait_equal(lambda: self.s.windows["late"]["space"], 1)

    def test_a_program_opens_another_one_too_late(self):
        """Its place was made in a space that has been deleted meanwhile. The user is told where it is now."""
        self.go(3)
        files, con = self.open("files", "dock")
        self.go(2)
        new = self.sway.add("desk-files", "psl-files", "Another one", self.sway.cons[con]["pid"])
        call = self.wait_call("adopt")
        self.delete(3)
        output = self.sway.desk(call[1])
        self.sway.move(new, "desk-" + call[1])
        self.s.log.clear()
        self.shown_window(call[1], output)
        self.end(call)
        self.wait_equal(lambda: self.windows_in(1), {"files", call[1]})
        self.s.wait_shown("popup")
        self.s.click("popup", "popup")
        self.s.wait(lambda: self.s.space == 1 and self.s.sent("win", id=call[1], do="raise"), text="it leads there")


class Elsewhere(Case):
    """What happens in a space that is not in view (9.5, 9.7, 10.3)"""

    def raised(self):
        return [m["id"] for m in self.s.sent("win") if m["do"] == "raise"]

    def ask_to_close(self, con):
        """The window in front, which does not close."""
        self.sway.stubborn.add(con)
        self.s.cmd("close-window")
        self.s.wait(lambda: "[con_id=%d] kill" % con in self.sway.commands, text="it is asked to close")

    def told(self):
        """A card says something; what it looks like"""
        self.s.wait_shown("popup")
        return self.s.pixels("popup")

    def lead(self, space, id):
        """A click on it leads to this window in this space. It is not kept."""
        self.s.log.clear()
        self.s.click("popup", "popup")
        self.s.wait(lambda: self.s.space == space and id in self.raised(), text="%s in space %d" % (id, space))
        self.s.wait_hidden("popup", 2)
        self.s.cmd("open notes")
        self.s.wait_shown("notes")
        self.assertEqual([r for r in self.s.panels["notes"].regions if r.startswith("note:")], [])

    def test_a_window_comes_up(self):
        """An application was slow and the user has gone on. It is told once, and nothing changes in view."""
        self.s.click("library", "app:files")
        call = self.wait_call("open")
        self.go(2)
        self.open("text", "dock", 2)
        self.s.cmd("open control")
        self.s.wait_shown("control")
        self.comes_up(call)
        self.told()
        self.assertTrue(self.s.shown("control"))
        self.assertEqual((self.raised(), self.s.windows["text"]["focus"]), ([], 1))
        self.lead(1, "files")
        self.s.pump(0.5)
        self.go(2)
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("popup"), "it is not said again")

    def test_typing_while_a_window_comes_up(self):
        """Where no window is, none has the keyboard, though an application is still opening here or somewhere else (3.12)."""
        files, con = self.open("files", "dock")
        self.s.wait(lambda: self.sway.used[0] == con and not self.sway.resting, text="it has the keyboard")
        self.s.click("dock", "app:text")
        call = self.wait_call("open", 2)
        self.go(2)
        self.s.wait(lambda: self.sway.resting, text="nothing has it in the other space")
        self.go(1)
        self.s.wait(lambda: self.sway.used[0] == con and not self.sway.resting, text="it has it again")
        self.s.cmd("minimise")
        self.s.wait(lambda: self.sway.resting, text="nothing has it when all are minimised")
        new = self.comes_up(call)
        self.s.wait(lambda: self.sway.used[0] == new and not self.sway.resting, text="the new one has it")

    def test_a_window_comes_up_here(self):
        """Also when the user has been away in between."""
        self.s.click("library", "app:files")
        call = self.wait_call("open")
        self.go(2)
        self.go(1)
        self.comes_up(call)
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("popup"))

    def test_wanted_somewhere_else(self):
        """10.3: while an application opens for one space its icon is clicked in another one: the window comes up there, and in
        the direction of this click (3.1)."""
        self.s.click("library", "app:files")
        call = self.wait_call("open")
        self.go(2)
        self.s.click("dock", "app:files")
        self.wait_equal(lambda: self.s.sent("expect"), [{"id": "files", "from": "library", "space": "1"}, {"id": "files", "from": "dock", "space": "2"}])
        self.comes_up(call)
        self.s.pump(0.5)
        self.assertEqual((self.windows_in(2), len(self.calls("open"))), ({"files"}, 1))
        self.assertFalse(self.s.shown("popup"))

    def test_a_program_opens_another_one(self):
        self.open("files")
        self.go(2)
        self.assertEqual(self.another("files"), "files-2")
        self.assertEqual(self.s.windows["files-2"]["space"], 1)
        self.told()
        self.lead(1, "files-2")

    def test_a_program_asks(self):
        """A dialog in front of a window that is somewhere else: it is told, each time."""
        files, con = self.open("files")
        pid = self.sway.cons[con]["pid"]
        self.sway.close(self.sway.add("desk-files", "psl-files", "In view", pid, dialog=True))
        self.go(2)
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("popup"))
        first = self.sway.add("desk-files", "psl-files", "Save?", pid, dialog=True)
        asks = self.told()
        self.sway.title(first, "Really?")
        self.s.wait_hidden("popup", 8)
        self.sway.add("desk-files", "psl-files", "And this?", pid, dialog=True)
        self.assertEqual(self.told(), asks, "it says the same")
        self.lead(1, "files")
        self.go(2)
        self.another("files")
        self.assertNotEqual(self.told(), asks, "this is something else")

    def test_a_window_comes_up_and_asks(self):
        """The program begins with a question: that it waits for an answer is what the user has to know."""
        cards = []
        for asks in False, True:
            self.go(1)
            self.s.cmd("open library")
            self.s.wait_shown("library")
            self.s.click("library", "app:files")
            call = self.wait_call("open", len(cards) + 1)
            self.go(2)
            output = self.sway.desk(call[1])
            con = self.sway.add("desk-" + call[1], "psl-files", "Files")
            if asks:
                self.sway.add("desk-" + call[1], "psl-files", "The same as last time?", self.sway.cons[con]["pid"], dialog=True)
            self.shown_window(call[1], output)
            self.end(call)
            self.s.wait(lambda: self.s.shown("popup") and self.s.pixels("popup") not in cards, text="another card")
            cards.append(self.s.pixels("popup"))
            if not asks:
                self.sway.close(con)
                self.s.gone(call[1])
        self.sway.add("desk-" + call[1], "psl-files", "And this?", self.sway.cons[con]["pid"], dialog=True)
        self.s.pump(0.5)
        self.assertEqual(self.told(), cards[1], "the same as for a question that comes later")
        self.lead(1, call[1])

    def test_a_question_that_is_there_already(self):
        """psl-shell or psl-spaced is started again: what has been told is not told once more."""
        files, con = self.open("files")
        self.sway.add("desk-files", "psl-files", "Save?", self.sway.cons[con]["pid"], dialog=True)
        self.go(2)
        for start in self.restart, self.s.again:
            start()
            self.s.pump(1)
            self.assertFalse(self.s.shown("popup"))

    def test_the_card_goes(self):
        """As soon as the user is there, by whatever way, or the window has gone."""
        files, con = self.open("files")
        for gone in False, True:
            self.go(2)
            self.sway.add("desk-files", "psl-files", "Save?", self.sway.cons[con]["pid"], dialog=True)
            self.told()
            if gone:
                self.s.gone("files")
            else:
                self.s.cmd("space previous")
            self.s.wait_hidden("popup", 1)

    def test_it_asks_before_it_closes(self):
        """The user has asked the window to close and gone on: a message says so, the window is not called, and nobody asks twice."""
        files, con = self.open("files")
        self.ask_to_close(con)
        self.go(2)
        self.sway.add("desk-files", "psl-files", "Save?", self.sway.cons[con]["pid"], dialog=True)
        self.told()
        self.s.pump(6)
        self.assertFalse(self.s.shown("dialog"))
        self.assertEqual(self.raised(), [])

    def not_closing(self):
        """A window that was asked to close in the space where the user is no longer. Returns its process and sway's number."""
        p = self.process()
        files, con = self.open("files", pid=p.pid)
        self.ask_to_close(con)
        self.go(2)
        self.s.wait_shown("dialog", 8)
        self.assertEqual({r for r in self.s.panels["dialog"].regions if r.startswith("button")}, {"button:0", "button:1", "button:2"})
        self.assertEqual((self.raised(), self.s.space), ([], 2), "it stays where it is")
        return p, con

    def test_take_a_look(self):
        """9.7: the way to the window. The question is over then, and is asked again when the user closes it again."""
        p, con = self.not_closing()
        self.s.click("dialog", "button:1")
        self.s.wait(lambda: self.s.space == 1 and self.raised() == ["files"], text="it is in view")
        self.s.wait_hidden("dialog")
        self.s.pump(6)
        self.assertFalse(self.s.shown("dialog"))
        self.assertIsNone(p.poll())
        self.s.cmd("close-window")
        self.s.wait_shown("dialog", 8)
        self.assertEqual({r for r in self.s.panels["dialog"].regions if r.startswith("button")}, {"button:0", "button:1"}, "it is here")
        self.s.click("dialog", "button:1")
        self.assertEqual(p.wait(60), -9)

    def test_wait(self):
        p, con = self.not_closing()
        self.s.click("dialog", "button:0")
        self.s.wait_hidden("dialog")
        self.s.pump(0.5)
        self.assertEqual((p.poll(), self.s.space), (None, 2))

    def test_end_it(self):
        p, con = self.not_closing()
        self.s.click("dialog", "button:2")
        self.assertEqual(p.wait(60), -9)
        self.assertEqual(self.s.space, 2)

    def test_the_window_has_moved_on(self):
        """While it is asked, the window comes to the space in view, or goes: nothing goes wrong."""
        p, con = self.not_closing()
        self.s.windows["files"]["space"] = 2
        self.s.window("files")
        self.s.click("dialog", "button:1")
        self.s.wait(lambda: self.raised() == ["files"], text="it is called")
        self.assertEqual(self.s.space, 2)
        self.go(1)
        self.sway.close(con)
        self.s.wait(lambda: self.calls("reap"), text="its place is given back")

    def test_close_all(self):
        """9.4: only the windows of the space in view."""
        for app in "files", "text":
            self.open(app, "dock")
        self.go(2)
        for app in "term", "mail":
            self.s.cmd("launch " + app)
            self.comes_up(self.wait_call("open", 3 + (app == "mail")))
        self.s.cmd("open tasks")
        self.s.wait_shown("tasks")
        cards = [r for r in self.s.panels["tasks"].regions if r.startswith("win:")]
        self.assertEqual(sorted(cards), ["win:mail", "win:term"])
        self.s.click("tasks", "close_all")
        self.s.wait(lambda: len(self.sway.cons) == 2, text="two are closed")
        self.s.pump(0.3)
        self.assertEqual(sorted(c["app_id"] for c in self.sway.cons.values()), ["psl-files", "psl-text"])

    def test_it_runs_only_once(self):
        """10.3: status 3, the program has told the one that runs already. Its last window comes here."""
        self.open("files")
        self.another("files")
        self.go(2)
        self.s.wait_hidden("toast", 5)
        self.s.log.clear()
        self.s.click("dock", "app:files")
        self.end(self.wait_call("open", 2), 3)
        self.s.wait(lambda: self.s.windows["files-2"]["space"] == 2 and self.raised() == ["files-2"], text="it is here")
        self.assertEqual([m.get("from") for m in self.s.sent("win")], ["dock", "dock"], "or it comes up in the place of the dock")
        self.s.wait_shown("toast")
        self.assertEqual((self.s.windows["files"]["space"], self.s.space), (1, 2))
        # The user has gone on before it was known: nothing follows.
        self.go(3)
        self.s.click("dock", "app:files")
        call = self.wait_call("open", 3)
        self.go(4)
        self.s.log.clear()
        self.end(call, 3)
        self.s.pump(0.5)
        self.assertEqual(self.s.sent("win"), [])

    def test_the_settings(self):
        """They run only once, and nobody has to wait until they have said so."""
        self.app("psl-settings", desktop("Settings"))
        self.s.wait(lambda: "app:psl-settings" in self.s.panels["library"].regions, text="they are in the list")
        self.open("psl-settings")
        self.s.wait(lambda: self.s.sent("win", do="fixed"), text="psl-spaced knows that their size is fixed")  # said once, a little later
        for space, how, place in (3, lambda: self.s.cmd("launch psl-settings"), None), (2, self.from_library, "library"):
            self.go(space)
            self.s.log.clear()
            how()
            self.s.wait(lambda: self.s.windows["psl-settings"]["space"] == space and self.raised() == ["psl-settings"], text="here")
            self.assertEqual([m.get("from") for m in self.s.sent("win")], [place, place])
        self.assertEqual(len(self.calls("open")), 1)

    def from_library(self):
        self.s.cmd("open library")
        self.s.wait_shown("library")
        self.s.click("library", "app:psl-settings")


@unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
class Notifications(Case):
    """9.5: from a notification to its application"""

    def prepare(self):
        super().prepare()
        self.bus = test_panels.Bus(self.dir + "/bus")
        self.addCleanup(self.bus.stop)
        self.env["DBUS_SESSION_BUS_ADDRESS"] = self.bus.address

    def setUp(self):
        super().setUp()

        def owned():
            done = subprocess.run(["gdbus", "call", "--address", self.bus.address, "--dest", "org.freedesktop.DBus", "--object-path", "/",
                                   "--method", "org.freedesktop.DBus.NameHasOwner", self.bus.NAME], capture_output=True, text=True)
            return "true" in done.stdout
        self.s.wait(owned, text="psl-shell has the name")

    def follow(self, **more):
        """A click on a notification of this application"""
        self.s.cmd("close notes")
        self.s.wait_hidden("notes")
        id = self.bus.notify("A letter", app="files", hints="{'desktop-entry': <'files'>}", **more)
        self.s.cmd("open notes")
        self.s.wait_region("notes", "note:%d" % id)
        self.s.log.clear()
        self.s.click("notes", "note:%d" % id)

    def test_where_it_leads(self):
        """To the window in view, else to the one that was used last, else the application is opened."""
        self.follow()
        self.comes_up(self.wait_call("open"))
        self.go(2)
        self.open("files", "dock")
        self.follow()
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "files-2", "do": "raise", "from": "notes"}])
        self.go(3)
        self.follow()
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "files-2", "do": "raise", "from": "notes"}])
        self.assertEqual(self.s.space, 2)
        self.go(1)
        self.go(3)
        self.follow(actions=("default", "Open"))
        self.wait_equal(lambda: self.s.sent("win"), [{"id": "files", "do": "raise", "from": "notes"}])
        self.assertEqual((self.s.space, len(self.calls("open"))), (1, 2))
        self.sway.close(self.sway.of("files")[0])
        self.sway.close(self.sway.of("files-2")[0])
        self.s.gone("files")
        self.s.gone("files-2")
        self.follow(actions=("default", "Open"))
        self.s.pump(0.5)
        self.assertEqual(len(self.calls("open")), 2, "it opens something by itself")


class Naming(Spaces):
    """A space gets another name, in a dialog with a field (9.7). For the cases of test_keyboard.py, where a window with a text
    field is behind it."""

    def setUp(self):
        super().setUp()
        self.s.cmd("typing en")
        if self.comp.im and not self.comp.active:
            self.comp.enter("")
        self.s.settle()

    def rename(self, id):
        self.unfold()
        self.choose(id, 0)
        self.s.wait_shown("dialog")
        self.s.settle()

    def locked_and_open(self):
        """The dialog goes out of sight, and comes back."""
        self.s.log.clear()
        self.s.change_mode("shut")
        self.s.wait(lambda: self.s.sent("mode", name="open") and self.s.shown("dialog"), text="it is there again")
        self.s.settle()

    def is_called(self, id, name):
        """What the file says when the dialog has gone, None: nothing. Nothing that was typed has reached the window."""
        self.s.wait_hidden("dialog")
        self.s.settle()
        self.assertEqual(self.kept("%d.name" % id), name)
        self.assertEqual((self.comp.raw, self.comp.got, self.comp.lost, self.comp.preedit), ([], [], [], None))

    def looks(self, region=None):
        """The pixels of the dialog, or of one of its regions, while nobody looks at anything"""
        self.s.look()
        self.s.settle()
        w, h, px = self.s.pixels("dialog")
        if not region:
            return px
        r = self.s.panels["dialog"].regions[region]
        return b"".join(px[4 * (y * w + int(r.x)):4 * (y * w + int(r.x + r.w))] for y in range(int(r.y), int(r.y + r.h)))


class RealKeys(Naming, test_keyboard.WithKeyboard):
    """With a real keyboard"""

    def test_a_name(self):
        """The keys come here and nowhere else, whatever is in front, and go back when it is over."""
        self.s.wait(lambda: not self.comp.grab, text="in English nobody is in between")
        self.rename(2)
        self.s.wait(lambda: self.comp.grab, text="the keys come to psl-shell")
        self.assertFalse(self.up, "there is a real one")
        self.hit(*["Backspace"] * 6, "Shift+m", *"y room", "Enter")
        self.is_called(2, "My room")
        self.s.wait(lambda: not self.comp.grab, text="the window has its keys again")
        self.hit("a")
        self.typed("a")

    def test_editing(self):
        """The cursor can be moved. What is no character does nothing."""
        self.rename(2)
        self.hit("Home", "Delete", "Shift+z", "Right", "Right", "Backspace", "x", "End", "Left", "Left", "3", "Right", "Right", "Right", "Shift+1")
        self.hit("Ctrl+a", "Ctrl+v", "Alt+x", "Super+x", "F5", "Tab", "Up", "Down", "PageUp", "Print", "Shift", "CapsLock", "a", "CapsLock")
        self.hit("Home", "Left", "Backspace", "End", "Delete", "KPEnter")
        self.is_called(2, "Zixe3ma!A")

    def test_it_is_seen(self):
        """What is typed, where the cursor is, and whether the button can be used"""
        self.rename(2)
        seen, blue = [self.looks("field")], self.looks("button:1")
        for key in "x", "Left", "Home", "Delete":
            self.hit(key)
            seen.append(self.looks("field"))
        self.assertEqual(len(set(seen)), 5)
        self.hit("Shift+c", "End", "Backspace")
        self.assertEqual((self.looks("field"), self.looks("button:1")), (seen[0], blue))
        self.hit(*["Backspace"] * 6)
        self.assertNotEqual(self.looks("button:1"), blue)
        self.hit("x")
        self.assertEqual(self.looks("button:1"), blue)

    def test_held(self):
        """What is held repeats, but not longer than the dialog is there."""
        self.rename(2)
        self.comp.real("Backspace", 1)
        self.s.pump(1.5)  # 25 a second after 0.6 s
        self.comp.real("Backspace", 0)
        self.hit("x", "Enter")
        self.is_called(2, "x")
        self.rename(3)
        self.comp.real("Backspace", 1)
        self.s.pump(0.3)
        self.s.cmd("close dialog")
        self.s.pump(0.8)
        self.comp.real("Backspace", 0)
        self.is_called(3, None)

    def test_only_so_much(self):
        """24 characters, however they are typed; what is there already can be longer in bytes."""
        self.rename(2)
        self.hit(*["Backspace"] * 6, *"abcdefghijklmnopqrstuvwxyz", "Home", "1", "Enter")
        self.is_called(2, "abcdefghijklmnopqrstuvwx")
        self.s.cmd("typing zh")
        self.rename(3)
        self.hit(*["Backspace"] * 10)
        for _ in range(13):
            self.hit(*"nihao", " ")
        self.hit("Enter")
        self.is_called(3, "你好" * 12)

    def test_empty(self):
        """That is no name: the button is faint and says why."""
        self.rename(2)
        self.hit(*["Backspace"] * 7)
        for text in (), (" ", " "):
            self.hit(*text)
            self.s.settle()
            self.says(lambda: self.hit("Enter"))
            self.says(lambda: self.s.click("dialog", "button:1"))
            self.assertTrue(self.s.shown("dialog"))
        self.hit("Esc")
        self.is_called(2, None)
        self.rename(2)
        self.hit(*["Backspace"] * 6, " ", *"new", " ", "Enter")
        self.is_called(2, "new")

    def test_the_first_name(self):
        """The four that are there at first follow the language, also after a look at their name, and when they get it back."""
        self.rename(2)
        self.hit("Enter")
        self.is_called(2, None)
        self.rename(2)
        self.hit("Backspace", "Enter")
        self.is_called(2, "Cinem")
        self.rename(2)
        self.hit("a", "Enter")
        self.is_called(2, None)
        self.s.cmd("set language zh")
        self.rename(2)
        self.hit(*["Backspace"] * 2, "Enter")
        self.is_called(2, "观影")

    def test_ways_out(self):
        """Whatever closes it: the space keeps its name, and the window gets the keys."""
        for way in (lambda: self.s.click("dialog", "button:0"), lambda: self.s.cmd("close dialog"), lambda: self.hit("Esc"),
                    lambda: self.s.hide("dialog", "away")):
            self.rename(2)
            self.hit(*"abc")
            self.s.settle()
            way()
            self.is_called(2, None)
            self.s.wait(lambda: not self.comp.grab, text="the window has its keys again")
        self.hit("a")
        self.typed("a")

    def test_chinese(self):
        """The pinyin and the words are shown in the field. Return makes text of it first, and Esc forgets it first."""
        self.s.cmd("typing zh")
        self.rename(2)
        self.hit(*["Backspace"] * 6)
        empty = self.looks()
        self.hit(*"nihao")
        self.assertNotEqual(self.looks(), empty)
        self.keep("dialog", "dialog-real-pinyin")
        self.hit("Esc")
        self.assertEqual(self.looks(), empty)
        self.hit(*"nihao", "2", *"ma", " ", "Shift+1")
        self.hit(*"zhong", "Enter")
        self.s.settle()
        self.assertTrue(self.s.shown("dialog"))
        self.hit("Enter")
        self.is_called(2, "拟好吗！zhong")
        self.rename(2)
        self.hit(*"ni", "Esc", "Esc")
        self.is_called(2, "拟好吗！zhong")

    def test_words_in_the_middle(self):
        self.s.cmd("typing zh")
        self.rename(2)
        self.hit("Home", *"ni", "Home", "End", " ", "Delete", "Enter")
        self.is_called(2, "你inema")

    def test_the_keyboard_is_called(self):
        """There is a real one, so the other one comes only for a click on the field. Then both can be used."""
        self.rename(2)
        self.s.pump(0.5)
        self.assertFalse(self.up)
        self.s.click("dialog", "field")
        self.s.wait_shown("keyboard")
        self.key("backspace")
        self.hit("x")
        self.s.settle()
        self.key("y")
        self.s.settle()
        self.hit("Enter")
        self.is_called(2, "Cinemxy")
        self.s.wait_hidden("keyboard")

    def test_starting_anew(self):
        """psl-spaced ends in the middle: the dialog is there again, with what was typed, and the keys still come to it."""
        self.rename(2)
        self.hit("1")
        self.s.settle()
        self.s.again()
        self.s.wait_shown("dialog")
        self.hit("2", "Enter")
        self.is_called(2, "Cinema12")

    def test_locked_in_between(self):
        """There is no PIN, so it opens at once. What was typed before is still there (8.3), and the keys come here again."""
        self.rename(2)
        self.hit("1")
        self.s.settle()
        self.locked_and_open()
        self.hit("2", "Enter")
        self.is_called(2, "Cinema12")

    def test_highlights(self):
        """The field and the buttons, looked at and pressed: a part that was drawn is as if everything had been drawn."""
        self.rename(2)
        self.hit("End")
        plain = self.looks()
        for region in "field", "button:1", "button:0":
            for down in False, True:
                r = self.s.panels["dialog"].regions[region]
                where = ("id", "dialog"), ("region", region), ("x", r.mid[0]), ("y", r.mid[1])
                self.s.look("dialog", region)
                if down:
                    self.s.send("down", *where)
                self.s.settle()
                part = self.s.pixels("dialog")[2]
                self.assertNotEqual(part, plain, region)
                commits = self.s.panels["dialog"].commits
                self.hit("End")
                self.s.wait(lambda: self.s.panels["dialog"].commits > commits, text="everything is drawn")
                self.s.settle()
                self.assertTrue(test_panels.alike(self.s.pixels("dialog")[2], part), region)
                if down:
                    self.s.send("up", *where, ("cancel", 1), ("long", 0))
        self.assertEqual(self.looks(), plain)


class ScreenKeys(Naming, test_keyboard.WithPinyin):
    """With the keys on the screen"""

    def test_a_name(self):
        """They come up with the dialog and go with it. The window behind it has a field as well, but the panel of the spaces has sent
        the keyboard away there. That panel is still open, and the first pinch beside it only closes it (3.4): the keyboard is back with
        the next one (9.8)."""
        self.s.wait_shown("keyboard")  # for the window
        self.unfold()
        self.assertFalse(self.up)
        self.rename(4)
        self.s.wait_shown("keyboard")
        self.key(*["backspace"] * 9)
        self.by_hand("Work 2")
        self.key("enter")
        self.is_called(4, "Work 2")
        self.s.wait_hidden("keyboard")
        self.s.pump(0.6)
        self.assertFalse(self.up)
        self.s.hide("spaces", "outside")
        self.s.pump(0.6)
        self.assertFalse(self.up)
        self.s.tap("app", 300, 200)
        self.comp.say("")
        self.s.wait_shown("keyboard")
        self.key("a")
        self.typed(("a",))

    def test_held(self):
        self.rename(2)
        self.s.wait_shown("keyboard")
        where = self.press("backspace")
        self.s.pump(1.5)
        self.let_go(where)
        self.key("x", "enter")
        self.is_called(2, "x")
        # It ends with the dialog. In the window behind it nothing is deleted.
        self.s.wait_hidden("keyboard")
        self.call()
        self.rename(3)
        where = self.press("backspace")
        self.s.pump(0.3)
        self.s.cmd("close dialog")
        self.s.pump(0.8)
        self.assertTrue(self.up, "it was there before")
        self.let_go(where)
        self.is_called(3, None)
        self.key("backspace")
        self.typed("Backspace")

    def test_only_when_it_is_asked_for(self):
        """Here nothing can be done without a keyboard, so it comes all the same. The field of the window does not keep it."""
        self.comp.leave()
        self.s.cmd("set keyboard asked")
        self.s.wait_hidden("keyboard")
        for field_behind, name in (False, "Workspaces"), (True, "Workspacess"):
            if field_behind:
                self.comp.enter("")
            self.rename(4)
            self.s.wait_shown("keyboard")
            self.key("s")
            self.s.click("dialog", "button:1")
            self.is_called(4, name)
            self.s.wait_hidden("keyboard")
            self.s.pump(0.5)
            self.assertFalse(self.up)
        self.call()
        self.rename(4)
        self.key("backspace", "enter")
        self.is_called(4, "Workspaces")
        self.s.pump(0.5)
        self.assertTrue(self.up, "it was there before")

    def test_locked_in_between(self):
        """The keyboard comes back with the dialog."""
        self.rename(4)
        self.s.wait_shown("keyboard")
        self.key("s")
        self.s.settle()
        self.locked_and_open()
        self.s.wait_shown("keyboard")
        self.key("s", "enter")
        self.is_called(4, "Workspacess")

    def test_starting_anew(self):
        """psl-spaced ends in the middle: the panel, the question and the keys are all there again."""
        self.rename(4)
        self.s.wait_shown("keyboard")
        self.key("s")
        self.s.settle()
        self.s.again()
        self.s.wait_shown("dialog")
        self.s.wait_shown("spaces")
        self.s.wait_shown("keyboard")
        self.s.settle()
        self.assertTrue(self.s.shown("keyboard") and self.s.shown("spaces"), "one has put the other away")
        self.key("s", "enter")
        self.is_called(4, "Workspacess")

    def test_put_away_and_called(self):
        self.rename(4)
        self.s.wait_shown("keyboard")
        self.s.click("keyboard", "hide")
        self.s.wait_hidden("keyboard")
        self.assertTrue(self.s.shown("dialog"))
        self.s.click("dialog", "field")
        self.s.wait_shown("keyboard")
        self.key("s", "enter")
        self.is_called(4, "Workspaces")

    def test_chinese(self):
        self.s.cmd("typing zh")
        self.rename(4)
        self.s.wait_shown("keyboard")
        self.key(*["backspace"] * 9)
        self.quickly(*"nihao")
        self.s.wait_region("keyboard", "key:word-0")
        self.s.settle()
        self.keep("dialog", "dialog-pinyin")
        self.key("word-0")
        self.quickly(*"ma")
        self.key("space")
        self.s.settle()
        # What is still pinyin when the button is pinched is no text yet.
        self.quickly(*"ni")
        self.s.settle()
        self.s.click("dialog", "button:1")
        self.is_called(4, "你好吗")


class AnotherInputMethod(Naming, test_keyboard.WithPinyin):
    """It has the keys of the real keyboard. Those on the screen are ours."""
    taken = True

    def begin(self):
        self.plug("event0", "0003", test_keyboard.LETTERS)
        super().begin()

    def test_a_name(self):
        self.rename(4)
        self.s.wait_shown("keyboard")
        self.key("s", "enter")
        self.is_called(4, "Workspaces")
        self.s.wait_hidden("keyboard")


class Highlights(Spaces, test_panels.Case):
    """What is looked at or pressed is drawn as a part of the panel (5.2), and is as if all of it had been drawn."""

    def test_highlights(self):
        self.unfold()
        self.add()
        self.add()
        self.s.click("spaces", "prev")
        self.still()
        tile = 0x38, 0x3B, 0x2A
        w, _, _ = self.s.pixels("spaces")
        at = [(110 * w + int(self.parts["space:%d" % i].mid[0]) + 40) * 4 for i in (2, 3, 4, 5)]
        self.s.wait(lambda: all(tuple(self.s.pixels("spaces")[2][k:k + 3]) != tile for k in at), 60, "the pictures are ready")
        self.look_and_press("spaces", ["space:1", "space:2", "more:2", "space:3", "next", "close"])
        self.ask(3)
        self.look_and_press("spaces", ["space:2", "delete:3", "keep:3", "space:4"])
        self.s.click("spaces", "next")
        self.still()
        self.look_and_press("spaces", ["add", "space:6", "more:6", "prev"])


class Everything(Case):
    def test_anything(self):
        """Somebody looks, clicks, holds and pulls everywhere, windows come, go and ask something, commands come, and now and then
        a program starts anew. Afterwards every window is in a space that can be reached, and the file says what there is."""
        rnd = random.Random(11)
        ids = "files", "text", "term", "mail"
        for step in range(600):
            shown = [p for p in self.s.panels.values() if p.shown and p.id in ("spaces", "menu", "dialog", "popup")]
            regions = [(p.id, r.name) for p in shown for r in p.regions.values() if r.kind != "area"]
            what, id = rnd.random(), rnd.choice(ids)
            if what < 0.12 or not regions:
                self.s.cmd("open spaces")
            elif what < 0.17:
                self.s.cmd("space " + rnd.choice(("next", "previous", "1", "5", "99")))
            elif what < 0.25:
                if id not in self.s.windows:
                    self.sway.desk(id)
                    self.sway.add("desk-" + id, "psl-" + id)
                self.s.window(id, focus=rnd.randrange(2), min=0, visible=1)
            elif what < 0.28 and id in self.s.windows:
                for con in self.sway.of(id):
                    self.sway.close(con)
                self.s.gone(id)
            elif what < 0.32 and id in self.s.windows:
                self.sway.add("desk-" + id, "psl-" + id, "Save?", self.sway.cons[self.sway.of(id)[0]]["pid"], dialog=True)
            elif what < 0.34:
                self.s.cmd("set environment " + rnd.choice(("none", "night", "lake")))
            elif what < 0.345:
                self.s.again()
            elif what < 0.35:
                self.restart()
            elif what < 0.65:
                self.s.click(*rnd.choice(regions))
            elif what < 0.75:
                self.s.hold(*rnd.choice(regions))
            elif what < 0.85:
                self.s.look(*rnd.choice(regions))
            else:
                panel, region = rnd.choice(regions)
                self.s.drag(panel, region, [(rnd.uniform(-900, 900), 0) for _ in range(rnd.randrange(1, 5))], rnd.choice(("end", "cancel")))
        self.s.cmd("close dialog")
        self.s.cmd("close spaces")
        self.s.pump(1)
        there = self.listed()
        self.assertTrue(1 <= len(there) <= 10 and len(set(there)) == len(there), there)
        self.assertEqual([self.kept("%d.kind" % i) for i in there].count("default"), 1)
        self.assertEqual(self.kept("current"), str(self.s.space))
        self.assertLessEqual({w["space"] for w in self.s.windows.values()}, set(there))
        for id in there:
            self.go(id)
            self.unfold()
            self.assertIn("space:%d" % id, self.parts)


if __name__ == "__main__":
    unittest.main()
