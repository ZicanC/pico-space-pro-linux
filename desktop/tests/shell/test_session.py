# SPDX-License-Identifier: BSL-1.0
"""psl-desktop-session (docs/05-shell.md 8.9, 10.1): the keys that sway is to use, and the start while psl-spaced does not answer.
psl-desktopctl passcode remove (6.9). psl-spacectl, swaymsg, systemctl, id and runuser are stand-ins. A few seconds.

    python3 -B test_session.py [-v]        PSL_SESSION, PSL_DESKTOPCTL and PSL_DESKTOP_LIB: other scripts than the installed ones
"""
import os, shutil, subprocess, tempfile, unittest

SESSION = os.environ.get("PSL_SESSION") or "/usr/lib/psl-desktop/psl-desktop-session"
DESKTOPCTL = os.environ.get("PSL_DESKTOPCTL") or "/usr/bin/psl-desktopctl"
STAND_INS = {
    # answers: whether psl-shell is there; without that file nobody is
    "psl-spacectl": '[ -e "$XDG_RUNTIME_DIR/answers" ] || exit 2\necho OK\n',
    "swaymsg": """case "$*" in *get_outputs*) echo '[{"name": "HEADLESS-1"}]' ;; esac\n""",
    "systemctl": 'case "$*" in *is-enabled*) [ -e "$LOGS/enabled" ] ;; *show*User*) echo somebody ;; esac\n',
    "id": 'case "$1" in -u) [ "$#" = 1 ] && echo "$USER_ID" || echo 4711 ;; -un) echo somebody ;; esac\n',
    "getent": 'echo "somebody:x:4711:4711::$LOGS/home:/bin/sh"\n',
    "runuser": '[ "$1 $2 $3" = "-u somebody --" ] || exit 9\nshift 3; exec env USER_ID=4711 "$@"\n',
}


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


if __name__ == "__main__":
    unittest.main()
