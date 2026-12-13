"""psl selftest：端到端自测（DESIGN.md §7）。每一步都调用真实的 `bin/psl …` 子进程，判据写在步骤里。

完整流程（20 步）：单元测试 → doctor → SDK → 交叉工具链 → 目标包 → 基础层仓库（psl repo：清单、锁、数据库、
签名，再重建几个纯脚本包核对可复现；base/DESIGN.md §7）→ 新建并编译项目 → 启动模拟器 → 装开发层
→ 部署并运行 OpenXR 样例（读到模拟协处理器经 Monado 给出的位姿）→ 日志 → gdb → copro-cli → strace
→ 服务打包部署（psl new systemd-service → psl deploy --pkg，再部署一次确认服务重启）→ trace（模拟器内预期不可用）
→ 刷写硬禁用 → 安装/还原在模拟设备上的演练（psl simdev / install / restore，不用 docker）
→ 镜像信息/校验 → 关闭并删除模拟器。全部输出写进 logs/selftest-<时间>.log（每条命令的 stdout、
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

import json
import os
import platform
import re
import shlex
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
# M5.8：构建后端是 Builder VM 时（PSL_BUILD_BACKEND=builder），psl sdk build 的 stdout 是虚拟机里 SDK 根的标识
SDK_ROOT_RE = re.compile(r"^builder-vm:sdkroot/[0-9A-Za-z._-]+$")
RUN_FRAMES = 150
# psl pkg build 写到 stderr 的日志行（pkg.build_one）：s_pkgs 按它们计数，单元测试核对 pkg.py 里还有这些字样
PKG_LOG_BUILT = "已加入 psl-local："               # 每个这次构建并发布的包一行
PKG_LOG_VERIFIED = "重新构建并通过了 check()"      # 输入没变、补跑了 check() 的 PKGBUILD
PKG_LOG_KEPT = "输入没变（"                        # 输入没变、沿用 psl-local 里的包的 PKGBUILD


# 命令输出里偶尔带别人的邮箱（例如 pacman 报出的打包者签名）：日志里不留。单元名里的 x@y.service 不算
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:org|com|net|io|de|cn|uk|edu|dev)\b")


def scrub_emails(text: str) -> str:
    return _EMAIL_RE.sub("<email>", text)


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
        dirs = pkg.standard_rel_dirs()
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
    """psl sdk build 的 stdout 必须正好是一行：Docker 构建后端是镜像名 psl-sdk:<锁哈希前 12 位>，Builder VM 构建后端是
    builder-vm:sdkroot/<标识>（日志都在 stderr）。返回这一行。"""
    lines = stdout.splitlines()
    need(len(lines) == 1 and (SDK_REF_RE.match(lines[0]) is not None or SDK_ROOT_RE.match(lines[0]) is not None),
         "psl sdk build 的 stdout 应只有一行：镜像名 %s:<12 位十六进制> 或 builder-vm:sdkroot/<标识>，实际是 %r"
         % (C.SDK_REPO, stdout[-300:]))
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
        # e2e 步骤走到了哪个检查点（证据记录用）：reached = 依次通过了的，current = 正在做的
        self.e2e: Dict = {"ran": False, "reached": [], "current": None, "detail": {}, "guest_packages": None,
                          "model": None}
        try:                                # 运行前登记里的默认目标：自测结束后保持原样
            from psl import target as T
            self.orig_default = T.registry_default()
        except Exception:
            self.orig_default = None

    def write(self, text: str) -> None:
        with open(self.log, "a") as f:
            dc = os.environ.get("DOCKER_CONFIG")
            if dc:                                   # 宿主上的临时路径不进日志
                text = text.replace(dc, "<DOCKER_CONFIG>")
            f.write(scrub_emails(text.replace(self._home, "~")))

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

    def at(self, stage: Optional[str], detail: str = "") -> None:
        """e2e 步骤进入下一个检查点：上一个算通过（detail 是它的实际结果）。stage=None 表示最后一个也通过了。"""
        cur = self.e2e["current"]
        if cur is not None:
            self.e2e["reached"].append(cur)
            self.e2e["detail"][cur] = detail or "符合"
        self.e2e["current"] = stage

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
    return "%s（stdout 只有这一行）与锁一致；cc → ELF64 AArch64" % image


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


# ---------------------------------------------------------------- repo 步骤（base/DESIGN.md §7）
REPO_MANIFEST_TEST = "test_base_manifest.py"       # 清单一致性：overlay 文件的分配、psl-base 的依赖 = packages.txt
REPO_REBUILD_PREFER = ("psl-filesystem", "psl-base", "psl-devkit", "psl-emu-guest")   # 纯脚本包，构建快
REPO_REBUILD_MAX = 2
REPO_REBUILD_COMPILED = ("pico-copro", "psl-copro-sim")    # 真正编译 C 的小包（几秒）：慢的部分再重建其中一个
REPO_GOOD_STATES = ("ok", "skipped", "unchecked")
# 一次性 SDK 容器里（仓库目录挂在工作目录）：pacman 按引擎生成的数据库同步，列出包，逐个 -Si
REPO_DB_SH = r"""set -e
W=$(mktemp -d)
mkdir -p $W/db $W/cache $W/gpg
printf '[options]\nDBPath = %s/db/\nCacheDir = %s/cache/\nGPGDir = %s/gpg/\nLogFile = %s/log\nArchitecture = aarch64\nDisableSandboxFilesystem\nSigLevel = Never\n[@NAME@]\nServer = file://%s\n' $W $W $W $W "$PWD" > $W/pacman.conf
pacman --config $W/pacman.conf -Sy --noprogressbar >/dev/null
pacman --config $W/pacman.conf -Sl @NAME@ | while read -r repo name ver rest; do
  pacman --config $W/pacman.conf -Si "$repo/$name" >/dev/null
  echo "REPO-PKG $name $ver"
