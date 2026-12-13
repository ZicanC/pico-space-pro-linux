"""psl simtest：在 psl 的虚拟设备里回放一段录制、运行房间应用、比较两次回放（里程碑 M4 的开发工具一侧）。

要的东西：WORK/simulator（录制工具和判定工具，只读使用）、psl-local 里的 psl-simulator 包（psl pkg build --all）。
做的事：
  1. 宿主：用 WORK/simulator/tools/psl-sim 生成房间和两段录制——选定的场景，和“抓取多用 0.1 秒”的改动版
     （做法照 simulator/tests/qemu/prepare-in-container.sh）；
  2. 起自己的虚拟设备实例 simtest（SSH 端口 2272，目标 emu:simtest，不碰别的实例），装开发层和 psl-simulator；
  3. 客体里用包里的 psl-sim-replay 回放：同一段录制两次、改动版一次、不开帧时钟一次。每次回放它都重启后端、
     按帧推进、跑 psl-room-app、停 Monado、psl-sim seal（simulator/docs/devtools-handoff.md 第 2 节）；
  4. 把运行目录取回宿主，用 WORK/simulator/tools/psl-sim 判定。

判据全部是 simulator 自己的比较工具给的退出码（0 = 一致，1 = 不一致，2 = 用法或文件问题），这里不另写判据：
  正向    两次回放逐条相同（psl-sim compare）；观察值对录制在容差内、事件一致（psl-sim check）；
          带渲染时眼图对参考渲染（psl-sim check-render）
  反向    改动过的轨迹对原来的运行、对原来的录制：必须报告不一致（退出码正好是 1，文件缺失之类的 2 不算检出）；
          Monado 不开帧时钟：房间应用必须以 1 退出并说明连不上帧时钟；
          把运行目录按另一段录制 seal：必须被拒绝
  收尾    回放结束后环境文件已经删掉，后端回到固定轨迹

后端：
  copro-sim（默认）   客体里的 copro-sim 回放录制（COPRO_SIM_REPLAY），一次启动跑完四次回放。
  vivian-qemu         QEMU 里的 Vivian 模型回放录制（-device vivian-ep,sim-replay=…，对接清单在
                      stages/stageB/docs/m4-replay.md 第 5 节）。一个 QEMU 进程只放它启动时加载的那一段，
                      所以每次回放重启一次虚拟设备。见 VivianBackend 的说明。

每次运行：日志 logs/simtest-<时间>.log，结果 out/simtest/<run_id>/（record.json、两段录制、取回的运行目录、
每次回放的应用输出和 Monado 日志）。结论等级只算合成测试。
退出码：0 = 全部检查通过；1 = 有检查失败；3 = 缺前提，没有执行（record.json 里写明缺什么）。
"""
from __future__ import annotations

import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from psl import common as C

PSL = [sys.executable, str(C.DEVTOOLS / "bin" / "psl")]
SIM_DIR = C.WORK / "simulator"
PSL_SIM = SIM_DIR / "tools" / "psl-sim"
PACKAGE = "psl-simulator"
INSTANCE = "simtest"                       # 自己的虚拟设备实例：不碰 default、selftest、displaytest
TARGET = "emu:" + INSTANCE
DEFAULT_SCENARIO = "quick-grab"
DEFAULT_EYE_SIZE = "222x480"               # simulator 在 QEMU 里实测用的尺寸（TCG 里每帧约 1 秒）
GUEST_DIR = "simtest"                      # 客体里 ~psl/simtest：录制和运行目录
REPLAY_TIMEOUT = 3600                      # 客体里一次回放的上限（秒）
BACKENDS = ("copro-sim", "vivian-qemu")
GUEST_PACKAGES = ("psl-simulator", "psl-copro-sim", "monado-pico", "pico-copro", "psl-emu-guest", "psl-emu-copro",
                  "psl-emu-vivian", "openxr", "vulkan-swrast")
# 本地构建的包（psl-local）：客体里装着的必须是 psl-local 的那一版（见 Run.install）
LOCAL_RUNTIME_PACKAGES = ("monado-pico", "psl-copro-sim", "pico-copro", "psl-simulator", "psl-emu-copro",
                          "psl-emu-guest", "psl-emu-vivian")
CONCLUSION = "合成测试：录制是脚本生成的，后端是模拟的协处理器，软件渲染；不涉及真机"

# 一次回放的最后一行（simulator/docs/devtools-handoff.md 2.4）
APP_DONE_RE = re.compile(r"^psl-room-app: (\d+) frames, (\d+) events, .*frame-stepped clock, inputs ([0-9a-f]+)\s*$", re.M)
APP_ERROR_RE = re.compile(r"^psl-room-app: .*$", re.M)
REPLAY_RC_RE = re.compile(r"^psl-sim-replay: app rc=(\d+)\s*$", re.M)


