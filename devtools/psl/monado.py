"""psl monado test / replay：monado/pico-swan（构建副本里是 WORK/monado-pico）的独立驱动构建和测试，以及 M4 的整链回放
（simulator/tests/in-container.sh），都在 Builder VM 里，不用 Docker。

原来只有 Docker 路径（monado-pico/docker/run.sh：debian:bookworm 的 monado-pico-build 镜像，/src = WORK 只读，
/build = 命名卷 monado-pico-build）。这里在 Builder VM 的 SDK 根上的一次性 chroot 里（builder.sdk_run）原样运行同一批
docker/*.sh 脚本，挂载点相同：
  /src/monado-pico  WORK/monado-pico（只读；Monado 工作树在 monado-pico/monado，apply-patch.sh 生成）
  /src/pico-copro   WORK/pico-copro（只读）
  /build            虚拟机缓存盘上的 vol 目录 monado-pico-build：运行之间留着（相当于 docker 的命名卷），第二次起增量编译
  /ddc              --ddc 给的目录（只读；用户自己设备的 DDC 表，只在给了时挂，只打印汇总数字）
步骤（按这个顺序；build 失败就停，其余步骤都跑完再按是否全部通过给退出码）：
  build    docker/build.sh：复制源码 → cmake → ninja → ctest（与 CI 相同）
  tests    docker/run-tests.sh：两种配置各跑一遍 tests_pico_swan；挂了 /ddc 时再跑 [ddc-real]
  sim      docker/run-sim.sh：[sim] 隐藏测试，再用 sim 数据源起 monado-service（null 合成器）跑 6 秒
  service  docker/run-service.sh 6：合成数据源的 monado-service 冒烟（monado-cli probe、monado-ctl、SIGINT 正常退出）
  asan     docker/run-asan.sh：ASan + UBSan 单独编 tests_pico_swan，跑两种配置、[ddc-real]（挂了 /ddc 时）和 [sim]
  copro    docker/run-copro-sim.sh：pico-copro 的 make check（普通 + ASan/UBSan）和 copro-cli 经垫片读 copro-sim
默认 build + tests；--sim、--service、--asan、--copro 加上对应步骤，--all 全部。monado-service 的 null 合成器要 Vulkan
驱动：SDK 根建在阶段 A 的 rootfs 上，里面已经有 vulkan-swrast（Mesa 的 lavapipe，llvmpipe 设备）和 vulkan-icd-loader，
不用另装（2026-12-14 实测）。ninja 的并行数按虚拟机内存定（NINJA_JOBS，每个任务 1.5 GB：默认 4 CPU / 4096 MB 时 -j2，
-j4 会在 Eigen 的文件上被 OOM 杀掉），--jobs 可改。SDK 根没有 clang：垫片 shim.so 用 gcc 编（脚本里 SHIM_CC 自动退到
gcc；devtools 的 psl-copro-sim 包也这样编）。Docker 镜像里仍用 clang。

psl monado replay：simulator/tests/run.sh 的默认后端。挂载和 docker/run.sh 相同（/src = WORK 只读，/build = 同一个 vol），
另把 WORK/simulator/out 可写地挂到 /out（bind：结束后只把改动写回），原样运行 simulator/tests/in-container.sh。
/build 里要已经有 psl monado test 编好的 Monado（--build 先增量编一遍）。
"""
from __future__ import annotations

import os
import shlex
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from psl import common as C

STEPS = ("build", "tests", "sim", "service", "asan", "copro")
DEFAULT_STEPS = ("build", "tests")
VOLUME = "monado-pico-build"             # 与 docker/run.sh 的命名卷同名（这里是虚拟机缓存盘上的目录）
SRC_IN = "/src/monado-pico"
COPRO_IN = "/src/pico-copro"
DDC_IN = "/ddc"
STEP_CMD = {
    "build": "sh %s/docker/build.sh" % SRC_IN,
    "tests": "sh %s/docker/run-tests.sh" % SRC_IN,
    "sim": "sh %s/docker/run-sim.sh" % SRC_IN,
    "service": "sh %s/docker/run-service.sh 6" % SRC_IN,
    "asan": "sh %s/docker/run-asan.sh" % SRC_IN,
    "copro": "sh %s/docker/run-copro-sim.sh" % SRC_IN,
}
# 每一步日志里留给摘要的行：Catch2 的总数、ctest 的总数、ASan/UBSan 和 pico-copro 检查的结论
SUMMARY_RE = (r"All tests passed|test cases|assertions|tests passed|tests failed|FAILED|ASan/UBSan:|"
              r"[0-9]+ checks, |pico-copro checks:|^ddc-real|still running after|exited after SIGINT|exited early|"
              r"did not exit after SIGINT|name: llvmpipe")


