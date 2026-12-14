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

DPU 链路模式（--link dpu，里程碑 M2；DFS 实验格式，不是原厂兼容）是另一组独立的用例，上面 bypass 的用例、检查点
和判据不跟着变。链路帧 4160×2176，模型解帧内元数据、每眼展开成 3552×3840（mode.panel_size）。检查点多四个：
dfs-meta（模型收到的每一帧两只眼的元数据都有效、两眼相同、与运行时日志相同、模型按它展开）和 error-centre /
error-boundary / error-periphery（面板输出对一张由图案定义直接算出的参考图，按三类区域查误差，上限在 psl/dfs.py
文件头写定）。用例八个（DPU_CASES）：正常链路、错帧号、错眼、四种损坏的元数据、错分区；后五个从模型输入处注入。
capture 里 model 的帧多 meta（开发工具解出的两只眼的元数据）、model_dfs（模型自己的结论）、replay（注入的帧），
left / right 的帧多 err（三类区域的误差统计）。设计见 DESIGN.md §7.3。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from psl import common as C
from psl import dfs as D
from psl import evidence as E
from psl import mr as M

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

# DPU 链路模式（--link dpu，DFS 实验格式）的用例。损坏的元数据从模型输入处注入（AP 侧发不出损坏的元数据）。
DPU_CASES: List[Tuple[str, str, Optional[str], Optional[str]]] = [
    ("chain", "正常链路：模型收到 4160×2176 的链路帧，解出元数据，每眼展开成 3552×3840，各区域误差在上限内", None, None),
    ("stale-replay", "错帧号：面板重放旧帧，必须检出", "replay", "panel-fresh"),
    ("eyes-swapped", "错眼：左右面板的内容对调，必须检出", "swap", "panel-left"),
    ("meta-bad-crc", "损坏的元数据：CRC 不对，必须检出", "inject:crc", "dfs-meta"),
    ("meta-no-end-mark", "损坏的元数据：缺尾标记（CRC 是对的），必须检出", "inject:end-mark", "dfs-meta"),
    ("meta-bounds", "损坏的元数据：边界不单调（CRC 是对的），必须检出", "inject:bounds", "dfs-meta"),
    ("meta-last-size", "损坏的元数据：边界末项不等于尺寸（CRC 是对的），必须检出", "inject:last-size", "dfs-meta"),
    ("zones-wrong", "错分区：元数据有效但和画面的排布不符，必须由像素误差检出", "inject:zones", "error-centre"),
]
# MR 透视（--link mr，里程碑 M3，全部是实验格式）的用例。前六个在一次正向运行里顺序做；后八个换成带故障注入或
# 屏端处理表的模型变体，不接合成器，重放正向运行留下的一帧链路帧。
MR_CASES: List[Tuple[str, str, Optional[str], Optional[str]]] = [
    ("chain", "相机画面和虚拟窗口同屏：全透明处是相机画面、半透明处按公式混合、全不透明处是图形，左右眼都对", None, None),
    ("camera-stall", "相机断流和恢复：断流期间保持最后一个相机帧（照常按当前位姿重投影）并上报相机异常，新帧到来后解除，"
     "之后检查点重新通过", "stall", None),
    ("hz-switch", "刷新率切换 72 → 90 Hz：切换后帧间隔是 11111111 ns，检查点重新通过", "hz", None),
    ("svc-reset", "模型显示服务复位：之后屏是开的、混合继续", "svc-reset", None),
    ("compositor-restart", "合成器（运行时服务）重启：帧号从 1 重新开始，之后屏是开的、混合继续", "restart", None),
    ("multi-layer", "多图层应用：透明背景的投影图层加两个四边形图层，窗口处是图形、其余是相机画面", "layers", None),
    ("screen-chroma", "屏端处理：色差校正一级打开非直通表（红通道以面板中心放大 2 倍）", "chroma", None),
    ("screen-uniformity", "屏端处理：亮度均匀性补偿一级打开非直通表（2×2 网格的增益）", "uniformity", None),
    ("screen-gamma", "屏端处理：Gamma 一级打开非直通表，面板输出 = 表（混合结果）", "gamma", None),
    ("screen-tonemap", "屏端处理：色调映射一级打开非直通表（亮度减半）", "tonemap", None),
    ("screen-lut3d", "屏端处理：3D LUT 一级打开非直通表（红蓝对调）", "lut3d", None),
    ("alpha-inverted", "Alpha 反相：必须检出", "inject:alpha-invert", "mr-transparent"),
    ("camera-stale", "相机帧被换成旧帧：必须检出", "inject:cam-stale", "mr-camera"),
    ("no-recover", "断流后恢复没有发生：必须检出", "inject:no-recover", "mr-recovery"),
]
# DPU 链路模式的 MR 帧（--link mr-dpu，8320×2176，DFS 压缩 + Alpha 半边）：只做正向的同屏用例
MR_DPU_CASES: List[Tuple[str, str, Optional[str], Optional[str]]] = [
    ("chain", "DPU 的 MR 帧：相机画面和虚拟窗口同屏，每眼展开成 3552×3840，三类区域都对", None, None),
]
LINKS = ("bypass", "dpu", "mr", "mr-dpu")


def cases_for(link: str) -> List[Tuple[str, str, Optional[str], Optional[str]]]:
    return {"dpu": DPU_CASES, "mr": MR_CASES, "mr-dpu": MR_DPU_CASES}.get(link, CASES)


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
def model_stages(status: str = "NOT_RUN", actual: str = "", link: str = "bypass") -> List[Dict]:
    """模型一侧的检查点（按数据流向）。psl selftest 的证据记录也列出它们，标成 SKIP（那一段归 psl displaytest）。
    link=dpu 时多四个：模型收到的元数据（dfs-meta），面板输出对参考图的误差（三类区域）。"""
    S = E.stage
    base = _bypass_stages(status, actual)
    if link in ("mr", "mr-dpu"):
        lim = ("超过上限的抽样点 0 个；期望值 = 混合(图案定义, 重投影后的相机帧)，上限 %d 个灰阶（半透明区 %d），相机取样位置容差 "
               "%d 个像素（跑之前写定，见 psl/mr.py 文件头）" % (M.Q_LSB, M.HALF_LIMIT, M.CAM_NEIGHBOUR))
        at = [s["id"] for s in base].index("model-continuity") + 1
        base.insert(at, S("mr-carrier", "compositor", "Alpha 载体（实验格式）",
                          "模型收到的每一帧都是双倍宽：左半是乘过 Alpha 的图形、右半三个通道都是 Alpha，三类区域逐个抽样点"
                          "符合图案定义；帧号标记带的位置右半是 255", status, actual))
        return base + [
            S("mr-camera", "image", "相机帧的选取",
              "每个显示帧、每只眼，模型用的相机帧号、曝光时刻、显示时刻都等于开发工具按相机目录和虚拟时钟独立推出的", status, actual),
            S("mr-transparent", "image", "全透明区：相机画面", "左右面板的每一帧：" + lim, status, actual),
            S("mr-half", "image", "半透明区：按公式混合", "左右面板的每一帧：" + lim, status, actual),
            S("mr-opaque", "image", "全不透明区：图形", "左右面板的每一帧：" + lim + "；这一区的图形分左右眼（左眼青色窗口、"
              "1 个黑块，右眼黄色、2 个），所以它同时确认眼别", status, actual),
            S("mr-disturbance", "image", "扰动确实发生了", "扰动的证据齐全（相机断流：两只眼都判了断流、上报了相机异常、断流期间"
              "面板上是最后一个相机帧按当前位姿重投影的结果；刷新率切换、服务复位：模型记下了事件；合成器重启：帧号重新开始）", status, actual),
            S("mr-recovery", "image", "扰动之后恢复了", "恢复后的一段稳态里上面的检查点全部重新通过，屏是开的；相机断流另要两只眼"
              "都有恢复记录，刷新率切换另要帧间隔等于新的间隔", status, actual),
        ]
    if link != "dpu":
        return base
    lim = "超过上限的像素 0 个；上限 = %d 个灰阶 + 参考图在该像素所在块里的取值范围（跑之前写定，见 psl/dfs.py 文件头）" % D.Q_LSB
    at = [s["id"] for s in base].index("model-continuity") + 1
    base.insert(at, S("dfs-meta", "transport", "模型收到的元数据（实验格式）",
                      "模型收到的每一帧，两只眼的元数据（开发工具从输入帧的像素里独立解出）都通过检查：首尾标记、CRC、"
                      "fs_mode、边界单调、末项等于尺寸、缩放比、分区自洽、声明的尺寸；两眼相同；与运行时日志里记的结构相同；"
                      "模型自己也是按帧内元数据展开、没有报问题", status, actual))
    return base + [
        S("error-centre", "image", "中心区（1:1）的误差", "左右面板的每一帧对参考图：" + lim, status, actual),
        S("error-boundary", "image", "分区边界的误差", "左右面板的每一帧对参考图：" + lim, status, actual),
        S("error-periphery", "image", "外围（2:1、4:1）的误差", "左右面板的每一帧对参考图：" + lim, status, actual),
    ]


def _bypass_stages(status: str, actual: str) -> List[Dict]:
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
DPU_STAGE_IDS = [s["id"] for s in model_stages(link="dpu")]
MR_STAGE_IDS = [s["id"] for s in model_stages(link="mr")]
MR_DISTURBANCE_IDS = ["mr-disturbance", "mr-recovery"]