def ssh_port() -> int:
    """simtest 实例的 SSH 端口：默认 2272（default 2242、selftest 2252、displaytest 2262），PSL_SIMTEST_SSH_PORT 可换。"""
    raw = (os.environ.get("PSL_SIMTEST_SSH_PORT") or "").strip()
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= 65535 else 2272


class Missing(Exception):
    """缺前提（没有 local/、没有包、没有 simulator）：这次运行不执行，结果是 SKIP，不是通过。"""


# ================================================================ 检查项（纯数据 + 纯函数，有单元测试）
# kind：positive = 必须一致（退出码 0）；negative = 必须被检出（退出码正好是 expect_rc）。
# where：guest = 客体里的一次回放；host = 宿主上运行 simulator 的 psl-sim。
# 每一项：(id, kind, where, 说明)。顺序就是执行顺序。
CHECKS: Tuple[Tuple[str, str, str, str], ...] = (
    ("replay-1", "positive", "guest", "回放录制，房间应用正常结束并 seal（第一次）"),
    ("replay-2", "positive", "guest", "同一段录制再回放一次"),
    ("validate", "positive", "host", "两个运行目录的清单和各条流有效（psl-sim validate）"),
    ("check", "positive", "host", "观察值对录制在容差内、事件一致（psl-sim check）"),
    ("compare", "positive", "host", "两次回放逐条相同（psl-sim compare）"),
    ("check-render", "positive", "host", "应用画的眼图对参考渲染（psl-sim check-render；只在带渲染时）"),
    ("replay-changed", "positive", "guest", "回放改动过的录制（抓取多用 0.1 秒）"),
    ("neg-compare", "negative", "host", "反向：改动过的轨迹对原来的运行，psl-sim compare 必须报告不一致"),
    ("neg-check", "negative", "host", "反向：改动过的运行对原来的录制，psl-sim check 必须报告不一致"),
    ("neg-seal", "negative", "host", "反向：把运行目录按另一段录制 seal，必须被拒绝"),
    ("neg-noclock", "negative", "guest", "反向：Monado 不开帧时钟，房间应用必须以 1 退出并说明连不上帧时钟"),
    ("restore", "positive", "guest", "回放结束后环境文件已删除，后端回到平时的状态"),
)
CHECK_IDS = tuple(c[0] for c in CHECKS)


def judge_rc(kind: str, rc: Optional[int], expect_rc: int = 1) -> Tuple[str, str]:
    """一条命令的退出码 → (状态, 说明)。正向：0 才通过。反向：正好是 expect_rc 才算“被检出”——
    0 是没检出，别的值（psl-sim 的 2 = 用法或文件问题、124 = 超时、255 = SSH 断了）是命令本身没跑成，都不算。"""
    if rc is None:
        return "FAIL", "没有执行到"
    if kind == "positive":
        return ("PASS", "退出码 0") if rc == 0 else ("FAIL", "退出码 %d（应当是 0）" % rc)
    if rc == expect_rc:
        return "PASS", "被检出（退出码 %d）" % rc
    if rc == 0:
        return "FAIL", "没有被检出（退出码 0，应当是 %d）" % expect_rc
    return "FAIL", "退出码 %d：命令本身没有跑成，不算检出（应当是 %d）" % (rc, expect_rc)


def judge_noclock(rc: Optional[int], output: str) -> Tuple[str, str]:
    """不开帧时钟的回放：psl-sim-replay 把应用的退出码原样返回，应当是 1，并且应用说了和帧时钟有关的原因。"""
    st, why = judge_rc("negative", rc, 1)
    if st != "PASS":
        return st, why
    msgs = [m.group(0) for m in APP_ERROR_RE.finditer(output) if "clock" in m.group(0).lower()]
    if not msgs:
        return "FAIL", "应用以 1 退出，但没有说是帧时钟的问题：%s" % (last_lines(output, 3) or "（没有输出）")
    return "PASS", "应用报错退出：%s" % msgs[-1][:160]


def judge_replay(rc: Optional[int], output: str) -> Tuple[str, str]:
    """一次正常的回放：退出码 0，应用的最后一行是按帧推进的汇总行。"""
    st, why = judge_rc("positive", rc)
    if st != "PASS":
        return st, "%s：%s" % (why, last_lines(output, 3) or "（没有输出）")
    m = APP_DONE_RE.search(output)
    if not m:
        return "FAIL", "退出码 0，但没有应用的汇总行（… frames, … events, … frame-stepped clock, inputs …）"
    return "PASS", "%s 帧，%s 个事件，按帧推进，inputs %s" % (m.group(1), m.group(2), m.group(3))


def last_lines(text: str, n: int = 3) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return " | ".join(lines[-n:])[:400]


