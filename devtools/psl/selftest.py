"""psl selftest：端到端自测（DESIGN.md §7）。每一步都调用真实的 `bin/psl …` 子进程，判据写在步骤里。

完整流程：单元测试 → doctor → SDK → 目标包 → 新建并编译项目 → 启动模拟器 → 装开发层 → 部署并运行 OpenXR 样例
（读到模拟协处理器经 Monado 给出的位姿）→ 日志 → gdb → copro-cli → strace → trace（模拟器内预期不可用）
→ 刷写硬禁用 → 镜像信息/校验 → 关闭模拟器。全部输出写进 logs/selftest-<时间>.log。

与具体后端有关的判据（Monado 选中哪个驱动、协处理器服务名、轨迹高度……）不写在这里，而是来自当前模拟器
后端描述文件的 "selftest" 字段（copro-sim 后端的描述在 local/emu/backends/，因为这些判据依赖逆向得来的知识）。
没有这些字段的后端（例如公开的 none 后端）只做通用检查，相关步骤记为 SKIP。
"""
from __future__ import annotations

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
EMU_INSTANCE = "default"
FALLBACK_PACKAGE_DIRS = ("pkgs/psl-devkit", "local/pkgs/pico-copro", "local/pkgs/psl-copro-sim",
                         "local/pkgs/monado-pico", "pkgs/psl-emu-guest", "local/pkgs/psl-emu-copro")
NUM = r"(-?[0-9]+(?:\.[0-9]+)?)"
POSE_RE = re.compile(r"^POSE frame=(\d+) t=(\d+) flags=0x([0-9a-fA-F]+) pos=%s,%s,%s quat=%s,%s,%s,%s\s*$"
                     % ((NUM,) * 7))
CHECK_RE = re.compile(r"^CHECK PASS frames=(\d+)/(\d+) tracked=(\d+) \((\d+)%\) moved=([0-9.]+) m", re.M)
SYSTEM_RE = re.compile(r"^SYSTEM .*?name=(.*)$", re.M)
RUN_FRAMES = 150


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


def package_dirs() -> List[str]:
    try:
        from psl import pkg
        return list(pkg.STANDARD_DIRS)
    except Exception:                       # pkg 模块坏了也要能报告清楚
        return list(FALLBACK_PACKAGE_DIRS)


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
    """判定 `psl run samples/openxr-hello -- --check …` 的输出；不通过时抛 StepFail，通过时返回摘要。"""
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

    def write(self, text: str) -> None:
        with open(self.log, "a") as f:
            f.write(text.replace(self._home, "~"))

    def psl(self, *args, timeout: float = 3600, check_rc: Optional[int] = 0) -> Tuple[int, str]:
        cmd = PSL + [str(a) for a in args]
        self.write("\n$ psl %s\n" % C.quote([str(a) for a in args]))
        t0 = time.time()
        try:
            cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                timeout=timeout, stdin=subprocess.DEVNULL)
            out, rc = cp.stdout, cp.returncode
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            rc = 124
        self.write(out)
        self.write("[退出码 %d，%.1fs]\n" % (rc, time.time() - t0))
        if check_rc is not None and rc != check_rc:
            raise StepFail("psl %s 退出码 %d（期望 %d）：%s" % (" ".join(map(str, args)), rc, check_rc, _tail(out)))
        return rc, out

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
    cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=str(C.DEVTOOLS))
    c.write(cp.stdout)
    need(cp.returncode == 0, "单元测试失败：" + _tail(cp.stdout))
    m = re.search(r"Ran (\d+) tests?", cp.stdout)
    return "%s 个单元测试通过（Python %s）" % (m.group(1) if m else "?", platform.python_version())


def s_doctor(c: Ctx) -> str:
    rc, out = c.psl("doctor", check_rc=None)
    need(rc == 0, "doctor 有 FAIL：" + _tail(out))
    return out.strip().splitlines()[-1]


def s_sdk(c: Ctx) -> str:
    _, ref = c.psl("sdk", "build", timeout=7200)
    image = ref.strip().splitlines()[-1] if ref.strip() else "?"
    c.psl("sdk", "info")                                   # 退出码 0 = 与锁、配方一致
    _, out = c.psl("sdk", "run", "--", "sh", "-c",
                   "printf 'int main(void){return 0;}\\n' > /tmp/a.c && cc -g -o /tmp/a /tmp/a.c "
                   "&& readelf -h /tmp/a | grep -E 'Class|Machine'")
    need("AArch64" in out and "ELF64" in out, "SDK 里编出的不是 aarch64 ELF64：" + _tail(out))
    return "%s 与锁一致；cc → ELF64 AArch64" % image


