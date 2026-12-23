# SPDX-License-Identifier: BSL-1.0
"""psl-pinyin: the real program with librime and its real dictionary, asked as psl-shell asks it.

    PSL_PINYIN=/path/to/psl-pinyin PSL_PINYIN_DATA=.../src/psl-pinyin/data python3 -B test_pinyin.py [-v] [name of a test]

Skipped where the program or the dictionary is not installed. Contract: desktop/docs/05-shell.md 9.10.
"""
import json, os, random, resource, select, shutil, signal, stat, string, subprocess, tempfile, time, unittest

EXE = os.environ.get("PSL_PINYIN") or "/usr/lib/psl-desktop/psl-pinyin"
DATA = os.environ.get("PSL_PINYIN_DATA") or "/usr/share/psl/pinyin"
DICTIONARY = "/usr/share/rime-data/build/luna_pinyin.table.bin"

NOTHING = {"taken": True, "commit": "", "input": "", "preedit": "", "cursor": 0, "words": [], "from": 0, "more": False}
NOT_TAKEN = dict(NOTHING, taken=False)

# Names of the keys that are not called what they type
NAMES = {"!": "exclam", "@": "at", "#": "numbersign", "$": "dollar", "%": "percent", "^": "asciicircum", "&": "ampersand",
         "*": "asterisk", "(": "parenleft", ")": "parenright", "~": "asciitilde", "`": "grave", "_": "underscore", "-": "minus",
         "/": "slash", ":": "colon", ";": "semicolon", "'": "apostrophe", '"': "quotedbl", "?": "question", "[": "bracketleft",
         "]": "bracketright", "{": "braceleft", "}": "braceright", "=": "equal", "+": "plus", "<": "less", ">": "greater",
         "\\": "backslash", "|": "bar", ",": "comma", ".": "period", " ": "space", "\n": "Return", "\b": "BackSpace"}
MARKS = {",": "，", ".": "。", "?": "？", "!": "！", ":": "：", ";": "；", "(": "（", ")": "）", "\\": "、", "<": "《", ">": "》",
         "[": "【", "]": "】", "^": "……", "_": "——", "$": "￥", "`": "·"}
# Every syllable there is, and some that are not
SYLLABLES = [a + b for a in string.ascii_lowercase for b in
             "a ai an ang ao e ei en eng i ian iang iao ie in ing iu o ong ou u uan uang ui un uo".split() + [""]]


def setUpModule():
    if not os.path.exists(EXE) or not os.path.exists(DICTIONARY):
        raise unittest.SkipTest("needs psl-pinyin and the packages librime and rime-luna-pinyin")


