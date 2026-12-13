"""psl displaytest 的现场取帧：起虚拟设备、注入故障、从 AP 输出和设备模型各取一段，转成 capture。

一次启动（一个"会话"）里顺序跑几段，段与段只差对模型发的一条 hook。段按模型证据表里的帧号定（segment_model，
M5.10 改）：段首放在模型当前帧号之后约 HOOK_LEAD_S 秒，故障 hook 带 at=<段内第二帧>，由模型到了那一帧自己施加；
段至少 SEGMENT_FRAMES 帧，延长到 AP 截屏在段内至少采到 AP_MIN_SAMPLES 个帧号。软件渲染下几秒一帧，每一帧都截得到；
GPU 下一秒几帧，截屏只采到其中几帧，判据见 displaytest.judge 的采样模式。段外的帧模型不落盘（frame dump off）。

  chain          不注入                           正向用例；里程碑帧（同一帧的 AP 输入、左右眼输出、RPC 序列）取自这一段
  frame-dropped  hooks.drop                        面板丢一帧
  stale-replay   hooks.replay                      面板重放旧帧
  eyes-swapped   hooks.swap                        左右面板的内容对调
  same           hooks.split_same                  换一种分眼假设（两眼同图）再跑一段正向判定；结果单独保存，只注明假设

model-disconnected 不能在同一次启动里做（取帧点是设备属性，运行时摘不掉），另起一次不接取帧点的后端
（selftest.frames.notap_backend）：AP 侧照常出图，模型一帧都收不到，这一段只能按 AP 截屏定（segment）。

三路独立的观测：
  AP 侧    宿主对虚拟显卡的扫描输出截屏（QEMU screendump），帧号由这里的解码器从截屏的像素里读；运行时日志里的
           帧号只作辅助（aux_seq）。截屏是采样：一帧在屏上停留得比采样间隔短就拍不到，拍不到的帧如实记成
           "像素里没有读到帧号"，不拿日志顶替。
  模型侧   设备模型的证据表（frames.csv）和落盘的输入帧、左右眼输出。帧号、眼别不取表里的列，由这里的解码器从
           落盘图的像素里重新读一遍，再与表里的值对照。
  RPC      设备模型的 transcript 里显示状态服务的行。

后端相关的东西（设备属性、hook 的字样、transcript 的正则、开屏用的程序）都在后端描述文件的 selftest.frames 里，
这个文件里没有协议标识符。字段说明见 DESIGN.md §7.2。

DPU 链路模式（link=dpu，DFS 实验格式；DESIGN.md §7.3）在同一次启动里跑 chain、stale-replay、eyes-swapped 三段，
然后把正向用例留下的一帧输入改掉元数据、经模型的 hook 从模型输入处注入（meta-* 和 zones-wrong，每个一帧），
最后把那一帧输入交给 Stage B 的宿主侧参考解码器再解一遍作对照。不另采“两眼同图”那一段，也没有不接取帧点的那次启动。
"""
from __future__ import annotations

import csv
import glob
import gzip
import json
import math
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from psl import common as C
from psl import dfs as D
from psl import framemark as F
from psl import mr as MR
from psl.ppmcheck import parse_ppm

CAPTURE_SCHEMA = "psl-display-capture/1"
INSTANCE = "displaytest"
SEGMENT_FRAMES = 8             # 每段连续的帧号个数（判定至少要 8 个不同的帧号）
FRAME_TIMEOUT = 90             # 等下一个帧号出现在 AP 输出上的最长秒数（软件渲染下一帧约 8 秒）
START_TIMEOUT = 240            # 从测试画面客户端启动到第一帧带内容的画面
SETTLE_TIMEOUT = 40            # 一段的最后一帧出现在 AP 输出之后，等模型把它写进证据表
HOOK_TIMEOUT = 120             # 等模型回复一条 hook 的最长秒数（等的是回复，不是固定的时间）
# 段按模型证据表里的帧号定（segment_model）：段首放在模型当前帧号之后约 HOOK_LEAD_S 秒，故障 hook 带 at=<段首>，
# 由模型到了那一帧自己施加；AP 侧的截屏只是采样，段一直延长到段内至少采到 AP_MIN_SAMPLES 个不同的帧号（最长
# SEGMENT_MAX 帧）。软件渲染下几秒一帧，段就是 SEGMENT_FRAMES 帧、每帧都截到；GPU 下一秒几帧，截到的是其中一部分。
AP_MIN_SAMPLES = 3
SEGMENT_MAX = 64
HOOK_LEAD_S = 5.0
PATHS = {"window": "vivian-qemu-frames", "lease": "vivian-qemu-frames-lease"}
# (链路模式, 上屏方式) → 后端
BACKENDS = {("bypass", "window"): "vivian-qemu-frames", ("bypass", "lease"): "vivian-qemu-frames-lease",
            ("dpu", "window"): "vivian-qemu-frames-dpu", ("dpu", "lease"): "vivian-qemu-frames-dpu-lease",
            ("mr", "window"): "vivian-qemu-frames-mr", ("mr", "lease"): "vivian-qemu-frames-mr-lease",
            ("mr-dpu", "window"): "vivian-qemu-frames-mr-dpu", ("mr-dpu", "lease"): "vivian-qemu-frames-mr-dpu-lease"}
# MR：不接合成器的模型变体（故障注入、屏端处理），用例 → (后端, 重放哪些帧号)。帧号按相机目录里去掉的那次曝光排：
# 相机每 4 个显示帧曝光一次（落在第 1、5、9… 帧时刻之后 3 ms）；第 13、17、21 帧之后的三次曝光没有：第 22 帧起断流
# （离手里那张相机帧的曝光满 3 个曝光周期），第 26 帧恢复。
MR_REPLAY: Dict[str, Tuple[str, List[int]]] = {
    "alpha-inverted": ("vivian-qemu-frames-mr-inject-alpha", [27, 28, 29, 30]),
    "camera-stale": ("vivian-qemu-frames-mr-inject-stale", [27, 28, 29, 30]),
    "screen-chroma": ("vivian-qemu-frames-mr-chroma", [27, 28, 29, 30]),
    "screen-uniformity": ("vivian-qemu-frames-mr-uniformity", [27, 28, 29, 30]),
    "screen-gamma": ("vivian-qemu-frames-mr-gamma", [27, 28, 29, 30]),
    "screen-tonemap": ("vivian-qemu-frames-mr-tonemap", [27, 28, 29, 30]),
    "screen-lut3d": ("vivian-qemu-frames-mr-lut3d", [27, 28, 29, 30]),
    "no-recover": ("vivian-qemu-frames-mr-inject-norecover", list(range(18, 31))),
}
MR_LIVE = ("chain", "camera-stall", "hz-switch", "svc-reset", "compositor-restart", "multi-layer")
EMU_BUSY_TIMEOUT = 3600        # 别的模拟器实例在运行时最多等这么久（秒）
# --gpu（M5.10）：客体的 GPU 路线。none = 原来的后端（默认，行为不变）；其他 = 同名后端加后缀（venus → -venus）。
# 找不到加了后缀的后端描述就报错，不回退到 CPU 的那个。加后缀的后端在 selftest.frames.gpu 里写怎样在客体里核对设备。
GPU_SUFFIX = {"none": "", "venus": "-venus"}
CAMERA_PIN_ENV = "PSL_DISPLAYTEST_CAMERA_DIR"        # 环境变量：一个相机目录，顶替后端描述里 mr.camera_src 的位置
PACKAGE_PIN_ENV = "PSL_DISPLAYTEST_PACKAGE_DIR"      # 环境变量：一个目录，里面的包文件顶替后端描述里同名的包
INJECT_BASE = 900000           # 从模型输入处注入的帧用的帧号：远离运行时自己数的帧号
# DPU 模式里从模型输入处注入的用例 → 元数据的改法（psl/dfs.py 的 mutate_meta）
INJECTIONS: Dict[str, str] = {"meta-bad-crc": "crc", "meta-no-end-mark": "end-mark", "meta-bounds": "bounds",
                              "meta-last-size": "last-size", "zones-wrong": "zones"}
# 用例 → 段名、故障 hook 的键（selftest.frames.hooks）
SEGMENTS: Dict[str, Tuple[str, Optional[str]]] = {
    "chain": ("chain", None),
    "frame-dropped": ("drop", "drop"),
    "stale-replay": ("replay", "replay"),
    "eyes-swapped": ("swap", "swap"),
}
NOTAP_CASE = "model-disconnected"
# MR：后端描述 selftest.frames.mr 里的正则 → transcript 事件的名字
MR_EVENTS = {"cam_regex": "mr_cam", "mr_regex": "mr_blend", "stalled_regex": "mr_stalled", "recovered_regex": "mr_recovered",
             "clock_regex": "mr_clock", "svc_reset_regex": "mr_svc_reset", "abnormal_regex": "mr_abnormal",
             "gate_regex": "mr_gate"}
GAZE_ENV = "PICO_SWAN_DFS_GAZE"       # 运行时的环境变量：固定的注视点 <gx>,<gy>（compositor/docs/07-dfs-encode.md §4）
PSL = [sys.executable, str(C.DEVTOOLS / "bin" / "psl")]


def ssh_port() -> int:
    raw = (os.environ.get("PSL_DISPLAYTEST_SSH_PORT") or "").strip()
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= 65535 else 2262


def _image_present(ref: str, wait: float = 90.0) -> bool:
    """镜像在不在。这台机器上的 Docker 偶尔有一两分钟按标签查不到明明存在的镜像（docker images 里列着，
    docker image inspect 说没有），过后自己恢复：查不到时隔几秒再查，最多等 wait 秒。"""
    deadline = time.time() + wait
    while True:
        if C.image_exists(ref):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(5.0)


