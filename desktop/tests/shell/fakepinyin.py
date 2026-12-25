# SPDX-License-Identifier: BSL-1.0
"""Stands in for psl-pinyin: the protocol of desktop/docs/05-shell.md 9.10 with a handful of words, so that the keyboard can be
tested without librime. PSL_SHELL_PINYIN names a script that runs this file.

FAKEPINYIN is a folder through which a test talks to it. It writes a line into "log" for its start and for every request. The
test may put one of these words into "trouble": it counts once, for the start or for the next request.

    no          at the start: exit status 3
    slow        at the start: not ready before this file is gone
    hang        never answers again
    stubborn    whatever it is asked, but for "clear", the pinyin stays as it is
    die         ends
    nonsense    answers something that is not JSON
    early       answers twice
"""
import json, os, sys, time

WORDS = {"ni": "你呢尼泥逆拟妮腻倪匿", "hao": "好号豪毫耗浩郝", "nihao": ["你好", "拟好"], "ma": "吗妈马嘛骂麻码", "men": "们门闷",
         "nimen": ["你们"], "zhong": "中种重", "wen": "文问闻", "zhongwen": ["中文"], "a": "啊阿", "o": "哦",
         "zao": "早造遭糟枣澡灶", "zaoshang": ["早上"], "shang": "上商伤", "zaoshanghao": ["早上好"],
         "shi": "是时十事实使世市式师" + "".join(chr(0x4e00 + 7 * i) for i in range(110)),
         "chang": ["长" * 50, "常" * 50, "场" * 50],
         "yi": ["一", "以", "一心一意", "一个", "一定", "以后", "一会儿", "一样", "意大利", "已经"] + ["一%s" % c for c in "些切直般起旦律向"]}
MARKS = {"comma": "，", "period": "。", "question": "？", "exclam": "！", "colon": "：", "semicolon": "；", "parenleft": "（",
         "parenright": "）", "backslash": "、", "less": "《", "greater": "》", "bracketleft": "【", "bracketright": "】",
         "asciicircum": "……", "underscore": "——", "dollar": "￥", "grave": "·"}
PAIRS = {"quotedbl": "“”", "apostrophe": "‘’"}
SIGNS = "exclam at numbersign percent ampersand asterisk plus slash bar asciitilde braceleft braceright minus equal".split()
TURNS = {"equal": 1, "Down": 1, "Page_Down": 1, "minus": -1, "Up": -1, "Page_Up": -1}
folder = os.environ.get("FAKEPINYIN")


def log(line):
    with open(os.path.join(folder, "log"), "a") as f:
        f.write(line + "\n")


def trouble(*kinds):
    """What the test wants to go wrong now, or None"""
    try:
        with open(os.path.join(folder, "trouble")) as f:
            kind = f.read().strip()
    except FileNotFoundError:
        return None
    if kind not in kinds:
        return None
    if kind != "slow":
        os.unlink(os.path.join(folder, "trouble"))
    return kind


