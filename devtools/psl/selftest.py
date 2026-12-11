"""psl selftest：端到端自测（DESIGN.md §7）。每一步都调用真实的 `bin/psl …` 子进程，判据写在步骤里。

完整流程（18 步）：单元测试 → doctor → SDK → 交叉工具链 → 目标包 → 新建并编译项目 → 启动模拟器 → 装开发层
→ 部署并运行 OpenXR 样例（读到模拟协处理器经 Monado 给出的位姿）→ 日志 → gdb → copro-cli → strace
→ 服务打包部署（psl new systemd-service → psl deploy --pkg，再部署一次确认服务重启）→ trace（模拟器内预期不可用）
→ 刷写硬禁用 → 镜像信息/校验 → 关闭并删除模拟器。全部输出写进 logs/selftest-<时间>.log（每条命令的 stdout、
stderr 分开记录：stdout 的约定，例如 psl sdk build 只输出镜像名、psl build 只输出安装目录，也是判据）。

自测用自己的模拟器实例 selftest（SSH 端口 2252，目标 emu:selftest），不碰用户的 emu:default：每个子进程的环境里
都是 PSL_TARGET=emu:selftest。emu 步骤 `psl emu start --fresh --name selftest`；stop 步骤关机后
`psl emu reset --name selftest --force`，不留覆盖层。某一步失败、没走到 stop 时（没给 --keep-going）结束前同样删除
这个实例（删除前把串口日志末尾写进日志）；--keep 时一律保留。

与具体后端有关的判据（Monado 选中哪个驱动、协处理器服务名、轨迹高度……）不写在这里，而是来自自测实例
后端描述文件的 "selftest" 字段（copro-sim 后端的描述在 local/emu/backends/，因为这些判据依赖逆向得来的知识）。
没有这些字段的后端（例如公开的 none 后端）只做通用检查，相关步骤记为 SKIP。没有 local/ 的检出只构建、检查
公开的包。
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from psl import common as C

PSL = [sys.executable, str(C.DEVTOOLS / "bin" / "psl")]
SAMPLE = C.DEVTOOLS / "samples" / "openxr-hello"
SERVICE_TEMPLATE = C.DEVTOOLS / "templates" / "systemd-service"
EMU_INSTANCE = "selftest"                  # 自测专用的模拟器实例：不碰用户的 default
def _selftest_port() -> int:
    """自测实例的 SSH 端口：默认 2252（default 实例默认 2242），被占用时可以用 PSL_SELFTEST_SSH_PORT 换一个。"""
    raw = (os.environ.get("PSL_SELFTEST_SSH_PORT") or "").strip()
    if raw.isdigit() and 1 <= int(raw) <= 65535:
        return int(raw)
    return 2252


EMU_SSH_PORT = _selftest_port()
SELFTEST_TARGET = "emu:" + EMU_INSTANCE     # 每个子进程的 PSL_TARGET
SERVICE_NAME = "psl-selftest-svc"           # service 步骤生成、部署、最后删掉的服务项目
FALLBACK_PACKAGE_DIRS = ("pkgs/psl-devkit", "local/pkgs/pico-copro", "local/pkgs/psl-copro-sim",
                         "local/pkgs/monado-pico", "pkgs/psl-emu-guest", "local/pkgs/psl-emu-copro")
NUM = r"(-?[0-9]+(?:\.[0-9]+)?)"
POSE_RE = re.compile(r"^POSE frame=(\d+) t=(\d+) flags=0x([0-9a-fA-F]+) pos=%s,%s,%s quat=%s,%s,%s,%s\s*$"
                     % ((NUM,) * 7))
CHECK_RE = re.compile(r"^CHECK PASS frames=(\d+)/(\d+) tracked=(\d+) \((\d+)%\) moved=([0-9.]+) m", re.M)
SYSTEM_RE = re.compile(r"^SYSTEM .*?name=(.*)$", re.M)
SDK_REF_RE = re.compile(r"^%s:[0-9a-f]{12}$" % re.escape(C.SDK_REPO))
RUN_FRAMES = 150
# psl pkg build 写到 stderr 的日志行（pkg.build_one）：s_pkgs 按它们计数，单元测试核对 pkg.py 里还有这些字样
PKG_LOG_BUILT = "已加入 psl-local："               # 每个这次构建并发布的包一行
PKG_LOG_VERIFIED = "重新构建并通过了 check()"      # 输入没变、补跑了 check() 的 PKGBUILD
PKG_LOG_KEPT = "输入没变（"                        # 输入没变、沿用 psl-local 里的包的 PKGBUILD


class StepFail(Exception):
    pass


class Skip(Exception):
    pass


def need(cond: bool, msg: str) -> None:
    if not cond:
        raise StepFail(msg)


def _tail(s: str, n: int = 12) -> str:
    lines = [l for l in s.strip().splitlines() if l.strip()]
    return "\n      " + "\n      ".join(lines[-n:]) if lines else ""


def _both(out: str, err: str) -> str:
    """stdout 在前、stderr 在后：判据要两者都看时的检索范围，也是失败时取末尾几行的来源。"""
    if out and err and not out.endswith("\n"):
        out += "\n"
    return out + err


def _err_tail(err: str, n: int = 8) -> str:
    return ("\n      （stderr 末尾）" + _tail(err, n)) if err.strip() else ""


def _decode(b) -> str:
    if isinstance(b, bytes):
        return b.decode("utf-8", "replace")
    return b or ""


def streams_for_log(out: str, err: str) -> str:
    """日志里的一条命令输出：先 stdout 再 stderr，各有标记（空的也标明）。"""
    parts = []
    for label, s in (("stdout", out), ("stderr", err)):
        if s:
            parts.append("----- %s -----\n%s%s" % (label, s, "" if s.endswith("\n") else "\n"))
        else:
            parts.append("----- %s：空 -----\n" % label)
    return "".join(parts)


def psl_env() -> Dict[str, str]:
    """自测子进程的环境：目标固定为自测实例（不受用户的 PSL_TARGET、默认目标影响，也不会改动它们）。"""
    env = dict(os.environ)
    env["PSL_TARGET"] = SELFTEST_TARGET
    return env


def package_dirs() -> List[str]:
    """标准包的目录（相对 devtools，按依赖顺序），只留这份检出里有 PKGBUILD 的：没有 local/ 的检出只有公开包。"""
    try:
        from psl import pkg
        dirs = list(pkg.STANDARD_DIRS)
    except Exception:                       # pkg 模块坏了也要能报告清楚
        dirs = list(FALLBACK_PACKAGE_DIRS)
    return [d for d in dirs if (C.DEVTOOLS / d / "PKGBUILD").is_file()]


# ---------------------------------------------------------------- 纯函数（有单元测试）
def parse_poses(out: str) -> List[Tuple[int, int, int, Tuple[float, float, float]]]:
    """POSE 行 → [(frame, t_ns, flags, (x, y, z))]。"""
    res = []
    for line in out.splitlines():
        m = POSE_RE.match(line.strip())
        if m:
            res.append((int(m.group(1)), int(m.group(2)), int(m.group(3), 16),
                        (float(m.group(4)), float(m.group(5)), float(m.group(6)))))
    return res


def analyze_run(out: str, rc: int, expect: Dict, min_frames: int) -> str:
    """判定 `psl run samples/openxr-hello -- --check …` 的 stdout；不通过时抛 StepFail，通过时返回摘要。"""
    need(rc == 0, "openxr-hello 退出码 %d：%s" % (rc, _tail(out)))
    chk = CHECK_RE.search(out)
    need(chk is not None, "没有 CHECK PASS 行：" + _tail(out))
    poses = parse_poses(out)
    need(len(poses) >= min_frames, "只读到 %d 帧位姿（要求 ≥ %d）" % (len(poses), min_frames))
    ts = [p[1] for p in poses]
    need(all(b > a for a, b in zip(ts, ts[1:])), "位姿时间戳不是严格递增")
    tracked = [p for p in poses if p[2] & 0xF == 0xF]          # 位置/姿态 VALID + TRACKED
    need(len(tracked) >= 0.8 * len(poses), "VALID+TRACKED 只有 %d/%d" % (len(tracked), len(poses)))
    moved = float(chk.group(5))
    need(moved > 0.01, "头部几乎没动（moved=%.4f m）" % moved)
    parts = ["%d 帧位姿，%d 帧 VALID+TRACKED，移动 %.3f m" % (len(poses), len(tracked), moved)]
    sysm = SYSTEM_RE.search(out)
    sysname = sysm.group(1).strip() if sysm else ""
    if expect.get("system_name_regex"):
        need(re.search(expect["system_name_regex"], sysname) is not None,
             "OpenXR 系统名 %r 不匹配后端要求的 %r" % (sysname, expect["system_name_regex"]))
    if expect.get("mean_y_range"):
        lo, hi = expect["mean_y_range"]
        ys = [p[3][1] for p in tracked]
        mean_y = sum(ys) / len(ys)
        need(lo < mean_y < hi, "STAGE 空间里平均高度 %.3f m，不在后端轨迹的 (%.2f, %.2f) 内" % (mean_y, lo, hi))
        parts.append("平均高度 %.2f m" % mean_y)
    if sysname:
        parts.append("系统：" + sysname)
    return "，".join(parts)


def unit_states(status_out: str) -> Dict[str, str]:
    """devkit status 的 `  unit X: s` / `  user-unit X: s` 行 → {"unit X": s, "user-unit X": s}。"""
    res = {}
    for line in status_out.splitlines():
        m = re.match(r"^\s*(unit|user-unit) (\S+): (\S*)\s*$", line)
        if m:
            res["%s %s" % (m.group(1), m.group(2))] = m.group(3)
    return res


def parse_sdk_ref(stdout: str) -> str:
    """psl sdk build 的 stdout 必须正好是一行镜像名 psl-sdk:<锁哈希前 12 位>（日志都在 stderr）。返回镜像名。"""
    lines = stdout.splitlines()
    need(len(lines) == 1 and SDK_REF_RE.match(lines[0]) is not None,
         "psl sdk build 的 stdout 应只有一行镜像名 %s:<12 位十六进制>，实际是 %r" % (C.SDK_REPO, stdout[-300:]))
    return lines[0]


def check_build_stdout(stdout: str, install_dir) -> None:
    """psl build 的 stdout 必须正好是安装目录这一行（编译输出都在 stderr）。"""
    need(stdout == "%s\n" % install_dir,
         "psl build 的 stdout 应只有安装目录 %s 这一行，实际是 %r" % (install_dir, stdout[-300:]))


def count_pkg_build(log: str) -> Tuple[int, int, int]:
    """psl pkg build 的 stderr → (这次构建并发布的包, 输入没变、补跑了 check() 的 PKGBUILD, 输入没变沿用的 PKGBUILD)。"""
    return log.count(PKG_LOG_BUILT), log.count(PKG_LOG_VERIFIED), log.count(PKG_LOG_KEPT)


def judge_trace(rc: int, text: str) -> str:
    """psl trace record 的判定：0 = 录到了；3 而且明确说是内核没有 ftrace/tracefs = 预期内的限制（QEMU 测试内核）。
    其它都算失败：2 = 目标上没有 trace-cmd，255 = 连不上目标……"""
    if rc == 0:
        return "trace-cmd 录制成功"
    if rc == 3 and re.search(r"ftrace|tracefs", text):
        return "预期内的限制：QEMU 测试内核没有 ftrace，psl trace 给出明确提示（退出码 3）"
    raise StepFail("psl trace record 退出码 %d%s：%s"
                   % (rc, "，但没有说是内核缺 ftrace/tracefs" if rc == 3 else "", _tail(text)))


def parse_service_state(out: str) -> Tuple[str, str]:
    """`echo state=…; echo pid=…`（systemctl is-active、systemctl show -p MainPID --value）→ (状态, MainPID)。"""
    st = re.search(r"^state=(\S*)\s*$", out, re.M)
    pid = re.search(r"^pid=(\S*)\s*$", out, re.M)
    return (st.group(1) if st else ""), (pid.group(1) if pid else "")


# ---------------------------------------------------------------- 上下文
class Ctx:
    def __init__(self, log: Path, quick: bool, keep: bool):
        self.log = log
        self.quick = quick
        self.keep = keep
        (C.OUT / "tmp").mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="selftest-", dir=str(C.OUT / "tmp")))
        self.notes: List[str] = []
        self._backend: Optional[Dict] = None
        self._home = str(Path.home())
        self.emu_started = False            # 这次运行启动过（或试过启动）自测实例
        self.emu_removed = False            # stop 步骤已经关机并删除了它
        try:                                # 运行前登记里的默认目标：自测结束后保持原样
            from psl import target as T
            self.orig_default = T.registry_default()
        except Exception:
            self.orig_default = None

    def write(self, text: str) -> None:
        with open(self.log, "a") as f:
            f.write(text.replace(self._home, "~"))

    def psl(self, *args, timeout: float = 3600, check_rc: Optional[int] = 0, stderr: bool = False):
        """运行 `bin/psl …`（环境里 PSL_TARGET=emu:selftest）。stdout、stderr 分开收集，日志里先 stdout 后 stderr、
        各有标记。返回 (退出码, stdout)；stderr=True 时返回 (退出码, stdout, stderr)。
        check_rc 不是 None 而退出码不同时抛 StepFail（附 stdout、stderr 的末尾几行）。"""
        sargs = [str(a) for a in args]
        self.write("\n$ psl %s\n" % C.quote(sargs))
        t0 = time.time()
        try:
            cp = subprocess.run(PSL + sargs, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                timeout=timeout, env=psl_env(), encoding="utf-8", errors="replace")
            out, err, rc = cp.stdout or "", cp.stderr or "", cp.returncode
        except subprocess.TimeoutExpired as e:
            out, err, rc = _decode(e.stdout), _decode(e.stderr), 124
            err += "%s（selftest：%g 秒超时，结束了 psl）\n" % ("" if not err or err.endswith("\n") else "\n", timeout)
        self.write(streams_for_log(out, err))
        self.write("[退出码 %d，%.1fs]\n" % (rc, time.time() - t0))
        if check_rc is not None and rc != check_rc:
            raise StepFail("psl %s 退出码 %d（期望 %d）：%s" % (" ".join(sargs), rc, check_rc, _tail(_both(out, err))))
        return (rc, out, err) if stderr else (rc, out)

    @property
    def backend(self) -> Dict:
        if self._backend is None:
            from psl import emu
            try:
                self._backend = emu.current_backend(EMU_INSTANCE) or {}
            except C.PslError:
                self._backend = {}
        return self._backend

    def expect(self) -> Dict:
        return dict(self.backend.get("selftest") or {})


# ---------------------------------------------------------------- 步骤
def s_unit(c: Ctx) -> str:
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(C.DEVTOOLS / "tests" / "unit")]
    c.write("\n$ %s\n" % C.quote(cmd))
    cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(C.DEVTOOLS), env=psl_env(),
                        encoding="utf-8", errors="replace")
    c.write(cp.stdout)
    need(cp.returncode == 0, "单元测试失败：" + _tail(cp.stdout))
    m = re.search(r"Ran (\d+) tests?", cp.stdout)
    return "%s 个单元测试通过（Python %s）" % (m.group(1) if m else "?", platform.python_version())


def s_doctor(c: Ctx) -> str:
    rc, out, err = c.psl("doctor", check_rc=None, stderr=True)
    fails = [l.strip() for l in out.splitlines() if l.startswith("FAIL")]
    need(rc == 0, "doctor 退出码 %d：%s" % (rc, ("\n      " + "\n      ".join(fails)) if fails else _tail(_both(out, err))))
    lines = out.strip().splitlines()
    need(bool(lines), "psl doctor 的 stdout 是空的" + _err_tail(err))
    return lines[-1]


def s_sdk(c: Ctx) -> str:
    _, ref = c.psl("sdk", "build", timeout=7200)
    image = parse_sdk_ref(ref)
    c.psl("sdk", "info")                                   # 退出码 0 = 与锁、配方一致
    _, out = c.psl("sdk", "run", "--", "sh", "-c",
                   "printf 'int main(void){return 0;}\\n' > /tmp/a.c && cc -g -o /tmp/a /tmp/a.c "
                   "&& readelf -h /tmp/a | grep -E 'Class|Machine'")
    need("AArch64" in out and "ELF64" in out, "SDK 里编出的不是 aarch64 ELF64：" + _tail(out))
    return "%s（stdout 只有镜像名）与锁一致；cc → ELF64 AArch64" % image


def s_cross(c: Ctx) -> str:
    """真交叉模式：clang --target=aarch64-unknown-linux-gnu --sysroot=<最小 sysroot>（CMake 工具链文件、env.sh、
    Meson 交叉文件），产物能运行。在一次性 SDK 容器里做（clang/lld 只装进这个容器）。"""
    script = C.DEVTOOLS / "sdk" / "tests" / "cross-test.sh"
    if not script.is_file():
        raise Skip("没有 sdk/tests/cross-test.sh")
    _, out, err = c.psl("sdk", "run", "--root", "-w", str(script.parent), "--", "bash", script.name, timeout=1800,
                        stderr=True)
    text = _both(out, err)
    need(re.search(r"交叉模式自测通过", text) is not None and "AArch64" in text, "交叉模式自测没有通过：" + _tail(text))
    return "clang --target + --sysroot 交叉编译（CMake / env.sh / Meson 三条路径）产物为 AArch64 且能运行"


def s_pkgs(c: Ctx) -> str:
    dirs = package_dirs()
    need(bool(dirs), "这份检出里没有任何标准包的 PKGBUILD")
    names = [Path(d).name for d in dirs]
    scope = "" if (C.DEVTOOLS / "local").is_dir() else "（没有 local/：只有公开包）"
    from psl import devkit
    have = set(devkit.local_packages())
    if c.quick and all(n in have for n in names):
        _, out, err = c.psl("pkg", "list", stderr=True)
        text = _both(out, err)
        need("MISMATCH" not in text and "MISSING" not in text, "psl-local 里有校验不符的包：" + _tail(text))
        return "复用已有的 %d 个包（--quick）%s" % (len(names), scope)
    _, _, berr = c.psl("pkg", "build", *[str(C.DEVTOOLS / d) for d in dirs], timeout=7200, stderr=True)
    built, verified, kept = count_pkg_build(berr)
    _, out, err = c.psl("pkg", "list", stderr=True)         # 退出码 0 = 每个包文件的 sha256 与数据库一致
    missing = [n for n in names if not re.search(r"(^|\s)%s(\s|$)" % re.escape(n), out, re.M)]
    need(not missing, "psl-local 里缺少 %s" % missing)
    text = _both(out, err)
    need("MISMATCH" not in text and "MISSING" not in text, "psl-local 里有校验不符的包：" + _tail(text))
    return "%d 个包在 psl-local 里、sha256 一致（这次构建并跑过 check() 的 %d 个，补跑 check() 的 %d 个，" \
           "输入没变沿用的 %d 个）：%s%s" % (len(names), built, verified, kept, " ".join(names), scope)


def s_new_build(c: Ctx) -> str:
    from psl import project
    proj = c.tmp / "st-hello"
    c.psl("new", "openxr-app", "st-hello", "--dir", str(c.tmp))
    need((proj / "psl.json").exists(), "psl new 没有生成 psl.json")
    _, out = c.psl("build", str(proj), timeout=1800)
    check_build_stdout(out, project.load_project(str(proj))["install_dir"])
    _, out = c.psl("build", str(SAMPLE), timeout=1800)
    p = project.load_project(str(SAMPLE))
    need(Path(p["run_path"]).is_file(), "没有生成 %s" % p["run_path"])
    check_build_stdout(out, p["install_dir"])
    return "psl new + psl build（新项目 st-hello 和 samples/openxr-hello，%s；stdout 只有安装目录）" \
           % p.get("build_type", "Debug")


def _others_running() -> List[str]:
    """除自测实例外正在运行的模拟器实例（两个 TCG 模拟器同时跑，内存和 CPU 都翻倍）。"""
    try:
        from psl import emu
        d = emu.STATE_ROOT
        names = sorted(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("_")) if d.is_dir() else []
        return [n for n in names if n != EMU_INSTANCE and emu.is_running(n)]
    except Exception:                        # 只是提示，不影响自测
        return []


def restore_user_default(c: Ctx) -> None:
    """自测实例登记时可能接手了缺失/悬空的默认目标：设回运行前的样子（自测不改变用户的默认目标）。"""
    try:
        from psl import target as T
        orig = getattr(c, "orig_default", None)
        if orig != SELFTEST_TARGET and T.registry_default() != orig:
            T.restore_default(orig)
    except Exception as e:                   # 登记文件读写失败也不影响自测结论
        c.write("（恢复默认目标失败：%s）\n" % e)


def s_emu_start(c: Ctx) -> str:
    others = _others_running()
    if others:
        msg = "另有模拟器实例在运行（%s）：自测再起一个 2 GiB 的 TCG 模拟器，内存和 CPU 都会翻倍" % ", ".join(others)
        C.warn(msg)
        c.notes.append(msg)
    c.emu_started = True                     # 先记下：start 中途失败也要清理
    try:
        c.psl("emu", "start", "--fresh", "--name", EMU_INSTANCE, "--ssh-port", str(EMU_SSH_PORT), timeout=1800)
    finally:
        restore_user_default(c)
    c._backend = None
    _, out, err = c.psl("shell", "--",
                        "timeout 300 systemctl is-system-running --wait; systemctl --failed --no-legend --plain; "
                        "echo kernel=$(uname -r); echo backend=$(cat /etc/psl/emulator)", check_rc=None, stderr=True)
    state = out.strip().splitlines()[0].strip() if out.strip() else ""
    need(state in ("running", "degraded"), "系统状态 %r：%s" % (state, _tail(_both(out, err))))
    failed = [l.split()[0] for l in out.splitlines() if re.search(r"\.(service|mount|socket|timer)\s", l + " ")
              and not l.startswith(("kernel=", "backend="))]
    bad = [u for u in failed if u.startswith("psl-")]
    need(not bad, "有 PSL 单元失败：%s" % bad)
    be = c.backend
    marker = be.get("guest_marker") or be.get("name")
    if marker:                               # 确认连到的正是刚启动的自测实例
        m = re.search(r"^backend=(.*)$", out, re.M)
        got = m.group(1).strip() if m else ""
        need(got == marker, "%s 上的 /etc/psl/emulator 是 %r，不是自测实例后端的 %r（连到了别的机器？）"
             % (SELFTEST_TARGET, got, marker))
    if failed:
        c.notes.append("模拟器里失败的非 PSL 单元：%s" % " ".join(failed))
    return "%s（SSH 端口 %d）可用，systemd %s，后端 %s%s" % (
        SELFTEST_TARGET, EMU_SSH_PORT, state, be.get("name", "?"),
        ("（失败的非 PSL 单元 %d 个）" % len(failed)) if failed else "")


def s_devkit(c: Ctx) -> str:
    c.psl("devkit", "install", timeout=3600)               # 后端要求的单元起不来时退出码非 0
    _, out = c.psl("devkit", "status")
    st = unit_states(out)
    be = c.backend
    want = ["unit " + u for u in be.get("guest_units") or []] + ["user-unit " + u for u in be.get("guest_user_units") or []]
    bad = ["%s=%s" % (w, st.get(w, "?")) for w in want if st.get(w) != "active"]
    need(not bad, "后端要求的单元没有运行：%s%s" % (", ".join(bad), _tail(out)))
    pk = ", ".join(["psl-devkit"] + list(be.get("guest_packages") or []))
    return "已装 %s；运行中：%s" % (pk, ", ".join(w.split(" ", 1)[1] for w in want) or "（后端不要求服务）")


def s_run(c: Ctx) -> str:
    if not c.expect():
        raise Skip("当前后端 %s 没有 OpenXR 运行时（只有带 selftest 判据的后端才跑位姿检查）" % c.backend.get("name", "?"))
    rc, out, err = c.psl("run", str(SAMPLE), "--no-build", "--", "--frames", str(RUN_FRAMES), "--check",
                         "--space", "stage", check_rc=None, timeout=900, stderr=True)
    try:
        return analyze_run(out, rc, c.expect(), min_frames=int(RUN_FRAMES * 2 / 3))   # 位姿等都在应用的 stdout
    except StepFail as e:
        raise StepFail("%s%s" % (e, _err_tail(err)))


def s_logs(c: Ctx) -> str:
    parts = []
    _, out, err = c.psl("logs", "-n", "30", stderr=True)  # journal 在 stdout
    need(len(out.strip().splitlines()) >= 5, "系统 journal 读不到：" + _tail(_both(out, err)))
    parts.append("journal 可读")
    for spec in c.expect().get("logs") or []:
        args = list(spec["args"])
        _, o, e = c.psl("logs", *args, "-n", "3000", stderr=True)
        need(re.search(spec["regex"], o) is not None,
             "psl logs %s 里没有 /%s/：%s" % (" ".join(args), spec["regex"], _tail(_both(o, e))))
        parts.append("%s 含 /%s/" % (" ".join(args), spec["regex"]))
    _, ser, e = c.psl("logs", "--serial", "-n", "80", stderr=True)
    need(re.search(r"systemd|login|psl-init|Linux version", ser) is not None, "串口日志为空或不可读：" + _tail(_both(ser, e)))
    parts.append("串口日志可读")
    return "；".join(parts)


def s_gdb(c: Ctx) -> str:
    if not c.expect():
        raise Skip("当前后端没有 OpenXR 运行时，样例程序起不来")
    _, out, err = c.psl("gdb", str(SAMPLE), "--no-build", "--no-deploy", "--batch", "-b", "locate_and_print",
                        "--", "--frames", "30", timeout=900, stderr=True)
    text = _both(out, err)                                  # gdb 的输出和 gdbserver 的转述两路都看
    need(re.search(r"Breakpoint 1, (0x[0-9a-f]+ in )?locate_and_print", text) is not None, "断点没有命中：" + _tail(text, 25))
    need(re.search(r"^#1 +(0x[0-9a-f]+ in )?(run_frame_loop|main) ", text, re.M) is not None, "没有回溯：" + _tail(text, 25))
    return "gdbserver（目标）+ gdb（SDK 容器）：断点 locate_and_print 命中，#1 回到 run_frame_loop"


def s_copro(c: Ctx) -> str:
    probe = c.expect().get("copro_probe")
    if not probe:
        raise Skip("当前后端 %s 没有协处理器" % c.backend.get("name", "?"))
    _, out, err = c.psl("copro", *probe["args"], timeout=300, stderr=True)
    need(re.search(probe["regex"], out) is not None,                 # copro-cli 的回答在 stdout
         "copro-cli 输出不符合 /%s/：%s" % (probe["regex"], _tail(_both(out, err))))
    return "copro-cli（经 copro-sim）回答了 %s 探测" % probe["args"][0]


def s_strace(c: Ctx) -> str:
    # 没有运行时的后端（公开的 none）上 run/gdb 步骤跳过了部署：这里让 psl strace 自己部署（不加 --no-deploy）
    nd = ["--no-deploy"] if c.expect() else []
    rc, out, err = c.psl("strace", str(SAMPLE), "--no-build", *nd, "--summary", "--", "--frames", "5",
                         timeout=900, check_rc=None, stderr=True)
    has_summary = "calls" in out or "syscall" in out          # strace -c 的统计表打印在 stdout
    if not c.expect():
        need(has_summary, "没有 strace 统计输出（退出码 %d）：%s" % (rc, _tail(_both(out, err))))
        return "strace -c 输出已取回（无运行时，应用退出码 %d）" % rc
    need(rc == 0, "strace 运行失败（%d）：%s" % (rc, _tail(_both(out, err))))
    need(has_summary, "没有 strace 统计输出：" + _tail(_both(out, err)))
    return "strace -f -c 输出已取回"


def _service_checks(c: Ctx, proj: Path, unit: str) -> str:
    def state() -> Tuple[str, str]:
        _, out, err = c.psl("shell", "--", 'echo "state=$(systemctl is-active %s)"; '
                            'echo "pid=$(systemctl show -p MainPID --value %s)"' % (unit, unit), check_rc=None, stderr=True)
        st, pid = parse_service_state(out)
        need(st == "active" and pid.isdigit() and pid != "0",
             "%s 没有在运行（is-active=%r，MainPID=%r）：%s" % (unit, st, pid, _tail(_both(out, err))))
        return st, pid

    c.psl("new", "systemd-service", SERVICE_NAME, "--dir", str(c.tmp))
    need((proj / "psl.json").is_file(), "psl new 没有生成 psl.json")
    c.psl("deploy", "--pkg", str(proj), timeout=1800)       # 打包 → pacman 安装 → enable + restart，不在运行时非 0
    _, pid1 = state()
    c.psl("deploy", "--pkg", str(proj), timeout=1800)       # 再部署一次：服务要重启，跑新装的文件
    _, pid2 = state()
    need(pid2 != pid1, "再次 psl deploy --pkg 之后 %s 的 MainPID 还是 %s：服务没有重启，跑的还是旧进程" % (unit, pid1))
    return "psl new systemd-service → psl deploy --pkg：%s active（MainPID %s）；再部署一次后重启（MainPID %s → %s）" \
           % (unit, pid1, pid1, pid2)


def _service_cleanup(c: Ctx, unit: str) -> List[str]:
    """撤销 service 步骤留下的东西：目标上停用并卸载，宿主上从 psl-local 删掉。返回没做成的事（写进备注）。"""
    problems = []
    rc, _ = c.psl("shell", "--", "sudo systemctl disable --now %s 2>/dev/null || true; "
                  "if pacman -Q %s >/dev/null 2>&1; then sudo pacman -R --noconfirm %s; fi"
                  % (unit, SERVICE_NAME, SERVICE_NAME), check_rc=None, timeout=300)
    if rc != 0:
        problems.append("目标上卸载 %s 失败（退出码 %d）：psl shell -t %s -- sudo pacman -R %s"
                        % (SERVICE_NAME, rc, SELFTEST_TARGET, SERVICE_NAME))
    from psl import pkg
    try:
        registered = SERVICE_NAME in pkg.read_repo()
    except C.PslError as e:
        registered = True
        c.write("（读不了 psl-local 的数据库：%s）\n" % e)
    if registered:
        rc, _ = c.psl("pkg", "remove", SERVICE_NAME, check_rc=None, timeout=600)
        if rc != 0:
            problems.append("没能从 psl-local 删除 %s（psl pkg remove 退出码 %d）：手动 psl pkg remove %s"
                            % (SERVICE_NAME, rc, SERVICE_NAME))
    return problems


def s_service(c: Ctx) -> str:
    """服务打包这条路（README §1、templates/systemd-service）：psl new systemd-service → psl deploy --pkg → 单元
    active；再 deploy 一次，MainPID 必须变（确实重启了，跑的是新装的文件）。结束时（失败也一样）在目标上停用并
    卸载，宿主上 psl pkg remove。"""
    if not (SERVICE_TEMPLATE / "psl.json").is_file():
        raise Skip("没有 templates/systemd-service")
    unit = SERVICE_NAME + ".service"
    try:
        return _service_checks(c, c.tmp / SERVICE_NAME, unit)
    finally:
        try:
            problems = _service_cleanup(c, unit)
        except Exception as e:                  # 清理出错不能盖住检查本身的结果
            problems = ["清理 %s 时出错：%s" % (SERVICE_NAME, e)]
        c.notes.extend(problems)


def s_trace(c: Ctx) -> str:
    dat = c.tmp / "trace.dat"                                # 不写进当前目录
    rc, out, err = c.psl("trace", "record", "-d", "1", "-o", str(dat), check_rc=None, timeout=300, stderr=True)
    detail = judge_trace(rc, _both(out, err))                # 不能录制的说明在 stderr
    if rc == 0:
        need(dat.is_file() and dat.stat().st_size > 0, "psl trace record 退出码 0，但没有取回 %s" % dat)
    return detail


def s_safety(c: Ctx) -> str:
    for args in (["image", "flash"], ["device", "unlock"], ["device", "recovery"]):
        rc, out, err = c.psl(*args, check_rc=None, stderr=True)
        need(rc == 3 and "硬禁用" in _both(out, err), "%s 没有被硬禁用（退出码 %d）" % (" ".join(args), rc))
    return "image flash / device unlock / device recovery 均硬禁用（退出码 3，不启动任何子进程）"


def s_image(c: Ctx) -> str:
    c.psl("image", "info")
    if c.quick:
        return "image info（--quick 跳过 sha256 全量校验）"
    rc, out, err = c.psl("image", "verify", timeout=900, check_rc=None, stderr=True)
    if rc != 0:                       # stageA 可能正在重建：等一会儿再校验一次
        time.sleep(60)
        rc, out, err = c.psl("image", "verify", timeout=900, check_rc=None, stderr=True)
    need(rc == 0 and out.count("PASS") >= 4, "校验不全（退出码 %d）：%s" % (rc, _tail(_both(out, err))))
    return "image info + verify（rootfs ext4/erofs、initramfs、内核的 sha256 与记录一致）"


def s_emu_stop(c: Ctx) -> str:
    if c.keep:
        raise Skip("--keep：自测实例 %s 保持运行" % EMU_INSTANCE)
    c.psl("emu", "stop", "--name", EMU_INSTANCE, timeout=600)
    try:
        c.psl("emu", "reset", "--name", EMU_INSTANCE, "--force", timeout=600)    # 不留覆盖层（约 0.7 GiB）
    finally:
        restore_user_default(c)
    c.emu_removed = True
    return "psl emu stop 关机；psl emu reset 删除了自测实例 %s（覆盖层、日志、目标 %s）" % (EMU_INSTANCE, SELFTEST_TARGET)


STEPS: List[Tuple[str, str, Callable[[Ctx], str]]] = [
    ("unit", "单元测试", s_unit),
    ("doctor", "宿主检查", s_doctor),
    ("sdk", "SDK 镜像", s_sdk),
    ("cross", "交叉工具链模式", s_cross),
    ("pkgs", "目标包", s_pkgs),
    ("build", "新建并编译项目", s_new_build),
    ("emu", "启动模拟器", s_emu_start),
    ("devkit", "安装开发层", s_devkit),
    ("run", "部署并运行 OpenXR 样例", s_run),
    ("logs", "日志", s_logs),
    ("gdb", "调试器", s_gdb),
    ("copro", "copro-cli", s_copro),
    ("strace", "strace", s_strace),
    ("service", "服务打包部署", s_service),
    ("trace", "trace-cmd", s_trace),
    ("safety", "刷写硬禁用", s_safety),
    ("image", "镜像信息/校验", s_image),
    ("stop", "关闭并删除模拟器", s_emu_stop),
]


def cleanup_emu(c: Ctx) -> None:
    """这次运行启动过自测实例、却没有由 stop 步骤删掉时（某步失败、--only/--skip/--from 跳过了 stop、Ctrl-C）：
    --keep 就留着并在备注里说明；否则把串口日志末尾写进日志，再停止并删除它。"""
    if not c.emu_started or c.emu_removed:
        return
    if c.keep:
        c.notes.append("自测实例 %s 仍在运行（--keep）：psl shell -t %s；用完后 psl emu reset --name %s"
                       % (EMU_INSTANCE, SELFTEST_TARGET, EMU_INSTANCE))
        return
    C.info("selftest：没有走到 stop 步骤，停止并删除自测实例 %s（--keep 可保留现场）……" % EMU_INSTANCE)
    c.write("\n==================== 清理：停止并删除自测实例 %s ====================\n" % EMU_INSTANCE)
    try:
        from psl import emu
        c.write("删除前的串口日志末尾：\n%s\n" % emu.serial_tail(EMU_INSTANCE, 80))
    except Exception as e:                      # 只是诊断信息
        c.write("（读不了串口日志：%s）\n" % e)
    try:
        rc, _ = c.psl("emu", "reset", "--name", EMU_INSTANCE, "--force", check_rc=None, timeout=600)
    except Exception as e:                      # 例如 psl 本身起不来：照样给出总结
        c.write("（psl emu reset 出错：%s）\n" % e)
        rc = -1
    restore_user_default(c)
    if rc == 0:
        c.notes.append("没有走到 stop 步骤：已停止并删除自测实例 %s（删除前的串口日志末尾在日志文件里；"
                       "--keep 可保留现场）" % EMU_INSTANCE)
    else:
        c.notes.append("没能删除自测实例 %s（退出码 %d）：手动 psl emu reset --name %s --force"
                       % (EMU_INSTANCE, rc, EMU_INSTANCE))


def cmd_selftest(args) -> int:
    C.LOGS.mkdir(parents=True, exist_ok=True)
    log = C.LOGS / ("selftest-%s.log" % time.strftime("%Y%m%d-%H%M%S"))
    names = [s[0] for s in STEPS]
    only = set(args.only or [])
    bad = [n for n in only | set(args.skip or []) if n not in names]
    if bad or (args.start and args.start not in names):
        C.die("未知步骤：%s（可选：%s）" % (bad or args.start, " ".join(names)), 2)
    c = Ctx(log, quick=args.quick, keep=args.keep)
    started = not args.start
    results = []
    c.write("psl selftest  %s  quick=%s keep=%s  Python %s  %s %s  实例 %s（%s，SSH 端口 %d）\n" % (
        time.strftime("%Y-%m-%d %H:%M:%S"), args.quick, args.keep, platform.python_version(),
        platform.system(), platform.machine(), EMU_INSTANCE, SELFTEST_TARGET, EMU_SSH_PORT))
    t_all = time.time()
    try:
        for name, title, fn in STEPS:
            if args.start and name == args.start:
                started = True
            if not started or (only and name not in only) or name in (args.skip or []):
                continue
            c.write("\n==================== %s（%s）====================\n" % (name, title))
            C.info("selftest：%s（%s）……" % (name, title))
            t0 = time.time()
            try:
                detail = fn(c)
                st = "PASS"
            except Skip as e:
                st, detail = "SKIP", str(e)
            except StepFail as e:
                st, detail = "FAIL", str(e)
            except C.PslError as e:
                st, detail = "FAIL", str(e)
            dt = time.time() - t0
            results.append((name, title, st, dt, detail))
            line = "%-4s %-7s %s %7.1fs  %s" % (st, name, C.pad(title, 24), dt, detail)
            print(line, flush=True)
            c.write("\n>>> " + line + "\n")
            if st == "FAIL" and not args.keep_going:
                break
    finally:
        try:
            cleanup_emu(c)                      # 失败时也不留下 2 GiB 的模拟器（除非 --keep）
        finally:
            shutil.rmtree(c.tmp, ignore_errors=True)
    nf = sum(1 for r in results if r[2] == "FAIL")
    summary = "\n结果：%d 步，PASS %d，FAIL %d，SKIP %d，用时 %.0fs\n日志：%s" % (
        len(results), sum(1 for r in results if r[2] == "PASS"), nf, sum(1 for r in results if r[2] == "SKIP"),
        time.time() - t_all, C.rel(log))
    for n in c.notes:
        summary += "\n备注：" + n
    print(summary)
    c.write("\n" + summary + "\n")
    return 1 if nf else 0


def register(sub) -> None:
    p = sub.add_parser("selftest", help="端到端自测：SDK → 包 → 模拟器 → 部署运行 → 日志 → gdb …",
                       description="端到端自测（%d 步：%s）。用自己的模拟器实例 %s（SSH 端口 %d，目标 %s），不碰 "
                                   "emu:default；结束时（某步失败时也一样）停止并删除这个实例，--keep 保留。"
                                   "日志写进 logs/selftest-<时间>.log。"
                                   % (len(STEPS), " ".join(s[0] for s in STEPS), EMU_INSTANCE, EMU_SSH_PORT,
                                      SELFTEST_TARGET))
    p.add_argument("--quick", action="store_true", help="复用已有的包、跳过镜像 sha256 全量校验")
    p.add_argument("--keep", action="store_true",
                   help="结束后（某步失败时也一样）让自测实例 %s 继续运行，不删除" % EMU_INSTANCE)
    p.add_argument("--keep-going", action="store_true", help="某步失败后继续后面的步骤")
    p.add_argument("--only", action="append", metavar="步骤", help="只跑指定步骤（可多次）")
    p.add_argument("--skip", action="append", metavar="步骤", help="跳过指定步骤（可多次）")
    p.add_argument("--from", dest="start", metavar="步骤", help="从某一步开始")
    p.set_defaults(func=cmd_selftest)