def monado_dir() -> Path:
    return C.WORK / "monado-pico"


def source_problems() -> List[str]:
    """WORK 里缺了什么（缺 Monado 工作树时要先 apply-patch.sh，那一步要联网克隆）。"""
    probs = []
    if not (monado_dir() / "monado" / "src" / "xrt" / "drivers" / "pico_swan").is_dir():
        probs.append("没有打好补丁的 Monado 工作树 %s（先运行 %s：克隆 Monado v25.1.0 并打 pico_swan 补丁，要联网）"
                     % (C.rel(monado_dir() / "monado"), C.rel(monado_dir() / "apply-patch.sh")))
    if not (C.WORK / "pico-copro" / "src").is_dir():
        probs.append("没有 %s（tools/workspace.py prepare）" % C.rel(C.WORK / "pico-copro"))
    return probs


def select_steps(sim: bool = False, asan: bool = False, copro: bool = False, all_: bool = False,
                 no_build: bool = False, service: bool = False) -> List[str]:
    want = set(DEFAULT_STEPS)
    if all_:
        want = set(STEPS)
    if sim:
        want.add("sim")
    if service:
        want.add("service")
    if asan:
        want.add("asan")
    if copro:
        want.add("copro")
    if no_build:
        want.discard("build")
    return [s for s in STEPS if s in want]


def inner_script(steps: Sequence[str], clean: bool = False) -> str:
    """SDK 根里运行的驱动脚本（sh）：依次运行各步骤的 docker/*.sh，日志 tee 到 /build/logs/<步骤>.log，最后打印摘要。"""
    bad = [s for s in steps if s not in STEP_CMD]
    if bad:
        C.die("未知的步骤：%s" % " ".join(bad))
    lines = ["set -u", "rc=0", "mkdir -p /build/logs"]
    if clean:
        lines.append("rm -rf /build/out /build/monado /build/pico-copro /build/asan /build/sim")
    lines.append("t0=$(date +%s)")
    for s in steps:
        log = "/build/logs/%s.log" % s
        lines.append("echo \"== psl monado test: %s\"; t=$(date +%%s)" % s)
        # 管道的退出码取第一个命令的（sh 没有 pipefail）：退出码先写进文件
        lines.append("{ %s; echo $? > /build/logs/%s.rc; } 2>&1 | tee %s" % (STEP_CMD[s], s, log))
        lines.append("r=$(cat /build/logs/%s.rc); echo \"== %s: 退出码 $r，$(( $(date +%%s) - t )) 秒\"" % (s, s))
        if s == "build":
            lines.append("[ \"$r\" = 0 ] || { echo '== 构建失败，后面的步骤不跑'; exit \"$r\"; }")
        else:
            lines.append("[ \"$r\" = 0 ] || rc=1")
    lines.append("echo '== psl monado test 摘要'")
    for s in steps:
        lines.append("echo \"-- %s（退出码 $(cat /build/logs/%s.rc)）\"; grep -E %s /build/logs/%s.log || true"
                     % (s, s, shlex.quote(SUMMARY_RE), s))
    lines.append("echo \"== 共 $(( $(date +%s) - t0 )) 秒，$([ \"$rc\" = 0 ] && echo 全部通过 || echo 有失败)\"")
    lines.append("exit $rc")
    return "\n".join(lines) + "\n"


def mounts(ddc: Optional[Path] = None) -> List[Tuple[object, str, str]]:
    m: List[Tuple[object, str, str]] = [(monado_dir(), SRC_IN, "ro"), (C.WORK / "pico-copro", COPRO_IN, "ro"),
                                        (VOLUME, "/build", "vol")]
    if ddc is not None:
        m.append((ddc, DDC_IN, "ro"))
    return m


MB_PER_JOB = 1536                        # 编 Monado 时一个 cc1plus 最多约 1.2 GB（Eigen 的 m_base.cpp）