def changed_scenario(scenario: Dict) -> Dict:
    """改动版场景：抓取多用 0.1 秒（同 simulator/tests/qemu/prepare-in-container.sh）。没有抓取步骤时
    把第一个带 dur 的步骤延长 0.1 秒。原对象不改。"""
    s = json.loads(json.dumps(scenario))

    def steps(node):
        for st in node:
            if isinstance(st, dict):
                yield st
                for sub in st.get("steps") or []:
                    if isinstance(sub, list):
                        yield from steps(sub)
    all_steps = list(steps(s.get("steps") or []))
    target = next((st for st in all_steps if st.get("do") == "grab" and "dur" in st), None) \
        or next((st for st in all_steps if isinstance(st.get("dur"), (int, float))), None)
    if target is None:
        raise ValueError("场景里没有带 dur 的步骤，做不出改动版")
    target["dur"] = round(float(target["dur"]) + 0.1, 6)
    s["name"] = str(s.get("name", "scenario")) + "-changed"
    return s


def parse_pacman_q(out: str) -> Dict[str, str]:
    """`pacman -Q 包…`（后面可以跟 `kernel <版本>`、`backend <名字>` 这样的两列行）→ {名字: 版本}。"""
    got = {}
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) == 2:
            got[parts[0]] = parts[1]
    return got


def stale_packages(want: Dict[str, str], have: Dict[str, str]) -> List[Tuple[str, str, str]]:
    """客体里装着、但版本不是 psl-local 那一版的包 → [(名字, 客体里的版本, psl-local 的版本)]。
    客体里没装的不算（这个后端用不着它）。"""
    return [(n, have[n], want[n]) for n in sorted(want) if n in have and have[n] != want[n]]


def summarize(results: Sequence[Dict]) -> Tuple[str, Optional[str]]:
    """各检查项的结果 → (总结果, 第一处失败的 id)。SKIP、NOT_RUN 都不算通过：只要有一项没执行，结果就不是 PASS。"""
    first_fail = next((r["id"] for r in results if r["status"] == "FAIL"), None)
    if first_fail:
        return "FAIL", first_fail
    if any(r["status"] == "NOT_RUN" for r in results):
        return "FAIL", next(r["id"] for r in results if r["status"] == "NOT_RUN")
    if results and all(r["status"] in ("PASS", "SKIP") for r in results) and any(r["status"] == "PASS" for r in results):
        return "PASS", None
    return "SKIP", None


def resolve_scenario(name: str) -> Path:
    """场景：simulator/scenarios/<名字>.json 的名字，或一个 .json 文件的路径。"""
    p = Path(name)
    if p.suffix == ".json" and p.is_file():
        return p.resolve()
    q = SIM_DIR / "scenarios" / (name + ".json")
    if q.is_file():
        return q
    have = sorted(x.stem for x in (SIM_DIR / "scenarios").glob("*.json")) if (SIM_DIR / "scenarios").is_dir() else []
    raise C.PslError("没有场景 %s（可选：%s，或给一个 .json 文件）" % (name, " ".join(have) or "无"), 2)


