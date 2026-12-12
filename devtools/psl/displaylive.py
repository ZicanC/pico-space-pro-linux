"""psl displaytest 的现场取帧：起虚拟设备、注入故障、从 AP 输出和设备模型各取一段，转成 capture。

一次启动（一个"会话"）里顺序跑几段，每段连续 SEGMENT_FRAMES 个帧号，段与段只差对模型发的一条 hook：

  chain          不注入                           正向用例；里程碑帧（同一帧的 AP 输入、左右眼输出、RPC 序列）取自这一段
  frame-dropped  hooks.drop                        面板丢一帧
  stale-replay   hooks.replay                      面板重放旧帧
  eyes-swapped   hooks.swap                        左右面板的内容对调
  same           hooks.split_same                  换一种分眼假设（两眼同图）再跑一段正向判定；结果单独保存，只注明假设

model-disconnected 不能在同一次启动里做（取帧点是设备属性，运行时摘不掉），另起一次不接取帧点的后端
（selftest.frames.notap_backend）：AP 侧照常出图，模型一帧都收不到。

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
from psl.ppmcheck import parse_ppm

CAPTURE_SCHEMA = "psl-display-capture/1"
INSTANCE = "displaytest"
SEGMENT_FRAMES = 8             # 每段连续的帧号个数（判定至少要 8 个不同的帧号）
FRAME_TIMEOUT = 90             # 等下一个帧号出现在 AP 输出上的最长秒数（软件渲染下一帧约 8 秒）
START_TIMEOUT = 240            # 从测试画面客户端启动到第一帧带内容的画面
SETTLE_TIMEOUT = 40            # 一段的最后一帧出现在 AP 输出之后，等模型把它写进证据表
HOOK_TIMEOUT = 120             # 等模型回复一条 hook 的最长秒数（等的是回复，不是固定的时间）
PATHS = {"window": "vivian-qemu-frames", "lease": "vivian-qemu-frames-lease"}
# (链路模式, 上屏方式) → 后端
BACKENDS = {("bypass", "window"): "vivian-qemu-frames", ("bypass", "lease"): "vivian-qemu-frames-lease",
            ("dpu", "window"): "vivian-qemu-frames-dpu", ("dpu", "lease"): "vivian-qemu-frames-dpu-lease"}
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


class CaptureError(C.PslError):
    """采集本身没做成（虚拟设备没起来、客体里的准备失败、等不到帧）：不是哪个检查点的判定结果。"""


# ---------------------------------------------------------------- 纯函数：解析与组装（单元测试覆盖）
def frames_config(be: Dict) -> Dict:
    return dict(((be or {}).get("selftest") or {}).get("frames") or {})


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
                if name.startswith("dfs_"):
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
             fault: Optional[str] = None, hook: Optional[str] = None) -> Dict:
    """把一段的三路观测拼成 capture。model_rows = decode_row() 的结果（已经带上从像素里解出的值）。"""
    size = list(fc["size"])
    dpu = fc.get("link") == "dpu"
    panel = list(fc["panel_size"]) if dpu else (list(fc["eye_size"]) if eye_split == "lr" else size)
    verdicts: Dict[int, Dict] = {}               # 输入帧的采集序号 → 模型对它两只眼的元数据的结论
    for e in rpc:
        if e["name"] in ("dfs_eye", "dfs_refuse") and e.get("table_seq") is not None:
            v = verdicts.setdefault(e["table_seq"], {})
            if e["name"] == "dfs_eye":
                v[e["args"]["eye"]] = {k: e["args"][k] for k in ("zones", "issues", "redundancy", "crc")}
            else:
                v.setdefault("refused", []).append(e["args"]["eye"])
    rpc = [e for e in rpc if not e["name"].startswith("dfs_")]
    cap: Dict = {"schema": CAPTURE_SCHEMA,
                 "mode": {"link": fc.get("link", "bypass"), "size": size, "panel_size": panel,
                          "refresh_hz_nominal": fc.get("refresh_hz_nominal", 72), "path": fc.get("path", "window"),
                          "eye_split": eye_split},
                 "ap": ap_frames(samples, aux, lo, hi), "model": [], "left": [], "right": [],
                 "rpc": [dict(e) for e in rpc if e["name"] in ("display_on", "display_off")],
                 "source": {"producer": "psl displaytest", "backend": backend, "window": [lo, hi], "fault": fault,
                            "hook": hook, "ap": "screendump 采样", "model": "frames.csv + 落盘图独立解码",
                            "rpc_all": [dict(e) for e in rpc]}}
    if dpu:
        cap["mode"]["eye_split"] = "lr"
        cap["mode"]["format"] = (fc.get("dfs") or {}).get("format", "实验格式")
        if (fc.get("dfs") or {}).get("gaze"):
            cap["mode"]["dfs_gaze"] = fc["dfs"]["gaze"]       # 编码器用的固定注视点（不给 = 居中）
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
    return F.decode_eyes(px, w, h, fc["eye_size"])["eyes"] if w % int(fc["eye_size"][0]) == 0 else None


def decode_row(row: Dict, frame_dir: Path, fc: Dict, source: Optional[Callable[[int], Optional[Tuple[int, int, bytes]]]]) -> Dict:
    """证据表的一行 + 它的落盘图 → capture 里的一帧。帧号、眼别、摘要都从落盘图重新算；表里的值放在 reported_*。
    source(帧号) 给出那个帧号的输入帧像素（眼输出和它比对区域）。"""
    kind = row["kind"]
    f: Dict = {"kind": kind, "seq": None, "eye": None, "size": [int(row["width"]), int(row["height"])],
               "t_ns": int(row["vtime_ns"]), "table_seq": int(row["seq"]), "file": row.get("file"),
               "reported_seq": int(row["frame_no"]) if row.get("frame_no_src") == "pixel" and int(row["frame_no"]) >= 0 else None,
               "reported_digest": row["sha"] if row.get("sha") not in (None, "", "-") else None}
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

    def __init__(self, backend: str, log: Path, art: Path, keep: bool = False):
        from psl import emu
        self.emu = emu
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
        self.kernel_sha256: Optional[str] = None            # 这个实例启动时用的内核文件的摘要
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

    def hook(self, key: str, **fmt) -> str:
        """给设备模型发一条 hook（经 QMP：qom-set 写、qom-get 读回复），返回回复。"""
        cmd = (self.fc.get("hooks") or {}).get(key)
        if not cmd:
            raise CaptureError("后端 %s 的 selftest.frames.hooks 里没有 %s" % (self.backend, key))
        if fmt:
            cmd = cmd.format(**fmt)
        path = self.fc["model_path"]
        msgs = [{"execute": "qmp_capabilities"},
                {"execute": "qom-set", "arguments": {"path": path, "property": "hook", "value": cmd}},
                {"execute": "qom-get", "arguments": {"path": path, "property": "hook"}}]
        C.docker_config_dir()
        argv = ["docker", "exec", "-i", self.emu.container_name(INSTANCE), "socat", "-",
                "UNIX-CONNECT:%s" % self.fc["qmp_socket"]]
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
        others = [p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("_") and emu.is_running(p.name)] \
            if d.is_dir() else []
        if others:
            raise CaptureError("已有模拟器实例在运行（%s）：同一时间只跑一个，先停掉它" % ", ".join(sorted(others)))
        self.say("启动虚拟设备（后端 %s）" % self.backend)
        self.started = True
        self.psl("emu", "start", "--fresh", "--name", INSTANCE, "--backend", self.backend, "--ssh-port", str(ssh_port()))
        self.model_image_id = self._container_image()
        self.model_image_pin = (os.environ.get(self.emu.IMAGE_PIN_ENV) or "").strip() or None
        try:                                      # 内核的导出目录也会在运行期间被别的构建换掉：记这个实例启动时用的那一个
            self.kernel_sha256 = C.sha256_file(self.dir / "kernel")
        except OSError:
            self.kernel_sha256 = None
        self.write("模型镜像（这个实例的容器实际用的）：%s%s\n" % (
            self.model_image_id, "（环境变量 %s=%s）" % (self.emu.IMAGE_PIN_ENV, self.model_image_pin)
            if self.model_image_pin else ""))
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
        files = [self._package(self.fc.get("test_package")), self._package(self.fc.get("runtime_package_glob"))]
        tool = C.WORK / self.fc["display_tool"]
        for p in files + [tool]:
            shutil.copy2(str(p), str(share / p.name))
            self.guest_files[p.name] = C.sha256_file(p)      # 别的会话随时会重新构建这些包：记下这次实际用的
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

    def _container_image(self) -> Optional[str]:
        """这个实例的容器实际用的镜像号。镜像的标签在运行期间可能被别的构建改指到新镜像（多个会话共用一台机器时
        真的发生过），证据记录里要写实际跑的那一个，不是写记录时标签指向的那一个。"""
        got = ""
        try:
            cp = C.docker("container", "inspect", "--format", "{{.Image}}", self.emu.container_name(INSTANCE),
                          check=False, capture=True, timeout=30)
            got = (cp.stdout or "").strip() if cp.returncode == 0 else ""
        except (C.PslError, OSError, subprocess.SubprocessError):
            got = ""
        return got or (self.emu.load_state(INSTANCE).get("image_id") or None)

    def _package(self, ref: Optional[str]) -> Path:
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
        self.sh("systemd-run --user --quiet --collect --unit=psl-displaytest %s"
                % " ".join(shlex.quote(x) for x in self.fc["client"]))
        self.say("测试画面客户端已启动，等带内容的第一帧")
        deadline = time.time() + START_TIMEOUT
        while time.time() < deadline:
            s = self.sample()
            if isinstance(s.get("seq"), int) and s.get("eyes"):
                self.say("第一帧带内容的画面：帧号 %d，内容 %s" % (s["seq"], s["eyes"]))
                return
            time.sleep(1.0)
        raise CaptureError("等了 %d 秒，AP 输出上没有出现带帧号和眼标记图案的画面（最后一次：%s）"
                           % (START_TIMEOUT, (self.samples[-1].get("problem") if self.samples else "没有截屏")))

    # ---- 采样
    def sample(self, keep_as: Optional[str] = None) -> Dict:
        """截一次 AP 输出，从像素里读帧号。keep_as 给了段名就把这张截屏留下（gzip，文件名带它自己的帧号）。"""
        tmp = self.dir / "ap-sample.ppm"
        self.emu.screendump(INSTANCE, tmp, timeout=60)
        w, h, px = F.read_ppm(tmp)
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
        deadline = time.time() + FRAME_TIMEOUT
        while time.time() < deadline:
            s = self.sample()
            if isinstance(s.get("seq"), int) and s["seq"] != prev:
                return s
            time.sleep(1.0)
        raise CaptureError("等了 %d 秒，AP 输出停在帧号 %d 不动" % (FRAME_TIMEOUT, prev))

    def segment(self, name: str, hook: Optional[str], keep_frame: bool = False) -> Tuple[int, int, Optional[int]]:
        """采一段：从下一个新帧号起连续 SEGMENT_FRAMES 个。hook 在这一段的第一帧出现之后发出（所以故障落在段内）。
        返回 (第一个帧号, 最后一个帧号, 留了 AP 截屏的那个帧号或 None)。"""
        first = self.wait_new()
        lo = first["seq"]
        hi = lo + SEGMENT_FRAMES - 1
        reply = self.hook(hook) if hook else ""
        self.say("段 %s：帧号 %d–%d%s" % (name, lo, hi, "，hook 回复 %s" % reply if hook else ""))
        kept: Optional[int] = None
        while self.last_seq < hi:
            s = self.wait_new()
            if keep_frame and kept is None and lo + 2 <= s["seq"] < hi:
                k = self.sample(keep_as=name)            # 同一帧再截一张留下；刚好换帧了就留新的那一帧
                kept = k["seq"] if k.get("kept") and lo <= (k["seq"] or -1) <= hi else None
        if self.fc.get("tap", True):                     # 等模型把最后一帧写进证据表，再留几秒给它的眼输出
            deadline = time.time() + SETTLE_TIMEOUT
            while time.time() < deadline:
                rows = read_table(self.dir / self.fc["frame_dir"] / "frames.csv")
                if any(r.get("kind") == "in" and r.get("frame_no") == str(hi) for r in rows):
                    time.sleep(3.0)
                    break
                time.sleep(1.0)
        return lo, hi, kept

    # ---- 取回
    def model_rows(self, lo: int, hi: int, name: str, keep_no: Optional[int]) -> List[Dict]:
        """证据表里这一段的行，逐行独立解码；落盘图用完就删（一帧 40 MB），keep_no 那个帧号的留一份 gzip。"""
        fdir = self.dir / self.fc["frame_dir"]
        rows = table_window(read_table(fdir / "frames.csv"), lo, hi)
        cache: Dict[int, Tuple[int, int, bytes]] = {}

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
        work = self.dir / "refdec"
        shutil.rmtree(str(work), ignore_errors=True)
        work.mkdir(parents=True)
        shutil.copy2(str(base), str(work / "in.ppm"))
        cp = C.docker("run", "--rm", "--network", "none", "--entrypoint", "/b/" + binary.name,
                      "-v", "%s:/b:ro" % binary.parent, "-v", "%s:/p:ro" % params.parent, "-v", "%s:/w" % work,
                      self.be["qemu_image"], "--params", "/p/" + params.name, "--in", "/w/in.ppm", "--left", "/w/L.ppm",
                      "--right", "/w/R.ppm", "--meta-json", "/w/meta.json", check=False, capture=True, timeout=600)
        self.write("\n$ 参考解码器 %s\n%s%s[退出码 %d]\n" % (rd.get("binary"), cp.stdout or "", cp.stderr or "", cp.returncode))
        out: Dict = {"ran": True, "exit": cp.returncode, "frame": n, "binary": rd.get("binary"),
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
                out["eyes"][eye] = {"problem": "参考解码器没有给出这只眼：%s" % ex}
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
                ex = [r for r in D.exclusions(zx, zy, i, self.fc)][1:]      # 参考解码器的输出顶部没有模型的标记行
                e["err"] = D.analyse(px, w, h, ref, zx, zy, ex)
            kept = self.art / ("chain-f%06d-%s.ppm.gz" % (n, kind))
            try:
                with gzip.open(str(kept), "rb") as g:
                    mw, mh, mpx = parse_ppm(g.read())
                e["model_size"] = [mw, mh]
                e["equals_model_below_row_%d" % skip] = bool((mw, mh) == (w, h) and mpx[skip * w * 3:] == px[skip * w * 3:])
                if (mw, mh) == (w, h) and not e["equals_model_below_row_%d" % skip]:
                    y = next(r for r in range(skip, h) if px[r * w * 3:(r + 1) * w * 3] != mpx[r * w * 3:(r + 1) * w * 3])
                    x = next(c for c in range(w) if px[(y * w + c) * 3:(y * w + c) * 3 + 3] != mpx[(y * w + c) * 3:(y * w + c) * 3 + 3])
                    e["first_difference"] = {"x": x, "y": y, "reference": list(px[(y * w + x) * 3:(y * w + x) * 3 + 3]),
                                             "model": list(mpx[(y * w + x) * 3:(y * w + x) * 3 + 3])}
            except (OSError, F.PpmError) as ex2:
                e["model_problem"] = "模型留下的这只眼读不了：%s" % ex2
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
        reply = self.hook("replay_frame", path="%s/%s" % (self.emu.CT_STATE, name))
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
                 hypotheses: bool = True, link: str = "bypass", gaze: Optional[str] = None):
        if (link, path) not in BACKENDS:
            raise C.PslError("未知的链路模式 / 上屏方式：%r / %r" % (link, path))
        if gaze is not None and (link != "dpu" or parse_gaze(gaze) is None):
            raise C.PslError("注视点要写成 <gx>,<gy>（各在 -1..1），而且只在 --link dpu 下有意义：%r" % gaze)
        self.path, self.keep, self.link, self.gaze = path, keep, link, gaze
        self.hypotheses = hypotheses and link == "bypass"      # 两种分眼假设只在 bypass 下有意义
        self.backend = BACKENDS[(link, path)]
        self.log = log or (C.LOGS / time.strftime("displaytest-%Y%m%d-%H%M%S.log"))
        self.art = art or (C.OUT / "tmp" / "displaytest-art")
        self.cases: List[str] = []
        self.captures: Dict[str, Dict] = {}
        self.errors: Dict[str, str] = {}
        self.extra: Dict = {"path": path, "link": link, "backend": self.backend, "milestone": None, "hypotheses": [], "kept": [],
                            "guest_packages": {}, "notes": [], "timing": {}}
        self._ran: set = set()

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
            if img and not _image_present(img):
                missing.append("没有 QEMU 镜像 %s（由提供这个后端的一方构建）" % img)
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
        group = "notap" if (case == NOTAP_CASE and self.link == "bypass") else "main"
        if group not in self._ran:
            self._ran.add(group)
            (self._run_notap if group == "notap" else self._run_main)()
        if case in self.captures:
            return self.captures[case]
        raise CaptureError(self.errors.get(case) or self.errors.get(group) or "这个用例没有采集结果")

    def _session(self, backend: str) -> Session:
        self.log.parent.mkdir(parents=True, exist_ok=True)
        return Session(backend, self.log, self.art, self.keep)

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
                    lo, hi, kept = s.segment(seg, hook, keep_frame=(case == "chain"))
                    if hook:
                        s.hook("fault_none")
                    done.append((case, hook, "lr", lo, hi, kept, s.model_rows(lo, hi, seg, kept if case == "chain" else lo + 1)))
                for i, case in enumerate(inject):
                    no, reply = s.inject(case, INJECTIONS[case], INJECT_BASE + i)
                    s.wait_rows(no)
                    injected.append((case, INJECTIONS[case], no, reply, s.model_rows(no, no, case, no if i == 0 else None)))
                if self.hypotheses and "chain" in want:
                    s.hook("split_same")
                    lo, hi, kept = s.segment("same", None, keep_frame=True)
                    s.hook("split_lr")
                    done.append(("same", None, "same", lo, hi, kept, s.model_rows(lo, hi, "same", kept)))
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
                                   hook=(s.fc.get("hooks") or {}).get(hook) if hook else None)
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
                                   hook="%s → %s" % ((s.fc.get("hooks") or {}).get("replay_frame", "").format(path="<文件>"), reply))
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
                        self.extra["reference_decoder"] = {"ran": False, "why": str(e)}
                self.extra["rpc"] = [e for e in rpc if not e["name"].startswith("dfs_")]
                self.extra["mark"] = on
                self.extra["xr_path_resolved"] = s.xr_path
        except C.PslError as e:
            self.errors.setdefault("main", "采集没有做成：%s" % e)
        finally:
            self.extra["guest_packages"] = s.guest_packages
            self.extra["model_image_id"] = s.model_image_id
            self.extra["model_image_pin"] = getattr(s, "model_image_pin", None)
            self.extra["kernel_image_sha256"] = getattr(s, "kernel_sha256", None)
            self.extra.setdefault("guest_files", {}).update(s.guest_files)
            self.extra["kept"] += s.kept
            self.extra["timing"]["main_seconds"] = round(time.time() - t0, 1)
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
            lo, hi, _ = s.segment("notap", None)
            rows = s.model_rows(lo, hi, "notap", None) if (s.dir / s.fc["frame_dir"] / "frames.csv").is_file() else []
            rpc, order, _, aux = s.finish()
            self.captures[NOTAP_CASE] = assemble(s.fc, "lr", lo, hi, s.samples, aux, rows, rpc, order, s.backend,
                                                 fault="disconnect", hook="（不接取帧点的后端 %s）" % name)
        except C.PslError as e:
            self.errors["notap"] = "采集没有做成：%s" % e
            s.say(self.errors["notap"])
        finally:
            self.extra["notap_model_image_id"] = s.model_image_id
            self.extra.setdefault("guest_files", {}).update(s.guest_files)
            self.extra["kept"] += s.kept
            self.extra["timing"]["notap_seconds"] = round(time.time() - t0, 1)
            s.close()
