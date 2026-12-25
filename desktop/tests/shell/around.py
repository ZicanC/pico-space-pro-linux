#!/usr/bin/env python3
# SPDX-License-Identifier: BSL-1.0
"""What is around the user, with the real runtime and its see-through output (docs/05-shell.md 6.5 to 6.7). Somebody stands
there, walks 0.95 m away while turning by 80 degrees, and stays (tests/scenarios/walk-away.json). At some frames the recording
is held. There the surroundings are changed, and the colour and the opacity of many points of the output are compared with
what the document says, worked out from the picture of the whole scenery (scenery.c) and from where the user is.

    around.py RESULTS       in the session of container-shell.sh, SCENARIO=around

Environment: REC_DIR (the recordings), PSL_SPACED_EVENTS, PSL_SHELL (the program), PYTHONPATH (where checks.py is). One line
PASS or FAIL for each thing; the exit code is 0 when all pass. Standard library only.
"""
import json, math, os, re, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import checks
import geometry as g
from shell_checks import Around, encode

RESULTS = sys.argv[1]
STEP = 40                       # between two points
COLOUR, OPACITY = 16, 8         # how far they may be off, of 255
MARK = (520, 12)                # the band with the number of the frame, at the lower left
START = (0.0, 1.6, 0.0), 30     # walk-away.json: where the head is, and its yaw
THERE = (-0.9, 1.6, 0.3), -50
STANDS, WALKED, LATER = 20, 95, 130     # frames: before the walk, 0.3 s after it, half a second later
FACTOR = 1.5 - math.hypot(0.9, 0.3)     # 6.7: of the immersion, that far from the middle of the circle
rep = checks.Report()


def result():
    print("RESULT container-around %s pass=%d fail=%d" % ("FAIL" if rep.failed else "PASS", rep.passed, rep.failed))
    sys.exit(rep.failed > 0)