# ================================================================ 运行
class Run:
    EMU_BACKEND = "copro-sim"            # psl emu 的后端描述文件
    MARKER = "copro-sim"                 # 客体里 /etc/psl/emulator 应有的内容
    NEEDS = (PACKAGE,)                   # psl-local 里要有的包

    def __init__(self, args):
        self.args = args
        self.backend = args.backend
        self.render = not args.no_render
        self.eye_size = args.eye_size
        self.keep = args.keep
        self.stamp = time.strftime("%Y%m%d-%H%M%S")
        self.run_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-simtest"
        C.LOGS.mkdir(parents=True, exist_ok=True)
        self.log = C.LOGS / ("simtest-%s.log" % self.stamp)
        self.out = C.OUT / "simtest" / self.run_id
        self.results: List[Dict] = []
        self.info: Dict[str, object] = {}
        self.started = False
        self._home = str(Path.home())
        self._target = None

    # ------------------------------------------------------------ 日志和子进程
    def write(self, text: str) -> None:
        with open(self.log, "a", encoding="utf-8") as f:
            dc = os.environ.get("DOCKER_CONFIG")
            if dc:
                text = text.replace(dc, "<DOCKER_CONFIG>")
            f.write(text.replace(self._home, "~"))

    def _logged(self, label: str, out: str, err: str, rc: int, dt: float) -> None:
        self.write("\n$ %s\n" % label)
        for name, s in (("stdout", out), ("stderr", err)):
            self.write("----- %s%s -----\n%s%s" % (name, "" if s else "：空", s, "" if not s or s.endswith("\n") else "\n"))
        self.write("[退出码 %d，%.1fs]\n" % (rc, dt))

    def psl(self, *args, timeout: float = 3600, check: bool = True) -> Tuple[int, str, str]:
        """运行 `bin/psl …`（环境里 PSL_TARGET=emu:simtest）。check 时非零退出码抛 PslError。"""
        sargs = [str(a) for a in args]
        env = dict(os.environ)
        env["PSL_TARGET"] = TARGET
        t0 = time.time()
        try:
            cp = subprocess.run(PSL + sargs, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                timeout=timeout, env=env, encoding="utf-8", errors="replace")
            out, err, rc = cp.stdout or "", cp.stderr or "", cp.returncode
        except subprocess.TimeoutExpired as e:
            dec = lambda b: b.decode("utf-8", "replace") if isinstance(b, bytes) else (b or "")
            out, err, rc = dec(e.stdout), dec(e.stderr) + "\n（simtest：%g 秒超时）\n" % timeout, 124
        self._logged("psl " + C.quote(sargs), out, err, rc, time.time() - t0)
        if check and rc != 0:
            raise C.PslError("psl %s 退出码 %d：%s" % (" ".join(sargs), rc, last_lines(out + "\n" + err, 6)))
        return rc, out, err

    def sim(self, *args, timeout: float = 1800) -> Tuple[int, str]:
        """宿主上运行 simulator 的 psl-sim（判定用的就是它）。返回 (退出码, 输出)。"""
        cmd = [sys.executable, "-B", str(PSL_SIM)] + [str(a) for a in args]
        t0 = time.time()
        try:
            cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                timeout=timeout, encoding="utf-8", errors="replace")
            out, rc = cp.stdout or "", cp.returncode
        except subprocess.TimeoutExpired as e:
            out, rc = (e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")), 124
        self._logged("psl-sim " + C.quote([str(a) for a in args]), out, "", rc, time.time() - t0)
        return rc, out

    @property
    def target(self):
        if self._target is None:
            from psl import target as T
            self._target = T.get(TARGET)
        return self._target

    def guest(self, remote: str, timeout: float = 600) -> Tuple[int, str]:
        """客体里执行一条命令（psl 用户的登录 shell）。返回 (退出码, stdout+stderr)。SSH 超时记成 124。"""
        t0 = time.time()
        try:
            cp = subprocess.run(self.target.ssh_cmd(remote), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=timeout, encoding="utf-8", errors="replace")
            out, rc = cp.stdout or "", cp.returncode
        except subprocess.TimeoutExpired as e:
            out, rc = (e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")), 124
        self._logged("guest: " + remote, out, "", rc, time.time() - t0)
        return rc, out

    def push(self, src: Path, name: str) -> None:
        """把宿主的目录 src 送到客体的 ~/simtest/<name>（tar 流经 SSH，同 psl deploy）。"""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            tf.add(str(src), arcname=name)
        remote = "mkdir -p ~/%s && rm -rf ~/%s/%s && tar -xf - -C ~/%s" % (GUEST_DIR, GUEST_DIR, name, GUEST_DIR)
        cp = subprocess.run(self.target.ssh_cmd(remote), input=buf.getvalue(), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=600)
        self._logged("push %s → guest:~/%s/%s（%d 字节）" % (C.rel(src), GUEST_DIR, name, buf.tell()),
                     cp.stdout.decode("utf-8", "replace"), "", cp.returncode, 0.0)
        if cp.returncode != 0:
            raise C.PslError("把 %s 送进客体失败：%s" % (name, last_lines(cp.stdout.decode("utf-8", "replace"))))

    def pull(self, name: str, dest: Path) -> bool:
        """把客体的 ~/simtest/<name>（目录）取回到 dest/<name>。取不到返回 False。"""
        remote = "tar -cf - -C ~/%s %s" % (GUEST_DIR, name)
        cp = subprocess.run(self.target.ssh_cmd(remote), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=900)
        self._logged("pull guest:~/%s/%s（%d 字节）" % (GUEST_DIR, name, len(cp.stdout)), "",
                     cp.stderr.decode("utf-8", "replace"), cp.returncode, 0.0)
        if cp.returncode != 0 or not cp.stdout:
            return False
        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(cp.stdout), mode="r") as tf:
            root = dest.resolve()
            for m in tf.getmembers():           # 只接受落在 dest 里的普通文件和目录
                p = (dest / m.name).resolve()
                if not (m.isfile() or m.isdir()) or (root not in p.parents and p != root):
                    raise C.PslError("客体送回的 tar 里有不该有的成员 %r" % m.name)
            tf.extractall(str(dest))
        return True

    # ------------------------------------------------------------ 结果
    def record(self, cid: str, status: str, detail: str, cmd: str = "", rc: Optional[int] = None) -> None:
        kind, where, title = next((c[1], c[2], c[3]) for c in CHECKS if c[0] == cid)
        self.results.append({"id": cid, "kind": kind, "where": where, "title": title, "status": status,
                             "detail": detail, "command": cmd, "rc": rc})
        line = "%-7s %-14s %s" % (status, cid, detail)
        print(line, flush=True)
        self.write("\n>>> %s  （%s）\n" % (line, title))

    def done(self, cid: str) -> bool:
        return any(r["id"] == cid for r in self.results)

    def passed(self, cid: str) -> bool:
        return any(r["id"] == cid and r["status"] == "PASS" for r in self.results)

    # ------------------------------------------------------------ 步骤
    def prepare(self) -> None:
        """前提、录制。缺前提抛 Missing。"""
        if not (C.DEVTOOLS / "local").is_dir():
            raise Missing("这份检出没有 local/（copro-sim、Monado 的包在里面）")
        if not PSL_SIM.is_file():
            raise Missing("没有 %s（simulator 模块不在 WORK 里）" % C.rel(PSL_SIM))
        from psl import devkit, emu
        if self.EMU_BACKEND not in emu.list_backends():
            raise Missing("没有后端 %s 的描述文件" % self.EMU_BACKEND)
        have = set(devkit.local_packages())
        lack = [p for p in self.NEEDS if p not in have]
        if lack:
            raise Missing("psl-local 里没有 %s：先 psl pkg build --all" % "、".join(lack))
        self.prepare_backend()
        scenario_path = resolve_scenario(self.args.scenario)
        self.out.mkdir(parents=True, exist_ok=True)
        scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
        changed = self.out / "scenario-changed.json"
        changed.write_text(json.dumps(changed_scenario(scenario), indent=1) + "\n", encoding="utf-8")
        room = self.out / "room.json"
        for what, cmd in (("room", ("room", room)),
                          ("record", ("record", room, scenario_path, self.out / "rec")),
                          ("record-changed", ("record", room, changed, self.out / "rec-changed")),
                          ("validate", ("validate", self.out / "rec", self.out / "rec-changed"))):
            rc, out = self.sim(*cmd)
            if rc != 0:
                raise C.PslError("生成录制失败（psl-sim %s，退出码 %d）：%s" % (what, rc, last_lines(out)))
        man = json.loads((self.out / "rec" / "manifest.json").read_text(encoding="utf-8"))
        man2 = json.loads((self.out / "rec-changed" / "manifest.json").read_text(encoding="utf-8"))
        if man["inputs_sha256"] == man2["inputs_sha256"]:
            raise C.PslError("改动版录制和原来的录制摘要相同：反向用例没有意义")
        self.info["recording"] = {"scenario": scenario_path.name, "frames": man["frames"],
                                  "advance": man["advance"], "inputs_sha256": man["inputs_sha256"],
                                  "changed_frames": man2["frames"], "changed_inputs_sha256": man2["inputs_sha256"]}
        C.info("simtest：录制 %s，%d 帧，inputs %s；改动版 %d 帧，inputs %s"
               % (scenario_path.stem, man["frames"], man["inputs_sha256"][:12], man2["frames"], man2["inputs_sha256"][:12]))

    def prepare_backend(self) -> None:
        """后端自己的前提（缺了抛 Missing）。"""

    def note_emu(self) -> None:
        """记下虚拟设备这次怎么跑的（psl emu 的运行方式：原生 QEMU 的二进制和加速方式，或 Docker 镜像）。"""
        from psl import emu
        try:
            self.info["emu"] = emu.model_identity(INSTANCE)
        except C.PslError as e:
            self.info["emu"] = {"problem": str(e)}

    def start(self) -> None:
        raise NotImplementedError

    def check_marker(self) -> None:
        rc, out = self.guest("timeout 300 systemctl is-system-running --wait; echo backend=$(cat /etc/psl/emulator)", 400)
        m = re.search(r"^backend=(.*)$", out, re.M)
        if not m or m.group(1).strip() != self.MARKER:
            raise C.PslError("%s 上的 /etc/psl/emulator 是 %r，不是 %r（连到了别的机器？）"
                             % (TARGET, m.group(1).strip() if m else "", self.MARKER))

    def replay_cmd(self, rec: str, run: str, extra: Sequence[str] = ()) -> str:
        opts = []
        if self.render:
            opts += ["--render", "--eye-size", self.eye_size, "--shot-every", "20"]
        opts += ["--timeout", str(REPLAY_TIMEOUT)] + list(extra)
        return "sudo psl-sim-replay %s ~/%s/%s ~/%s/runs/%s" % (" ".join(opts), GUEST_DIR, rec, GUEST_DIR, run)

    def guest_replay(self, cid: str, rec: str, run: str, extra: Sequence[str] = ()) -> Tuple[int, str]:
        cmd = self.replay_cmd(rec, run, extra)
        C.info("simtest：%s（客体里回放 %s → %s）……" % (cid, rec, run))
        rc, out = self.guest(cmd, timeout=REPLAY_TIMEOUT + 900)
        (self.out / "guest").mkdir(parents=True, exist_ok=True)
        (self.out / "guest" / ("replay-%s.log" % run)).write_text(out, encoding="utf-8")
        return rc, out

    def host_check(self, cid: str, args: Sequence, expect_rc: int = 0) -> None:
        kind = next(c[1] for c in CHECKS if c[0] == cid)
        rc, out = self.sim(*args)
        st, why = judge_rc(kind, rc, expect_rc if kind == "negative" else 1)
        tail = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip().startswith("=>")), "")
        first_fail = next((ln.strip() for ln in out.splitlines() if "FAIL" in ln and not ln.strip().startswith("=>")), "")
        bits = [why] + [b for b in (tail, first_fail[:200] if kind == "negative" or st == "FAIL" else "") if b]
        self.record(cid, st, "；".join(bits), "psl-sim " + " ".join(str(a) for a in args), rc)

    def not_run(self, ids: Sequence[str], why: str) -> None:
        for cid in ids:
            if not self.done(cid):
                self.record(cid, "NOT_RUN", why)

    def install(self) -> None:
        """装开发层和 psl-simulator，并保证客体里的本地包就是 psl-local 里的那一版。

        psl devkit install 是 `pacman -S --needed`：后端要的包里，作为依赖带进来的那些如果 rootfs 里已经预装了别的版本
        （stageA 的镜像预装了合成器构建的 monado-pico），依赖已经满足，pacman 不会换。旧的运行时不认识帧时钟，
        回放一定失败；所以这里逐个核对，版本不同的点名重装，装完还不同就停下。"""
        from psl import pkg
        self.psl("devkit", "install", "--extra", PACKAGE, timeout=1800)
        want = {n: e["version"] for n, e in pkg.read_repo().items() if n in LOCAL_RUNTIME_PACKAGES}
        stale = stale_packages(want, self.guest_versions(sorted(want)))
        if stale:
            C.info("simtest：客体里这些包不是 psl-local 的版本，点名重装：%s"
                   % "、".join("%s（客体 %s，psl-local %s）" % s for s in stale))
            self.info["reinstalled"] = [{"package": n, "guest_had": had, "psl_local": w} for n, had, w in stale]
            self.psl("pkg", "install", "--reinstall", *[s[0] for s in stale], timeout=1800)
            still = stale_packages(want, self.guest_versions(sorted(want)))
            if still:
                raise C.PslError("客体里的包换不成 psl-local 的版本：%s"
                                 % "、".join("%s（客体 %s，psl-local %s）" % s for s in still))
        self.collect_versions()

    def guest_versions(self, names: Sequence[str]) -> Dict[str, str]:
        rc, out = self.guest("pacman -Q %s 2>/dev/null; true" % " ".join(names))
        return parse_pacman_q(out)

    def collect_versions(self) -> None:
        rc, out = self.guest("pacman -Q %s 2>/dev/null; echo kernel $(uname -r); echo backend $(cat /etc/psl/emulator)"
                             % " ".join(GUEST_PACKAGES))
        self.info["guest"] = parse_pacman_q(out)

    def run_guest_part(self) -> None:
        raise NotImplementedError

    def judge_host_part(self) -> None:
        """宿主上的判定：只调用 simulator 的 psl-sim，看退出码。"""
        runs = self.out / "runs"
        rec, rec2 = self.out / "rec", self.out / "rec-changed"
        r1, r2, rc_ = runs / "run1", runs / "run2", runs / "run-changed"
        have12 = self.passed("replay-1") and self.passed("replay-2") and r1.is_dir() and r2.is_dir()
        if have12:
            self.host_check("validate", ("validate", r1, r2))
            self.host_check("check", ("check", rec, r1))
            self.host_check("compare", ("compare", r1, r2))
            if self.render:
                self.host_check("check-render", ("check-render", rec, r1))
            else:
                self.record("check-render", "SKIP", "--no-render：这次没有眼图")
        else:
            self.not_run(("validate", "check", "compare", "check-render"), "前面的回放没有成功，没有运行目录可比")
        if have12 and self.passed("replay-changed") and rc_.is_dir():
            self.host_check("neg-compare", ("compare", r1, rc_), expect_rc=1)
            self.host_check("neg-check", ("check", rec, rc_), expect_rc=1)
        else:
            self.not_run(("neg-compare", "neg-check"), "改动过的录制没有回放成功，反向用例没有东西可比")
        if self.passed("replay-1") and r1.is_dir():
            # 在副本上做：seal 成功时会改目录，这里要的是它拒绝
            tmp = self.out / "neg-seal-run"
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.copytree(str(r1), str(tmp))
            (tmp / "manifest.json").unlink()
            self.host_check("neg-seal", ("seal", tmp, rec2, "--backend", self.backend), expect_rc=1)
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            self.not_run(("neg-seal",), "第一次回放没有成功")

    def cleanup(self) -> None:
        if not self.started:
            return
        if self.keep:
            C.info("simtest：--keep，实例 %s 保持运行（psl emu stop --name %s；psl emu reset --name %s）"
                   % (INSTANCE, INSTANCE, INSTANCE))
            return
        from psl import emu
        try:
            tail = emu.serial_tail(INSTANCE, 30)
            if tail:
                self.write("\n----- 串口日志末尾 -----\n%s\n" % tail)
        except Exception:
            pass
        self.psl("emu", "stop", "--name", INSTANCE, timeout=600, check=False)
        self.psl("emu", "reset", "--name", INSTANCE, "--force", timeout=600, check=False)

    def save(self, result: str, first_fail: Optional[str], seconds: float, missing: str = "") -> None:
        rec = {
            "run_id": self.run_id, "kind": "simtest", "started": self.stamp, "seconds": round(seconds, 1),
            "result": result, "first_failure": first_fail, "missing": missing or None,
            "backend": self.backend, "emu_backend": self.EMU_BACKEND, "render": self.render, "eye_size": self.eye_size if self.render else None,
            "instance": INSTANCE, "ssh_port": ssh_port(),
            "host": {"python": platform.python_version(), "system": platform.system(), "machine": platform.machine()},
            "judge": "WORK/simulator/tools/psl-sim（validate、check、compare、check-render、seal）的退出码",
            "checks": self.results, "conclusion": CONCLUSION,
            "log": "logs/" + self.log.name,
            "repro": "psl simtest --backend %s --scenario %s%s" % (
                self.backend, self.args.scenario, "" if self.render else " --no-render"),
        }
        rec.update(self.info)
        self.out.mkdir(parents=True, exist_ok=True)
        C.save_json(self.out / "record.json", rec)