class Pinyin:
    def __init__(self):
        self.letters, self.cursor, self.chosen = "", 0, []  # chosen: (word, how many letters it stands for)
        self.window = [0, 9]
        self.commit, self.open, self.number = "", set(), False
        self.stubborn = False

    @property
    def done(self):
        return sum(n for _, n in self.chosen)

    def words(self):
        """The most likely one first, longer ones before shorter ones"""
        rest = self.letters[self.done:max(self.cursor, self.done)].replace("'", "")
        return [(w, n) for n in range(len(rest), 0, -1) for w in WORDS.get(rest[:n], ())]

    def preedit(self):
        """Its text, and the place of the cursor in bytes"""
        rest, out, cursor = self.letters[self.done:], "".join(w for w, _ in self.chosen), None
        at = self.done
        while rest:
            n = next((n for n in range(len(rest), 0, -1) if rest[:n] in WORDS and rest[:n] not in ("nihao", "nimen", "zhongwen",
                                                                                                  "zaoshang", "zaoshanghao")), 1)
            if cursor is None and at <= self.cursor < at + n:
                cursor = len((out + rest[:self.cursor - at]).encode())
            out += rest[:n]
            rest, at = rest[n:], at + n
            out += " " if rest else ""
        return out, len(out.encode()) if cursor is None else cursor

    def finish(self, text):
        self.commit += text
        self.letters, self.cursor, self.chosen, self.window = "", 0, [], [0, 9]

    def pick(self, n):
        words = self.words()
        if n >= len(words):
            return False
        self.chosen.append(words[n])
        self.window[0], self.cursor = 0, len(self.letters)
        if self.done == len(self.letters):
            self.finish("".join(w for w, _ in self.chosen))
        return True

    def settle(self):
        while self.letters and self.pick(self.window[0]):
            pass
        if self.letters:
            self.finish(self.letters)

    def key(self, name, shift):
        number, self.number = self.number, False
        if len(name) == 1 and name.islower() and name.isascii() and not shift:
            if len(self.letters) < 100:
                self.letters = self.letters[:self.cursor] + name + self.letters[self.cursor:]
                self.cursor += 1
            self.window[0] = 0
            return True
        if self.letters:
            begin, count = self.window
            if name in ("BackSpace", "Delete", "Left", "Right", "Home", "End", "apostrophe"):
                self.window[0] = 0
                if name == "BackSpace" and self.chosen:
                    self.chosen.pop()
                elif name == "BackSpace" and self.cursor:
                    self.letters = self.letters[:self.cursor - 1] + self.letters[self.cursor:]
                    self.cursor -= 1
                elif name == "Delete":
                    self.letters = self.letters[:self.cursor] + self.letters[self.cursor + 1:]
                elif name == "apostrophe":
                    self.letters = self.letters[:self.cursor] + "'" + self.letters[self.cursor:]
                    self.cursor += 1
                else:
                    self.cursor = {"Left": max(self.cursor - 1, 0), "Right": min(self.cursor + 1, len(self.letters)), "Home": 0,
                                   "End": len(self.letters)}.get(name, self.cursor)
                return True
            if name in ("space", "Return", "Escape"):
                if name != "space" or not self.pick(self.window[0]):
                    self.finish("" if name == "Escape" else self.letters)
                return True
            if name.isdigit() and self.words():
                if (int(name) or 10) <= count:
                    self.pick(begin + (int(name) or 10) - 1)
                return True
            if name in TURNS and self.words():
                begin += TURNS[name] * count
                self.window[0] = max(begin, 0) if begin < len(self.words()) else self.window[0]
                return True
            if len(name) > 1 and not any(name in some for some in (MARKS, PAIRS, SIGNS)):
                return False
            self.settle()
        if name in PAIRS:
            self.commit += PAIRS[name][name in self.open]
            self.open ^= {name}
            return True
        self.number = name.isdigit()
        if name in MARKS and not (number and name in ("period", "colon")):
            self.commit += MARKS[name]
            return True
        return False

    def request(self, line):
        what, *args = line.split()
        self.commit, taken = "", True
        if self.stubborn and what != "clear":
            pass
        elif what == "key":
            taken = self.key(args[0], "shift" in args)
        elif what == "pick":
            taken = self.pick(int(args[0]))
        elif what == "words":
            self.window = [int(args[0]), min(int(args[1]), 100)]
        elif what == "clear":
            self.finish("")
            self.commit, self.open, self.stubborn = "", set(), False
        words, (begin, n) = [w for w, _ in self.words()] if self.letters else [], self.window
        preedit, cursor = self.preedit()
        return {"taken": taken, "commit": self.commit, "input": self.letters, "preedit": preedit, "cursor": cursor,
                "words": words[begin:begin + n], "from": begin, "more": len(words) > begin + n}


def say(line):
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def main():
    log("start")
    while trouble("slow"):
        time.sleep(0.01)
    if trouble("no"):
        sys.exit(3)
    p = Pinyin()
    say('{"ready":true}')
    for line in iter(sys.stdin.readline, ""):
        log(line.rstrip("\n"))
        kind = trouble("hang", "die", "nonsense", "early", "stubborn")
        while kind == "hang" and os.path.exists(folder):
            time.sleep(0.1)
        p.stubborn = p.stubborn or kind == "stubborn"
        if kind == "die":
            sys.exit(1)
        if kind == "nonsense":
            say("nihao")
            continue
        answer = json.dumps(p.request(line), ensure_ascii=False)
        say(answer)
        if kind == "early":
            say(answer)


if __name__ == "__main__":
    main()