class Pinyin:
    """A running psl-pinyin"""

    def __init__(self, home, before=None, **env):
        """before: what is done in its process before it begins"""
        self.env = {"PATH": os.environ["PATH"], "HOME": home, "XDG_RUNTIME_DIR": os.path.join(home, "run"),
                    "PSL_PINYIN_DATA": DATA, **env}
        self.env = {k: v for k, v in self.env.items() if v is not None}
        self.err = tempfile.TemporaryFile()
        self.buf = b""
        self.p = subprocess.Popen([EXE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, env=self.env, bufsize=0,
                                  preexec_fn=before)

    def line(self, timeout=20):
        """The next line it writes, None: the end"""
        end = time.monotonic() + timeout
        while b"\n" not in self.buf:
            if not select.select([self.p.stdout], [], [], max(0, end - time.monotonic()))[0]:
                raise AssertionError("no answer")
            more = os.read(self.p.stdout.fileno(), 65536)
            if not more:
                if self.buf:
                    raise AssertionError("half a line: %r" % self.buf)
                return None
            self.buf += more
        line, _, self.buf = self.buf.partition(b"\n")
        return line

    def answer(self):
        line = self.line()
        if line is None:
            raise AssertionError("it has ended with %s" % self.p.wait(10))
        a = json.loads(line.decode())  # strict: neither the UTF-8 nor the JSON may be wrong
        if a != {"ready": True} and list(a) != list(NOTHING):
            raise AssertionError("not an answer: %r" % a)
        return a

    def ready(self):
        if self.answer() != {"ready": True}:
            raise AssertionError("not ready")
        return self

    def write(self, data):
        self.p.stdin.write(data)

    def ask(self, *requests):
        """Sends requests one after the other, returns the last answer"""
        for r in requests:
            self.write(r.encode() + b"\n")
            a = self.answer()
        return a

    def type(self, text):
        """Presses the keys of a US keyboard that write this"""
        return self.ask(*("key " + NAMES.get(c, c) + (" shift" if c.isupper() else "") for c in text))

    def written(self, text):
        """What there is in a text field after these keys: the application gets the keys that are not taken"""
        out = ""
        for c in text:
            a = self.type(c)
            out += a["commit"]
            if not a["taken"]:
                out = out[:-1] if c == "\b" else out + c
        return out

    def words(self, pinyin, n=9):
        self.ask("clear")
        self.type(pinyin)
        words = self.ask("words 0 %d" % n)["words"]
        self.ask("clear")
        return words

    def errors(self):
        self.err.seek(0)
        return self.err.read().decode()

    def end(self):
        """Closes its input and returns the exit status"""
        self.p.stdin.close()
        rc = self.p.wait(10)
        self.p.stdout.close()
        return rc


class Case(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="psl-pinyin-test-")
        os.mkdir(os.path.join(self.home, "run"), 0o700)
        self.addCleanup(self.remove, self.home)
        self.folder = os.path.join(self.home, ".local/share/psl-pinyin")

    def remove(self, path):
        for d, _, _ in os.walk(path):
            os.chmod(d, 0o700)
        shutil.rmtree(path)

    def start(self, **options):
        p = Pinyin(self.home, **options)
        self.addCleanup(self.stop, p)
        return p

    def stop(self, p):
        if p.p.poll() is None:
            p.p.kill()
            p.p.wait()
        for f in (p.p.stdin, p.p.stdout, p.err):
            f.close()

    def restart(self, p):
        self.assertEqual(p.end(), 0)
        self.assertEqual(p.errors(), "")
        return self.start().ready()

    def pick(self, word):
        return self.p.ask("pick %d" % self.p.ask("words 0 100")["words"].index(word))


class Protocol(Case):
    def test_answer(self):
        p = self.start().ready()
        a = p.type("nihao")
        self.assertEqual((a["taken"], a["words"][0], len(a["words"])), (True, "你好", 9))
        p.write(b"words 0 3\n")  # the example of the document
        self.assertEqual(p.line().decode(), '{"taken":true,"commit":"","input":"nihao","preedit":"ni hao","cursor":6,'
                                            '"words":["你好","逆号","拟好"],"from":0,"more":true}')
        self.assertEqual(p.ask("clear"), NOTHING)
        self.assertEqual(p.ask("clear"), NOTHING)

    def test_early_requests(self):
        """What is typed while it starts is not lost and not mixed up"""
        p = self.start()
        p.write(b"".join(b"key %c\n" % c for c in b"nihao") + b"key space\nkey w\nkey o\npick 0\n")
        p.ready()
        got = [p.answer() for _ in range(9)]
        self.assertEqual([a["input"] for a in got], ["n", "ni", "nih", "niha", "nihao", "", "w", "wo", ""])
        self.assertEqual([a["commit"] for a in got], ["", "", "", "", "", "你好", "", "", "我"])

    def test_nonsense(self):
        """Always one answer, and nothing changes"""
        p = self.start().ready()
        before = dict(p.type("nihao"), taken=False)
        for line in ("", " ", "foo", "key", "key ", "key nothing", "key a b", "key a shift ctrl x", "key a shift shift", "KEY a",
                     "key a alt", "pick", "pick x", "pick -1", "pick 1 2", "pick 99999", "pick 99999999999999999999", "pick 0x1",
                     "words", "words 1", "words 1 2 3", "words -1 5", "words a b", "clear all", "ascii", "ascii 2", "ascii x",
                     "ascii 0 1", "key a\r", "pick 0\t", "ready", "{}", "你好", "key 你", "key a\0", "key a" + " " * 300,
                     "pick 4294967296", "words 4294967296 9", "ascii 4294967296"):
            with self.subTest(line):
                self.assertEqual(p.ask(line), before)
        self.assertEqual(p.type(" ")["commit"], "你好")

    def test_escapes(self):
        """A word with the characters that JSON does not take as they are"""
        data = os.path.join(self.home, "data")
        shutil.copytree(DATA, data)
        with open(os.path.join(data, "opencc/psl_pinyin.txt"), "a") as f:
            f.write("你好\t\"\\\x1f\n")
        self.assertEqual(self.start(PSL_PINYIN_DATA=data).ready().words("nihao")[0], "\"\\\x1f")

    def test_any_bytes(self):
        p = self.start().ready()
        r = random.Random(5)
        lines = [bytes(r.choice(b"\0\1\t\r \"\\'aek09\x7f\x80\xc3\xe4\xff") for _ in range(r.randrange(40))) for _ in range(300)]
        lines += [b"key " + bytes([c]) for c in range(256) if c != 10]
        lines += [b"x" * n for n in (254, 255, 256, 257, 4095, 4096, 4097, 3000000)]
        lines += [b"key " + b"a" * 300, b"pick " + b"0" * 300, b"words " + b" " * 300 + b"0 5", b"key a\0", b"key a" + b" " * 300]
        for line in lines:
            p.write(line + b"\n")
            p.answer()
        p.ask("clear", "ascii 0")
        self.assertEqual(p.type("nihao ")["commit"], "你好")
        self.assertEqual(p.errors(), "")

    def test_random_requests(self):
        """Whatever comes: the answers hold together"""
        p = self.start().ready()
        r = random.Random(7)
        keys = list(string.ascii_letters + string.digits) + list(NAMES.values()) + \
            "Left Right Up Down Home End Page_Up Page_Down Delete Escape Tab F5 Shift_L KP_1 KP_Enter KP_Decimal eacute".split()
        for _ in range(4000):
            x = r.random()
            line = "key " + r.choice("aeiounghzscdbty" if x < 0.45 else keys) if x < 0.9 else \
                r.choice(("pick %d" % r.randrange(30), "words %d %d" % (r.randrange(60), r.randrange(130)), "clear",
                          "ascii %d" % (r.random() < 0.3), "key a ctrl", "key b shift"))
            a = p.ask(line)
            with self.subTest(line, answer=a):
                self.assertEqual(not a["input"], not a["preedit"])
                self.assertLessEqual(a["cursor"], len(a["preedit"].encode()))
                a["preedit"].encode()[:a["cursor"]].decode()  # not in the middle of a character
                self.assertLessEqual(len(a["words"]), 100)
                self.assertEqual(len(a["words"]), len(set(a["words"])))
                if not a["input"]:
                    self.assertEqual((a["words"], a["more"]), ([], False))
                if a["more"]:
                    self.assertTrue(a["words"] or line.endswith(" 0"))
        self.assertEqual(p.errors(), "")

    def test_end(self):
        p = self.start().ready()
        p.type("niha")
        p.write(b"key o")  # not a line
        t = time.monotonic()
        p.p.stdin.close()
        self.assertIsNone(p.line())
        self.assertEqual(p.end(), 0)
        self.assertLess(time.monotonic() - t, 2)
        self.assertEqual(p.errors(), "")
        p = self.start()  # at once
        self.assertEqual(p.end(), 0)

    def test_nobody_listens(self):
        p = self.start().ready()
        p.p.stdout.close()
        try:
            for _ in range(100):
                p.write(b"key a\n")
                time.sleep(0.01)
        except BrokenPipeError:
            pass
        self.assertEqual(p.p.wait(10), 0)


class Keys(Case):
    def setUp(self):
        super().setUp()
        self.p = self.start().ready()

    def test_space(self):
        self.assertEqual(self.p.type("nihao "), dict(NOTHING, commit="你好"))
        self.assertEqual(self.p.type(" "), NOT_TAKEN)
        self.assertEqual(self.p.type("v "), dict(NOTHING, commit="v"))  # no word begins like this

    def test_return(self):
        for key in ("Return", "KP_Enter"):
            self.p.type("nihao")
            self.assertEqual(self.p.ask("key " + key), dict(NOTHING, commit="nihao"))
            self.assertEqual(self.p.ask("key " + key), NOT_TAKEN)
        self.p.type("xi'an")
        self.assertEqual(self.p.ask("key Return")["commit"], "xi'an")

    def test_nothing_behind_the_cursor_is_lost(self):
        for key in "key Return", "key KP_Enter", "ascii 1":
            self.p.type("nihao")
            self.assertEqual(self.p.ask(*["key Left"] * 3, key), dict(NOTHING, commit="nihao"))
        self.p.ask("ascii 0")
        self.p.type("vnihao")
        self.assertEqual(self.p.ask("key Home", "key Right", "key space")["commit"], "vnihao")
        self.p.type("nivhao")
        self.assertEqual(self.p.ask(*["key Left"] * 3, "key comma")["commit"], "你vhao，")

    def test_backspace(self):
        self.p.type("nihao")
        for left in ("niha", "nih", "ni", "n", ""):
            a = self.p.ask("key BackSpace")
            self.assertEqual((a["taken"], a["input"], a["commit"]), (True, left, ""))
        self.assertEqual(a, NOTHING)
        self.assertEqual(self.p.ask("key BackSpace"), NOT_TAKEN)

    def test_escape(self):
        self.p.type("nihao")
        self.assertEqual(self.p.ask("key Escape"), NOTHING)
        self.assertEqual(self.p.ask("key Escape"), NOT_TAKEN)
        self.p.type("zhongguoren")
        self.pick("中国")
        self.assertEqual(self.p.ask("key Escape"), NOTHING)  # with the word that has been chosen already

    def test_cursor(self):
        """Letter by letter, it stops at both ends; the words are those of what is before it"""
        self.p.type("nihao")
        places = []
        for key in ["Left"] * 6 + ["Right"] * 7:
            a = self.p.ask("key " + key)
            self.assertTrue(a["taken"])
            places.append(a["preedit"].encode()[:a["cursor"]].decode().replace(" ", ""))
        self.assertEqual(places, ["niha", "nih", "ni", "n", "", "", "n", "ni", "nih", "niha", "nihao", "nihao", "nihao"])
        self.assertEqual(self.p.ask("key Home")["cursor"], 0)
        self.assertEqual(self.p.ask("key Delete")["input"], "ihao")
        self.assertEqual(self.p.type("n")["input"], "nihao")
        a = self.p.type("n")
        self.assertEqual((a["input"], a["preedit"][:a["cursor"]].replace(" ", "")), ("nnihao", "nn"))
        self.assertEqual(self.p.ask("key BackSpace")["input"], "nihao")
        self.assertEqual(self.p.ask("key End")["words"][0], "你好")
        self.p.ask("clear")
        for key in "Left Right Home End Delete Up Down Page_Up Page_Down Tab".split():
            self.assertEqual(self.p.ask("key " + key), NOT_TAKEN)

    def test_apostrophe(self):
        """Between two syllables it separates them"""
        self.assertEqual(self.p.type("xian")["words"][0], "先")
        self.p.ask("clear")
        a = self.p.type("xi'an")
        self.assertEqual((a["words"][0], a["input"]), ("西安", "xi'an"))
        self.p.ask("clear")
        self.assertEqual(self.p.type("'")["commit"], "‘")

    def test_apostrophe_that_separates_nothing(self):
        """A second one, one in front, and one whose syllable has been deleted"""
        a = self.p.type("xi''an")
        self.assertEqual((a["commit"], a["input"], a["words"][0]), ("", "xi'an", "西安"))
        self.p.ask("clear")
        before = self.p.type("nihao")
        self.assertEqual(self.p.ask("key Home", "key apostrophe"), dict(before, cursor=0))
        self.p.ask("clear")
        self.p.type("xi'an")
        a = self.p.ask("key Home", "key Delete", "key Delete")
        self.assertEqual((a["input"], a["cursor"], a["words"][0]), ("an", 0, "按"))

    def test_umlaut(self):
        a = self.p.type("nvhai")
        self.assertEqual((a["preedit"], a["cursor"], a["words"][0]), ("nü hai", 7, "女孩"))
        for pinyin, preedit, word in (("lvse", "lü se", "绿色"), ("lve", "lüe", "略"), ("lue", "lüe", "略"), ("jvzi", "ju zi", "句子"),
                                      ("nver", "nü er", "女儿"), ("quan", "quan", "全")):
            self.p.ask("clear")
            a = self.p.type(pinyin)
            self.assertEqual((a["preedit"], a["words"][0]), (preedit, word))

    def test_digits(self):
        """They choose from the words that are shown"""
        for i in range(9):
            words = self.p.words("shi")  # others every time: it learns
            self.assertEqual(self.p.type("shi%d" % (i + 1)), dict(NOTHING, commit=words[i]))
        self.p.type("shi")
        five = self.p.ask("words 5 5")
        for key in "6", "9", "0", "KP_9":  # there are five
            self.assertEqual(self.p.ask("key " + key), five)
        self.assertEqual(self.p.ask("key KP_3")["commit"], five["words"][2])
        words = self.p.words("shi", 10)
        self.p.type("shi")
        self.p.ask("words 0 10")
        self.assertEqual(self.p.type("0")["commit"], words[9])
        self.assertEqual(self.p.written("1 2"), "1 2")
        self.assertEqual(self.p.written("v1"), "v1")  # nothing to choose from

    def test_pages(self):
        self.p.type("shi")
        first = self.p.ask("words 0 5")
        for back, on in (("minus", "equal"), ("Up", "Down"), ("Page_Up", "Page_Down"), ("Prior", "Next")):
            self.assertEqual(self.p.ask("key " + back), first)  # there is nothing before it
            second = self.p.ask("key " + on)
            self.assertEqual((second["taken"], second["from"], second["input"]), (True, 5, "shi"))
            self.assertFalse(set(first["words"]) & set(second["words"]))
            self.assertEqual(self.p.ask("key " + on)["from"], 10)
            self.assertEqual(self.p.ask("key " + back), second)
            self.assertEqual(self.p.ask("key " + back), first)
        while True:
            a = self.p.ask("key equal")
            if not a["more"]:
                break
        self.assertTrue(a["words"])
        self.assertEqual(self.p.ask("key equal"), a)
        self.p.ask("words 3 5")
        self.assertEqual(self.p.ask("key minus"), first)
        # Space and a mark take the first word that is shown
        self.assertEqual(self.p.ask("key equal", "key comma")["commit"], second["words"][0] + "，")
        words = self.p.words("shi")
        self.p.type("shi")
        self.assertEqual(self.p.ask("words 5 4", "key space")["commit"], words[5])

    def test_other_text(self):
        """Capitals and signs without a Chinese form settle the words before them, then the shell writes them"""
        for c in "AZ#%&*+/@{|}~":
            with self.subTest(c):
                self.assertEqual(self.p.type(c), NOT_TAKEN)
                self.p.type("nihao")
                self.assertEqual(self.p.type(c), dict(NOT_TAKEN, commit="你好"))
        self.assertEqual(self.p.ask("key n", "key i", "key a shift"), dict(NOT_TAKEN, commit="你"))
        self.assertEqual(self.p.written("-=~nihao/+"), "-=~你好/+")

    def test_keys_that_write_nothing(self):
        before = dict(self.p.type("nihao"), taken=False)
        for key in "Tab F5 Shift_L Control_L Super_L Caps_Lock Menu Insert".split() + ["a ctrl", "space ctrl", "BackSpace ctrl",
                                                                                       "A shift ctrl", "Left ctrl"]:
            self.assertEqual(self.p.ask("key " + key), before, key)

    def test_marks(self):
        for c, mark in MARKS.items():
            with self.subTest(c):
                self.assertEqual(self.p.type(c), dict(NOTHING, commit=mark))
                self.p.type("nihao")
                self.assertEqual(self.p.type(c), dict(NOTHING, commit="你好" + mark))
        self.assertEqual(self.p.ask("key question shift")["commit"], "？")

    def test_marks_settle_everything(self):
        """Also what is left after a choice, and letters that are no pinyin"""
        self.p.type("zhongguoren")
        self.pick("中")
        self.assertEqual(self.p.type("?")["commit"], "中国人？")
        self.assertEqual(self.p.written("nihaov,"), "你好v，")

    def test_quotes(self):
        """In pairs, each kind for itself"""
        self.assertEqual(self.p.written("\"nihao\"'ni '"), "“你好”‘你’")
        self.assertEqual(self.p.written("\"'\"'"), "“‘”’")
        self.assertEqual(self.p.written("\"\b\"\"\b\""), "“”")  # what is deleted at once does not count
        self.assertEqual(self.p.written("\"ni \b\""), "“”")  # but only at once
        self.assertEqual(self.p.written("\""), "“")
        self.p.ask("clear")  # another text field
        self.assertEqual(self.p.written("\""), "“")
        self.p.ask("clear", "key BackSpace")
        self.assertEqual(self.p.written("\""), "“")
        self.p.ask("key Shift_L", "key BackSpace")
        self.assertEqual(self.p.written("\""), "“")

    def test_after_a_digit(self):
        """A point or colon in a number"""
        self.assertEqual(self.p.written("3.14, 12:30."), "3.14， 12:30.")
        self.assertEqual(self.p.written("ni.a: 3 ."), "你。啊： 3 。")
        self.assertEqual(self.p.written("5\b."), "。")
        self.assertEqual(self.p.written("5ni."), "5你。")
        self.assertEqual(self.p.ask("key 5", "key Shift_L", "key colon shift"), NOT_TAKEN)  # as a real keyboard sends it
        self.assertEqual(self.p.ask("key 5", "key v ctrl", "key period")["commit"], "。")
        self.assertEqual(self.p.ask("key 5", "clear", "key period")["commit"], "。")  # another text field

    def test_ascii(self):
        self.p.type("nihao")
        self.assertEqual(self.p.ask("ascii 1"), dict(NOTHING, commit="nihao"))
        for c in "a,\"1 \b\n":
            self.assertEqual(self.p.type(c), NOT_TAKEN)
        self.assertEqual(self.p.ask("ascii 1"), NOTHING)
        self.assertEqual(self.p.ask("ascii 0"), NOTHING)
        self.assertEqual(self.p.type("nihao ")["commit"], "你好")

    def test_english_in_between(self):
        """What was typed before it is not what comes right before the next key"""
        for keys, last, mark in ("5", "period", "。"), ('"', "quotedbl", "”"):
            self.p.ask("clear")
            self.p.type(keys)
            back = ["key BackSpace"] * (last == "quotedbl")
            self.assertEqual(self.p.ask("ascii 1", "key k", "ascii 0", *back, "key " + last)["commit"], mark)

    def test_long(self):
        """A key that is stuck: it stops at a hundred letters, and every answer comes soon"""
        for c in "s", "zh", "women":
            slowest = 0
            for i in range(300):
                t = time.monotonic()
                a = self.p.type(c[i % len(c)])
                slowest = max(slowest, time.monotonic() - t)
                self.assertTrue(a["taken"])
            self.assertEqual(a["input"], (c * 100)[:100])
            self.assertLess(slowest, 1)
            self.assertEqual(self.p.ask("key BackSpace")["input"], (c * 100)[:99])
            self.assertTrue(self.p.type(",")["commit"].endswith("，"))


class Words(Case):
    def setUp(self):
        super().setUp()
        self.p = self.start().ready()

    def test_window(self):
        """Part by part or all at once, it is the same list"""
        self.p.type("shi")
        whole, a = [], {"more": True}
        while a["more"]:
            a = self.p.ask("words %d 100" % len(whole))
            self.assertEqual((a["taken"], a["from"], a["input"]), (True, len(whole), "shi"))
            whole += a["words"]
        self.assertGreater(len(whole), 200)
        self.assertEqual(len(whole), len(set(whole)))
        for start, count in ((0, 1), (0, 9), (7, 5), (90, 100), (len(whole) - 3, 3), (len(whole) - 3, 9)):
            a = self.p.ask("words %d %d" % (start, count))
            self.assertEqual((a["words"], a["more"]), (whole[start:start + count], start + count < len(whole)))
        self.assertEqual(len(self.p.ask("words 0 5000")["words"]), 100)
        self.assertEqual(self.p.ask("words 5000 9"), dict(a, words=[], **{"from": 5000, "more": False}))
        a = self.p.ask("words 0 0")
        self.assertEqual((a["words"], a["more"]), ([], True))

    def test_window_begins_again(self):
        """With other pinyin at the first word, as many as before; when all is settled or dropped, and only then, at nine"""
        def window(a):
            return a["from"], len(a["words"])

        self.assertEqual(self.p.ask("words 0 5"), NOTHING)  # also before the first letter
        self.assertEqual(window(self.p.type("shi")), (0, 5))
        for request, count in (("key h", 5), ("key BackSpace", 5), ("key Left", 5), ("key End", 5)):
            self.p.ask("words 5 5")
            self.assertEqual(window(self.p.ask(request)), (0, count), request)
        for request in "clear", "key space", "pick 3", "key Escape", "key comma", "ascii 0":
            self.p.ask("words 5 5")
            self.assertEqual(self.p.ask(request)["words"], [])
            self.assertEqual(window(self.p.type("shi")), (0, 9), request)
        self.p.ask("clear")
        for request, count in (("key Tab", 5), ("key BackSpace", 5), ("key 1", 5), ("key comma", 5), ("pick 0", 5), ("ascii 0", 5),
                               ("nonsense", 5), ("clear", 9)):  # while nothing is being typed
            self.p.ask("words 0 5")
            self.p.ask(request)
            self.assertEqual(window(self.p.type("shi")), (0, count), request)
            self.p.ask("clear")
        self.p.type("zhongguoren")
        words = self.p.ask("words 0 100")["words"]
        self.p.ask("words 1 5")
        a = self.p.ask("pick %d" % words.index("中国"))
        self.assertEqual((a["preedit"], window(a)), ("中国ren", (0, 5)))

    def test_pick(self):
        """By its number in the whole list, wherever the window is"""
        far = self.p.words("shi", 100)[70]
        self.p.type("shi")
        self.assertEqual(self.p.ask("pick 70"), dict(NOTHING, commit=far))
        self.assertEqual(self.p.ask("pick 0"), NOT_TAKEN)

    def test_pick_parts(self):
        """Of a word at a time; what has been chosen stands in front of what is left"""
        self.p.type("zhongguoren")
        a = self.pick("中国")
        self.assertEqual((a["commit"], a["preedit"], a["cursor"], a["input"]), ("", "中国ren", 9, "zhongguoren"))
        self.assertEqual(a["words"][0], "人")
        b = self.p.ask("key BackSpace")  # the choice is taken back first
        self.assertEqual((b["input"], b["words"][0]), ("zhongguoren", "中国人"))
        self.pick("中国")
        self.assertEqual(self.p.ask("key Return"), dict(NOTHING, commit="中国ren"))
        self.p.type("zhongguoren")
        self.pick("中国")
        self.assertEqual(self.pick("仁"), dict(NOTHING, commit="中国仁"))

    def test_rare_characters(self):
        """Those that the font of the system does not have are left out, and do not count"""
        for pinyin, rare in ("hei", ["𬭶"]), ("lu", ["𫘧", "𬬻"]):
            self.p.type(pinyin)
            words = self.p.ask("words 0 100")["words"] + self.p.ask("words 100 100")["words"]
            self.assertEqual([w for w in words if max(w) > "\uffff"], rare)
            self.assertEqual(self.p.ask("pick %d" % words.index(rare[-1]))["commit"], rare[-1])

    def test_sentences(self):
        for pinyin, first in (("nihao", "你好"), ("zhongguo", "中国"), ("woxiangqubeijing", "我想去北京"), ("women", "我们"),
                              ("jintiantianqizenmeyang", "今天天气怎么样"), ("mingtianxiawusandiankaihui", "明天下午三点开会"),
                              ("qingbangwodakaizhegewenjian", "请帮我打开这个文件"), ("wangluolianjieshibai", "网络连接失败"),
                              ("womenxuyaochongxinkaolvzhegewenti", "我们需要重新考虑这个问题"), ("nh", "你会"), ("zhg", "中国"),
                              ("shijian", "时间"), ("xiexie", "谢谢"), ("meiguanxi", "没关系"), ("dayin", "打印")):
            with self.subTest(pinyin):
                self.assertIn(first, self.p.words(pinyin, 2 if len(pinyin) < 4 else 1))

    def test_simplified(self):
        """No word in its traditional form near the front, for any syllable"""
        old = "裏麼說這們個來時對開關線麵麪餘託蒐陞祕儘釐諮襬妳牠甚為爲會樣見長門問間難過還進後從東車學覺當點電話請讓給國園圖書買賣馬鳥魚"
        for pinyin in SYLLABLES:
            self.assertFalse([w for w in self.p.words(pinyin, 20) if set(w) & set(old)], pinyin)
        self.assertEqual(self.p.words("tamen", 3), ["他们", "它们", "她们"])
        self.assertEqual(self.p.words("shenme", 1), ["什么"])
        self.assertNotIn("甚么", self.p.words("shenme", 20))
        # A character of the dictionary becomes one simplified form, not all that there are
        for form, pinyin in zip("妳牠於陞祕蒐缐麺馀讬侭㓰谘䙓", "ni ta yu sheng mi sou xian mian yu tuo jin hua zi bai".split()):
            self.assertNotIn(form, self.p.words(pinyin, 20))
        self.assertNotIn("釐", self.p.words("li", 40))
        self.assertNotIn("麽", self.p.words("me", 3))
        # Some characters stay as they are in some words
        for pinyin, word in ("qiankun", "乾坤"), ("qianlong", "乾隆"), ("dianfu", "颠覆"), ("liaowang", "瞭望"):
            self.assertIn(word, self.p.words(pinyin))


class Learning(Case):
    """What is chosen comes first the next time, also after a restart"""
    RARE = "拟好"  # nihao

    def setUp(self):
        super().setUp()
        self.p = self.start().ready()

    def choose(self, pinyin, word):
        self.p.type(pinyin)
        self.assertEqual(self.pick(word)["commit"], word)

    def files(self):
        return sorted(os.path.join(d, f) for d, _, names in os.walk(self.home) for f in names)

    def test_word(self):
        self.assertGreater(self.p.words("nihao").index(self.RARE), 0)
        self.choose("nihao", self.RARE)
        self.assertEqual(self.p.words("nihao")[0], self.RARE)
        self.p = self.restart(self.p)
        self.assertEqual(self.p.words("nihao")[0], self.RARE)
        for _ in range(3):
            self.choose("nihao", "你好")
        self.p = self.restart(self.p)
        self.assertEqual(self.p.words("nihao")[0], "你好")

    def test_new_word(self):
        """One that is not in the dictionary, put together by hand"""
        self.assertNotIn("诗酒猫", self.p.words("shijiumao", 100))
        for _ in range(2):
            self.p.type("shijiumao")
            for c in "诗酒猫":
                a = self.pick(c)
            self.assertEqual(a["commit"], "诗酒猫")
        self.p = self.restart(self.p)
        self.assertEqual(self.p.words("shijiumao")[0], "诗酒猫")

    def test_forgets_what_is_deleted(self):
        """Backspace right after a word: it was the wrong one"""
        for keys in ["key BackSpace"], ["key Shift_L", "key BackSpace shift"]:
            self.choose("nihao", self.RARE)
            self.assertEqual(self.p.ask(*keys), NOT_TAKEN)
            self.assertEqual(self.p.words("nihao")[0], "你好")

    def test_keeps_what_is_not_deleted(self):
        """Backspace takes back what was typed after the word"""
        for pinyin, requests in (("nihao", ["key space", "key 5"]), ("shijian", ["key space", "key comma"]), ("yisi", ["key comma"]),
                                 ("gongli", ["key plus"]), ("xingshi", ["key space", "key Left"]), ("daoli", ["key space", "clear"])):
            word = self.p.words(pinyin)[2]
            self.p.type(pinyin)
            self.p.ask("words 2 1", *requests, "key BackSpace")
            self.assertEqual(self.p.words(pinyin)[0], word, requests)

    def test_killed(self):
        """It may be ended at any time; the database stays whole"""
        for _ in range(5):
            self.choose("nihao", self.RARE)
            self.choose("women", "我们")
            self.p.p.kill()
            self.p.p.wait()
            self.p = self.start().ready()
            self.assertEqual(self.p.words("nihao")[0], self.RARE)
        self.assertEqual(self.p.errors(), "")

    def test_private(self):
        """Nobody else can read what has been learned, and nothing else is written anywhere"""
        self.choose("nihao", self.RARE)
        self.p = self.restart(self.p)
        self.p.type("shuomeimima\n")
        self.assertEqual(os.listdir(os.path.join(self.home, "run")), [])  # also while it runs
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)
        for f in self.files():
            self.assertTrue(f.startswith(self.folder + "/"), f)
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode) & 0o077, 0, f)
            self.assertNotIn("LOG", f)
        self.assertFalse([f for f in os.listdir("/tmp") if f.startswith("rime.psl-pinyin")])
        self.assertEqual(self.p.end(), 0)
        self.assertEqual(self.p.errors(), "")
        self.assertFalse([f for f in self.files() if "LOG" in f])
        for f in self.files():
            with open(f, "rb") as file:
                self.assertNotIn(b"shuomeimima", file.read(), f)
        self.assertLess(sum(os.path.getsize(f) for f in self.files()), 200000)

    def test_no_core_file(self):
        """What has been typed is in its memory"""
        if os.getuid() == 0:
            self.skipTest("everything belongs to root")
        owner = os.stat("/proc/%d/environ" % self.p.p.pid).st_uid  # root, if the kernel must not write one
        self.assertNotEqual(owner, os.getuid())

    def test_two_at_once(self):
        """The second one leaves the words of the first alone"""
        self.choose("nihao", self.RARE)
        second = self.start().ready()
        self.assertIn("will not be kept", second.errors())
        self.assertEqual(second.words("nihao")[0], "你好")
        self.assertEqual(second.type("zhongguo ")["commit"], "中国")
        self.assertEqual(second.end(), 0)
        self.assertEqual(os.listdir(os.path.join(self.home, "run")), [])
        self.assertEqual(self.p.words("nihao")[0], self.RARE)
        self.p = self.restart(self.p)
        self.assertEqual(self.p.words("nihao")[0], self.RARE)

    def test_one_after_the_other(self):
        """The one before is still there for a moment"""
        self.choose("nihao", self.RARE)
        second = self.start()
        time.sleep(0.1)
        self.assertEqual(self.p.end(), 0)
        self.assertEqual(second.ready().words("nihao")[0], self.RARE)
        self.assertEqual(second.errors(), "")