class CoproSimRun(Run):
    """默认后端：客体里的 copro-sim 回放录制。一次启动跑完全部回放（每次回放 psl-sim-replay 重启 copro-sim）。"""

    def start(self) -> None:
        self.started = True
        self.psl("emu", "start", "--fresh", "--name", INSTANCE, "--backend", self.EMU_BACKEND,
                 "--ssh-port", str(ssh_port()), timeout=1800)
        self.note_emu()
        self.check_marker()
        self.install()

    def run_guest_part(self) -> None:
        self.push(self.out / "rec", "rec")
        self.push(self.out / "rec-changed", "rec-changed")
        self.guest("rm -rf ~/%s/runs; mkdir -p ~/%s/runs" % (GUEST_DIR, GUEST_DIR))
        for cid, rec, run in (("replay-1", "rec", "run1"), ("replay-2", "rec", "run2"),
                              ("replay-changed", "rec-changed", "run-changed")):
            rc, out = self.guest_replay(cid, rec, run)
            st, why = judge_replay(rc, out)
            self.record(cid, st, why, self.replay_cmd(rec, run), rc)
        rc, out = self.guest_replay("neg-noclock", "rec", "run-noclock", ("--no-clock",))
        st, why = judge_noclock(rc, out)
        self.record("neg-noclock", st, why, self.replay_cmd("rec", "run-noclock", ("--no-clock",)), rc)
        # 收尾：环境文件没有留下，copro-sim 在运行而且不是带着录制起的（它的环境里没有 COPRO_SIM_REPLAY）
        rc, out = self.guest(
            "ls /run/psl-simulator/ 2>/dev/null | grep -c . ; systemctl is-active psl-copro-sim.service; "
            "sudo cat /proc/$(systemctl show -p MainPID --value psl-copro-sim.service)/environ 2>/dev/null "
            "| tr '\\0' '\\n' | grep -c '^COPRO_SIM_REPLAY=' ; true")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        ok = len(lines) >= 3 and lines[0] == "0" and lines[1] == "active" and lines[2] == "0"
        self.record("restore", "PASS" if ok else "FAIL",
                    "环境文件 %s 个，psl-copro-sim.service %s，进程环境里的 COPRO_SIM_REPLAY %s 个"
                    % tuple((lines + ["?", "?", "?"])[:3]), "", rc)
        if not self.pull("runs", self.out):
            C.warn("运行目录取不回来")
        for name in ("run1", "run2", "run-changed", "run-noclock"):     # Monado 的日志在运行目录旁边
            src = self.out / "runs" / (name + ".monado.log")
            if src.is_file():
                shutil.move(str(src), str(self.out / "guest" / ("monado-%s.log" % name)))


