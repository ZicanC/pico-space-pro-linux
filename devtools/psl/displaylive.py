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
"""
from __future__ import annotations

import csv
import glob
import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from psl import common as C
from psl import framemark as F

CAPTURE_SCHEMA = "psl-display-capture/1"
INSTANCE = "displaytest"
SEGMENT_FRAMES = 8             # 每段连续的帧号个数（判定至少要 8 个不同的帧号）
FRAME_TIMEOUT = 90             # 等下一个帧号出现在 AP 输出上的最长秒数（软件渲染下一帧约 8 秒）
START_TIMEOUT = 240            # 从测试画面客户端启动到第一帧带内容的画面
SETTLE_TIMEOUT = 40            # 一段的最后一帧出现在 AP 输出之后，等模型把它写进证据表
PATHS = {"window": "vivian-qemu-frames", "lease": "vivian-qemu-frames-lease"}
# 用例 → 段名、故障 hook 的键（selftest.frames.hooks）
SEGMENTS: Dict[str, Tuple[str, Optional[str]]] = {
    "chain": ("chain", None),
    "frame-dropped": ("drop", "drop"),
    "stale-replay": ("replay", "replay"),
    "eyes-swapped": ("swap", "swap"),
}
NOTAP_CASE = "model-disconnected"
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
    for line in text.splitlines():
        head = line.split(" ", 1)[0]
        if not head.isdigit():
            continue
        order = int(head)
        if frame_rx is not None:
            m = frame_rx.search(line)
            if m:
                frame_order[int(m.group("seq"), 16)] = order
                continue
        for name, rx in specs:
            m = rx.search(line)
            if m:
                events.append({"order": order, "name": name, "args": m.groupdict()})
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
    panel = list(fc["eye_size"]) if eye_split == "lr" else size
    cap: Dict = {"schema": CAPTURE_SCHEMA,
                 "mode": {"link": fc.get("link", "bypass"), "size": size, "panel_size": panel,
                          "refresh_hz_nominal": fc.get("refresh_hz_nominal", 72), "path": fc.get("path", "window"),
                          "eye_split": eye_split},
                 "ap": ap_frames(samples, aux, lo, hi), "model": [], "left": [], "right": [],
                 "rpc": [dict(e) for e in rpc if e["name"] in ("display_on", "display_off")],
                 "source": {"producer": "psl displaytest", "backend": backend, "window": [lo, hi], "fault": fault,
                            "hook": hook, "ap": "screendump 采样", "model": "frames.csv + 落盘图独立解码",
                            "rpc_all": [dict(e) for e in rpc]}}
    for f in model_rows:
        f = dict(f)
        bucket = {"in": "model", "test": "model", "eyeL": "left", "eyeR": "right"}.get(f.pop("kind"))
        if bucket is None:
            continue
        if bucket == "model" and f.get("table_seq") in frame_order:
            f["order"] = frame_order[f["table_seq"]]
        cap[bucket].append(f)
    return cap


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
    try:
        band = F.decode_band(px, w, h, int(mark.get("cell", 8)), mark.get("origin", "tl"))
        f["seq"] = band["frame_no"]
        f["band_kind"] = band["kind"]
    except F.MarkError as e:
        f["problem"] = "落盘图里读不出标记带（%s）" % e.reason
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

    def hook(self, key: str) -> str:
        """给设备模型发一条 hook（经 QMP：qom-set 写、qom-get 读回复），返回回复。"""
        cmd = (self.fc.get("hooks") or {}).get(key)
        if not cmd:
            raise CaptureError("后端 %s 的 selftest.frames.hooks 里没有 %s" % (self.backend, key))
        path = self.fc["model_path"]
        msgs = [{"execute": "qmp_capabilities"},
                {"execute": "qom-set", "arguments": {"path": path, "property": "hook", "value": cmd}},
                {"execute": "qom-get", "arguments": {"path": path, "property": "hook"}}]
        script = "(cat; sleep 0.5) | socat - UNIX-CONNECT:%s" % shlex.quote(self.fc["qmp_socket"])
        cp = C.docker("exec", "-i", self.emu.container_name(INSTANCE), "sh", "-c", script, check=False, capture=True,
                      timeout=30, input="".join(json.dumps(m) + "\n" for m in msgs))
        reply = ""
        errors = []
        for line in (cp.stdout or "").splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if "error" in obj:
                errors.append(obj["error"].get("desc", "?"))
            elif isinstance(obj.get("return"), str):
                reply = obj["return"]
        self.write("hook %s → %s%s\n" % (cmd, reply or "（没有回复）", "；QMP 错误：" + "；".join(errors) if errors else ""))
        if errors or not reply.startswith("ok"):
            raise CaptureError("设备模型没有接受 hook %r：%s" % (cmd, "；".join(errors) or reply or "没有回复"))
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
        env = "".join("Environment=%s=%s\\n" % kv for kv in sorted((self.fc.get("runtime_env") or {}).items()))
        unit = self.fc.get("runtime_unit", "monado.service")
        self.sh("sudo pacman -U --noconfirm --noprogressbar %s && "
                "mkdir -p ~/.config/systemd/user/%s.d && printf '[Service]\\n%s' > ~/.config/systemd/user/%s.d/50-psl-displaytest.conf && "
                "systemctl --user daemon-reload && install -m755 /mnt/host/%s /tmp/%s"
                % (" ".join("/mnt/host/" + shlex.quote(p.name) for p in files), unit, env, unit, tool.name, tool.name),
                timeout=900)
        _, out = self.sh("pacman -Q monado-pico psl-compositor psl-compositor-tests psl-emu-vivian psl-emu-copro 2>/dev/null; "
                         "echo kernel $(uname -r)", check=False)
        self.guest_packages = {a: b for a, b in (ln.split()[:2] for ln in out.splitlines() if len(ln.split()) >= 2)}
        _, out = self.sh("sudo /tmp/%s %s" % (tool.name, " ".join(shlex.quote(a) for a in self.fc["display_on"])))
        self.say("开屏请求：%s" % (out.strip().splitlines()[-1] if out.strip() else "（没有输出）"))
        if self.fc.get("tap", True):
            self.say("模型：%s" % self.hook("status"))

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
            s["eyes"] = F.decode_eyes(px, w, h, self.fc["eye_size"])["eyes"] if w % int(self.fc["eye_size"][0]) == 0 else None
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
        _, log = self.sh("journalctl --user -u %s --no-pager -o cat | grep -E 'frame mark|rror|[Ll]ease|direct mode' | tail -n 2000; "
                         "echo; grep -h PSL_XR_PATH_RESOLVED /run/user/$(id -u)/psl-compositor/monado.env" % unit, check=False)
        on, aux = parse_runtime_log(log, self.fc)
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
                 hypotheses: bool = True):
        if path not in PATHS:
            raise C.PslError("未知的上屏方式：%r（%s）" % (path, " | ".join(PATHS)))
        self.path, self.keep, self.hypotheses = path, keep, hypotheses
        self.backend = PATHS[path]
        self.log = log or (C.LOGS / time.strftime("displaytest-%Y%m%d-%H%M%S.log"))
        self.art = art or (C.OUT / "tmp" / "displaytest-art")
        self.cases: List[str] = []
        self.captures: Dict[str, Dict] = {}
        self.errors: Dict[str, str] = {}
        self.extra: Dict = {"path": path, "backend": self.backend, "milestone": None, "hypotheses": [], "kept": [],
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
        group = "notap" if case == NOTAP_CASE else "main"
        if group not in self._ran:
            self._ran.add(group)
            (self._run_notap if group == "notap" else self._run_main)()
        if case in self.captures:
            return self.captures[case]
        raise CaptureError(self.errors.get(case) or self.errors.get(group) or "这个用例没有采集结果")

    def _session(self, backend: str) -> Session:
        self.log.parent.mkdir(parents=True, exist_ok=True)
        return Session(backend, self.log, self.art, self.keep)

    def _run_main(self) -> None:
        t0 = time.time()
        s = self._session(self.backend)
        want = [c for c in self.cases if c in SEGMENTS] or ["chain"]
        done: List[Tuple[str, Optional[str], str, int, int, Optional[int], List[Dict]]] = []
        client = False
        try:
            try:
                s.start()
                s.hook("split_lr")
                s.start_client()
                client = True
                for case in want:
                    seg, hook = SEGMENTS[case]
                    lo, hi, kept = s.segment(seg, hook, keep_frame=(case == "chain"))
                    if hook:
                        s.hook("fault_none")
                    done.append((case, hook, "lr", lo, hi, kept, s.model_rows(lo, hi, seg, kept if case == "chain" else lo + 1)))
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
                    if case == "same":
                        self.extra["same_capture"] = cap
                    else:
                        self.captures[case] = cap
                self.extra["rpc"] = rpc
                self.extra["mark"] = on
                self.extra["xr_path_resolved"] = s.xr_path
        except C.PslError as e:
            self.errors.setdefault("main", "采集没有做成：%s" % e)
        finally:
            self.extra["guest_packages"] = s.guest_packages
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
            self.extra["kept"] += s.kept
            self.extra["timing"]["notap_seconds"] = round(time.time() - t0, 1)
            s.close()