def qmp_exchange(argv: Sequence[str], msgs: Sequence[Dict], timeout: float = HOOK_TIMEOUT) -> Tuple[List[Dict], bool]:
    """经一条通到 QMP 套接字的管道（argv，例如 docker exec -i <容器> socat - UNIX-CONNECT:<套接字>）发几条命令，
    一直等到每条命令都有了回复（return 或 error）才断开，最多等 timeout 秒。返回 (收到的回复, 是否等齐了)；
    QMP 的问候和异步事件不算回复。
    不能按固定的时间等：hook 在模型里是同步执行的（frame replay 要读一帧、展开两只眼、落盘），机器忙的时候一条要好几秒，
    固定等半秒就会把回复丢掉、把一帧其实已经交给模型的注入当成没做成（2026-12-12 在负载 20 的机器上发生过）。"""
    proc = subprocess.Popen(list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    replies: List[Dict] = []
    buf = b""
    deadline = time.time() + timeout
    try:
        proc.stdin.write("".join(json.dumps(m) + "\n" for m in msgs).encode("utf-8"))
        proc.stdin.flush()
        fd = proc.stdout.fileno()
        while len(replies) < len(msgs):
            left = deadline - time.time()
            if left <= 0:
                break
            ready, _, _ = select.select([fd], [], [], min(left, 1.0))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:                                 # 对端关了
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(obj, dict) and ("return" in obj or "error" in obj):
                    replies.append(obj)
    except (BrokenPipeError, OSError):
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()
    return replies, len(replies) >= len(msgs)


def parse_gaze(text: str) -> Optional[Tuple[float, float]]:
    """"<gx>,<gy>"，各在 -1..1 → (gx, gy)；写错了 → None。"""
    parts = (text or "").split(",")
    try:
        gx, gy = (float(x) for x in parts) if len(parts) == 2 else (None, None)
    except ValueError:
        return None
    if gx is None or not (-1.0 <= gx <= 1.0 and -1.0 <= gy <= 1.0):
        return None
    return gx, gy


def accel_args(emu) -> List[str]:
    """原生运行方式下默认用 TCG（--accel tcg）。AP 侧的判据靠截屏采样读帧号：每段要采到 8 个不同的帧号，一张
    3552×3840 的截屏要约 1 秒；TCG 下软件渲染一帧约 8 秒，采样跟得上。HVF 下客体每秒出 3–4 帧，一段 8 帧两三秒就过去了，
    只能采到 1–2 个帧号，还会采到写了一半的画面（2026-12-12 实测：chain 段 6 帧读不出帧号、只有 2 个不同的帧号）。
    判据不改，所以让客体按原来的节奏出帧。PSL_EMU_ACCEL 给了时照它（例如只看模型一侧时用 hvf）。docker 只有 TCG。"""
    if emu.default_runner() != "native" or (os.environ.get(emu.ACCEL_ENV) or "").strip():
        return []
    return ["--accel", "tcg"]


def _no_paths(ex: Exception, name: str) -> str:
    """异常的说明里不带宿主路径（OSError 的文本里有完整路径，证据记录不收家目录路径）：只留文件名和原因。"""
    why = getattr(ex, "strerror", None) or str(ex)
    for p in {getattr(ex, "filename", None), getattr(ex, "filename2", None)} - {None}:
        why = why.replace(str(p), Path(str(p)).name)
    return "%s：%s" % (name, why)


class CaptureError(C.PslError):
    """采集本身没做成（虚拟设备没起来、客体里的准备失败、等不到帧）：不是哪个检查点的判定结果。"""


# ---------------------------------------------------------------- 纯函数：解析与组装（单元测试覆盖）
def frames_config(be: Dict) -> Dict:
    return dict(((be or {}).get("selftest") or {}).get("frames") or {})


def host_check_problems(backend: str, fc: Dict) -> List[str]:
    """--gpu：selftest.frames.gpu.host_checks 里的宿主检查（WORK 下的脚本加参数，例如 build-vivian-qemu.py --check：
    补丁版 QEMU 还是不是当前阶段 B overlay 和补丁编的；kernel-export.py emu --check：内核变体和阶段 B 的模块树配不配套）。
    退出码非 0 就是缺的前提，带上脚本的输出和重编的命令；不自动重编，也不回退。"""
    out: List[str] = []
    g = fc.get("gpu") or {}
    if g.get("qemu_binary"):
        q = Path(g["qemu_binary"]) if os.path.isabs(g["qemu_binary"]) else C.WORK / g["qemu_binary"]
        if not q.is_file():
            out.append("%s：没有补丁版 QEMU %s（先跑 python3 simulator/gpu/venus/build-vivian-qemu.py --jobs 4）"
                       % (backend, g["qemu_binary"]))
    for argv in g.get("host_checks") or []:
        script = C.WORK / argv[0]
        if not script.is_file():
            out.append("%s：没有宿主检查脚本 %s" % (backend, argv[0]))
            continue
        try:
            cp = subprocess.run([sys.executable, str(script)] + list(argv[1:]), capture_output=True, text=True, timeout=600)
            rc, text = cp.returncode, (cp.stdout + cp.stderr).strip()
        except (OSError, subprocess.SubprocessError) as e:
            rc, text = -1, str(e)
        if rc != 0:
            fix = " ".join(a for a in argv if a != "--check")
            if argv[0].endswith("build-vivian-qemu.py"):
                fix += " --jobs 4"
            out.append("%s：%s 没通过（退出码 %s）：%s；先跑 python3 %s"
                       % (backend, " ".join(argv), rc, " / ".join(text.splitlines()[-6:]) or "无输出", fix))
    return out


def read_table(path: Path) -> List[Dict]:
    """设备模型的证据表（frames.csv，表头以 # 开头）→ 行的列表；文件不存在 → []。"""
    try:
        with open(str(path), newline="") as fh:
            first = fh.readline()
            if not first.startswith("#seq,"):
                raise CaptureError("%s 不是帧证据表（表头 %r）" % (path.name, first[:40]))
            names = first.lstrip("#").rstrip("\r\n").split(",")
            return [dict(zip(names, r)) for r in csv.reader(fh) if r and len(r) >= len(names)]
    except FileNotFoundError:
        return []


def mr_table(rows: Sequence[Dict]) -> List[Dict]:
    """证据表里眼输出行的 seq 是眼输出自己的计数（b13-eye-backend.md 的 frame out seq），和输入帧的采集序号不一定相等：
    没有出图的输入帧不占号（例如还没有任何相机记录可投的第 1 帧）。按位置把每条眼输出行挂到它前面最近的那条输入帧
    上：返回的行里 seq 换成那条输入帧的采集序号，原来的记在 out_seq 里。"""
    out: List[Dict] = []
    last = None
    for r in rows:
        r = dict(r)
        if r.get("kind") in ("in", "test"):
            last = r.get("seq")
        elif r.get("kind") in ("eyeL", "eyeR") and last is not None:
            r["out_seq"], r["seq"] = r.get("seq"), last
        out.append(r)
    return out


def table_window(rows: Sequence[Dict], lo: int, hi: int) -> List[Dict]:
    """证据表里属于帧号 lo–hi 的行：从输入帧 lo 那一行起，到帧号大于 hi 的输入帧之前。按位置取而不按帧号取：
    重放旧帧时眼输出的帧号是旧的，按帧号取会把它漏掉。"""
    out: List[Dict] = []
    inside = False
    for r in rows:
        if r.get("kind") in ("in", "test") and r.get("status") == "ok":
            try:
                n = int(r["frame_no"])
            except (KeyError, ValueError):
                n = -1
            inside = lo <= n <= hi
        if inside and r.get("status") == "ok":
            out.append(r)
    return out


def parse_transcript(text: str, fc: Dict) -> Tuple[List[Dict], Dict[int, int]]:
    """transcript → (RPC 事件 [{order, name, args}…], {输入帧的采集序号: 它在 transcript 里的行号})。
    order 是 transcript 自己的行号：RPC 和帧在同一条记录里，先后次序由它给出。"""
    specs = [(e["name"], re.compile(e["regex"])) for e in fc.get("rpc_events") or []]
    frame_rx = re.compile(fc["frame_in_regex"]) if fc.get("frame_in_regex") else None
    events: List[Dict] = []
    frame_order: Dict[int, int] = {}
    dfs = fc.get("dfs") or {}
    for key in ("model_dfs_regex", "model_refuse_regex"):       # 模型对每只眼的元数据的结论，记在紧跟输入帧的行里
        if dfs.get(key):
            specs.append(({"model_dfs_regex": "dfs_eye", "model_refuse_regex": "dfs_refuse"}[key], re.compile(dfs[key])))
    mr = fc.get("mr") or {}
    # MR：模型对每个显示帧、每只眼的记录，以及时钟和断流的事件。排在前面：相机异常的上报行也符合“显示服务上报”那条
    # 通用的正则，先到先得
    specs = [(name, re.compile(mr[key])) for key, name in MR_EVENTS.items() if mr.get(key)] + specs
    last_in: Optional[int] = None
    for line in text.splitlines():
        head = line.split(" ", 1)[0]
        if not head.isdigit():
            continue
        order = int(head)
        if frame_rx is not None:
            m = frame_rx.search(line)
            if m:
                last_in = int(m.group("seq"), 16)
                frame_order[last_in] = order
                continue
        for name, rx in specs:
            m = rx.search(line)
            if m:
                ev = {"order": order, "name": name, "args": m.groupdict()}
                if name.startswith(("dfs_", "mr_")):
                    ev["table_seq"] = last_in
                events.append(ev)
                break
    return events, frame_order


def parse_runtime_log(text: str, fc: Dict) -> Tuple[Optional[Dict], Dict[int, Optional[int]]]:
    """运行时（合成器一侧）的日志 → (标记带打开时的参数或 None, {日志里的帧号: 日志里那 8 个字节解出的帧号})。
    后者是 AP 侧的独立通道：只作辅助。字节解不出来时值是 None。"""
    on = None
    if fc.get("runtime_mark_on_regex"):
        m = re.search(fc["runtime_mark_on_regex"], text)
        on = m.groupdict() if m else None
    out: Dict[int, Optional[int]] = {}
    rx = re.compile(fc["runtime_mark_regex"]) if fc.get("runtime_mark_regex") else None
    for m in (rx.finditer(text) if rx else []):
        try:
            got = F.parse_bytes(bytes.fromhex(m.group("bytes")))["frame_no"]
        except (F.MarkError, ValueError):
            got = None
        out[int(m.group("frame"))] = got
    return on, out


def ap_frames(samples: Sequence[Dict], aux: Dict[int, Optional[int]], lo: int, hi: int) -> List[Dict]:
    """AP 侧这一段的帧：每个帧号取第一次拍到的那张截屏；日志里有、截屏没拍到的帧号也列出来（seq = None）。"""
    seen: Dict[int, Dict] = {}
    for s in samples:
        n = s.get("seq")
        if isinstance(n, int) and lo <= n <= hi and n not in seen:
            seen[n] = s
    out: List[Dict] = []
    for n in range(lo, hi + 1):
        if n in seen:
            s = seen[n]
            f = {"seq": n, "eye": None, "size": s["size"], "t_ns": s["t_ns"], "digest": s["digest"],
                 "content": s.get("eyes")}
            if n in aux:
                f["aux_seq"] = aux[n] if aux[n] is not None else -1
            out.append(f)
        elif n in aux:
            out.append({"seq": None, "aux_seq": aux[n] if aux[n] is not None else -1, "eye": None, "size": None,
                        "t_ns": None, "note": "截屏采样没有拍到这一帧（运行时日志里有）"})
    return out


def assemble(fc: Dict, eye_split: str, lo: int, hi: int, samples: Sequence[Dict], aux: Dict[int, Optional[int]],
             model_rows: Sequence[Dict], rpc: Sequence[Dict], frame_order: Dict[int, int], backend: str,
             fault: Optional[str] = None, hook: Optional[str] = None, segment: Optional[Dict] = None) -> Dict:
    """把一段的三路观测拼成 capture。model_rows = decode_row() 的结果（已经带上从像素里解出的值）。
    segment：段的来历（segment_model / segment 的 info）。给了它而 ap_every_frame 不为真，判定按"AP 侧只是采样"的
    判据（displaytest.judge）；ap_every_frame 为真（--gpu none）时判据和原来一样严。"""
    size = list(fc["size"])
    dpu = fc.get("link") == "dpu"
    panel = list(fc["panel_size"]) if (dpu or fc.get("link") == "mr") else (list(fc["eye_size"]) if eye_split == "lr" else size)
    verdicts: Dict[int, Dict] = {}               # 输入帧的采集序号 → 模型对它两只眼的元数据的结论
    for e in rpc:
        if e["name"] in ("dfs_eye", "dfs_refuse") and e.get("table_seq") is not None:
            v = verdicts.setdefault(e["table_seq"], {})
            if e["name"] == "dfs_eye":
                v[e["args"]["eye"]] = {k: e["args"][k] for k in ("zones", "issues", "redundancy", "crc")}
            else:
                v.setdefault("refused", []).append(e["args"]["eye"])
    rpc = [e for e in rpc if not e["name"].startswith(("dfs_", "mr_"))]
    cap: Dict = {"schema": CAPTURE_SCHEMA,
                 "mode": {"link": fc.get("link", "bypass"), "size": size, "panel_size": panel,
                          "refresh_hz_nominal": fc.get("refresh_hz_nominal", 72), "path": fc.get("path", "window"),
                          "eye_split": eye_split},
                 "ap": ap_frames(samples, aux, lo, hi), "model": [], "left": [], "right": [],
                 "rpc": [dict(e) for e in rpc if e["name"] in ("display_on", "display_off")],
                 "source": {"producer": "psl displaytest", "backend": backend, "window": [lo, hi], "fault": fault,
                            "hook": hook, "ap": "screendump 采样", "model": "frames.csv + 落盘图独立解码",
                            "rpc_all": [dict(e) for e in rpc]}}
    if segment:
        cap["source"]["segment"] = dict(segment)
    if dpu:
        cap["mode"]["eye_split"] = "lr"
        cap["mode"]["format"] = (fc.get("dfs") or {}).get("format", "实验格式")
        if (fc.get("dfs") or {}).get("gaze"):
            cap["mode"]["dfs_gaze"] = fc["dfs"]["gaze"]       # 编码器用的固定注视点（不给 = 居中）
    if fc.get("link") == "mr":
        cap["mode"]["eye_split"] = "lr"
        cap["mode"]["format"] = (fc.get("mr") or {}).get("format", "实验格式")
        cap["mode"]["min_frames"] = int((fc.get("mr") or {}).get("min_frames", 4))
    for f in model_rows:
        f = dict(f)
        bucket = {"in": "model", "test": "model", "eyeL": "left", "eyeR": "right"}.get(f.pop("kind"))
        if bucket is None:
            continue
        if bucket == "model" and f.get("table_seq") in frame_order:
            f["order"] = frame_order[f["table_seq"]]
        if bucket == "model" and dpu:
            f["model_dfs"] = verdicts.get(f.get("table_seq"), {})
        cap[bucket].append(f)
    return cap


_REFS: Dict[tuple, D.Reference] = {}


def link_metas(px: bytes, w: int, h: int, fc: Dict) -> Dict[str, Dict]:
    """链路帧里两只眼的元数据，由开发工具自己解：{"L": {valid, issues, values, zones…}, "R": …}。"""
    dfs = fc.get("dfs") or {}
    row = 0 if dfs.get("meta_row", "top") == "top" else h - 1
    out: Dict[str, Dict] = {}
    for eye, x0 in zip("LR", dfs.get("eye_x") or [0, w // 2]):
        try:
            elems, carrier = D.decode_carrier(px, w, h, int(x0), row)
        except D.DfsError as e:
            out[eye] = {"valid": False, "issues": [{"id": "carrier", "text": str(e)}]}
            continue
        m = D.check_meta(elems, fc["eye_size"], fc["panel_size"])
        m["values"] = elems
        m["carrier"] = carrier
        out[eye] = m
    return out


def _decode_row_dpu(f: Dict, kind: str, px: bytes, w: int, h: int, fc: Dict,
                    source: Optional[Callable[[int], Optional[Tuple[int, int, bytes]]]]) -> Dict:
    """DPU 模式的一行：输入帧 → 两只眼的元数据；眼输出 → 画面内容的眼别、与参考图的误差（按区域）。"""
    dfs = fc.get("dfs") or {}
    if kind in ("in", "test"):
        f["content"] = D.link_content(px, w, h)
        f["meta"] = link_metas(px, w, h, fc)
        return f
    f["eye"] = f["content"] = D.panel_eye(px, w, h)
    f["eye_band"] = {"eyeL": "L", "eyeR": "R"}.get(f.get("band_kind"))
    own = "L" if kind == "eyeL" else "R"
    src = source(f["seq"]) if (source is not None and f["seq"] is not None) else None
    meta = link_metas(src[2], src[0], src[1], fc).get(own) if src else None
    if not meta or not meta.get("valid"):
        f["err"] = None
        f["err_note"] = "没有可用的分区（%s）" % ("输入帧的元数据无效" if meta else "找不到这一帧的输入帧")
        return f
    zx = D.axis_zones(meta["zones"]["x"]["out"], meta["zones"]["x"]["in"])
    zy = D.axis_zones(meta["zones"]["y"]["out"], meta["zones"]["y"]["in"])
    eye = 0 if own == "L" else 1
    key = (eye, w, h, dfs.get("view_rot", "right"), fc.get("pattern", "dfsgrid"))
    try:
        if key not in _REFS:
            _REFS[key] = D.Reference(eye, w, h, key[3], key[4])
        f["err"] = D.analyse(px, w, h, _REFS[key], zx, zy, D.exclusions(zx, zy, eye, fc))
    except D.DfsError as e:
        f["err"] = None
        f["err_note"] = str(e)
    return f


def content_of(px: bytes, w: int, h: int, fc: Dict) -> Optional[str]:
    """一幅链路帧里的画面内容：眼标记图案 → "LR" 之类；坐标网格图案（DPU 模式）→ 两半的底色。不是测试图案 → None。"""
    if fc.get("pattern") == "dfsgrid":
        return D.link_content(px, w, h)
    if fc.get("pattern") == "mr":
        m = fc.get("mr") or {}
        return MR.link_content(px, w, h, int(fc["eye_size"][0]), bool(m.get("dpu")), m.get("pattern", "mr"))
    return F.decode_eyes(px, w, h, fc["eye_size"])["eyes"] if w % int(fc["eye_size"][0]) == 0 else None


def mr_timeline(rows: Sequence[Dict], text: str, fc: Dict, camera: MR.Camera) -> Tuple[Dict[int, Dict], List[Dict], Dict[int, Dict]]:
    """MR：按 transcript 里的先后，把模型收到的帧和时钟 / 复位事件排成一列，由 psl/mr.py 推出每个显示帧的预期。
    返回 ({采集序号: 预期}, transcript 事件, {采集序号: {眼: {事件名: 模型记的参数}}})。"""
    events, order = parse_transcript(text, fc)
    mr = fc.get("mr") or {}
    items: List[Tuple[int, Dict]] = []
    for r in rows:
        if r.get("kind") in ("in", "test") and r.get("status") == "ok" and int(r["seq"]) in order:
            n = int(r["frame_no"]) if r.get("frame_no_src") == "pixel" else -1
            items.append((order[int(r["seq"])], {"kind": "frame", "seq": int(r["seq"]), "frame_no": n}))
    for e in events:
        if e["name"] == "mr_clock":
            items.append((e["order"], {"kind": "hz", "hz": int(e["args"]["hz"])}))
        elif e["name"] == "mr_svc_reset":
            items.append((e["order"], {"kind": "svc-reset"}))
    items.sort(key=lambda it: it[0])
    tl = MR.timeline([it[1] for it in items], camera, int(mr.get("hz", 72)), int(mr.get("stall", 3)))
    reports: Dict[int, Dict] = {}
    for e in events:
        if e["name"] in ("mr_cam", "mr_blend", "mr_stalled", "mr_recovered") and e.get("table_seq") is not None:
            reports.setdefault(e["table_seq"], {}).setdefault(e["args"]["eye"], {})[e["name"]] = dict(e["args"], order=e["order"])
    return {f["seq"]: f for f in tl}, events, reports


def _decode_row_mr(f: Dict, kind: str, px: bytes, w: int, h: int, fc: Dict, mr: Optional[Dict]) -> Dict:
    """MR 的一行：输入帧 → 两个半边对图案定义（载体）；眼输出 → 对期望值（图案定义 + 相机帧 + 混合公式）按三类区域比。
    眼别不单独从画面读（Alpha 反相、Gamma 都会改掉窗口的颜色）：全不透明区的期望值本身就分左右眼（左眼青色窗口、
    1 个黑块，右眼黄色、2 个），所以归到 mr-opaque 那个检查点（eye_check）。"""
    mr = mr or {}
    cfg = fc.get("mr") or {}
    dpu = bool(cfg.get("dpu"))
    name = cfg.get("pattern", "mr")
    f["pattern"] = name
    if kind in ("in", "test"):
        f["content"] = MR.link_content(px, w, h, int(fc["eye_size"][0]), dpu, name)
        try:
            if not f["content"]:
                f["mr_carrier"] = None
            elif dpu:                             # 分区取自这一帧左半的帧内元数据（开发工具自己解）
                f["meta"] = link_metas(px, w, h, fc)
                m = f["meta"].get("L") or {}
                if not (m.get("valid") and (f["meta"].get("R") or {}).get("valid")):
                    raise MR.MrError("帧内元数据无效：%s" % [i["id"] for e in "LR" for i in (f["meta"].get(e) or {}).get("issues", [])])
                if m["values"] != f["meta"]["R"]["values"]:
                    raise MR.MrError("左右眼帧内元数据不同")
                f["mr_carrier"] = MR.check_carrier_dpu(px, w, h, D.axis_zones(m["zones"]["x"]["out"], m["zones"]["x"]["in"]),
                                                       D.axis_zones(m["zones"]["y"]["out"], m["zones"]["y"]["in"]))
            else:
                f["mr_carrier"] = MR.check_carrier(px, w, h, int(fc["eye_size"][0]), name)
        except MR.MrError as e:
            f["mr_carrier"], f["problem"] = None, str(e)
        f["mr_model"] = (mr.get("reports") or {}).get(f["table_seq"], {})
        t = (mr.get("timeline") or {}).get(f["table_seq"])
        f["mr"] = {"t": t["t"], "hz": t["hz"], "expect": t["eyes"]} if t else None
        return f
    own = "L" if kind == "eyeL" else "R"
    f["eye"], f["eye_check"] = None, "mr-opaque"
    f["eye_band"] = {"eyeL": "L", "eyeR": "R"}.get(f.get("band_kind"))
    t = (mr.get("timeline") or {}).get(f["table_seq"])
    cam = mr.get("camera")
    if t is None or cam is None:
        f["mr"], f["mr_note"] = None, "这一帧不在时间线里（transcript 里没有它的输入帧）"
        return f
    exp = t["eyes"][own]
    try:
        # DPU：眼图转了 90°；面板底部 32 行里有输入帧的标记带展开后的那一块和模型自己画的带，不比
        regions = MR.check_panel(px, w, h, 0 if own == "L" else 1, cam, exp, t["t"], int(cfg.get("exclude_top_rows", 16)),
                                 mr.get("screen"), "right" if dpu else "none", 32 if dpu else 0, name)
        f["mr"] = {"t": t["t"], "hz": t["hz"], "expect": exp, "regions": regions}
    except (MR.MrError, OSError, StopIteration) as e:
        f["mr"], f["mr_note"] = None, "期望值算不出来：%s" % e
    return f


def decode_row(row: Dict, frame_dir: Path, fc: Dict, source: Optional[Callable[[int], Optional[Tuple[int, int, bytes]]]],
               mr: Optional[Dict] = None) -> Dict:
    """证据表的一行 + 它的落盘图 → capture 里的一帧。帧号、眼别、摘要都从落盘图重新算；表里的值放在 reported_*。
    source(帧号) 给出那个帧号的输入帧像素（眼输出和它比对区域）。"""
    kind = row["kind"]
    f: Dict = {"kind": kind, "seq": None, "eye": None, "size": [int(row["width"]), int(row["height"])],
               "t_ns": int(row["vtime_ns"]), "table_seq": int(row["seq"]), "file": row.get("file"),
               "reported_seq": int(row["frame_no"]) if row.get("frame_no_src") == "pixel" and int(row["frame_no"]) >= 0 else None,
               "reported_digest": row["sha"] if row.get("sha") not in (None, "", "-") else None}
    if "out_seq" in row:
        f["out_seq"] = int(row["out_seq"])
    path = frame_dir / row["file"]
    try:
        w, h, px = F.read_ppm(path)
    except (OSError, F.PpmError) as e:
        f["problem"] = "落盘图读不了：%s" % e
        return f
    f["size"] = [w, h]
    f["digest"] = F.payload_sha256(px)
    mark = fc.get("mark") or {}
    # 输入帧的标记带是运行时画的；眼输出的是模型自己画的，位置可以不同（DPU 模式：前者在左下角，后者在左上角）
    origin = mark.get("origin", "tl") if kind in ("in", "test") else mark.get("panel_origin", mark.get("origin", "tl"))
    try:
        band = F.decode_band(px, w, h, int(mark.get("cell", 8)), origin)
        f["seq"] = band["frame_no"]
        f["band_kind"] = band["kind"]
    except F.MarkError as e:
        f["problem"] = "落盘图里读不出标记带（%s）" % e.reason
    if kind == "test" or row.get("source") == "replay":
        # 从模型输入处注入的帧（hook frame replay），不是 AP 提交的。证据表的 source 列写 replay
        # （b11-frame-interface.md §5）；行的 kind 取自帧里的标记带，注入时画的是 in，所以不能只看 kind
        f["replay"] = True
    if fc.get("link") == "mr":
        return _decode_row_mr(f, kind, px, w, h, fc, mr)
    if fc.get("link") == "dpu":
        if kind in ("eyeL", "eyeR") and row.get("frame_no_src") == "none":
            # 模型的证据表没有给这帧眼输出记帧号（它自己回读标记带没读出来）：没有可对照的值，不算“不一致”，
            # 但要记下来（帧号仍然只取像素里的）
            del f["reported_seq"]
            f["reported_seq_missing"] = row.get("note") or "none"
        return _decode_row_dpu(f, kind, px, w, h, fc, source)
    eyes = F.decode_eyes(px, w, h, fc["eye_size"])
    f["content"] = eyes["eyes"]
    if kind in ("eyeL", "eyeR"):
        f["eye"] = eyes["eyes"]
        f["eye_band"] = {"eyeL": "L", "eyeR": "R"}.get(f.get("band_kind"))
        src = source(f["seq"]) if (source is not None and f["seq"] is not None) else None
        f["region"] = F.region_of(px, w, h, src[2], src[0], src[1]) if src else None
    return f


# ---------------------------------------------------------------- 会话
class Session:
    """一次启动。log 是给人看的运行日志（logs/displaytest-*.log）；art 是这次运行留下的文件（out/evidence/<id>/）。"""

    def __init__(self, backend: str, log: Path, art: Path, keep: bool = False, gpu: str = "none"):
        from psl import emu
        self.emu = emu
        self.gpu = gpu
        self.gpu_check: Optional[Dict] = None               # --gpu：客体里核对设备的结果（check_gpu）
        self.backend = backend
        self.be = emu.load_backend(backend)
        self.fc = frames_config(self.be)
        self.log, self.art, self.keep = log, art, keep
        self.dir = emu.instance_dir(INSTANCE)
        self.target = ["-t", "emu:" + INSTANCE]
        self.samples: List[Dict] = []
        self.last_seq = 0
        self.started = False
        self.t0 = time.time()
        self.guest_packages: Dict[str, str] = {}
        self.kept: List[str] = []
        self.xr_path: Optional[str] = None
        self.runtime_meta: Optional[List[int]] = None       # 运行时日志里记的元数据（172 个值），独立通道
        self.model_image_id: Optional[str] = None           # 这个实例的容器实际用的 QEMU 镜像号
        self.model_image_pin: Optional[str] = None          # 用环境变量指定了模型镜像时，指定的是什么
        self.native = False                                 # 这个实例是不是原生运行方式（psl emu 的 runner=native）
        self.kernel_sha256: Optional[str] = None            # 这个实例启动时用的内核文件的摘要
        self.camera: Optional[MR.Camera] = None             # MR：放进实例目录的相机目录
        self.camera_info: Optional[Dict] = None
        self.guest_files: Dict[str, str] = {}               # 这次送进客体的包和程序：文件名 → sha256
        self._home = str(Path.home())

    # ---- 基础
    def write(self, text: str) -> None:
        with open(str(self.log), "a") as f:
            dc = os.environ.get("DOCKER_CONFIG")
            if dc:
                text = text.replace(dc, "<DOCKER_CONFIG>")
            f.write(text.replace(self._home, "~"))

    def say(self, text: str) -> None:
        C.info("displaytest：" + text)
        self.write("[%6.1fs] %s\n" % (time.time() - self.t0, text))

    def psl(self, *args, timeout: float = 1800, check: bool = True) -> Tuple[int, str]:
        sargs = [str(a) for a in args]
        self.write("\n$ psl %s\n" % C.quote(sargs))
        try:
            cp = subprocess.run(PSL + sargs, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                timeout=timeout, encoding="utf-8", errors="replace")
            rc, out, err = cp.returncode, cp.stdout or "", cp.stderr or ""
        except subprocess.TimeoutExpired:
            rc, out, err = 124, "", "（%g 秒超时）\n" % timeout
        self.write(out + ("----- stderr -----\n" + err if err.strip() else "") + "[退出码 %d]\n" % rc)
        if check and rc != 0:
            raise CaptureError("psl %s 退出码 %d：%s" % (" ".join(sargs[:3]), rc, (out + err).strip()[-400:]))
        return rc, out

    def sh(self, script: str, timeout: float = 300, check: bool = True) -> Tuple[int, str]:
        return self.psl("shell", *self.target, "--", script, timeout=timeout, check=check)

    def hook(self, key: str, suffix: str = "", raw: Optional[str] = None, **fmt) -> str:
        """给设备模型发一条 hook（经 QMP：qom-set 写、qom-get 读回复），返回回复。suffix 原样接在命令后面（at=<帧号>）；
        raw 给了就直接发这条命令（不经后端描述的 hooks 表）。"""
        cmd = raw or (self.fc.get("hooks") or {}).get(key)
        if not cmd:
            raise CaptureError("后端 %s 的 selftest.frames.hooks 里没有 %s" % (self.backend, key))
        if fmt:
            cmd = cmd.format(**fmt)
        cmd += suffix
        path = self.fc["model_path"]
        msgs = [{"execute": "qmp_capabilities"},
                {"execute": "qom-set", "arguments": {"path": path, "property": "hook", "value": cmd}},
                {"execute": "qom-get", "arguments": {"path": path, "property": "hook"}}]
        argv = self.emu.qmp_argv(INSTANCE, self.fc["qmp_socket"])     # docker exec socat，或原生实例直接连套接字
        t0 = time.time()
        replies, complete = qmp_exchange(argv, msgs, HOOK_TIMEOUT)      # 等到三条命令都有回复为止，不按固定时间等
        errors = [(r["error"] or {}).get("desc", "?") for r in replies if "error" in r]
        reply = next((r["return"] for r in reversed(replies) if isinstance(r.get("return"), str)), "")
        none = "（没有回复：等了 %.0f 秒，%d 条命令只回了 %d 条）" % (time.time() - t0, len(msgs), len(replies))
        self.write("hook %s → %s%s\n" % (cmd, reply or none, "；QMP 错误：" + "；".join(errors) if errors else ""))
        if errors or not complete or not reply.startswith("ok"):
            raise CaptureError("设备模型没有接受 hook %r：%s" % (cmd, "；".join(errors) or reply or none))
        return reply

    # ---- 启动与准备
    def start(self) -> None:
        emu = self.emu
        d = emu.STATE_ROOT
        running = lambda: sorted(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("_")      # noqa: E731
                                 and emu.is_running(p.name)) if d.is_dir() else []
        others = running()
        if others:                                # 别的会话的实例（不是这里起的，不去停它）：等它停下，等的是条件
            self.say("已有模拟器实例在运行（%s）：同一时间只跑一个，等它停下（最长 %d 秒）" % (", ".join(others), EMU_BUSY_TIMEOUT))
            deadline = time.monotonic() + EMU_BUSY_TIMEOUT
            while others and time.monotonic() < deadline:
                time.sleep(5.0)
                others = running()
        if others:
            raise CaptureError("已有模拟器实例在运行（%s）：同一时间只跑一个，先停掉它" % ", ".join(others))
        self.say("启动虚拟设备（后端 %s）" % self.backend)
        self.started = True
        staged = self._stage()                # 模型在启动时就要读的文件（MR 的相机目录、屏端处理的表）
        self.psl("emu", "start", *([] if staged else ["--fresh"]), "--name", INSTANCE, "--backend", self.backend,
                 "--ssh-port", str(ssh_port()), *(["--memory", str(self.fc["memory"])] if self.fc.get("memory") else []),
                 *accel_args(self.emu))
        self.model_image_id = self._container_image()
        self.native = self.emu.instance_runner(INSTANCE) == "native"
        self.model_qemu = self._real_qemu() if self.native else None
        if self.model_qemu:                       # --gpu：native_qemu_binary 是包装脚本，记真正跑的二进制
            self.model_image_id = "sha256:" + self.model_qemu["sha256"]
        self.model_image_pin = None if self.native else ((os.environ.get(self.emu.IMAGE_PIN_ENV) or "").strip() or None)
        if self.native:
            mi = self.emu.model_identity(INSTANCE)
            self.say("原生 QEMU：%s（sha256 %s，%s，-M %s）" % (mi.get("qemu_binary"), (mi.get("qemu_binary_sha256") or "?")[:12],
                                                          (mi.get("accel") or "?").upper(), mi.get("machine")))
        if self.model_image_pin and self.model_image_pin.startswith("sha256:") and self.model_image_pin != self.model_image_id:
            raise CaptureError("容器镜像号与固定值不符：%s" % self.model_image_id)
        try:                                      # 内核的导出目录也会在运行期间被别的构建换掉：记这个实例启动时用的那一个
            self.kernel_sha256 = C.sha256_file(self.dir / "kernel")
        except OSError:
            self.kernel_sha256 = None
        self.write("模型镜像（这个实例的容器实际用的）：%s%s\n" % (
            self.model_image_id, "（环境变量 %s=%s）" % (self.emu.IMAGE_PIN_ENV, self.model_image_pin)
            if self.model_image_pin else ""))
        if (self.fc.get("mr") or {}).get("replay"):
            self.say("模型：%s；%s" % (self.hook("status"), self.hook("mr_status")))
            return                                # 不接合成器的变体：链路帧由 hook 重放，客体里什么都不用装
        gm = self.fc.get("guest_modules")
        self.psl("devkit", "install", *self.target, timeout=3600, check=not gm)
        share = self.dir / "share"
        if gm:                                   # 内核变体与客体包里的模块树不配套：把配套的模块树送进客体
            src = Path(gm["dir"]) if os.path.isabs(gm["dir"]) else C.WORK / gm["dir"]
            shutil.copytree(str(src), str(share / "modules" / gm["release"]), symlinks=True)
            self.sh("sudo cp -r /mnt/host/modules/%s /usr/lib/modules/ && sudo depmod %s && sudo systemctl restart %s; "
                    "sudo systemctl is-active %s" % (gm["release"], gm["release"], gm["unit"], gm["unit"]), timeout=600)
            shutil.rmtree(str(share / "modules"), ignore_errors=True)
        rc, out = self.sh("for i in $(seq 90); do systemctl --user is-active -q psl-session.target && break; sleep 1; done; "
                          "systemctl --user is-active psl-session.target", check=False)
        if out.strip().splitlines()[-1:] != ["active"]:
            raise CaptureError("图形会话没有就绪（psl-session.target）")
        files = [self._package(self.fc.get("test_package")), self._package(self.fc.get("runtime_package_glob"))] \
            + [self._package(ref) for ref in self.fc.get("extra_packages") or []]
        tool = C.WORK / self.fc["display_tool"]
        for p in files + [tool]:
            shutil.copy2(str(p), str(share / p.name))
            self.guest_files[p.name] = C.sha256_file(share / p.name)      # 别的会话随时会重新构建这些包：记下这次实际用的
        env = "".join("Environment=%s=%s\\n" % kv for kv in sorted((self.fc.get("runtime_env") or {}).items()))
        unit = self.fc.get("runtime_unit", "monado.service")
        self.sh("sudo pacman -U --noconfirm --noprogressbar %s && "
                "mkdir -p ~/.config/systemd/user/%s.d && printf '[Service]\\n%s' > ~/.config/systemd/user/%s.d/50-psl-displaytest.conf && "
                "systemctl --user daemon-reload && install -m755 /mnt/host/%s /tmp/%s"
                % (" ".join("/mnt/host/" + shlex.quote(p.name) for p in files), unit, env, unit, tool.name, tool.name),
                timeout=900)
        sc = self.fc.get("session_conf")
        if sc:                                   # 换会话配置（例如 PROFILE=hmd-dpu）：改配置文件、重启合成器、等会话回来
            seds = " ".join("-e " + shlex.quote("s|^%s=.*|%s=%s|" % (k, k, v)) for k, v in sorted(sc["set"].items()))
            state = "/run/user/$(id -u)/psl-compositor/state.env"
            _, out = self.sh("sudo sed -i %s %s && systemctl --user stop %s 2>/dev/null; rm -f %s; sudo systemctl try-restart %s; "
                             "for i in $(seq 120); do systemctl --user is-active -q psl-session.target && "
                             "grep -q '^PSL_HMD_IS_OUTPUT=' %s 2>/dev/null && break; sleep 1; done; "
                             "systemctl --user is-active psl-session.target; cat %s"
                             % (seds, shlex.quote(sc["file"]), unit, state, " ".join(shlex.quote(u) for u in sc["units"]),
                                state, state),
                             timeout=400, check=False)
            got = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
            want = dict(("PSL_" + k, v) for k, v in sc["set"].items())
            want.update({"PSL_HMD_MODE_W": str(self.fc["size"][0]), "PSL_HMD_MODE_H": str(self.fc["size"][1])})
            wrong = ["%s=%s（要 %s）" % (k, got.get(k), v) for k, v in sorted(want.items()) if got.get(k) != v]
            if "active" not in out.split() or wrong:
                raise CaptureError("换会话配置 %s 之后图形会话没有按预期起来：%s"
                                   % (sc["set"], "；".join(wrong) or "psl-session.target 没有就绪"))
            self.say("会话配置：%s，头显模式 %sx%s" % (" ".join("%s=%s" % kv for kv in sorted(sc["set"].items())),
                                                got.get("PSL_HMD_MODE_W"), got.get("PSL_HMD_MODE_H")))
        _, out = self.sh("pacman -Q monado-pico psl-compositor psl-compositor-tests psl-emu-vivian psl-emu-copro 2>/dev/null; "
                         "echo kernel $(uname -r)", check=False)
        self.guest_packages = {a: b for a, b in (ln.split()[:2] for ln in out.splitlines() if len(ln.split()) >= 2)}
        _, out = self.sh("sudo /tmp/%s %s" % (tool.name, " ".join(shlex.quote(a) for a in self.fc["display_on"])))
        self.say("开屏请求：%s" % (out.strip().splitlines()[-1] if out.strip() else "（没有输出）"))
        if self.fc.get("tap", True):
            self.say("模型：%s" % self.hook("status"))

    def _stage(self) -> bool:
        """把模型启动时要读的文件放进实例目录（实例目录在容器里就是 {state}）。有东西要放时返回 True：这时先把旧实例
        删掉、自己建目录，emu start 就不能再带 --fresh（它会把刚放的文件一起删掉）。"""
        mr = self.fc.get("mr")
        if not mr:
            return False
        self.psl("emu", "reset", "--name", INSTANCE, "--force", timeout=600, check=False)
        self.dir.mkdir(parents=True, exist_ok=True)
        src = C.WORK / mr["camera_src"]
        pin = (os.environ.get(CAMERA_PIN_ENV) or "").strip()
        if pin:                                   # 固定相机目录：模拟器会话会在原地重新渲染它
            src = Path(pin)
            self.write("相机目录用 %s 指定的 %s\n" % (CAMERA_PIN_ENV, pin))
        try:
            self.camera_info = MR.derive_camera_dir(src, self.dir / mr["camera_dir"],
                                                    int(mr["camera_t0_ns"]), [int(x) for x in mr["camera_drop_ns"]],
                                                    int(mr["camera_span_ns"]))
            self.camera = MR.Camera(self.dir / mr["camera_dir"])
        except (MR.MrError, OSError) as e:
            raise CaptureError("相机目录准备不了（%s）：%s" % (mr["camera_src"], str(e).replace(str(src), "<相机目录>")))
        if mr.get("replay") in MR.SCREEN_STAGES:      # 屏端处理的变体：这一级的非直通表
            self.screen = (mr["replay"], MR.screen_table(mr["replay"]))
            C.save_json(self.dir / ("mr-%s.json" % mr["replay"]), self.screen[1])
        self.write("相机目录：%s\n" % json.dumps(self.camera_info, ensure_ascii=False))
        return True

    def _container_image(self) -> Optional[str]:
        """这个实例的容器实际用的镜像号。镜像的标签在运行期间可能被别的构建改指到新镜像（多个会话共用一台机器时
        真的发生过），证据记录里要写实际跑的那一个，不是写记录时标签指向的那一个。
        原生运行方式没有容器：返回实际跑的 QEMU 二进制的 sha256（sha256:<十六进制>），同样是“这次用的模型”的标识。"""
        if self.emu.instance_runner(INSTANCE) == "native":
            sha = self.emu.model_identity(INSTANCE).get("qemu_binary_sha256")
            return "sha256:" + sha if sha else None
        got = ""
        try:
            cp = C.docker("container", "inspect", "--format", "{{.Image}}", self.emu.container_name(INSTANCE),
                          check=False, capture=True, timeout=30)
            got = (cp.stdout or "").strip() if cp.returncode == 0 else ""
        except (C.PslError, OSError, subprocess.SubprocessError):
            got = ""
        return got or (self.emu.load_state(INSTANCE).get("image_id") or None)

    def _real_qemu(self) -> Optional[Dict]:
        """selftest.frames.gpu.qemu_binary：原生运行方式的 native_qemu_binary 是包装脚本（设好库路径、固定宿主 ICD 后
        exec 真正的二进制）时，模型的标识要是真正的二进制。包装脚本里必须写着这个二进制，不然不知道跑的是哪个。"""
        ref = (self.fc.get("gpu") or {}).get("qemu_binary")
        if not ref:
            return None
        real = Path(ref) if os.path.isabs(ref) else C.WORK / ref
        mi = self.emu.model_identity(INSTANCE)
        wrapper = Path(self.emu.native_qemu_binary(self.be))
        try:
            text = wrapper.read_text(errors="replace")
        except OSError as e:
            raise CaptureError("读不了 QEMU 包装脚本 %s：%s" % (wrapper, e))
        if wrapper.resolve() != real.resolve() and str(ref) not in text:
            raise CaptureError("QEMU 包装脚本 %s 里没有 selftest.frames.gpu.qemu_binary（%s）" % (wrapper, ref))
        if not real.is_file():
            raise CaptureError("没有 %s" % real)
        from psl import emu
        # 证据记录里的写法：WORK 下的写成相对路径，不留宿主的家目录（evidence.validate 会拒）
        return {"binary": emu._public_path(str(real)), "sha256": C.sha256_file(real),
                "wrapper": mi.get("qemu_binary"), "wrapper_sha256": mi.get("qemu_binary_sha256")}

    def _package(self, ref: Optional[str]) -> Path:
        p = self._package_ref(ref)
        pin = (os.environ.get(PACKAGE_PIN_ENV) or "").strip()
        m = re.match(r"(.+?)-\d", p.name)
        if pin and m:                             # 固定一组包：目录里有同名包（恰好一个）就用它，别的会话重新构建不影响这一组运行
            found = sorted(f for f in Path(pin).glob(m.group(1) + "-[0-9]*.pkg.tar.*")      # .zst、.xz（psl-gpu-venus）都认
                           if f.name.endswith((".pkg.tar.zst", ".pkg.tar.xz", ".pkg.tar.gz")))
            if len(found) == 1:
                self.write("包 %s 用 %s 里固定的 %s\n" % (m.group(1), PACKAGE_PIN_ENV, found[0].name))
                return found[0]
        return p

    def _package_ref(self, ref: Optional[str]) -> Path:
        if not ref:
            raise CaptureError("后端 %s 的 selftest.frames 里缺包的位置" % self.backend)
        if any(ch in ref for ch in "*?["):
            found = sorted(glob.glob(str(C.WORK / ref)), key=os.path.getmtime)
            if not found:
                raise CaptureError("找不到 %s" % ref)
            return Path(found[-1])
        p = C.WORK / ref
        if p.suffix == ".current" and p.is_file():
            p = p.parent / p.read_text().strip()
        if not p.is_file():
            raise CaptureError("找不到 %s" % ref)
        return p

    def start_client(self) -> None:
        setenv = "".join(" --setenv=%s" % shlex.quote("%s=%s" % kv) for kv in sorted((self.fc.get("client_env") or {}).items()))
        self.sh("systemd-run --user --quiet --collect --unit=psl-displaytest%s %s"
                % (setenv, " ".join(shlex.quote(x) for x in self.fc["client"])))
        self.say("测试画面客户端已启动，等带内容的第一帧")
        limit = float(self.fc.get("start_timeout") or START_TIMEOUT)      # 双倍宽的 MR 帧在软件渲染下慢得多：后端可以放宽
        deadline = time.time() + limit
        while time.time() < deadline:
            s = self.sample()
            if isinstance(s.get("seq"), int) and s.get("eyes"):
                self.say("第一帧带内容的画面：帧号 %d，内容 %s" % (s["seq"], s["eyes"]))
                if self.gpu != "none":
                    self.check_gpu()
                return
            time.sleep(1.0)
        raise CaptureError("等了 %d 秒，AP 输出上没有出现带帧号和眼标记图案的画面（最后一次：%s）"
                           % (limit, (self.samples[-1].get("problem") if self.samples else "没有截屏")))

    def check_gpu(self) -> Dict:
        """--gpu：在客体里核对实际用上的 Vulkan 设备，运行时（monado-service）和测试画面客户端都要是选中的驱动，
        选中的 ICD 给出的设备名要对得上 selftest.frames.gpu.device_regex。对不上抛 CaptureError（用例判失败），
        绝不把回退到 CPU（llvmpipe）的结果算作 GPU 的。"""
        g = self.fc.get("gpu") or {}
        lib, icd, tool = g.get("driver_lib"), g.get("icd"), g.get("device_tool")
        if not (lib and icd and tool and g.get("device_regex")):
            raise CaptureError("后端 %s 的 selftest.frames.gpu 不完整（要 driver_lib、icd、device_tool、device_regex）" % self.backend)
        _, out = self.sh("pid=$(pgrep -u $(id -u) -x monado-service | head -n1); "
                         "cpid=$(systemctl --user show -p MainPID --value psl-displaytest.service); "
                         "for p in monado:$pid client:$cpid; do n=${p%%:*}; q=${p#*:}; "
                         "[ -n \"$q\" ] && [ \"$q\" != 0 ] && grep -oE '/[^ ]*libvulkan[^ ]*[.]so[^ ]*' /proc/$q/maps "
                         "| sort -u | sed \"s|^|$n |\"; done; echo \"libsha $(sha256sum %s | cut -d' ' -f1)\"; VK_DRIVER_FILES=%s %s"
                         % (shlex.quote(lib), shlex.quote(icd), shlex.quote(tool)), check=False, timeout=120)
        libs: Dict[str, List[str]] = {"monado": [], "client": []}
        devices, libsha = [], None
        for ln in out.splitlines():
            k, _, v = ln.strip().partition(" ")
            if k in libs:
                libs[k].append(v.strip())
            elif k == "device":
                devices.append(v.strip())
            elif k == "libsha":
                libsha = v.strip() or None
        problems = []
        for who, loaded in sorted(libs.items()):
            if lib not in loaded:
                problems.append("%s 没有加载 %s（加载的是 %s）" % (who, lib, "、".join(loaded) or "无"))
            bad = [x for x in loaded if any(x.endswith("/" + f) for f in g.get("forbid_libs") or [])]
            if bad:
                problems.append("%s 还加载了 %s" % (who, "、".join(bad)))
        names = [m.group(1) for m in (re.search(r'name="([^"]*)"', d) for d in devices) if m]
        if not names or not all(re.search(g["device_regex"], n) for n in names):
            problems.append("%s 给出的设备是 %s，要的是 /%s/" % (icd, "、".join(names) or "（没有）", g["device_regex"]))
        host = {}
        for ref in g.get("host_files") or []:
            f = Path(ref) if os.path.isabs(ref) else C.WORK / ref
            host[ref] = C.sha256_file(f) if f.is_file() else None
        versions = {}                             # 宿主 Vulkan 的版本：Homebrew 的 opt/<名字> 链到 Cellar/<名字>/<版本>
        for name, ref in sorted((g.get("host_versions") or {}).items()):
            real = os.path.realpath(ref)
            versions[name] = os.path.basename(real) if os.path.exists(real) and real != os.path.abspath(ref) else None
        self.gpu_check = {"gpu": self.gpu, "backend": self.backend, "icd": icd, "driver_lib": lib, "driver_lib_sha256": libsha,
                          "loaded": libs, "devices": devices, "host_files": host, "host_versions": versions,
                          "ok": not problems, "problems": problems}
        self.write("GPU 核对：%s\n" % json.dumps(self.gpu_check, ensure_ascii=False))
        if problems:
            raise CaptureError("--gpu %s：客体里实际用的不是选中的 GPU：%s" % (self.gpu, "；".join(problems)))
        self.say("GPU 核对通过：%s；运行时和客户端都只加载了 %s" % (names[0], lib))
        return self.gpu_check

    # ---- 采样
    def sample(self, keep_as: Optional[str] = None) -> Dict:
        """截一次 AP 输出，从像素里读帧号。keep_as 给了段名就把这张截屏留下（gzip，文件名带它自己的帧号）。"""
        tmp = self.dir / "ap-sample.ppm"
        for attempt in (1, 2):
            self.emu.screendump(INSTANCE, tmp, timeout=60)
            try:
                w, h, px = F.read_ppm(tmp)
                break
            except F.PpmError as e:                       # QEMU 还没写完（负载高时写到一半停顿过半秒）：再截一次
                self.write("AP 截屏不完整（%s）%s\n" % (e, "，再截一次" if attempt == 1 else "，这次不算"))
        else:
            return {"seq": None, "problem": "截屏不完整"}
        s: Dict = {"seq": None, "size": [w, h], "t_ns": int((time.time() - self.t0) * 1e9), "digest": F.payload_sha256(px)}
        mark = self.fc.get("mark") or {}
        try:
            s["seq"] = F.decode_band(px, w, h, int(mark.get("cell", 8)), mark.get("origin", "tl"))["frame_no"]
        except F.MarkError as e:
            s["problem"] = "读不出标记带（%s）" % e.reason
        if s["seq"] is not None:
            s["eyes"] = content_of(px, w, h, self.fc)
            if s["seq"] != self.last_seq:
                self.write("AP 输出：帧号 %d（%.1fs，内容 %s，sha %s）\n"
                           % (s["seq"], s["t_ns"] / 1e9, s.get("eyes"), s["digest"][:16]))
            self.last_seq = s["seq"]
            if keep_as:
                s["kept"] = self._keep_bytes(tmp.read_bytes(), "%s-f%06d-ap.ppm" % (keep_as, s["seq"]))
        self.samples.append(s)
        return s

    def wait_new(self) -> Dict:
        """等 AP 输出上出现一个比上次新的帧号。"""
        prev = self.last_seq
        limit = float(self.fc.get("frame_timeout") or FRAME_TIMEOUT)
        deadline = time.time() + limit
        while time.time() < deadline:
            s = self.sample()
            if isinstance(s.get("seq"), int) and s["seq"] != prev:
                return s
            time.sleep(1.0)
        raise CaptureError("等了 %d 秒，AP 输出停在帧号 %d 不动" % (limit, prev))

    def segment(self, name: str, hook: Optional[str], keep_frame: bool = False) -> Tuple[int, int, Optional[int]]:
        """采一段：从下一个新帧号起连续 SEGMENT_FRAMES 个。hook 在这一段的第一帧出现之后发出（所以故障落在段内）。
        返回 (第一个帧号, 最后一个帧号, 留了 AP 截屏的那个帧号或 None)。"""
        first = self.wait_new()
        lo = first["seq"]
        hi = lo + SEGMENT_FRAMES - 1
        reply = self.hook(hook) if hook else ""
        self.say("段 %s：帧号 %d–%d%s" % (name, lo, hi, "，hook 回复 %s" % reply if hook else ""))
        kept: Optional[int] = None
        got = {lo}
        # 至少 SEGMENT_FRAMES 个帧号、截到至少 AP_MIN_SAMPLES 个不同的帧号（GPU 下截屏跟不上，段跟着延长）
        while self.last_seq < hi or len(got) < AP_MIN_SAMPLES:
            s = self.wait_new()
            got.add(s["seq"])
            if keep_frame and kept is None and lo + 2 <= s["seq"] < hi:
                k = self.sample(keep_as=name)            # 同一帧再截一张留下；刚好换帧了就留新的那一帧
                kept = k["seq"] if k.get("kept") and lo <= (k["seq"] or -1) <= hi else None
        if self.last_seq > hi:
            hi = self.last_seq
            self.say("段 %s：AP 截屏采样跟不上，段延长到帧号 %d" % (name, hi))
        if self.fc.get("tap", True):                     # 等模型把最后一帧写进证据表，再留几秒给它的眼输出
            deadline = time.time() + SETTLE_TIMEOUT
            while time.time() < deadline:
                rows = read_table(self.dir / self.fc["frame_dir"] / "frames.csv")
                if any(r.get("kind") == "in" and r.get("frame_no") == str(hi) for r in rows):
                    time.sleep(3.0)
                    break
                time.sleep(1.0)
        return lo, hi, kept

    def model_frame(self) -> int:
        """模型证据表里最新一条输入帧的帧号（还没有带帧号的输入帧时 -1）。"""
        for r in reversed(read_table(self.dir / self.fc["frame_dir"] / "frames.csv")):
            if r.get("kind") == "in":
                try:
                    n = int(r.get("frame_no", ""))
                except ValueError:
                    continue
                if n >= 0:
                    return n
        return -1

    def set_dump(self, on: bool) -> None:
        """模型落不落盘（frame dump on|off；证据表照样每帧一行）。段外的帧不用读，关掉落盘，GPU 下一秒几帧、一帧
        约 80 MB 的落盘图就不会占满磁盘。"""
        self.hook("dump", raw="frame dump %s" % ("on" if on else "off"))

    def prune(self, keep_from: int) -> int:
        """删掉证据表里帧号 keep_from 之前的输入帧（连同跟在它后面的眼输出）的落盘图，返回删了几个文件。模型每帧都
        落盘（bypass 一帧约 80 MB）；软件渲染下几秒一帧，段外的帧没几个，GPU 下一秒几帧，段外的帧几十秒就能占满
        磁盘。段内的帧不在这里删，model_rows 解完再删。"""
        fdir = self.dir / self.fc["frame_dir"]
        rows = read_table(fdir / "frames.csv")
        i = getattr(self, "_pruned", 0)
        n = 0
        while i < len(rows):
            if rows[i].get("kind") == "in":
                try:
                    g = int(rows[i].get("frame_no", ""))
                except ValueError:
                    g = -1
                if g >= keep_from:
                    break
            for suffix in (".ppm", ".json"):
                try:
                    (fdir / rows[i]["file"]).with_suffix(suffix).unlink()
                    n += 1
                except (OSError, KeyError):
                    pass
            i += 1
        self._pruned = i
        return n

    def fault_starts(self) -> List[Dict]:
        """模型 transcript 里的 fault-start 行（eyes fault … at=<帧号> 实际在哪一帧开始的）。"""
        try:
            text = (self.dir / self.fc["transcript"]).read_text(errors="replace")
        except (OSError, KeyError):
            return []
        return [{"kind": m.group(1), "at": int(m.group(2)), "frame": int(m.group(3))}
                for m in re.finditer(r"fault-start kind=(\w+) at=(\d+) frame=(-?\d+)", text)]

    def segment_model(self, name: str, hook: Optional[str], keep_frame: bool = False) -> Tuple[int, int, Optional[int], Dict]:
        """采一段，段按模型证据表里的帧号定，不按 AP 截屏的时机：先看模型的帧率，段首放在当前帧号之后约
        HOOK_LEAD_S 秒；故障 hook 带 at=<段内第二帧> 发出（和原来"段首出现以后才发"一样落在第二帧：重放旧帧时面板上
        重复的是段首，仍是模型收到过的帧号），模型到了那一帧自己施加，hook 晚到也落在段内。段至少
        SEGMENT_FRAMES 帧；期间一直截 AP 的屏，段延长到段内至少截到 AP_MIN_SAMPLES 个不同的帧号（最长 SEGMENT_MAX 帧）。
        返回 (段首, 段尾, 留了 AP 截屏的帧号或 None, 段的来历)。"""
        limit = float(self.fc.get("frame_timeout") or FRAME_TIMEOUT)
        self.set_dump(False)                              # 段首之前的帧不用读：先不落盘
        t0, cur0 = time.time(), self.model_frame()
        deadline = t0 + limit
        while True:                                       # 模型的帧号前进一次，估出帧率
            self.sample()
            cur = self.model_frame()
            self.prune(cur)
            if cur > cur0 >= 0:
                break
            if cur0 < 0 and cur >= 0:
                t0, cur0, deadline = time.time(), cur, time.time() + limit
            if time.time() > deadline:
                raise CaptureError("等了 %d 秒，模型证据表里的帧号停在 %d 不动" % (limit, cur))
            time.sleep(0.5)
        rate = (cur - cur0) / max(time.time() - t0, 1e-3)
        lead = max(2, int(math.ceil(rate * HOOK_LEAD_S)))
        lo = cur + lead
        hi = lo + SEGMENT_FRAMES - 1
        at = lo + 1
        reply = self.hook(hook, suffix=" at=%d" % at) if hook else ""
        self.set_dump(True)                               # 段首之前约 HOOK_LEAD_S 秒开始落盘，段首之前的随即删掉
        self.say("段 %s：按模型帧号定，帧号 %d 起（模型约 %.2f 帧/秒，段首在当前帧号 %d 之后 %d 帧）%s"
                 % (name, lo, rate, cur, lead, "，hook 回复 %s" % reply if hook else ""))
        kept: Optional[int] = None
        kept_file: Optional[str] = None
        last, t_last = cur, time.time()
        while True:
            smp = self.sample()
            n = smp.get("seq")
            if keep_frame and kept is None and isinstance(n, int) and lo + 2 <= n < lo + SEGMENT_MAX - 1:
                k = self.sample(keep_as=name)            # 同一帧再截一张留下；刚好换帧了就留新的那一帧
                kept = k["seq"] if k.get("kept") and lo <= (k["seq"] or -1) < lo + SEGMENT_MAX else None
                kept_file = k.get("kept")
            cur = self.model_frame()
            self.prune(lo)                                # 段首之前的帧用不着了
            if cur != last:
                last, t_last = cur, time.time()
            elif time.time() - t_last > limit:
                raise CaptureError("等了 %d 秒，模型证据表里的帧号停在 %d 不动（段 %s，帧号 %d–%d）" % (limit, cur, name, lo, hi))
            if cur >= hi:
                self.sample()                             # 模型到了段尾：再截一张，段尾那一帧也截到
                got = sorted(set(x["seq"] for x in self.samples if isinstance(x.get("seq"), int) and lo <= x["seq"] <= hi))
                if len(got) >= AP_MIN_SAMPLES or hi - lo + 1 >= SEGMENT_MAX:
                    self.set_dump(False)
                    break
                hi = min(lo + SEGMENT_MAX - 1, cur + SEGMENT_FRAMES)       # 截到的还不够：段往后延
            time.sleep(0.2)
        time.sleep(3.0)                                   # 模型写完最后一帧的眼输出
        if kept is not None and kept > hi:                # 留的那张截屏在段尾之后（段后来没延长到那里）：不算
            try:
                (self.art / kept_file).unlink()
                self.kept.remove(kept_file)
            except (OSError, ValueError):
                pass
            kept = None
        got = sorted(set(x["seq"] for x in self.samples if isinstance(x.get("seq"), int) and lo <= x["seq"] <= hi))
        starts = [f for f in self.fault_starts() if f["at"] == at] if hook else []
        info = {"by": "model", "lo": lo, "hi": hi, "model_fps": round(rate, 2), "lead_frames": lead,
                "ap_sampled": got, "ap_every_frame": self.gpu == "none", "fault_at": at if hook else None,
                "fault_started_at": starts[-1]["frame"] if starts else None}
        self.write("段 %s：帧号 %d–%d，截屏采到 %d 个帧号 %s%s\n" % (
            name, lo, hi, len(got), got, "，故障从帧号 %s 开始" % info["fault_started_at"] if hook else ""))
        if hook and starts and not lo <= starts[-1]["frame"] <= hi:
            raise CaptureError("故障（at=%d）在帧号 %d 才开始，不在段 %d–%d 里" % (at, starts[-1]["frame"], lo, hi))
        return lo, hi, kept, info

    # ---- 取回
    def model_rows(self, lo: int, hi: int, name: str, keep_no: Optional[int]) -> List[Dict]:
        """证据表里这一段的行，逐行独立解码；落盘图用完就删（一帧 40 MB），keep_no 那个帧号的留一份 gzip。"""
        fdir = self.dir / self.fc["frame_dir"]
        rows = table_window(read_table(fdir / "frames.csv"), lo, hi)
        cache: Dict[int, Tuple[int, int, bytes]] = {}
        ins = sorted(int(r["frame_no"]) for r in rows if r["kind"] == "in" and r.get("frame_no", "").isdigit())
        if keep_no is not None and keep_no not in ins:    # 那一帧模型没收到（GPU 下合成器可能盖掉了）：留段里它之后的第一帧
            keep_no = next((n for n in ins if n >= keep_no), keep_no)
        self.kept_no = keep_no                            # 实际留了文件的帧号（调用方据此改 source.kept_frame）

        def source(n: int) -> Optional[Tuple[int, int, bytes]]:
            if n not in cache:
                cache.clear()
                hit = [r for r in rows if r["kind"] == "in" and r["frame_no"] == str(n)]
                if not hit:
                    return None
                try:
                    cache[n] = F.read_ppm(fdir / hit[0]["file"])
                except (OSError, F.PpmError):
                    return None
            return cache[n]

        out = []
        group_in: Optional[int] = None
        for r in rows:
            f = decode_row(r, fdir, self.fc, source)
            if r["kind"] == "in":
                group_in = f["seq"]
            if keep_no is not None and group_in == keep_no:
                if r["kind"] == "in" and self.fc.get("link") == "dpu" and name == "chain":
                    try:                                  # 注入用例的底图：正向用例里留下的那一帧输入
                        shutil.copy2(str(fdir / r["file"]), str(self.dir / "inject-base.ppm"))
                    except OSError:
                        pass
                try:
                    kept = self._keep_bytes((fdir / r["file"]).read_bytes(),
                                            "%s-f%06d-%s.ppm" % (name, keep_no, r["kind"]))
                    f["kept"] = kept
                except OSError:
                    pass
            out.append(f)
        for r in rows:                                    # 眼输出要和输入帧比对：全部解完再删
            for suffix in (".ppm", ".json"):
                try:
                    (fdir / r["file"]).with_suffix(suffix).unlink()
                except OSError:
                    pass
        self.write("段 %s：证据表 %d 行（输入 %d，左 %d，右 %d）\n" % (
            name, len(rows), sum(1 for r in rows if r["kind"] == "in"), sum(1 for r in rows if r["kind"] == "eyeL"),
            sum(1 for r in rows if r["kind"] == "eyeR")))
        return out

    # ---- MR（psl displaytest --link mr）
    def mr_state(self) -> Tuple[List[Dict], Dict]:
        """证据表的行，以及这一刻的 MR 上下文：时间线（开发工具的预期）、transcript 事件、模型对每帧每眼的记录。"""
        table = mr_table(read_table(self.dir / self.fc["frame_dir"] / "frames.csv"))
        try:
            text = (self.dir / self.fc["transcript"]).read_text(errors="replace")
        except OSError:
            text = ""
        tl, events, reports = mr_timeline(table, text, self.fc, self.camera)
        return table, {"timeline": tl, "events": events, "reports": reports, "camera": self.camera,
                       "screen": getattr(self, "screen", None)}

    def mr_predict_stall(self, ahead: int = 64) -> Optional[int]:
        """按现在的时钟往后推，哪个帧号会第一次被判成断流（开发工具自己的预期，用来安排等多久）；推不到 → None。"""
        table, ctx = self.mr_state()
        frames = sorted(ctx["timeline"].values(), key=lambda f: f["seq"])
        if not frames:
            return None
        evs = [{"kind": "frame", "seq": f["seq"], "frame_no": f["frame_no"]} for f in frames]
        base, last = frames[-1]["seq"], frames[-1]["frame_no"]
        evs += [{"kind": "frame", "seq": base + k, "frame_no": last + k} for k in range(1, ahead + 1)]
        mr = self.fc["mr"]
        for f in MR.timeline(evs, self.camera, frames[0]["hz"], int(mr.get("stall", 3))):
            if f["seq"] > base and any(e["stalled"] for e in f["eyes"].values()):
                self.stall_display_ns = f["t"]
                return f["frame_no"]
        return None

    def set_pattern(self, name: str) -> None:
        """换测试画面的图案（多图层用例）：之后的截屏和落盘图都按这张图案比。"""
        self.fc = dict(self.fc, mr=dict(self.fc.get("mr") or {}, pattern=name),
                       client=[name if a == (self.fc.get("mr") or {}).get("pattern", "mr") and i and self.fc["client"][i - 1] == "--pattern"
                               else a for i, a in enumerate(self.fc["client"])])

    def outputs(self) -> Dict:
        """图形会话里合成器的输出（swaymsg -t get_outputs）：每个输出现在的模式和它的模式表。问不到 → {"problem": …}。"""
        rc, out = self.sh("SWAYSOCK=/run/user/$(id -u)/sway-ipc.sock swaymsg -t get_outputs -r 2>&1",
                          check=False, timeout=120)
        try:
            data = json.loads(out[out.index("["):])
        except ValueError:
            return {"problem": "swaymsg 没有给出输出列表（退出码 %d）：%s" % (rc, out.strip()[-200:])}
        res = {}
        for o in data:
            cm = o.get("current_mode") or {}
            res[o.get("name")] = {"active": o.get("active"), "non_desktop": o.get("non_desktop"),
                                  "current": [cm.get("width"), cm.get("height"), cm.get("refresh")],
                                  "modes": sorted({(m.get("width"), m.get("height"), m.get("refresh")) for m in o.get("modes") or []})}
        return res

    def output_mode(self, w: int, h: int) -> Tuple[Optional[str], Dict]:
        """承载链路帧的那个输出（现在的模式是 w×h）：(名字, 它的状态)；没有 → (None, 全部输出)。"""
        outs = self.outputs()
        for name, o in outs.items():
            if isinstance(o, dict) and list(o.get("current", [None])[:2]) == [w, h]:
                return name, o
        return None, outs

    def set_output_mode(self, name: str, w: int, h: int, hz: int, custom: bool) -> Dict:
        rc, out = self.sh("SWAYSOCK=/run/user/$(id -u)/sway-ipc.sock swaymsg -- output %s mode %s%dx%d@%dHz 2>&1"
                          % (shlex.quote(name), "--custom " if custom else "", w, h, hz), check=False, timeout=300)
        return {"request": "%s%dx%d@%dHz" % ("--custom " if custom else "", w, h, hz), "rc": rc, "reply": out.strip()[-300:],
                "after": self.outputs().get(name)}

    def mr_events(self, name: str) -> List[Dict]:
        return [e for e in self.mr_state()[1]["events"] if e["name"] == name]

    def mr_frames(self, n: int, what: str) -> None:
        """等 AP 输出上再出现 n 个新的帧号。"""
        for _ in range(n):
            self.wait_new()
        self.write("%s：AP 输出到了帧号 %d\n" % (what, self.last_seq))

    def mr_settle(self, frame_no: int, after_seq: int = -1, timeout: float = SETTLE_TIMEOUT) -> None:
        """等段末帧及其两只眼都落盘。超时后照已有的行解码，缺眼由判定器报告。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows = mr_table(read_table(self.dir / self.fc["frame_dir"] / "frames.csv"))
            inputs = {r["seq"] for r in rows if r["kind"] in ("in", "test") and r["status"] == "ok"
                      and r["frame_no"] == str(frame_no) and int(r["seq"]) > after_seq}
            for q in inputs:
                kinds = {r["kind"] for r in rows if r["seq"] == q and r["status"] == "ok"}
                if {"eyeL", "eyeR"} <= kinds:
                    return
            time.sleep(1.0)
        self.say("等待帧号 %d 的输入和双眼落盘超时" % frame_no)

    def mr_decode(self, seqs: Sequence[int], cache: Dict[int, List[Dict]], keep: Optional[Tuple[str, int]] = None,
                  raw_dir: Optional[Path] = None) -> None:
        """把这些采集序号的行（输入帧和它的两只眼输出）解出来放进 cache；落盘图用完就删。keep = (段名, 采集序号)：
        那一帧留 gzip 副本；raw_dir：输入帧另存一份原图（给不接合成器的变体重放用）。"""
        todo = [q for q in seqs if q not in cache]
        if not todo:
            return
        fdir = self.dir / self.fc["frame_dir"]
        table, ctx = self.mr_state()
        by_seq: Dict[int, List[Dict]] = {}
        for r in table:
            if r.get("status") == "ok" and int(r["seq"]) in todo:
                by_seq.setdefault(int(r["seq"]), []).append(r)
        for q in todo:
            out = []
            for r in by_seq.get(q, []):
                f = decode_row(r, fdir, self.fc, None, ctx)
                if keep and keep[1] == q:
                    try:
                        f["kept"] = self._keep_bytes((fdir / r["file"]).read_bytes(),
                                                     "%s-f%06d-%s.ppm" % (keep[0], int(f["seq"] or 0), r["kind"]))
                    except OSError:
                        pass
                if raw_dir is not None and r["kind"] == "in":
                    raw_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(fdir / r["file"]), str(raw_dir / ("in-%06d.ppm" % q)))
                out.append(f)
            cache[q] = out
            for r in by_seq.get(q, []):
                for suffix in (".ppm", ".json"):
                    try:
                        (fdir / r["file"]).with_suffix(suffix).unlink()
                    except OSError:
                        pass

    def mr_prune(self, upto_seq: int, cache: Dict[int, List[Dict]]) -> None:
        """删掉采集序号不超过 upto_seq、又没有被解过的帧的落盘图（一帧 120 MB，两段之间的帧不留）。眼输出的文件名里是
        眼输出自己的计数，所以按证据表里的行找文件，不按文件名里的数字。"""
        fdir = self.dir / self.fc["frame_dir"]
        for r in mr_table(read_table(fdir / "frames.csv")):
            try:
                q = int(r["seq"])
            except (KeyError, ValueError):
                continue
            if q <= upto_seq and q not in cache and r.get("file") and r["file"] != "-":
                try:
                    (fdir / r["file"]).unlink()
                except OSError:
                    pass

    def wait_rows(self, frame_no: int, timeout: float = 60.0) -> None:
        """等证据表里出现这个帧号的输入帧，再留几秒给它的眼输出。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            rows = read_table(self.dir / self.fc["frame_dir"] / "frames.csv")
            if any(r.get("kind") in ("in", "test") and r.get("frame_no") == str(frame_no) for r in rows):
                time.sleep(3.0)
                return
            time.sleep(1.0)
        raise CaptureError("等了 %d 秒，证据表里没有帧号 %d 的输入帧" % (timeout, frame_no))

    def reference_decode(self, cap: Dict) -> Dict:
        """用 Stage B 的宿主侧参考解码器（另一份独立实现）把正向用例留下的那一帧输入再解一遍：它的左右眼输出
        与模型的眼输出逐像素比较（模型写在顶部的标记行除外），并同样对参考图算误差。"""
        rd = (self.fc.get("dfs") or {}).get("reference_decoder") or {}
        binary, params = C.WORK / rd.get("binary", "?"), C.WORK / rd.get("params", "?")
        base = self.dir / "inject-base.ppm"
        n = (cap.get("source") or {}).get("kept_frame")
        if not (binary.is_file() and params.is_file()):
            return {"ran": False, "why": "没有参考解码器或它的参数文件（%s，%s）" % (rd.get("binary"), rd.get("params"))}
        if n is None or not base.is_file():
            return {"ran": False, "why": "正向用例没有留下输入帧"}
        native = self.emu.instance_runner(INSTANCE) == "native"
        # 原生运行方式没有 Docker：解码器（只依赖 glibc 的 aarch64 Linux 程序）放进共享目录，在设备虚拟机里跑。
        # 它仍然是模型之外的另一份实现：设备虚拟机里只用了它的 CPU 和 libc，不经过模型
        work = (self.dir / "share" / "refdec") if native else (self.dir / "refdec")
        shutil.rmtree(str(work), ignore_errors=True)
        work.mkdir(parents=True)
        shutil.copy2(str(base), str(work / "in.ppm"))
        if native:
            for src in (binary, params):
                shutil.copy2(str(src), str(work / src.name))
            os.chmod(str(work), 0o777)
            g = "/mnt/host/refdec"
            # 共享目录是 9p，客体里不能 chmod（Operation not permitted）：先拷到客体的 /tmp 再加执行位
            exe = "/tmp/psl-refdec-" + binary.name
            rc, text = self.sh("cp %s/%s %s && chmod 755 %s && %s --params %s/%s --in %s/in.ppm --left %s/L.ppm "
                               "--right %s/R.ppm --meta-json %s/meta.json; r=$?; rm -f %s; exit $r"
                               % (g, binary.name, exe, exe, exe, g, params.name, g, g, g, g, exe),
                               timeout=600, check=False)
            where = "设备虚拟机里（原生运行方式，经共享目录）"
            exit_code = rc
            self.write("\n$ 参考解码器 %s（%s）\n%s[退出码 %d]\n" % (rd.get("binary"), where,
                                                               "".join(ln + "\n" for ln in (text or "").splitlines()[-20:]), rc))
        else:
            cp = C.docker("run", "--rm", "--network", "none", "--entrypoint", "/b/" + binary.name,
                          "-v", "%s:/b:ro" % binary.parent, "-v", "%s:/p:ro" % params.parent, "-v", "%s:/w" % work,
                          self.be["qemu_image"], "--params", "/p/" + params.name, "--in", "/w/in.ppm", "--left", "/w/L.ppm",
                          "--right", "/w/R.ppm", "--meta-json", "/w/meta.json", check=False, capture=True, timeout=600)
            where = "模型镜像 %s 的容器里" % self.be["qemu_image"]
            exit_code = cp.returncode
            self.write("\n$ 参考解码器 %s\n%s%s[退出码 %d]\n" % (rd.get("binary"), cp.stdout or "", cp.stderr or "", cp.returncode))
        out: Dict = {"ran": True, "exit": exit_code, "frame": n, "binary": rd.get("binary"), "where": where,
                     "binary_sha256": C.sha256_file(binary), "params": rd.get("params"),
                     "params_sha256": C.sha256_file(params), "eyes": {}}
        try:
            out["meta"] = json.loads((work / "meta.json").read_text())
        except (OSError, ValueError):
            out["meta"] = None
        skip = int((self.fc.get("dfs") or {}).get("exclude_top_rows", 16))
        w0, h0, src = F.read_ppm(base)
        metas = link_metas(src, w0, h0, self.fc)
        for eye, name, kind in (("L", "L.ppm", "eyeL"), ("R", "R.ppm", "eyeR")):
            e: Dict = {}
            try:
                w, h, px = F.read_ppm(work / name)
            except (OSError, F.PpmError) as ex:
                out["eyes"][eye] = {"problem": "参考解码器没有给出这只眼：%s" % _no_paths(ex, name)}
                continue
            e["size"] = [w, h]
            e["digest"] = F.payload_sha256(px)
            e["content"] = D.panel_eye(px, w, h)
            m = metas.get(eye) or {}
            if m.get("valid"):
                zx = D.axis_zones(m["zones"]["x"]["out"], m["zones"]["x"]["in"])
                zy = D.axis_zones(m["zones"]["y"]["out"], m["zones"]["y"]["in"])
                i = 0 if eye == "L" else 1
                ref = D.Reference(i, w, h, (self.fc.get("dfs") or {}).get("view_rot", "right"), self.fc.get("pattern", "dfsgrid"))
                ex = [r for r in D.exclusions(zx, zy, i, self.fc)][1:]      # 参考解码器的输出顶部没有模型的标记行（模型的
                # 标记带在左下角时那一小块照样不比：那里参考解码器出的是画面，范围很小）
                e["err"] = D.analyse(px, w, h, ref, zx, zy, ex)
            kept = self.art / ("chain-f%06d-%s.ppm.gz" % (n, kind))
            try:
                with gzip.open(str(kept), "rb") as g:
                    mw, mh, mpx = parse_ppm(g.read())
                e["model_size"] = [mw, mh]
                # 模型自己画的东西不比：顶部的标记行；标记带在左下角时（mark.panel_origin = bl）再去掉那一块
                mk = self.fc.get("mark") or {}
                bl = mk.get("panel_origin", mk.get("origin", "tl")) == "bl"
                pc = int(mk.get("cell", 8))
                x_from = lambda r: min(64 * pc, w) if (bl and r >= h - pc) else 0        # noqa: E731
                differ = [r for r in range(skip, h)
                          if px[(r * w + x_from(r)) * 3:(r + 1) * w * 3] != mpx[(r * w + x_from(r)) * 3:(r + 1) * w * 3]] \
                    if (mw, mh) == (w, h) else []
                e["equals_model_below_row_%d" % skip] = bool((mw, mh) == (w, h) and not differ)
                if bl:
                    e["model_band_excluded"] = [0, min(64 * pc, w), h - pc, h]
                if differ:
                    y = differ[0]
                    x = next(c for c in range(x_from(y), w) if px[(y * w + c) * 3:(y * w + c) * 3 + 3] != mpx[(y * w + c) * 3:(y * w + c) * 3 + 3])
                    e["first_difference"] = {"x": x, "y": y, "reference": list(px[(y * w + x) * 3:(y * w + x) * 3 + 3]),
                                             "model": list(mpx[(y * w + x) * 3:(y * w + x) * 3 + 3])}
            except (OSError, F.PpmError) as ex2:
                e["model_problem"] = "模型留下的这只眼读不了：%s" % _no_paths(ex2, kept.name)
            out["eyes"][eye] = e
        shutil.rmtree(str(work), ignore_errors=True)
        return out

    def inject(self, case: str, kind: str, frame_no: int) -> Tuple[int, str]:
        """从模型输入处注入一帧：拿正向用例留下的输入帧，把两只眼的元数据换成有问题的（psl/dfs.py mutate_meta），
        帧号标记带重画成 frame_no，经 hook 交给模型。返回 (帧号, hook 的回复)。"""
        base = self.dir / "inject-base.ppm"
        try:
            w, h, px = F.read_ppm(base)
        except (OSError, F.PpmError) as e:
            raise CaptureError("没有可注入的底图（正向用例没有留下输入帧）：%s" % e)
        buf = bytearray(px)
        metas = link_metas(px, w, h, self.fc)
        dfs = self.fc.get("dfs") or {}
        row = 0 if dfs.get("meta_row", "top") == "top" else h - 1
        for eye, x0 in zip("LR", dfs.get("eye_x") or [0, w // 2]):
            if not metas[eye].get("valid"):
                raise CaptureError("底图的%s眼元数据本来就无效，不能用来注入" % {"L": "左", "R": "右"}[eye])
            D.write_carrier(buf, w, int(x0), row, D.mutate_meta(metas[eye]["values"], kind))
        mark = self.fc.get("mark") or {}
        F.draw_band(buf, w, h, frame_no, "in", int(mark.get("cell", 8)), mark.get("origin", "tl"))
        name = "inject-%s.ppm" % case
        with open(str(self.dir / name), "wb") as fh:
            fh.write(b"P6\n%d %d\n255\n" % (w, h))
            fh.write(bytes(buf))
        self.set_dump(True)                               # 注入的这一帧要落盘（hook 里同步处理完）
        try:
            reply = self.hook("replay_frame", path=self.emu.qemu_path(INSTANCE, "%s/%s" % (self.emu.CT_STATE, name)))
        finally:
            self.set_dump(False)
        self.say("注入 %s（元数据改法 %s）：帧号 %d，hook 回复 %s" % (case, kind, frame_no, reply))
        (self.dir / name).unlink()
        return frame_no, reply

    def _keep_bytes(self, data: bytes, name: str) -> str:
        self.art.mkdir(parents=True, exist_ok=True)
        dest = self.art / (name + ".gz")
        with gzip.GzipFile(str(dest), "wb", compresslevel=1, mtime=0) as g:
            g.write(data)
        self.kept.append(dest.name)
        return dest.name

    def finish(self) -> Tuple[List[Dict], Dict[int, int], Optional[Dict], Dict[int, Optional[int]]]:
        """停测试画面客户端，取 transcript 和运行时日志，留下文字证据。返回 (RPC 事件, 帧的次序, 标记带参数, 辅助帧号)。"""
        self.sh("systemctl --user stop psl-displaytest.service", check=False, timeout=180)
        unit = self.fc.get("runtime_unit", "monado.service")
        _, log = self.sh("journalctl --user -u %s --no-pager -o cat | grep -E 'frame mark|rror|[Ll]ease|direct mode|DFS' | tail -n 2000; "
                         "echo; grep -h PSL_XR_PATH_RESOLVED /run/user/$(id -u)/psl-compositor/monado.env" % unit, check=False)
        on, aux = parse_runtime_log(log, self.fc)
        rx = (self.fc.get("dfs") or {}).get("runtime_meta_regex")
        m = re.search(rx, log) if rx else None
        if m:
            raw = bytes.fromhex(m.group("words"))
            self.runtime_meta = [raw[i] | (raw[i + 1] << 8) for i in range(0, len(raw), 2)]
        m = re.search(r"^PSL_XR_PATH_RESOLVED=(\w+)", log, re.M)
        self.xr_path = m.group(1) if m else None
        if self.xr_path != self.fc.get("path", "window"):       # 报告里写的上屏方式必须是实际走的那一种
            raise CaptureError("运行时实际的上屏方式是 %s，不是这个后端声明的 %s" % (self.xr_path, self.fc.get("path")))
        try:
            text = (self.dir / self.fc["transcript"]).read_text(errors="replace")
        except OSError:
            text = ""
        rpc, order = parse_transcript(text, self.fc)
        self.art.mkdir(parents=True, exist_ok=True)
        tag = self.backend
        keep_rx = re.compile(self.fc.get("transcript_keep_regex") or "$^")     # 只留显示相关的行
        (self.art / ("%s-transcript-display.txt" % tag)).write_text(
            "".join(ln + "\n" for ln in text.splitlines() if keep_rx.search(ln)))
        (self.art / ("%s-runtime-frame-mark.log" % tag)).write_text(log)
        try:
            shutil.copy2(str(self.dir / self.fc["frame_dir"] / "frames.csv"), str(self.art / ("%s-frames.csv" % tag)))
        except OSError:
            pass
        if self.fc.get("tap", True):
            try:
                self.say("模型（结束时）：%s；%s" % (self.hook("status"), self.hook("eyes_status")))
            except CaptureError as e:
                self.say("结束时读不到模型状态：%s" % e)
        return rpc, order, on, aux

    def close(self) -> None:
        if not self.started:
            return
        if self.keep:
            self.say("保留现场（--keep）：psl shell -t emu:%s；用完后 psl emu reset --name %s --force" % (INSTANCE, INSTANCE))
            return
        self.psl("emu", "stop", "--name", INSTANCE, timeout=600, check=False)
        self.psl("emu", "reset", "--name", INSTANCE, "--force", timeout=600, check=False)
        self.started = False


# ---------------------------------------------------------------- 适配器
class EmuAdapter:
    """displaytest.LiveAdapter 的实现。一次 `psl displaytest` 用一个实例：prepare(用例) 之后，capture() 第一次被叫到时
    把需要的会话跑完（主会话一次，model-disconnected 另一次），以后直接给结果。"""

    def __init__(self, path: str = "window", log: Optional[Path] = None, art: Optional[Path] = None, keep: bool = False,
                 hypotheses: bool = True, link: str = "bypass", gaze: Optional[str] = None, gpu: str = "none"):
        if (link, path) not in BACKENDS:
            raise C.PslError("未知的链路模式 / 上屏方式：%r / %r" % (link, path))
        if gpu not in GPU_SUFFIX:
            raise C.PslError("未知的 --gpu：%r（可选 %s）" % (gpu, "、".join(GPU_SUFFIX)))
        if gaze is not None and (link != "dpu" or parse_gaze(gaze) is None):
            raise C.PslError("注视点要写成 <gx>,<gy>（各在 -1..1），而且只在 --link dpu 下有意义：%r" % gaze)
        self.path, self.keep, self.gaze = path, keep, gaze
        self.backend = BACKENDS[(link, path)] + GPU_SUFFIX[gpu]
        self.gpu = gpu
        if gpu != "none":
            from psl import emu
            if self.backend not in emu.list_backends():
                raise C.PslError("--gpu %s 要后端 %s，这份检出里没有（不回退到 %s）" % (gpu, self.backend, BACKENDS[(link, path)]))
            gcfg = frames_config(emu.load_backend(self.backend)).get("gpu") or {}
            if gcfg.get("name") != gpu:
                raise C.PslError("后端 %s 的 selftest.frames.gpu.name 不是 %s" % (self.backend, gpu))
        self.link = "mr" if link == "mr-dpu" else link        # DPU 的 MR 帧：流程和 MR 相同，只是后端不同
        self.hypotheses = hypotheses and link == "bypass"      # 两种分眼假设只在 bypass 下有意义
        self.log = log or (C.LOGS / time.strftime("displaytest-%Y%m%d-%H%M%S.log"))
        self.art = art or (C.OUT / "tmp" / "displaytest-art")
        self.cases: List[str] = []
        self.captures: Dict[str, Dict] = {}
        self.errors: Dict[str, str] = {}
        self.extra: Dict = {"path": path, "link": link, "backend": self.backend, "gpu": gpu, "milestone": None, "hypotheses": [], "kept": [],
                            "guest_packages": {}, "notes": [], "timing": {}}
        if gpu != "none":                                      # 证据记录里“与原厂的差别”换掉 2D 显卡、软件渲染那两条
            self.extra["gpu_differences"] = list(gcfg.get("differences_from_vendor") or [])
        self._ran: set = set()

    def _note_runner(self, s) -> None:
        """原生运行方式：在记录的注释里写明 QEMU 是哪个二进制（记录里的 model_image_id 这时是二进制的 sha256，不是镜像号）。"""
        if not getattr(s, "native", False) or self.extra.get("model_identity"):
            return
        mi = s.emu.model_identity(INSTANCE)
        real = getattr(s, "model_qemu", None)
        if real:                                  # --gpu：包装脚本后面真正跑的二进制（model_image_id 记的是它）
            mi = dict(mi, qemu_binary=real["binary"], qemu_binary_sha256=real["sha256"],
                      qemu_wrapper=real["wrapper"], qemu_wrapper_sha256=real["wrapper_sha256"])
        self.extra["model_identity"] = mi
        self.extra["notes"].append(
            "虚拟设备用 psl emu 的原生运行方式：QEMU 是 %s（sha256 %s，%s，-accel %s，-M %s），不是 Docker 容器；"
            "model_image_id 记的是这个二进制的 sha256" % (
                mi.get("qemu_binary"), mi.get("qemu_binary_sha256"), mi.get("qemu_version"), mi.get("accel"), mi.get("machine")))

    # ---- 前提
    def prereqs(self) -> List[str]:
        from psl import emu
        missing: List[str] = []
        if self.backend not in emu.list_backends():
            return ["这份检出里没有后端 %s（local）" % self.backend]
        be = emu.load_backend(self.backend)
        fc = frames_config(be)
        names = [self.backend] + ([fc["notap_backend"]] if fc.get("notap_backend") else [])
        for n in names:
            if n not in emu.list_backends():
                missing.append("没有后端 %s" % n)
                continue
            b = emu.load_backend(n)
            for key in ("kernel", "kernel_modules"):
                v = b.get(key)
                if v and not (Path(v) if os.path.isabs(v) else C.WORK / v).exists():
                    missing.append("%s 的 %s 不存在：%s" % (n, key, v))
            img = b.get("qemu_image")
            if img and emu.default_runner() == "native":        # 原生运行方式：要的是阶段 B 的 macOS 版 QEMU，不是镜像
                problem = emu.check_model_qemu(emu.native_qemu_binary(b))
                if problem:
                    missing.append("%s：%s" % (n, problem))
                img = None
            if img:
                img = (os.environ.get(emu.IMAGE_PIN_ENV) or "").strip() or img
            if img and not _image_present(img):
                missing.append("没有 QEMU 镜像 %s（由提供这个后端的一方构建）" % img)
            missing += host_check_problems(n, frames_config(b))
        if not (C.WORK / fc.get("display_tool", "?")).is_file():
            missing.append("没有开屏用的程序 %s（阶段 B 构建）" % fc.get("display_tool"))
        gm = fc.get("guest_modules")
        if gm and not (Path(gm["dir"]) if os.path.isabs(gm["dir"]) else C.WORK / gm["dir"]).is_dir():
            missing.append("没有内核变体的模块树：%s" % gm["dir"])
        for key in ("test_package", "runtime_package_glob"):
            ref = fc.get(key) or ""
            ok = bool(glob.glob(str(C.WORK / ref))) if any(ch in ref for ch in "*?[") else (C.WORK / ref).is_file()
            if not ok:
                missing.append("没有 %s：%s" % (key, ref))
        return missing

    def prepare(self, cases: Sequence[str]) -> None:
        self.cases = list(cases)

    # ---- 采集
    def capture(self, case: str, fault: Optional[str]) -> Dict:
        if self.link == "mr":
            group = "replay:" + case if case in MR_REPLAY else "main"
            if "main" not in self._ran:           # 不接合成器的变体重放的那一帧取自正向运行，所以正向运行总是先跑
                self._ran.add("main")
                self._run_mr_main()
            if group not in self._ran:
                self._ran.add(group)
                self._run_mr_replay(case)
            if case in self.captures:
                return self.captures[case]
            raise CaptureError(self.errors.get(case) or self.errors.get(group) or self.errors.get("main")
                               or "这个用例没有采集结果")
        group = "notap" if (case == NOTAP_CASE and self.link == "bypass") else "main"
        if group not in self._ran:
            self._ran.add(group)
            (self._run_notap if group == "notap" else self._run_main)()
        if case in self.captures:
            return self.captures[case]
        raise CaptureError(self.errors.get(case) or self.errors.get(group) or "这个用例没有采集结果")

    def _session(self, backend: str) -> Session:
        self.log.parent.mkdir(parents=True, exist_ok=True)
        return Session(backend, self.log, self.art, self.keep, gpu=self.gpu)

    def _apply_gaze(self, s) -> None:
        """固定的注视点（DPU 模式的变体）：让编码器的分区不居中，这时帧内元数据里的分区和模型的开机预设不同。"""
        if not self.gaze:
            return
        fc = dict(s.fc)
        fc["runtime_env"] = dict(fc.get("runtime_env") or {}, **{GAZE_ENV: self.gaze})
        fc["dfs"] = dict(fc.get("dfs") or {}, gaze=self.gaze)
        s.fc = fc

    def _run_main(self) -> None:
        t0 = time.time()
        s = self._session(self.backend)
        self._apply_gaze(s)
        want = [c for c in self.cases if c in SEGMENTS] or ["chain"]
        inject = [c for c in self.cases if c in INJECTIONS] if self.link == "dpu" else []
        if inject and "chain" not in want:        # 注入的底图取自正向用例那一段
            want.insert(0, "chain")
        injected: List[Tuple[str, str, int, str, List[Dict]]] = []
        done: List[Tuple[str, Optional[str], str, int, int, Optional[int], List[Dict]]] = []
        seginfo: Dict[str, Dict] = {}
        client = False
        try:
            try:
                s.start()
                if "split_lr" in (s.fc.get("hooks") or {}):
                    s.hook("split_lr")
                s.start_client()
                client = True
                for case in want:
                    seg, hook = SEGMENTS[case]
                    lo, hi, kept, seginfo[case] = s.segment_model(seg, hook, keep_frame=(case == "chain"))
                    if hook:
                        s.hook("fault_none")
                    keep_no = (kept if kept is not None else lo + 2) if case == "chain" else lo + 1
                    rows = s.model_rows(lo, hi, seg, keep_no)
                    if kept is not None:                  # 留的那一帧模型没收到时 model_rows 改留了后一帧：按实际的记
                        kept = getattr(s, "kept_no", kept)
                    done.append((case, hook, "lr", lo, hi, kept, rows))
                for i, case in enumerate(inject):
                    no, reply = s.inject(case, INJECTIONS[case], INJECT_BASE + i)
                    s.wait_rows(no)
                    injected.append((case, INJECTIONS[case], no, reply, s.model_rows(no, no, case, no if i == 0 else None)))
                if self.hypotheses and "chain" in want:
                    s.hook("split_same")
                    lo, hi, kept, seginfo["same"] = s.segment_model("same", None, keep_frame=True)
                    s.hook("split_lr")
                    rows = s.model_rows(lo, hi, "same", kept)
                    if kept is not None:
                        kept = getattr(s, "kept_no", kept)
                    done.append(("same", None, "same", lo, hi, kept, rows))
            except C.PslError as e:
                self.errors["main"] = "采集没有做成：%s" % e
                s.say(self.errors["main"])
            if client:                                    # 中途出错时，已经采完的段照样判
                rpc, order, on, aux = s.finish()
                if on is None:
                    self.extra["notes"].append("运行时日志里没有标记带打开的那一行：装进客体的运行时可能不带标记带补丁")
                for case, hook, split, lo, hi, kept, rows in done:
                    cap = assemble(s.fc, split, lo, hi, s.samples, aux, rows, rpc, order, s.backend,
                                   fault=SEGMENTS.get(case, (None, None))[1],
                                   hook=(s.fc.get("hooks") or {}).get(hook) if hook else None,
                                   segment=seginfo.get(case))
                    cap["source"]["kept_frame"] = kept
                    miss = sorted(set(str(f.get("reported_seq_missing")) for f in cap["left"] + cap["right"]
                                      if f.get("reported_seq_missing")))
                    note = ("模型的证据表没有给眼输出记帧号（frame_no_src=none，note=%s；落盘文件名是 fnone）：面板输出的帧号"
                            "只有像素里的标记带一路，没有模型自报的值可对照" % "/".join(miss))
                    if miss and note not in self.extra["notes"]:
                        self.extra["notes"].append(note)
                    if s.fc.get("link") == "dpu":
                        cap["source"]["rpc_all"] = [e for e in cap["source"]["rpc_all"] if not e["name"].startswith("dfs_")]
                    if case == "same":
                        self.extra["same_capture"] = cap
                    else:
                        self.captures[case] = cap
                chain = next((d for d in done if d[0] == "chain"), None)
                for case, kind, no, reply, rows in injected:      # 正向用例那一段 + 注入的一帧
                    cap = assemble(s.fc, "lr", chain[3], chain[4], s.samples, aux, list(chain[6]) + rows, rpc, order,
                                   s.backend, fault="inject:" + kind,
                                   hook="%s → %s" % ((s.fc.get("hooks") or {}).get("replay_frame", "").format(path="<文件>"), reply),
                                   segment=seginfo.get("chain"))
                    cap["source"].update({"kept_frame": None, "injected_frame": no,
                                          "injection": "正向用例留下的输入帧，两只眼的元数据按 %s 改过，帧号标记带重画" % kind})
                    self.captures[case] = cap
                for cap in list(self.captures.values()) + [self.extra.get("same_capture")]:
                    if cap and s.runtime_meta is not None:
                        cap["source"]["runtime_meta_values"] = s.runtime_meta
                if self.link == "dpu" and "chain" in self.captures:
                    try:
                        self.extra["reference_decoder"] = s.reference_decode(self.captures["chain"])
                    except C.PslError as e:
                        self.extra["reference_decoder"] = {"ran": False, "why": str(e).replace(str(Path.home()), "~")}
                self.extra["rpc"] = [e for e in rpc if not e["name"].startswith("dfs_")]
                self.extra["mark"] = on
                self.extra["xr_path_resolved"] = s.xr_path
        except C.PslError as e:
            self.errors.setdefault("main", "采集没有做成：%s" % e)
        finally:
            self.extra["guest_packages"] = s.guest_packages
            if getattr(s, "gpu_check", None) is not None:
                self.extra["gpu_check"] = s.gpu_check
            self.extra["model_image_id"] = s.model_image_id
            self.extra["model_image_pin"] = getattr(s, "model_image_pin", None)
            self.extra["kernel_image_sha256"] = getattr(s, "kernel_sha256", None)
            self._note_runner(s)
            self.extra.setdefault("guest_files", {}).update(s.guest_files)
            self.extra["kept"] += s.kept
            self.extra["timing"]["main_seconds"] = round(time.time() - t0, 1)
            s.close()

    # ---- MR（--link mr）
    def _mr_throughput(self, s, name: str, lo: int, hi: int, i0: int, i1: int) -> None:
        """这一段里 AP 输出上相邻两个帧号第一次出现的间隔（宿主的实际耗时，和模拟时间无关）。"""
        first: Dict[int, int] = {}
        for smp in s.samples[i0:i1]:
            n = smp.get("seq")
            if isinstance(n, int) and lo - 1 <= n <= hi and n not in first:
                first[n] = smp["t_ns"]
        gaps = sorted((first[n] - first[n - 1]) / 1e9 for n in first if n - 1 in first)
        if gaps:
            self.extra.setdefault("throughput", []).append(
                {"segment": name, "frames": [lo, hi], "mode": "%s %dx%d，%s 路径" % (s.fc.get("link"), s.fc["size"][0],
                                                                                 s.fc["size"][1], s.fc.get("path")),
                 "seconds_per_frame": {"median": round(gaps[len(gaps) // 2], 1), "min": round(gaps[0], 1),
                                       "max": round(gaps[-1], 1), "intervals": len(gaps)},
                 "host_loadavg_1min": round(os.getloadavg()[0], 1)})

    def _run_mr_main(self) -> None:
        """MR 的正向运行，一次启动：chain → 相机断流和恢复 → 72→90 Hz → 模型显示服务复位 → 合成器重启。每种扰动前后
        各取一段稳态（need 个连续的帧号）。相机断流由相机目录里去掉的那次曝光触发；模型报了相机异常以后，这里顶替
        AP 驱动做恢复（清异常、重新开屏）。"""
        t0 = time.time()
        s = self._session(self.backend)
        mrc = s.fc.get("mr") or {}
        need = int(mrc.get("min_frames", 4))
        fdir = s.dir / s.fc["frame_dir"]
        cache: Dict[int, List[Dict]] = {}
        win: Dict[str, Dict] = {}
        marks: Dict[str, Dict] = {}
        client = False

        def seq_max() -> int:
            return max([int(r["seq"]) for r in read_table(fdir / "frames.csv")] or [-1])

        def seqs_for(lo: int, hi: int, after: int) -> List[int]:
            return [int(r["seq"]) for r in read_table(fdir / "frames.csv")
                    if r.get("kind") == "in" and r.get("status") == "ok" and r.get("frame_no_src") == "pixel"
                    and lo <= int(r["frame_no"]) <= hi and int(r["seq"]) > after]

        def decode(name: str, lo: int, hi: int, after: int, i0: int, keep: bool = False) -> None:
            s.mr_settle(hi, after)
            q = seqs_for(lo, hi, after)
            s.mr_decode(q, cache, keep=(name, q[min(1, len(q) - 1)]) if (keep and q) else None)
            if q:
                s.mr_prune(max(q), cache)
            win[name] = {"lo": lo, "hi": hi, "seqs": q, "i0": i0, "i1": len(s.samples)}
            self._mr_throughput(s, name, lo, hi, i0, len(s.samples))
            s.say("段 %s：帧号 %d–%d（模型的采集序号 %s）" % (name, lo, hi, q))

        def take(name: str, n: int, keep: bool = False, skip: int = 0) -> None:
            """从 AP 输出上下一个新的帧号起取 n 帧。skip：先让过几帧（刚发过 hook 时让过一帧：正在屏上的下一帧，模型可能
            在 hook 之前就处理过了）。模型处理一帧不晚于它出现在 AP 输出上，所以这一段在证据表里的行，采集序号不小于
            开始时表里的最后一行。"""
            for _ in range(skip):
                s.wait_new()
            after, i0 = seq_max() - 1, len(s.samples)
            lo = s.wait_new()["seq"]
            while s.last_seq < lo + n - 1:
                s.wait_new()
            decode(name, lo, lo + n - 1, after, i0, keep)

        def wait_for(cond, frames: int, what: str) -> bool:
            deadline = time.time() + float(s.fc.get("frame_timeout") or FRAME_TIMEOUT) * max(frames, 1)
            while time.time() < deadline:
                s.sample()
                if cond():
                    return True
                time.sleep(1.0)
            s.say("没有等到：%s" % what)
            return False

        try:
            try:
                s.start()
                s.start_client()
                client = True
                want = set(self.cases) & set(MR_LIVE) or {"chain"}
                f0 = s.last_seq
                stall_at = s.mr_predict_stall()
                marks["stall_predicted"] = {"frame": stall_at, "first_content": f0}
                s.say("第一帧带内容的画面是帧号 %d；按相机目录，帧号 %s 起相机断流" % (f0, stall_at))
                if stall_at is None or stall_at - f0 - 1 >= need:
                    take("chain", need, keep=True)                # 断流之前放得下：正向用例取最前面的一段
                if "camera-stall" in want or "chain" not in win:
                    if stall_at is None:
                        raise CaptureError("按相机目录推不出哪一帧断流")
                    n_ab, n_rec = len(s.mr_events("mr_abnormal")), len(s.mr_events("mr_recovered"))
                    i0 = len(s.samples)
                    status_before = s.hook("mr_status")
                    if not wait_for(lambda: len(s.mr_events("mr_abnormal")) > n_ab, stall_at - s.last_seq + 3,
                                    "模型上报相机异常（预期在帧号 %d）" % stall_at):
                        raise CaptureError("帧号过了 %d，模型没有上报相机异常" % stall_at)
                    marks["stall"] = {"abnormal_seen_at_ap_frame": s.last_seq, "display_before": s.hook("vst_status")}
                    s.hook("vst_recover")                         # 顶替 AP 驱动：清异常，再开屏
                    _, out = s.sh("sudo /tmp/%s %s" % (Path(s.fc["display_tool"]).name,
                                                       " ".join(shlex.quote(a) for a in s.fc["display_on"])), check=False)
                    marks["stall"].update(display_reopen=(out.strip().splitlines() or [""])[-1],
                                          display_after=s.hook("vst_status"), seq_at_recover=seq_max(),
                                          mr_status=s.hook("mr_status"), mr_status_before=status_before,
                                          predicted_display_ns=getattr(s, "stall_display_ns", None))
                    s.say("相机异常：%s → 清异常并重新开屏 → %s" % (marks["stall"]["display_before"],
                                                         marks["stall"]["display_after"]))
                    pre_lo = max(f0 + 1, stall_at - need)
                    decode("stall-pre", pre_lo, stall_at - 1, -1, 0)
                    rec = wait_for(lambda: len(s.mr_events("mr_recovered")) >= n_rec + 2, 8, "相机恢复（两只眼各一条 recovered）")
                    marks["stall"]["recovered_seen"] = rec
                    marks["stall"]["mr_status_after"] = s.hook("mr_status")
                    marks["stall"]["display_final"] = s.hook("vst_status")
                    # 断流期间到恢复那一帧为止，模型处理过的输入帧：先解出来（下一段解完会清掉没解过的落盘图）
                    if rec:
                        recovered_q = s.mr_events("mr_recovered")[-1]["table_seq"]
                        s.mr_settle(s.mr_state()[1]["timeline"][recovered_q]["frame_no"], recovered_q - 1)
                    table = read_table(fdir / "frames.csv")
                    pre_max = max(win["stall-pre"]["seqs"] or [-1])
                    dur = [int(r["seq"]) for r in table if r.get("kind") == "in" and r.get("status") == "ok"
                           and int(r["seq"]) > pre_max]
                    s.mr_decode(dur, cache)
                    win["stall-during"] = {"lo": stall_at, "hi": s.last_seq, "seqs": dur, "i0": i0, "i1": len(s.samples)}
                    take("stall-post", need, keep="chain" not in win)
                    win["stall-during"]["seqs"] = [q for q in dur if q not in win["stall-post"]["seqs"]]
                    if "chain" not in win:
                        win["chain"] = dict(win["stall-post"])
                last = "stall-post" if "stall-post" in win else "chain"
                for case, hook, name in (("hz-switch", "hz90", "hz-post"), ("svc-reset", "svc_reset", "reset-post")):
                    if case in want:
                        marks[case] = {"pre": last, "seq_before": seq_max(), "reply": s.hook(hook),
                                       "clock_after": s.hook("clock")}
                        if case == "hz-switch":
                            marks[case]["output"] = self._mr_output_switch(s)
                        take(name, need, skip=1)
                        if case == "hz-switch" and marks[case]["output"].get("output"):
                            mode = marks[case]["output"]
                            mode["steady"] = s.outputs().get(mode["output"])
                        marks[case]["display"] = s.hook("vst_status")
                        last = name
                if "compositor-restart" in want:
                    marks["compositor-restart"] = {"pre": last, "seq_before": seq_max(), "i0": len(s.samples)}
                    s.sh("systemctl --user stop psl-displaytest.service && systemctl --user stop %s && "
                         "systemctl --user is-active monado.socket" % s.fc.get("runtime_unit", "monado.service"),
                         timeout=600)
                    s.last_seq = 0
                    s.start_client()                              # 套接字激活：客户端一连上，运行时重新起来，帧号从 1 重新开始
                    take("restart-post", need)
                    marks["compositor-restart"]["display"] = s.hook("vst_status")
                if "multi-layer" in want:
                    # 换成多图层的测试画面：只重启客户端，运行时不动（帧号接着数）
                    marks["multi-layer"] = {"seq_before": seq_max()}
                    s.sh("systemctl --user stop psl-displaytest.service", timeout=600)
                    s.set_pattern("mrquads")
                    s.start_client()
                    take("layers", need, keep=True)
                    marks["multi-layer"]["client"] = s.fc["client"]
            except C.PslError as e:
                self.errors["main"] = "采集没有做成：%s" % e
                s.say(self.errors["main"])
            if client:
                _, ctx = s.mr_state()
                marks["model_end"] = {k: s.hook(k) for k in ("mr_status", "clock", "vst_status")} if s.started else {}
                rpc, order, on, aux = s.finish()
                self._mr_captures(s, win, marks, cache, ctx, rpc, order, aux)
                self.extra["rpc"] = [e for e in rpc if not e["name"].startswith("mr_")]
                self.extra["mark"] = on
                self.extra["xr_path_resolved"] = s.xr_path
                self.extra["mr_camera"] = s.camera_info
                self.extra["mr_marks"] = marks
        except C.PslError as e:
            self.errors.setdefault("main", "采集没有做成：%s" % e)
        finally:
            self.extra["guest_packages"] = s.guest_packages
            if getattr(s, "gpu_check", None) is not None:
                self.extra["gpu_check"] = s.gpu_check
            self.extra["model_image_id"] = s.model_image_id
            self.extra["model_image_pin"] = getattr(s, "model_image_pin", None)
            self.extra["kernel_image_sha256"] = getattr(s, "kernel_sha256", None)
            self._note_runner(s)
            self.extra.setdefault("guest_files", {}).update(s.guest_files)
            self.extra["kept"] += s.kept
            self.extra["timing"]["main_seconds"] = round(time.time() - t0, 1)
            s.close()

    def _mr_output_switch(self, s) -> Dict:
        """窗口路径在切换虚拟时钟时请求同尺寸 90 Hz，记录实际模式，租约路径只读。"""
        w, h = s.fc["size"]
        if s.fc.get("path") != "window":
            return {"switched": False, "why": "租约路径：连接器租给了 Monado，模式由它在启动时选，运行中没有换模式的接口",
                    "outputs": s.outputs()}
        name, o = s.output_mode(w, h)
        if name is None:
            return {"switched": False, "problem": True, "outputs": o,
                    "why": o.get("problem") or "合成器的输出里没有现在是 %dx%d 的" % (w, h)}
        if not MR.matches_mode(o["current"], w, h, 72):
            return {"switched": False, "problem": True, "before": o, "why": "切换前不是 72 Hz"}
        custom = not any(MR.matches_mode(m, w, h, 90) for m in o["modes"])
        r = s.set_output_mode(name, w, h, 90, custom=custom)
        cur = (r.get("after") or {}).get("current")
        switched = r["rc"] == 0 and MR.matches_mode(cur, w, h, 90)
        result = {"switched": switched, "output": name, "before": o, "custom": custom, "set": r}
        if not switched:
            result["unavailable"] = custom and MR.matches_mode(cur, w, h, 72)
            result["why"] = "%s %dx%d 请求%s90 Hz，退出码 %d，读回 %s，回复 %s" % (
                name, w, h, "自定义 " if custom else "", r["rc"], cur, r["reply"])
        return result

    def _mr_cap(self, s, w: Dict, cache: Dict[int, List[Dict]], rpc, order, aux, fault=None, hook=None) -> Dict:
        rows = [f for q in w["seqs"] for f in cache.get(q, [])]
        cap = assemble(s.fc, "lr", w["lo"], w["hi"], s.samples[w["i0"]:w["i1"]], aux, rows, rpc, order, s.backend,
                       fault=fault, hook=hook)
        cap["source"]["rpc_all"] = [e for e in cap["source"]["rpc_all"] if not e["name"].startswith("mr_")]
        cap["source"]["kept_frame"] = next((f.get("seq") for f in rows if f.get("kept")), None)
        return cap

    def _mr_captures(self, s, win: Dict, marks: Dict, cache: Dict, ctx: Dict, rpc, order, aux) -> None:
        """把各段拼成每个用例的采集结果。扰动用例 = 扰动前的一段（cap 本身）+ mr.disturbance（扰动的证据）+
        mr.post（恢复后的一段，也是一份完整的采集结果）。"""
        mrc = s.fc.get("mr") or {}
        ev = lambda name: [dict(e["args"], order=e["order"], table_seq=e.get("table_seq"))      # noqa: E731
                           for e in ctx["events"] if e["name"] == name]
        base = {"format": mrc.get("format", "实验格式"), "camera": s.camera_info, "stall_threshold": int(mrc.get("stall", 3)),
                "min_frames": int(mrc.get("min_frames", 4))}

        def put(case: str, pre: str, post: Optional[str], disturbance: Optional[Dict], hook: Optional[str] = None) -> None:
            if pre not in win or (post and post not in win):
                return
            cap = self._mr_cap(s, win[pre], cache, rpc, order, aux, fault=case if disturbance else None, hook=hook)
            cap["mr"] = dict(base, case=case, disturbance=disturbance,
                             post=self._mr_cap(s, win[post], cache, rpc, order, aux) if post else None)
            if post:
                cap["mode"]["min_frames"] = min(2, cap["mode"]["min_frames"])     # 扰动前的一段至少 2 帧
                cap["mr"]["post"]["mr"] = dict(base, case=case + "（恢复后）", disturbance=None, post=None)
            self.captures[case] = cap

        put("chain", "chain", None, None)
        if "stall-post" in win:
            during = [f for q in win["stall-during"]["seqs"] for f in cache.get(q, [])]
            put("camera-stall", "stall-pre", "stall-post", {
                "kind": "camera-stall", "predicted_frame": marks["stall_predicted"]["frame"],
                "stalled": ev("mr_stalled"), "abnormal": ev("mr_abnormal"), "recovered": ev("mr_recovered"),
                "gated": len(ev("mr_gate")), "display_before": marks["stall"]["display_before"],
                "display_reopen": marks["stall"]["display_reopen"], "display_after": marks["stall"]["display_final"], "display_reopened": marks["stall"]["display_after"],
                "during": [{k: f.get(k) for k in ("kind", "seq", "table_seq", "mr", "mr_model", "mr_note")} for f in during],
                "model_status_after": marks["stall"].get("mr_status_after"),
                "model_status": marks["stall"].get("mr_status"), "model_status_before": marks["stall"].get("mr_status_before"),
                "camera_period_ns": s.camera.period(s.camera.camera_for(0)),
                "predicted_display_ns": marks["stall"].get("predicted_display_ns"),
                "recovery_by": "开发工具顶替 AP 驱动：hook vst recover + 重新发开屏请求"},
                hook="（相机目录里去掉了连着的三次曝光）")
        for case, post, kind in (("hz-switch", "hz-post", "mr_clock"), ("svc-reset", "reset-post", "mr_svc_reset")):
            if case in marks and post in win:
                put(case, marks[case]["pre"], post, {
                    "kind": case, "events": [e for e in ev(kind) if e["order"] is not None],
                    "hook_reply": marks[case]["reply"], "clock_after": marks[case]["clock_after"],
                    "output": marks[case].get("output"),
                    "display_after": marks[case]["display"]}, hook=(s.fc.get("hooks") or {}).get(
                        "hz90" if case == "hz-switch" else "svc_reset"))
        if "compositor-restart" in marks and "restart-post" in win:
            put("compositor-restart", marks["compositor-restart"]["pre"], "restart-post", {
                "kind": "compositor-restart", "how": "停测试画面客户端和 %s，再起客户端（套接字激活）" % s.fc.get("runtime_unit"),
                "display_after": marks["compositor-restart"]["display"]}, hook="systemctl --user stop/start")
        if "layers" in win:
            put("multi-layer", "layers", None, None)
            self.captures["multi-layer"]["mr"]["pattern"] = "mrquads"
            self.captures["multi-layer"]["mr"]["limits"] = MR.limits_for("mrquads")

    def _run_mr_replay(self, case: str) -> None:
        """不接合成器的模型变体（故障注入、屏端处理）：起一次带那个属性的模型，把正向运行留下的一帧链路帧重画帧号
        标记带、按 MR_REPLAY 里的帧号一帧一帧交给它（hook frame replay）。"""
        backend, frames = MR_REPLAY[case]
        chain = self.captures.get("chain")
        kept = next((k for k in self.extra["kept"] if k.endswith("-in.ppm.gz") and k.startswith(("chain-", "stall-post-"))), None)
        if chain is None or kept is None:
            self.errors[case] = "正向运行没有留下可重放的链路帧（%s）" % (self.errors.get("main") or "没有 chain 段")
            return
        t0 = time.time()
        s = self._session(backend)
        mrc = s.fc.get("mr") or {}
        try:
            s.start()
            if case.startswith("screen-") and case != "screen-" + str(mrc.get("replay")):
                raise CaptureError("屏端处理后端与用例不符")
            with gzip.open(str(self.art / kept), "rb") as g:
                w, h, px = parse_ppm(g.read())
            cache: Dict[int, List[Dict]] = {}
            mark = s.fc.get("mark") or {}
            seqs: List[int] = []
            for n in frames:
                buf = bytearray(px)
                F.draw_band(buf, w, h, n, "in", int(mark.get("cell", 8)), mark.get("origin", "tl"))
                with open(str(s.dir / "mr-replay.ppm"), "wb") as fh:
                    fh.write(b"P6\n%d %d\n255\n" % (w, h))
                    fh.write(bytes(buf))
                s.hook("replay_frame", path=s.emu.qemu_path(INSTANCE, "%s/mr-replay.ppm" % s.emu.CT_STATE))
                s.mr_settle(n, timeout=120.0)
                q = max((int(r["seq"]) for r in read_table(s.dir / s.fc["frame_dir"] / "frames.csv")
                         if r.get("kind") in ("in", "test") and r.get("frame_no") == str(n)), default=None)
                if q is None:
                    raise CaptureError("重放帧 %d 没有输入行" % n)
                s.mr_decode([q], cache, keep=(case, q) if n == frames[-1] else None)
                seqs.append(q)
            (s.dir / "mr-replay.ppm").unlink()
            _, ctx = s.mr_state()
            status = {k: s.hook(k) for k in ("mr_status", "clock", "screen")}
            s.say("重放 %d 帧（帧号 %d–%d）：%s" % (len(frames), frames[0], frames[-1], status["mr_status"]))
            text = (s.dir / s.fc["transcript"]).read_text(errors="replace")
            keep_rx = re.compile(s.fc.get("transcript_keep_regex") or "$^")
            (self.art / ("%s-transcript-display.txt" % backend)).write_text(
                "".join(ln + "\n" for ln in text.splitlines() if keep_rx.search(ln)))
            shutil.copy2(str(s.dir / s.fc["frame_dir"] / "frames.csv"), str(self.art / ("%s-frames.csv" % backend)))
            _, order = parse_transcript(text, s.fc)
            ev = lambda name: [dict(e["args"], order=e["order"], table_seq=e.get("table_seq"))     # noqa: E731
                               for e in ctx["events"] if e["name"] == name]
            base = {"format": mrc.get("format", "实验格式"), "camera": s.camera_info, "stall_threshold": int(mrc.get("stall", 3)),
                    "min_frames": int(mrc.get("min_frames", 4)), "case": case, "disturbance": None, "post": None,
                    "replay": {"backend": backend, "frames": frames, "source_frame": kept, "model_status": status,
                               "note": "不接合成器：模型换成带这个属性的一次启动，喂给它的是这条上屏路径上正向运行留下的"
                                       "一帧链路帧（帧号标记带重画），AP 一侧和 RPC 取自正向运行"}}
            rows_of = lambda qs: [dict(f) for q in qs for f in cache.get(q, [])]      # noqa: E731

            def sub(qs: List[int], ns: List[int]) -> Dict:
                cap = assemble(s.fc, "lr", ns[0], ns[-1], [], {}, rows_of(qs), [], order, backend, fault=mrc.get("replay"),
                               hook="frame replay <文件> × %d" % len(ns))
                cap["ap"], cap["rpc"] = [dict(f) for f in chain["ap"]], [dict(e) for e in chain["rpc"]]
                cap["mode"]["path"] = self.path
                for f in cap["model"]:
                    f.pop("order", None)              # 行号是另一次启动的 transcript 里的，和正向运行的 RPC 没有先后可比
                cap["source"].update(ap="取自正向运行的 chain 段", kept_frame=None)
                return cap

            if case == "no-recover":
                tl = sorted(ctx["timeline"].values(), key=lambda f: f["seq"])
                st = next((f for f in tl if any(e["stalled"] for e in f["eyes"].values())), None)
                rc = next((f for f in tl if any(e["recovered"] for e in f["eyes"].values())), None)
                if st is None or rc is None:
                    raise CaptureError("重放的帧号里推不出断流和恢复（相机目录变了？）")
                pre = [(q, n) for q, n in zip(seqs, frames) if n < st["frame_no"]][-4:]
                post = [(q, n) for q, n in zip(seqs, frames) if n > rc["frame_no"]][:4]
                dur = [q for q, n in zip(seqs, frames) if st["frame_no"] <= n <= rc["frame_no"]]
                cap = sub([q for q, _ in pre], [n for _, n in pre])
                cap["mr"] = dict(base, disturbance={
                    "kind": "camera-stall", "predicted_frame": st["frame_no"], "stalled": ev("mr_stalled"),
                    "abnormal": ev("mr_abnormal"), "recovered": ev("mr_recovered"), "gated": 0,
                    "model_status": status["mr_status"], "camera_period_ns": s.camera.period(s.camera.camera_for(0)),
                    "predicted_display_ns": st["t"],
                    "during": [{k: f.get(k) for k in ("kind", "seq", "table_seq", "mr", "mr_model", "mr_note")}
                               for f in rows_of(dur)],
                    "recovery_by": "不需要：这个变体不拦帧（frame-gate=off）"})
                cap["mr"]["post"] = sub([q for q, _ in post], [n for _, n in post])
                cap["mr"]["post"]["mr"] = dict(base, case=case + "（恢复后）", disturbance=None, post=None)
            else:
                cap = sub(seqs, frames)
                cap["mr"] = dict(base)
                if mrc.get("replay") in MR.SCREEN_STAGES:
                    cap["mr"]["screen"] = {"stage": mrc["replay"], "table": "公式生成的非直通测试表（psl/mr.py screen_table）"}
            self.captures[case] = cap
        except (C.PslError, MR.MrError, OSError, ValueError) as e:
            self.errors[case] = "采集没有做成：%s" % e
            s.say(self.errors[case])
        finally:
            self.extra.setdefault("replay_model_image_ids", {})[case] = s.model_image_id
            self.extra["kept"] += s.kept
            self.extra["timing"]["replay_%s_seconds" % case] = round(time.time() - t0, 1)
            s.close()

    def _run_notap(self) -> None:
        from psl import emu
        t0 = time.time()
        name = frames_config(emu.load_backend(self.backend)).get("notap_backend")
        if not name:
            self.errors["notap"] = "后端 %s 没有给不接取帧点的变体（selftest.frames.notap_backend）" % self.backend
            return
        s = self._session(name)
        try:
            s.start()
            s.start_client()
            lo, hi, _ = s.segment("notap", None)          # 模型一帧都收不到：这一段只能按 AP 截屏定
            rows = s.model_rows(lo, hi, "notap", None) if (s.dir / s.fc["frame_dir"] / "frames.csv").is_file() else []
            rpc, order, _, aux = s.finish()
            got = sorted(set(x["seq"] for x in s.samples if isinstance(x.get("seq"), int) and lo <= x["seq"] <= hi))
            self.captures[NOTAP_CASE] = assemble(s.fc, "lr", lo, hi, s.samples, aux, rows, rpc, order, s.backend,
                                                 fault="disconnect", hook="（不接取帧点的后端 %s）" % name,
                                                 segment={"by": "ap", "lo": lo, "hi": hi, "ap_sampled": got,
                                                          "ap_every_frame": s.gpu == "none"})
        except C.PslError as e:
            self.errors["notap"] = "采集没有做成：%s" % e
            s.say(self.errors["notap"])
        finally:
            self.extra["notap_model_image_id"] = s.model_image_id
            if getattr(s, "gpu_check", None) is not None:
                self.extra["notap_gpu_check"] = s.gpu_check
            self.extra.setdefault("guest_files", {}).update(s.guest_files)
            self.extra["kept"] += s.kept
            self.extra["timing"]["notap_seconds"] = round(time.time() - t0, 1)
            s.close()
