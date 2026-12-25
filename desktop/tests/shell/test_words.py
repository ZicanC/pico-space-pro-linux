#!/usr/bin/env python3
# SPDX-License-Identifier: BSL-1.0
"""What is written in several places and has to say the same everywhere: the keys of a real keyboard (docs/05-shell.md 10.4), which
sway gets from sway-shell.conf and which the settings list (9.9), and the names of the panels. Needs nothing but the sources.

    python3 -B test_words.py     (run.sh runs it)
"""
import glob, os, re, unittest

DESKTOP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAMES = {"$psl": "Super", "Escape": "Esc", "space": "Space", "Left": "←", "Right": "→", "Up": "↑", "Down": "↓", "空格": "Space"}
PANELS = {"home": "library", "shell toggle control": "control", "shell toggle notes": "notes", "shell toggle tasks": "tasks",
          "shell toggle spaces": "spaces"}  # what opens them


def read(name):
    with open(os.path.join(DESKTOP, name), encoding="utf-8") as f:
        return f.read()


def key(text, sep="+"):
    parts = [NAMES.get(k.strip(), k.strip()) for k in text.split(sep)]
    return " + ".join(k.upper() if len(k) == 1 else k for k in parts)


def bound():
    """key -> the command of the shell. Esc is not in the file: the shell binds it while there is a panel."""
    block = re.search(r'^mode "psl-shell" \{\n(.*?)^\}', read("pkgs/psl-desktop/sway-shell.conf"), re.M | re.S).group(1)
    found = re.findall(r"^\tbindsym --no-repeat (\S+) exec psl-spacectl (.+)$", block, re.M)
    keys = {key(k): command for k, command in found}
    hold = read("src/psl-shell/hold.c")
    escape = re.search(r'^#define ESCAPE "--inhibited (\w+)"$', hold, re.M).group(1)
    return {**keys, key(escape): re.search(r'^#define ESCAPE_ON "bindsym .*" ESCAPE " exec psl-spacectl (.*?) \|\|', hold, re.M).group(1)}


def listed():
    """The rows of the settings: (keys, English, Chinese)"""
    rows = []
    for table in re.findall(r"^static const struct shortcut \w+\[\] = \{\n(.*?)^\};", read("src/psl-shell/prefs.c"), re.M | re.S):
        for caps, also, en, zh in re.findall(r'^    \{\{([^}]*)\}, \{([^}]*)\}, "([^"]*)", "([^"]*)"\},$', table, re.M):
            keys = []
            for one in caps, also:
                words = re.findall('"([^"]*)"', one)
                keys += [key(" + ".join(words[:-1] + [last])) for last in (words[-1].split() if words else [])]
            rows.append((keys, en, zh))
        assert len(re.findall(r"^    \{", table, re.M)) == table.count("\n"), "a row that this test cannot read"
    return rows


def promised():
    """The table of the contract"""
    text = read("docs/05-shell.md")
    part = text[text.index("### 10.4 "):text.index("**Esc 平时是应用的。**")]
    keys = []
    for cell in re.findall(r"^\| ([^|]*) \| [^|]* \|$", part, re.M):
        if cell == "键":
            continue
        before = ""
        for one in re.split("[，、]", cell):  # "A + B、C" is A + B and A + C
            before = one.rpartition("+")[0] or before if "+" in one else before
            keys.append(key(one if "+" in one or not before else before + "+" + one))
    return keys


class Keys(unittest.TestCase):
    def test_all_are_listed(self):
        keys, rows = bound(), listed()
        self.assertGreater(len(keys), 15)
        self.assertEqual(sorted(k for row in rows for k in row[0]), sorted(keys), "the settings and sway-shell.conf")
        self.assertEqual(sorted(promised()), sorted(keys), "the contract and sway-shell.conf")

    def test_what_does_the_same_is_one_row(self):
        keys = bound()
        rows = [sorted({keys[k] for k in row[0]}) for row in listed()]
        self.assertEqual(sorted(command for row in rows for command in row), sorted(set(keys.values())))
        self.assertEqual([row for row in rows if len(row) > 1], [["shell space next", "shell space previous"]])


class Panels(unittest.TestCase):
    def test_one_name(self):
        """In the list of the keys, on the button that opens it, in the tip of that and wherever else it is named"""
        keys = bound()
        names = {PANELS[keys[k]]: row[1:] for row in listed() for k in row[0] if keys[k] in PANELS}
        self.assertEqual(set(names), set(PANELS.values()))
        found = 0
        for path in sorted(glob.glob(os.path.join(DESKTOP, "src/psl-shell/*.c"))):
            text = read(path)
            for region, en, zh in re.findall(r'\b(?:ui_tip|ui_tip_above|draw_tile)\([^;]*?"(library|status|notes|tasks|spaces)",[^;]*?T\("([^"]*)", "([^"]*)"\)', text):
                found += 1
                self.assertEqual((en, zh), names["control" if region == "status" else region], os.path.basename(path))
            for en, zh in re.findall(r'"([^"]*)",\s*"([^"]*)"', text):
                for name in names.values():
                    self.assertTrue(zh != name[1] or en == name[0], "%s: %s, %s" % (os.path.basename(path), en, zh))
        self.assertGreater(found, 6)


if __name__ == "__main__":
    unittest.main()