AP_MIN_SAMPLES = 3            # 采样模式下 AP 侧至少要截到的不同帧号个数（displaylive.AP_MIN_SAMPLES）
SEGMENT_SOURCE_NOTE = ("段内完整性的独立证据只有截屏采到的帧（扫描输出上确实有，模型必须都收到）；模型证据表的帧号和运行时日志"
                       "（AP 自报，同源）之间的差只列出、不判失败：GPU 速度下合成器会用后一帧盖掉还没上屏的帧，运行时日志里有、"
                       "扫描输出上从来没有，这和链路上丢帧分不开")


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
    dpu = mode.get("link") == "dpu"
    mr = mode.get("link") == "mr"
    if mr and isinstance(mode.get("min_frames"), int):
        min_frames = mode["min_frames"]           # MR：双倍宽的帧在软件渲染下一帧要几十秒，每段稳态的帧数少一些（写在后端描述里）
    link, panel = mode.get("size"), mode.get("panel_size")
    split = mode.get("eye_split") or "lr"
    # 分眼假设 → (左面板, 右面板) 画面内容里应有的眼标记、像素应在的区域
    want_eye = {"lr": ("L", "R"), "same": ("LR", "LR")}.get(split, ("L", "R"))
    want_region = {"lr": ("L", "R"), "same": ("full", "full")}.get(split, ("L", "R"))
    ap, model = cap.get("ap") or [], cap.get("model") or []
    left, right, rpc = cap.get("left") or [], cap.get("right") or [], cap.get("rpc") or []
    st = {s["id"]: s for s in model_stages(link="dpu" if dpu else "mr" if mr else "bypass")}
    if mr and (cap.get("mr") or {}).get("pattern") == "mrquads":
        for region, limit in M.limits_for("mrquads").items():
            st["mr-" + region]["expected"] = "多图层：上限 %d 个灰阶，离边界 %d 像素以内不比，超限 0 个" % (limit, M.LAYER_MARGIN)

    def put(sid: str, problems: List[str], ok: str) -> None:
        st[sid]["status"] = "FAIL" if problems else "PASS"
        st[sid]["actual"] = "；".join(problems) if problems else ok

    # 段的来历（displaylive.segment_model）：段按模型的帧号定。来历里 ap_every_frame 为真（默认路径，软件渲染下
    # 每一帧都截得到）时判据和原来一样：段内每一帧都要从截屏像素里解出来，AP 提交过的帧模型一个不能缺。否则
    # （GPU 下一秒几帧，截屏跟不上）AP 侧只是采样，判据拆成两半：AP 侧采到的帧（独立观察）在 ap-frames 判；
    # 段内完整性在 model-continuity 判，只把截屏采到的帧当独立证据，记录里写明来源。没有来历的采集（MR、合成
    # 样例、旧的采集）照原来的判据。
    seg_info = (cap.get("source") or {}).get("segment") or None
    seg = seg_info if seg_info and not seg_info.get("ap_every_frame") else None
    win = (cap.get("source") or {}).get("window") or [None, None]
    # MR 的重放用例（GPU 路线）：AP 侧借自正向运行的 chain 段，截屏的帧号按那一段的段界（ap_window）判
    aw = (seg or {}).get("ap_window") or win
    real_model = [f for f in model if not ((dpu or mr) and f.get("replay"))]
    model_dig = {f["seq"]: f["digest"] for f in real_model if isinstance(f.get("seq"), int) and f.get("digest")}
    sampled = [f for f in ap if isinstance(f.get("seq"), int)]
    logged = set(f["aux_seq"] for f in ap if f.get("seq") is None and isinstance(f.get("aux_seq"), int)
                 and f["aux_seq"] >= 0)
    if seg:
        st["ap-frames"]["title"] = "AP 侧采样到的帧（独立观察）"
        st["ap-frames"]["expected"] = ("段内截屏采到至少 %d 个不同的帧号，帧号从像素里解出、严格递增、在段内，尺寸等于链路帧；"
                                       "模型也收到了的帧，截屏的像素摘要与模型收到的相同（AP 侧是采样，不要求每帧都截到）"
                                       % AP_MIN_SAMPLES)
        st["model-frames"]["expected"] = ("至少 %d 个不同的帧号，每个都是 AP 提交过的（截屏采到的，或运行时日志里有的），帧号在前进"
                                          % min_frames)
        st["model-continuity"]["title"] = "段内完整"
        st["model-continuity"]["expected"] = ("截屏采到的帧号（扫描输出上确实有的）模型一个不缺；模型的帧号和运行时日志之间的差"
                                              "列出来（同源，不判失败）")

    # AP 提交的帧
    aps = _seqs(ap)
    if seg:
        sps = _seqs(sampled)
        p = _frame_problems(sampled, link)
        if len(set(sps)) < AP_MIN_SAMPLES:
            p.append("截屏只采到 %d 个不同的帧号（至少要 %d 个）" % (len(set(sps)), AP_MIN_SAMPLES))
        if any(b <= a for a, b in zip(sps, sps[1:])):
            p.append("帧号没有严格递增：%s" % _fmt(sps))
        if isinstance(aw[0], int):
            out = [n for n in sps if not aw[0] <= n <= aw[1]]
            if out:
                p.append("截屏的帧号不在段 %d–%d 里：%s" % (aw[0], aw[1], _fmt(out)))
        comp = [f for f in sampled if f["seq"] in model_dig and f.get("digest")]
        diff = [f["seq"] for f in comp if f["digest"] != model_dig[f["seq"]]]
        if diff:
            p.append("截屏的像素与模型收到的不同（摘要不等）：帧号 %s" % _fmt(diff))
        n_seg = (aw[1] - aw[0] + 1) if isinstance(aw[0], int) else len(ap)
        put("ap-frames", p, "截屏采到 %d 帧 / 段内 %d 帧（帧号 %s–%s），像素里的帧号严格递增；%d 帧模型也收到了，像素摘要都相同"
            % (len(set(sps)), n_seg, aw[0], aw[1], len(comp)))
    else:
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
        # DPU 模式里从模型输入处注入的帧（replay）本来就不是 AP 提交的：不拿它和 AP 对。bypass 的判据不变：
        # 模型收到的每个帧号都要是 AP 提交过的
        submitted = set(aps) | (logged if seg else set())       # 采样模式：截屏采到的 + 运行时日志里的
        alien = sorted(set(f["seq"] for f in model if isinstance(f.get("seq"), int)
                           and not ((dpu or mr) and f.get("replay"))) - submitted)
        if alien:
            p.append("模型收到了 AP 没有提交过的帧号%s：%s" % ("（截屏没采到、运行时日志里也没有）" if seg else "", _fmt(alien)))
        if not seg:                                   # 采样模式下这一项在 ap-frames 里判（截屏采到的帧对模型收到的）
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
    elif seg:
        got = set(_seqs(real_model))
        lo, hi = (win[0], win[1]) if isinstance(win[0], int) else (min(ms), max(ms))
        missing = sorted(n for n in set(_seqs(sampled)) if lo <= n <= hi and n not in got)
        if missing:
            p.append("截屏采到的帧号模型没收到（扫描输出上确实有）：%s" % _fmt(missing))
        gaps = [n for n in range(lo, hi + 1) if n not in got]
        unseen = [n for n in gaps if n in logged]
    else:
        lo, hi = min(ms), max(ms)
        missing = sorted(s for s in set(aps) if lo < s < hi and s not in set(ms))
        if missing:
            p.append("模型缺了 AP 提交过的帧号：%s" % _fmt(missing))
    if seg and ms:
        put("model-continuity", p, "段 %s–%s：截屏采到的 %d 帧模型都收到了；模型收到 %d 个帧号，运行时日志里有、模型没收到 %d 个%s；%s"
            % (win[0], win[1], len(set(_seqs(sampled))), len(got & set(range(lo, hi + 1))), len(unseen),
               "（%s，扫描输出上也没截到）" % _fmt(unseen) if unseen else "", SEGMENT_SOURCE_NOTE))
    else:
        put("model-continuity", p, "帧号 %d–%d 之间一个不缺" % (min(ms or [0]), max(ms or [0])))

    if dpu:
        _judge_dfs_meta(cap, model, put)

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
            # MR：眼别由 mr-opaque 确认（那一区的图形分左右眼），这里不单独从画面读
            wrong = [f for f in frames if not f.get("eye_check") and f.get("eye") != want_eye[i]]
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
        put(sid, p, "%d 帧，%s%s" % (
            len(frames), "标记带里的眼别是这块面板的" if mr else "画面内容的眼标记全是 %s" % want_eye[i],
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
    if dpu:
        _judge_dfs_error(left, right, put)
    if mr:
        _judge_mr(cap, model, left, right, put)
        dist = (cap.get("mr") or {}).get("disturbance")
        if dist:
            _judge_mr_disturbance(cap, dist, put)
        return [st[i] for i in MR_STAGE_IDS if dist or i not in MR_DISTURBANCE_IDS]
    return [st[i] for i in (DPU_STAGE_IDS if dpu else MODEL_STAGE_IDS)]


def _mr_camera_problems(frames: Sequence[Dict]) -> List[str]:
    """模型对每个显示帧、每只眼记的相机帧号 / 曝光时刻 / 显示时刻，对开发工具独立推出的。"""
    p: List[str] = []
    for f in frames:
        who = "帧号 %s" % f.get("seq")
        exp = f.get("mr")
        if not exp:
            p.append("%s不在开发工具的时间线里" % who)
            continue
        for eye, name in (("L", "左眼"), ("R", "右眼")):
            want = exp["expect"][eye]
            got = ((f.get("mr_model") or {}).get(eye) or {}).get("mr_cam")
            if want["cam_frame"] is None:
                if got:
                    p.append("%s%s：这个时刻还没有相机帧，模型却用了相机帧 %s" % (who, name, got.get("camframe")))
                continue
            if not got:
                p.append("%s%s：模型没有记它用了哪个相机帧" % (who, name))
            elif (int(got["camframe"]), int(got["expose"]), int(got["display"])) != (want["cam_frame"], want["expose"], exp["t"]):
                p.append("%s%s：模型用的是相机帧 %s（曝光 %s，显示 %s），应当是相机帧 %d（曝光 %d，显示 %d）"
                         % (who, name, got["camframe"], got["expose"], got["display"], want["cam_frame"], want["expose"], exp["t"]))
    return p


def _mr_region_problems(left: Sequence[Dict], right: Sequence[Dict], region: str) -> Tuple[List[str], str]:
    p: List[str] = []
    frames = samples = worst = nb = 0
    for name, fs in (("左眼", left), ("右眼", right)):
        if not fs:
            p.append("%s没有可比的帧" % name)
        for f in fs:
            r = ((f.get("mr") or {}).get("regions") or {}).get(region)
            if not r:
                p.append("帧号 %s %s没有比较结果：%s" % (f.get("seq"), name, f.get("mr_note") or "没有采集"))
                continue
            frames += 1
            samples, worst, nb = r["samples"], max(worst, r["max_abs"]), max(nb, r.get("neighbour", 0))
            if not samples:
                p.append("帧号 %s %s没有抽样点" % (f.get("seq"), name))
            if r["bad"]:
                fb = r.get("first_bad") or {}
                p.append("帧号 %s %s：%d 个抽样点超过上限（共 %d 个），最大误差 %d%s" % (
                    f.get("seq"), name, r["bad"], r["samples"], r["max_abs"],
                    "；第一个 (%d,%d) 实际 %s 期望 %s 上限 %d" % (fb["x"], fb["y"], fb["got"], fb["want"], fb["limit"]) if fb else ""))
    return p, ("%d 帧次（左右眼合计），每帧次 %d 个抽样点：最大误差 %d，超过上限 0 个%s"
               % (frames, samples, worst, "，其中最多 %d 个点靠相邻的相机像素对上" % nb if nb else ""))


def _judge_mr(cap: Dict, model: Sequence[Dict], left: Sequence[Dict], right: Sequence[Dict], put) -> None:
    """MR 的五个检查点：载体、相机帧的选取、三类区域。期望值在采集时逐帧算好（psl/mr.py），这里只判。"""
    p: List[str] = []
    n = worst = 0
    cfg = cap.get("mr") or {}
    stage = (cfg.get("screen") or {}).get("stage")
    if stage:
        reply = ((cfg.get("replay") or {}).get("model_status") or {}).get("screen", "")
        flags = dict(kv.split("=", 1) for kv in reply.split() if "=" in kv)
        if stage not in M.SCREEN_STAGES or any(
                flags.get(k) != ("on" if k == stage else "off") or
                flags.get("n_" + k) != str(2 * len(model) if k == stage else 0) for k in M.SCREEN_STAGES):
            p.append("屏端处理开关或双眼处理次数不符：%s" % reply)
    for f in model:
        c = f.get("mr_carrier")
        who = "帧号 %s" % f.get("seq")
        if not c:
            p.append("%s不是双倍宽的 MR 测试图案（%s）" % (who, f.get("problem") or "内容 %r" % f.get("content")))
            continue
        n += 1
        for r in M.REGIONS:
            if not c[r]["samples"]:
                p.append("%s%s没有抽样点" % (who, M.REGION_TITLES[r]))
            worst = max(worst, c[r]["max_abs"])
            if c[r]["bad"]:
                fb = c[r].get("first_bad") or {}
                p.append("%s%s：%d 个抽样点不符合图案定义，例如 %s 眼 (%s,%s) RGB %s / Alpha %s，应当是 %s / %s" % (
                    who, M.REGION_TITLES[r], c[r]["bad"], fb.get("eye"), fb.get("x"), fb.get("y"), fb.get("rgb"),
                    fb.get("alpha"), fb.get("want_rgb"), fb.get("want_alpha")))
        if c.get("band_alpha_bad"):
            p.append("%s：帧号标记带的位置右半不是 255（%d 个点）" % (who, c["band_alpha_bad"]))
    if not model:
        p.append("没有可查的帧（模型一帧都没有收到）")
    put("mr-carrier", p[:4], "%d 帧：左半 = 颜色 × Alpha、右半 = Alpha，三类区域的抽样点全部符合图案定义（最大偏差 %d），"
        "标记带的位置右半是 255" % (n, worst))
    p = _mr_camera_problems(model) if model else ["没有可查的帧"]
    used = sorted({(f["mr"]["expect"][e]["cam_frame"]) for f in model if f.get("mr") for e in "LR"
                   if f["mr"]["expect"][e]["cam_frame"] is not None})
    put("mr-camera", p[:4], "%d 帧 × 2 只眼：相机帧号、曝光时刻、显示时刻都与开发工具推出的相同（用到相机帧 %s）"
        % (len(model), _fmt(used, 8)))
    for r in M.REGIONS:
        pr, ok = _mr_region_problems(left, right, r)
        put("mr-" + r, pr[:3] + (["……另有 %d 条" % (len(pr) - 3)] if len(pr) > 3 else []), ok)


def _judge_mr_disturbance(cap: Dict, dist: Dict, put) -> None:
    """扰动用例的两个检查点：扰动确实发生了（mr-disturbance），之后恢复了（mr-recovery）。恢复后的那一段是一份
    完整的采集结果（cap["mr"]["post"]），把它当作一段稳态再判一遍。"""
    kind = dist.get("kind")
    post = (cap.get("mr") or {}).get("post")
    p: List[str] = []
    ok = ""
    if kind == "camera-stall":
        eyes = sorted({e.get("eye") for e in dist.get("stalled") or []})
        if eyes != ["L", "R"]:
            p.append("模型没有给两只眼都记断流（记了 %s）" % (eyes or "无"))
        if not dist.get("abnormal"):
            p.append("模型没有上报相机异常")
        during = dist.get("during") or []
        inputs = [f for f in during if f.get("kind") in ("in", "test") and f.get("mr")]
        stalled = [f for f in inputs if any(v["stalled"] for v in f["mr"]["expect"].values())]
        p.extend(_mr_camera_problems(stalled))
        held = []
        for eye in "LR":
            predicted = [(f["seq"], f["mr"]["expect"][eye]) for f in stalled if f["mr"]["expect"][eye]["stalled"]]
            panels = [f for f in during if f.get("kind") == "eye" + eye and f.get("mr") and f["mr"]["expect"]["stalled"]]
            held.extend(panels)
            ids = [int(e["held"]) for e in dist.get("stalled") or [] if e.get("eye") == eye]
            if len(ids) != 1 or {v["cam_frame"] for _, v in predicted} != set(ids):
                p.append("%s 眼断流保持的相机帧号不符" % eye)
            if len({v["head_time"] for _, v in predicted}) < 2:
                p.append("%s 眼断流期间不足两个头部样本" % eye)
            if [(f["seq"], f["mr"]["expect"]) for f in panels] != predicted:
                p.append("%s 眼断流期间输入和面板不配对" % eye)
            if any(not f["mr"]["regions"][r]["samples"] for f in panels for r in M.REGIONS):
                p.append("%s 眼断流期间没有抽样点" % eye)
        if not held:
            p.append("断流期间没有采到面板输出")
        bad = [f for f in held if any(f["mr"]["regions"][r]["bad"] for r in M.REGIONS)]
        if bad:
            fb = next((bad[0]["mr"]["regions"][r] for r in M.REGIONS if bad[0]["mr"]["regions"][r]["bad"]), {})
            p.append("断流期间 %d 帧次的面板不是“最后那个相机帧按当前位姿重投影”的结果（例如帧号 %s：%d 个抽样点不符）"
                     % (len(bad), bad[0].get("seq"), fb.get("bad", 0)))
        if dist.get("display_before") is not None and "state=abnormal" not in str(dist.get("display_before")):
            p.append("相机异常上报之后显示服务的状态不是 abnormal：%s" % dist.get("display_before"))
        note = ""
        if not dist.get("model_status") or not dist.get("camera_period_ns") or dist.get("predicted_display_ns") is None:
            p.append("缺少断流时刻、相机曝光周期或模型状态")
        if dist.get("model_status") is not None:      # 模型自己报的曝光周期和“冻住面板”的次数（hook eyes mr）
            said = dict(kv.split("=", 1) for kv in str(dist["model_status"]).split() if "=" in kv)
            if dist.get("camera_period_ns") and said.get("camperiod") != str(dist["camera_period_ns"]):
                p.append("模型报的相机曝光周期是 %s ns，按相机目录算是 %s ns" % (said.get("camperiod"), dist["camera_period_ns"]))
            was = dict(kv.split("=", 1) for kv in str(dist.get("model_status_before") or "").split() if "=" in kv)
            after = dict(kv.split("=", 1) for kv in str(dist.get("model_status_after") or "").split() if "=" in kv)
            if said.get("stall") != str(cap["mr"].get("stall_threshold", 3)):
                p.append("模型断流门限不符")
            if after and after.get("hold") != said.get("hold"):
                p.append("恢复前模型冻住过面板")
            if said.get("hold") != was.get("hold", "0"):
                p.append("断流期间模型冻住过面板（hold 从 %s 变成 %s），应该一直按当前位姿重投影" % (was.get("hold", "0"), said.get("hold")))
            note = "；模型报的曝光周期 %s ns 和按相机目录算的一致，断流期间没有冻住过面板（hold 没有变）" % said.get("camperiod")
        if dist.get("predicted_display_ns") is not None:
            at = sorted({int(e["display"]) for e in dist.get("stalled") or [] if str(e.get("display", "")).lstrip("-").isdigit()})
            if at != [int(dist["predicted_display_ns"])]:
                p.append("模型判断流的显示时刻是 %s ns，按相机目录和门限推出来的是 %s ns" % (at, dist["predicted_display_ns"]))
        sch = dist.get("schedule")
        if sch:                                       # GPU 路线：另对排定的时间线（时钟 = (帧号 − 1) × 间隔），不经相机目录
            want = (int(sch["expected_stall_frame_no"]) - 1) * int(sch.get("interval_ns") or M.INTERVAL_NS[72])
            at = sorted({int(e["display"]) for e in dist.get("stalled") or [] if str(e.get("display", "")).lstrip("-").isdigit()})
            if at != [want]:
                p.append("模型判断流的显示时刻是 %s ns，按排定的时间线（gpu_timeline 帧号 %s 起断流，模型收到的第一个这样的帧是 %s）"
                         "应当是 %d ns" % (at, sch.get("stall_frame"), sch["expected_stall_frame_no"], want))
            note += "；断流落在排定的帧号 %s（gpu_timeline 写的是 %s）" % (sch["expected_stall_frame_no"], sch.get("stall_frame"))
        ok = ("两只眼都判了断流（保持相机帧 %s），上报了相机异常 %d 次，断流期间 %d 帧次的面板都是最后那个相机帧按当前位姿重投影的结果%s" % (
            _fmt(sorted({int(e["held"]) for e in dist.get("stalled") or []})), len(dist.get("abnormal") or []), len(held),
            "；显示服务进了 abnormal（整次运行里屏不亮时一共拦下 %d 帧，含开屏之前的）" % dist.get("gated", 0)
            if dist.get("display_before") is not None else "")) + note
    elif kind == "hz-switch":
        evs = [e for e in dist.get("events") or [] if str(e.get("hz")) == "90" and str(e.get("interval")) == str(M.INTERVAL_NS[90])]
        if not evs:
            p.append("模型没有记下切到 90 Hz（间隔 %d ns）的时钟事件" % M.INTERVAL_NS[90])
        o = dist.get("output") or {}
        if o.get("problem"):
            p.append(o["why"])
        if o.get("output") and not M.matches_mode((o.get("steady") or {}).get("current"), *cap["mode"]["size"],
                                                    90 if o.get("switched") else 72):
            p.append("恢复段结束时合成器的输出模式不符")
        if o.get("set") and not o.get("switched") and not o.get("unavailable"):
            p.append("合成器的输出没有换到 90 Hz 的模式：%s" % (o["set"].get("reply") or o["set"].get("after")))
        ok = "模型记下了时钟事件：hz=90，间隔 %d ns；合成器一侧的输出模式%s" % (
            M.INTERVAL_NS[90], "也换到了 90 Hz" if o.get("switched") else "没有换（%s）" % (o.get("why") or "没有记录"))
    elif kind == "svc-reset":
        if not dist.get("events"):
            p.append("模型没有记下显示服务复位")
        ok = "模型记下了显示服务复位 %d 次" % len(dist.get("events") or [])
    elif kind == "compositor-restart":
        pre, after = _seqs(cap.get("model") or []), _seqs((post or {}).get("model") or [])
        if not pre or not after or min(after) >= max(pre):
            p.append("帧号没有重新开始（重启前到 %s，重启后从 %s 起）" % (max(pre or [0]), min(after or [0])))
        ok = "帧号重新开始了：重启前到 %d，重启后从 %d 起" % (max(pre or [0]), min(after or [0]))
    else:
        p.append("不认识的扰动：%r" % kind)
    put("mr-disturbance", p, ok)

    p = []
    if not post:
        p.append("没有恢复后的一段")
    else:
        sub = judge(post)
        ff = E.first_failure(sub)
        if ff:
            p.append("恢复后的一段里 %s 没有通过：%s" % (ff["id"], ff["actual"]))
        if "display_after" in dist and "state=on" not in str(dist.get("display_after")):
            p.append("恢复后屏不是开的：%s" % dist.get("display_after"))
        if kind == "camera-stall":
            eyes = sorted({e.get("eye") for e in dist.get("recovered") or []})
            if eyes != ["L", "R"]:
                p.append("模型没有给两只眼都记恢复（记了 %s）" % (eyes or "无"))
            # 恢复事件可能早于同帧的 AP 截屏，首个新帧这时是 post 的第一帧。两段按输入序号互斥。
            recovered = [f for f in inputs + (post.get("model") or []) if f.get("mr")
                         and any(v["recovered"] for v in f["mr"]["expect"].values())]
            p.extend(_mr_camera_problems(recovered))
            expected = sorted((eye, str(v["cam_frame"]), str(f["mr"]["t"])) for f in recovered
                              for eye, v in f["mr"]["expect"].items() if v["recovered"])
            actual = sorted((e["eye"], str(e["camframe"]), str(e.get("display"))) for e in dist.get("recovered") or [])
            if not expected or expected != actual:
                p.append("恢复事件与新相机帧不符：%s，应为 %s" % (actual, expected))
            sch = dist.get("schedule")
            if sch:                                   # GPU 路线：恢复的显示时刻另对排定的时间线
                want = (int(sch["expected_recover_frame_no"]) - 1) * int(sch.get("interval_ns") or M.INTERVAL_NS[72])
                at = sorted({int(e["display"]) for e in dist.get("recovered") or []
                             if str(e.get("display", "")).lstrip("-").isdigit()})
                if at != [want]:
                    p.append("模型记恢复的显示时刻是 %s ns，按排定的时间线（gpu_timeline 帧号 %s 恢复，模型收到的第一个这样的帧是 %s）"
                             "应当是 %d ns" % (at, sch.get("recover_frame"), sch["expected_recover_frame_no"], want))
        if kind == "hz-switch":
            fr = [f for f in post.get("model") or [] if f.get("mr") and isinstance(f.get("seq"), int)]
            wrong = [(a["seq"], b["seq"]) for a, b in zip(fr, fr[1:])
                     if b["mr"]["t"] - a["mr"]["t"] != (b["seq"] - a["seq"]) * M.INTERVAL_NS[90] or b["mr"]["hz"] != 90]
            if wrong or len(fr) < 2:
                p.append("切换后的帧间隔不是 %d ns（帧号 %s）" % (M.INTERVAL_NS[90], wrong[:2] or "不足两帧"))
        if not p:
            n = len(post.get("model") or [])
            ok = "恢复后的 %d 帧里 %d 个检查点全部重新通过%s%s" % (
                n, len(sub), "，屏是开的" if "display_after" in dist else "",
                "，帧间隔 %d ns" % M.INTERVAL_NS[90] if kind == "hz-switch" else
                "，两只眼都有恢复记录" if kind == "camera-stall" else "")
    put("mr-recovery", p, ok)


def _judge_dfs_meta(cap: Dict, model: Sequence[Dict], put) -> None:
    """dfs-meta：模型收到的每一帧的元数据。三路各自独立：开发工具从像素里解的、运行时日志里记的、模型自己报的。"""
    p: List[str] = []
    logged = (cap.get("source") or {}).get("runtime_meta_values")
    crcs = set()
    n = 0
    for f in model:
        meta = f.get("meta")
        who = "帧号 %s" % f.get("seq")
        if not meta:
            p.append("%s没有元数据的解码结果" % who)
            continue
        n += 1
        verdict_ = f.get("model_dfs")
        for eye, name in (("L", "左眼"), ("R", "右眼")):
            m = meta.get(eye) or {"valid": False, "issues": [{"id": "missing", "text": "没有这只眼的元数据"}]}
            mv = (verdict_ or {}).get(eye)
            accepted = mv is not None and mv.get("zones") == "frame" and str(mv.get("issues")) == "0"
            if not m.get("valid"):
                p.append("%s%s的元数据无效：%s%s" % (who, name, "；".join("%s（%s）" % (i["text"], i["id"]) for i in m["issues"][:2]),
                                               "；模型却按它展开了" if accepted else
                                               "；模型的结论 zones=%s issues=%s" % (mv.get("zones"), mv.get("issues")) if mv else ""))
                continue
            crcs.add(m.get("crc_read"))
            if verdict_ is not None and not accepted:
                p.append("%s%s：开发工具解出的元数据有效，模型%s" % (
                    who, name, "没有报这只眼的结论" if mv is None else
                    "却没有按它展开（zones=%s，issues=%s）" % (mv.get("zones"), mv.get("issues"))))
        lv, rv = (meta.get("L") or {}).get("values"), (meta.get("R") or {}).get("values")
        if lv is not None and rv is not None and lv != rv:
            p.append("%s两只眼的元数据不同" % who)
        if logged and lv is not None and not f.get("replay") and lv != logged:
            p.append("%s像素里的元数据与运行时日志里记的不同" % who)
    if not model:
        p.append("没有可查的帧（模型一帧都没有收到）")
    more = len(p) - 4
    put("dfs-meta", p[:4] + (["……另有 %d 条" % more] if more > 0 else []),
        "%d 帧 × 2 只眼的元数据全部有效（CRC %s），两眼相同%s%s" % (
            n, "、".join(sorted(c for c in crcs if c)) or "?",
            "，与运行时日志里记的相同" if logged else "",
            "，模型按帧内元数据展开" if any(f.get("model_dfs") for f in model) else ""))


def _judge_dfs_error(left: Sequence[Dict], right: Sequence[Dict], put) -> None:
    """error-*：面板输出对参考图的误差，分三类区域。统计在采集时逐帧算好（psl/dfs.py analyse），这里只判。"""
    for cls in D.CLASSES:
        p: List[str] = []
        worst_max, worst_mean, pixels, frames = 0, 0.0, 0, 0
        for name, fs in (("左眼", left), ("右眼", right)):
            if not fs:
                p.append("%s没有可比的帧" % name)
            for f in fs:
                err = f.get("err")
                if not err:
                    p.append("帧号 %s %s没有误差统计：%s" % (f.get("seq"), name, f.get("err_note") or "没有采集"))
                    continue
                e = err[cls]
                frames += 1
                pixels = e["pixels"]
                worst_max, worst_mean = max(worst_max, e["max_abs"]), max(worst_mean, e["mean_abs"])
                if e["over_limit"] or e["truncated"]:
                    fb = e.get("first_bad") or {}
                    p.append("帧号 %s %s：%d 个像素超过上限%s，最大误差 %d%s" % (
                        f.get("seq"), name, e["over_limit"], "（没有算完）" if e["truncated"] else "", e["max_abs"],
                        "；第一个 (%d,%d) 实际 %s 期望 %s 上限 %d" % (fb["x"], fb["y"], fb["got"], fb["want"], fb["limit"])
                        if fb else ""))
        more = len(p) - 3
        put("error-" + cls, p[:3] + (["……另有 %d 条" % more] if more > 0 else []),
            "%d 帧次（左右眼合计），每帧次 %d 个像素：最大误差 %d，平均误差最大 %.4f，超过上限的像素 0 个"
            % (frames, pixels, worst_max, worst_mean))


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


def synthetic_dpu_capture(fault: Optional[str] = None, frames: int = 10, first: int = 40) -> Dict:
    """造一份 DPU 模式的采集结果（不经过任何模型，只检验判定）。fault：None | replay | swap | inject:<改法>
    （psl/dfs.py MUTATIONS；inject:zones 是元数据有效但面板的中心区误差超限）。"""
    link, panel = [4160, 2176], [3552, 3840]
    good = D.default_meta()

    def meta(values: List[int]) -> Dict:
        m = D.check_meta(values, [2080, 2176], panel)
        m["values"] = list(values)
        return m

    def err(bad: Optional[str] = None) -> Dict:
        out = {c: {"pixels": 1000, "differing": 0, "max_abs": 0, "mean_abs": 0.0, "over_limit": 0, "first_bad": None,
                   "truncated": False, "limit": "2 + 参考图在所在块里的取值范围"} for c in D.CLASSES}
        if bad:
            out[bad].update(differing=500, max_abs=255, mean_abs=120.0, over_limit=500,
                            first_bad={"x": 1300, "y": 2000, "got": [0, 0, 255], "want": [255, 255, 255], "limit": 2})
        return out

    step = 11111111
    ap = [{"seq": first + i, "aux_seq": first + i, "eye": None, "size": link, "t_ns": 10 ** 9 + i * step,
           "digest": "%064x" % (first + i)} for i in range(frames)]
    model = [{"seq": f["seq"], "reported_seq": f["seq"], "eye": None, "size": link, "t_ns": f["t_ns"] + 1000,
              "digest": f["digest"], "meta": {"L": meta(good), "R": meta(good)},
              "model_dfs": {e: {"zones": "frame", "issues": "0", "redundancy": "0", "crc": "x/x"} for e in "LR"}} for f in ap]

    def out(f: Dict, eye: str, band: str, bad: Optional[str] = None) -> Dict:
        return {"seq": f["seq"], "reported_seq": f["seq"], "eye": eye, "eye_band": band, "size": panel,
                "t_ns": f["t_ns"] + 2000, "err": err(bad)}

    left = [out(f, "L", "L") for f in model]
    right = [out(f, "R", "R") for f in model]
    k = frames // 2
    if fault == "replay":
        for side in (left, right):
            side[k] = dict(side[k - 1], t_ns=side[k]["t_ns"])
            side[k + 1] = dict(side[k - 1], t_ns=side[k + 1]["t_ns"])
    elif fault == "swap":
        for i in range(k, k + 3):
            left[i].update(eye="R")
            right[i].update(eye="L")
    elif fault and fault.startswith("inject:"):
        kind = fault.split(":", 1)[1]
        vals = D.mutate_meta(good, kind)
        valid = D.check_meta(vals, [2080, 2176], panel)["valid"]
        n = 900000
        inj = {"seq": n, "reported_seq": n, "eye": None, "size": link, "t_ns": ap[-1]["t_ns"] + 5 * step, "replay": True,
               "digest": "%064x" % n, "meta": {"L": meta(vals), "R": meta(vals)},
               "model_dfs": {e: {"zones": "frame" if valid else "preset", "issues": "0" if valid else "1",
                                 "redundancy": "0", "crc": "x/y"} for e in "LR"}}
        model.append(inj)
        for side, eye in ((left, "L"), (right, "R")):
            o = out(inj, eye, eye, "centre" if valid else None)
            if not valid:
                o["err"], o["err_note"] = None, "没有可用的分区（输入帧的元数据无效）"
            side.append(o)
    elif fault is not None:
        raise ValueError("未知的故障：%r" % fault)
    return {"schema": CAPTURE_SCHEMA,
            "mode": {"link": "dpu", "size": link, "panel_size": panel, "refresh_hz_nominal": 90, "path": "window",
                     "eye_split": "lr", "format": "实验格式"},
            "ap": ap, "model": model, "left": left, "right": right,
            "source": {"runtime_meta_values": list(good)},
            "rpc": [{"t_ns": 10 ** 9 - 5000, "name": "display_on", "args": {"mode": "dpu", "fps": "90", "res": "0"}}]}


def synthetic_mr_capture(fault: Optional[str] = None, frames: int = 4, first: int = 18) -> Dict:
    """造一份 MR 的采集结果（不经过任何模型，只检验判定）。fault：None | gamma | stall | hz | svc-reset | restart |
    inject:alpha-invert | inject:cam-stale | inject:no-recover（MR_CASES 的第三列）。"""
    link, panel = [7104, 3840], [1776, 3840]
    known = {c[2]: c[0] for c in MR_CASES}
    screens = [c[2] for c in MR_CASES if c[0].startswith("screen-")]
    if fault not in known:
        raise ValueError("未知的故障：%r" % fault)

    def regions(bad: Sequence[str] = ()) -> Dict:
        out = {r: {"samples": 1000, "bad": 0, "max_abs": 0, "neighbour": 0, "first_bad": None} for r in M.REGIONS}
        for r in bad:
            out[r].update(bad=900, max_abs=240, first_bad={"x": 4, "y": 20, "got": [0, 0, 0], "want": [200, 210, 225], "limit": 2})
        return out

    def seg(lo: int, n: int, hz: int = 72, t_first: Optional[int] = None, bad: Sequence[str] = (), stale: bool = False,
            silent: bool = False, replay: bool = False) -> Dict:
        iv = M.INTERVAL_NS[hz]
        t0 = (lo - 1) * iv if t_first is None else t_first
        cap = {"schema": CAPTURE_SCHEMA,
               "mode": {"link": "mr", "size": link, "panel_size": panel, "refresh_hz_nominal": 72, "path": "window",
                        "eye_split": "lr", "format": "实验格式", "min_frames": 4},
               "ap": [], "model": [], "left": [], "right": [],
               "rpc": [{"t_ns": 10 ** 9 - 5000, "name": "display_on", "args": {"mode": "bypass", "fps": "72", "res": "0"}}],
               "mr": {"format": "实验格式", "case": known[fault], "disturbance": None, "post": None}}
        for i in range(n):
            seq, t = lo + i, t0 + i * iv
            wall = 10 ** 9 + seq * 20 * 10 ** 9
            exp = {e: {"camera": k, "cam_frame": 2 * seq + 1 + k, "expose": t, "image": "cam%d-%06d.ppm" % (k, 2 * seq + 1 + k),
                       "new": True, "no_new": 0, "stalled": False, "recovered": False, "head_time": t}
                   for k, e in enumerate("LR")}
            said = {} if silent else {e: {"mr_cam": {"camframe": str(exp[e]["cam_frame"] - (2 if stale else 0)),
                                                     "expose": str(t - (iv if stale else 0)), "display": str(t)},
                                          "mr_blend": {"clip": "0", "alphadis": "0"}} for e in "LR"}
            cap["ap"].append({"seq": seq, "aux_seq": seq, "eye": None, "size": link, "t_ns": wall, "digest": "%064x" % seq})
            mf = {"seq": seq, "reported_seq": seq, "eye": None, "size": link, "t_ns": wall + 1000, "digest": "%064x" % seq,
                  "content": "LR", "mr_carrier": dict(regions(), band_alpha_bad=0), "mr": {"t": t, "hz": hz, "expect": exp},
                  "mr_model": said}
            if replay:
                mf["replay"] = True
            cap["model"].append(mf)
            for side, e in (("left", "L"), ("right", "R")):
                cap[side].append({"seq": seq, "reported_seq": seq, "eye": None, "eye_check": "mr-opaque", "eye_band": e,
                                  "size": panel, "t_ns": wall + 2000,
                                  "mr": {"t": t, "hz": hz, "expect": exp[e], "regions": regions(bad)}})
        return cap

    if fault in [None, "layers", "inject:alpha-invert", "inject:cam-stale"] + screens:
        cap = seg(first, frames, bad=("transparent", "opaque") if fault == "inject:alpha-invert" else (),
                  stale=fault == "inject:cam-stale", replay=fault not in (None, "layers"))
        if fault in screens:
            cap["mr"]["screen"] = {"stage": fault}
            flags = ["%s=%s n_%s=%d" % (k, "on" if fault == k else "off", k, 2 * frames if fault == k else 0)
                     for k in M.SCREEN_STAGES]
            cap["mr"]["replay"] = {"model_status": {"screen": "ok " + " ".join(flags)}}
        if fault == "layers":
            cap["mr"].update(case="multi-layer", pattern="mrquads", limits=M.limits_for("mrquads"))
        return cap
    cap = seg(first, frames)
    cap["mode"]["min_frames"] = 2
    last_t = cap["model"][-1]["mr"]["t"]
    if fault in ("stall", "inject:no-recover"):
        gap = seg(first + frames, 5)
        during = []
        for i, f in enumerate(gap["model"]):
            t = f["mr"]["t"]
            for k, eye in enumerate("LR"):
                n = (55 if i < 4 else 63) + k
                expose = last_t - 12 * M.INTERVAL_NS[72] + 3000000 if i < 4 else t - 10000000
                f["mr"]["expect"][eye].update(cam_frame=n, expose=expose, new=i == 4, stalled=i < 4, recovered=i == 4)
                f["mr_model"][eye]["mr_cam"].update(camframe=str(n), expose=str(expose))
                during.append(dict(gap[("left", "right")[k]][i], kind="eye" + eye))
            during.append(dict(f, kind="in"))
        start = gap["model"][0]["mr"]["t"]
        cap["mr"]["disturbance"] = {
            "kind": "camera-stall", "predicted_frame": first + frames,
            "stalled": [{"eye": e, "held": str(55 + k), "frames": "12", "display": str(start)} for k, e in enumerate("LR")],
            "abnormal": [{"svc": "XrDisplay"}], "gated": 1,
            "model_status": "dir=/x recs=120 stall=3 camperiod=55555556 stalled=on hold=0 stallev=2 recovered=0",
            "camera_period_ns": 55555556, "predicted_display_ns": start,
            "recovered": [] if fault == "inject:no-recover" else [{"eye": e, "camframe": str(63 + k), "display": str(t)} for k, e in enumerate("LR")],
            "display_before": "ok on=1 state=abnormal", "display_after": "ok on=1 state=on",
            "during": during}
        cap["mr"]["post"] = seg(first + frames + 5, frames, silent=fault == "inject:no-recover")
    elif fault == "hz":
        cap["mr"]["disturbance"] = {"kind": "hz-switch", "display_after": "ok on=1 state=on",
                                    "output": {"switched": False, "why": "模式表里 7104x3840 只有 [72000] mHz，没有 90 Hz 的"},
                                    "events": [{"hz": "90", "interval": str(M.INTERVAL_NS[90]), "t": str(last_t)}]}
        cap["mr"]["post"] = seg(first + frames, frames, hz=90, t_first=last_t + M.INTERVAL_NS[90])
    elif fault == "svc-reset":
        cap["mr"]["disturbance"] = {"kind": "svc-reset", "events": [{"n": "1", "hz": "72"}],
                                    "display_after": "ok on=1 state=on"}
        cap["mr"]["post"] = seg(first + frames, frames)
    else:
        cap["mr"]["disturbance"] = {"kind": "compositor-restart", "display_after": "ok on=1 state=on"}
        cap["mr"]["post"] = seg(3, frames, t_first=last_t + M.INTERVAL_NS[72] * 3)
    return cap


# ---------------------------------------------------------------- 运行
def run_case(name: str, live: Optional[LiveAdapter], replay: Optional[Dict] = None, link: str = "bypass") -> Dict:
    """跑一个用例，返回 {name, title, status, seconds, detail, stages, capture}。没有适配器、也没有回放数据 →
    PENDING；缺本地依赖 → SKIP；采集本身没做成 → FAIL（检查点都没走到）。"""
    _, title, fault, expect = next(c for c in cases_for(link) if c[0] == name)
    t0 = time.time()
    base = {"name": name, "title": title, "seconds": 0.0, "capture": None, "expect_fail_at": expect}
    if replay is None and live is None:
        return dict(base, status="PENDING", detail=PENDING_REASON, stages=model_stages("PENDING", link=link))
    if replay is None:
        missing = live.prereqs()
        if missing:
            return dict(base, status="SKIP", detail="缺本地依赖：" + "；".join(missing), stages=model_stages("SKIP", link=link))
        try:
            cap = live.capture(name, fault)
        except C.PslError as e:
            return dict(base, status="FAIL", seconds=time.time() - t0, detail=str(e).replace(str(Path.home()), "~"),
                        stages=model_stages("NOT_RUN", link=link))
    else:
        cap = replay
    bad = validate_capture(cap)
    if bad:
        raise C.PslError("采集结果的格式不对：%s" % "；".join(bad))
    stages = judge(cap)
    status, detail = verdict(stages, expect)
    return dict(base, status=status, seconds=time.time() - t0, detail=detail, stages=stages, capture=cap)


REFDEC_TITLE = "宿主侧参考解码器对照（另一份独立实现解同一帧）"


def refdec_result(rd: Optional[Dict]) -> Dict:
    """DPU 现场运行的参考解码器对照（M5.9）：以前只在报告里写一行，没跑或对不上都不影响结果，干净检出里参考解码器
    没有构建时这项对照悄悄缺席。现在单列成一项：没跑 → SKIP（计入跳过项），退出码不是 0、缺一只眼或与模型的
    输出不同 → FAIL，两只眼都逐像素相同 → PASS。"""
    base = {"name": "refdec", "title": REFDEC_TITLE, "seconds": 0.0, "capture": None, "expect_fail_at": None, "stages": []}
    if not rd or not rd.get("ran"):
        return dict(base, status="SKIP", detail="参考解码器没有跑：%s" % ((rd or {}).get("why") or "没有结果"))
    if rd.get("exit") != 0:
        return dict(base, status="FAIL", detail="参考解码器的退出码是 %s" % rd.get("exit"))
    bad = []
    for eye in "LR":
        e = (rd.get("eyes") or {}).get(eye) or {}
        eq = next((v for k, v in e.items() if k.startswith("equals_model")), None)
        why = e.get("problem") or e.get("model_problem")
        if why or eq is not True:
            bad.append("%s眼%s" % ({"L": "左", "R": "右"}[eye], "：" + why if why
                                   else "与模型的输出不同" if eq is False else "没有比较"))
    if bad:
        return dict(base, status="FAIL", detail="；".join(bad))
    return dict(base, status="PASS", detail="第 %s 帧，左右眼都与模型的输出逐像素相同（顶部标记行除外）" % rd.get("frame"))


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


# DPU 链路模式（DFS 实验格式）下虚拟链路与原厂链路的差异
# --gpu（M5.10）：DIFFERENCES 里说软件渲染和 2D 显卡的两条只对 --gpu none 成立。换成 GPU 路线的说法，
# 显卡和驱动的具体差别取自后端描述的 selftest.frames.gpu.differences_from_vendor（EmuAdapter 放进 extra["gpu_differences"]）。
GPU_REPLACED = ("标称 72 Hz 只是模式里的数：软件渲染下", "虚拟显卡是 virtio-gpu（2D）")
GPU_COMMON = [
    "标称 72 Hz 只是模式里的数：这里不验证刷新时序、丢帧时序和模式切换；GPU 路线的合成帧率另行测量，不在 displaytest 里判",
    "内核是主线模拟内核（加 virtio-gpu blob 对齐和部分映射的回移），没有原厂显示驱动。租约路径用的头显时序和 non-desktop "
    "属性来自模拟内核的测试补丁",
]


def gpu_differences(diffs: List[str], extra: Dict) -> List[str]:
    gpu = extra.get("gpu") or "none"
    if gpu == "none":
        return diffs
    kept = [d for d in diffs if not d.startswith(GPU_REPLACED)]
    own = list(extra.get("gpu_differences") or []) or ["客体 GPU 路线是 %s（后端描述没有写明与原厂的差别）" % gpu]
    return kept + GPU_COMMON + own


DIFFERENCES_DPU = [
    "格式是实验格式：编码器（合成器）只照 AP 侧一份格式记录写，解码器（模型和参考解码器）只照 Vivian 侧一份写；"
    "两份记录都是静态分析得来的，没有原厂帧或真机验证，不能叫原厂兼容",
    "载体层（元数据怎样放进像素）只有 AP 侧一份证据，编码器、模型、参考解码器和开发工具在这一层同源：对上不算独立验证",
    "元数据行在首行还是末行、哪一半是左眼、眼图旋转的方向、是否镜像、没有眼动数据时的分区（这里是居中）、"
    "结构里 12 个常量（这里是占位的 0）都是假设",
    "压缩区怎样取样没有证据：编码器用盒式平均，模型的展开用最近邻，都是各自定的实验规则。记录里原厂默认的滤波器是 "
    "Lanczos3，模型不是它的画质模型，这里的误差数字只说明几何对得上",
    "元数据无效时硬件怎样处理没有证据：模型按假设用开机预设出图并记下问题。损坏的元数据是从模型输入处注入的"
    "（拿正向用例的一帧改掉元数据再交给模型），不经过合成器、虚拟显卡和上屏路径",
    "帧号是测试标记：合成器在链路帧左下角画 64 格黑白标记带（元数据行占了首行），模型在面板输出的左上角再画一条；"
    "原厂链路上没有这些。结构里没有帧号、时间和眼别",
    "没有 DSC 压缩与解压（元数据行经过 DSC 之后还读不读得出没有验证）、没有 DSI 电气时序、没有 Alpha 合成和色彩校正、"
    "没有镜片畸变表（畸变函数是恒等的）",
    "显示状态服务（开屏、关屏）的请求和回复布局、全部返回码、就绪延时都是脚手架自己定的；开屏请求由用户态的测试程序"
    "直接发给模型",
    "标称 90 Hz 只是模式里的数：软件渲染下合成器几秒才出一帧，不验证刷新时序。虚拟显卡是 virtio-gpu（2D），内核是"
    "主线模拟内核，没有原厂显示驱动",
    "AP 侧的帧来自宿主对虚拟显卡扫描输出的截屏（采样）；模型侧的帧来自模型在刷新事件上的取帧点（每次刷新）",
]

# MR 透视（--link mr）下虚拟链路与原厂链路的差异：全部是实验格式
DIFFERENCES_MR = [
    "Alpha 的载体是实验格式：链路帧加宽一倍，右半是 Alpha 图。两份格式记录都没有 Alpha 怎样随链路帧传到 Vivian 的证据，"
    "这个摆法只借用了 AP 侧一个“宽度是链路帧两倍”的属性的数字；只有模拟的 Vivian 认识它",
    "混合是实验格式：输出 = 图形 + (1 − Alpha) × 相机，图形在编码值上预乘。原厂是否预乘、在哪个域里混合都没有证据",
    "相机画面是模拟器渲染的虚拟房间（320×240，曝光周期 55555556 ns），标定是编出来的整数；原厂的相机标定格式没有分析过。"
    "重投影只做一个 2 米处的平面的单应，没有深度、没有畸变模型、没有时间插值：只有 2 米附近的东西位置是对的",
    "屏端处理（色差、亮度均匀性、Gamma、色调映射、3D LUT）的顺序、算法和表都是模型自己定的；表由公式生成，不是标定数据。"
    "五级可各自打开一张非直通表；多级同时打开和各级的先后顺序只在模型的单元级测试里验证",
    "时序用虚拟时钟：模拟时间按帧间隔推进，不读宿主的真实耗时。窗口路径另查合成器模式，租约只切模型，"
    "没有模拟真机换模式时的黑屏和重同步。吞吐和延迟单列，和模拟时间无关",
    "相机断流的判定（连着 3 个相机曝光周期没有新帧）、断流期间继续按当前位姿重投影最后那个相机帧、上报相机异常、显示服务进 abnormal 后由 AP 清除并重新开屏，"
    "都是实验约定；断流期间屏不亮时模型不收帧也是脚手架的行为。这里由开发工具顶替 AP 驱动做恢复",
    "模型显示服务复位（eyes svc-reset）模拟的是模型一侧忘掉时钟和断流状态；真机 Vivian 侧服务复位的后果未知",
    "帧号是测试标记（Bypass 左上角、DPU 左下角的标记带，Alpha 半边同样的位置写 255）；没有 DSC、没有 DSI 电气时序。链路帧是 Bypass 的"
    " 7104×3840；DPU 的 8320×2176 只做了正向的同屏用例（--link mr-dpu）",
    "故障注入和屏端处理的用例不接合成器：模型换成带那个属性的一次启动，重放正向运行留下的一帧链路帧",
    "AP 侧的帧来自宿主对虚拟显卡扫描输出的截屏（采样）；模型侧的帧来自模型在刷新事件上的取帧点",
]
MR_EXPERIMENTAL = ["Alpha 载体（双倍宽链路帧）", "混合公式和预乘的域", "相机目录的格式和合成标定", "平面单应重投影",
                   "屏端处理各级的顺序、算法和表", "虚拟时钟和刷新率切换", "相机断流的判定、保持和上报", "显示服务复位的语义"]


def _mr_section(results: Sequence[Dict], extra: Dict) -> Optional[Dict]:
    """证据记录里 MR 要记的：这一帧用的相机帧号和模拟时间、三类区域的偏差和上限、哪些是实验格式、吞吐、M3 验收项的对应。"""
    by = {r["name"]: r for r in results}
    main = by.get("chain")
    status = lambda n: by[n]["status"] if n in by else "NOT_RUN"      # noqa: E731

    def item(text: str, cases: Sequence[str], checkpoints: Sequence[str], note: str) -> Dict:
        sts = [status(c) for c in cases]
        return {"item": text, "cases": {c: status(c) for c in cases}, "checkpoints": list(checkpoints),
                "status": "FAIL" if "FAIL" in sts else "PASS" if all(x == "PASS" for x in sts) else
                "NOT_RUN" if all(x == "NOT_RUN" for x in sts) else "INCOMPLETE", "note": note}

    path = extra.get("path")
    hz_cap = (by.get("hz-switch") or {}).get("capture") or {}
    out_mode = (((hz_cap.get("mr") or {}).get("disturbance") or {}).get("output")
                or ((extra.get("mr_marks") or {}).get("hz-switch") or {}).get("output") or {})
    out: Dict = {"format": "实验格式", "level": "合成测试", "experimental": list(MR_EXPERIMENTAL),
                 "camera": extra.get("mr_camera"),
                 "limits": {"q_lsb": M.Q_LSB, "half_limit": M.HALF_LIMIT, "camera_neighbour_px": M.CAM_NEIGHBOUR,
                            "sample_step": M.STEP, "fixed_before_run": True,
                            "rule": "期望值 = 混合(图案定义的图形和 Alpha, 重投影后的相机帧)；全透明、全不透明区上限 %d 个灰阶，"
                                    "半透明区 %d；相机取样位置容差 %d 个相机像素；判据是超过上限的抽样点 0 个"
                                    % (M.Q_LSB, M.HALF_LIMIT, M.CAM_NEIGHBOUR)},
                 "throughput": extra.get("throughput") or [],
                 "throughput_note": "宿主的实际耗时（AP 输出上相邻两个帧号的间隔），软件渲染，受当时机器负载影响；和模拟时间无关",
                 "screen_stages": dict({st: status("screen-" + st) for st in M.SCREEN_STAGES},
                                       note="每一级单独打开一张非直通表做端到端（不接合成器的模型变体）；多级同时打开、"
                                            "各级的先后顺序只在模型的单元级测试里验证"),
                 "multi_layer": {"status": status("multi-layer"), "pattern": "mrquads",
                                 "sampling": "每眼原网格加每个 8×8 块内的错位点 (块行 mod 8, 块列 mod 8)，去重",
                                 "limits": M.limits_for("mrquads"), "margin_px": M.LAYER_MARGIN,
                                 "note": "投影图层加两个四边形图层；期望值按 compositor/docs/08-mr-alpha.md §6 的图层定义和显示参数"
                                         "由开发工具自己算；离区域边界 %d 个像素以内的抽样点不比" % M.LAYER_MARGIN},
                 "output_mode": {"hz_switch": out_mode or None, "probe": (extra.get("mr_marks") or {}).get("output_mode_probe")},
                 "m3_acceptance": [
                     item("透明背景的 OpenXR 应用能同时显示相机画面和虚拟窗口（这条上屏路径：%s）" % path, ["chain"],
                          ["mr-carrier", "mr-camera", "mr-transparent", "mr-half", "mr-opaque"],
                          "同一帧的左右眼输出里，背景处是虚拟房间的相机画面，窗口处是图形，半透明处按公式混合"),
                     item("相机断流后能恢复", ["camera-stall"], MR_DISTURBANCE_IDS, "相机目录里去掉连着的三次曝光；模型报相机异常后"
                          "由开发工具顶替 AP 驱动清异常、重新开屏"),
                     item("刷新率切换后能恢复", ["hz-switch"], MR_DISTURBANCE_IDS,
                          "切模型的虚拟时钟（72 → 90 Hz）；合成器一侧的输出模式：%s" % (
                              "也换到了 90 Hz" if out_mode.get("switched") else "没有换（%s）" % (out_mode.get("why") or "这次没有记录"))),
                     item("服务重启后能恢复", ["compositor-restart", "svc-reset"], MR_DISTURBANCE_IDS,
                          "两种：合成器（运行时服务）重启，模型显示服务复位"),
                     item("反向用例在预期的检查点检出", ["alpha-inverted", "camera-stale", "no-recover"],
                          ["mr-transparent", "mr-camera", "mr-recovery"], "模型一侧的故障注入；不接合成器，重放正向运行留下的一帧"),
                     {"item": "两条上屏路径均通过", "cases": {}, "checkpoints": [], "status": "SEE_OTHER_RECORD",
                      "note": "一条证据记录只覆盖一条上屏路径（这一条是 %s）" % path}]}
    ml = by.get("multi-layer")
    if ml and ml.get("capture"):
        mc = ml["capture"]
        lim = M.limits_for("mrquads")
        out["multi_layer"]["errors"] = {side: M.worst([(f.get("mr") or {}).get("regions") for f in mc[side]], lim)
                                        for side in ("left", "right")}
        out["multi_layer"]["carrier"] = M.worst([{r: f["mr_carrier"][r] for r in M.REGIONS} for f in mc["model"]
                                                 if f.get("mr_carrier")], {r: M.Q_LSB + M.LAYER_EXTRA for r in M.REGIONS})
    if main is None or not main.get("capture"):
        return out
    cap = (main or {}).get("capture") or {}
    kept = (cap.get("source") or {}).get("kept_frame")
    fr = next((f for f in cap["model"] if f.get("seq") == kept and f.get("mr")), None) or \
        next((f for f in cap["model"] if f.get("mr")), None)
    if fr:
        out["frame"] = {"display_frame": fr.get("seq"), "sim_time_ns": fr["mr"]["t"], "hz": fr["mr"]["hz"],
                        "camera_frame": {e: fr["mr"]["expect"][e]["cam_frame"] for e in "LR"},
                        "camera_exposure_sim_time_ns": {e: fr["mr"]["expect"][e]["expose"] for e in "LR"},
                        "head_pose_sim_time_ns": {e: fr["mr"]["expect"][e]["head_time"] for e in "LR"},
                        "note": "这一显示帧混合的是哪个相机帧、显示位姿取的是哪个模拟时间的头部样本（开发工具推出的，"
                                "检查点 mr-camera 确认模型用的是同一个）"}
    out["errors"] = {side: M.worst([(f.get("mr") or {}).get("regions") for f in cap[side]]) for side in ("left", "right")}
    maxes = [e["max_abs"] for sd in out["errors"].values() for e in sd.values()]
    out["errors_max_abs"] = max(maxes) if maxes else None
    return out


# 各层的证据分量（stages/stageB/docs/b15-comparison.md“对 B16 和 B17 的影响”）
DFS_LAYERS = [
    {"layer": "载体层：像素 → 172 个值", "independent": False,
     "basis": "只有 AP 侧一份记录；编码器、模型、参考解码器、开发工具都照它实现",
     "meaning": "对上只说明几方都照同一份材料实现对了，不算独立验证"},
    {"layer": "结构层：172 个值 → 字段、首尾标记、CRC", "independent": True,
     "basis": "编码器照 AP 侧记录，解码器照 Vivian 侧记录，两侧独立",
     "meaning": "有意义的交叉验证：检查点 dfs-meta（模型按帧内元数据展开、没有报问题）"},
    {"layer": "展开层：分区几何（每眼 2080×2176 → 3552×3840）", "independent": True,
     "basis": "编码器的分区照 AP 侧记录，解码器的展开照 Vivian 侧记录；面板输出再对由图案定义直接算出的参考图",
     "meaning": "有意义的交叉验证：检查点 error-centre、error-boundary、error-periphery"},
    {"layer": "取样和滤波", "independent": False,
     "basis": "两侧都没有原厂依据：编码器的盒式预滤波、解码器的最近邻是各自定的实验规则",
     "meaning": "误差在上限内只说明这两个自定规则互相配得上，不说明与原厂画质一致"},
]


def _dfs_section(results: Sequence[Dict], extra: Dict) -> Optional[Dict]:
    """证据记录里 DPU 模式要记的东西：元数据的 172 个值、分区边界、各类区域的误差、各层的证据分量、M2 验收项的对应。"""
    main = next((r for r in results if r["name"] == "chain" and r.get("capture")), None)
    if main is None:
        return None
    cap = main["capture"]
    model = [f for f in cap["model"] if f.get("meta")]
    first = (model[0]["meta"].get("L") or {}) if model else {}
    values = first.get("values")
    zones = first.get("zones") or {}
    errors: Dict = {}
    for side, name in (("left", "左眼"), ("right", "右眼")):
        errors[side] = D.worst([f.get("err") for f in cap[side] if f.get("err")])
    st = {s["id"]: s["status"] for s in main["stages"]}
    # 最大误差离量化余量还有多远：0 = 正好压线（仍然算通过，但要让读记录的人看得见）
    maxes = [e["max_abs"] for side in errors.values() for e in side.values()]
    worst_max = max(maxes) if maxes else None
    neg = [{"case": r["name"], "status": r["status"], "expect_fail_at": r.get("expect_fail_at"),
            "first_failure": (E.first_failure(r["stages"]) or {}).get("id")} for r in results if r.get("expect_fail_at")]
    path = (cap.get("mode") or {}).get("path")
    # “检出错误元数据”要七个反向用例都跑过、都按预期检出才算通过；只跑了一部分时记 INCOMPLETE，不记 PASS
    not_run = [c[0] for c in DPU_CASES if c[3] and c[0] not in [n["case"] for n in neg]]
    if any(n["status"] != "PASS" for n in neg):
        neg_status = "FAIL"
    elif not neg:
        neg_status = "NOT_RUN"
    else:
        neg_status = "INCOMPLETE" if not_run else "PASS"
    acceptance = [
        {"item": "Monado 输出 4160×2176 链路帧",
         "checkpoints": ["ap-frames", "model-frames"],
         "status": "PASS" if all(st.get(k) == "PASS" for k in ("ap-frames", "model-frames")) else "FAIL",
         "note": "ap-frames 查截屏的尺寸等于链路帧；model-frames 查模型收到的像素与 AP 输出摘要相同"},
        {"item": "独立解码器重建每眼 3552×3840 图像",
         "checkpoints": ["dfs-meta", "panel-left", "panel-right"],
         "status": "PASS" if all(st.get(k) == "PASS" for k in ("dfs-meta", "panel-left", "panel-right")) else "FAIL",
         "note": "模型里的解码器（照 Vivian 侧记录的第二份实现）逐帧出图；另见 reference_decoder：宿主侧参考解码器"
                 "对同一帧的输出与模型的逐像素比较"},
        {"item": "按区域检查误差（这条上屏路径：%s）" % path,
         "checkpoints": ["error-centre", "error-boundary", "error-periphery"],
         "status": "PASS" if all(st.get("error-" + c) == "PASS" for c in D.CLASSES) else "FAIL",
         "note": "参考图由图案定义直接算出，不经过编码器和解码器；上限在跑之前写定"},
        {"item": "检出错误元数据（这条上屏路径：%s）" % path,
         "checkpoints": sorted(set(n["expect_fail_at"] for n in neg)),
         "status": neg_status,
         "cases": neg, "cases_not_run": not_run,
         "note": "错眼（eyes-swapped）、错帧号（stale-replay）由模型眼后端的故障注入产生：结构里没有眼别和帧号，这两样靠"
                 "画面内容和帧号标记带检出；损坏的元数据（CRC 错、缺尾标记、边界不单调、末项不等于尺寸）和错分区从模型"
                 "输入处注入。超出 16 位的值在 u16 载体里检不出来，没有拿它做反向用例"},
        {"item": "两条上屏路径均通过",
         "checkpoints": [], "status": "SEE_OTHER_RECORD",
         "note": "一条证据记录只覆盖一条上屏路径（这一条是 %s）；另一条路径看它自己的记录" % path},
    ]
    # 帧内元数据里的分区是不是正好等于模型的开机预设（居中的分区就是）：相等时单看面板的像素分不出模型用的是
    # 帧内的还是预设的，要靠模型自己的记录（dfs-meta）和错分区用例（zones-wrong）
    preset = D.default_meta()
    zone_idx = [i for a in (D.I_TCXO, D.I_TCYO, D.I_TCXI, D.I_TCYI, D.I_SFX, D.I_SFY) for i in range(a, a + D.ZONES)]
    equals_preset = bool(values) and all(values[i] == preset[i] for i in zone_idx)
    return {"format": "实验格式", "level": "合成测试",
            "gaze": (cap.get("mode") or {}).get("dfs_gaze") or "0,0（默认：分区居中）",
            "zones_equal_boot_preset": equals_preset,
            "zones_equal_boot_preset_note": "帧内元数据里的分区等于模型的开机预设时，面板的像素分不出模型用的是帧内的还是预设的："
                                            "这一点由 dfs-meta（模型自己记的 zones=frame）和 zones-wrong 用例覆盖；"
                                            "分区不居中的变体用 --gaze 跑",
            "meta_values": values, "meta_values_note": "正向用例第一帧左眼的 172 个值（u16），开发工具从模型落盘的输入帧像素里解出",
            "meta_crc": first.get("crc_read"),
            "meta_equals_runtime_log": bool(values and (cap.get("source") or {}).get("runtime_meta_values") == values),
            "meta_same_in_all_frames": bool(values) and all((f["meta"].get(e) or {}).get("values") == values
                                                           for f in model for e in "LR"),
            "zones": {a: {"panel": zones[a]["out"], "link": zones[a]["in"], "scale_q12": zones[a]["sf"]}
                      for a in ("x", "y") if a in zones},
            "error_limit": {"q_lsb": D.Q_LSB, "boundary_band_px": D.BOUNDARY_PX,
                            "rule": "上限(像素) = %d + 参考图在该像素所在 kx×ky 块里的取值范围；坐标网格图案的边都在 4 的倍数上，"
                                    "所以三类区域的上限都是 %d" % (D.Q_LSB, D.Q_LSB),
                            "fixed_before_run": True},
            "errors": errors,
            "errors_max_abs": worst_max,
            "errors_headroom": None if worst_max is None else D.Q_LSB - worst_max,
            "errors_headroom_note": "量化余量 %d 减去各类区域里最大的绝对误差；0 = 正好压线，负数 = 有像素超过了量化余量"
                                    "（那时是否超限还要看块内取值范围）。坐标网格图案的块内取值范围是 0" % D.Q_LSB,
            "errors_note": "正向用例各帧里最坏的：max_abs 最大绝对误差（灰阶），mean_abs 平均绝对误差，over_limit 超过上限的像素数",
            "reference": "面板空间的参考图由测试图案的定义和文档写明的旋转（right = 顺时针 90°）直接算出",
            "excluded": "模型写在面板顶部 16 行的标记带和可见标记；元数据行落到的那几行；帧号标记带展开后的那一块（只在左眼）",
            "layers": DFS_LAYERS,
            "reference_decoder": extra.get("reference_decoder"),
            "m2_acceptance": acceptance}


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
    # 模型镜像号以这次运行的容器实际用的为准：写记录时再按标签查，查到的可能已经是运行期间重新构建的另一个镜像
    actual = extra.get("model_image_id")
    mi = extra.get("model_identity") or {}
    if actual and mi.get("runner") == "native" and isinstance(versions.get("model"), dict):
        # 原生运行方式没有镜像：写实际跑的二进制（同 selftest）。写记录时不问 Docker，按标签查到的是 None，
        # 不能拿它和二进制的 sha256 比，否则会多出一句“标签被改指”的错误说明
        versions["model"].update({
            "runner": "native", "qemu_image": None, "qemu_image_id": actual,
            "qemu_image_id_source": "原生运行的 QEMU 二进制的 sha256（不是镜像号）",
            "qemu_binary": mi.get("qemu_binary"), "qemu_binary_sha256": mi.get("qemu_binary_sha256"),
            "qemu_version": mi.get("qemu_version"), "accel": mi.get("accel"), "machine": mi.get("machine")})
        for k in ("qemu_wrapper", "qemu_wrapper_sha256"):
            if mi.get(k):
                versions["model"][k] = mi[k]
        if extra.get("replay_model_image_ids"):
            versions["model"]["replay_image_ids"] = extra["replay_model_image_ids"]
    elif actual and isinstance(versions.get("model"), dict):
        at_record = versions["model"].get("qemu_image_id")
        versions["model"]["qemu_image_id"] = actual
        if extra.get("replay_model_image_ids"):
            versions["model"]["replay_image_ids"] = extra["replay_model_image_ids"]
        versions["model"]["qemu_image_id_source"] = "这次运行的容器（docker container inspect）"
        pin = extra.get("model_image_pin")
        if pin:
            versions["model"]["qemu_image_pinned_by_env"] = pin
        if at_record != actual:
            versions["model"]["qemu_image_id_at_record_time"] = at_record
            versions["model"]["note"] = (
                "这次运行用环境变量 PSL_EMU_QEMU_IMAGE 把模型镜像固定在 %s（镜像号 %s）；后端描述里的标签现在指向 %s"
                % (pin, actual, at_record) if pin else
                "运行期间镜像的标签被改指到了另一个镜像（别的构建）：这次运行实际用的是 %s，写记录时标签指向 %s"
                % (actual, at_record))
    # 内核同理：导出目录在运行期间可能被别的构建换掉，以这个实例启动时用的内核文件为准
    ksha = extra.get("kernel_image_sha256")
    if ksha and isinstance(versions.get("kernel"), dict):
        at_record = versions["kernel"].get("image_sha256")
        versions["kernel"]["image_sha256"] = ksha
        versions["kernel"]["image_sha256_source"] = "这个实例启动时用的内核文件"
        if at_record != ksha:
            versions["kernel"]["image_sha256_at_record_time"] = at_record
            versions["kernel"]["note"] = ("运行期间内核的导出目录被别的构建换过：这次运行启动的内核是 %s，写记录时导出目录里的是 %s"
                                          "（built_utc、config_sha256 等其余字段取自写记录时的导出目录，说的可能不是启动的那一个）"
                                          % (ksha, at_record))
    inputs = E.collect_inputs(be)
    # 这次送进客体的运行时包、测试画面客户端的包和开屏用的程序（别的会话随时会重新构建它们）
    for fname, sha in sorted((extra.get("guest_files") or {}).items()):
        inputs["digests"]["guest:" + fname] = sha
    frames_cfg = ((be or {}).get("selftest") or {}).get("frames") or {}
    if inputs.get("pattern") is None and frames_cfg.get("client"):
        inputs["pattern"] = {"client": frames_cfg["client"], "size": frames_cfg.get("size"),
                             "definition": "compositor/src/psl-xr-bars/psl-xr-bars.c 文件头"}
    m = E.mode_of(be)
    caps = [r["capture"] for r in results if r.get("capture")]
    if caps:
        m.update({k: caps[0]["mode"][k] for k in ("link", "size", "refresh_hz_nominal", "path", "panel_size", "eye_split",
                                                   "format", "dfs_gaze", "min_frames") if k in caps[0]["mode"]})
    dpu = (m.get("link") == "dpu") or extra.get("link") == "dpu" or (mode or {}).get("link") == "dpu"
    mrl = (m.get("link") == "mr") or extra.get("link") == "mr" or (mode or {}).get("link") == "mr"
    mr_dpu = mrl and list(m.get("size") or []) == [8320, 2176]
    if replay_file is not None:
        inputs["digests"]["replay:" + replay_file.name] = C.sha256_file(replay_file)
        m["capture"] = "离线回放一份保存下来的采集结果（%s）" % replay_file.name
        if mode:
            m.update({k: mode[k] for k in ("link", "size", "refresh_hz_nominal", "path", "panel_size") if k in mode})
    elif live is not None:
        m["capture"] = ("AP 侧：虚拟显卡扫描输出的截屏（采样）；模型侧：取帧点的证据表和落盘图，帧号、眼别由开发工具"
                        "从像素里独立解码；RPC：模型的 transcript")
    else:
        m["capture"] = "没有现场取帧"
    main = next((r for r in results if r["name"] == "chain"), None)
    if main is not None:
        stages = main["stages"]
    else:
        stages = model_stages("SKIP", "这次没有跑正向用例 chain", link="dpu" if dpu else "mr" if mrl else "bypass")
    steps = [{"name": r["name"], "title": r["title"], "status": r["status"], "seconds": round(r["seconds"], 1),
              "detail": r["detail"]} for r in results]
    skipped = ["%s：%s" % (r["name"], r["detail"]) for r in results if r["status"] in ("SKIP", "PENDING")]
    if main is None:
        skipped.append("检查点：这次没有跑正向用例 chain")
    rec = E.make_record(
        "display", run_id or E.new_run_id("display"), versions=versions, inputs=inputs, mode=m, stages=stages, steps=steps,
        skipped=skipped, repro=["tools/workspace.py psl " + C.quote(argv)], log=log, level="synthetic",
        assumptions=["DPU 链路帧 4160×2176、左眼在左半右眼在右半、每眼展开成 3552×3840；DFS 编码和帧内元数据是实验格式",
                     "元数据行在首行、眼图顺时针转 90°、不镜像、分区居中（没有眼动数据）——都是假设，要等原厂样本或真机",
                     "元数据无效时模型用开机预设出图（假设）；压缩区的取样规则两侧都是自定的",
                     "虚拟链路上帧号画在像素里（链路帧左下角）；与原厂帧内编码不同"] if dpu else
        ["MR 透视全部是实验格式：Alpha 载体（双倍宽链路帧 %s，右半是 Alpha 图）、混合公式、相机标定和平面单应重投影、"
         "屏端处理、断流判定，都是本项目的约定，没有原厂证据" % ("8320×2176，每眼 DFS 压缩" if mr_dpu else "7104×3840"),
         "相机画面来自模拟器渲染的虚拟房间；时序用虚拟时钟，吞吐和延迟单列",
         "左眼在左半右眼在右半；眼图顺时针转 90°、DFS 编码和帧内元数据是实验格式（同 DPU 模式）；相机画面按面板自己的坐标重投影，"
         "不跟着眼图转；帧号画在像素里（左下角）" if mr_dpu else "左眼在左半右眼在右半、没有旋转；帧号画在像素里"] if mrl else
        ["bypass 链路帧 3552×3840、左眼在左半右眼在右半、没有旋转——布局来自驱动现在的显示参数，要上机确认",
         "正向用例和反向用例按分眼假设 lr（左右各半，每眼 1776×3840）判定；same（两眼同图）另采一段单独记录",
         "虚拟链路上帧号、眼标记画在像素里；与原厂帧内编码不同"])
    disp: Dict = {
        "path": m.get("path"), "backend": extra.get("backend"), "gpu": extra.get("gpu") or "none",
        "cases": [{"name": r["name"], "status": r["status"], "detail": r["detail"],
                   "expect_fail_at": r.get("expect_fail_at"),
                   "first_failure": (E.first_failure(r["stages"]) or {}).get("id"),
                   "window": ((r.get("capture") or {}).get("source") or {}).get("window"),
                   "hook": ((r.get("capture") or {}).get("source") or {}).get("hook"),
                   "stages": [{"id": st["id"], "status": st["status"], "actual": st["actual"]} for st in r["stages"]]}
                  for r in results],
        "differences_from_vendor": gpu_differences(list(DIFFERENCES_DPU if dpu else DIFFERENCES_MR if mrl else DIFFERENCES),
                                                   extra),
    }
    for key in ("gpu_check", "notap_gpu_check"):      # --gpu：客体里核对到的设备、加载的驱动、补丁版 QEMU / 内核 / 驱动的 sha256
        if extra.get(key):
            disp[key] = extra[key]
    segs = {r["name"]: ((r.get("capture") or {}).get("source") or {}).get("segment") for r in results}
    segs = {k: v for k, v in segs.items() if v}
    sampled_segs = any(not v.get("ap_every_frame") for v in segs.values())
    if segs and not sampled_segs:                     # 默认路径：段按模型帧号定，但每一帧都截得到，判据和原来一样
        disp["segments"] = {
            "rule": "段按模型证据表里的帧号定（模型不收帧的用例按 AP 截屏定）；故障 hook 带 at=<段内第二帧>，由模型在那一帧施加；"
                    "段内每一帧都要从截屏像素里解出来",
            "ap_frames": "段内每一帧：像素可解、严格递增，至少 %d 个不同的帧号" % MIN_FRAMES,
            "completeness": "AP 提交过的帧模型一个不能缺（和不按模型帧号定段时的判据相同）",
            "cases": segs}
    elif segs:                                        # 段按模型帧号定、AP 侧只是截屏采样：记下每段的来历和判据的来源
        disp["segments"] = {
            "rule": "段按模型证据表里的帧号定（模型不收帧的用例按 AP 截屏定）；故障 hook 带 at=<段内第二帧>，由模型在那一帧施加；"
                    "AP 侧是截屏采样，段延长到段内至少截到 %d 个不同的帧号" % AP_MIN_SAMPLES,
            "ap_frames": "截屏采到的帧：像素可解、严格递增、在段内；模型也收到了的帧摘要相同（独立观察）",
            "completeness": SEGMENT_SOURCE_NOTE,
            "cases": segs}
        note = ("AP 侧只截屏采样（见 display.segments）：段内完整性（model-continuity）的独立证据只有截屏采到的帧；"
                "运行时日志（AP 自报，同源）里有、模型没收到的帧号只列出，不判失败")
        if note not in disp["differences_from_vendor"]:
            disp["differences_from_vendor"].append(note)
    if dpu:
        disp["link"] = "dpu"
        disp["dfs"] = _dfs_section(results, extra)
    gt = extra.get("mr_gpu_timeline")
    if mrl and gt:                                    # GPU 路线的 MR（displaylive._run_mr_main_gpu）：时间线和默认路径不同
        rng = gt.get("camera_drop_range") or []
        note = ("GPU 路线的 MR：模型的虚拟时钟跟着帧号走，GPU 下客户端就绪时帧号已经过了默认的断流（第 22–26 帧），所以相机目录由"
                "模拟器渲染的十几秒来回折返延长到 %s 秒（折返处头部的运动反向），断流排在帧号 %s–%s（去掉曝光 j=%s）；各段按模型"
                "帧号定，AP 侧只截屏采样；模型显示服务复位等到帧号 %s 才发（复位把时钟锚到 (帧号 − 1) × 间隔，早了会锚回断流段）；"
                "正向用例 chain 取自 %s 段" % (
                    (gt.get("camera_span_ns") or 0) // 10 ** 9 or "?", gt.get("stall_frame"), gt.get("recover_frame"),
                    "..".join(str(x) for x in rng) or "?", gt.get("svc_reset_from") or "（没有复位）", gt.get("chain_from")))
        if note not in disp["differences_from_vendor"]:
            disp["differences_from_vendor"].append(note)
        disp["mr_gpu_timeline"] = gt
    if mrl:
        disp["link"] = "mr"
        disp["mr"] = _mr_section(results, extra)
        if mr_dpu and disp["mr"] is not None:        # DPU 的 MR 帧：只有正向用例；记下这一帧的帧内元数据和分区
            fr = next((f for r in results if r["name"] == "chain" and r.get("capture") for f in r["capture"]["model"]
                       if f.get("meta")), None)
            meta = ((fr or {}).get("meta") or {}).get("L") or {}
            disp["mr"]["dpu"] = {"link_size": [8320, 2176], "panel_size": [3552, 3840], "view_rot": "right",
                                 "meta_valid": {e: ((fr or {}).get("meta") or {}).get(e, {}).get("valid") for e in "LR"},
                                 "meta_values": meta.get("values"), "zones": meta.get("zones"),
                                 "note": "只做了正向的同屏用例；扰动、反向用例、屏端处理、多图层都只在 Bypass 的 MR 帧上做"}
            for a in disp["mr"]["m3_acceptance"]:
                if a["status"] == "NOT_RUN":
                    a["note"] += "（DPU 的 MR 帧上没有这一项，见 --link mr 的记录）"
    if live is not None and replay_file is None:
        kept = extra.get("kept") or []
        chain_cap = main.get("capture") if main else None
        disp["milestone"] = _milestone(chain_cap, kept)
        disp["hypotheses"] = [] if (dpu or mrl) else [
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
    link = getattr(args, "link", None) or "bypass"
    table = cases_for(link)
    case_names = [c[0] for c in table]
    if args.list:
        for name, title, fault, expect in table:
            print("%s %s  %s" % (C.pad(name, 20), C.pad("故障：%s" % (fault or "无"), 18),
                                 title + ("（预期在 %s 失败）" % expect if expect else "")))
        return 0
    names = args.case or case_names
    bad = [n for n in names if n not in case_names]
    if bad:
        C.die("未知用例：%s（--link %s 可选：%s）" % (" ".join(bad), link, " ".join(case_names)), 2)
    replay, replay_file = None, None
    if args.replay:
        replay_file = Path(args.replay).resolve()
        if len(names) != 1:
            C.die("--replay 一次判一个用例：用 --case 指明这份采集结果是哪个用例的（%s）" % " ".join(case_names), 2)
        replay = C.load_json(replay_file)
        if replay is None:
            C.die("读不了采集结果：%s" % replay_file)
        mode = replay.get("mode") or {}
        actual = mode.get("link") or "bypass"
        if actual == "mr" and mode.get("size") == [8320, 2176]:
            actual = "mr-dpu"
        if actual != link:
            C.die("这份采集结果的链路模式是 %s：要加 --link %s" % (actual, actual), 2)
        if link in ("mr", "mr-dpu") and (replay.get("mr") or {}).get("case") != names[0]:
            C.die("这份 MR 采集结果不属于用例 %s" % names[0], 2)
    gpu = getattr(args, "gpu", None) or "none"
    if gpu != "none" and (replay is not None or LIVE is None):
        # 设备核对只能在现场做：离线判定的采集结果里没有客体实际用的设备，不能当成 GPU 的结果
        C.die("--gpu %s 只用于现场运行（要在客体里核对实际用上的 Vulkan 设备）" % gpu, 2)
    gaze = getattr(args, "gaze", None)
    if gaze is not None:
        # 分区不居中的变体只跑不改元数据的用例：注入用例的几种改法是照居中的分区写的
        if link != "dpu" or replay is not None:
            C.die("--gaze 只用于 --link dpu 的现场运行", 2)
        noinj = [n for n in names if (next(c for c in table if c[0] == n)[2] or "").startswith("inject:")]
        if noinj and args.case:
            C.die("--gaze 下不跑从模型输入处注入的用例：%s" % " ".join(noinj), 2)
        names = [n for n in names if n not in noinj]
    run_id = E.new_run_id("display")
    art = E.ROOT / run_id
    live, log = None, None
    if replay is None and LIVE is not None:
        logp = C.LOGS / time.strftime("displaytest-%Y%m%d-%H%M%S.log")
        kw = {"link": link} if link != "bypass" else {}
        if gaze is not None:
            kw["gaze"] = gaze
        if gpu != "none":
            kw["gpu"] = gpu
        live = LIVE(args.path, log=logp, art=art, keep=args.keep, hypotheses=not args.no_hypotheses, **kw)
        live.prepare(names)
        log = C.rel(logp)
    results = []
    for n in names:
        C.info("displaytest：%s……" % n)
        r = run_case(n, live, replay, link)
        results.append(r)
        print("%-7s %s %6.1fs  %s" % (r["status"], C.pad(n, 20), r["seconds"], r["detail"]), flush=True)
    if link == "dpu" and live is not None and "chain" in names:
        r = refdec_result((getattr(live, "extra", None) or {}).get("reference_decoder"))
        results.append(r)
        print("%-7s %s %6.1fs  %s" % (r["status"], C.pad(r["name"], 20), r["seconds"], r["detail"]), flush=True)
    argv = ["displaytest"] + (["--link", link] if link != "bypass" else []) \
        + (["--gaze", gaze] if gaze is not None else []) \
        + (["--path", args.path] if args.path != "window" else []) \
        + (["--gpu", gpu] if gpu != "none" else []) \
        + [x for n in (args.case or []) for x in ("--case", n)]
    if replay_file is not None:
        argv += ["--replay", os.path.relpath(str(replay_file), str(C.DEVTOOLS.parent))]
    rec = build_record(results, replay_file, argv, (replay or {}).get("mode"), live, run_id,
                       log if (log and (C.DEVTOOLS / log).is_file()) else None)
    pin = (getattr(live, "extra", None) or {}).get("model_image_pin")
    if pin:                                   # 复现命令要带上固定模型镜像的那个环境变量
        rec["repro"] = ["PSL_EMU_QEMU_IMAGE=%s %s" % (pin, r) for r in rec["repro"]]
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
    dfs = d.get("dfs")
    if dfs:
        print("DFS（%s）：元数据 CRC %s，%s" % (dfs["format"], dfs.get("meta_crc"),
                                         "与运行时日志里记的相同" if dfs.get("meta_equals_runtime_log") else "没有和运行时日志对上"))
        for side, name in (("left", "左眼"), ("right", "右眼")):
            for c in D.CLASSES:
                e = (dfs["errors"].get(side) or {}).get(c)
                if e:
                    print("  %s %s：最大误差 %d，平均 %.4f，超过上限 %d 个像素（%d 帧，每帧 %d 个像素；上限 %d）"
                          % (name, D.CLASS_TITLES[c], e["max_abs"], e["mean_abs"], e["over_limit"], e["frames"], e["pixels"],
                             D.Q_LSB))
        if dfs.get("errors_headroom") is not None and dfs["errors_headroom"] <= 0:
            print("  注意：最大误差 %d，量化余量 %d：%s" % (dfs["errors_max_abs"], D.Q_LSB,
                                                 "正好压线，没有余量" if dfs["errors_headroom"] == 0 else "超过了量化余量"))
        rd = dfs.get("reference_decoder") or {}
        if rd.get("ran"):
            for eye in "LR":
                e = (rd.get("eyes") or {}).get(eye) or {}
                eq = next((v for k, v in e.items() if k.startswith("equals_model")), None)
                print("  参考解码器 %s眼：%s，与模型的输出%s" % (
                    {"L": "左", "R": "右"}[eye], "×".join(str(x) for x in e.get("size") or []) or e.get("problem"),
                    "逐像素相同（顶部标记行除外）" if eq else "不同" if eq is False else "没有比较"))
        elif rd:
            print("  参考解码器没有跑：%s" % rd.get("why"))
        for a in dfs.get("m2_acceptance") or []:
            print("  M2 验收项「%s」→ %s：%s" % (a["item"], "、".join(a["checkpoints"]) or "—", a["status"]))
    mrs = d.get("mr")
    if mrs:
        fr = mrs.get("frame")
        if fr:
            print("MR（%s）：显示帧 %s，模拟时间 %d ns（%d Hz），左眼相机帧 %s、右眼相机帧 %s，曝光时刻 %s ns"
                  % (mrs["format"], fr["display_frame"], fr["sim_time_ns"], fr["hz"], fr["camera_frame"]["L"],
                     fr["camera_frame"]["R"], fr["camera_exposure_sim_time_ns"]["L"]))
        for side, name in (("left", "左眼"), ("right", "右眼")):
            for c in M.REGIONS:
                e = ((mrs.get("errors") or {}).get(side) or {}).get(c)
                if e:
                    print("  %s %s：最大偏差 %d，超过上限 %d 个（%d 帧，每帧 %d 个抽样点；上限 %d）"
                          % (name, M.REGION_TITLES[c], e["max_abs"], e["bad"], e["frames"], e["samples"], e["limit"]))
        for t in mrs.get("throughput") or []:
            print("  耗时 %s（%s）：每帧中位数 %.1f 秒（%.1f–%.1f），宿主负载 %.1f" % (
                t["segment"], t["mode"], t["seconds_per_frame"]["median"], t["seconds_per_frame"]["min"],
                t["seconds_per_frame"]["max"], t["host_loadavg_1min"]))
        ml = mrs.get("multi_layer") or {}
        for side, name in (("left", "左眼"), ("right", "右眼")):
            for c in M.REGIONS:
                e = ((ml.get("errors") or {}).get(side) or {}).get(c)
                if e:
                    print("  多图层 %s %s：最大偏差 %d，超过上限 %d 个（%d 帧，每帧 %d 个抽样点；上限 %d）"
                          % (name, M.REGION_TITLES[c], e["max_abs"], e["bad"], e["frames"], e["samples"], e["limit"]))
        om = (mrs.get("output_mode") or {})
        if om.get("hz_switch"):
            print("  刷新率切换时合成器的输出模式：%s" % ("换到了 90 Hz" if om["hz_switch"].get("switched")
                                                 else "没有换（%s）" % om["hz_switch"].get("why")))
        if om.get("probe"):
            print("  自定义 90 Hz 模式的试探（不参与判定）：%s" % {k: om["probe"].get(k) for k in ("accepted", "frames_after", "problem", "why")})
        for a in mrs.get("m3_acceptance") or []:
            print("  M3 验收项「%s」→ %s：%s" % (a["item"], "、".join(a["checkpoints"]) or "—", a["status"]))
    if n["pending"] or n["skip"]:
        print("跳过和没有跑的不算通过（退出码 %d）。" % EXIT_PENDING)
    if log:
        print("日志：%s" % log)
    print("证据记录：%s（psl evidence show %s）" % (C.rel(path), rec["run_id"]))
    return exit_code(results)


def cmd_sample(args) -> int:
    link = getattr(args, "link", None) or "bypass"
    if link == "mr-dpu":
        C.die("--link mr-dpu 只有现场 chain 和它的 --replay，没有合成样例", 2)
    try:
        cap = synthetic_dpu_capture(args.fault) if link == "dpu" else synthetic_mr_capture(args.fault) if link == "mr" \
            else synthetic_capture(args.fault)
    except ValueError:
        C.die("--link %s 没有这种合成的故障：%s" % (link, args.fault), 2)
    json.dump(cap, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


def register(sub) -> None:
    p = sub.add_parser("displaytest", help="显示链路用例：帧有没有经过设备模型（现场取帧或离线回放）",
                       description="显示链路用例（%s）。现场运行起带取帧点的虚拟设备（两次启动，约 15 分钟）；--replay 对"
                                   "一份保存下来的采集结果做离线判定。--link dpu 是另一组用例（DPU 链路模式，DFS 实验格式，"
                                   "一次启动）。每次运行留一条证据记录（psl evidence）。退出码："
                                   "0 全部通过；1 有失败；%d 没有失败但有跳过或没有跑的用例。"
                                   % (" ".join(CASE_NAMES), EXIT_PENDING))
    p.add_argument("--list", action="store_true", help="列出用例")
    p.add_argument("--case", action="append", metavar="用例", help="只跑指定用例（可多次）")
    p.add_argument("--link", choices=list(LINKS), default="bypass",
                   help="链路模式：bypass（默认，3552×3840）、dpu（4160×2176，DFS 实验格式；用例是 %s）、mr（MR 透视，"
                        "7104×3840 的双倍宽链路帧，实验格式；用例是 %s）或 mr-dpu（DPU 的 MR 帧 8320×2176，只有 chain）"
                        % (" ".join(c[0] for c in DPU_CASES), " ".join(c[0] for c in MR_CASES)))
    p.add_argument("--gaze", metavar="GX,GY",
                   help="（只用于 --link dpu）编码器的固定注视点，各在 -1..1：分区不居中的变体，这时帧内元数据里的分区"
                        "和模型的开机预设不同。只跑 chain、stale-replay、eyes-swapped")
    p.add_argument("--path", choices=["window", "lease"], default="window",
                   help="上屏方式：window（默认，运行时在合成器里开全屏窗口）或 lease（DRM 租约直出，换内核变体）")
    p.add_argument("--gpu", choices=["none", "venus"], default="none",
                   help="客体的 GPU 路线：none（默认，软件渲染，后端不变）或 venus（M5.10：同名后端加 -venus 后缀，"
                        "没有这个后端描述就报错；客体里核对运行时和客户端实际用的是 Venus 设备，对不上判失败）")
    p.add_argument("--no-hypotheses", action="store_true", help="不另采“两眼同图”假设的那一段")
    p.add_argument("--keep", action="store_true", help="结束后不删虚拟设备（排查用）")
    p.add_argument("--replay", metavar="capture.json", help="离线判定一份采集结果（要同时给一个 --case）")
    p.add_argument("--sample", dest="fault", nargs="?", const="none", default=None,
                   choices=["none", "disconnect", "replay", "drop", "swap"] + ["inject:" + k for k in D.MUTATIONS]
                   + [c[2] for c in MR_CASES if c[2] and c[2] not in ("replay", "swap")],
                   help="把一份合成的采集结果打印到 stdout（可选注入一种故障），用来试 --replay；--link dpu 时是 DPU 模式的"
                        "（故障：replay、swap、inject:<元数据的改法>）")
    p.set_defaults(func=lambda a: cmd_sample(_fault(a)) if a.fault else cmd_displaytest(a))


def _fault(a):
    a.fault = None if a.fault == "none" else a.fault
    return a