def s_cross(c: Ctx) -> str:
    """真交叉模式：clang --target=aarch64-unknown-linux-gnu --sysroot=<最小 sysroot>（CMake 工具链文件、env.sh、
    Meson 交叉文件），产物能运行。在一次性 SDK 容器里做（clang/lld 只装进这个容器）。"""
    script = C.DEVTOOLS / "sdk" / "tests" / "cross-test.sh"
    if not script.is_file():
        raise Skip("没有 sdk/tests/cross-test.sh")
    _, out = c.psl("sdk", "run", "--root", "-w", str(script.parent), "--", "bash", script.name, timeout=1800)
    need(re.search(r"交叉模式自测通过", out) is not None and "AArch64" in out, "交叉模式自测没有通过：" + _tail(out))
    return "clang --target + --sysroot 交叉编译（CMake / env.sh / Meson 三条路径）产物为 AArch64 且能运行"


def s_pkgs(c: Ctx) -> str:
    dirs = package_dirs()
    names = [Path(d).name for d in dirs]
    from psl import devkit
    have = set(devkit.local_packages())
    if c.quick and all(n in have for n in names):
        _, out = c.psl("pkg", "list")
        need("MISMATCH" not in out and "MISSING" not in out, "psl-local 里有校验不符的包：" + _tail(out))
        return "复用已有的 %d 个包（--quick）" % len(names)
    c.psl("pkg", "build", *[str(C.DEVTOOLS / d) for d in dirs], timeout=7200)
    _, out = c.psl("pkg", "list")
    missing = [n for n in names if not re.search(r"(^|\s)%s(\s|$)" % re.escape(n), out, re.M)]
    need(not missing, "psl-local 里缺少 %s" % missing)
    need("MISMATCH" not in out and "MISSING" not in out, "psl-local 里有校验不符的包：" + _tail(out))
    return "%d 个包构建并进入 psl-local：%s" % (len(names), " ".join(names))


def s_new_build(c: Ctx) -> str:
    proj = c.tmp / "st-hello"
    c.psl("new", "openxr-app", "st-hello", "--dir", str(c.tmp))
    need((proj / "psl.json").exists(), "psl new 没有生成 psl.json")
    c.psl("build", str(proj), timeout=1800)
    _, out = c.psl("build", str(SAMPLE), timeout=1800)
    from psl import project
    p = project.load_project(str(SAMPLE))
    need(Path(p["run_path"]).is_file(), "没有生成 %s" % p["run_path"])
    need(out.strip().splitlines()[-1].strip() == str(p["install_dir"]), "psl build 的 stdout 应只有安装目录")
    return "psl new + psl build（新项目 st-hello 和 samples/openxr-hello，%s）" % p.get("build_type", "Debug")


def s_emu_start(c: Ctx) -> str:
    c.psl("emu", "start", "--fresh", "--name", EMU_INSTANCE, timeout=1800)
    c._backend = None
    _, out = c.psl("shell", "--",
                   "timeout 300 systemctl is-system-running --wait; systemctl --failed --no-legend --plain; "
                   "echo kernel=$(uname -r); echo backend=$(cat /etc/psl/emulator)", check_rc=None)
    state = out.strip().splitlines()[0].strip() if out.strip() else ""
    need(state in ("running", "degraded"), "系统状态 %r：%s" % (state, _tail(out)))
    failed = [l.split()[0] for l in out.splitlines() if re.search(r"\.(service|mount|socket|timer)\s", l + " ")
              and not l.startswith(("kernel=", "backend="))]
    bad = [u for u in failed if u.startswith("psl-")]
    need(not bad, "有 PSL 单元失败：%s" % bad)
    if failed:
        c.notes.append("模拟器里失败的非 PSL 单元：%s" % " ".join(failed))
    be = c.backend
    return "SSH 可用，systemd %s，后端 %s%s" % (state, be.get("name", "?"),
                                          ("（失败的非 PSL 单元 %d 个）" % len(failed)) if failed else "")


def s_devkit(c: Ctx) -> str:
    c.psl("devkit", "install", timeout=3600)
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
    rc, out = c.psl("run", str(SAMPLE), "--no-build", "--", "--frames", str(RUN_FRAMES), "--check",
                    "--space", "stage", check_rc=None, timeout=900)
    return analyze_run(out, rc, c.expect(), min_frames=int(RUN_FRAMES * 2 / 3))


def s_logs(c: Ctx) -> str:
    parts = []
    _, out = c.psl("logs", "-n", "30")
    need(len(out.strip().splitlines()) >= 5, "系统 journal 读不到：" + _tail(out))
    parts.append("journal 可读")
    for spec in c.expect().get("logs") or []:
        args = list(spec["args"])
        _, o = c.psl("logs", *args, "-n", "3000")
        need(re.search(spec["regex"], o) is not None, "psl logs %s 里没有 /%s/：%s" % (" ".join(args), spec["regex"], _tail(o)))
        parts.append("%s 含 /%s/" % (" ".join(args), spec["regex"]))
    _, ser = c.psl("logs", "--serial", "-n", "80")
    need(re.search(r"systemd|login|psl-init|Linux version", ser) is not None, "串口日志为空或不可读：" + _tail(ser))
    parts.append("串口日志可读")
    return "；".join(parts)