class Damage(Case):
    """Whatever has happened to its folders: it types at the first start, and what is learned from then on is kept"""

    def setUp(self):
        super().setUp()
        self.db = os.path.join(self.folder, "luna_pinyin.userdb")
        self.whole = os.path.join(self.home, "whole")

    def learn(self, p, word, times=1, pinyin="nihao"):
        for _ in range(times):
            p.type(pinyin)
            self.assertEqual(p.ask("pick %d" % p.ask("words 0 50")["words"].index(word)), dict(NOTHING, commit=word))

    def learned(self):
        """Keeps a folder where something has been learned, in tables and in the log"""
        for word in "拟好", "拟好", "拟好":
            p = self.start().ready()
            self.learn(p, word, 2)
            p.type("womenzhongguozhongwen ")
            self.assertEqual(p.end(), 0)
        shutil.copytree(self.folder, self.whole)

    def again(self):
        subprocess.run(["chmod", "-R", "u+rwX", self.folder], check=True)
        shutil.rmtree(self.folder)
        shutil.copytree(self.whole, self.folder)

    def works(self, known=None, kept=True, **options):
        """known: what it still knows, None: that does not matter"""
        p = self.start(**options).ready()
        self.assertEqual(p.type("zhongguo ")["commit"], "中国")
        if known:
            self.assertEqual(p.words("nihao")[0], known)
        self.learn(p, "逆号", 8)
        self.assertEqual(p.words("nihao")[0], "逆号")
        self.assertEqual(p.end(), 0)
        self.assertEqual("will not be kept" in p.errors(), not kept, p.errors())
        self.assertRegex(p.errors(), r"^(psl-pinyin: [\w ,]+\n)*$")  # nothing from LevelDB
        p = self.start(**options).ready()
        self.assertEqual(p.words("nihao")[0], "逆号" if kept else "你好")
        self.assertEqual(p.end(), 0)
        self.assertEqual("" if kept else p.errors(), p.errors())
        self.assertEqual(os.listdir(os.path.join(self.home, "run")), [])

    def test_damaged_files(self):
        self.learned()
        self.works("拟好")
        r = random.Random(3)
        names = sorted(os.listdir(os.path.join(self.whole, "luna_pinyin.userdb")))
        with open(os.path.join(self.whole, "luna_pinyin.userdb", names[-1]), "rb") as f:
            other = f.read()  # the manifest: as a log it has the right checksums, but nonsense in it
        for name in names:
            for how in "empty", "cut", "garbage", "changed", "twice", "another", "gone", "secret", "folder":
                with self.subTest(name, how=how):
                    self.again()
                    path = os.path.join(self.db, name)
                    with open(path, "rb") as f:
                        data = f.read()
                    data = {"empty": b"", "cut": data[:len(data) // 2], "garbage": r.randbytes(5000), "twice": data + data, "another": other,
                            "changed": bytes(c ^ (1 << r.randrange(8) if r.random() < 0.02 else 0) for c in data)}.get(how, data)
                    os.remove(path)
                    if how == "folder":
                        os.mkdir(path)
                    elif how != "gone":
                        with open(path, "wb") as f:
                            f.write(data)
                    if how == "secret":
                        os.chmod(path, 0)
                    # What does not concern the words themselves must not cost them
                    self.works("拟好" if name in ("CURRENT", "LOCK") and how not in ("secret", "folder") else None)

    def test_ignored_signal(self):
        """Its parent ignores SIGCHLD, and that is inherited: it still sees that something is wrong with the database"""
        self.learned()
        self.again()
        shutil.rmtree(self.db)
        os.symlink("/nowhere/at/all", self.db)
        self.works(before=lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN))

    def test_most_is_saved(self):
        """A damaged place costs the words around it, not the others"""
        p = self.start().ready()
        for pinyin in SYLLABLES:
            p.type(pinyin)
            p.ask("pick 3", "clear")
        for pinyin, word in ("ai", "哀"), ("nihao", "逆号"), ("zuo", "佐"):  # from the beginning, the middle and the end
            self.learn(p, word, 3, pinyin)
        for _ in range(2):  # what it has learned gets into a table
            self.assertEqual(p.end(), 0)
            p = self.start().ready()
        self.assertEqual([p.words(x)[0] for x in ("ai", "nihao", "zuo")], ["哀", "逆号", "佐"])
        self.assertEqual(p.end(), 0)
        table = max((os.path.join(self.db, f) for f in os.listdir(self.db)), key=os.path.getsize)
        with open(table, "rb") as f:
            data = f.read()
        self.assertEqual(data.count("逆號".encode()), 1)  # as it is in the dictionary
        with open(table, "wb") as f:
            f.write(data.replace("逆號".encode(), "逆虞".encode()))  # one bit, which only the checksum tells
        p = self.start().ready()
        self.assertEqual([p.words(x)[0] for x in ("ai", "nihao", "zuo")], ["哀", "你好", "佐"])
        self.assertNotIn("逆虞", p.words("nihao", 50))
        self.assertEqual(p.end(), 0)
        self.works()

    def test_not_a_database(self):
        self.learned()
        for thing in "file", "empty folder", "folder nobody may read", "link to nowhere", "file, and an old one":
            with self.subTest(thing):
                self.again()
                if thing == "folder nobody may read":
                    os.chmod(self.db, 0)
                else:
                    shutil.rmtree(self.db)
                    if thing.startswith("file"):
                        with open(self.db, "w") as f:
                            f.write("no database")
                    elif thing.startswith("link"):
                        os.symlink("/nowhere/at/all", self.db)
                    else:
                        os.mkdir(self.db)
                    if thing.endswith("old one"):
                        os.makedirs(self.db + ".old/x")
                self.works()

    def test_never_waits(self):
        """Something that keeps LevelDB waiting for ever"""
        self.learned()
        self.again()
        os.remove(os.path.join(self.db, "CURRENT"))
        os.mkfifo(os.path.join(self.db, "CURRENT"))
        p = self.start()
        end = time.monotonic() + 10
        temporary = []  # a good moment to see where its temporary files are
        while not temporary and time.monotonic() < end:
            temporary = os.listdir(os.path.join(self.home, "run"))
        self.assertEqual(len(temporary), 1)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.home, "run", temporary[0])).st_mode), 0o700)
        self.assertEqual(p.ready().end(), 0)
        self.works("拟好")

    def test_strange_settings(self):
        """Files that librime reads if they are there"""
        self.learned()
        for name in "user.yaml", "installation.yaml", "default.yaml", "default.custom.yaml", "psl_pinyin.custom.yaml":
            for text in b"\0\xff{[", b"patch: 3\n", b"- a\n- b\n":
                with self.subTest(name, text=text):
                    self.again()
                    with open(os.path.join(self.folder, name), "wb") as f:
                        f.write(text)
                    p = self.start().ready()
                    self.assertEqual(p.type("zhongguo ")["commit"], "中国")

    def test_read_only(self):
        parent = os.path.dirname(self.folder)
        os.makedirs(parent)
        os.chmod(parent, 0o500)
        if os.access(parent, os.W_OK):
            self.skipTest("root can write everywhere")
        self.works(kept=False)

    def test_in_the_way(self):
        os.makedirs(os.path.dirname(self.folder))
        with open(self.folder, "w"):
            pass
        self.works(kept=False)

    def test_full_disk(self):
        """That is no damage: the words are there again when there is room"""
        def full():  # no file can become larger than this
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (500000, 500000))

        self.learned()
        p = self.start(before=full).ready()
        self.assertIn("will not be kept", p.errors())
        self.assertEqual(p.words("nihao")[0], "你好")
        self.assertEqual(p.end(), 0)
        self.works("拟好")

    def test_no_room(self):
        """Not even for the temporary files, which librime needs: it would end the program in the middle of a word"""
        def full():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (100000, 100000))

        p = self.start(before=full)
        self.assertIsNone(p.line())
        self.assertEqual(p.p.wait(10), 1)
        self.assertRegex(p.errors(), r"^psl-pinyin: no place for temporary files: .+\n$")
        self.assertEqual(os.listdir(os.path.join(self.home, "run")), [])
        self.works()

    def test_no_home(self):
        if os.access("/", os.W_OK):
            self.skipTest("root can write everywhere")
        for home in None, "", "/nowhere":
            with self.subTest(home):
                self.works(kept=False, HOME=home)

    def test_other_places(self):
        """XDG_DATA_HOME, and no XDG_RUNTIME_DIR"""
        data = os.path.join(self.home, "a b", "data")
        self.works(XDG_DATA_HOME=data)
        self.assertEqual(os.listdir(data), ["psl-pinyin"])
        self.assertFalse(os.path.exists(self.folder))
        self.works(XDG_DATA_HOME="not/a/path")  # does not count
        self.assertTrue(os.path.exists(self.folder))
        self.assertFalse(os.path.exists("not"))
        self.works(XDG_RUNTIME_DIR=None)
        self.works(XDG_RUNTIME_DIR="/nowhere")

    def test_too_open(self):
        os.makedirs(self.folder, 0o755)
        self.works()
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)