def make_run(args) -> Run:
    if args.backend == "copro-sim":
        return CoproSimRun(args)
    from psl import simtest_vivian
    return simtest_vivian.VivianRun(args)


def cmd_simtest(args) -> int:
    if args.list:
        for cid, kind, where, title in CHECKS:
            print("%-15s %-9s %-6s %s" % (cid, "正向" if kind == "positive" else "反向", where, title))
        return 0
    if not re.match(r"^[1-9][0-9]{1,4}x[1-9][0-9]{1,4}$", args.eye_size):
        C.die("--eye-size 要写成 宽x高，例如 222x480", 2)
    r = make_run(args)
    t0 = time.time()
    r.write("psl simtest  %s  backend=%s render=%s eye=%s scenario=%s keep=%s  Python %s  %s %s  实例 %s（SSH 端口 %d）\n" % (
        time.strftime("%Y-%m-%d %H:%M:%S"), r.backend, r.render, r.eye_size, args.scenario, r.keep,
        platform.python_version(), platform.system(), platform.machine(), INSTANCE, ssh_port()))
    missing = ""
    error = ""
    try:
        try:
            r.prepare()
        except Missing as e:
            missing = str(e)
        if not missing:
            try:
                C.info("simtest：启动虚拟设备 %s（后端 %s）并安装 %s……" % (INSTANCE, r.backend, PACKAGE))
                r.start()
                r.run_guest_part()
            except C.PslError as e:
                error = str(e)
                r.write("\n!!! %s\n" % error)
                C.error("simtest：%s" % error)
            r.not_run([c for c in CHECK_IDS if CHECKS[CHECK_IDS.index(c)][2] == "guest"],
                      "没有走到这一步" + ("：" + error.splitlines()[0][:200] if error else ""))
            r.judge_host_part()
    finally:
        try:
            r.cleanup()
        finally:
            order = {cid: i for i, cid in enumerate(CHECK_IDS)}
            r.results.sort(key=lambda x: order[x["id"]])
            result, first = ("SKIP", None) if missing else summarize(r.results)
            r.save(result, first, time.time() - t0, missing)
    n = {s: sum(1 for x in r.results if x["status"] == s) for s in ("PASS", "FAIL", "SKIP", "NOT_RUN")}
    if missing:
        line = "simtest：SKIP，没有执行：%s" % missing
    else:
        line = "simtest：%s  %d 通过、%d 失败、%d 跳过、%d 没有执行；%.0f 秒%s" % (
            result, n["PASS"], n["FAIL"], n["SKIP"], n["NOT_RUN"], time.time() - t0,
            ("；第一处失败 %s" % first) if first else "")
    print(line, flush=True)
    print("日志 %s；结果 %s" % (C.rel(r.log), C.rel(r.out / "record.json")), flush=True)
    r.write("\n%s\n" % line)
    return 3 if missing else (0 if result == "PASS" else 1)


