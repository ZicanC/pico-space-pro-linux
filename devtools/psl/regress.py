"""psl build system / psl test all：全量构建和全量回归（M5.9）。

  psl build system [--only 步骤,…] [--skip 步骤,…] [--no-docker] [--list]
  psl test all     [--only 步骤,…] [--skip 步骤,…] [--no-docker] [--quick] [--list]

两条命令都按一张步骤表依次运行各模块自己的入口（脚本在 WORK 里，经 tools/workspace.py 准备好的构建副本），
不重写各模块的构建和判据。每一步：日志、用时、退出码；运行期间每两秒采一次宿主上所有 qemu-system 进程的
常驻内存之和，记下峰值；子进程的 CPU 时间。前提不满足的步骤记为“跳过”并写原因，单列，不计入通过。

--no-docker：PATH 最前面放一个 docker 替身，任何调用都记进日志并以 127 失败，DOCKER_HOST 指向不存在的套接字。
某一步调用过 docker，这一步就判失败（“回退到 Docker”），哪怕它自己的退出码是 0。这是 M5.9“确认不会回退调用
Docker”的检查；真正没有装 Docker 的机器上它什么也不拦，结果相同。

psl build system 里用到 Builder VM 的步骤（表里 "vm": True）共用一次开机：第一个这样的步骤之前启动虚拟机，
全部跑完再关机。各步骤自己的 psl builder job --start / sdk-run 看到虚拟机已经在运行就直接用、用完不关，
所以每一步不再各自开关机一次（每次约 8 秒）。构建内容不变：步骤本来就支持在已经运行的虚拟机上跑。
虚拟机在这次运行之前就已经开着的，不关。--vm-per-step 恢复每步各自开关机。

步骤可以带 "check"：先跑这条命令（不开虚拟机），退出 0 表示产物已是最新，这一步记为通过（"已是最新"），命令本身不跑，
也不为它开虚拟机；退出 3（CHECK_NO_VM）表示要跑命令但用不到 Builder VM；别的退出码照常跑。--gpu venus 用的五步
（venus-host、venus-qemu、venus-guest-mesa、venus-kernel-emu、venus-kernel-hmd，M5.10）这样做：输入没变时几秒内过去。
它们只在选用了 Venus 的 macOS 宿主上跑：设了 PSL_VENUS=1，或者 WORK/gpu/venus/prefix 已经存在（以前建过宿主后端）；
PSL_VENUS=0 一律不跑。venus-qemu 和两个内核另外要宿主后端已经建好（virglrenderer.pc）。不满足时跳过并写原因：没用 Venus
的机器上默认路径（Lavapipe）的构建不变慢，也不会去联网取 Venus 的输入。它们排在步骤表最后，失败时也不挡住默认路径的步骤。
步骤可以带 "check_skip"：check 的退出码交给它，它返回原因时这一步记为跳过（不跑命令）。venus-host 用它：本机和
host.lock 不符（brew upgrade、命令行工具更新之后，check 退出 4）时，只有明确设了 PSL_VENUS=1 才照常构建并报失败；
只是因为 WORK/gpu/venus/prefix 在而选上的，记为跳过并列出不符的项，默认的 psl build system 不因此变红。

macos-app（M5.12，交互式模拟器的 macOS 应用 PSLSim）两张表里各有一步：构建（simulator/macos-app/build-app.py，
带 check，输入没变时一两秒内判为最新）和测试（build-app.py --test：swift test 加替身端到端自测，也在 --quick 里）。
测试表里还有 sim-app-fast、sim-app-debug 和 sim-app-full-bypass：应用的核心对真 QEMU 跑一遍（build-app.py --real，要开 QEMU，
不在 --quick 里）。都不用 Builder VM；不在 macOS 上或没有 swift 时跳过并写原因，默认的构建和回归照样是绿的。

结果：WORK/devtools/out/regress/<时间>-<命令>/report.json 和 summary.md（每步一行）。
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from psl import common as C

PSL = [sys.executable, "-B", str(C.DEVTOOLS / "bin" / "psl")]


def _exists(*rel: str) -> Optional[str]:
    missing = [r for r in rel if not (C.WORK / r).exists()]
    return ("缺少 " + "、".join(missing)) if missing else None


CHECK_NO_VM = 3                          # 步骤的 "check" 退出 3：要跑命令，但用不到 Builder VM
VENUS_PREFIX = "gpu/venus/prefix"
VENUS_HOST = VENUS_PREFIX + "/lib/pkgconfig/virglrenderer.pc"


def _venus_opt_in() -> Optional[str]:
    """--gpu venus 的构建步骤（M5.10）只在选用了 Venus 的 macOS 宿主上跑：PSL_VENUS=1，或者 WORK/gpu/venus/prefix
    已经存在（以前建过宿主后端）。PSL_VENUS=0 一律不跑。没选用的机器上不构建、不联网取 Venus 的输入。"""
    if sys.platform != "darwin":
        return "Venus 路线只在 macOS 宿主上（MoltenVK）"
    opt = os.environ.get("PSL_VENUS", "")
    if opt == "0":
        return "PSL_VENUS=0，不编 Venus 的部分"
    if opt != "1" and not (C.WORK / VENUS_PREFIX).is_dir():
        return ("没有选用 Venus（没有 %s，也没有设 PSL_VENUS=1；要用 --gpu venus 就设 PSL_VENUS=1 跑一次），不编 Venus 的部分"
                % VENUS_PREFIX)
    return None


_SWIFT: Dict[str, Optional[str]] = {}


def _swift() -> Optional[str]:
    """macOS 应用（M5.12）：只在有 swift 的 macOS 宿主上构建和测试，别处跳过并写原因，系统构建照样是绿的。"""
    if "why" not in _SWIFT:
        why = None
        if sys.platform != "darwin":
            why = "macOS 应用只在 macOS 上构建"
        elif not shutil.which("swift"):
            why = "没有 swift（Xcode 命令行工具），跳过 macOS 应用"
        else:
            try:
                rc = subprocess.run(["swift", "--version"], capture_output=True, timeout=60).returncode
            except (OSError, subprocess.SubprocessError):
                rc = -1
            if rc != 0:
                why = "swift 运行不了，跳过 macOS 应用"
        _SWIFT["why"] = why
    return _SWIFT["why"]


VENUS_LOCK_MISMATCH = 4                  # build-host.sh --check：本机和 host.lock 不符


def _venus_host_check_skip(rc: int, text: str) -> Optional[str]:
    """venus-host 的 check 退出 4（本机和 host.lock 不符）：设了 PSL_VENUS=1 就照常构建（build-host.sh 会拒绝并报失败），
    否则（只因为 prefix 在而选上）记为跳过，原因里列出不符的项。"""
    if rc != VENUS_LOCK_MISMATCH or os.environ.get("PSL_VENUS") == "1":
        return None
    items = [l.split("：", 1)[1] for l in text.splitlines() if l.startswith("和 host.lock 不符：")]
    return ("本机和 simulator/gpu/venus/host.lock 不符（%s）。没有设 PSL_VENUS=1，跳过；要构建：装回锁里的版本（或 brew pin），"
            "或确认新版本可用后 build-host.sh --update-lock（改的是本机记录，不要随手提交）" % "；".join(items or ["见日志"]))


def _venus() -> Optional[str]:
    """venus-qemu 和两个内核：选用了 Venus，并且宿主后端已经建好（venus-host 一步或 build-host.sh）。"""
    why = _venus_opt_in()
    if why:
        return why
    if not (C.WORK / VENUS_HOST).is_file():
        return ("没有 Venus 宿主后端（%s；venus-host 一步或 simulator/gpu/venus/build-host.sh 建它），不编 Venus 的部分"
                % VENUS_HOST)
    return None


def _venus_kernel(variant: str) -> Dict:
    return {"name": "venus-kernel-" + ("emu" if variant == "emu" else "hmd"), "vm": True, "pre": _venus,
            "title": "Venus 客体内核（阶段 B %s 变体 + virtio-gpu 回移补丁，--gpu venus 用）" % variant,
            "check": [sys.executable, "simulator/gpu/venus/kernel-build.py", variant, "--check"],
            "cmd": [sys.executable, "simulator/gpu/venus/kernel-build.py", variant], "timeout": 7200}


# 步骤：名字、说明、命令（相对 WORK 运行）、前提检查（返回 None 表示满足，否则是跳过的原因）、超时（秒）。
BUILD_STEPS: List[Dict] = [
    # status 不管有没有初始化都退出 0：按 JSON 的 initialized 判断，没有就 init（干净检出里就是从固定输入初始化）
    {"name": "builder", "title": "Builder VM 就绪（没有就初始化）",
     "cmd": ["bash", "-c", "if %s builder status --json 2>/dev/null | %s -c 'import json,sys; "
             "sys.exit(0 if json.load(sys.stdin).get(\"initialized\") else 1)'; then %s builder status | head -n 20; "
             "else %s builder init; fi" % (" ".join(PSL), sys.executable, " ".join(PSL), " ".join(PSL))], "timeout": 1800},
    {"name": "vivian-qemu", "title": "macOS 版 Vivian QEMU", "cmd": [sys.executable, "stageb-qemu/qemu/build-qemu-macos.py"],
     "pre": lambda: None if sys.platform == "darwin" else "只在 macOS 上", "timeout": 3600},
    {"name": "stagea-kernel", "vm": True, "title": "阶段 A 测试内核", "cmd": ["bash", "stageA/kernel-test/build-test-kernel.sh"], "timeout": 7200},
    {"name": "stagea-rootfs", "vm": True, "title": "阶段 A rootfs", "cmd": ["bash", "stageA/rootfs/build-rootfs.sh"], "timeout": 7200},
    {"name": "stagea-initramfs", "vm": True, "title": "阶段 A initramfs", "cmd": ["bash", "stageA/initramfs/build-initramfs.sh"], "timeout": 3600},
    {"name": "stageb-kernel-emu", "vm": True, "title": "阶段 B emu 内核与 Vivian 驱动", "cmd": ["bash", "stageb-qemu/scripts/b10k-build.sh", "all"],
     "timeout": 7200},
    {"name": "stageb-kernel-hmd", "vm": True, "title": "阶段 B emu-hmd 内核", "cmd": ["bash", "stageb-qemu/scripts/b11-hmd-build.sh", "all"],
     "timeout": 7200},
    # 开屏工具 psl-vst-ap（displaytest 和完整模式要用；M5.9 干净检出里发现系统构建没有这一步）
    {"name": "stageb-display-tools", "vm": True, "title": "阶段 B 开屏工具（psl-vst-ap、psl-bddisplay）",
     "cmd": ["bash", "stageb-qemu/scripts/b12-build-ap.sh", "tools"], "timeout": 1800},
    {"name": "stageb-dfs-decoder", "vm": True, "title": "阶段 B 的 DFS 参考解码器（displaytest DPU 的独立对照）及其自测",
     "cmd": ["bash", "stageb-qemu/userspace/dfs/build.sh", "all"], "timeout": 1800},
    {"name": "compositor-kernel", "vm": True, "title": "合成器测试内核", "cmd": ["bash", "compositor/kernel/build-kernel.sh"], "timeout": 7200},
    {"name": "compositor-pkgs", "vm": True, "title": "合成器软件包", "cmd": ["bash", "compositor/pkgs/build-pkgs.sh"], "timeout": 7200},
    # 基础仓库要在合成器 rootfs 之前（它装 psl-copro-sim）。本机锁（out/repo/psl.local）和签名密钥每台机器各有：
    # 干净检出里先建密钥，--update-lock 只给本机锁添条目（入库的 base/versions.lock 按锁重建、sha256 相符），再签名
    {"name": "repo", "vm": True, "title": "基础仓库（psl repo build，本机锁和签名）",
     "cmd": ["bash", "-c", "set -e; [ -f devtools/out/keys/repo/fingerprint ] || %s repo key init; "
             "%s repo build --update-lock; %s repo sign" % ((" ".join(PSL),) * 3)], "timeout": 7200},
    {"name": "compositor-rootfs", "vm": True, "title": "合成器 rootfs", "cmd": ["bash", "compositor/rootfs/build-rootfs.sh"], "timeout": 7200},
    {"name": "desktop-pkgs", "vm": True, "title": "桌面软件包", "cmd": ["bash", "desktop/pkgs/build-pkgs.sh"], "timeout": 7200},
    {"name": "desktop-rootfs", "vm": True, "title": "桌面 rootfs", "cmd": ["bash", "desktop/rootfs/build-rootfs.sh"], "timeout": 7200},
    {"name": "simulator-guest", "vm": True, "title": "交互式模拟器的客体程序", "cmd": [sys.executable, "simulator/interactive/launch.py", "prepare"],
     "timeout": 1800},
    # 交互式模拟器的 macOS 应用 PSLSim（M5.12，SwiftPM）：不用 Builder VM；没有 swift 或不在 macOS 上就跳过；
    # 输入没变时 --check 一两秒内判为最新
    {"name": "macos-app", "title": "交互式模拟器的 macOS 应用 PSLSim（SwiftUI）", "pre": _swift,
     "check": [sys.executable, "simulator/macos-app/build-app.py", "--check"],
     "cmd": [sys.executable, "simulator/macos-app/build-app.py"], "timeout": 1800},
    # --gpu venus 用的几步（M5.10，可选）放在最后：它们要的阶段 B QEMU 源码、构建记录和导出目录前面都已经有了，
    # 失败时（没有 --keep-going）也不会挡住默认路径（Lavapipe）的步骤
    # 宿主后端：virglrenderer + QEMU + mtltrace，输入按 simulator/gpu/venus/host.lock 核对（Homebrew 的 keg、提交、wheel），
    # HOST-BUILD-INPUTS.txt 记着输入和产物，没变时什么也不做
    {"name": "venus-host", "title": "Venus 宿主后端（virglrenderer + MoltenVK，--gpu venus 用）", "pre": _venus_opt_in,
     "check": ["bash", "simulator/gpu/venus/build-host.sh", "--check"], "check_skip": _venus_host_check_skip,
     "cmd": ["bash", "simulator/gpu/venus/build-host.sh"], "timeout": 3600},
    # 带 vivian-ep 和 Venus 的 QEMU：阶段 B 的 overlay 或补丁变了、或者它链接的 libvirglrenderer 变了才重编（ninja 增量）
    {"name": "venus-qemu", "title": "Venus 版 Vivian QEMU（--gpu venus 用）", "pre": _venus,
     "check": [sys.executable, "simulator/gpu/venus/venus-inputs.py", "qemu", "--check"],
     "cmd": [sys.executable, "simulator/gpu/venus/venus-inputs.py", "qemu", "--jobs", "4"], "timeout": 3600},
    # 客体 Venus 驱动和 psl-gpu-venus 包（Builder VM 作业 mesa-job.sh）：输入（Mesa 压缩包、venus-protocol、pylib 的 wheel、
    # 补丁、PKGBUILD、Builder VM 的 packages.lock……）或包本身变了、缺了才重编
    {"name": "venus-guest-mesa", "vm": True, "pre": _venus_opt_in,
     "title": "Venus 客体驱动和 psl-gpu-venus 包（Mesa 26.3.1 + OPAQUE_FD 补丁，--gpu venus 用）",
     "check": [sys.executable, "simulator/gpu/venus/mesa-build.py", "--check"],
     "cmd": [sys.executable, "simulator/gpu/venus/mesa-build.py"], "timeout": 7200},
    _venus_kernel("emu"),
    _venus_kernel("emu-hmd"),
]

LAUNCH = [sys.executable, "simulator/interactive/launch.py"]
TEST_STEPS: List[Dict] = [
    {"name": "unit", "title": "devtools 单元测试", "cmd": [sys.executable, "-m", "unittest", "discover", "-s", "devtools/tests/unit"],
     "timeout": 1800, "env": {"PYTHONPATH": "devtools"}},
    {"name": "qtest", "title": "Vivian 模型 qtest（原生）", "cmd": [sys.executable, "stageb-qemu/qemu/test/run-native.py", "m59"],
     "pre": lambda: _exists("stageb-qemu/out/macos/qemu-system-aarch64"), "timeout": 1800},
    {"name": "stagea-verify", "title": "阶段 A rootfs 验证", "cmd": ["bash", "stageA/rootfs/verify-rootfs.sh"], "timeout": 3600},
    {"name": "stagea-tools", "title": "阶段 A psl-tool 单元测试", "cmd": ["bash", "stageA/initramfs/test/psl-tool-test.sh"],
     "timeout": 1800},
    {"name": "stagea-assets", "title": "阶段 A 的 QEMU 素材", "cmd": ["bash", "stageA/initramfs/test/make-assets.sh"], "timeout": 3600},
    {"name": "stagea-qemu", "title": "阶段 A 的 QEMU 场景", "cmd": ["bash", "stageA/initramfs/test/run-tests.sh"], "timeout": 7200},
    {"name": "compositor", "title": "合成器回归（窗口、DRM 租约、无显示、无补丁）", "cmd": ["bash", "compositor/run-all.sh"],
     "timeout": 14400},
    {"name": "desktop", "title": "空间桌面回归", "cmd": ["bash", "desktop/run-all.sh"], "timeout": 14400},
    # monado/pico-swan 的独立驱动测试（Builder VM 的 SDK 根里，原来只有 Docker 路径）：Monado 工作树要先由
    # monado-pico/apply-patch.sh 克隆并打补丁（联网），没有时跳过
    {"name": "monado-pico", "title": "monado/pico-swan 驱动测试（ctest + 两种配置的 tests_pico_swan + [sim] + sim 源的 monado-service）",
     "cmd": PSL + ["monado", "test", "--sim"],
     "pre": lambda: _exists("monado-pico/monado/src/xrt/drivers/pico_swan", "pico-copro/src"), "timeout": 3600},
    {"name": "selftest", "title": "psl selftest", "cmd": PSL + ["selftest"], "timeout": 14400},
    {"name": "simtest", "title": "psl simtest（录制回放）", "cmd": PSL + ["simtest"], "timeout": 7200},
    {"name": "displaytest", "title": "psl displaytest（Bypass 窗口，含故障注入）", "cmd": PSL + ["displaytest"], "timeout": 14400},
    {"name": "displaytest-lease", "title": "psl displaytest（Bypass DRM 租约）", "cmd": PSL + ["displaytest", "--path", "lease"],
     "timeout": 14400},
    {"name": "displaytest-dpu", "title": "psl displaytest（DPU 窗口）", "cmd": PSL + ["displaytest", "--link", "dpu"], "timeout": 14400},
    {"name": "displaytest-dpu-lease", "title": "psl displaytest（DPU DRM 租约）",
     "cmd": PSL + ["displaytest", "--link", "dpu", "--path", "lease"], "timeout": 14400},
    {"name": "displaytest-mr", "title": "psl displaytest（MR 窗口）", "cmd": PSL + ["displaytest", "--link", "mr"], "timeout": 14400},
    {"name": "displaytest-mr-lease", "title": "psl displaytest（MR DRM 租约）",
     "cmd": PSL + ["displaytest", "--link", "mr", "--path", "lease"], "timeout": 14400},
    {"name": "sim-fast", "title": "交互式模拟器快速模式自测", "cmd": LAUNCH + ["smoke"], "timeout": 1800},
    {"name": "sim-debug", "title": "交互式模拟器调试模式自测（启动、鼠标键盘、换上新的程序）",
     "cmd": LAUNCH + ["smoke", "--mode", "debug"], "timeout": 1800},
    {"name": "sim-replay", "title": "交互式模拟器回放复核", "cmd": LAUNCH + ["replay"], "timeout": 1800},
    {"name": "sim-full-bypass", "title": "完整模式 Bypass", "cmd": LAUNCH + ["smoke", "--mode", "full", "--link", "bypass"],
     "timeout": 1800},
    {"name": "sim-full-dpu", "title": "完整模式 DPU", "cmd": LAUNCH + ["smoke", "--mode", "full", "--link", "dpu"], "timeout": 1800},
    {"name": "sim-full-mr", "title": "完整模式 MR", "cmd": LAUNCH + ["smoke", "--mode", "full", "--link", "mr"], "timeout": 1800},
    {"name": "sim-full-notap", "title": "完整模式：模型断开时提示面板无输出",
     "cmd": LAUNCH + ["smoke", "--mode", "full", "--link", "bypass", "--no-tap"], "timeout": 1800},
    # macOS 应用：swift test（swift-testing）和替身端到端自测（launch.py --gui --fake，不启动 QEMU）
    {"name": "macos-app", "title": "macOS 应用 PSLSim 的测试（swift test + 替身端到端）", "pre": _swift,
     "cmd": [sys.executable, "simulator/macos-app/build-app.py", "--test"], "timeout": 1800},
    # 应用的核心（pslsim selftest --real）对真 QEMU：就绪、锁、预览、输入、截图、性能数字、内嵌画面、停止；
    # 完整模式 Bypass 另外跑各阶段停止、关标准输入、QEMU 崩溃、模型断开。要开 QEMU，不在 --quick 里
    {"name": "sim-app-fast", "title": "macOS 应用核心对真 QEMU 的端到端（快速模式）", "pre": _swift,
     "cmd": [sys.executable, "simulator/macos-app/build-app.py", "--real", "fast"], "timeout": 1800},
    {"name": "sim-app-debug", "title": "macOS 应用核心对真 QEMU 的端到端（调试模式）", "pre": _swift,
     "cmd": [sys.executable, "simulator/macos-app/build-app.py", "--real", "debug"], "timeout": 1800},
    {"name": "sim-app-full-bypass", "title": "macOS 应用核心对真 QEMU 的端到端（完整模式 Bypass，含停止和故障）", "pre": _swift,
     "cmd": [sys.executable, "simulator/macos-app/build-app.py", "--real", "full-bypass"], "timeout": 2400},
]
QUICK = {"unit", "qtest", "sim-fast", "sim-debug", "sim-replay", "sim-full-bypass", "sim-full-notap", "macos-app"}

DOCKER_STUB = """#!/bin/sh
# psl regress --no-docker：这里不该用 Docker。记下调用，按“没装 Docker”失败。
echo "$(date +%s) docker $*" >> "$PSL_DOCKER_LOG"
echo "docker: 这次运行禁止使用 Docker（psl regress --no-docker）" >&2
exit 127
"""


class QemuSampler:
    """Sum of the resident memory of all qemu-system processes on the host, every 2 s; keeps the peak."""

    def __init__(self):
        self.peak_mb = 0.0
        self.stop = threading.Event()
        self.t = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while not self.stop.wait(2.0):
            try:
                out = subprocess.run(["ps", "-A", "-o", "rss=,comm="], capture_output=True, text=True, timeout=10).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            mb = sum(int(l.split()[0]) for l in out.splitlines() if "qemu-system" in l and l.split()[0].isdigit()) / 1024
            self.peak_mb = max(self.peak_mb, mb)

    def __enter__(self):
        self.t.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.t.join(timeout=5)


class SharedVM:
    """Keeps the Builder VM running across the steps marked "vm" (psl build system): started before the first such
    step, stopped at the end, but only if this run started it. Steps' own psl builder job --start / sdk-run reuse a
    running VM and leave it running. If the VM cannot be started here, the steps start their own as before."""

    def __init__(self, env: Dict[str, str], enabled: bool):
        self.env, self.enabled = env, enabled
        self.started = False
        self.tried = False
        self.info: Dict[str, object] = {"shared": enabled}

    def _psl(self, *a: str, timeout: int = 300) -> subprocess.CompletedProcess:
        return subprocess.run(PSL + list(a), cwd=str(C.WORK), env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout)

    def ensure(self) -> None:
        if not self.enabled or self.tried:
            return
        self.tried = True
        try:
            st = json.loads(self._psl("builder", "status", "--json", timeout=120).stdout or "{}")
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self.info["note"] = "读不到 Builder VM 状态（%s），各步骤自己开关机" % e
            C.info(self.info["note"])
            return
        if st.get("running"):
            self.info["note"] = "Builder VM 在这次运行之前就已经开着，沿用，结束时不关"
            C.info(self.info["note"])
            return
        if not st.get("initialized"):
            self.info["note"] = "Builder VM 还没初始化，各步骤自己开关机"
            return
        t0 = time.time()
        try:
            cp = self._psl("builder", "start")
        except (OSError, subprocess.SubprocessError) as e:
            cp = None
            err = str(e)
        if cp is not None and cp.returncode == 0:
            self.started = True
            self.info["start_s"] = round(time.time() - t0, 1)
            C.info("Builder VM 开机（%.1f 秒），后面用到虚拟机的步骤共用，全部跑完再关机" % self.info["start_s"])
        else:
            err = (cp.stderr or cp.stdout).strip()[-300:] if cp is not None else err
            self.info["note"] = "Builder VM 没有开起来，各步骤自己开关机：%s" % err
            C.info(self.info["note"])

    def close(self) -> None:
        if not self.started:
            return
        self.started = False
        t0 = time.time()
        try:
            code = self._psl("builder", "stop", "--if-idle", timeout=180).returncode
        except (OSError, subprocess.SubprocessError):
            code = 1
        self.info["stop_s"] = round(time.time() - t0, 1)
        how = {0: "关机", 3: "没有关：里面还有别的作业，都完了以后 psl builder stop"}
        C.info("Builder VM %s（%.1f 秒）" % (how.get(code, "关机失败，请手动 psl builder stop"), self.info["stop_s"]))
        if code:
            self.info["note"] = "里面还有别的作业，结束时没有关" if code == 3 else "结束时关机失败"


def run_steps(kind: str, steps: List[Dict], args) -> int:
    names = [s["name"] for s in steps]
    if args.list:
        for s in steps:
            print("%-21s %s" % (s["name"], s["title"]))
        return 0
    only = set(args.only.split(",")) if args.only else None
    skip = set(args.skip.split(",")) if args.skip else set()
    for n in (only or set()) | skip:
        if n not in names:
            C.die("没有这一步：%s（psl %s --list）" % (n, kind))
    if getattr(args, "quick", False):
        only = (only or set(names)) & QUICK
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + kind.replace(" ", "-")
    out = C.WORK / "devtools" / "out" / "regress" / run_id
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PSL_WORK=str(C.WORK))
    dlog = out / "docker-calls.log"
    if args.no_docker:
        stub = out / "no-docker-bin"
        stub.mkdir()
        (stub / "docker").write_text(DOCKER_STUB)
        (stub / "docker").chmod(0o755)
        env["PATH"] = str(stub) + os.pathsep + env.get("PATH", "")
        env["DOCKER_HOST"] = "unix:///nonexistent/psl-no-docker.sock"
        env["PSL_DOCKER_LOG"] = str(dlog)
        dlog.write_text("")
    host = {"platform": sys.platform, "cpus": os.cpu_count(), "python": sys.version.split()[0]}
    try:
        host["mem_gb"] = round(int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 2 ** 30, 1)
        host["os"] = subprocess.run(["sw_vers", "-productVersion"], capture_output=True, text=True).stdout.strip()
    except (OSError, ValueError):
        pass
    report = {"command": "psl " + kind, "run_id": run_id, "no_docker": args.no_docker, "host": host, "steps": []}
    t_all = time.time()
    vm = SharedVM(env, enabled=kind == "build system" and not getattr(args, "vm_per_step", False))
    try:
        failed = _run_all(steps, args, only, skip, out, env, dlog, report, vm)
    finally:
        vm.close()
    if kind == "build system":
        report["builder_vm"] = vm.info
    report["seconds"] = round(time.time() - t_all, 1)
    ran = [r for r in report["steps"] if r["status"] in ("pass", "fail", "docker")]
    report["result"] = "pass" if ran and not failed else "fail"
    C.write_text(out / "report.json", json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    lines = ["# psl %s %s" % (kind, run_id), "",
             "宿主：%s；%s；no-docker=%s；总用时 %.0f 秒" % (host.get("os", sys.platform), json.dumps(host, ensure_ascii=False),
                                                     args.no_docker, report["seconds"]), "",
             "| 步骤 | 结果 | 用时（秒） | QEMU 内存峰值（MB） | 子进程 CPU（秒） | 说明 |", "|---|---|---|---|---|---|"]
    for r in report["steps"]:
        lines.append("| %s | %s | %s | %s | %s | %s |" % (r["name"], {"pass": "通过", "fail": "失败", "docker": "回退到 Docker",
                                                                 "skip": "跳过"}[r["status"]],
                                                       r.get("seconds", ""), r.get("qemu_rss_peak_mb", ""), r.get("cpu_s", ""),
                                                       r.get("reason") or r["title"]))
    bv = report.get("builder_vm")
    if bv and (bv.get("start_s") is not None or bv.get("note")):
        lines += ["", "Builder VM：%s" % ("共用一次开机（开机 %s 秒，关机 %s 秒）" % (bv.get("start_s"), bv.get("stop_s"))
                                          if bv.get("start_s") is not None else bv["note"])]
    skipped = [r for r in report["steps"] if r["status"] == "skip" and r.get("reason") != "没有选这一步"]
    if skipped:
        lines += ["", "跳过（不计入通过）：" + "；".join("%s（%s）" % (r["name"], r["reason"]) for r in skipped)]
    C.write_text(out / "summary.md", "\n".join(lines) + "\n")
    C.info("结果：%s，%s" % ("通过" if report["result"] == "pass" else "失败", C.rel(out / "summary.md")))
    return 0 if report["result"] == "pass" else 1


def _run_all(steps: List[Dict], args, only, skip, out: Path, env: Dict[str, str], dlog: Path, report: Dict,
             vm: "SharedVM") -> int:
    failed = 0
    for s in steps:
        rec = {"name": s["name"], "title": s["title"], "cmd": " ".join(s["cmd"])}
        if only is not None and s["name"] not in only or s["name"] in skip:
            rec.update(status="skip", reason="没有选这一步")
            report["steps"].append(rec)
            continue
        why = s.get("pre", lambda: None)()
        if why:
            rec.update(status="skip", reason=why)
            report["steps"].append(rec)
            C.info("跳过 %s：%s" % (s["name"], why))
            continue
        log = out / (s["name"] + ".log")
        check = _check(s, log, env) if s.get("check") else None
        if check is not None and check[0] == 0:
            rec.update(status="pass", uptodate=True, seconds=check[1], log=str(log.relative_to(out)),
                       reason="已是最新，没有重编（%s）" % check[2])
            C.info("PASS %s（已是最新，%.1fs）" % (s["name"], check[1]))
            report["steps"].append(rec)
            continue
        why = s["check_skip"](check[0], check[3]) if check is not None and s.get("check_skip") else None
        if why:
            rec.update(status="skip", reason=why, log=str(log.relative_to(out)))
            report["steps"].append(rec)
            C.info("跳过 %s：%s" % (s["name"], why))
            continue
        if s.get("vm") and (check is None or check[0] != CHECK_NO_VM):
            vm.ensure()
        before = dlog.read_text().count("\n") if args.no_docker else 0
        ru0 = resource.getrusage(resource.RUSAGE_CHILDREN)
        C.info("== %s：%s" % (s["name"], s["title"]))
        t0 = time.time()
        step_env = dict(env, **s.get("env", {}))
        with QemuSampler() as smp, open(log, "a") as f:
            try:
                rc = subprocess.run(s["cmd"], cwd=str(C.WORK), env=step_env, stdout=f, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, timeout=s.get("timeout", 7200)).returncode
            except subprocess.TimeoutExpired:
                rc = 124
                f.write("\n[regress] 超时（%ss）\n" % s.get("timeout"))
        ru1 = resource.getrusage(resource.RUSAGE_CHILDREN)
        rec.update(seconds=round(time.time() - t0, 1), exit=rc, log=str(log.relative_to(out)),
                   qemu_rss_peak_mb=round(smp.peak_mb), cpu_s=round((ru1.ru_utime - ru0.ru_utime) + (ru1.ru_stime - ru0.ru_stime), 1),
                   child_maxrss_mb=round(ru1.ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)))
        calls = (dlog.read_text().count("\n") - before) if args.no_docker else 0
        rec["docker_calls"] = calls
        ok = rc == 0 and calls == 0
        rec["status"] = "pass" if ok else ("docker" if rc == 0 else "fail")
        failed += 0 if ok else 1
        C.info("%s %s（%.0fs%s）" % ("PASS" if ok else "FAIL", s["name"], rec["seconds"],
                                    "，调用了 docker %d 次" % calls if calls else ""))
        report["steps"].append(rec)
        if not ok and not args.keep_going:
            C.info("这一步失败，停在这里（--keep-going 继续）")
            break
    return failed


def _check(s: Dict, log: Path, env: Dict[str, str]):
    """Run the step's "check" command (no VM): (exit code, seconds, last output line, whole output). Its output
    starts the log."""
    t0 = time.time()
    try:
        cp = subprocess.run(s["check"], cwd=str(C.WORK), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, timeout=600)
        rc, text = cp.returncode, (cp.stdout + cp.stderr).strip()
    except (OSError, subprocess.SubprocessError) as e:
        rc, text = -1, str(e)
    secs = round(time.time() - t0, 1)
    with open(log, "w") as f:
        f.write("[regress] check: %s\n%s\n[regress] check 退出码 %d（%.1fs）\n\n" % (" ".join(s["check"]), text, rc, secs))
    return rc, secs, (text.splitlines() or ["无输出"])[-1][:200], text


def build_system(argv: List[str]) -> int:
    """psl build system [选项]：从 psl build（project.py）转过来，选项在这里解析。"""
    import argparse
    p = argparse.ArgumentParser(prog="psl build system", description="全量构建（M5.9）")
    _opts(p)
    return run_steps("build system", BUILD_STEPS, p.parse_args(argv))


def cmd_test(args) -> int:
    if args.what != "all":
        C.die("只有 psl test all")
    return run_steps("test all", TEST_STEPS, args)


def _opts(p) -> None:
    p.add_argument("--only", help="只跑这些步骤（逗号分隔）")
    p.add_argument("--skip", help="跳过这些步骤（逗号分隔）")
    p.add_argument("--no-docker", action="store_true", help="禁止调用 Docker：调用了就判这一步失败")
    p.add_argument("--keep-going", action="store_true", help="某一步失败后继续")
    p.add_argument("--list", action="store_true", help="只列出步骤")
    p.add_argument("--vm-per-step", action="store_true",
                   help="psl build system：每一步各自开关 Builder VM（默认共用一次开机）")


def register(sub) -> None:
    # psl build system 挂在 psl build（project.py）下面，见 build_system()
    p = sub.add_parser("test", help="全量回归（M5.9）：psl test all",
                       description="设备模型 qtest、阶段 A 场景、合成器和空间桌面回归、psl selftest / simtest / displaytest、"
                                   "交互式模拟器两种模式。跳过的单列，不计入通过。结果在 out/regress/。")
    p.add_argument("what", choices=["all"])
    p.add_argument("--quick", action="store_true", help="只跑快的几步：%s" % " ".join(sorted(QUICK)))
    _opts(p)
    p.set_defaults(func=cmd_test)