def ninja_jobs(cpus: int, mem_mb: int, override: Optional[int] = None) -> int:
    """ninja 的并行数：不超过 CPU 数，每个任务留 MB_PER_JOB 内存。Builder VM 默认 4 CPU / 4096 MB，按 CPU 开 4 个
    会被 OOM 杀掉（实测在 m_base.cpp 上），所以是 2。"""
    if override:
        return max(1, override)
    return max(1, min(cpus, mem_mb // MB_PER_JOB))


def check_ddc(ddc: Optional[str]) -> Optional[Path]:
    if not ddc:
        return None
    d = Path(ddc).expanduser().resolve()
    if not (d / "left.yaml").is_file():
        C.die("%s 里没有 left.yaml（--ddc 要指向用户自己设备的 DDC 表目录）" % d)
    return d


def cmd_test(args) -> int:
    probs = source_problems()
    if probs:
        C.die("\n  ".join(probs))
    steps = select_steps(sim=args.sim, asan=args.asan, copro=args.copro, all_=args.all, no_build=args.no_build,
                         service=getattr(args, "service", False))
    ddc = check_ddc(args.ddc)
    from psl import builder as BV
    C.info("monado/pico-swan：在 Builder VM 的 SDK 根里运行 %s%s（/build = 虚拟机里的 vol %s）"
           % (" → ".join(steps), "，DDC 表只读挂在 /ddc" if ddc else "", VOLUME))
    t0 = time.time()
    with BV.vm_session(cpus=args.cpus, mem=args.mem) as p:
        ri = BV.run_info(p)
        jobs = ninja_jobs(int(ri.get("cpus") or BV.DEFAULT_CPUS), int(ri.get("mem") or BV.DEFAULT_MEM), args.jobs)
        C.info("ninja -j%d（虚拟机 %s CPU、%s MB）" % (jobs, ri.get("cpus", "?"), ri.get("mem", "?")))
        cp = BV.sdk_run(["sh", "-c", inner_script(steps, clean=args.clean)], mounts=mounts(ddc), user="root",
                        env={"NINJA_JOBS": str(jobs)}, network=False, caches=False, workdir="/build",
                        name="monado-test", p=p)
    C.info("psl monado test：退出码 %d，%.0f 秒" % (cp.returncode, time.time() - t0))
    return cp.returncode


# ---------------------------------------------------------------- psl monado replay（M4 的整链回放）
REPLAY_SCRIPT = "/src/simulator/tests/in-container.sh"
# simulator/tests/run.sh 认的环境变量：有就原样传进去（含义见 run.sh 开头）
REPLAY_ENV = ("SCENARIO", "FRAMES", "REALTIME_LOOP", "HOGS", "STALL_PROC", "STALL_MS", "STALL_EVERY", "MONADO_SRC")
SERVICE_BIN = "/build/out/src/xrt/targets/service/monado-service"


def replay_out() -> Path:
    return C.WORK / "simulator" / "out"


def replay_mounts() -> List[Tuple[object, str, str]]:
    """和 monado-pico/docker/run.sh 相同：/src = WORK 只读、/build = 命名卷；再加 run.sh 给的 /out（可写）。"""
    return [(C.WORK, "/src", "ro"), (VOLUME, "/build", "vol"), (replay_out(), "/out", "bind")]


def replay_script(build: bool = False) -> str:
    """SDK 根里运行的脚本：--build 时先增量编 Monado（还没配置过就完整构建），然后原样运行 in-container.sh。"""
    lines = ["set -u"]
    if build:
        lines.append("if [ -f /build/out/build.ninja ]; then sh %s/docker/rebuild.sh all || exit $?; "
                     "else sh %s/docker/build.sh || exit $?; fi" % (SRC_IN, SRC_IN))
    lines.append("[ -x %s ] || { echo '没有编好的 Monado（%s）：先 psl monado test，或加 --build'; exit 3; }"
                 % (SERVICE_BIN, SERVICE_BIN))
    lines.append("exec sh %s" % REPLAY_SCRIPT)
    return "\n".join(lines) + "\n"


def replay_env(jobs: int, environ: Optional[Dict[str, str]] = None) -> Dict[str, Optional[str]]:
    env = os.environ if environ is None else environ
    out: Dict[str, Optional[str]] = {"NINJA_JOBS": str(jobs)}
    out.update({k: env[k] for k in REPLAY_ENV if env.get(k)})
    return out


def cmd_replay(args) -> int:
    probs = source_problems()
    if not (C.WORK / "simulator" / "tests" / "in-container.sh").is_file():
        probs.append("没有 %s（tools/workspace.py prepare）" % C.rel(C.WORK / "simulator"))
    if probs:
        C.die("\n  ".join(probs))
    replay_out().mkdir(parents=True, exist_ok=True)
    from psl import builder as BV
    C.info("M4 整链回放：在 Builder VM 的 SDK 根里运行 simulator/tests/in-container.sh%s（/build = vol %s，"
           "/out = %s）" % ("，先增量编 Monado" if args.build else "", VOLUME, C.rel(replay_out())))
    t0 = time.time()
    with BV.vm_session(cpus=args.cpus, mem=args.mem) as p:
        ri = BV.run_info(p)
        jobs = ninja_jobs(int(ri.get("cpus") or BV.DEFAULT_CPUS), int(ri.get("mem") or BV.DEFAULT_MEM), args.jobs)
        cp = BV.sdk_run(["sh", "-c", replay_script(build=args.build)], mounts=replay_mounts(), user="root",
                        env=replay_env(jobs), network=False, caches=False, workdir="/build", name="m4-replay", p=p)
    C.info("psl monado replay：退出码 %d，%.0f 秒" % (cp.returncode, time.time() - t0))
    return cp.returncode


def register(sub) -> None:
    p = sub.add_parser("monado", help="monado/pico-swan 的独立驱动构建和测试、M4 整链回放（Builder VM，不用 Docker）",
                       description="在 Builder VM 的 SDK 根里原样运行 monado-pico/docker/ 下的构建和测试脚本（Docker 路径的"
                                   "等价物）。说明见 monado/pico-swan/README.md。")
    sp = p.add_subparsers(dest="monado_cmd", metavar="<子命令>")
    q = sp.add_parser("test", help="构建 tests_pico_swan（cmake + ninja + ctest），两种配置各跑一遍",
                      description="默认 build + tests（docker/build.sh、docker/run-tests.sh）。构建目录留在虚拟机里"
                                  "（vol %s），第二次起增量编译。" % VOLUME)
    q.add_argument("--sim", action="store_true", help="再跑 docker/run-sim.sh：copro-sim 的隐藏测试 [sim]，"
                   "再用 sim 数据源起 monado-service（null 合成器，lavapipe）")
    q.add_argument("--service", action="store_true", help="再跑 docker/run-service.sh：合成数据源的 monado-service 冒烟")
    q.add_argument("--asan", action="store_true", help="再跑 ASan + UBSan（docker/run-asan.sh）")
    q.add_argument("--copro", action="store_true", help="再跑 pico-copro 的检查（docker/run-copro-sim.sh）")
    q.add_argument("--all", action="store_true", help="全部步骤：build、tests、sim、service、asan、copro")
    q.add_argument("--no-build", action="store_true", help="不重新构建（用 vol 里上一次的构建）")
    q.add_argument("--clean", action="store_true", help="先清空 vol 里的构建目录（完整重编）")
    q.add_argument("--ddc", metavar="目录", help="用户自己设备的 DDC 表目录（只读挂到 /ddc，跑 [ddc-real]，只打印汇总数字）")
    q.add_argument("--jobs", type=int, default=None, help="ninja 的并行数（默认按虚拟机的 CPU 和内存：每个任务 %d MB）"
                   % MB_PER_JOB)
    q.add_argument("--cpus", type=int, default=None, help="虚拟机没运行时以这么多 CPU 启动")
    q.add_argument("--mem", type=int, default=None, help="虚拟机没运行时以这么多内存（MB）启动")
    q.set_defaults(func=cmd_test)
    r = sp.add_parser("replay", help="M4 的整链回放（simulator/tests/in-container.sh），simulator/tests/run.sh 的默认后端",
                      description="在 Builder VM 的 SDK 根里原样运行 simulator/tests/in-container.sh：录制 → copro-sim 回放 → "
                                  "pico_swan → monado-service（null 合成器，lavapipe）→ 房间应用，比较和反向用例。挂载同 "
                                  "docker/run.sh，结果写到 WORK/simulator/out。环境变量 %s 原样传入。"
                                  % "、".join(REPLAY_ENV))
    r.add_argument("--build", action="store_true", help="先增量编 Monado（docker/rebuild.sh all；还没配置过就 build.sh）")
    r.add_argument("--jobs", type=int, default=None, help="--build 时 ninja 的并行数")
    r.add_argument("--cpus", type=int, default=None, help="虚拟机没运行时以这么多 CPU 启动")
    r.add_argument("--mem", type=int, default=None, help="虚拟机没运行时以这么多内存（MB）启动")
    r.set_defaults(func=cmd_replay)
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])
