# SPDX-License-Identifier: BSL-1.0
"""psl-desktop-session start while psl-spaced does not answer (docs/05-shell.md 10.1): with the shell the session begins all
the same, with the old rules it is a failure. psl-spacectl and swaymsg are stand-ins. A few seconds.

    python3 -B test_session.py [-v]        PSL_SESSION and PSL_DESKTOP_LIB: another script than the installed one
"""
import os, subprocess, tempfile, unittest

SESSION = os.environ.get("PSL_SESSION") or "/usr/lib/psl-desktop/psl-desktop-session"
SPACECTL = "#!/bin/sh\nexit 2\n"
SWAYMSG = """#!/bin/sh
echo "$*" >> "$XDG_RUNTIME_DIR/swaymsg.log"
case "$*" in *get_outputs*) echo '[{"name": "HEADLESS-1"}]' ;; esac
"""


class Late(unittest.TestCase):

    def begin(self, shell):
        d = tempfile.TemporaryDirectory(prefix="psl-session-")
        self.addCleanup(d.cleanup)
        os.mkdir(d.name + "/bin")
        for name, text in (("psl-spacectl", SPACECTL), ("swaymsg", SWAYMSG)):
            with open("%s/bin/%s" % (d.name, name), "w") as f:
                f.write(text)
            os.chmod(f.name, 0o755)
        with open(d.name + "/apps.conf", "w"):
            pass
        env = dict(os.environ, PATH=d.name + "/bin:" + os.environ["PATH"], XDG_RUNTIME_DIR=d.name, PSL_DESKTOP_APPS=d.name + "/apps.conf",
                   PSL_DESKTOP_SPACED_WAIT_S="2", PSL_DESKTOP_NOTIFY="0", PSL_SPACED_SHELL=str(int(shell)))
        got = subprocess.run(["bash", SESSION, "start"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
        with open(d.name + "/swaymsg.log") as f:
            return got.returncode, got.stdout, f.read(), os.path.exists(d.name + "/psl-desktop/shell-session")

    def test_with_the_shell(self):
        code, text, sway, session = self.begin(True)
        self.assertEqual(code, 0, text)
        self.assertIn("mode psl-shell", sway)
        self.assertTrue(session)

    def test_with_the_old_rules(self):
        code, text, sway, session = self.begin(False)
        self.assertEqual(code, 1, text)
        self.assertNotIn("psl-shell", sway)
        self.assertFalse(session)


if __name__ == "__main__":
    unittest.main()
