"""psl displaytest：显示链路用例——一帧有没有真的经过设备模型（显示验证计划 B11–B14）。

psl selftest 的 e2e 步骤只截 AP 侧虚拟显卡的扫描输出：模型有没有收到帧、怎么分的眼，它看不出来——把模型
从显示链路上断开，它照样通过。这里的用例补的就是这一块，其中四个是"故障注入后必须失败"的反向用例：

  chain               正常链路：同一帧出现在 AP 输出、模型取帧点、左眼输出、右眼输出
  model-disconnected  旁路模型（取帧点不接）：必须在 model-frames 失败，而 AP 侧和 RPC 的检查照样通过
  stale-replay        面板重放旧帧：必须在 panel-fresh 失败
  frame-dropped       面板丢一帧：必须在 panel-continuity 失败
  eyes-swapped        交换眼序：必须在 panel-left 失败

三部分：
  * 判定 judge()：把一次采集（下面的 capture）判成一串检查点，第一处失败落在合成器、通信还是图像处理一目了然；
    反向用例的裁决 verdict()：只有"预期的那个检查点失败、它前面的全部通过"才算通过，故障没被检出或坏在别处都是失败。
  * 现场取帧（psl/displaylive.py）：起带取帧点的虚拟设备，三路独立观测——AP 输出的截屏、模型的证据表和落盘图、
    模型记录里的 RPC——拼成 capture。帧号和眼别都由 psl/framemark.py 从像素里独立解码。
  * 离线回放：`psl displaytest --replay <capture.json> --case 用例` 对一份保存下来的采集结果做同样的判定。

分眼方式是假设：模型能按"左右各半"（lr）或"两眼同图"（same）出两块面板，哪种符合真机现在没有证据。正向用例按 lr
判；每次现场运行另外按 same 再采一段，两种假设下的两眼结果分别保存、分别判定，只说明"在这个假设下链路自洽"。

capture（JSON）：
  {
    "schema": "psl-display-capture/1",
    "mode": {"link": "bypass", "size": [3552, 3840], "panel_size": [1776, 3840], "refresh_hz_nominal": 72,
             "path": "window" | "lease", "eye_split": "lr" | "same"},
    "ap":    [frame…],     AP 提交到链路的帧（扫描输出的截屏）
    "model": [frame…],     模型取帧点收到的帧，每个帧号一条
    "left":  [frame…],     模型的左眼输出
    "right": [frame…],     模型的右眼输出
    "rpc":   [{"order" 或 "t_ns": …, "name": "display_on" | "display_off", "args": {…}}…]
  }
  frame = {"seq": 帧号（从像素里解出来的；解不出是 null）,
           "aux_seq": 独立通道给的帧号（可以没有；只作辅助，与 seq 不一致算失败）,
           "reported_seq": 模型自己报的帧号（可以没有；与 seq 不一致算失败）,
           "eye": 画面内容里的眼标记："L" | "R" | "LR"（一幅图里左右各一只）| null；只有 left/right 的帧需要,
           "eye_band": 模型写在这块面板标记带里的眼别（可以没有）,
           "region": 面板像素等于输入帧的哪个区域："L" | "R" | "full" | null（可以没有）,
           "size": [宽, 高], "t_ns": 时间戳, "order": 模型记录里的先后次序（可以没有）,
           "digest": 像素的 sha256（可以没有）, "reported_digest": 模型报的摘要（可以没有）}

每次运行（现场或回放）在 out/evidence/ 留一条 kind=display 的证据记录（psl evidence）；现场运行留下的截屏、
落盘图（gzip）、capture 和文字记录在同一个目录里。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from psl import common as C
from psl import evidence as E

CAPTURE_SCHEMA = "psl-display-capture/1"
FRAME_INTERFACE_DOC = "stages/stageB/docs/b11-frame-interface.md"
MIN_FRAMES = 8                 # 至少要有这么多个不同的帧号才算"帧在流动"
EXIT_PENDING = 4               # 没有失败，但有跳过（缺本地依赖）或没有跑的用例
EYE_SPLITS = ("lr", "same")    # 分眼假设：左右各半 / 两眼同图

# 用例：名字 → (标题, 注入的故障, 预期失败的检查点；None = 应当全部通过)
CASES: List[Tuple[str, str, Optional[str], Optional[str]]] = [
    ("chain", "正常链路：同一帧出现在 AP 输出、模型取帧点和左右眼输出", None, None),
    ("model-disconnected", "旁路模型：必须失败，AP 侧和 RPC 的检查照样通过", "disconnect", "model-frames"),
    ("stale-replay", "面板重放旧帧：必须检出", "replay", "panel-fresh"),
    ("frame-dropped", "面板丢一帧：必须检出", "drop", "panel-continuity"),
    ("eyes-swapped", "交换眼序：必须检出", "swap", "panel-left"),
]
CASE_NAMES = [c[0] for c in CASES]


class LiveAdapter:
    """现场取帧的适配器接口。实现在 psl/displaylive.py（EmuAdapter）；单元测试用假的。

      prereqs() -> [缺的东西…]            缺本地依赖（内核变体、带取帧点的模型镜像、测试包……）时用例记 SKIP
      prepare(用例名…)                    这次要跑哪些用例（一次启动里能顺序做的，适配器合在一次启动里做）
      capture(case, fault) -> capture     这个用例的采集结果。帧号、眼标记必须从像素里解；独立通道的值放 aux_seq。
                                          采集本身没做成时抛 PslError。
      extra                               给证据记录的附加内容（里程碑帧、另一种分眼假设的采集、留下的文件……）
    """
    extra: Dict = {}

    def prereqs(self) -> List[str]:           # pragma: no cover - 接口说明
        raise NotImplementedError

    def prepare(self, cases: Sequence[str]) -> None:    # pragma: no cover - 接口说明
        pass

    def capture(self, case: str, fault: Optional[str]) -> Dict:    # pragma: no cover - 接口说明
        raise NotImplementedError


def make_live(path: str = "window", **kw) -> LiveAdapter:
    """现场取帧的适配器（path：window = 运行时在合成器里开全屏窗口；lease = 经 DRM 租约直出）。"""
    from psl import displaylive
    return displaylive.EmuAdapter(path, **kw)


LIVE: Optional[Callable[..., LiveAdapter]] = make_live      # None = 这份检出没有现场取帧（用例记 PENDING）
PENDING_REASON = "这份检出没有接现场取帧（接口文档 %s）" % FRAME_INTERFACE_DOC


# ---------------------------------------------------------------- 检查点
def model_stages(status: str = "NOT_RUN", actual: str = "") -> List[Dict]:
    """模型一侧的检查点（按数据流向）。psl selftest 的证据记录也列出它们，标成 SKIP（那一段归 psl displaytest）。"""
    S = E.stage
    return [
        S("ap-frames", "compositor", "AP 提交到链路的帧",
          "至少 %d 个不同的帧号，帧号从像素里解出、严格递增，尺寸等于链路帧" % MIN_FRAMES, status, actual),
        S("rpc-display-on", "transport", "开屏 RPC",
          "模型收到第一帧之前有一次 display_on，其后没有 display_off", status, actual),
        S("model-frames", "transport", "模型取帧点收到的帧",
          "至少 %d 个不同的帧号，每个都是 AP 提交过的，像素摘要与 AP 输出相同，帧号在前进（不是同一帧重放）" % MIN_FRAMES,
          status, actual),
        S("model-continuity", "transport", "模型收到的帧连续",
          "模型收到的第一帧到最后一帧之间，AP 提交过的帧号一个不缺", status, actual),
        S("panel-left", "image", "左眼输出",
          "每一帧的帧号都是模型收到过的；画面内容的眼标记、像素所在的区域、尺寸都符合分眼假设", status, actual),
        S("panel-right", "image", "右眼输出",
          "每一帧的帧号都是模型收到过的；画面内容的眼标记、像素所在的区域、尺寸都符合分眼假设", status, actual),
        S("panel-fresh", "image", "面板没有重放旧帧",
          "左眼输出、右眼输出的帧号各自严格递增（同一帧不出现两次）", status, actual),
        S("panel-continuity", "image", "面板没有丢帧",
          "模型收到的每个帧号都有左眼输出和右眼输出", status, actual),
        S("panel-pairing", "image", "左右眼成对",
          "左眼输出和右眼输出的帧号集合相同", status, actual),
    ]


MODEL_STAGE_IDS = [s["id"] for s in model_stages()]


def _seqs(frames: Sequence[Dict]) -> List[int]:
    return [f["seq"] for f in frames if isinstance(f.get("seq"), int)]


def _fmt(xs: Sequence[int], n: int = 6) -> str:
    xs = list(xs)
    return ", ".join(str(x) for x in xs[:n]) + ("…（共 %d 个）" % len(xs) if len(xs) > n else "")


def _frame_problems(frames: Sequence[Dict], size: Optional[Sequence[int]]) -> List[str]:
    """一组帧共有的硬性要求：帧号来自像素、与独立通道一致、尺寸对。"""
    bad: List[str] = []
    nopix = sum(1 for f in frames if not isinstance(f.get("seq"), int))
    if nopix:
        bad.append("%d 帧从像素里解不出帧号（独立通道的帧号只作辅助，不能代替）" % nopix)
    mism = [f for f in frames if isinstance(f.get("seq"), int) and f.get("aux_seq") is not None
            and f["aux_seq"] != f["seq"]]
    if mism:
        bad.append("%d 帧像素里的帧号与独立通道的不一致（例如 %d ≠ %d）"
                   % (len(mism), mism[0]["seq"], mism[0]["aux_seq"]))
    rep = [f for f in frames if isinstance(f.get("seq"), int) and "reported_seq" in f and f["reported_seq"] != f["seq"]]
    if rep:
        bad.append("%d 帧像素里的帧号与模型报的不一致（例如 %d ≠ %s）" % (len(rep), rep[0]["seq"], rep[0]["reported_seq"]))
    dig = [f for f in frames if f.get("digest") and f.get("reported_digest") and f["digest"] != f["reported_digest"]]
    if dig:
        bad.append("%d 帧落盘图的摘要与模型报的不一致" % len(dig))
    if size:
        wrong = [f for f in frames if f.get("size") is not None and list(f.get("size") or []) != list(size)]
        if wrong:
            bad.append("%d 帧的尺寸不是 %dx%d（例如 %s）" % (len(wrong), size[0], size[1], wrong[0].get("size")))
    return bad


def judge(cap: Dict, min_frames: int = MIN_FRAMES) -> List[Dict]:
    """把一次采集判成检查点。一个检查点失败以后，后面的照常判（各自独立取证），由 evidence.first_failure
    找第一处；但依赖前一处数据的检查点在数据缺失时写明"没有可比的帧"并判失败，不会因为空集合而通过。"""
    mode = cap.get("mode") or {}
    link, panel = mode.get("size"), mode.get("panel_size")
    split = mode.get("eye_split") or "lr"
    # 分眼假设 → (左面板, 右面板) 画面内容里应有的眼标记、像素应在的区域
    want_eye = {"lr": ("L", "R"), "same": ("LR", "LR")}.get(split, ("L", "R"))
    want_region = {"lr": ("L", "R"), "same": ("full", "full")}.get(split, ("L", "R"))
    ap, model = cap.get("ap") or [], cap.get("model") or []
    left, right, rpc = cap.get("left") or [], cap.get("right") or [], cap.get("rpc") or []
    st = {s["id"]: s for s in model_stages()}

    def put(sid: str, problems: List[str], ok: str) -> None:
        st[sid]["status"] = "FAIL" if problems else "PASS"
        st[sid]["actual"] = "；".join(problems) if problems else ok

    # AP 提交的帧
    aps = _seqs(ap)
    p = _frame_problems(ap, link)
    if len(set(aps)) < min_frames:
        p.append("只有 %d 个不同的帧号（至少要 %d 个）" % (len(set(aps)), min_frames))
    if any(b <= a for a, b in zip(aps, aps[1:])):
        p.append("帧号没有严格递增：%s" % _fmt(aps))
    put("ap-frames", p, "%d 帧，帧号 %d–%d" % (len(ap), min(aps or [0]), max(aps or [0])))

    # 开屏 RPC
    p = []
    ons = [e for e in rpc if e.get("name") == "display_on"]
    # 先后次序：模型记录里的行号（order）两边都有时用它，否则用时间戳
    key = "order" if all(isinstance(e.get("order"), int) for e in rpc) and \
        all(isinstance(f.get("order"), int) for f in model) else "t_ns"
    model_ts = [f[key] for f in model if isinstance(f.get(key), int)]
    first_model_t = min(model_ts) if model_ts else None
    if not ons:
        p.append("没有 display_on")
    else:
        t_on = ons[0].get(key)
        refused = [e for e in ons if str((e.get("args") or {}).get("res", "0")) not in ("0", "1")]
        if refused:
            p.append("display_on 被拒绝（返回 %s）" % (refused[0].get("args") or {}).get("res"))
        if first_model_t is not None and isinstance(t_on, int) and t_on > first_model_t:
            p.append("display_on（%s=%d）晚于模型收到的第一帧（%s=%d）" % (key, t_on, key, first_model_t))
        offs = [e for e in rpc if e.get("name") == "display_off" and isinstance(e.get(key), int)
                and isinstance(t_on, int) and e[key] > t_on]
        last_model_t = max(model_ts) if model_ts else 0
        if offs and offs[0][key] < last_model_t:
            p.append("display_off（%s=%d）之后模型还报了新帧" % (key, offs[0][key]))
    put("rpc-display-on", p, "display_on %d 次，参数 %s" % (len(ons), json.dumps((ons[0].get("args") if ons else {}),
                                                                         ensure_ascii=False, sort_keys=True)))

    # 模型收到的帧
    ms = _seqs(model)
    p = []
    if not model:
        p.append("模型取帧点一帧都没有收到")
    else:
        p += _frame_problems(model, link)
        alien = sorted(set(ms) - set(aps))
        if alien:
            p.append("模型收到了 AP 没有提交过的帧号：%s" % _fmt(alien))
        apd = {f["seq"]: f["digest"] for f in ap if isinstance(f.get("seq"), int) and f.get("digest")}
        diff = sorted(f["seq"] for f in model if f.get("digest") and apd.get(f.get("seq"), f["digest"]) != f["digest"])
        if diff:
            p.append("模型收到的像素与 AP 输出的不同（摘要不等）：帧号 %s" % _fmt(diff))
        if len(set(ms)) < min_frames:
            p.append("只有 %d 个不同的帧号（至少要 %d 个）：%s" % (len(set(ms)), min_frames,
                                                         "同一帧在重放" if len(set(ms)) <= 1 else _fmt(sorted(set(ms)))))
        if any(b < a for a, b in zip(ms, ms[1:])):
            p.append("帧号倒退了：%s" % _fmt(ms))
    put("model-frames", p, "%d 次刷新，%d 个不同的帧号（%d–%d）" % (len(model), len(set(ms)), min(ms or [0]),
                                                           max(ms or [0])))

    # 连续
    p = []
    if not ms:
        p.append("没有可比的帧（模型一帧都没有带帧号）")
    else:
        lo, hi = min(ms), max(ms)
        missing = sorted(s for s in set(aps) if lo < s < hi and s not in set(ms))
        if missing:
            p.append("模型缺了 AP 提交过的帧号：%s" % _fmt(missing))
    put("model-continuity", p, "帧号 %d–%d 之间一个不缺" % (min(ms or [0]), max(ms or [0])))

    # 左右眼输出：逐帧
    for i, (sid, frames, own) in enumerate((("panel-left", left, "L"), ("panel-right", right, "R"))):
        p = []
        if not frames:
            p.append("没有输出帧")
        else:
            p += _frame_problems(frames, panel)
            alien = sorted(set(_seqs(frames)) - set(ms))
            if alien:
                p.append("输出了模型没有收到过的帧号：%s" % _fmt(alien))
            wrong = [f for f in frames if f.get("eye") != want_eye[i]]
            if wrong:
                p.append("%d 帧画面内容的眼标记不是 %s（例如帧号 %s 是 %r）"
                         % (len(wrong), want_eye[i], wrong[0].get("seq"), wrong[0].get("eye")))
            band = [f for f in frames if "eye_band" in f and f["eye_band"] != own]
            if band:
                p.append("%d 帧标记带里的眼别不是这块面板的 %s（例如 %r）" % (len(band), own, band[0]["eye_band"]))
            reg = [f for f in frames if "region" in f and f["region"] != want_region[i]]
            if reg:
                p.append("%d 帧的像素不是输入帧的 %s 区域（例如帧号 %s 是 %r）"
                         % (len(reg), want_region[i], reg[0].get("seq"), reg[0]["region"]))
        put(sid, p, "%d 帧，画面内容的眼标记全是 %s%s" % (
            len(frames), want_eye[i],
            "，像素逐字节等于输入帧的 %s 区域" % want_region[i] if frames and all("region" in f for f in frames) else ""))

    # 重放旧帧、丢帧
    p = []
    for name, frames in (("左眼", left), ("右眼", right)):
        sq = _seqs(frames)
        if not sq:
            p.append("%s没有可比的帧" % name)
        elif any(b <= a for a, b in zip(sq, sq[1:])):
            dup = sorted(set(a for a, b in zip(sq, sq[1:]) if b <= a))
            p.append("%s输出的帧号没有严格递增：%s 之后没有前进（序列 %s）" % (name, _fmt(dup), _fmt(sq, 10)))
    put("panel-fresh", p, "左眼 %d 帧、右眼 %d 帧，帧号各自严格递增" % (len(left), len(right)))

    p = []
    if not ms:
        p.append("没有可比的帧（模型一帧都没有带帧号）")
    for name, frames in (("左眼", left), ("右眼", right)):
        missing = sorted(set(ms) - set(_seqs(frames)))
        if ms and missing:
            p.append("%s缺了模型收到过的帧号：%s" % (name, _fmt(missing)))
    put("panel-continuity", p, "模型收到的 %d 个帧号左右眼都有输出" % len(set(ms)))

    ls, rs = set(_seqs(left)), set(_seqs(right))
    p = []
    if not ls or not rs:
        p.append("没有可比的帧（左 %d 个帧号，右 %d 个）" % (len(ls), len(rs)))
    elif ls != rs:
        p.append("左右眼的帧号集合不同：只在左眼 %s；只在右眼 %s" % (_fmt(sorted(ls - rs)) or "无",
                                                       _fmt(sorted(rs - ls)) or "无"))
    put("panel-pairing", p, "%d 个帧号左右眼都有" % len(ls & rs))
    return [st[i] for i in MODEL_STAGE_IDS]


def verdict(stages: Sequence[Dict], expect_fail_at: Optional[str]) -> Tuple[str, str]:
    """一个用例的裁决 (PASS | FAIL, 说明)。正向用例：全部检查点通过。反向用例（注入了故障）：第一处失败正好是
    预期的那个检查点。故障没被检出，或者坏在别处（说明故障注入影响了不该影响的部分，或者判据有问题），都是失败。"""
    ff = E.first_failure(stages)
    if expect_fail_at is None:
        if ff is None:
            return "PASS", "全部 %d 个检查点通过" % len(stages)
        return "FAIL", "%s（%s 段）：%s" % (ff["id"], E.SEGMENT_TITLES[ff["segment"]], ff["actual"])
    if ff is None:
        return "FAIL", "注入的故障没有被检出：预期 %s 失败，实际全部通过" % expect_fail_at
    if ff["id"] != expect_fail_at:
        return "FAIL", "预期 %s 失败，实际第一处失败是 %s：%s" % (expect_fail_at, ff["id"], ff["actual"])
    return "PASS", "按预期在 %s（%s 段）检出：%s" % (ff["id"], E.SEGMENT_TITLES[ff["segment"]], ff["actual"])


def validate_capture(cap) -> List[str]:
    bad: List[str] = []
    if not isinstance(cap, dict) or cap.get("schema") != CAPTURE_SCHEMA:
        return ["不是 %s 格式的采集结果" % CAPTURE_SCHEMA]
    mode = cap.get("mode")
    if not isinstance(mode, dict):
        bad.append("缺 mode")
    else:
        for k in ("size", "panel_size"):
            v = mode.get(k)
            if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and x > 0 for x in v)):
                bad.append("mode.%s 要是 [宽, 高]" % k)
        if mode.get("eye_split", "lr") not in EYE_SPLITS:
            bad.append("mode.eye_split 要是 %s" % " | ".join(EYE_SPLITS))
    for k in ("ap", "model", "left", "right", "rpc"):
        v = cap.get(k)
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            bad.append("%s 要是对象的列表" % k)
    return bad


# ---------------------------------------------------------------- 合成的采集结果（单元测试、--replay 的样例）
def synthetic_capture(fault: Optional[str] = None, frames: int = 12, first: int = 100, eye_split: str = "lr") -> Dict:
    """造一份采集结果：不经过任何模型，只用来检验判定本身（故障注入的几种形态都要能分出来）。故障的形态照现场
    能注入的那几种：disconnect = 模型一帧都没收到；replay = 面板把一帧重放了两次；drop = 面板丢了一帧；
    swap = 左右面板的内容对调了三帧。"""
    link = [3552, 3840]
    panel = [1776, 3840] if eye_split == "lr" else link
    step = 13888889
    ap = [{"seq": first + i, "aux_seq": first + i, "eye": None, "size": link, "t_ns": 10 ** 9 + i * step,
           "digest": "%064x" % (first + i)} for i in range(frames)]
    model = [dict(f, t_ns=f["t_ns"] + 1000, reported_seq=f["seq"]) for f in ap]
    for f in model:
        del f["aux_seq"]
    if fault == "disconnect":
        model = []
    elif fault not in (None, "replay", "drop", "swap"):
        raise ValueError("未知的故障：%r" % fault)
    le, re_ = ("L", "R") if eye_split == "lr" else ("LR", "LR")
    rl, rr = ("L", "R") if eye_split == "lr" else ("full", "full")

    def out(f: Dict, eye: str, band: str, region: str) -> Dict:
        return {"seq": f["seq"], "reported_seq": f["seq"], "eye": eye, "eye_band": band, "region": region,
                "size": panel, "t_ns": f["t_ns"] + 2000}

    left = [out(f, le, "L", rl) for f in model]
    right = [out(f, re_, "R", rr) for f in model]
    k = frames // 2
    if fault == "replay" and model:
        for side in (left, right):
            side[k] = dict(side[k - 1], t_ns=side[k]["t_ns"])
            side[k + 1] = dict(side[k - 1], t_ns=side[k + 1]["t_ns"])
    elif fault == "drop" and model:
        del left[k]
        del right[k]
    elif fault == "swap" and model:
        for i in range(k, k + 3):
            left[i].update(eye=re_ if eye_split == "lr" else le, region=rr)
            right[i].update(eye=le, region=rl)
    return {"schema": CAPTURE_SCHEMA,
            "mode": {"link": "bypass", "size": link, "panel_size": panel, "refresh_hz_nominal": 72, "path": "window",
                     "eye_split": eye_split},
            "ap": ap, "model": model, "left": left, "right": right,
            "rpc": [{"t_ns": 10 ** 9 - 5000, "name": "display_on", "args": {"mode": "bypass", "fps": "72", "res": "0"}}]}


# ---------------------------------------------------------------- 运行
def run_case(name: str, live: Optional[LiveAdapter], replay: Optional[Dict] = None) -> Dict:
    """跑一个用例，返回 {name, title, status, seconds, detail, stages, capture}。没有适配器、也没有回放数据 →
    PENDING；缺本地依赖 → SKIP；采集本身没做成 → FAIL（检查点都没走到）。"""
    _, title, fault, expect = next(c for c in CASES if c[0] == name)
    t0 = time.time()
    base = {"name": name, "title": title, "seconds": 0.0, "capture": None, "expect_fail_at": expect}
    if replay is None and live is None:
        return dict(base, status="PENDING", detail=PENDING_REASON, stages=model_stages("PENDING"))
    if replay is None:
        missing = live.prereqs()
        if missing:
            return dict(base, status="SKIP", detail="缺本地依赖：" + "；".join(missing), stages=model_stages("SKIP"))
        try:
            cap = live.capture(name, fault)
        except C.PslError as e:
            return dict(base, status="FAIL", seconds=time.time() - t0, detail=str(e), stages=model_stages("NOT_RUN"))
    else:
        cap = replay
    bad = validate_capture(cap)
    if bad:
        raise C.PslError("采集结果的格式不对：%s" % "；".join(bad))
    stages = judge(cap)
    status, detail = verdict(stages, expect)
    return dict(base, status=status, seconds=time.time() - t0, detail=detail, stages=stages, capture=cap)


def exit_code(results: Sequence[Dict]) -> int:
    if any(r["status"] == "FAIL" for r in results):
        return 1
    if any(r["status"] != "PASS" for r in results) or not results:
        return EXIT_PENDING
    return 0


# 虚拟链路与原厂链路的差异：每条证据记录都带着，免得合成测试的结论被读成对真机的结论
DIFFERENCES = [
    "帧号是测试标记：合成器在最终上屏的图像左上角画 64 格黑白标记带，模型和开发工具各自从像素里读。原厂链路的帧内"
    "编码是什么不知道，这个标记与它无关",
    "眼别靠测试画面（眼标记图案）和模型写在面板输出上的标记带判断；原厂面板输出上没有这些",
    "没有 DSC 压缩与解压、没有 DSI 电气时序、没有 DFS 分区重排、没有 Alpha 合成和色彩校正：模型的眼后端只做整数"
    "像素的裁切拷贝",
    "显示状态服务（开屏、关屏）的请求和回复布局、全部返回码、就绪延时都是脚手架自己定的；只有请求码和服务名来自"
    "协议记录，没有在原厂固件上对照过",
    "开屏请求由用户态的测试程序直接发给模型；真机上谁在什么时候发、是否经显示驱动的设备节点，没有证据",
    "分眼方式（左右各半 / 两眼同图）、面板尺寸、旋转方向都是假设；两种分眼假设下的结果分别保存，不下结论",
    "标称 72 Hz 只是模式里的数：软件渲染下合成器约 8 秒才出一帧，这里不验证刷新时序、丢帧时序和模式切换",
    "虚拟显卡是 virtio-gpu（2D），内核是主线模拟内核；没有原厂显示驱动。租约路径用的头显时序和 non-desktop 属性来自"
    "模拟内核的测试补丁",
    "AP 侧的帧来自宿主对虚拟显卡扫描输出的截屏（采样）；模型侧的帧来自模型在刷新事件上的取帧点（每次刷新）",
]


def _hypothesis(split: str, cap: Optional[Dict], files: Sequence[str]) -> Dict:
    """一种分眼假设下的结果：只说明在这个假设下链路是否自洽，不说明假设对不对。"""
    if cap is None:
        return {"eye_split": split, "status": "NOT_RUN", "statement": "这次没有采到这种假设下的一段"}
    stages = judge(cap)
    ff = E.first_failure(stages)
    left, right = cap.get("left") or [], cap.get("right") or []
    return {"eye_split": split, "status": "FAIL" if ff else "PASS",
            "assumption": {"lr": "链路帧左右各半：左半给左面板，右半给右面板",
                           "same": "两眼同图：两块面板都显示整幅链路帧"}[split],
            "statement": ("在这个假设下链路自洽（%d 个检查点全部通过）" % len(stages)) if not ff
            else "在这个假设下不自洽：%s：%s" % (ff["id"], ff["actual"]),
            "window": (cap.get("source") or {}).get("window"),
            "panel_size": (cap.get("mode") or {}).get("panel_size"),
            "left": {"frames": len(left), "content": sorted(set(str(f.get("eye")) for f in left)),
                     "region": sorted(set(str(f.get("region")) for f in left))},
            "right": {"frames": len(right), "content": sorted(set(str(f.get("eye")) for f in right)),
                      "region": sorted(set(str(f.get("region")) for f in right))},
            "files": sorted(files),
            "conclusion": "不作结论：哪种分眼方式符合真机，要等真机或原厂样本"}


def _milestone(cap: Optional[Dict], kept: Sequence[str]) -> Optional[Dict]:
    """第一个里程碑：一次启动里同一帧的 AP 输入、左眼输出、右眼输出和 RPC 序列。取正向用例里留了文件的那一帧。"""
    if cap is None:
        return None
    n = (cap.get("source") or {}).get("kept_frame")
    pick = lambda xs: next((f for f in xs if f.get("seq") == n), None)       # noqa: E731
    ap, mo, le, ri = pick(cap["ap"]), pick(cap["model"]), pick(cap["left"]), pick(cap["right"])
    files = sorted(k for k in kept if n is not None and ("chain-f%06d-" % n) in k)
    ok = all(x is not None for x in (ap, mo, le, ri)) and bool(cap.get("rpc"))
    same_pixels = bool(ok and ap.get("digest") and ap["digest"] == mo.get("digest"))
    return {"reached": bool(ok and same_pixels), "frame": n, "path": (cap.get("mode") or {}).get("path"),
            "ap": ap and {"seq": ap["seq"], "digest": ap.get("digest"), "size": ap.get("size")},
            "model": mo and {"seq": mo["seq"], "digest": mo.get("digest"), "size": mo.get("size")},
            "left": le and {"seq": le["seq"], "digest": le.get("digest"), "size": le.get("size"), "content": le.get("eye"),
                            "region": le.get("region")},
            "right": ri and {"seq": ri["seq"], "digest": ri.get("digest"), "size": ri.get("size"), "content": ri.get("eye"),
                             "region": ri.get("region")},
            "ap_equals_model_input": same_pixels,
            "rpc": (cap.get("source") or {}).get("rpc_all") or cap.get("rpc"), "files": files}


def build_record(results: Sequence[Dict], replay_file: Optional[Path], argv: Sequence[str],
                 mode: Optional[Dict] = None, live: Optional[LiveAdapter] = None, run_id: Optional[str] = None,
                 log: Optional[str] = None) -> Dict:
    """kind=display 的证据记录。检查点取自正向用例（没跑它时取第一个跑了的用例）：反向用例的检查点"按预期失败"，
    放进 stages 会让 failed_stage 指向一处其实是测试通过的失败，所以它们只进 steps 和 display.cases。"""
    from psl import emu
    extra = dict(getattr(live, "extra", None) or {})
    be = None
    try:
        name = extra.get("backend") or "vivian-qemu"
        if name in emu.list_backends():
            be = emu.load_backend(name)
    except C.PslError:
        be = None
    versions = E.collect_versions(be)
    if extra.get("guest_packages"):
        versions["guest_packages"] = extra["guest_packages"]
    inputs = E.collect_inputs(be)
    m = E.mode_of(be)
    caps = [r["capture"] for r in results if r.get("capture")]
    if caps:
        m.update({k: caps[0]["mode"][k] for k in ("link", "size", "refresh_hz_nominal", "path", "panel_size", "eye_split")
                  if k in caps[0]["mode"]})
    if replay_file is not None:
        inputs["digests"]["replay:" + replay_file.name] = C.sha256_file(replay_file)
        m["capture"] = "离线回放一份保存下来的采集结果（%s）" % replay_file.name
        if mode:
            m.update({k: mode[k] for k in ("link", "size", "refresh_hz_nominal", "path") if k in mode})
    elif live is not None:
        m["capture"] = ("AP 侧：虚拟显卡扫描输出的截屏（采样）；模型侧：取帧点的证据表和落盘图，帧号、眼别由开发工具"
                        "从像素里独立解码；RPC：模型的 transcript")
    else:
        m["capture"] = "没有现场取帧"
    main = next((r for r in results if r["name"] == "chain"), None)
    if main is not None:
        stages = main["stages"]
    else:
        stages = model_stages("SKIP", "这次没有跑正向用例 chain")
    steps = [{"name": r["name"], "title": r["title"], "status": r["status"], "seconds": round(r["seconds"], 1),
              "detail": r["detail"]} for r in results]
    skipped = ["%s：%s" % (r["name"], r["detail"]) for r in results if r["status"] in ("SKIP", "PENDING")]
    if main is None:
        skipped.append("检查点：这次没有跑正向用例 chain")
    rec = E.make_record(
        "display", run_id or E.new_run_id("display"), versions=versions, inputs=inputs, mode=m, stages=stages, steps=steps,
        skipped=skipped, repro=["tools/workspace.py psl " + C.quote(argv)], log=log, level="synthetic",
        assumptions=["bypass 链路帧 3552×3840、左眼在左半右眼在右半、没有旋转——布局来自驱动现在的显示参数，要上机确认",
                     "正向用例和反向用例按分眼假设 lr（左右各半，每眼 1776×3840）判定；same（两眼同图）另采一段单独记录",
                     "虚拟链路上帧号、眼标记画在像素里；与原厂帧内编码不同"])
    disp: Dict = {
        "path": m.get("path"), "backend": extra.get("backend"),
        "cases": [{"name": r["name"], "status": r["status"], "detail": r["detail"],
                   "expect_fail_at": r.get("expect_fail_at"),
                   "first_failure": (E.first_failure(r["stages"]) or {}).get("id"),
                   "window": ((r.get("capture") or {}).get("source") or {}).get("window"),
                   "hook": ((r.get("capture") or {}).get("source") or {}).get("hook"),
                   "stages": [{"id": st["id"], "status": st["status"], "actual": st["actual"]} for st in r["stages"]]}
                  for r in results],
        "differences_from_vendor": list(DIFFERENCES),
    }
    if live is not None and replay_file is None:
        kept = extra.get("kept") or []
        chain_cap = main.get("capture") if main else None
        disp["milestone"] = _milestone(chain_cap, kept)
        disp["hypotheses"] = [
            _hypothesis("lr", chain_cap, [k for k in kept if k.startswith("chain-")]),
            _hypothesis("same", extra.get("same_capture"), [k for k in kept if k.startswith("same-")])]
        disp["files"] = sorted(kept)
        disp["notes"] = list(extra.get("notes") or [])
        disp["timing"] = extra.get("timing") or {}
        disp["frame_mark"] = extra.get("mark")
        disp["xr_path_resolved"] = extra.get("xr_path_resolved")
    rec["display"] = disp
    return rec


def _save_captures(rec: Dict, results: Sequence[Dict], live: Optional[LiveAdapter], art: Path) -> None:
    art.mkdir(parents=True, exist_ok=True)
    for r in results:
        if r.get("capture"):
            C.save_json(art / ("capture-%s.json" % r["name"]), r["capture"])
    same = (getattr(live, "extra", None) or {}).get("same_capture")
    if same:
        C.save_json(art / "capture-hypothesis-same.json", same)


def cmd_displaytest(args) -> int:
    if args.list:
        for name, title, fault, expect in CASES:
            print("%s %s  %s" % (C.pad(name, 20), C.pad("故障：%s" % (fault or "无"), 18),
                                 title + ("（预期在 %s 失败）" % expect if expect else "")))
        return 0
    names = args.case or CASE_NAMES
    bad = [n for n in names if n not in CASE_NAMES]
    if bad:
        C.die("未知用例：%s（可选：%s）" % (" ".join(bad), " ".join(CASE_NAMES)), 2)
    replay, replay_file = None, None
    if args.replay:
        replay_file = Path(args.replay).resolve()
        if len(names) != 1:
            C.die("--replay 一次判一个用例：用 --case 指明这份采集结果是哪个用例的（%s）" % " ".join(CASE_NAMES), 2)
        replay = C.load_json(replay_file)
        if replay is None:
            C.die("读不了采集结果：%s" % replay_file)
    run_id = E.new_run_id("display")
    art = E.ROOT / run_id
    live, log = None, None
    if replay is None and LIVE is not None:
        logp = C.LOGS / time.strftime("displaytest-%Y%m%d-%H%M%S.log")
        live = LIVE(args.path, log=logp, art=art, keep=args.keep, hypotheses=not args.no_hypotheses)
        live.prepare(names)
        log = C.rel(logp)
    results = []
    for n in names:
        C.info("displaytest：%s……" % n)
        r = run_case(n, live, replay)
        results.append(r)
        print("%-7s %s %6.1fs  %s" % (r["status"], C.pad(n, 20), r["seconds"], r["detail"]), flush=True)
    argv = ["displaytest"] + (["--path", args.path] if args.path != "window" else []) \
        + [x for n in (args.case or []) for x in ("--case", n)]
    if replay_file is not None:
        argv += ["--replay", os.path.relpath(str(replay_file), str(C.DEVTOOLS.parent))]
    rec = build_record(results, replay_file, argv, (replay or {}).get("mode"), live, run_id,
                       log if (log and (C.DEVTOOLS / log).is_file()) else None)
    if live is not None:
        _save_captures(rec, results, live, art)
    path = E.save(rec)
    n = rec["counts"]
    print("\n结果：%d 个用例，PASS %d，FAIL %d，SKIP %d，待接入 %d"
          % (len(results), sum(1 for r in results if r["status"] == "PASS"),
             sum(1 for r in results if r["status"] == "FAIL"), sum(1 for r in results if r["status"] == "SKIP"),
             sum(1 for r in results if r["status"] == "PENDING")))
    if rec["failed_stage"]:
        print("坏在：%s 段的 %s" % (E.SEGMENT_TITLES[rec["failed_segment"]], rec["failed_stage"]))
    d = rec.get("display") or {}
    ms = d.get("milestone")
    if ms:
        print("里程碑（同一帧的 AP 输入、左右眼输出、RPC 序列）：%s" % (
            "达到，帧号 %s，%s 路径；AP 截屏与模型输入帧摘要%s" % (ms["frame"], ms["path"],
                                                     "相同" if ms["ap_equals_model_input"] else "不同")
            if ms["reached"] else "没有达到"))
    for h in d.get("hypotheses") or []:
        print("分眼假设 %s：%s（%s）" % (h["eye_split"], h["statement"], h.get("conclusion", "没有采集")))
    if n["pending"] or n["skip"]:
        print("跳过和没有跑的不算通过（退出码 %d）。" % EXIT_PENDING)
    if log:
        print("日志：%s" % log)
    print("证据记录：%s（psl evidence show %s）" % (C.rel(path), rec["run_id"]))
    return exit_code(results)


def cmd_sample(args) -> int:
    json.dump(synthetic_capture(args.fault), sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


def register(sub) -> None:
    p = sub.add_parser("displaytest", help="显示链路用例：帧有没有经过设备模型（现场取帧或离线回放）",
                       description="显示链路用例（%s）。现场运行起带取帧点的虚拟设备（两次启动，约 15 分钟）；--replay 对"
                                   "一份保存下来的采集结果做离线判定。每次运行留一条证据记录（psl evidence）。退出码："
                                   "0 全部通过；1 有失败；%d 没有失败但有跳过或没有跑的用例。"
                                   % (" ".join(CASE_NAMES), EXIT_PENDING))
    p.add_argument("--list", action="store_true", help="列出用例")
    p.add_argument("--case", action="append", metavar="用例", help="只跑指定用例（可多次）")
    p.add_argument("--path", choices=["window", "lease"], default="window",
                   help="上屏方式：window（默认，运行时在合成器里开全屏窗口）或 lease（DRM 租约直出，换内核变体）")
    p.add_argument("--no-hypotheses", action="store_true", help="不另采“两眼同图”假设的那一段")
    p.add_argument("--keep", action="store_true", help="结束后不删虚拟设备（排查用）")
    p.add_argument("--replay", metavar="capture.json", help="离线判定一份采集结果（要同时给一个 --case）")
    p.add_argument("--sample", dest="fault", nargs="?", const="none", default=None,
                   choices=["none", "disconnect", "replay", "drop", "swap"],
                   help="把一份合成的采集结果打印到 stdout（可选注入一种故障），用来试 --replay")
    p.set_defaults(func=lambda a: cmd_sample(_fault(a)) if a.fault else cmd_displaytest(a))


def _fault(a):
    a.fault = None if a.fault == "none" else a.fault
    return a