done
pacman --config $W/pacman.conf -Fy --noprogressbar >/dev/null
echo "REPO-FILES $(pacman --config $W/pacman.conf -Fl | wc -l)"
"""


def repo_rebuild_candidates(rows: List[Dict], limit: int = REPO_REBUILD_MAX) -> List[str]:
    """慢的部分重建哪些包：仓库里状态 ok、arch=any 的包，先按 REPO_REBUILD_PREFER 的顺序，不够再按清单顺序补。"""
    ok = [str(r["name"]) for r in rows if r.get("state") == "ok" and r.get("arch") == "any"]
    picked = [n for n in REPO_REBUILD_PREFER if n in ok]
    picked += [n for n in ok if n not in picked]
    return picked[:limit]


def repo_rebuild_compiled(rows: List[Dict]) -> List[str]:
    """慢的部分另外重建的一个编译包（arch 不是 any）：REPO_REBUILD_COMPILED 里仓库有的第一个；没有（公开检出）就不建。"""
    ok = [str(r["name"]) for r in rows if r.get("state") == "ok" and r.get("arch") not in (None, "any")]
    return [n for n in REPO_REBUILD_COMPILED if n in ok][:1]


def parse_unittest_counts(out: str) -> Tuple[int, int]:
    """unittest 的输出 → (跑了几个, 其中跳过几个)；看不懂时 (-1, 0)。"""
    m = re.search(r"^Ran (\d+) tests?", out, re.M)
    s = re.search(r"^OK \((?:[a-z ]+=\d+, )*skipped=(\d+)", out, re.M)
    return (int(m.group(1)) if m else -1), (int(s.group(1)) if s else 0)


def repo_all_reused(out: str) -> bool:
    """`psl repo build` 的输出里每个包都是沿用（skip）或可选输入不在而跳过（skipped），没有重建的。"""
    return all(l.split("\t")[2:3] in (["skip"], ["skipped"]) for l in out.splitlines() if l.strip())


def repo_unchecked_only(problems: List[str], unchecked: List[str]) -> bool:
    """verify --strict 的问题是不是全都属于“输入不在、没法核对”的包（这种自测只报告，不算失败）。"""
    return bool(problems) and all(any(p.startswith(n + "：") for n in unchecked) for p in problems)


def repo_sign_subset(conf_text: str, lock: Dict, rows: List[Dict]) -> Tuple[str, Dict, List[str]]:
    """临时密钥签名用的清单和锁：去掉输入里有 @repo-pubkey 的包（它们的内容取决于密钥，换一把密钥就与锁不符）
    和这份检出里没有的包。返回（repo.conf 的文本，锁，去掉的包名）。"""
    keyed = []
    absent = []
    for r in rows:
        d = C.DEVTOOLS / str(r.get("dir") or "")
        try:
            if "@repo-pubkey" in (d / "psl-inputs").read_text():
                keyed.append(str(r["name"]))
        except OSError:
            pass
        if r.get("state") != "ok" and str(r["name"]) not in keyed:
            absent.append(str(r["name"]))
    gone_dirs = {str(r.get("dir")) for r in rows if str(r["name"]) in keyed}
    lines = []
    for line in conf_text.splitlines():
        m = re.match(r"^\s*pkg\s*=\s*([^#\s]+)", line)
        if m and m.group(1) in gone_dirs:
            continue
        lines.append(line)
    sub = {k: v for k, v in (lock or {}).items() if k not in keyed and k not in absent}
    return "\n".join(lines) + "\n", sub, keyed


def parse_repo_db_listing(out: str) -> Tuple[Dict[str, str], int]:
    """REPO_DB_SH 的输出 → ({包名: 版本}, files 数据库里的文件行数)。"""
    pkgs = {}
    nfiles = -1
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "REPO-PKG":
            pkgs[parts[1]] = parts[2]
        elif len(parts) == 2 and parts[0] == "REPO-FILES" and parts[1].isdigit():
            nfiles = int(parts[1])
    return pkgs, nfiles


def s_repo(c: Ctx) -> str:
    """基础层仓库 psl。快速部分（每次都跑）：清单一致性；versions.lock ↔ out/repo/psl（--strict）；pacman 能读引擎
    生成的数据库；临时密钥签名、验签、改一个字节后验签失败。慢的部分（--quick 跳过）：重建两个纯脚本包和一个编译包，
    逐字节相同。
    全部包的重建和从仓库构建镜像在 base/tests/run-all.sh 里，不进自测。"""
    if not (C.DEVTOOLS / "base" / "repo.conf").is_file():
        raise Skip("这份检出里没有 base/repo.conf")
    # 1. 清单一致性
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(C.DEVTOOLS / "tests" / "unit"), "-p", REPO_MANIFEST_TEST]
    c.write("\n$ %s\n" % C.quote(cmd))
    cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(C.DEVTOOLS), env=psl_env(),
                        encoding="utf-8", errors="replace")
    c.write(cp.stdout)
    need(cp.returncode == 0, "基础层的清单一致性测试失败：" + _tail(cp.stdout))
    ntests, nskip = parse_unittest_counts(cp.stdout)
    need(ntests > 0, "看不懂清单一致性测试的输出：" + _tail(cp.stdout))
    # 2. 锁 ↔ 仓库（--strict：输入不在的包、元数据缓存也核对）。不一致时按锁构建一次（不加 --update-lock：输入变了
    #    就是失败，要人来决定升不升版本），再核对；第一次核对报的问题写进结果，不让“修好了”盖住它
    rc, out, err = c.psl("repo", "verify", "--strict", check_rc=None, stderr=True, timeout=900)
    built = False
    first: List[str] = []
    if rc != 0:
        first = [l.strip() for l in out.splitlines() if l.strip()]
        c.psl("repo", "build", timeout=7200)
        rc, out, err = c.psl("repo", "verify", "--strict", check_rc=None, stderr=True, timeout=900)
        built = True
    strict_problems = [l.strip() for l in out.splitlines() if l.strip()] if rc != 0 else []
    _, js = c.psl("repo", "list", "--json", check_rc=None)
    try:
        data = json.loads(js)
        rows = list(data["packages"])
        name = str(data["name"])
        repo_dir = Path(data["repo"])
    except (ValueError, KeyError, TypeError):
        raise StepFail("psl repo list --json 的输出看不懂：" + _tail(js))
    ok = [r for r in rows if r.get("state") == "ok"]
    skipped = [str(r["name"]) for r in rows if r.get("state") == "skipped"]
    unchecked = [str(r["name"]) for r in rows if r.get("state") == "unchecked"]
    need(bool(ok), "仓库 %s 里没有任何包" % name)
    need(all(r.get("state") in REPO_GOOD_STATES for r in rows), "仓库里有状态不对的包：%s%s"
         % (["%s=%s" % (r["name"], r["state"]) for r in rows if r.get("state") not in REPO_GOOD_STATES],
            "；按锁构建之前的问题：" + "；".join(first[:8]) if first else ""))
    # --strict 还报问题：只有“包在、输入不在（没法核对输入）”可以放过，并且写进结果；别的都是失败
    need(not strict_problems or repo_unchecked_only(strict_problems, unchecked),
         "psl repo verify --strict 没有通过：" + "；".join(strict_problems[:8]))
    nfiles = sum(len(r.get("files") or {}) for r in ok)
    # 3. pacman 读数据库
    _, out, err = c.psl("sdk", "run", "--root", "-n", "-w", str(repo_dir), "-c", REPO_DB_SH.replace("@NAME@", name),
                        stderr=True, timeout=900)
    listed, db_files = parse_repo_db_listing(out)
    need(len(listed) == nfiles, "pacman -Sl %s 列出 %d 个包，锁里有 %d 个包文件：%s" % (name, len(listed), nfiles, _tail(_both(out, err))))
    wrong = [str(r["name"]) for r in ok if len(r.get("files") or {}) == 1 and listed.get(str(r["name"])) != r.get("version")]
    need(not wrong, "pacman 从数据库读到的版本与锁不同：%s" % wrong)
    need(db_files > 0, "pacman -Fl 没有读到 %s.files 的内容" % name)
    # 4. 临时密钥：签名 → 验签 → 改一个字节 → 验签失败。在仓库的副本上做，不碰真正的 .sig 和 out/keys/repo 的密钥。
    #    内容取决于密钥的包（psl-keyring：输入是 @repo-pubkey）换了密钥就与锁不符，所以副本用去掉它们的清单和锁
    key_root = C.KEYS / "repo"
    had_key_root = key_root.exists()
    key_dir = key_root / (".test-selftest-%d" % os.getpid())
    work = c.tmp / "repo-sign"
    copy = work / name
    try:
        from psl import baserepo
        conf_text, lock, keyed = repo_sign_subset((C.DEVTOOLS / "base" / "repo.conf").read_text(),
                                                  baserepo.read_locks(baserepo.load_config()), rows)
        drop = {fn for r in ok if str(r["name"]) in keyed for fn in (r.get("files") or {})}
        copy.mkdir(parents=True, exist_ok=True)
        C.write_text(work / "repo.conf", conf_text)
        # 副本的锁：入库的那份在 work/versions.lock，本机的那份在 work/<仓库名>.local/（与真正的布局相同）
        baserepo.write_locks(baserepo.load_config(conf=work / "repo.conf", repo_dir=copy), lock)
        for r in ok:
            for fn in (r.get("files") or {}):
                if fn not in drop:
                    shutil.copy2(str(repo_dir / fn), str(copy / fn))
        state = repo_dir.parent / (name + ".state")
        if (state / "meta").is_dir():
            shutil.copytree(str(state / "meta"), str(work / (name + ".state") / "meta"))
        nsub = nfiles - len(drop)
        opts = ["--conf", str(work / "repo.conf"), "--repo-dir", str(copy), "--key-dir", str(key_dir)]
        _, bout = c.psl("repo", "build", *opts, timeout=900)          # 包都在：只生成数据库，不起构建容器
        need(repo_all_reused(bout),
             "副本里的包本该全部沿用，却有重建的：" + _tail(bout))
        c.psl("repo", "key", "init", *opts, timeout=600)
        _, sout = c.psl("repo", "sign", *opts, timeout=600)
        nsig = len([l for l in sout.splitlines() if l.strip().endswith(".sig")])
        need(nsig == nsub + 2, "psl repo sign 签了 %d 个文件，应为 %d 个包 + 2 个数据库" % (nsig, nsub))
        c.psl("repo", "verify", "--sigs", *opts, timeout=600)
        sig = copy / (name + ".db.sig")
        raw = bytearray(sig.read_bytes())
        raw[-1] ^= 0x01
        sig.write_bytes(bytes(raw))
        rc, out, err = c.psl("repo", "verify", "--sigs", *opts, check_rc=None, stderr=True, timeout=600)
        need(rc != 0 and (name + ".db") in _both(out, err), "改了 %s.db.sig 的一个字节，验签却没有失败：%s" % (name, _tail(_both(out, err))))
    finally:
        shutil.rmtree(str(key_dir), ignore_errors=True)
        shutil.rmtree(str(work), ignore_errors=True)
        if not had_key_root:
            try:
                key_root.rmdir()
            except OSError:
                pass
    signed = all(r.get("signed") for r in ok) and (repo_dir / (name + ".db.sig")).is_file()
    if signed:
        c.psl("repo", "verify", "--sigs", timeout=600)
    detail = "清单测试 %d 个%s；%s 与 versions.lock 一致（--strict；%d 个包%s%s%s）；pacman 读到 %d 个包；临时密钥签名、验签、篡改后被拒绝；%s" % (
        ntests, "（其中 %d 个因为这份检出里没有 stageA / local 的输入而跳过）" % nskip if nskip else "",
        C.rel(repo_dir), len(ok), "，跳过 %s" % "、".join(skipped) if skipped else "",
        "，包在但输入不在、没有核对输入的：%s" % "、".join(unchecked) if unchecked else "",
        "，这次按锁构建过（构建前的问题：%s）" % "；".join(first[:6]) if built else "", len(listed),
        "仓库的签名有效" if signed else "仓库没有签名（psl repo key init + psl repo sign）")
    # 5. 慢的部分：两个纯脚本包 + 一个真正编译的包（有的话）
    if c.quick:
        return detail + "；--quick 跳过重建"
    names = repo_rebuild_candidates(rows)
    need(bool(names), "仓库里没有可以重建的纯脚本包")
    compiled = repo_rebuild_compiled(rows)
    c.psl("repo", "verify", "--rebuild", *(names + compiled), timeout=3600)
    return detail + "；重建 %s：逐字节相同%s" % (" ".join(names + compiled),
                                         "" if compiled else "（仓库里没有可以重建的编译包：只重建了脚本包）")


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
        msg = "另有模拟器实例在运行（%s）：自测再起一个 2 GiB 的模拟器，内存和 CPU 都会翻倍" % ", ".join(others)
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
    return "%s（SSH 端口 %d）可用，systemd %s，后端 %s，%s%s" % (
        SELFTEST_TARGET, EMU_SSH_PORT, state, be.get("name", "?"), runner_summary(EMU_INSTANCE),
        ("（失败的非 PSL 单元 %d 个）" % len(failed)) if failed else "")


def runner_summary(instance: str) -> str:
    """实例的运行方式（psl emu 的 runner）一句话：原生 QEMU（HVF/TCG）或 Docker 容器（TCG）。"""
    try:
        from psl import emu
        mi = emu.model_identity(instance)
    except Exception:                        # 只是说明
        return "运行方式未知"
    if mi.get("runner") == "native":
        return "原生 QEMU（%s，-M %s）" % ((mi.get("accel") or "?").upper(), mi.get("machine") or "virt")
    return "Docker 容器（TCG）"


def model_problem(be: Dict) -> Optional[str]:
    """带设备模型的后端这次能不能起：按新启动的运行方式查——native 要阶段 B 的 macOS 版 QEMU（最新），docker 要镜像。
    没问题返回 None。"""
    from psl import emu
    if not be.get("qemu_image"):
        return None
    if emu.default_runner() == "native":
        return emu.check_model_qemu(emu.native_qemu_binary(be))
    img = emu.backend_image(be)
    return None if C.image_exists(img) else "没有 QEMU 镜像 %s（由提供这个后端的一方构建）" % img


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


def s_provision(c: Ctx) -> str:
    """psl install / psl restore 在小号模拟设备上的快速演练（provision/README.md）。不用 docker、QEMU 和 stageA 产物：
    镜像是 simdev.make_test_image 的测试镜像，所以公开检出里也能跑。完整的验证见 provision/tests/run-all.sh。"""
    from psl import simdev
    sim = c.tmp / "provision-sim"
    img = c.tmp / "provision-img"
    dev = ["--dir", str(sim)]
    target = ["--device", "sim:%s" % sim]

    def digest() -> str:
        return c.psl("simdev", "digest", *dev)[1].strip()

    def verdict() -> str:
        import json
        return str(json.loads(c.psl("simdev", "boot", "--dry-run", "--json", *dev)[1]).get("mode"))

    def writes() -> List[str]:
        return [l for l in c.psl("simdev", "log", "--writes", *dev)[1].splitlines() if l.strip()]

    try:
        images = {k: str(simdev.make_test_image(img / (k + ".ext4"), size, label))
                  for k, label, size in (("rootfs", "psl-root", 1 << 20), ("var-image", "psl-var", 256 << 10),
                                         ("home-image", "psl-home", 256 << 10), ("meta-image", "psl-meta", 256 << 10))}
        c.psl("simdev", "create", "--small", "--unlocked", *dev)
        # 默认的模拟设备和量产真机一样读不回分区（fetch=user-build）：走证据 (b)，digest 取自模拟设备的信息
        import json
        info = json.loads(c.psl("simdev", "info", "--json", *dev)[1])
        need(info.get("fetch") == "user-build", "新建的模拟设备 fetch 不是 user-build：%r" % info.get("fetch"))
        vbd = str(info.get("kit-vbmeta-digest") or "")
        need(re.match(r"^[0-9a-f]{64}$", vbd) is not None, "psl simdev info 里没有恢复包的 vbmeta digest")
        iargs = target + [x for k, v in sorted(images.items()) for x in ("--" + k, v)] + ["--vbmeta-digest", vbd]
        c.psl("install", *(iargs[:-2]), check_rc=1)                   # 不给 digest：没有证据，拒绝
        need(not writes(), "没有 --vbmeta-digest 的演练发出了写命令")
        pristine = digest()
        need(re.match(r"^[0-9a-f]{64}$", pristine) is not None, "psl simdev digest 的 stdout 不是摘要：%r" % pristine)
        # 1. 演练：不写任何东西
        _, plan = c.psl("install", *iargs)
        need("--execute" in plan and "撤销" in plan, "演练的输出里没有计划（撤销动作）或没有提示要加 --execute")
        need(digest() == pristine and not writes(), "演练（不带 --execute）之后模拟设备变了，或者发出了写命令")
        # 2. 第 6 条写命令失败：必须回滚到安装前
        c.psl("simdev", "set", "--fault", "nth-write=6", *dev)
        c.psl("install", *iargs, "--execute", check_rc=1)
        nfault = len(writes())
        need(nfault >= 6, "故障注入没有生效（只记录了 %d 条写命令）" % nfault)
        need(digest() == pristine, "安装中途失败后没有回滚到安装前的状态（摘要不同）")
        need(verdict() == "android", "回滚之后模拟设备的启动判定不是 android")
        c.psl("simdev", "set", "--clear-faults", "--reset-counters", *dev)
        c.psl("simdev", "reconnect", "--mode", "bootloader", *dev)
        c.psl("simdev", "log", "--clear", *dev)
        # 3. 安装：启动判定变成 psl
        c.psl("install", *iargs, "--execute")
        ninstall = len(writes())
        need(verdict() == "psl", "安装之后模拟设备的启动判定不是 psl")
        installed = digest()
        need(installed != pristine, "安装之后摘要没有变")
        # 3b. --rollback 不带 --execute 只是演练；对已完成的安装，执行还要 --yes-delete-psl-data
        c.psl("simdev", "reconnect", "--mode", "bootloader", *dev)
        _, rb = c.psl("install", *target, "--rollback")
        need("演练" in rb and "--yes-delete-psl-data" in rb, "install --rollback 的演练输出不对")
        c.psl("install", *target, "--rollback", "--execute", check_rc=1)
        need(digest() == installed and len(writes()) == ninstall,
             "install --rollback 在没有 --execute / --yes-delete-psl-data 的情况下改动了设备")
        # 4. 还原：逐字节回到安装前
        c.psl("simdev", "reconnect", "--mode", "bootloader", *dev)
        c.psl("restore", *target, "--execute", check_rc=1)            # 没有确认删除数据：拒绝
        need(verdict() == "psl", "没有 --yes-delete-psl-data 的 restore --execute 改动了设备")
        c.psl("restore", *target, "--execute", "--yes-delete-psl-data")
        need(digest() == pristine, "还原之后模拟设备与安装前不同（摘要不同）")
        need(verdict() == "android", "还原之后模拟设备的启动判定不是 android")
    finally:
        shutil.rmtree(sim, ignore_errors=True)
        shutil.rmtree(img, ignore_errors=True)
    return ("模拟设备（读不回分区，走 --vbmeta-digest）：演练零写入；第 6 条写命令失败 → 回滚（摘要 = 安装前）；"
            "安装（%d 条写命令）→ 启动判定 psl；--rollback 不带确认不动设备；还原 → 摘要 = 安装前、启动判定 android"
            % ninstall)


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


E2E_BACKEND = "vivian-qemu"                # 带设备模型和显卡的后端（local）：端到端步骤用它
E2E_INSTANCE = "selftest-e2e"
E2E_TARGET = "emu:" + E2E_INSTANCE
E2E_SHOT_TIMEOUT = 240                     # 从测试画面客户端启动到截图符合的最长等待（软件渲染，TCG）
E2E_GUEST_PACKAGES = ("monado-pico", "psl-compositor", "psl-compositor-tests", "pico-copro", "psl-emu-vivian",
                      "psl-emu-guest", "psl-emu-copro")
BARS_DONE_RE = re.compile(r"done, (\d+) frames submitted, (\d+) distinct head poses")


def parse_guest_packages(out: str) -> Dict[str, str]:
    """`pacman -Q 包…; uname -r` 的输出 → {包名: 版本, "kernel": 内核版本}。没装的包不出现。"""
    lines = [ln.split() for ln in out.strip().splitlines() if ln.strip()]
    got = {ln[0]: ln[1] for ln in lines[:-1] if len(ln) == 2 and ln[0] in E2E_GUEST_PACKAGES}
    if lines and len(lines[-1]) == 1:
        got["kernel"] = lines[-1][0]
    return got


def e2e_stages() -> List[Dict]:
    """e2e 步骤的检查点（按执行顺序，也是数据流向）：证据记录里用它们回答"坏在哪一段"。"""
    from psl import evidence as E
    S = E.stage
    return [
        S("boot", "platform", "虚拟设备", "设备模型后端的虚拟设备启动，开发层装好，后端要求的单元都在运行"),
        S("copro", "transport", "协处理器服务查询", "copro-cli 经内核驱动向设备模型查到服务地址"),
        S("session", "compositor", "图形会话", "psl-session.target 在 90 秒内变成 active"),
        S("pose", "transport", "位姿", "OpenXR 样例经 Monado 读到设备模型给的位姿：有效且在跟踪，高度在后端给的范围内"),
        S("ap-scanout", "compositor", "AP 侧扫描输出", "虚拟显卡的截屏尺寸等于链路帧，每个视口四个象限的颜色符合测试画面"),
        S("client", "compositor", "测试画面客户端", "客户端正常结束，系统名符合后端，逐帧的头部位姿在变"),
    ]


def e2e_prereqs(be: Dict, work: Path, image_exists: Callable[[str], bool],
                model_check: Optional[Callable[[Dict], Optional[str]]] = None) -> Tuple[Optional[Path], List[str]]:
    """端到端步骤的前提。返回 (测试画面客户端的包文件, 缺的东西)；缺的东西非空时步骤跳过并写明。
    model_check 给了时用它查设备模型（按运行方式：原生 QEMU 或镜像），不再用 image_exists。"""
    missing: List[str] = []
    disp = (be.get("selftest") or {}).get("display")
    if not be.get("available"):
        missing.append("后端 %s 标着 available=false" % be.get("name"))
    if not disp:
        missing.append("后端 %s 没有出图判据（selftest.display）" % be.get("name"))
    for key in ("kernel", "kernel_modules"):
        v = be.get(key)
        if v and not (Path(v) if os.path.isabs(v) else work / v).exists():
            missing.append("%s 不存在：%s" % (key, v))
    img = be.get("qemu_image")
    if model_check is not None:
        problem = model_check(be)
        if problem:
            missing.append(problem)
    elif img and not image_exists(img):
        missing.append("没有 QEMU 镜像 %s（由提供这个后端的一方构建）" % img)
    pkg_file: Optional[Path] = None
    ref = (disp or {}).get("test_package")
    if ref:
        p = Path(ref) if os.path.isabs(ref) else work / ref
        if p.suffix == ".current" and p.is_file():          # 内容是当前构建的包文件名
            p = p.parent / p.read_text().strip()
        if p.is_file():
            pkg_file = p
        else:
            missing.append("测试画面客户端的包不存在：%s" % ref)
    return pkg_file, missing


def analyze_bars(journal: str, expect: Dict) -> str:
    """测试画面客户端（提交固定色块、逐帧打印位姿）的输出：系统名符合后端的判据，位姿在变。"""
    m = re.search(r'system "([^"]*)"', journal)
    need(m is not None, "测试画面客户端没有打印系统名：" + _tail(journal))
    rx = expect.get("system_name_regex")
    if rx:
        need(re.search(rx, m.group(1)) is not None, "系统名 %r 不符合 /%s/" % (m.group(1), rx))
    d = BARS_DONE_RE.search(journal)
    need(d is not None, "测试画面客户端没有正常结束：" + _tail(journal))
    frames, distinct = int(d.group(1)), int(d.group(2))
    need(frames >= 10 and distinct >= max(2, frames // 2),
         "位姿没有在变：%d 帧里只有 %d 个不同的头部位姿" % (frames, distinct))
    return "%s，%d 帧、%d 个不同的头部位姿" % (m.group(1), frames, distinct)


def s_e2e(c: Ctx) -> str:
    """整条链路：psl 起虚拟设备（设备模型后端）→ 模拟的协处理器经内核驱动给位姿 → Monado → 合成器 → 截图断言。"""
    from psl import emu, ppmcheck
    if E2E_BACKEND not in emu.list_backends():
        raise Skip("这份检出里没有后端 %s（local）" % E2E_BACKEND)
    be = emu.load_backend(E2E_BACKEND)
    pkg_file, missing = e2e_prereqs(be, C.WORK, C.image_exists, model_problem)
    if missing:
        raise Skip("后端 %s 的前提不全：%s" % (E2E_BACKEND, "；".join(missing)))
    if emu.is_running(EMU_INSTANCE):
        raise Skip("自测实例 %s 还在运行（--keep，或 stop 步骤没有完成）：同一时间只跑一个模拟器" % EMU_INSTANCE)
    exp = dict(be.get("selftest") or {})
    disp = exp["display"]
    t = ["-t", E2E_TARGET]
    parts: List[str] = []
    c.e2e["ran"] = True
    c.at("boot")
    try:
        c.psl("emu", "start", "--fresh", "--name", E2E_INSTANCE, "--backend", E2E_BACKEND,
              "--ssh-port", str(EMU_SSH_PORT), timeout=1800)
        restore_user_default(c)
        c.e2e["model"] = emu.model_identity(E2E_INSTANCE)       # reset 之前记下：实际跑的是哪个 QEMU
        parts.append(runner_summary(E2E_INSTANCE))
        c.psl("devkit", "install", *t, timeout=3600)
        _, out = c.psl("devkit", "status", *t)
        st = unit_states(out)
        want = ["unit " + u for u in be.get("guest_units") or []] + ["user-unit " + u for u in be.get("guest_user_units") or []]
        bad = ["%s=%s" % (w, st.get(w, "?")) for w in want if st.get(w) != "active"]
        need(not bad, "后端要求的单元没有运行：%s%s" % (", ".join(bad), _tail(out)))
        _, out = c.psl("shell", *t, "--", "pacman -Q %s 2>/dev/null; uname -r" % " ".join(E2E_GUEST_PACKAGES),
                       check_rc=None, timeout=120)
        c.e2e["guest_packages"] = parse_guest_packages(out)
        c.at("copro", "虚拟设备启动，开发层装好，单元在运行：%s" % (", ".join(want) or "（后端没有要求）"))
        # 1 协处理器：copro-cli 经内核驱动问设备模型
        probe = exp.get("copro_probe")
        if probe:
            _, out, err = c.psl("copro", *t, *probe["args"], timeout=300, stderr=True)
            need(re.search(probe["regex"], out) is not None,
                 "copro-cli 输出不符合 /%s/：%s" % (probe["regex"], _tail(_both(out, err))))
            parts.append("copro-cli 经驱动回答了 %s" % probe["args"][0])
        c.at("session", parts[-1] if parts else "后端没有给 copro_probe")
        # 2 图形会话就绪
        _, out, err = c.psl("shell", *t, "--",
                            "for i in $(seq 90); do systemctl --user is-active -q psl-session.target && break; sleep 1; done; "
                            "systemctl --user is-active psl-session.target", check_rc=None, stderr=True, timeout=300)
        need(out.strip().splitlines()[-1:] == ["active"], "图形会话没有就绪（psl-session.target）：" + _tail(_both(out, err)))
        c.at("pose", "psl-session.target 是 active")
        # 3 位姿：OpenXR 样例（STAGE 空间的高度、VALID+TRACKED 比例、时间戳）
        rc, out, err = c.psl("run", *t, str(SAMPLE), "--no-build", "--", "--frames", str(RUN_FRAMES), "--check",
                             "--space", "stage", check_rc=None, timeout=900, stderr=True)
        try:
            parts.append(analyze_run(out, rc, exp, min_frames=int(RUN_FRAMES * 2 / 3)))
        except StepFail as e:
            raise StepFail("%s%s" % (e, _err_tail(err)))
        for spec in exp.get("logs") or []:
            _, o, e = c.psl("logs", *t, *spec["args"], "-n", "3000", stderr=True)
            need(re.search(spec["regex"], o) is not None,
                 "psl logs %s 里没有 /%s/：%s" % (" ".join(spec["args"]), spec["regex"], _tail(_both(o, e))))
        c.at("ap-scanout", parts[-1])
        # 4 出图：测试画面客户端 + 截图
        if pkg_file is not None:
            share = emu.instance_dir(E2E_INSTANCE) / "share"
            shutil.copy2(str(pkg_file), str(share / pkg_file.name))
            c.psl("shell", *t, "--", "sudo pacman -U --noconfirm --noprogressbar /mnt/host/%s" % shlex.quote(pkg_file.name),
                  timeout=600)
        client = " ".join(shlex.quote(x) for x in disp["client"])
        c.psl("shell", *t, "--", "systemd-run --user --quiet --collect --unit=psl-selftest-e2e %s" % client, timeout=120)
        shot = c.tmp / "e2e-shot.ppm"
        problems = ["还没有截图"]
        deadline = time.time() + E2E_SHOT_TIMEOUT
        nshots = 0
        while time.time() < deadline:
            time.sleep(8)
            c.psl("emu", "screenshot", "--name", E2E_INSTANCE, "-o", str(shot), timeout=120)
            nshots += 1
            problems = ppmcheck.check_quadrants(shot.read_bytes(), disp["size"], disp["viewports"])
            c.write("截图 %d：%s\n" % (nshots, "符合" if not problems else "；".join(problems[:3])))
            if not problems:
                break
        keep = C.OUT / "selftest" / ("e2e-%s.ppm" % ("ok" if not problems else "bad"))   # 二进制：放 out/，不进 logs/
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(shot), str(keep))
        need(not problems, "截图不符合测试画面（%s）：%s" % (C.rel(keep), "；".join(problems[:4])))
        c.at("client", "截图 %dx%d，%d 个视口的象限颜色全部符合（第 %d 张）"
             % (disp["size"][0], disp["size"][1], len(disp["viewports"]), nshots))
        c.psl("shell", *t, "--", "systemctl --user stop psl-selftest-e2e.service", check_rc=None, timeout=120)
        _, jout = c.psl("shell", *t, "--", "journalctl --user -u psl-selftest-e2e.service --no-pager -o cat | "
                        "grep -E 'system \"|done,|rror' | tail -n 20", check_rc=None, timeout=120)
        parts.append(analyze_bars(jout, exp))
        c.at(None, parts[-1])
        parts.append("截图 %dx%d，%d 个视口的象限颜色全部符合（第 %d 张，%s）"
                     % (disp["size"][0], disp["size"][1], len(disp["viewports"]), nshots, C.rel(keep)))
    finally:
        try:
            c.psl("emu", "stop", "--name", E2E_INSTANCE, timeout=600, check_rc=None)
            c.psl("emu", "reset", "--name", E2E_INSTANCE, "--force", timeout=600, check_rc=None)
        finally:
            restore_user_default(c)
    return "后端 %s：%s" % (E2E_BACKEND, "；".join(parts))


STEPS: List[Tuple[str, str, Callable[[Ctx], str]]] = [
    ("unit", "单元测试", s_unit),
    ("doctor", "宿主检查", s_doctor),
    ("sdk", "SDK 镜像", s_sdk),
    ("cross", "交叉工具链模式", s_cross),
    ("pkgs", "目标包", s_pkgs),
    ("repo", "基础层仓库", s_repo),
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
    ("provision", "安装/还原演练（模拟设备）", s_provision),
    ("image", "镜像信息/校验", s_image),
    ("stop", "关闭并删除模拟器", s_emu_stop),
    ("e2e", "端到端出图（设备模型后端）", s_e2e),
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


def selftest_argv(args) -> List[str]:
    """这次运行的命令行（证据记录的复现命令）。"""
    argv = ["selftest"]
    for flag, on in (("--quick", args.quick), ("--keep", args.keep), ("--keep-going", args.keep_going)):
        if on:
            argv.append(flag)
    for n in args.only or []:
        argv += ["--only", n]
    for n in args.skip or []:
        argv += ["--skip", n]
    if args.start:
        argv += ["--from", args.start]
    return argv


def _default_runner() -> str:
    try:
        from psl import emu
        return emu.default_runner()
    except Exception:
        return "?"


def build_evidence(c: Ctx, results: List[Tuple[str, str, str, float, str]], argv: List[str],
                   backend: Optional[Dict], docker: bool = True) -> Dict:
    """这次自测的证据记录（psl evidence；格式见 psl/evidence.py）。检查点 = e2e 步骤走过的几处 + 模型一侧
    的几处（SKIP：归 psl displaytest）：自测只看 AP 侧的扫描输出，记录里要看得出这一点。"""
    from psl import displaytest as D
    from psl import evidence as E
    stages = e2e_stages()
    e2e = next((r for r in results if r[0] == "e2e"), None)
    skipped = ["步骤 %s：%s" % (r[0], r[4]) for r in results if r[2] == "SKIP"]
    if e2e is None:
        for st in stages:
            st["status"], st["actual"] = "SKIP", "这次运行没有选 e2e 步骤"
        skipped.append("e2e 的检查点：这次运行没有选 e2e 步骤")
    elif e2e[2] == "SKIP" or not c.e2e["ran"]:
        for st in stages:
            st["status"], st["actual"] = "SKIP", e2e[4]
    else:
        E.settle(stages, c.e2e["reached"], c.e2e["current"] if e2e[2] == "FAIL" else None, c.e2e["detail"], e2e[4])
    why = "psl selftest 不跑这一段（只看 AP 侧的扫描输出）：模型一侧由 psl displaytest 验证，结果在它自己的证据记录里"
    stages += D.model_stages("SKIP", why)
    skipped.append("模型一侧的检查点（%s）：%s" % (" ".join(D.MODEL_STAGE_IDS), why))
    versions = E.collect_versions(backend, docker=docker)
    versions["base_kernel"] = E.collect_versions({"name": "stageA"}, docker=False)["kernel"]   # 前 20 步用的内核
    versions["guest_packages"] = c.e2e["guest_packages"]
    mi = c.e2e.get("model")
    if mi and isinstance(versions.get("model"), dict):     # e2e 实际用的 QEMU（原生时是二进制和它的 sha256，不是镜像）
        versions["model"]["runner"] = mi.get("runner")
        if mi.get("runner") == "native":
            versions["model"].update({"qemu_binary": mi.get("qemu_binary"), "qemu_binary_sha256": mi.get("qemu_binary_sha256"),
                                      "qemu_version": mi.get("qemu_version"), "accel": mi.get("accel"),
                                      "machine": mi.get("machine"), "qemu_image_id": None})
    steps = [{"name": n, "title": t, "status": st, "seconds": round(dt, 1), "detail": d}
             for n, t, st, dt, d in results]
    return E.make_record(
        "selftest", E.new_run_id("selftest"), versions=versions, inputs=E.collect_inputs(backend),
        mode=E.mode_of(backend), stages=stages, steps=steps, skipped=skipped,
        repro=["tools/workspace.py psl " + C.quote(argv)], log="logs/" + c.log.name, level="synthetic",
        assumptions=["出图只核对 AP 侧虚拟显卡的扫描输出，没有经过设备模型的显示部分",
                     "bypass 链路帧左右对半分（每眼 1776×3840），没有旋转——布局是推测，要上机确认"])


def write_evidence(c: Ctx, results, args) -> Optional[str]:
    """写证据记录；出错只记一条备注，不影响自测的结果。返回 run_id。"""
    try:
        from psl import emu
        from psl import evidence as E
        be = emu.load_backend(E2E_BACKEND) if E2E_BACKEND in emu.list_backends() else None
        # 只在 Docker 是必需的运行方式下才向它查镜像号（原生 + Builder VM 时不碰 Docker，M5.9）
        from psl import doctor
        rec = build_evidence(c, results, selftest_argv(args), be, docker=C.have("docker") and doctor.docker_required())
        path = E.save(rec)
        c.write("\n证据记录：%s\n%s" % (C.rel(path), E.render(rec)))
        return rec["run_id"]
    except Exception as e:                      # 证据记录是附带产物
        c.notes.append("没能写证据记录：%s: %s" % (type(e).__name__, e))
        return None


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
    c.write("设备虚拟机的运行方式 %s（PSL_EMU_RUNNER=%s，PSL_EMU_ACCEL=%s）；构建后端 PSL_BUILD_BACKEND=%s\n" % (
        _default_runner(), os.environ.get("PSL_EMU_RUNNER") or "-", os.environ.get("PSL_EMU_ACCEL") or "-",
        os.environ.get("PSL_BUILD_BACKEND") or "-（命令自己的默认）"))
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
    rid = write_evidence(c, results, args)
    if rid:
        summary += "\n证据记录：out/evidence/%s/record.json（psl evidence show %s）" % (rid, rid)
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
    p.add_argument("--quick", action="store_true", help="复用已有的包、跳过基础层仓库的重建检查和镜像 sha256 全量校验")
    p.add_argument("--keep", action="store_true",
                   help="结束后（某步失败时也一样）让自测实例 %s 继续运行，不删除" % EMU_INSTANCE)
    p.add_argument("--keep-going", action="store_true", help="某步失败后继续后面的步骤")
    p.add_argument("--only", action="append", metavar="步骤", help="只跑指定步骤（可多次）")
    p.add_argument("--skip", action="append", metavar="步骤", help="跳过指定步骤（可多次）")
    p.add_argument("--from", dest="start", metavar="步骤", help="从某一步开始")
    p.set_defaults(func=cmd_selftest)
