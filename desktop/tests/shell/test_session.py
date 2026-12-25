# SPDX-License-Identifier: BSL-1.0
"""psl-desktop-session (docs/05-shell.md 8.9, 10.1): the keys that sway is to use, and the start while psl-spaced does not answer.
psl-desktopctl passcode remove (6.9). What NetSurf and foot are started with, and how large a display may be (10.3). psl-spacectl,
swaymsg, systemctl, id, runuser, NetSurf and foot are stand-ins. A few seconds.

    python3 -B test_session.py [-v]        PSL_SESSION, PSL_DESKTOPCTL and PSL_DESKTOP_LIB: other scripts than the installed ones
"""
import gettext, os, re, shutil, subprocess, tempfile, unittest

SESSION = os.environ.get("PSL_SESSION") or "/usr/lib/psl-desktop/psl-desktop-session"
DESKTOPCTL = os.environ.get("PSL_DESKTOPCTL") or "/usr/bin/psl-desktopctl"
LIB = os.environ.get("PSL_DESKTOP_LIB") or "/usr/lib/psl-desktop"
STAND_INS = {
    # answers: whether psl-shell is there; without that file nobody is
    "psl-spacectl": '[ -e "$XDG_RUNTIME_DIR/answers" ] || exit 2\necho OK\n',
    "swaymsg": """case "$*" in *get_outputs*) echo '[{"name": "HEADLESS-1"}]' ;; esac\n""",
    "systemctl": 'case "$*" in *is-enabled*) [ -e "$LOGS/enabled" ] ;; *show*User*) echo somebody ;; esac\n',
    "id": 'case "$1" in -u) [ "$#" = 1 ] && echo "$USER_ID" || echo 4711 ;; -un) echo somebody ;; esac\n',
    "getent": 'echo "somebody:x:4711:4711::$LOGS/home:/bin/sh"\n',
    "runuser": '[ "$1 $2 $3" = "-u somebody --" ] || exit 9\nshift 3; exec env USER_ID=4711 "$@"\n',
}

# A program with functions like those of NetSurf: they have the names of those of the C library, and know its own texts only
LIKE_NETSURF = r"""
#include <glib.h>
#include <locale.h>
#include <stdio.h>
#include <string.h>
char *dgettext(const char *domain, const char *text) { (void)domain; return strcmp(text, "Quit") ? (char *)text : "its own word"; }
char *dcgettext(const char *domain, const char *text, int category) { (void)category; return dgettext(domain, text); }
char *gettext(const char *text) { return dgettext(NULL, text); }
int main(void)
{
	setlocale(LC_ALL, "");
	puts(g_dgettext("gtk30", "_Cancel"));
	puts(g_dpgettext("gtk30", "keyboard label\004Space", 15));
	puts(g_dpgettext2("gtk30", "keyboard label", "Space"));
	puts(g_dpgettext("gtk30", "keyboard label|Space", 0));
	puts(g_dpgettext("gtk30", "a context\004nobody", 10));
	puts(g_dpgettext("gtk30", "a context|nobody", 0));
	puts(g_dpgettext("gtk30", "nobody", 0));
	puts(g_dgettext(NULL, "Quit"));
	puts(g_dgettext(NULL, "Resume"));
	return 0;
}
"""