class Missing(Case):
    """Exit status 3: there is no Chinese on this system"""

    def fails(self, **env):
        p = self.start(**env)
        try:
            p.write(b"key a\n")
        except BrokenPipeError:
            pass
        self.assertIsNone(p.line())
        self.assertEqual(p.p.wait(10), 3)
        self.assertRegex(p.errors(), r"^psl-pinyin: .*\n$")
        self.assertEqual(os.listdir(os.path.join(self.home, "run")), [])

    def test_librime(self):
        broken = os.path.join(self.home, "lib")
        os.mkdir(broken)
        with open(os.path.join(broken, "librime.so.1"), "w") as f:
            f.write("not a library")
        self.fails(LD_LIBRARY_PATH=broken)
        self.assertFalse(os.path.exists(self.folder))

    def test_dictionary(self):
        data = os.path.join(self.home, "data")
        shutil.copytree(DATA, data)
        with open(os.path.join(data, "psl_pinyin.schema.yaml")) as f:
            schema = f.read()
        with open(os.path.join(data, "psl_pinyin.schema.yaml"), "w") as f:
            f.write(schema.replace("dictionary: luna_pinyin", "dictionary: not_there"))
        self.fails(PSL_PINYIN_DATA=data)

    def test_own_data(self):
        self.fails(PSL_PINYIN_DATA=self.home)


if __name__ == "__main__":
    unittest.main()