def s_gdb(c: Ctx) -> str:
    if not c.expect():
        raise Skip("当前后端没有 OpenXR 运行时，样例程序起不来")
    _, out = c.psl("gdb", str(SAMPLE), "--no-build", "--no-deploy", "--batch", "-b", "locate_and_print",
                   "--", "--frames", "30", timeout=900)
    need(re.search(r"Breakpoint 1, (0x[0-9a-f]+ in )?locate_and_print", out) is not None, "断点没有命中：" + _tail(out, 25))
    need(re.search(r"^#1 +(0x[0-9a-f]+ in )?(run_frame_loop|main) ", out, re.M) is not None, "没有回溯：" + _tail(out, 25))
    return "gdbserver（目标）+ gdb（SDK 容器）：断点 locate_and_print 命中，#1 回到 run_frame_loop"


def s_copro(c: Ctx) -> str:
    probe = c.expect().get("copro_probe")
    if not probe:
        raise Skip("当前后端 %s 没有协处理器" % c.backend.get("name", "?"))
    _, out = c.psl("copro", *probe["args"], timeout=300)
    need(re.search(probe["regex"], out) is not None, "copro-cli 输出不符合 /%s/：%s" % (probe["regex"], _tail(out)))
    return "copro-cli（经 copro-sim）回答了 %s 探测" % probe["args"][0]


def s_strace(c: Ctx) -> str:
    rc, out = c.psl("strace", str(SAMPLE), "--no-build", "--no-deploy", "--summary", "--", "--frames", "5",
                    timeout=900, check_rc=None)
    if not c.expect():
        need("calls" in out or "syscall" in out, "没有 strace 统计输出（退出码 %d）：%s" % (rc, _tail(out)))
        return "strace -c 输出已取回（无运行时，应用退出码 %d）" % rc
    need(rc == 0, "strace 运行失败（%d）：%s" % (rc, _tail(out)))
    need("calls" in out or "syscall" in out, "没有 strace 统计输出")
    return "strace -f -c 输出已取回"


def s_trace(c: Ctx) -> str:
    rc, out = c.psl("trace", "record", "-d", "1", check_rc=None, timeout=300)
    if rc == 3:
        return "预期内的限制：QEMU 测试内核没有 ftrace，psl trace 给出明确提示（退出码 3）"
    need(rc == 0, "trace 失败：" + _tail(out))
    return "trace-cmd 录制成功"


def s_safety(c: Ctx) -> str:
    for args in (["image", "flash"], ["device", "unlock"], ["device", "recovery"]):
        rc, out = c.psl(*args, check_rc=None)
        need(rc == 3 and "硬禁用" in out, "%s 没有被硬禁用（退出码 %d）" % (" ".join(args), rc))
    return "image flash / device unlock / device recovery 均硬禁用（退出码 3，不启动任何子进程）"


def s_image(c: Ctx) -> str:
    c.psl("image", "info")
    if c.quick:
        return "image info（--quick 跳过 sha256 全量校验）"
    rc, out = c.psl("image", "verify", timeout=900, check_rc=None)
    if rc != 0:                       # stageA 可能正在重建：等一会儿再校验一次
        time.sleep(60)
        rc, out = c.psl("image", "verify", timeout=900, check_rc=None)
    need(rc == 0 and out.count("PASS") >= 4, "校验不全（退出码 %d）：%s" % (rc, _tail(out)))
    return "image info + verify（rootfs ext4/erofs、initramfs、内核的 sha256 与记录一致）"


def s_emu_stop(c: Ctx) -> str:
    if c.keep:
        raise Skip("--keep：模拟器保持运行")
    c.psl("emu", "stop", "--name", EMU_INSTANCE, timeout=600)
    return "模拟器已关闭"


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
    ("trace", "trace-cmd", s_trace),
    ("safety", "刷写硬禁用", s_safety),
    ("image", "镜像信息/校验", s_image),
    ("stop", "关闭模拟器", s_emu_stop),
]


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
    c.write("psl selftest  %s  quick=%s keep=%s  Python %s  %s %s\n" % (
        time.strftime("%Y-%m-%d %H:%M:%S"), args.quick, args.keep, platform.python_version(),
        platform.system(), platform.machine()))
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
    p = sub.add_parser("selftest", help="端到端自测：SDK → 包 → 模拟器 → 部署运行 → 日志 → gdb …")
    p.add_argument("--quick", action="store_true", help="复用已有的包、跳过镜像 sha256 全量校验")
    p.add_argument("--keep", action="store_true", help="结束后让模拟器继续运行")
    p.add_argument("--keep-going", action="store_true", help="某步失败后继续后面的步骤")
    p.add_argument("--only", action="append", metavar="步骤", help="只跑指定步骤（可多次）")
    p.add_argument("--skip", action="append", metavar="步骤", help="跳过指定步骤（可多次）")
    p.add_argument("--from", dest="start", metavar="步骤", help="从某一步开始")
    p.set_defaults(func=cmd_selftest)