def register(sub) -> None:
    p = sub.add_parser(
        "simtest", help="在虚拟设备里回放一段录制、运行房间应用、比较两次回放（M4；判定用 simulator 的 psl-sim）",
        description="在自己的虚拟设备实例 %s（SSH 端口 %d）里回放一段录制：同一段两次、改动过的一次、不开帧时钟一次；"
                    "运行目录取回宿主，用 WORK/simulator/tools/psl-sim 判定。%d 项检查里 4 项是必须被检出的反向用例。"
                    "结束时删除实例（--keep 保留）。结果在 out/simtest/<run_id>/record.json。"
                    % (INSTANCE, ssh_port(), len(CHECKS)))
    p.add_argument("--backend", choices=BACKENDS, default="copro-sim",
                   help="回放录制的后端：copro-sim（默认，客体里的模拟协处理器）或 vivian-qemu（QEMU 里的 Vivian 模型，每次回放重启一次）")
    p.add_argument("--scenario", default=DEFAULT_SCENARIO, metavar="名字|文件",
                   help="simulator/scenarios/ 里的场景名或一个 .json 文件（默认 %s）" % DEFAULT_SCENARIO)
    p.add_argument("--no-render", action="store_true", help="房间应用不带渲染（快；观察流和事件流与带渲染时相同，不做眼图检查）")
    p.add_argument("--eye-size", default=DEFAULT_EYE_SIZE, metavar="WxH", help="带渲染时每只眼的尺寸（默认 %s）" % DEFAULT_EYE_SIZE)
    p.add_argument("--keep", action="store_true", help="结束后让实例 %s 继续运行，不删除" % INSTANCE)
    p.add_argument("--list", action="store_true", help="列出检查项，不运行")
    p.set_defaults(func=cmd_simtest)