def ctl(*argv):
    return subprocess.run(["psl-spacectl", *map(str, argv)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout


def until(test, what, seconds=60):
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end:
            rep.check(False, "等到了：%s" % what, "%d 秒；%s" % (seconds, line()))
            result()
        time.sleep(0.05)


def line():
    m = re.search(r"^surroundings .*$", ctl("status"), re.M)
    return m[0] if m else ""


def state():
    return dict(p.split("=") for p in line().split()[1:])


def there(scenery, half):
    """All of a scenery is seen, open so far. Meanwhile the recording stands."""
    def test():
        s = state()
        return s["scenery"] == scenery and s["ready"] == "1" and float(s["seen"]) == (scenery != "none") and abs(float(s["half"]) - half) < 0.2
    until(test, "%s，半角 %.1f°" % (scenery, half))


def nodes():
    return {n["id"]: n for n in map(json.loads, (l for l in ctl("nodes").splitlines() if l.startswith("{")))}


def visible(name):
    return nodes().get(name, {}).get("visible", False)


def play(frame, first=False):
    """The recording goes on to a frame and stands still there."""
    ctl("simclock", "hold", frame)
    ctl("simclock", "start" if first else "release")
    until(lambda: " held=%d " % frame in ctl("simclock", "status"), "录制停在第 %d 帧" % frame, 120)


def covered(eye, d, boxes):
    """Whether something of the shell is there, or near"""
    for n in boxes:
        q = (-n["q"][0], -n["q"][1], -n["q"][2], n["q"][3])
        o, v = g.qrot(q, g.sub(eye, n["p"])), g.qrot(q, d)
        t = -o[2] / v[2] if abs(v[2]) > 1e-9 else -1
        if t > 0 and abs(o[0] + t * v[0]) < n["w_m"] / 2 + 0.12 and abs(o[1] + t * v[1]) < n["h_m"] / 2 + 0.12:
            return True
    return False


class Shot:
    """The output now. Its left half has the colours, multiplied with the opacity, its right half the opacity."""

    def __init__(self, name, head):
        self.head, self.boxes = head, [n for n in nodes().values() if n["visible"] or n["a"] > 0]
        subprocess.run(["sh", "/tmp/fresh.sh"], check=True)
        path = os.path.join(RESULTS, name + ".ppm")
        subprocess.run(["grim", "-o", "HEADLESS-1", "-t", "ppm", path], check=True)
        self.img = checks.Image(path)
        self.img.thumbnail_png(path[:-4] + ".png")
        os.remove(path)
        self.views = checks.views_from_log(checks.frame_log(RESULTS, "t1-frames.jsonl"))
        assert self.img.w == 2 * sum(v.rect[2] for v in self.views) and self.img.h == self.views[0].rect[3]

    def compare(self, scenery, yaw=0, value=1):
        """-> (points, of them right; all of it is seen, some, none; the worst)"""
        around = Around(scenery, yaw, value) if scenery != "none" else None
        p, q = self.head[0], g.euler(self.head[1], 8 if self.head is START else -5)
        n, right, kinds, worst = 0, 0, [0, 0, 0], (0, "")
        for i, view in enumerate(self.views):
            x0, _, w, h = view.rect
            eye, turned = g.add(p, g.qrot(q, view.pos)), g.qmul(q, view.ori)
            for y in range(STEP // 2, h, STEP):
                for x in range(STEP // 2, w, STEP):
                    if i == 0 and x < MARK[0] and y >= h - MARK[1]:
                        continue
                    d = g.qrot(turned, (view.tl + (x + .5) / w * (view.tr - view.tl), view.tu - (y + .5) / h * (view.tu - view.td), -1.0))
                    want = around.light(d) if around else ([0.0, 0.0, 0.0], 0.0)
                    if not want or covered(eye, d, self.boxes):
                        continue
                    light, a = want
                    must = [encode(c / a) * a if a else 0 for c in light]
                    off = max(abs(m - c) for m, c in zip(must, self.img.at(x0 + x, y)))
                    clear = abs(255 * a - self.img.at(self.img.w // 2 + x0 + x, y)[0])
                    n += 1
                    right += off <= COLOUR and clear <= OPACITY
                    kinds[0 if a == 1 else 1 if a else 2] += 1
                    worst = max(worst, (max(off / COLOUR, clear / OPACITY),
                                        "差得最多的在第 %d 只眼 %d,%d：颜色差 %.0f，不透明度差 %.0f" % (i + 1, x, y, off, clear)))
        return n, right, kinds, worst

    def check(self, what, scenery, yaw=0, value=1, least=(0, 0, 0), wrong=False):
        n, right, kinds, worst = self.compare(scenery, yaw, value)
        ok = right >= 0.995 * n and n > 2000 and all(k >= l for k, l in zip(kinds, least))
        rep.check(ok != wrong, what, "%d / %d 个点对；全是环境 %d，软边 %d，全是房间 %d；%s" % (right, n, *kinds, worst[1]))


def told():
    """What psl-spaced has said about the safety circle"""
    with open(os.environ["PSL_SPACED_EVENTS"]) as f:
        return [e["on"] for e in map(json.loads, (l for l in f if l.endswith("\n"))) if e["type"] == "safety"]


until(lambda: visible("dock") and visible("library"), "程序坞，和没有窗口时自己打开的主页")
dock = nodes()["dock"]["p"]             # no time goes by before the recording starts: the open panel has not pushed it back yet (3.4)
rep.check(state().get("can") == "yes" and state()["scenery"] == "none", "能画环境，开始时没有环境", line())
play(STANDS, True)
rep.check(visible("library") and nodes()["dock"]["p"] != dock, "主页开着，程序坞在后退", "%s，原处 %s" % (nodes()["dock"]["p"], dock))
Shot("none", START).check("没有环境，沉浸度是 0：四周都是房间", "none", least=(0, 0, 2000))

ctl("shell", "set environment lake")
there("lake", 49.5)
rep.check(abs(float(state()["front"]) - START[1]) < 0.2, "正面是选它时头的朝向", line())
shot = Shot("half", START)
shot.check("沉浸度 0.5：在正面张开一半，边上 12° 淡出，再外面是房间", "lake", START[1], 0.5, (300, 200, 500))
shot.check("反向：正面多算 3°，判失败", "lake", START[1] + 3, 0.5, wrong=True)
shot.check("反向：沉浸度多算 0.03，判失败", "lake", START[1], 0.53, wrong=True)
ctl("crown", 1)
there("lake", 180)
Shot("all", START).check("转旋钮到头：四周都是环境，一点房间也看不到", "lake", START[1], 1, (2000, 0, 0))

play(WALKED)
there("lake", 99 * FACTOR)
rep.check(told() == [True] and visible("toast"), "走开 0.95 米：说一次走远了，外壳有提示", "%s，提示%s" % (told(), "看得见" if visible("toast") else "看不见"))
rep.check(" immersion=1.000 " in ctl("status") and not visible("library") and nodes()["dock"]["p"] == dock,
          "设置的沉浸度没有变；主页关掉了，程序坞回到原处", "%s；程序坞 %s" % (line(), nodes()["dock"]["p"]))
shot = Shot("away", THERE)
shot.check("环境合拢到沉浸度 %.2f 的大小，正面不变，四周露出房间" % FACTOR, "lake", START[1], FACTOR, (100, 100, 500))
shot.check("反向：不算安全圈，判失败", "lake", START[1], 1, wrong=True)

subprocess.run(["pkill", "-x", "psl-shell"])
until(lambda: "dock" not in nodes(), "psl-shell 退出后面板没了")
with open(os.path.join(RESULTS, "shell-t2.log"), "a") as log:
    subprocess.Popen([os.environ["PSL_SHELL"]], stdout=log, stderr=log)
until(lambda: visible("dock"), "psl-shell 重新起来")
until(lambda: visible("toast"), "人还在圈外：重新起来的 psl-shell 又提示一次")
rep.check(told() == [True], "圈外重新连上的 psl-shell 也知道人走远了", line())

ctl("recenter")
play(LATER)
there("lake", 180)
rep.check(told() == [True, False] and abs(float(state()["front"]) - THERE[1]) < 0.2, "重置视图：圆心和正面换到人现在的地方，说一次回来了", "%s；%s" % (told(), line()))
Shot("again", THERE).check("四周又都是环境，正面在新的方向", "lake", THERE[1], 1, (2000, 0, 0))

ctl("shell", "set environment none")
there("none", 0)
rep.check(" immersion=0.000 " in ctl("status"), "关掉环境：沉浸度回到选它之前的 0", line())
Shot("gone", THERE).check("四周又都是房间", "none", least=(0, 0, 2000))
for name, what in ("lake", "再选刚关掉的环境"), ("studio", ""), ("lake", "回到上一个环境"):
    ctl("shell", "set environment " + name)
    ready = set()
    until(lambda: ready.add(state()["ready"]) or (state()["scenery"], state()["seen"]) == (name, "1.000"), name)
    there(name, 49.5)
    if what:
        rep.check(ready == {"1"}, what + "：不用再算", line())
        Shot("back-" + name, THERE).check(what + "：画的就是它，正面是选它时的朝向", name, THERE[1], 0.5, (300, 200, 500))
ctl("shell", "set environment none")
there("none", 0)
ctl("simclock", "release")
until(lambda: " ended=1 " in ctl("simclock", "status"), "录制放完", 120)
result()