class Case(unittest.TestCase):

    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="psl-session-")
        self.addCleanup(d.cleanup)
        self.dir = d.name
        for name, text in STAND_INS.items():
            self.write("bin/" + name, '#!/bin/sh\necho "$*" >> "$LOGS/%s.log"\n%s' % (name, text))
            os.chmod(self.path("bin/" + name), 0o755)
        self.write("apps.conf")
        self.write("desktop.env", "PSL_SPACED_SHELL=1\n")
        self.env = dict(os.environ, PATH=self.path("bin") + ":" + os.environ["PATH"], LOGS=self.dir, HOME=self.path("home"), USER_ID="1000",
                        XDG_RUNTIME_DIR=self.dir, PSL_DESKTOP_APPS=self.path("apps.conf"), PSL_DESKTOP_ENV=self.path("desktop.env"),
                        PSL_DESKTOP_SPACED_WAIT_S="2", PSL_DESKTOP_NOTIFY="0")
        for name in "XDG_CONFIG_HOME", "PSL_SPACED_SHELL", "SWAYSOCK":
            self.env.pop(name, None)

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text=""):
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        with open(self.path(name), "w") as f:
            f.write(text)

    def log(self, name):
        """What this one was asked for, and forgets it"""
        if not os.path.exists(self.path(name + ".log")):
            return []
        with open(self.path(name + ".log")) as f:
            lines = f.read().splitlines()
        os.unlink(f.name)
        return lines

    def run_script(self, *args, **env):
        done = subprocess.run(["bash", *args], env=dict(self.env, **env), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
        return done.returncode, done.stdout

    def sway(self):
        """The number of a process with this name, that ends with the test"""
        shutil.copy(shutil.which("sleep"), self.path("sway"))
        p = subprocess.Popen([self.path("sway"), "100"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p.pid


class Start(Case):
    """psl-spaced does not answer: with the shell the session begins all the same, with the old rules it is a failure."""

    def begin(self, shell):
        code, text = self.run_script(SESSION, "start", PSL_SPACED_SHELL=str(int(shell)))
        return code, text, "\n".join(self.log("swaymsg")), os.path.exists(self.path("psl-desktop/shell-session"))

    def test_with_the_shell(self):
        code, text, sway, session = self.begin(True)
        self.assertEqual(code, 0, text)
        self.assertIn("mode psl-shell", sway)
        self.assertTrue(session)

    def test_with_the_shell_and_a_pin(self):
        self.write("home/.config/psl-desktop/pin")
        code, text, sway, session = self.begin(True)
        self.assertEqual(code, 0, text)
        self.assertIn("mode psl-shut", sway)
        self.assertNotIn("mode psl-shell", sway)

    def test_with_the_old_rules(self):
        self.write("home/.config/psl-desktop/pin")
        code, text, sway, session = self.begin(False)
        self.assertEqual(code, 1, text)
        self.assertNotIn("mode psl-sh", sway)
        self.assertFalse(session)

    def test_stop(self):
        """sway is as before, whatever the shell has done to it."""
        self.write("psl-desktop/shell-session")
        self.assertEqual(self.run_script(SESSION, "stop")[0], 0)
        self.assertIn("mode default; mouse_warping output; input type:touch events enabled; input type:tablet_tool events enabled", self.log("swaymsg"))


class Keys(Case):
    """sway has just started, or has read its configuration again."""

    def keys(self, mode=None, session=None, pin=False):
        """The mode of the bindings it is told, and None if it is told nothing"""
        pin_file, mode_file = self.path("home/.config/psl-desktop/pin"), self.path("psl-desktop/shell-mode")
        for path in pin_file, mode_file:
            if os.path.exists(path):
                os.unlink(path)
        if pin:
            self.write(pin_file)
        if mode is not None:
            self.write(mode_file, "session %d\nmode %s\nworn none 0 0\nlock_after 5\n" % (session, mode))
        code, text = self.run_script(SESSION, "keys")
        said = self.log("swaymsg")
        self.assertLessEqual(len(said), 1)
        return said[0].partition("mode ")[2] if said else None

    def test_in_the_session(self):
        self.write("psl-desktop/shell-session")
        self.write("answers")
        now, gone = self.sway(), 2 ** 22 + 1  # no process ever has that number
        for mode, session, pin, want in (("open", now, False, "shell"), ("open", now, True, "shell"),
                                         ("shut", now, True, "shut"), ("shut", now, False, "shut"), ("setup", now, False, "shut"),
                                         ("none", now, True, "shut"), ("none", now, False, "shell"),
                                         ("open", gone, True, "shut"), ("shut", gone, True, "shut"),
                                         ("open", gone, False, "shell"), ("shut", gone, False, "shell"),
                                         ("open", os.getpid(), True, "shut"),  # the number belongs to another program now
                                         (None, 0, True, "shut"), (None, 0, False, "shell"), ("what", now, False, "shut")):
            with self.subTest(mode=mode, session={now: "now", gone: "gone"}.get(session), pin=pin):
                self.assertEqual(self.keys(mode, session, pin), "psl-" + want)
                self.assertEqual(self.log("psl-spacectl"), ["pointers"])

    def test_before_the_session(self):
        """Until the session begins there are the keys of the old rules, and those open a terminal."""
        self.write("enabled")
        self.assertEqual(self.keys(pin=True), "psl-shut")
        self.assertEqual(self.keys("open", 2 ** 22 + 1, pin=True), "psl-shut")
        self.assertIsNone(self.keys())
        self.write("desktop.env", "PSL_SPACED_SHELL=0\n")
        self.assertIsNone(self.keys(pin=True), "there is no lock with the old rules")
        self.write("desktop.env", "PSL_SPACED_SHELL=1\n")
        os.unlink(self.path("enabled"))
        self.assertIsNone(self.keys(pin=True), "nobody would come and open it")
        self.assertEqual(self.log("psl-spacectl"), [])


class Passcode(Case):
    """Somebody has forgotten the PIN and comes from a computer."""

    def setUp(self):
        super().setUp()
        self.pin()

    def pin(self):
        for name in "pin", "pin-tries", "shell.conf":
            self.write("home/.config/psl-desktop/" + name)

    def assertRemoved(self):
        self.assertEqual(os.listdir(self.path("home/.config/psl-desktop")), ["shell.conf"])

    def test_remove(self):
        code, text = self.run_script(DESKTOPCTL, "passcode", "remove")
        self.assertEqual(code, 0, text)
        self.assertRemoved()
        self.assertIn("没有回答", text)
        self.log("psl-spacectl")
        self.pin()
        self.write("answers")
        code, text = self.run_script(DESKTOPCTL, "passcode", "remove")
        self.assertEqual(code, 0, text)
        self.assertRemoved()
        self.assertIn("已经开了", text)
        self.assertEqual(self.log("psl-spacectl"), ["shell pin removed"])

    def test_there_is_none(self):
        """The shell is told all the same: the file may have been deleted in another way while it was locked."""
        os.unlink(self.path("home/.config/psl-desktop/pin"))
        self.write("answers")
        code, text = self.run_script(DESKTOPCTL, "passcode", "remove")
        self.assertEqual(code, 0, text)
        self.assertIn("没有设锁屏密码", text)
        self.assertEqual(self.log("psl-spacectl"), ["shell pin removed"])

    def test_root(self):
        """Over the cable it is root, who has neither the files nor a session."""
        self.write("root/.config/psl-desktop/pin")
        code, text = self.run_script(DESKTOPCTL, "passcode", "remove", USER_ID="0", HOME=self.path("root"), XDG_CONFIG_HOME=self.path("root/.config"))
        self.assertEqual(code, 0, text)
        self.assertRemoved()
        self.assertTrue(os.path.exists(self.path("root/.config/psl-desktop/pin")))
        self.assertIn("XDG_RUNTIME_DIR=/run/user/4711", self.log("runuser")[0])

    def test_no_runtime_folder(self):
        self.env.pop("XDG_RUNTIME_DIR")
        code, text = self.run_script(DESKTOPCTL, "passcode", "remove")
        self.assertEqual(code, 0, text)
        self.assertRemoved()

    def test_nothing_else(self):
        """A PIN is not given on the command line."""
        for args in ("set", "1234"), ("1234",), ():
            code, text = self.run_script(DESKTOPCTL, "passcode", *args)
            self.assertEqual(code, 1, text)
            self.assertNotIn("1234", text)
        self.assertTrue(os.path.exists(self.path("home/.config/psl-desktop/pin")))


class Terminal(Case):
    """psl-terminal: foot with a margin, because the corners of a window are round."""
    INI = "home/.config/foot/foot.ini"

    def setUp(self):
        super().setUp()
        self.write("bin/foot", '#!/bin/sh\nfor a; do printf "%s\\n" "$a"; done > "$LOGS/foot.log"\n')
        os.chmod(self.path("bin/foot"), 0o755)

    def terminal(self, *args, **env):
        """What foot is started with"""
        code, text = self.run_script(os.path.join(LIB, "psl-terminal"), *args, **env)
        self.assertEqual((code, text), (0, ""))
        return self.log("foot")

    def test_margin(self):
        """A letter that stands 12 dp from both edges is inside of a corner with a radius of 32 dp (8.4)."""
        margin = "--override=pad=12x12"
        self.assertEqual(self.terminal(), [margin])
        self.assertEqual(self.terminal("--app-id", "psl-top", "-T", "a b", "-e", "top"), [margin, "--app-id", "psl-top", "-T", "a b", "-e", "top"])
        self.assertLess((32 - 12) * 2 ** 0.5, 32)
        for text in "font=monospace:size=9\n", "#pad=0x0\n", "[bell]\nnotify=no\n", "[colors]\npadding=3\n":
            self.write(self.INI, text)
            self.assertEqual(self.terminal("x"), [margin, "x"], text)

    def test_the_user_has_chosen(self):
        for text in "pad=0x0\n", "[main]\n  pad = 4x4 center\nfont=monospace\n":
            self.write(self.INI, text)
            self.assertEqual(self.terminal("-e", "top"), ["-e", "top"], text)
        shutil.move(self.path("home/.config"), self.path("elsewhere"))
        self.assertEqual(self.terminal(XDG_CONFIG_HOME=self.path("elsewhere")), [])


class Browser(Case):
    """psl-browser: NetSurf with a page of this device, a folder for what it downloads, and the words library."""
    DIRS = "home/.config/user-dirs.dirs"

    def setUp(self):
        super().setUp()
        self.write("bin/netsurf-gtk3", '#!/bin/sh\nfor a; do echo "$a"; done > "$LOGS/netsurf.log"\n'
                   'echo "LD_PRELOAD=$LD_PRELOAD GTK_MODULES=$GTK_MODULES" > "$LOGS/words.log"; echo "$NETSURFRES" > "$LOGS/files.log"\n')
        os.chmod(self.path("bin/netsurf-gtk3"), 0o755)
        self.write("data/start/index.html")
        shutil.copy(os.path.join(LIB, "psl-browser"), self.path("psl-browser"))
        os.mkdir(self.path("home"))
        self.env.update(PSL_DESKTOP_LIB=self.dir, PSL_BROWSER_DATA=self.path("data"), LANG="en_US.UTF-8")
        for name in "LANGUAGE", "LC_ALL", "LC_MESSAGES", "LD_PRELOAD", "GTK_MODULES", "NETSURFRES":
            self.env.pop(name, None)

    def browser(self, *addresses, **env):
        """What NetSurf is started with"""
        code, text = self.run_script(self.path("psl-browser"), *addresses, **env)
        self.assertEqual(code, 0, text)
        return self.log("netsurf")

    def args(self, folder):
        return ["--homepage_url=file://" + self.path("data/start/index.html"), "--downloads_directory=" + self.path(folder)]

    def dirs(self):
        with open(self.path(self.DIRS), encoding="utf-8") as f:
            return f.read()

    def test_the_first_time(self):
        for lang, name in ("en_US.UTF-8", "Downloads"), ("zh_CN.UTF-8", "下载"):
            with self.subTest(lang=lang):
                shutil.rmtree(self.path("home"))
                os.mkdir(self.path("home"))
                self.assertEqual(self.browser(LANG=lang), self.args("home/" + name))
                self.assertTrue(os.path.isdir(self.path("home/" + name)))
                self.assertEqual(self.dirs(), 'XDG_DOWNLOAD_DIR="$HOME/%s"\n' % name)

    def test_the_folder_stays_when_the_language_changes(self):
        self.browser(LANG="zh_CN.UTF-8")
        self.assertEqual(self.browser(), self.args("home/下载"))
        os.unlink(self.path(self.DIRS))  # the folder is still there
        self.assertEqual(self.browser(), self.args("home/下载"))
        self.assertEqual(self.dirs(), 'XDG_DOWNLOAD_DIR="$HOME/下载"\n')

    def test_somebody_has_chosen_the_folder(self):
        for line, folder in ('XDG_DOWNLOAD_DIR="$HOME/my things/new"', "home/my things/new"), ('XDG_DOWNLOAD_DIR="%s"' % self.path("disk"), "disk"):
            with self.subTest(line=line):
                text = '# a comment\nXDG_MUSIC_DIR="$HOME/Music"\n%s\n' % line
                self.write(self.DIRS, text)
                self.assertEqual(self.browser(), self.args(folder))
                self.assertTrue(os.path.isdir(self.path(folder)))
                self.assertEqual(self.dirs(), text)

    def test_how_the_folder_is_written(self):
        """In double quotes, as a shell has them: the character after a backslash is meant as it is. xdg-user-dirs writes it so."""
        for value, folder in ((r'"$HOME/my \"new\" things"', 'home/my "new" things'), (r'"$HOME/5% \$ \\ \`x\`"', "home/5% $ \\ `x`"),
                              ("\"$HOME/what's new\"", "home/what's new"), ('"$HOME/"', "home/"), ('"$HOME"', "home"), (' "$HOME/a" # b', "home/a"),
                              # That is not how it is written: as if nothing was said
                              ("$HOME/a", "home/Downloads"), ('"a"', "home/Downloads"), (r'"\$HOME/a"', "home/Downloads"), ('"$HOME/a', "home/Downloads"),
                              ('"$HOMEa/b"', "home/Downloads")):
            with self.subTest(value=value):
                self.write(self.DIRS, "XDG_DOWNLOAD_DIR=%s\n" % value)
                self.assertEqual(self.browser(), self.args(folder))
                self.assertTrue(os.path.isdir(self.path(folder)))

    def test_a_file_of_somebody_else(self):
        """It says nothing about downloads: it is not ours to write into."""
        self.write(self.DIRS, 'XDG_MUSIC_DIR="$HOME/Music"\n')
        self.assertEqual(self.browser(), self.args("home/Downloads"))
        self.assertEqual(self.dirs(), 'XDG_MUSIC_DIR="$HOME/Music"\n')

    def test_a_folder_that_cannot_be_made(self):
        """NetSurf is told nothing about it, and takes the home folder."""
        self.write(self.DIRS, 'XDG_DOWNLOAD_DIR="/dev/null/here"\n')
        self.assertEqual(self.browser(), self.args("")[:1])

    def test_a_full_disk(self):
        """Nothing can be written: no empty file stays, which would say nothing about downloads for ever."""
        self.write("bin/netsurf-gtk3", "#!/bin/sh\n")
        self.run_script("-c", 'trap "" XFSZ; ulimit -f 0; exec bash "$0"', self.path("psl-browser"))
        self.assertEqual(os.listdir(self.path("home/.config")), [])
        self.run_script(self.path("psl-browser"))
        self.assertEqual(self.dirs(), 'XDG_DOWNLOAD_DIR="$HOME/Downloads"\n')

    def test_what_the_user_has_set_in_the_browser(self):
        for path in "home/.config/netsurf/Choices", "home/.netsurf/Choices":
            with self.subTest(path=path):
                self.write(path, "homepage_url:https://example.org/\n")
                self.assertEqual(self.browser(), self.args("home/Downloads")[1:])
                self.write(path, "downloads_directory:/somewhere\n")
                self.assertEqual(self.browser(), self.args("home/Downloads")[:1])
                os.unlink(self.path(path))

    def test_files(self):
        """Those that NetSurf is to find before its own: its list of search engines loads a picture from the network at once."""
        self.browser()
        self.assertEqual(self.log("files"), [self.path("data/netsurf")])
        self.browser(NETSURFRES="/of/the/user")
        self.assertEqual(self.log("files"), ["/of/the/user"])

    def test_an_address(self):
        self.assertEqual(self.browser("https://example.org/a b?c", "file:///x"), self.args("home/Downloads") + ["https://example.org/a b?c", "file:///x"])

    def test_words(self):
        """The library comes first and what was there stays; without it the browser begins all the same."""
        self.assertEqual(self.browser(), self.args("home/Downloads"))
        self.assertEqual(self.log("words"), ["LD_PRELOAD= GTK_MODULES="])
        words = self.path("psl-browser-words.so")
        shutil.copy(os.path.join(LIB, "psl-browser-words.so"), words)
        self.browser()
        self.assertEqual(self.log("words"), ["LD_PRELOAD=%s GTK_MODULES=%s" % (words, words)])
        self.browser(GTK_MODULES="one:two")
        self.assertEqual(self.log("words"), ["LD_PRELOAD=%s GTK_MODULES=%s:one:two" % (words, words)])

    def test_the_words_of_gtk(self):
        """GTK gets its words in spite of NetSurf's functions, and NetSurf its own."""
        self.write("like-netsurf.c", LIKE_NETSURF)
        flags = subprocess.run(["pkg-config", "--cflags", "--libs", "glib-2.0"], check=True, stdout=subprocess.PIPE, text=True).stdout.split()
        subprocess.run(["cc", "-rdynamic", self.path("like-netsurf.c"), "-o", self.path("like-netsurf"), *flags], check=True)
        said = lambda **env: subprocess.run([self.path("like-netsurf")], env=dict(self.env, LANG="zh_CN.UTF-8", LANGUAGE="zh_CN", **env),
                                            check=True, stdout=subprocess.PIPE, text=True).stdout.splitlines()
        self.assertEqual(said()[:2], ["_Cancel", "Space"], "without the library")
        gtk = gettext.translation("gtk30", "/usr/share/locale", ["zh_CN"])
        cancel, space = gtk.gettext("_Cancel"), gtk.pgettext("keyboard label", "Space")
        self.assertNotIn("_Cancel", cancel)
        self.assertNotEqual(space, "Space")
        self.assertEqual(said(LD_PRELOAD=os.path.join(LIB, "psl-browser-words.so")),
                         [cancel, space, space, space, "nobody", "nobody", "nobody", "its own word", "继续"])


class Displays(Case):

    def test_never_too_large(self):
        """What the user gets by pulling is never larger than 2700x1800; a size that was remembered is not either."""
        self.write("bin/swaymsg", """#!/bin/sh
echo "$*" >> "$LOGS/swaymsg.log"
case "$*" in
    create_output) : > "$LOGS/new" ;;
    *get_outputs*) echo "Output HEADLESS-1 'a b'"; [ ! -e "$LOGS/new" ] || echo "Output HEADLESS-2 'a b'" ;;
esac
""")
        for asked, given in (("1280", "720"), "1280x720"), (("4000", "3000"), "2700x1800"), (("2701", "300"), "2700x300"), (("300", "1801"), "300x1800"):
            with self.subTest(asked=asked):
                if os.path.exists(self.path("new")):
                    os.unlink(self.path("new"))
                code, text = self.run_script("-c", '. "$0"; DIR=$LOGS STATE=$LOGS/displays; display_new app "$@"', os.path.join(LIB, "displays.sh"), *asked)
                self.assertEqual((code, text), (0, "HEADLESS-2\n"))
                self.assertEqual([line.split()[4] for line in self.log("swaymsg") if " mode " in line], [given])

    def test_one_below_the_other(self):
        """All begin at the left edge, or the lists of GTK 3 come up beside the window. The highest one has room above the next."""
        self.write("bin/swaymsg", """#!/bin/sh
echo "$*" >> "$LOGS/swaymsg.log"
case "$*" in
    create_output) echo >> "$LOGS/new" ;;
    *get_outputs*) for n in $(seq $(($(cat "$LOGS/new" 2>/dev/null | wc -l) + 1))); do echo "Output HEADLESS-$n 'a b'"; done ;;
esac
""")
        def places():
            return re.findall(r"output (HEADLESS-\d+) (?:mode \S+ )?position (\d+) (\d+)", "\n".join(self.log("swaymsg")))
        self.write("psl-desktop/shell-session")
        for app in "one", "two", "three":
            self.run_script("-c", '. "$0"; DIR=$LOGS/psl-desktop; STATE=$DIR/outputs; display_new "$1" 2700 1800', os.path.join(LIB, "displays.sh"), app)
        made = places()
        self.assertEqual([(name, x) for name, x, _ in made], [("HEADLESS-2", "0"), ("HEADLESS-3", "0"), ("HEADLESS-4", "0")])
        tops = [0] + [int(y) for _, _, y in made]  # the one of the headset is at 0, 0
        self.assertGreater(min(b - a for a, b in zip(tops, tops[1:])), 4000)
        self.run_script(SESSION, "keys")
        self.assertEqual(places(), made, "sway has read its configuration again, and has forgotten where they were")


if __name__ == "__main__":
    unittest.main()
