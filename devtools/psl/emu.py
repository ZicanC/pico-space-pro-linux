"""虚拟设备 `psl emu`（DESIGN.md §4）。

QEMU 有两种跑法（“运行方式”，runner；和协处理器“后端”是两回事），见 devtools/docs/native-emu.md：
  native（macOS 上的默认）  宿主直接运行原生 QEMU：普通后端用 Homebrew 的 qemu-system-aarch64，带设备模型的后端
                           （描述里写了 qemu_image 的，例如 vivian-qemu*）用阶段 B 的 macOS 版 QEMU
                           （WORK/stageb-qemu/out/macos/qemu-system-aarch64）。CPU 默认 HVF（-accel hvf -cpu host），
                           --accel tcg 或描述里固定了 qemu_accel（确定性配方）时用 TCG。HVF 下带设备模型的后端用
                           -M virt,kernel-irqchip=off,gic-version=3,msi=its（Vivian 驱动要一块 32 个 MSI 向量，
                           HVF 的内核 GIC 只有 GICv2m，见 stages/stageB/docs/m56-macos-qemu.md）。串口、监视器、QMP 套接字
                           在宿主的短目录 /tmp/psl-emu-<uid>/<名字>/（UNIX 套接字路径上限 104 字节），直接连。
  docker（PSL_EMU_RUNNER=docker 或 --runner docker）  原来的做法，下面这张图。
运行方式按实例记在 emu.json 里：stop/status/console/screenshot 跟着实例走，不看环境变量。

  宿主 127.0.0.1:<端口> ──docker -p──> 容器 psl-emu-<名字>（镜像 common.EMU_IMAGE：Debian + qemu-system-aarch64，TCG；
                                       按 Docker 的本机平台构建和运行，不加 --platform，x86_64 宿主上也不会套一层 qemu-user）
    QEMU virt，-cpu max（PAuth 用 impdef 算法），默认 4 核 / 2 GiB：
      kernel = 实例目录里的 kernel：stageA 测试内核的快照（零拷贝克隆，sha256 现算）
      initrd = 伪 vendor_boot ramdisk（测试内核的 virtio_blk、zram、zsmalloc 及依赖）‖ PSL initramfs
               ——和真机 bootloader 一样直接拼接（vendor ramdisk 在前）；用核对过 sha256 的那份字节拼
      vda    = out/emu/<名字>/root.qcow2 → 只读后备 out/emu/_base/rootfs-<sha>.ext4：stageA ext4 的零拷贝快照
               （APFS clonefile / Linux reflink）。stageA 原地重建 ext4 时，运行中的和已有的实例都不受影响
      net    = virtio-net + user 网络，hostfwd <端口> → 客体 22
      9p     = 共享目录（标签 pslshare，客体挂在 /mnt/host）
      串口   = out/emu/<名字>/serial.log + 容器内套接字（psl emu console）；监视器套接字（system_powerdown 兜底）
  客体配置不改镜像（§4.3），全部经内核命令行上的 systemd 凭据：
    tmpfiles.extra → /etc/psl/emulator（后端标记）、/etc/psl/emu/keys/psl（开发公钥）、
                     /etc/ssh/sshd_config.d/05-psl-emu.conf（让 sshd 也认这个位置；镜像自己的公钥位置照常有效）
    systemd.unit-dropin.psl-zram.service~psl-emu → psl-zram 失败后 5 秒自动重试（120 秒内最多启动 4 次；只在模拟器里，见 ZRAM_DROPIN）

out/emu/ 的布局（实例名必须以小写字母或数字开头，所以不会和下划线开头的共用目录冲突）：
  <名字>/   实例：root.qcow2、kernel、initrd.img、cmdline、emu.json、serial.log（上一次的是 serial.prev.log）、
            qemu.log（容器的标准输出）、qemu.started、qemu.exit、share/（默认共享目录）
  _base/    rootfs 快照 rootfs-<sha256 前 16 位>.ext4（只读）：同一个 sha 的实例共用一份，没有实例再用时删除
  _cache/   伪 vendor_boot ramdisk：vendor-ramdisk-<键>.cpio.lz4 + .json，一个键一个文件。键 = 生成规则版本 +
            内核 sha256 + 每个模块文件的 sha256 + 后端的 vendor_modules。没有实例引用时删除（reset、start 之后）。
            这是由 GKI 测试内核的主线（GPL）模块生成的构建产物，模块里带 modinfo（含作者信息）：out/ 不入库、不发布。
  _lock/    每个实例一个锁文件（start/stop/reset 互斥，fcntl.flock）+ shared.lock（快照与缓存的创建和清理）

后端描述文件（§4.2）：先找 local/emu/backends/<名字>.json（依赖逆向代码的后端，只在本地），再找 emu/backends/。
字段见 emu/backends/README.md。默认后端：有 copro-sim 的描述文件时是 copro-sim，否则 none。

环境变量：PSL_EMU_CPU（TCG 下 QEMU 的 -cpu，默认 max,pauth-impdef=on）、PSL_EMU_GETTY_UNIT（auto|1|0，旧镜像的串口 getty
补丁，见 LEGACY_GETTY_*）、PSL_EMU_9P_MODEL（9p 的 security_model）、PSL_EMU_LOCK_TIMEOUT（等实例锁的秒数）、
PSL_EMU_RUNNER（native|docker，新启动的默认运行方式）、PSL_EMU_ACCEL（hvf|tcg，原生运行时的默认加速）、
PSL_EMU_NATIVE_QEMU（普通后端用的原生 QEMU，默认 PATH 里的 qemu-system-aarch64）、PSL_EMU_RUN_DIR（原生运行时
套接字的上级目录，默认 /tmp/psl-emu-<uid>）。

给其它模块用的 Python API（签名固定）：
  instance_dir(name) -> Path                实例目录
  serial_log_path(name) -> Path             串口日志
  load_backend(name) -> dict                读后端描述文件（补齐缺省字段）
  current_backend(name="default") -> dict   实例最近一次启动时记录的后端描述（没启动过则 PslError）
  is_running(name="default") -> bool        QEMU（容器或原生进程）是否在运行
  instance_runner(name) -> str              实例记录的运行方式（native|docker）
  qmp_argv(name, socket) -> list            一条通到实例 QMP 套接字的管道（描述里写的容器内路径照样能用）
  qemu_path(name, path) -> str              描述里的容器内路径（/emu/…、/run/psl-emu/…）在这个实例的 QEMU 看来是哪里
  model_identity(name) -> dict              这个实例实际用的 QEMU：镜像号（docker）或二进制的 sha256（native）
另有 start()/stop()/status()/reset() 供 selftest 直接调用（与命令行行为相同）。
"""
from __future__ import annotations

import base64
import calendar
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Dict, Iterator, List, Optional, Sequence, Set, Tuple, Union

from psl import common as C
from psl import target as T

# ---------------------------------------------------------------- 常量
EMU_SRC = C.DEVTOOLS / "emu"
BACKENDS_DIR = EMU_SRC / "backends"                              # 公开的后端描述
LOCAL_BACKENDS_DIR = C.DEVTOOLS / "local" / "emu" / "backends"   # 依赖逆向代码的后端描述（只在本地）
BACKEND_DIRS: Tuple[Path, ...] = (LOCAL_BACKENDS_DIR, BACKENDS_DIR)   # 先找 local（同名时覆盖公开的）
SCRIPTS_DIR = EMU_SRC / "in-container"
STATE_ROOT = C.OUT / "emu"
BASE_DIR = STATE_ROOT / "_base"
CACHE_DIR = STATE_ROOT / "_cache"
LOCK_DIR = STATE_ROOT / "_lock"

DEFAULT_NAME = "default"
DEFAULT_SSH_PORT = 2242
DEFAULT_MEMORY = 2048          # MiB；Docker VM 的内存有上限（psl doctor 的“docker 资源”一行显示总量）
DEFAULT_SMP = 4
DEFAULT_TIMEOUT = 600
POWEROFF_WAIT = 90             # ssh poweroff 之后等 QEMU 退出的秒数
POWERDOWN_WAIT = 30            # 监视器 system_powerdown 之后再等的秒数
LOCK_TIMEOUT_DEFAULT = 1800.0          # 等别的 psl 进程放开实例锁的秒数（PSL_EMU_LOCK_TIMEOUT 可改）


def lock_timeout() -> float:
    """PSL_EMU_LOCK_TIMEOUT（秒）。用到时才解析：写错了只警告、用默认值，不让 import psl.emu 失败。"""
    raw = (os.environ.get("PSL_EMU_LOCK_TIMEOUT") or "").strip()
    if not raw:
        return LOCK_TIMEOUT_DEFAULT
    try:
        v = float(raw)
        if v >= 0 and v == v and v != float("inf"):
            return v
    except ValueError:
        pass
    C.warn("PSL_EMU_LOCK_TIMEOUT=%r 不是非负的秒数：按 %d 秒" % (raw, LOCK_TIMEOUT_DEFAULT))
    return LOCK_TIMEOUT_DEFAULT
CMDLINE_MAX = 2048             # arm64 的 COMMAND_LINE_SIZE

QEMU_BINARY = "qemu-system-aarch64"
# ---- 运行方式（runner）：QEMU 在哪里跑
RUNNERS = ("native", "docker")
RUNNER_ENV = "PSL_EMU_RUNNER"
ACCEL_ENV = "PSL_EMU_ACCEL"
ACCELS = ("hvf", "tcg")
NATIVE_SCRIPTS_DIR = EMU_SRC / "native"
NATIVE_QEMU_ENV = "PSL_EMU_NATIVE_QEMU"
NATIVE_MODEL_QEMU = "stageb-qemu/out/macos/qemu-system-aarch64"      # 带设备模型的后端（WORK 下；阶段 B 的 macOS 版）
NATIVE_MODEL_QEMU_BUILD = "stageb-qemu/qemu/build-qemu-macos.py"     # --check：0 = 最新，3 = 过时
NATIVE_QEMU_IMG = "qemu-img"
# HVF 下带设备模型的后端：QEMU 自己的 GICv3 + ITS（Vivian 驱动要一块 32 个 MSI 向量；HVF 的内核 GIC 只配 GICv2m）
HVF_MODEL_MACHINE_OPTS = (("kernel-irqchip", "off"), ("gic-version", "3"), ("msi", "its"))
SUN_PATH_MAX = 104             # macOS 的 sockaddr_un.sun_path（含结尾的 0）
DOCKER_HOST_ALIAS = "host.docker.internal"      # 原生实例：Docker 容器（SDK 容器里的 gdb）经它连宿主上的转发端口
VENDOR_MODULES = ("virtio_blk", "zram", "zsmalloc")    # 伪 vendor_boot ramdisk 的模块（依赖自动带上）
VR_BUILDER = 2                 # 生成规则变了就加一，让缓存失效
VR_EPOCH = 1764547200          # cpio 里所有文件的 mtime（与 stageA initramfs 的固定时间戳相同），保证可复现
SMALL_COPY_MAX = 512 << 20     # 内核等小文件不能克隆时允许整份复制的上限；rootfs 绝不整份复制

# 容器内的路径
CT_STATE = "/emu"
CT_BASE = "/base"              # rootfs 快照所在目录（只读）；qcow2 里记的是这个容器内路径
CT_SHARE = "/share"
CT_SCRIPTS = "/opt/psl-emu"
CT_RUN = "/run/psl-emu"
CT_SERIAL_SOCK = CT_RUN + "/serial.sock"
CT_MONITOR_SOCK = CT_RUN + "/monitor.sock"
SHARE_TAG = "pslshare"
GUEST_SHARE = "/mnt/host"
GUEST_USER = "psl"             # stageA rootfs.conf 的 DEFAULT_USER

# 内核命令行。psl.root：qcow2 里就是 stageA 的 ext4（卷标 pslroot，没有分区表），和 stageA 的 T2 场景一样。
BASE_CMDLINE = ("console=ttyAMA0", "panic=-1", "psl.root=label:pslroot", "psl.rootwait=30")
# 只在模拟器里需要的调整（不改镜像，只加命令行参数和凭据）：
#  - psl-remoteproc.service：轮询 10 秒等 /sys/class/remoteproc/remoteproc*（高通 soccp/adsp）；测试内核有 remoteproc
#    类目录，但 QEMU virt 上永远没有设备 → 屏蔽，否则 multi-user.target 晚 10 秒（psl-hardware.target 排在它后面）。
EMU_CMDLINE: Tuple[str, ...] = ("systemd.mask=psl-remoteproc.service",)
# 旧镜像（stageA 16:55 之前）的串口 getty 补丁。那时镜像没有自己的 /etc/systemd/system/serial-getty@.service
# 覆盖版本：原厂式内核没有 devtmpfs，dev-ttyXXX.device 永远不会 active，serial-getty@ttyAMA0/ttyGS0 各干等 90 秒。
# 现在的镜像由 gen-unit-overrides 生成无设备依赖的覆盖版本并加了 ConditionPathExists=/dev/%I，这些补丁就是多余的，
# 还会盖住镜像自己的 getty 配置（debug-generator 写进 generator 目录，优先于 /etc 的模板）。所以默认只在镜像没有
# 覆盖版本时才加（看 stageA 的 out/rootfs/tree.list）；PSL_EMU_GETTY_UNIT=1/0 强制开/关。
LEGACY_GETTY_CMDLINE: Tuple[str, ...] = ("systemd.mask=serial-getty@ttyGS0.service",)
# 精简的 serial-getty@ttyAMA0 实例单元（不依赖设备单元；镜像里 serial-getty@.service.d/ 的 drop-in 照样生效）
EMU_GETTY_UNIT = """[Unit]
Description=Serial Getty on %I (psl emu)
After=systemd-user-sessions.service psl-devnodes.service
Before=getty.target
[Service]
ExecStart=-/sbin/agetty --keep-baud 115200,38400,9600 - ${TERM}
Type=idle
Restart=always
UtmpIdentifier=%I
TTYPath=/dev/%I
StandardInput=tty
StandardOutput=tty
"""
LEGACY_GETTY_CREDENTIALS: Tuple[Tuple[str, str], ...] = (
    ("systemd.extra-unit.serial-getty@ttyAMA0.service", EMU_GETTY_UNIT),)
GETTY_OVERRIDE_ENTRY = b" ./etc/systemd/system/serial-getty@.service "   # tree.list 里的这一行 = 镜像有覆盖版本
# psl-zram.service（stageA）在 TCG 下偶尔因时序失败（zram 设备节点由 mdev 异步建，负载高时 5 秒内没出现），系统就是
# degraded。只在模拟器里加 drop-in：失败后 5 秒重试（systemd ≥ 244 允许 oneshot 用 on-failure；RestartMode 默认
# normal：第一次失败时启动作业照常以失败结束，swap.target 等后续单元不等它，重试不在启动的关键路径上）。
# zram-swap start 在“已设置 disksize 之后”失败时，重试会跳过那个设备、hot_add 一个新的（不幂等）：ExecStopPost
# 在每次停止/失败后把没有用作交换的 zram 设备 reset 掉（正常停止时 ExecStop 已经关掉并 reset 了用作交换的设备，
# 这一步什么也不做），重试就从同样的状态开始。StartLimit：120 秒内最多 4 次，持续失败不会无限重试。
ZRAM_DROPIN = """[Unit]
StartLimitIntervalSec=120
StartLimitBurst=4
[Service]
Restart=on-failure
RestartSec=5
ExecStopPost=-/bin/sh -c 'for z in /sys/block/zram*; do grep -q "^/dev/$${z##*/} " /proc/swaps || echo 1 >$$z/reset; done 2>/dev/null'
"""
EMU_CREDENTIALS: Tuple[Tuple[str, str], ...] = (("systemd.unit-dropin.psl-zram.service~psl-emu", ZRAM_DROPIN),)
# 开发公钥：放在模拟器专用的文件里，不碰镜像的 /etc/ssh/authorized_keys.d/<用户>（stageA 的 authorized_keys.local
# 装在那里）。sshd 对 AuthorizedKeysFile 只认第一次出现的值：05-psl-emu.conf 排在镜像的 10-psl.conf 前面，
# 所以照抄镜像的两个位置（stageA rootfs/overlay/etc/ssh/sshd_config.d/10-psl.conf）再加上自己的。
EMU_KEYS_DIR = "/etc/psl/emu/keys"
SSHD_DROPIN_PATH = "/etc/ssh/sshd_config.d/05-psl-emu.conf"
IMAGE_AUTHORIZED_KEYS = ".ssh/authorized_keys /etc/ssh/authorized_keys.d/%u"
MARKER_PATH = "/etc/psl/emulator"
# QEMU 的 CPU 型号：-cpu max，但指针认证（PAuth）用 QEMU 的 IMPLEMENTATION DEFINED 算法代替架构定义的 QARMA5。
# 测试内核开了 ARM64_PTR_AUTH_KERNEL（几乎每个内核函数进出都有 PAC 指令）；QEMU 文档（docs/system/arm/cpu-features）
# 说明 QARMA5 在 TCG 下模拟代价很高、impdef 快得多。客体看到的仍是带 PAuth 的 max CPU（/proc/cpuinfo 有
# paca/pacg），只是 PAC 值的算法不同。PSL_EMU_CPU=max 可换回原样的 -cpu max。
QEMU_CPU = os.environ.get("PSL_EMU_CPU") or "max,pauth-impdef=on"

# 串口日志里出现这些就不用再等了（启动已经失败）
FATAL_SERIAL = (
    ("Kernel panic", "内核 panic"),
    ("回到 Android", "PSL initramfs 回退到了 Android（找不到可用的根文件系统？）"),
    ("调试 shell", "PSL initramfs 进入了调试 shell（找不到根文件系统或钩子失败）"),
    ("switch_root 失败", "PSL initramfs 的 switch_root 失败"),
    ("You are in emergency mode", "systemd 进入了紧急模式"),
)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
BACKEND_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
MARKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]"
                     r"|\x1b[=>78NOPc]|[\x00-\x08\x0b-\x1f\x7f]")

BACKEND_DEFAULTS = {
    "name": None,
    "description": "",
    "available": True,
    "local_only": False,        # 从 local/emu/backends 读到的一律为 true；公开目录里不允许 true
    "guest_marker": None,       # /etc/psl/emulator 的内容；缺省 = 后端名
    "qemu_image": None,         # None = common.EMU_IMAGE
    "qemu_binary": None,        # None = qemu-system-aarch64
    "qemu_machine": None,       # None = virt；可带选项，例如 virt,gic-version=3（必须是 virt 机型）
    "qemu_accel": None,         # None = tcg,thread=multi；只能是 tcg 的变体（确定性配方用 tcg,thread=single）
    "qemu_args": [],            # 追加的 QEMU 参数（占位符 {state} {name}；原生运行时容器内路径换成宿主路径）
    "native_qemu_binary": None,     # 原生运行时的 QEMU（WORK 下的相对路径或绝对路径）；None = 见 native_qemu_binary()
    "native_qemu_machine": None,    # 原生运行时的 -M（必须是 virt 机型）；None = qemu_machine，HVF 下设备模型后端加 GICv3+ITS
    "kernel": None,            # None = stageA 测试内核
    "kernel_modules": None,     # 与 kernel 配套的模块树（生成伪 vendor_boot ramdisk 用）
    "vendor_modules": [],       # 伪 vendor_boot ramdisk 追加的模块
    "initrd_extra": [],         # 追加在 PSL initramfs 之后的 cpio
    "cmdline_extra": [],        # 追加的内核命令行参数
    "guest_packages": [],       # psl devkit install --profile emu 追加安装的包
    "guest_units": [],          # 装好 guest_packages 后应为 active 的系统单元
    "guest_user_units": [],     # 同上，psl 用户的用户单元
    "monado_env": {},           # 说明用：Monado 在这个后端下的环境
    "selftest": {},             # psl selftest 的后端相关判据（见 emu/backends/README.md）
}
_STR_LISTS = ("qemu_args", "vendor_modules", "initrd_extra", "cmdline_extra", "guest_packages",
              "guest_units", "guest_user_units")
_OPT_STRS = ("qemu_image", "qemu_binary", "qemu_machine", "qemu_accel", "kernel", "kernel_modules",
             "native_qemu_binary", "native_qemu_machine")
QEMU_MACHINE = "virt"
QEMU_ACCEL = "tcg,thread=multi"
# qemu_accel 只能写 TCG 的变体：描述里固定加速方式，只为确定性（tcg,thread=single）；HVF 由运行方式决定，不写进描述
_QEMU_OPT_RE = {"qemu_machine": re.compile(r"^virt(,[A-Za-z0-9_-]+=[A-Za-z0-9_.-]+)*$"),
                "native_qemu_machine": re.compile(r"^virt(,[A-Za-z0-9_-]+=[A-Za-z0-9_.-]+)*$"),
                "qemu_accel": re.compile(r"^tcg(,[A-Za-z0-9_-]+=[A-Za-z0-9_.-]+)*$")}


class BootFailure(Exception):
    """启动失败（内部用；start() 收集诊断信息后转成 PslError）。"""


# ---------------------------------------------------------------- 公共 API
def check_name(name: Optional[str]) -> str:
    name = name or DEFAULT_NAME
    if not NAME_RE.match(name):
        C.die("实例名只能用小写字母、数字、_ . -（以字母或数字开头，最长 32）：%r" % name)
    return name


def instance_dir(name: str) -> Path:
    """实例目录 out/emu/<名字>（不保证存在）。"""
    return STATE_ROOT / check_name(name)


def serial_log_path(name: str) -> Path:
    """实例的串口日志（QEMU chardev logfile；每次 start 时上一份改名为 serial.prev.log）。"""
    return instance_dir(name) / "serial.log"


def container_name(name: str) -> str:
    return "psl-emu-" + check_name(name)


def backend_index() -> Dict[str, Path]:
    """{后端名: 描述文件}；local/emu/backends 里的同名描述覆盖 emu/backends 的。"""
    idx: Dict[str, Path] = {}
    for d in BACKEND_DIRS:
        if d.is_dir():
            for p in sorted(d.glob("*.json")):
                idx.setdefault(p.stem, p)
    return idx


def list_backends() -> List[str]:
    return sorted(backend_index())


def default_backend() -> str:
    """有 copro-sim 的描述文件（local）时默认用它，否则 none。"""
    return "copro-sim" if "copro-sim" in backend_index() else "none"


DEFAULT_BACKEND = default_backend()


def _is_local(path: Path) -> bool:
    try:
        path.resolve().relative_to(LOCAL_BACKENDS_DIR.resolve())
        return True
    except ValueError:
        return False


def _selftest_problems(sel) -> List[str]:
    """selftest 字段里已知键的类型检查（未知键原样保留）。"""
    if not isinstance(sel, dict):
        return ["selftest 必须是对象"]
    out = []

    def regex_ok(key: str, v) -> None:
        if not isinstance(v, str):
            out.append("%s 必须是字符串" % key)
            return
        try:
            re.compile(v)
        except re.error as e:
            out.append("%s 不是合法的正则：%s" % (key, e))

    def spec_ok(key: str, v) -> None:
        if not isinstance(v, dict) or not isinstance(v.get("args"), list) \
                or not all(isinstance(x, str) for x in v["args"]):
            out.append("%s 必须是 {\"args\": [字符串…], \"regex\": 字符串}" % key)
            return
        regex_ok(key + ".regex", v.get("regex"))

    if "system_name_regex" in sel:
        regex_ok("selftest.system_name_regex", sel["system_name_regex"])
    if "mean_y_range" in sel:
        r = sel["mean_y_range"]
        if not (isinstance(r, list) and len(r) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                                              for x in r) and r[0] < r[1]):
            out.append("selftest.mean_y_range 必须是 [下限, 上限]（数字，下限 < 上限）")
    if "logs" in sel:
        if not isinstance(sel["logs"], list):
            out.append("selftest.logs 必须是列表")
        else:
            for i, spec in enumerate(sel["logs"]):
                spec_ok("selftest.logs[%d]" % i, spec)
    if "copro_probe" in sel:
        spec_ok("selftest.copro_probe", sel["copro_probe"])
    if "display" in sel:
        d = sel["display"]
        ok = isinstance(d, dict) and isinstance(d.get("client"), list) and d["client"] \
            and all(isinstance(x, str) for x in d["client"]) \
            and isinstance(d.get("size"), list) and len(d["size"]) == 2 and all(isinstance(x, int) for x in d["size"]) \
            and isinstance(d.get("viewports"), list) and d["viewports"] \
            and (d.get("test_package") is None or isinstance(d["test_package"], str))
        if ok:
            for v in d["viewports"]:
                ok = ok and isinstance(v, dict) and isinstance(v.get("rect"), list) and len(v["rect"]) == 4 \
                    and all(isinstance(x, int) for x in v["rect"]) and isinstance(v.get("colors"), list) \
                    and len(v["colors"]) == 4 and all(isinstance(x, str) and re.match(r"^[0-9a-fA-F]{6}$", x)
                                                      for x in v["colors"])
        if not ok:
            out.append("selftest.display 必须是 {\"client\": [命令…], \"size\": [宽, 高], \"viewports\": "
                       "[{\"rect\": [x, y, w, h], \"colors\": [4 个 rrggbb]}…], \"test_package\": 路径或 null}")
    return out


def load_backend(name: str) -> dict:
    """读后端描述文件（先 local/emu/backends，再 emu/backends），补齐缺省字段后返回（不检查 available）。"""
    if not name or not isinstance(name, str) or not BACKEND_NAME_RE.match(name):
        C.die("后端名字不对：%r" % (name,))
    path = backend_index().get(name)
    if path is None:
        C.die("没有后端 %s（可用：%s；查找顺序 %s）" % (name, ", ".join(list_backends()) or "无",
                                                 " → ".join(C.rel(d) for d in BACKEND_DIRS)))
    try:
        data = json.loads(path.read_text())
    except ValueError as e:
        C.die("后端描述文件 %s 不是合法的 JSON：%s" % (C.rel(path), e))
    if not isinstance(data, dict):
        C.die("后端描述文件 %s 的顶层必须是对象" % C.rel(path))
    d = {}
    for k, v in BACKEND_DEFAULTS.items():
        d[k] = list(v) if isinstance(v, list) else (dict(v) if isinstance(v, dict) else v)
    d.update(data)
    local = _is_local(path)
    problems = []
    if not local and d.get("local_only") is True:
        problems.append("local_only=true 的后端描述应放在 %s（依赖逆向代码的部分只在本地）" % C.rel(LOCAL_BACKENDS_DIR))
    d["name"] = name
    d["source"] = C.rel(path)
    if local:
        d["local_only"] = True
    if d.get("guest_marker") is None:
        d["guest_marker"] = name
    for k in _STR_LISTS:
        if not isinstance(d[k], list) or not all(isinstance(x, str) for x in d[k]):
            problems.append("%s 必须是字符串列表" % k)
    for k in _OPT_STRS:
        if d[k] is not None and not isinstance(d[k], str):
            problems.append("%s 必须是字符串或 null" % k)
    for k, rx in _QEMU_OPT_RE.items():
        if isinstance(d[k], str) and not rx.match(d[k]):
            problems.append("%s 的形式不对：%r（%s[,键=值…]）" % (k, d[k], "tcg" if k == "qemu_accel" else "virt"))
    if not isinstance(d["monado_env"], dict):
        problems.append("monado_env 必须是对象")
    for k in ("available", "local_only"):
        if not isinstance(d[k], bool):
            problems.append("%s 必须是 true/false" % k)
    if not isinstance(d["guest_marker"], str) or not MARKER_RE.match(d["guest_marker"]):
        problems.append("guest_marker 必须是字符串，只能用字母、数字、_ . -（最长 64）")
    problems += _selftest_problems(d["selftest"])
    if problems:
        C.die("后端描述文件 %s 有错误：%s" % (C.rel(path), "；".join(problems)))
    return d


def load_state(name: str) -> dict:
    """emu.json（实例状态与记录）；没有则返回 {}。"""
    return C.load_json(instance_dir(name) / "emu.json", None) or {}


def save_state(name: str, st: dict) -> None:
    C.save_json(instance_dir(name) / "emu.json", st)


def current_backend(name: str = DEFAULT_NAME) -> dict:
    """实例最近一次 start 时记录的后端描述（guest_packages、guest_units、selftest 等，缺的字段补缺省值）。
    没启动过时抛 PslError。"""
    be = load_state(name).get("backend_descriptor")
    if not be:
        C.die("模拟器实例 %s 还没有启动过（%s 不存在）：先运行 psl emu start%s"
              % (name, C.rel(instance_dir(name) / "emu.json"), _opt(name)))
    d = {}
    for k, v in BACKEND_DEFAULTS.items():
        d[k] = list(v) if isinstance(v, list) else (dict(v) if isinstance(v, dict) else v)
    d.update(be)
    return d


def is_running(name: str = DEFAULT_NAME) -> bool:
    return runtime_state(name) == "running"


# ---------------------------------------------------------------- 小工具
def _opt(name: str) -> str:
    return "" if name == DEFAULT_NAME else " --name " + name


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _mib(n: float) -> str:
    return "%.1f MiB" % (n / (1 << 20))


def _size(n: float) -> str:
    return "%.1f GiB" % (n / (1 << 30)) if n >= (1 << 30) else _mib(n)


def _dur(sec: float) -> str:
    sec = int(sec)
    if sec < 60:
        return "%d 秒" % sec
    if sec < 3600:
        return "%d 分 %d 秒" % (sec // 60, sec % 60)
    return "%d 小时 %d 分" % (sec // 3600, (sec % 3600) // 60)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _work_path(p: str) -> Path:
    q = Path(os.path.expanduser(p))
    return (q if q.is_absolute() else C.WORK / q).resolve()


def _clean(line: str) -> str:
    return ANSI_RE.sub("", line).replace("\r", "").rstrip()


def serial_tail(name: str, lines: int = 40) -> str:
    """串口日志最后几行（去掉终端控制序列），失败诊断用。"""
    try:
        with open(serial_log_path(name), "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 65536))
            data = f.read()
    except OSError:
        return "  （没有串口日志）"
    out = [_clean(x) for x in data.decode("utf-8", "replace").splitlines()]
    out = [x for x in out if x.strip()]
    return "\n".join("  | " + x for x in out[-lines:]) or "  （串口日志是空的）"


def _parse_docker_time(s: str) -> Optional[float]:
    """docker 的 RFC 3339 时间（带纳秒、Z）→ epoch 秒。Python 3.9 的 fromisoformat 处理不了。"""
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z$", s.strip())
    if not m or s.startswith("0001-"):
        return None
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) + float(m.group(2) or 0)


def _ssh_banner(port: int, timeout: float = 2.0) -> bool:
    """端口上有没有 SSH 服务在应答（读到 "SSH-" 横幅）。QEMU 的 user 网络在客体还没起来时也接受 TCP 连接，
    所以只看能不能连上不够。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            return s.recv(8).startswith(b"SSH-")
    except OSError:
        return False


def _target(name: str, port: int) -> T.Target:
    """不登记、只用来连这个实例的 Target。"""
    return T.Target(name="emu:" + name, kind="emu", host="127.0.0.1", port=int(port), user=GUEST_USER,
                    container_host=container_name(name), container_port=int(port), emu=name)


def _ssh_ok(tgt: T.Target, timeout: float = 60) -> bool:
    """开发密钥登录并执行 true。不用 Target.reachable()：它的子进程超时是 timeout+10 秒，超时会抛 PslError；
    TCG 下客体刚起来、Docker VM 又忙时，第一次登录要十几秒到几十秒。"""
    try:
        cp = C.run(tgt.ssh_cmd("true"), check=False, capture=True, timeout=timeout)
    except C.PslError:
        return False
    return cp.returncode == 0


def _state_port(st: dict) -> Optional[int]:
    p = (st.get("ports") or {}).get("ssh")
    return int(p) if p else None


def _unregister(name: str, permanent: bool = False) -> None:
    """注销目标 emu:<名字>（实例没了或没启动起来时，别让 deploy/shell 连到一个不存在的模拟器）。

    它是默认目标时：permanent=False（start --fresh、启动失败）默认目标继续指向它，重新登记时恢复，期间不给 -t 的
    命令报错而不是落到别的机器上；permanent=True（psl emu reset）清空默认目标（T.remove 会提示怎么选）。"""
    tn = "emu:" + name
    try:
        if tn in T.all_targets():
            T.remove(tn, keep_default=not permanent)
            C.info("已注销目标 %s" % tn)
    except C.PslError as e:
        C.warn("注销目标 %s 失败：%s" % (tn, e))


# ---------------------------------------------------------------- 锁（fcntl.flock）
_HELD: Dict[str, int] = {}     # 本进程已持有的锁（可重入：start --fresh 内部调用 stop）


def _try_flock(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def _flock(path: Path, what: str, timeout: Optional[float] = None) -> Iterator[None]:
    """排他锁（进程退出时内核自动释放）。别的 psl 进程持有时打印它是谁并等待，超时报错。"""
    key = str(path)
    if _HELD.get(key):
        _HELD[key] += 1
        try:
            yield
        finally:
            _HELD[key] -= 1
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if not _try_flock(fd):
            try:
                holder = os.pread(fd, 200, 0).decode("utf-8", "replace").strip() or "?"
            except OSError:
                holder = "?"
            wait = lock_timeout() if timeout is None else timeout
            C.info("另一个 psl 进程正在操作（%s：%s），等它结束（最多 %s）" % (what, holder, _dur(wait)))
            deadline = time.time() + wait
            while not _try_flock(fd):
                if time.time() > deadline:
                    C.die("等了 %s，另一个 psl 进程仍持有锁 %s（%s）" % (_dur(wait), C.rel(path), holder))
                time.sleep(0.5)
        os.ftruncate(fd, 0)
        os.pwrite(fd, ("pid %d %s %s\n" % (os.getpid(), what, _now())).encode(), 0)
        _HELD[key] = 1
        try:
            yield
        finally:
            _HELD.pop(key, None)
    finally:
        os.close(fd)


def _instance_lock(name: str, what: str):
    return _flock(LOCK_DIR / (check_name(name) + ".lock"), "实例 %s 的 %s" % (name, what))


def _shared_lock():
    return _flock(LOCK_DIR / "shared.lock", "rootfs 快照 / ramdisk 缓存")


# ---------------------------------------------------------------- 文件快照
def clone_file(src: Path, dst: Path) -> bool:
    """零拷贝克隆 src → dst（dst 不能已存在）。macOS：clonefile(2)；Linux：FICLONE ioctl（cp --reflink=always 的做法）。
    文件系统不支持时返回 False，绝不退回整份复制（macOS 的 cp -c 会悄悄退回 copyfile(2)，所以不用它）。"""
    src_s, dst_s = os.fspath(src), os.fspath(dst)
    if sys.platform == "darwin":
        try:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            fn = libc.clonefile
        except (OSError, AttributeError) as e:
            C.debug("clonefile 不可用：%s" % e)
            return False
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        fn.restype = ctypes.c_int
        if fn(os.fsencode(src_s), os.fsencode(dst_s), 0) == 0:
            return True
        C.debug("clonefile %s → %s：%s" % (src_s, dst_s, os.strerror(ctypes.get_errno())))
        return False
    if sys.platform.startswith("linux"):
        ficlone = 0x40049409                     # _IOW(0x94, 9, int)
        try:
            sfd = os.open(src_s, os.O_RDONLY)
        except OSError as e:
            C.debug("打不开 %s：%s" % (src_s, e))
            return False
        try:
            dfd = os.open(dst_s, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except OSError as e:
            os.close(sfd)
            C.debug("建不了 %s：%s" % (dst_s, e))
            return False
        ok = False
        try:
            fcntl.ioctl(dfd, ficlone, sfd)
            ok = True
        except OSError as e:
            C.debug("FICLONE %s → %s：%s" % (src_s, dst_s, e))
        finally:
            os.close(dfd)
            os.close(sfd)
        if not ok:
            with contextlib.suppress(OSError):
                os.unlink(dst_s)
        return ok
    return False


def _snapshot_small(src: Path, dst: Path) -> Tuple[str, bool]:
    """小文件（内核）的快照：先试零拷贝克隆，不行就整份复制（有上限）。返回（快照的 sha256，是否克隆）。"""
    with contextlib.suppress(FileNotFoundError):
        dst.unlink()
    cloned = clone_file(src, dst)
    if not cloned:
        if src.stat().st_size > SMALL_COPY_MAX:
            C.die("%s 太大（%s），不能克隆时也不整份复制" % (src, _size(src.stat().st_size)))
        shutil.copyfile(str(src), str(dst))
    return C.sha256_file(dst), cloned


def qcow2_info(path: Path) -> dict:
    """读 qcow2 文件头：{"version", "virtual_size", "backing"}；不是 qcow2 或读不了时返回 {}。"""
    try:
        with open(path, "rb") as f:
            hdr = f.read(32)
            if len(hdr) < 32 or hdr[:4] != b"QFI\xfb":
                return {}
            version, boff, bsize, _cbits, vsize = struct.unpack(">IQIIQ", hdr[4:32])
            backing = None
            if boff and 0 < bsize < 1024:
                f.seek(boff)
                backing = f.read(bsize).decode("utf-8", "replace")
    except OSError:
        return {}
    return {"version": version, "virtual_size": vsize, "backing": backing}


# ---------------------------------------------------------------- stageA 产物
def locate_artefacts(be: dict, need_rootfs: bool = True) -> dict:
    """内核、initramfs、rootfs 的位置和各自 SHA256SUMS 的记录值（这里不计算 sha256）。

    need_rootfs=False：调用方用不到 stageA 现在的 rootfs（已有实例用自己的快照）。这时 ext4 或它的 SHA256SUMS
    暂时不在（stageA 正在重建）不算错，rootfs.sha256 为 None。"""
    sp = C.stagea_paths()
    if be.get("kernel"):
        kernel = C.require(_work_path(be["kernel"]), "后端 %s 的 kernel 不存在" % be["name"])
        moddir = _work_path(be["kernel_modules"]) if be.get("kernel_modules") else None
    else:
        kernel = C.require(sp["kernel"], "先构建 stageA 的测试内核：stageA/kernel-test/build-test-kernel.sh")
        moddir = sp["kernel_modules"]
    initramfs = C.require(sp["initramfs"], "先构建 PSL initramfs：stageA/initramfs/build-initramfs.sh")
    if need_rootfs:
        rootfs = C.require(sp["rootfs_ext4"], "先构建 rootfs：stageA/rootfs/build-rootfs.sh")
        C.require(sp["rootfs_sums"], "rootfs 没有 SHA256SUMS：重新运行 stageA/rootfs/build-rootfs.sh")
    rootfs = sp["rootfs_ext4"]
    rsha = C.recorded_sha256(sp["rootfs_sums"], rootfs.name) if sp["rootfs_sums"].exists() else None
    if not rsha and need_rootfs:
        C.die("%s 里没有 %s 的 sha256：重新运行 stageA 的 rootfs 构建" % (sp["rootfs_sums"], rootfs.name))
    extras = []
    for x in be.get("initrd_extra") or []:
        extras.append(str(C.require(_work_path(x), "后端 %s 的 initrd_extra 文件不存在" % be["name"])))

    def sums(path: Path, sums_file: Path) -> dict:
        rec = C.recorded_sha256(sums_file, path.name) if sums_file.exists() else None
        return {"path": str(path), "sums": str(sums_file) if rec else None, "sums_sha256": rec}

    return {
        "kernel": sums(kernel, kernel.parent / "SHA256SUMS"),
        "initramfs": sums(initramfs, sp["initramfs_sums"]),
        "rootfs": {"path": str(rootfs), "sha256": rsha, "sha256_from": C.rel(sp["rootfs_sums"]),
                   "sums": str(sp["rootfs_sums"])},
        "rootfs_dir": str(rootfs.parent),
        "kernel_modules": str(moddir) if moddir else None,
        "initrd_extra": extras,
    }


def _verified(what: str, sha: str, info: dict) -> dict:
    """现算的 sha256 与 SHA256SUMS 的记录比较：stageA 先写产物、最后写 SHA256SUMS，不一致 = 正在重建。"""
    want = info.get("sums_sha256")
    if want and want != sha:
        C.die("stageA 的 %s 和它的 SHA256SUMS 不一致（现算 %s，记录 %s）：可能正在重建，等构建结束再启动"
              % (what, sha[:12], want[:12]))
    return {"path": info["path"], "sha256": sha,
            "sha256_from": "现算，与 %s 一致" % C.rel(Path(info["sums"])) if want else "现算（没有 SHA256SUMS 记录）"}


def image_has_getty_override(rootfs_dir: Path) -> Optional[bool]:
    """stageA 镜像里有没有自己的 /etc/systemd/system/serial-getty@.service（看 out/rootfs/tree.list）；读不到时 None。"""
    try:
        with open(Path(rootfs_dir) / "tree.list", "rb") as f:
            return any(GETTY_OVERRIDE_ENTRY in line for line in f)
    except OSError:
        return None


def legacy_getty_wanted(getty_override: Optional[bool]) -> bool:
    v = (os.environ.get("PSL_EMU_GETTY_UNIT") or "auto").strip().lower()
    if v in ("1", "yes", "on", "true"):
        return True
    if v in ("0", "no", "off", "false"):
        return False
    return getty_override is False


def ensure_base_snapshot(art: dict) -> dict:
    """（持有 shared 锁时调用）stageA ext4 的零拷贝快照 out/emu/_base/rootfs-<sha16>.ext4，核对 sha256 后返回
    {path, dir, file, sha256, snapshot}。同一个 sha 已有快照时直接复用。不能克隆时退回直接用 stageA 的 ext4
    （snapshot=False，并警告；同样先核对 sha256）——绝不整份复制 4 GiB。"""
    rootfs = Path(art["rootfs"]["path"])
    sums = Path(art["rootfs"]["sums"])
    want = art["rootfs"]["sha256"]
    final = BASE_DIR / ("rootfs-%s.ext4" % want[:16])
    if final.is_file():
        # 快照只在核对过 sha256 之后才改名成这个名字，存在即可信（stageA 这时正在重建也没关系）
        C.info("复用 rootfs 快照 %s（sha256 %s，别的实例也在用或刚用过）" % (C.rel(final), want[:12]))
        return {"path": str(final), "dir": str(BASE_DIR), "file": final.name, "sha256": want, "snapshot": True}
    if rootfs.stat().st_mtime > sums.stat().st_mtime + 2:
        # stageA 的构建先写 ext4、最后写 SHA256SUMS：镜像比记录新 = 正在重建
        C.die("stageA 的 rootfs 镜像比它的 SHA256SUMS 新（%s）：可能正在重建，等构建结束再启动" % rootfs)
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    for stale in BASE_DIR.glob(".rootfs-*"):          # 持有 shared 锁：这些只能是中断留下的
        with contextlib.suppress(OSError):
            stale.unlink()
    tmp = BASE_DIR / (".rootfs-%s.tmp-%d" % (want[:16], os.getpid()))
    t0 = time.time()
    if not clone_file(rootfs, tmp):
        C.warn("这个文件系统不支持零拷贝克隆（APFS clonefile / reflink）：直接用 stageA 的 %s 作后备。"
               "stageA 在实例存在期间重建 rootfs 时，这个实例就不能再用（psl emu reset）" % rootfs)
        # 没有快照也要现算一遍：不核对的话，重建到一半或与记录不符的镜像会被直接拿去启动
        sha = C.sha256_file(rootfs)
        now = C.recorded_sha256(sums, rootfs.name)
        if sha != now or sha != want:
            C.die("stageA 的 rootfs 和它的 SHA256SUMS 不一致（现算 %s，记录 %s）：可能正在重建，等构建结束再启动"
                  % (sha[:12], (now or "无")[:12]))
        return {"path": str(rootfs), "dir": str(rootfs.parent), "file": rootfs.name, "sha256": sha, "snapshot": False}
    try:
        C.info("已克隆 rootfs（%.2f 秒，零拷贝），核对快照的 sha256（%s）……"
               % (time.time() - t0, _size(tmp.stat().st_size)))
        t1 = time.time()
        sha = C.sha256_file(tmp)
        now = C.recorded_sha256(sums, rootfs.name)
        if sha != now:
            C.die("stageA 的 rootfs 和它的 SHA256SUMS 不一致（快照 %s，记录 %s）：可能正在重建，等构建结束再启动"
                  % (sha[:12], (now or "无")[:12]))
        final = BASE_DIR / ("rootfs-%s.ext4" % sha[:16])
        os.chmod(str(tmp), 0o444)
        os.replace(str(tmp), str(final))
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    C.info("rootfs 快照 %s（sha256 %s，核对用了 %.1f 秒）" % (C.rel(final), sha[:12], time.time() - t1))
    return {"path": str(final), "dir": str(BASE_DIR), "file": final.name, "sha256": sha, "snapshot": True}


def _boot_changes(rec: dict, cur: dict) -> List[str]:
    return [k for k in ("kernel", "initramfs")
            if (rec.get(k) or {}).get("sha256") and rec[k]["sha256"] != cur[k]["sha256"]]


def check_base(name: str, st: dict, cur: dict, allow_boot_update: bool = False) -> List[str]:
    """已有实例：创建时（或上次 --allow-boot-update 时）记录的内核/initramfs sha256 与现算的比较。变了默认拒绝
    （DESIGN §4.1），--allow-boot-update 时接受（覆盖层只依赖 rootfs 快照）。返回变了的项。"""
    rec = st.get("base") or {}
    changed = _boot_changes(rec, cur)
    if not changed:
        return []
    opt = _opt(name)
    detail = "；".join("%s：记录 %s，现在 %s" % (k, rec[k]["sha256"][:12], cur[k]["sha256"][:12]) for k in changed)
    if not allow_boot_update:
        C.die("stageA 的启动产物变了（%s）。按约定要重建实例：psl emu reset%s 后重新 start（或 start --fresh）。\n"
              "  只换内核/initramfs、保留客体里的改动：psl emu start%s --allow-boot-update" % (detail, opt, opt))
    C.warn("启动产物变了（%s）：--allow-boot-update，保留覆盖层并更新记录" % detail)
    return changed


def check_rootfs(name: str, st: dict, art: dict) -> None:
    """已有实例的 rootfs：有快照时 stageA 再怎么重建都不影响（只提示）；没有快照（后备就是 stageA 的 ext4）时
    sha 变了一律拒绝。"""
    rec = (st.get("base") or {}).get("rootfs") or {}
    ov = st.get("overlay") or {}
    opt = _opt(name)
    backing_host = ov.get("backing_host")
    cur_sha = art["rootfs"]["sha256"]
    changed = bool(rec.get("sha256")) and bool(cur_sha) and rec["sha256"] != cur_sha
    detail = "记录 %s，现在 %s" % ((rec.get("sha256") or "?")[:12], (cur_sha or "?")[:12])
    if ov.get("snapshot"):
        if not backing_host or not Path(backing_host).is_file():
            C.die("实例 %s 的 rootfs 快照 %s 不见了：psl emu reset%s 后重新 start" % (name, backing_host, opt))
        if not cur_sha:
            C.warn("stageA 的 rootfs 现在没有记录（可能正在重建）；实例继续用它自己的快照 %s" % C.rel(Path(backing_host)))
        elif changed:
            C.warn("stageA 的 rootfs 在实例创建后变了（%s）。实例继续用它自己的快照 %s（客体里的改动都在）；"
                   "要换到新的 rootfs：psl emu reset%s 后重新 start（或 start%s --fresh）"
                   % (detail, C.rel(Path(backing_host)), opt, opt))
        return
    if changed:
        C.die("stageA 的 rootfs 变了（%s），而这个实例没有快照，覆盖层直接建在 stageA 的 ext4 上，不能再用：\n"
              "  运行 psl emu reset%s 后重新 start（或 psl emu start%s --fresh）；客体里的改动会丢失。" % (detail, opt, opt))
    rootfs = Path(backing_host or art["rootfs"]["path"])
    sums = Path(art["rootfs"]["sums"])
    if rootfs.exists() and sums.exists() and rootfs.stat().st_mtime > sums.stat().st_mtime + 2:
        C.die("stageA 的 rootfs 镜像比它的 SHA256SUMS 新（%s）：可能正在重建，等构建结束再启动" % rootfs)


# ---------------------------------------------------------------- 伪 vendor_boot ramdisk
def modname(path: str) -> str:
    n = path.rsplit("/", 1)[-1]
    for suf in (".ko.zst", ".ko.xz", ".ko.gz", ".ko"):
        if n.endswith(suf):
            n = n[:-len(suf)]
            break
    return n.replace("-", "_")


def parse_modules_dep(text: str) -> Dict[str, List[str]]:
    """depmod 的 modules.dep：{模块相对路径: [依赖相对路径…]}。"""
    dep: Dict[str, List[str]] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        mod, _, rest = line.partition(":")
        dep[mod.strip()] = rest.split()
    return dep


def module_closure(moddir: Path, names: Sequence[str]) -> List[Tuple[str, List[str]]]:
    """names 及其全部依赖，依赖在前：[(模块相对路径, [依赖相对路径…])]。内置模块跳过。"""
    dep = parse_modules_dep((moddir / "modules.dep").read_text())
    by_name: Dict[str, str] = {}
    for rel_path in dep:
        by_name.setdefault(modname(rel_path), rel_path)
    builtin = set()
    try:
        builtin = {modname(x.strip()) for x in (moddir / "modules.builtin").read_text().splitlines() if x.strip()}
    except OSError:
        pass
    order: List[str] = []
    done = set()

    def visit(n: str, stack: List[str]) -> None:
        if n in done:
            return
        if n in stack:
            C.die("模块依赖有环：%s" % " → ".join(stack + [n]))
        rel_path = by_name.get(n)
        if rel_path is None:
            if n in builtin:
                C.debug("模块 %s 是内置的，不放进 ramdisk" % n)
                done.add(n)
                return
            C.die("内核模块树 %s 里没有模块 %s" % (moddir, n))
        if not rel_path.endswith(".ko"):
            C.die("模块 %s 是压缩的（%s）：initramfs 的 busybox insmod 只认 .ko" % (n, rel_path))
        for d in dep[rel_path]:
            visit(modname(d), stack + [n])
        done.add(n)
        order.append(rel_path)

    for n in names:
        visit(n.replace("-", "_"), [])
    return [(r, dep[r]) for r in order]


def vendor_ramdisk_entries(moddir: Path, closure: List[Tuple[str, List[str]]]) -> List[Tuple[str, int, Optional[bytes]]]:
    """Android vendor_boot 风格的 /lib/modules：*.ko（平铺）+ modules.load（加载顺序）+ modules.dep
    （/lib/modules/<模块>.ko: /lib/modules/<依赖>.ko …，与 stageA mkassets.sh 的 gen_dep 相同的格式，
    PSL initramfs 的 mod_prepare 按文件名解析）。模块文件只读一次：cpio 和缓存键用的是同一份字节。"""
    files: List[Tuple[str, int, Optional[bytes]]] = []
    load: List[str] = []
    deplines: List[str] = []
    seen: Dict[str, str] = {}
    for rel_path, deps in closure:
        base = rel_path.rsplit("/", 1)[-1]
        if base in seen:
            C.die("两个模块同名（%s 和 %s），平铺的 /lib/modules 放不下" % (seen[base], rel_path))
        seen[base] = rel_path
        files.append(("lib/modules/" + base, 0o100644, (moddir / rel_path).read_bytes()))
        load.append(base)
        deplines.append("/lib/modules/%s:%s" % (base, "".join(" /lib/modules/" + d.rsplit("/", 1)[-1] for d in deps)))
    files.append(("lib/modules/modules.dep", 0o100644, ("\n".join(deplines) + "\n").encode()))
    files.append(("lib/modules/modules.load", 0o100644, ("\n".join(load) + "\n").encode()))
    files.sort(key=lambda e: e[0])
    return [("lib", 0o040755, None), ("lib/modules", 0o040755, None)] + files


def newc_archive(entries: Sequence[Tuple[str, int, Optional[bytes]]], mtime: int = VR_EPOCH) -> bytes:
    """最小的 cpio newc 写出器（内核 initramfs 的格式）：entries = [(路径, st_mode, 内容；目录为 None)]。
    属主 0:0、mtime 固定、inode 顺序编号，结果逐位可复现。"""
    out = bytearray()

    def header(ino: int, mode: int, nlink: int, size: int, namesize: int) -> bytes:
        fields = (ino, mode, 0, 0, nlink, mtime, size, 0, 0, 0, 0, namesize, 0)
        return b"070701" + b"".join(b"%08X" % f for f in fields)

    def pad(n: int) -> None:
        out.extend(b"\0" * ((-len(out)) % n))

    for ino, (name, mode, data) in enumerate(entries, 1):
        bname = name.encode() + b"\0"
        body = data if data is not None else b""
        out.extend(header(ino, mode, 2 if data is None else 1, len(body), len(bname)))
        out.extend(bname)
        pad(4)
        out.extend(body)
        pad(4)
    trailer = b"TRAILER!!!\0"
    out.extend(header(0, 0, 1, 0, len(trailer)) + trailer)
    pad(4)
    pad(512)
    return bytes(out)


def vendor_ramdisk_key(kernel_sha: str, names: Sequence[str], entries: Sequence[Tuple[str, int, Optional[bytes]]],
                       cpio: bytes) -> Tuple[dict, str]:
    """缓存键（字典）和它的短哈希：生成规则版本 + 内核 sha256 + 每个模块文件的 sha256 + 模块列表 + cpio 的 sha256。"""
    mods = {n.rsplit("/", 1)[-1]: _sha(data) for n, _mode, data in entries if data is not None and n.endswith(".ko")}
    key = {"builder": VR_BUILDER, "kernel_sha256": kernel_sha, "vendor_modules": list(names),
           "module_sha256": mods, "cpio_sha256": _sha(cpio)}
    return key, C.sha256_text(json.dumps(key, sort_keys=True))[:16]


def ensure_vendor_ramdisk(kernel_sha: str, art: dict, be: dict, runner: str = "docker") -> Tuple[Optional[dict], bytes]:
    """（持有 shared 锁时调用）生成/复用 out/emu/_cache/vendor-ramdisk-<键>.cpio.lz4（lz4 legacy，同 stageA 的
    vendor_ramdisk.cpio.lz4），返回（元数据，核对过的压缩字节）。后端换了内核又没给 kernel_modules 时返回 (None, b"")。
    压缩：docker 运行方式在 EMU_IMAGE 容器里跑 lz4，native 用宿主的 lz4（Homebrew）。键只管 cpio 本身（压缩器不同
    时缓存照样复用：内核解出来的是同一份 cpio）。"""
    moddir = art.get("kernel_modules")
    if not moddir:
        C.info("后端 %s 换了内核且没有给 kernel_modules：不生成伪 vendor_boot ramdisk" % be["name"])
        return None, b""
    moddir_p = Path(moddir)
    C.require(moddir_p / "modules.dep", "内核模块树不完整（缺 modules.dep）")
    names = list(VENDOR_MODULES) + [m for m in be.get("vendor_modules") or [] if m not in VENDOR_MODULES]
    closure = module_closure(moddir_p, names)
    entries = vendor_ramdisk_entries(moddir_p, closure)
    cpio = newc_archive(entries)
    key, kh = vendor_ramdisk_key(kernel_sha, names, entries, cpio)
    f = CACHE_DIR / ("vendor-ramdisk-%s.cpio.lz4" % kh)
    mf = CACHE_DIR / ("vendor-ramdisk-%s.json" % kh)
    meta = C.load_json(mf, None) or {}
    if f.is_file() and meta.get("key") == key:
        data = f.read_bytes()
        if _sha(data) == meta.get("sha256"):
            return meta, data
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".vr-", dir=str(CACHE_DIR)))
    try:
        (work / "vr.cpio").write_bytes(cpio)
        if runner == "native":
            if not C.have("lz4"):
                C.die("没有 lz4（brew install lz4）：原生运行方式在宿主上压缩伪 vendor_boot ramdisk")
            C.run(["lz4", "-l", "-9", "-f", "-q", str(work / "vr.cpio"), str(work / "vr.cpio.lz4")], capture=True,
                  timeout=300)
            ver = C.run(["lz4", "-V"], check=False, capture=True, timeout=30)
            compressor = "宿主 " + ((ver.stdout or ver.stderr or "lz4").strip().splitlines() or ["lz4"])[0].strip("* ")
        else:
            C.docker("run", "--rm", "-v", "%s:/w" % work, C.EMU_IMAGE,
                     "lz4", "-l", "-9", "-f", "-q", "/w/vr.cpio", "/w/vr.cpio.lz4", capture=True, timeout=300)
            compressor = "容器 %s 里的 lz4" % C.EMU_IMAGE
        data = (work / "vr.cpio.lz4").read_bytes()
        os.replace(str(work / "vr.cpio.lz4"), str(f))
    finally:
        shutil.rmtree(str(work), ignore_errors=True)
    meta = {"file": f.name, "key": key, "key_hash": kh, "sha256": _sha(data), "size": len(data),
            "modules": [r.rsplit("/", 1)[-1] for r, _ in closure], "kernel": art["kernel"]["path"],
            "modules_dir": str(moddir_p), "built": _now(), "compressor": compressor}
    C.save_json(mf, meta)
    C.info("伪 vendor_boot ramdisk：%s（%s，%d 字节）" % (C.rel(f), " ".join(meta["modules"]), meta["size"]))
    return meta, data


def compose_initrd(dest: Path, parts: Sequence[Union[bytes, Path]]) -> str:
    """把各段 ramdisk 直接拼接（真机 bootloader 的做法：vendor ramdisk 在前，init_boot 在后），返回 sha256。
    parts 是已核对过的字节（或文件路径）。"""
    tmp = dest.with_name(dest.name + ".tmp")
    h = hashlib.sha256()
    with open(tmp, "wb") as f:
        for p in parts:
            data = bytes(p) if isinstance(p, (bytes, bytearray)) else Path(p).read_bytes()
            f.write(data)
            h.update(data)
    os.replace(str(tmp), str(dest))
    return h.hexdigest()


# ---------------------------------------------------------------- 内核命令行与凭据
def sshd_dropin(user_keys_dir: str = EMU_KEYS_DIR) -> str:
    """客体的 /etc/ssh/sshd_config.d/05-psl-emu.conf。"""
    return "# psl emu\nAuthorizedKeysFile %s %s/%%u\n" % (IMAGE_AUTHORIZED_KEYS, user_keys_dir)


def guest_tmpfiles(pubkey: str, marker: str, user: str = GUEST_USER) -> str:
    """注入客体的 tmpfiles.d 行。f+~：每次启动都重写，内容 base64 编码（换了密钥或后端，下次启动就更新）。
    父目录由 systemd-tmpfiles 自动建（0755 root），不写 d 行：已有目录的属性保持镜像里的样子。"""
    pubkey = pubkey.strip()
    if not pubkey or "\n" in pubkey or not pubkey.startswith("ssh-"):
        C.die("开发公钥格式不对：%r" % pubkey[:60])
    if not isinstance(marker, str) or not MARKER_RE.match(marker):
        C.die("后端标记只能用字母、数字、_ . -：%r" % (marker,))
    if not NAME_RE.match(user):
        C.die("用户名不对：%r" % user)

    def b64(s: str) -> str:
        return base64.b64encode(s.encode()).decode()

    return ("f+~ %s 0644 root root - %s\n" % (SSHD_DROPIN_PATH, b64(sshd_dropin()))
            + "f+~ %s/%s 0644 root root - %s\n" % (EMU_KEYS_DIR, user, b64(pubkey + "\n"))
            + "f+~ %s 0644 root root - %s\n" % (MARKER_PATH, b64(marker + "\n")))


def credential_arg(cred: str, data: str) -> str:
    return "systemd.set_credential_binary=%s:%s" % (cred, base64.b64encode(data.encode()).decode())


def kernel_cmdline(pubkey: str, be: dict, legacy_getty: bool = False) -> str:
    parts = list(BASE_CMDLINE) + list(EMU_CMDLINE)
    creds = list(EMU_CREDENTIALS)
    if legacy_getty:
        parts += list(LEGACY_GETTY_CMDLINE)
        creds += list(LEGACY_GETTY_CREDENTIALS)
    parts += list(be.get("cmdline_extra") or [])
    parts += [credential_arg(cred, data) for cred, data in creds]
    parts.append(credential_arg("tmpfiles.extra", guest_tmpfiles(pubkey, be["guest_marker"])))
    s = " ".join(parts)
    if len(s) >= CMDLINE_MAX:
        C.die("内核命令行太长（%d 字节，arm64 上限 %d）%s" % (len(s), CMDLINE_MAX,
                                                    "：旧镜像的 getty 补丁占了约 530 字节" if legacy_getty else ""))
    return s


# ---------------------------------------------------------------- QEMU / docker 参数
_DOCKER_INFO: Dict[str, Optional[str]] = {}


def _docker_query(key: str, argv: Sequence[str]) -> Optional[str]:
    if key not in _DOCKER_INFO:
        cp = C.docker(*argv, check=False, capture=True, timeout=60)
        _DOCKER_INFO[key] = (cp.stdout or "").strip() if cp.returncode == 0 else None
    return _DOCKER_INFO[key]


def virtfs_security_model(runner: str = "docker") -> str:
    """9p 的 security_model。Docker Desktop（macOS，或 Linux 上的 Docker Desktop）：none——宿主文件经 VM 的文件
    共享呈现，客体看到的属主/权限就是共享层给的，setuid/设备节点到不了宿主。Linux 原生 dockerd：QEMU 在容器里是
    root，none 会让客体 root 在宿主共享目录里建 setuid-root 文件或设备节点 → mapped-xattr（客体的属主/权限/特殊
    文件只记在 user.virtfs.* 扩展属性里；宿主上的新文件属 root、权限 fmode/dmode）。PSL_EMU_9P_MODEL 可覆盖。"""
    env = (os.environ.get("PSL_EMU_9P_MODEL") or "").strip()
    if env:
        return env
    if sys.platform == "darwin" or runner == "native":
        # 原生 QEMU 以当前用户运行：none 下客体建的文件属当前用户，setuid/设备节点建不出来（没有 root 权限）
        return "none"
    osname = _docker_query("os", ("info", "--format", "{{.OperatingSystem}}")) or ""
    return "none" if "Docker Desktop" in osname else "mapped-xattr"


def qemu_argv(cfg: dict) -> List[str]:
    """容器里的 QEMU 参数。cfg：name container qemu_binary machine accel cpu smp memory cmdline port qemu_args virtfs_model。"""
    port = int(cfg["port"])
    model = cfg.get("virtfs_model") or "none"
    virtfs = "local,path=%s,mount_tag=%s,security_model=%s,id=share" % (CT_SHARE, SHARE_TAG, model)
    if model.startswith("mapped"):
        virtfs += ",fmode=0644,dmode=0755"
    argv = [cfg.get("qemu_binary") or QEMU_BINARY, "-name", cfg["container"],
            "-M", cfg.get("machine") or QEMU_MACHINE, "-cpu", cfg.get("cpu") or QEMU_CPU, "-smp", str(cfg["smp"]), "-m", str(cfg["memory"]),
            "-accel", cfg.get("accel") or QEMU_ACCEL, "-display", "none", "-no-reboot",
            "-kernel", CT_STATE + "/kernel", "-initrd", CT_STATE + "/initrd.img", "-append", cfg["cmdline"],
            # discard/detect-zeroes：客体 fstrim 和删文件能让覆盖层缩回去（virtio-blk 支持 discard）
            "-drive", "file=%s/root.qcow2,if=none,id=root,format=qcow2,discard=unmap,detect-zeroes=unmap" % CT_STATE,
            "-device", "virtio-blk-pci,drive=root",
            # 等价于 -nic user,model=virtio-net-pci,hostfwd=…；romfile= 关掉 iPXE 选项 ROM（镜像里没装，-kernel 启动用不到）
            "-netdev", "user,id=net0,hostfwd=tcp::%d-:22" % port,
            "-device", "virtio-net-pci,netdev=net0,romfile=",
            "-virtfs", virtfs,
            "-chardev", "socket,id=serial0,path=%s,server=on,wait=off,logfile=%s/serial.log,logappend=off"
            % (CT_SERIAL_SOCK, CT_STATE),
            "-serial", "chardev:serial0",
            "-monitor", "unix:%s,server=on,wait=off" % CT_MONITOR_SOCK]
    for a in cfg.get("qemu_args") or []:
        argv.append(a.replace("{state}", CT_STATE).replace("{name}", cfg["name"]))
    return argv


def docker_run_argv(cfg: dict) -> List[str]:
    """docker run 的参数（不含开头的 docker）。cfg 另需 image backend state_dir share base_dir（宿主上 rootfs 快照
    所在目录，只读挂到 base_mount，缺省 /base）。不加 --platform：QEMU 容器按 Docker 的本机平台运行。"""
    port = int(cfg["port"])
    return ["run", "-d", "--name", cfg["container"],
            "--network", C.NETWORK, "-p", "127.0.0.1:%d:%d" % (port, port),
            "--label", "psl.emu=%s" % cfg["name"], "--label", "psl.emu.port=%d" % port,
            "--label", "psl.emu.backend=%s" % cfg["backend"],
            "-v", "%s:%s:ro" % (cfg["base_dir"], cfg.get("base_mount") or CT_BASE),
            "-v", "%s:%s" % (cfg["state_dir"], CT_STATE),
            "-v", "%s:%s" % (cfg["share"], CT_SHARE),
            "-v", "%s:%s:ro" % (SCRIPTS_DIR, CT_SCRIPTS),
            cfg["image"], "bash", CT_SCRIPTS + "/run-qemu.sh"] + qemu_argv(cfg)


def docker_run_cause(stderr: str, port: int, container: str) -> str:
    """docker run 失败的原因（给人看的一句话）。"""
    e = stderr.lower()
    if "port is already allocated" in e or "address already in use" in e or ("bind for" in e and "failed" in e):
        return "宿主端口 127.0.0.1:%d 已被占用（别的程序或别的模拟器实例）：换一个 --ssh-port" % port
    if "is already in use by container" in e or ("conflict" in e and container.lower() in e):
        return "容器名 %s 已被占用（docker rm -f %s 之后重试）" % (container, container)
    if "no such image" in e or "unable to find image" in e or "pull access denied" in e:
        return "QEMU 镜像不存在"
    if "mounts denied" in e or "bind source path does not exist" in e or "invalid mount" in e:
        return "目录挂载失败（Docker Desktop 的文件共享里没有这个目录？）"
    if "cannot connect to the docker daemon" in e:
        return "连不上 Docker"
    return "原因见下面 docker 的输出"


IMAGE_PIN_ENV = "PSL_EMU_QEMU_IMAGE"


def backend_image(be: dict) -> str:
    """这个后端用的 QEMU 镜像。带设备模型的后端（描述里写了 qemu_image）可以用环境变量 PSL_EMU_QEMU_IMAGE 换成指定的
    镜像（标签或镜像号）：同一个标签被别的构建反复改指时，用它把一组运行固定在同一个模型上。不带设备模型的后端不受影响。"""
    pin = (os.environ.get(IMAGE_PIN_ENV) or "").strip()
    if pin and be.get("qemu_image"):
        return pin
    return be.get("qemu_image") or C.EMU_IMAGE


def _image_arch(image: str) -> Optional[str]:
    cp = C.docker("image", "inspect", "--format", "{{.Architecture}}", image, check=False, capture=True)
    return (cp.stdout or "").strip() or None if cp.returncode == 0 else None


def ensure_image(image: str) -> None:
    if C.image_exists(image):
        arch = _image_arch(image)
        darch = _docker_query("arch", ("version", "--format", "{{.Server.Arch}}"))
        if arch and darch and arch != darch:
            C.warn("QEMU 镜像 %s 是 %s 的，Docker 是 %s：QEMU 会在 qemu-user 里再翻译一层，非常慢。"
                   "删掉这个镜像后 psl 会按本机平台重建" % (image, arch, darch))
        return
    if image != C.EMU_IMAGE:
        C.die("后端要求的 QEMU 镜像 %s 不存在（应由提供这个后端的会话构建）" % image)
    C.info("构建 QEMU 镜像 %s（%s，本机平台，约 1–2 分钟，只需一次）" % (image, C.rel(EMU_SRC / "Dockerfile")))
    C.docker("build", "-t", image, str(EMU_SRC), stdout=sys.stderr)


def create_overlay(d: Path, base: dict, runner: str = "docker") -> str:
    """建 qcow2 覆盖层，返回它记录的后备文件路径。docker：在 emu 容器里建，后备文件 = 只读挂到 /base 的 rootfs 快照
    （记录的是容器内路径）；native：宿主的 qemu-img，记录宿主路径（docker 运行方式也能用，见 native_rebase）。"""
    if runner == "native":
        C.run([_qemu_img(), "create", "-q", "-f", "qcow2", "-F", "raw", "-b", base["path"], str(d / "root.qcow2")],
              capture=True, timeout=300)
        C.info("已创建覆盖层 %s → %s（只读后备）" % (C.rel(d / "root.qcow2"), C.rel(Path(base["path"]))))
        return base["path"]
    backing = "%s/%s" % (CT_BASE, base["file"])
    C.docker("run", "--rm", "-v", "%s:%s:ro" % (base["dir"], CT_BASE), "-v", "%s:%s" % (d, CT_STATE), C.EMU_IMAGE,
             "qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw", "-b", backing, CT_STATE + "/root.qcow2",
             capture=True, timeout=300)
    C.info("已创建覆盖层 %s → %s（只读后备）" % (C.rel(d / "root.qcow2"), C.rel(Path(base["path"]))))
    return backing


def monitor_command(name: str, command: str, timeout: float = 20) -> str:
    """经 QEMU 监视器（HMP）执行一条命令，返回输出（发完命令后再读约 1 秒）。"""
    if instance_runner(name) == "native":
        try:
            out = _unix_exchange(str(native_run_dir(name) / "monitor.sock"), (command + "\n").encode(),
                                 linger=1.0, timeout=timeout)
        except OSError as e:
            return "连不上监视器套接字：%s" % e
        return out.decode("utf-8", "replace")
    script = "(printf '%%s\\n' \"$1\"; sleep 1) | socat - UNIX-CONNECT:%s" % CT_MONITOR_SOCK
    try:
        cp = C.docker("exec", container_name(name), "sh", "-c", script, "sh", command,
                      check=False, capture=True, timeout=timeout)
    except C.PslError as e:
        return str(e)
    return (cp.stdout or "") + (cp.stderr or "")


def screendump(name: str, dest: Path, timeout: float = 30) -> Path:
    """把客体显卡当前的扫描输出存成 PPM（QEMU 监视器的 screendump；实例要在运行，后端要给了显卡）。"""
    name = check_name(name)
    if not is_running(name):
        C.die("模拟器 %s 没有运行：psl emu start%s" % (name, _opt(name)))
    tmp = instance_dir(name) / (".screendump-%d.ppm" % os.getpid())
    try:
        tmp.unlink()
    except OSError:
        pass
    out = monitor_command(name, "screendump %s" % qemu_path(name, "%s/%s" % (CT_STATE, tmp.name)), timeout=timeout)
    deadline = time.time() + timeout
    size = -1
    while time.time() < deadline:                 # 文件由 QEMU 写：等大小不再变
        try:
            now = tmp.stat().st_size
        except OSError:
            now = -1
        if now > 0 and now == size:
            break
        size = now
        time.sleep(0.5)
    if size <= 0:
        C.die("screendump 没有写出文件（这个后端没有显卡？）：%s" % ANSI_RE.sub("", out).strip()[-300:])
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(str(tmp), str(dest))
    return dest


def cmd_screenshot(args) -> int:
    dest = screendump(args.name, Path(args.output))
    C.info("截图已保存：%s（%d 字节）" % (dest, dest.stat().st_size))
    print(dest)
    return 0


# ---------------------------------------------------------------- 运行方式：native（宿主上的原生 QEMU）/ docker
def default_runner() -> str:
    """新启动用的运行方式：PSL_EMU_RUNNER，否则 macOS 上是 native，其他宿主是 docker（原生后端只在 macOS + HVF 上验证过）。"""
    env = (os.environ.get(RUNNER_ENV) or "").strip().lower()
    if env:
        if env not in RUNNERS:
            C.die("%s=%r 不对：只能是 %s" % (RUNNER_ENV, env, " 或 ".join(RUNNERS)))
        return env
    return "native" if sys.platform == "darwin" else "docker"


def instance_runner(name: str, st: Optional[dict] = None) -> str:
    """实例记录的运行方式。emu.json 里没有这一项的实例是这一版之前建的，都是 docker。没有实例时返回 default_runner()。"""
    st = load_state(name) if st is None else st
    if not st:
        return default_runner()
    return st.get("runner") or "docker"


def native_run_root() -> Path:
    raw = (os.environ.get("PSL_EMU_RUN_DIR") or "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path("/tmp") / ("psl-emu-%d" % os.getuid())


def native_run_dir(name: str, st: Optional[dict] = None) -> Path:
    """原生实例的套接字目录：启动时记在 emu.json 里（换了 PSL_EMU_RUN_DIR 也找得到正在运行的实例）。"""
    st = load_state(name) if st is None else st
    rd = (st or {}).get("run_dir")
    return Path(rd) if rd else native_run_root() / check_name(name)


def _proc_command(pid: int) -> str:
    """进程的完整命令行（ps -ww）；进程不在时返回空串。"""
    if pid <= 0:
        return ""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return ""
    except PermissionError:
        pass
    try:
        cp = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "command="], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (cp.stdout or "").strip()


def _read_pid(path: Path) -> int:
    try:
        return int(path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0


def _native_pids(name: str, st: Optional[dict] = None) -> Tuple[int, int]:
    """(包装脚本的进程号, QEMU 的进程号)，各自只在进程确实是这个实例的时候才给（核对命令行，防止进程号被重用）。"""
    rd = native_run_dir(name, st)
    tag = "-name %s " % container_name(name)
    wpid = _read_pid(rd / "wrapper.pid")
    qpid = _read_pid(rd / "qemu.child")
    wcmd = _proc_command(wpid)
    qcmd = _proc_command(qpid)
    w_ok = bool(wcmd) and str(NATIVE_SCRIPTS_DIR / "run-qemu.sh") in wcmd and tag in wcmd + " "
    q_ok = bool(qcmd) and tag in qcmd + " "
    return (wpid if w_ok else 0), (qpid if q_ok else 0)


def runtime_state(name: str) -> Optional[str]:
    """QEMU 的状态：running / exited（上次运行留下了容器或退出记录）/ None（没有）。
    docker 实例看容器；native 实例看包装脚本和 QEMU 进程。"""
    name = check_name(name)
    st = load_state(name)
    if instance_runner(name, st) == "native":
        if not st:
            return None
        wpid, qpid = _native_pids(name, st)
        if wpid or qpid:
            return "running"
        # 进程都不在了，但还没有收拾（psl emu stop 会删掉进程号文件）：QEMU 自己退出了（客体关机、崩溃）
        return "exited" if (native_run_dir(name, st) / "wrapper.pid").exists() else None
    if not st and not C.have("docker"):
        return None
    return C.container_state(container_name(name))


def _has_device_model(be: dict) -> bool:
    """后端带 QEMU 里的设备模型（描述里写了 qemu_image：Docker 下要那个镜像，原生运行时要阶段 B 的 macOS 版 QEMU）。"""
    return bool(be.get("qemu_image"))


def native_qemu_binary(be: dict) -> Path:
    """原生运行时用的 QEMU：描述的 native_qemu_binary；带设备模型的后端默认阶段 B 的 macOS 版；
    其他后端 PSL_EMU_NATIVE_QEMU 或 PATH 里的 qemu-system-aarch64（Homebrew）。"""
    if be.get("native_qemu_binary"):
        return _work_path(be["native_qemu_binary"])
    if _has_device_model(be):
        return C.WORK / NATIVE_MODEL_QEMU
    env = (os.environ.get(NATIVE_QEMU_ENV) or "").strip()
    if env:
        return Path(os.path.expanduser(env))
    found = shutil.which(QEMU_BINARY)
    return Path(found) if found else Path("/opt/homebrew/bin") / QEMU_BINARY


def check_model_qemu(binary: Path) -> Optional[str]:
    """阶段 B 的 macOS 版 QEMU 是不是最新的（build-qemu-macos.py --check）。返回问题说明，没问题返回 None。"""
    script = C.WORK / NATIVE_MODEL_QEMU_BUILD
    if not binary.is_file():
        return "没有 %s：先构建 tools/workspace.py run %s" % (binary, NATIVE_MODEL_QEMU_BUILD)
    if binary.resolve() != (C.WORK / NATIVE_MODEL_QEMU).resolve() or not script.is_file():
        return None
    try:
        cp = subprocess.run([sys.executable, str(script), "--check"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        C.warn("没有检查成 macOS 版 Vivian QEMU 是否最新：%s" % e)
        return None
    if cp.returncode == 3:
        return "%s 不是最新的（阶段 B 的 QEMU 源码、overlay 或补丁变了）：tools/workspace.py run %s" % (
            C.rel(binary), NATIVE_MODEL_QEMU_BUILD)
    if cp.returncode != 0:
        C.warn("%s --check 退出码 %d：%s" % (NATIVE_MODEL_QEMU_BUILD, cp.returncode, (cp.stdout or "").strip()[-300:]))
    return None


def _merge_machine(base: str, extra: Sequence[Tuple[str, str]]) -> str:
    """virt[,k=v…] 加上 extra 里的键值（同名键取 extra 的）。"""
    parts = base.split(",")
    opts = [kv.split("=", 1) for kv in parts[1:] if "=" in kv]
    keys = {k for k, _ in extra}
    return ",".join([parts[0]] + ["%s=%s" % (k, v) for k, v in opts if k not in keys] + ["%s=%s" % kv for kv in extra])


def resolve_accel(runner: str, be: dict, requested: Optional[str]) -> str:
    """这次启动的加速方式（hvf|tcg）。描述里固定了 qemu_accel（确定性配方）的后端一律 TCG；docker 只有 TCG。"""
    req = (requested or os.environ.get(ACCEL_ENV) or "").strip().lower() or None
    if req and req not in ACCELS:
        C.die("加速方式只能是 %s：%r" % (" 或 ".join(ACCELS), req))
    if runner == "docker":
        if req == "hvf":
            C.die("docker 运行方式只有 TCG（容器里没有 HVF）：去掉 --accel hvf，或用 --runner native")
        return "tcg"
    if be.get("qemu_accel"):
        if req == "hvf":
            C.warn("后端 %s 固定了 -accel %s（确定性配方）：不用 HVF" % (be["name"], be["qemu_accel"]))
        return "tcg"
    return req or "hvf"


def qemu_cpu_config(runner: str, be: dict, accel: str) -> Dict[str, str]:
    """{machine, accel, cpu}：QEMU 的 -M、-accel、-cpu。"""
    machine = be.get("qemu_machine") or QEMU_MACHINE
    if runner == "native" and be.get("native_qemu_machine"):
        machine = be["native_qemu_machine"]
    elif runner == "native" and accel == "hvf" and _has_device_model(be):
        machine = _merge_machine(machine, HVF_MODEL_MACHINE_OPTS)
    if accel == "hvf":
        return {"machine": machine, "accel": "hvf", "cpu": "host"}
    return {"machine": machine, "accel": be.get("qemu_accel") or QEMU_ACCEL, "cpu": QEMU_CPU}


# 后端描述里的容器内路径（/emu 实例目录、/run/psl-emu 套接字、/share 共享目录、/base 快照目录）→ 原生运行时的宿主路径。
# 只换出现在参数开头或 = : , 后面的整段前缀
_CT_PREFIX_RE = re.compile(r"(?:^|(?<=[=:,]))(%s)(?=/|,|$)" % "|".join(
    re.escape(p) for p in (CT_RUN, CT_STATE, CT_SHARE, CT_BASE)))


def _ct_map(name: str, st: dict) -> Dict[str, str]:
    ov = st.get("overlay") or {}
    base_dir = str(Path(ov["backing_host"]).parent) if ov.get("backing_host") else str(BASE_DIR)
    return {CT_RUN: str(native_run_dir(name, st)), CT_STATE: str(instance_dir(name)),
            CT_SHARE: str(st.get("share") or instance_dir(name) / "share"), CT_BASE: base_dir}


def translate_arg(arg: str, mapping: Dict[str, str], name: str, state_dir: str) -> str:
    """一个 QEMU 参数：先换容器内路径的前缀（mapping 为空时不换），再换占位符 {state} {name}。"""
    if mapping:
        arg = _CT_PREFIX_RE.sub(lambda m: mapping[m.group(1)], arg)
    return arg.replace("{state}", state_dir).replace("{name}", name)


def qemu_path(name: str, path: str) -> str:
    """描述或调用方写的容器内路径，在这个实例的 QEMU 看来是哪里（docker 实例原样返回）。"""
    st = load_state(name)
    if instance_runner(name, st) != "native":
        return path
    return translate_arg(path, _ct_map(name, st), name, str(instance_dir(name)))


# 原生实例的 QMP / 串口管道：一个小的中继进程（标准输入输出 ↔ UNIX 套接字），代替 docker exec … socat
_RELAY_PY = r"""
import os, select, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sys.argv[1])
fds = [0, s.fileno()]
while True:
    r = select.select(fds, [], [])[0]
    if 0 in r:
        d = os.read(0, 65536)
        if d:
            s.sendall(d)
        else:
            s.shutdown(socket.SHUT_WR)
            fds.remove(0)
    if s.fileno() in r:
        d = s.recv(65536)
        if not d:
            break
        os.write(1, d)
"""


def qmp_argv(name: str, socket_path: str) -> List[str]:
    """一条通到实例里 QMP 套接字的管道的命令行（标准输入写命令，标准输出读回复）。socket_path 是后端描述里写的
    路径（容器内路径）：docker 实例经 docker exec socat，原生实例直接连宿主上的套接字。"""
    if instance_runner(name) == "native":
        return [sys.executable, "-I", "-c", _RELAY_PY, qemu_path(name, socket_path)]
    C.docker_config_dir()
    return ["docker", "exec", "-i", container_name(name), "socat", "-", "UNIX-CONNECT:%s" % socket_path]


def _unix_exchange(path: str, data: bytes, linger: float = 1.0, timeout: float = 20) -> bytes:
    """连 UNIX 套接字、发 data，读到对端安静 linger 秒（或 timeout）为止。"""
    out = b""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall(data)
        deadline = time.time() + timeout
        quiet_until = time.time() + linger
        s.settimeout(0.2)
        while time.time() < min(deadline, quiet_until):
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            out += chunk
            quiet_until = time.time() + linger
    return out


def _public_path(p: Optional[str]) -> Optional[str]:
    """给证据记录用的路径：WORK 下的写成相对路径（stageb-qemu/out/macos/…），家目录下的写成 ~/…，不留宿主的家目录。"""
    if not p:
        return p
    try:
        return str(Path(p).resolve().relative_to(C.WORK))
    except ValueError:
        pass
    home = str(Path.home())
    return "~" + p[len(home):] if p.startswith(home + "/") else p


def model_identity(name: str) -> dict:
    """这个实例实际用的 QEMU（证据记录用）：docker 实例是镜像和镜像号，原生实例是二进制的路径和 sha256。"""
    st = load_state(name)
    if instance_runner(name, st) == "native":
        return {"runner": "native", "qemu_binary": _public_path(st.get("qemu_binary")),
                "qemu_binary_sha256": st.get("qemu_binary_sha256"), "qemu_version": st.get("qemu_version"),
                "accel": st.get("accel"), "machine": st.get("machine")}
    return {"runner": "docker", "image": st.get("image"), "image_id": st.get("image_id"),
            "qemu_version": st.get("qemu_version")}


def native_qemu_argv(cfg: dict) -> List[str]:
    """宿主上原生 QEMU 的参数。cfg：name container qemu_binary machine accel cpu smp memory cmdline port qemu_args
    virtfs_model state_dir run_dir share base_dir。与 qemu_argv（容器里）一一对应，只有路径和 SSH 转发的地址不同。"""
    port = int(cfg["port"])
    d, run, share = cfg["state_dir"], cfg["run_dir"], cfg["share"]
    for what, p in (("实例目录", d), ("套接字目录", run), ("共享目录", share)):
        if "," in p:
            C.die("%s的路径里有逗号，QEMU 的选项解析会把它拆开：%s" % (what, p))
    model = cfg.get("virtfs_model") or "none"
    virtfs = "local,path=%s,mount_tag=%s,security_model=%s,id=share" % (share, SHARE_TAG, model)
    if model.startswith("mapped"):
        virtfs += ",fmode=0644,dmode=0755"
    argv = [cfg["qemu_binary"], "-name", cfg["container"],
            "-M", cfg.get("machine") or QEMU_MACHINE, "-cpu", cfg.get("cpu") or QEMU_CPU, "-smp", str(cfg["smp"]),
            "-m", str(cfg["memory"]), "-accel", cfg.get("accel") or QEMU_ACCEL, "-display", "none", "-no-reboot",
            "-kernel", d + "/kernel", "-initrd", d + "/initrd.img", "-append", cfg["cmdline"],
            "-drive", "file=%s/root.qcow2,if=none,id=root,format=qcow2,discard=unmap,detect-zeroes=unmap" % d,
            "-device", "virtio-blk-pci,drive=root",
            # 只在回环口上转发（容器里是转发到容器的所有地址，再由 docker -p 限到宿主的 127.0.0.1）
            "-netdev", "user,id=net0,hostfwd=tcp:127.0.0.1:%d-:22" % port,
            "-device", "virtio-net-pci,netdev=net0,romfile=",
            "-virtfs", virtfs,
            "-chardev", "socket,id=serial0,path=%s/serial.sock,server=on,wait=off,logfile=%s/serial.log,logappend=off"
            % (run, d),
            "-serial", "chardev:serial0",
            "-monitor", "unix:%s/monitor.sock,server=on,wait=off" % run]
    mapping = {CT_RUN: run, CT_STATE: d, CT_SHARE: share, CT_BASE: cfg.get("base_dir") or str(BASE_DIR)}
    for a in cfg.get("qemu_args") or []:
        argv.append(translate_arg(a, mapping, cfg["name"], d))
    return argv


def _sock_paths(run_dir: Path, qemu_args: Sequence[str]) -> List[str]:
    """这次启动要建的 UNIX 套接字（串口、监视器，加上参数里出现的 unix:/path=）。"""
    out = [str(run_dir / "serial.sock"), str(run_dir / "monitor.sock")]
    for a in qemu_args:
        for m in re.finditer(r"(?:unix:|path=)(/[^,]+)", a):
            if m.group(1).endswith(".sock"):
                out.append(m.group(1))
    return out


def prepare_run_dir(name: str, run_dir: Path, qemu_args: Sequence[str]) -> None:
    """建套接字目录（0700）并检查套接字路径的长度（macOS 上限 104 字节，含结尾的 0）。"""
    long_ = [p for p in _sock_paths(run_dir, qemu_args) if len(os.fsencode(p)) >= SUN_PATH_MAX]
    if long_:
        C.die("UNIX 套接字路径超过 %d 字节：%s（PSL_EMU_RUN_DIR 换一个短目录）" % (SUN_PATH_MAX - 1, "、".join(long_)))
    root = run_dir.parent
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    rs = root.stat()
    if rs.st_uid != os.getuid():
        C.die("套接字目录 %s 不属于当前用户：PSL_EMU_RUN_DIR 换一个目录" % root)
    os.chmod(str(root), 0o700)
    run_dir.mkdir(mode=0o700, exist_ok=True)
    for p in run_dir.iterdir():                 # 上次留下的（实例锁保证这时没有运行中的 QEMU 用它们）
        if p.name.endswith((".sock", ".pid", ".child")):
            with contextlib.suppress(OSError):
                p.unlink()


def _native_run(name: str, d: Path, run_dir: Path, argv: Sequence[str]) -> int:
    """后台启动包装脚本（新会话：psl 被 Ctrl-C 或退出都不影响 QEMU），返回包装脚本的进程号。"""
    script = NATIVE_SCRIPTS_DIR / "run-qemu.sh"
    log = open(str(d / "qemu.log"), "wb")
    try:
        proc = subprocess.Popen(["/bin/bash", str(script), str(d), str(run_dir)] + [str(a) for a in argv],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=str(d),
                                start_new_session=True, close_fds=True)
    except OSError as e:
        C.die("启动原生 QEMU 失败：%s" % e)
    finally:
        log.close()
    (run_dir / "wrapper.pid").write_text("%d\n" % proc.pid)
    deadline = time.time() + 10                 # 等包装脚本把 QEMU 的进程号写出来（或者提前退出）
    while time.time() < deadline and not (run_dir / "qemu.child").exists() and proc.poll() is None:
        time.sleep(0.05)
    return proc.pid


def _native_signal(name: str, sig: int) -> bool:
    """给实例的 QEMU 发信号（QEMU 已经没了时发给包装脚本）。返回是否发出。"""
    wpid, qpid = _native_pids(name)
    for pid in (qpid, wpid):
        if pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, sig)
                return True
    return False


def _native_cleanup(name: str) -> None:
    """QEMU 退出后：等包装脚本写完退出记录，删掉套接字和进程号文件。"""
    C.wait_until(lambda: not any(_native_pids(name)), 10, interval=0.2)
    rd = native_run_dir(name)
    if rd.is_dir():
        for p in rd.iterdir():
            if p.name.endswith((".sock", ".pid", ".child")):
                with contextlib.suppress(OSError):
                    p.unlink()
        with contextlib.suppress(OSError):
            rd.rmdir()


def native_rebase(d: Path, backing_host: str) -> None:
    """把覆盖层记录的后备文件改成宿主路径（docker 建的覆盖层里记的是容器内路径 /base/…）。只改文件头（-u），
    后备文件的内容不变（同一个快照）。之后 docker 运行方式也能用：它把快照目录按同样的路径挂进容器。"""
    C.run([_qemu_img(), "rebase", "-u", "-F", "raw", "-b", backing_host, str(d / "root.qcow2")], capture=True, timeout=120)
    C.info("覆盖层的后备文件改记为宿主路径 %s（只改文件头）" % C.rel(Path(backing_host)))


def _qemu_img() -> str:
    found = shutil.which(NATIVE_QEMU_IMG)
    if not found:
        C.die("没有 qemu-img（brew install qemu）")
    return found


def _console_relay(path: str, interactive: bool) -> int:
    """原生实例的串口：标准输入输出 ↔ 串口套接字。交互时终端进 raw 模式，Ctrl-] 断开。"""
    import select
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(path)
    except OSError as e:
        C.die("连不上串口套接字 %s：%s" % (path, e))
    fin, fout = sys.stdin.fileno(), sys.stdout.fileno()
    saved = None
    if interactive:
        import termios
        import tty
        saved = termios.tcgetattr(fin)
        tty.setraw(fin)
    fds = [fin, s.fileno()]
    try:
        while True:
            r = select.select(fds, [], [])[0]
            if fin in r:
                data = os.read(fin, 4096)
                if interactive and b"\x1d" in data:
                    data = data[:data.index(b"\x1d")]
                    if data:
                        s.sendall(data)
                    break
                if not data:
                    s.shutdown(socket.SHUT_WR)
                    fds.remove(fin)
                else:
                    s.sendall(data)
            if s.fileno() in r:
                data = s.recv(65536)
                if not data:
                    break
                os.write(fout, data)
    finally:
        if saved is not None:
            import termios
            termios.tcsetattr(fin, termios.TCSADRAIN, saved)
        s.close()
    return 0


# ---------------------------------------------------------------- 共用文件的清理
def _instance_refs() -> Tuple[Set[str], Set[str]]:
    """所有实例引用的 rootfs 快照文件名（emu.json 和 qcow2 头里的后备文件）与 ramdisk 缓存文件名。"""
    bases: Set[str] = set()
    caches: Set[str] = set()
    if not STATE_ROOT.is_dir():
        return bases, caches
    for d in STATE_ROOT.iterdir():
        if not d.is_dir() or not NAME_RE.match(d.name):
            continue
        st = C.load_json(d / "emu.json", None) or {}
        ov = st.get("overlay") or {}
        if ov.get("backing_host"):
            bases.add(Path(ov["backing_host"]).name)
        backing = qcow2_info(d / "root.qcow2").get("backing")
        if backing:
            bases.add(PurePosixPath(backing).name)
        vr = st.get("vendor_ramdisk") or {}
        if vr.get("file"):
            caches.add(vr["file"])
    return bases, caches


def gc_shared() -> List[str]:
    """删除没有实例再用的 rootfs 快照和 ramdisk 缓存（以及中断留下的临时文件），返回删掉的路径。"""
    removed: List[str] = []
    with _shared_lock():
        bases, caches = _instance_refs()
        cache_stems = {c[:-len(".cpio.lz4")] for c in caches if c.endswith(".cpio.lz4")}
        victims = []
        if BASE_DIR.is_dir():
            victims += [p for p in BASE_DIR.iterdir() if p.name.startswith(".") or p.name not in bases]
        if CACHE_DIR.is_dir():
            for p in CACHE_DIR.iterdir():
                stem = p.name[:-len(".cpio.lz4")] if p.name.endswith(".cpio.lz4") else \
                    (p.name[:-len(".json")] if p.name.endswith(".json") else None)
                if p.name.startswith(".") or stem is None or stem not in cache_stems:
                    victims.append(p)
        for p in victims:
            try:
                if p.is_dir():
                    shutil.rmtree(str(p))
                else:
                    p.unlink()
                removed.append(C.rel(p))
            except OSError as e:
                C.warn("删不掉 %s：%s" % (C.rel(p), e))
    return removed


# ---------------------------------------------------------------- 启动
def _rotate_serial(d: Path) -> None:
    log = d / "serial.log"
    if log.exists():
        os.replace(str(log), str(d / "serial.prev.log"))


def _save_container_log(name: str) -> None:
    d = instance_dir(name)
    if not d.is_dir():
        return
    cp = C.docker("logs", "--tail", "500", container_name(name), check=False, capture=True)
    if cp.returncode == 0:
        (d / "qemu.log").write_text((cp.stdout or "") + (cp.stderr or ""))


def _remove_container(name: str) -> None:
    _save_container_log(name)
    C.docker("rm", "-f", container_name(name), check=False, capture=True)


def _remove_runtime(name: str, kill: bool = False) -> None:
    """收拾实例上一次运行留下的东西：docker 删容器（会结束 QEMU）；native 时 kill=True 先结束 QEMU，再删套接字和
    进程号文件（QEMU 的输出本来就直接写在 qemu.log 里）。"""
    if instance_runner(name) == "native":
        if kill and _native_signal(name, signal.SIGKILL):
            C.wait_until(lambda: not any(_native_pids(name)), 10, interval=0.2)
        _native_cleanup(name)
    else:
        _remove_container(name)


def _register(name: str, port: int, runner: str, note: str) -> None:
    """登记目标 emu:<名字>（幂等）。docker 实例：Docker 网络里的容器经 psl-emu-<名字> 连；原生实例：容器经
    host.docker.internal 连宿主上的转发端口（Docker Desktop 把它转到宿主的回环口）。"""
    if runner == "native":
        T.put(T.Target(name="emu:" + name, kind="emu", host="127.0.0.1", port=int(port), user=GUEST_USER,
                       container_host=DOCKER_HOST_ALIAS, container_port=int(port), emu=name, note=note))
    else:
        T.register_emu(name, port, note=note)


def _docker_run(name: str, argv: Sequence[str], port: int) -> None:
    """docker run -d；失败时删掉建了一半的容器（例如端口被占时容器停在 created），报出原因。"""
    cname = container_name(name)
    try:
        cp = C.docker(*argv, check=False, capture=True, timeout=180)
    except C.PslError as e:
        _remove_container(name)
        C.die("docker run 没有完成：%s" % e)
    if cp.returncode == 0:
        return
    err = (cp.stderr or "").strip()
    left = C.container_state(cname)
    _remove_container(name)
    C.die("启动模拟器容器 %s 失败：%s%s\n  docker：%s" % (
        cname, docker_run_cause(err, port, cname),
        "（已删除建了一半的容器，状态 %s）" % left if left else "", err[-1500:] or "（没有输出）"))


def _wait_for_ssh(name: str, tgt: T.Target, timeout: float, t0: float,
                  watch: Optional[Tuple[Path, Tuple[int, int, int]]] = None) -> float:
    """等 SSH（开发密钥登录执行 `true`）可用；串口日志出现致命信息、容器退出、或（没有快照时）stageA 重写了
    rootfs 时立即失败。返回用时（秒）。"""
    native = instance_runner(name) == "native"
    log = serial_log_path(name)
    pos = 0
    window = b""
    last_line = ""
    next_note = t0 + 30
    banner_since: Optional[float] = None
    fatal = [(p.encode(), why) for p, why in FATAL_SERIAL]
    while True:
        try:
            with open(log, "rb") as f:
                f.seek(pos)
                chunk = f.read()
        except OSError:
            chunk = b""
        if chunk:
            pos += len(chunk)
            window = window[-1024:] + chunk
            for pat, why in fatal:
                if pat in window:
                    raise BootFailure(why)
            for x in reversed(window.decode("utf-8", "replace").splitlines()):
                x = _clean(x).strip()
                if x:
                    last_line = x[:160]
                    break
        state = runtime_state(name)
        if state != "running":
            if native:
                code = ""
                with contextlib.suppress(OSError, IndexError):
                    code = (instance_dir(name) / "qemu.exit").read_text().split()[0]
                raise BootFailure("QEMU 已退出（%s；QEMU 输出见 %s）%s" % (
                    "退出码 " + code if code else "状态 %s" % state, C.rel(instance_dir(name) / "qemu.log"),
                    "：" + _qemu_log_tail(name) if _qemu_log_tail(name) else ""))
            raise BootFailure("容器已退出（状态 %s；QEMU 输出见 %s）" % (state, C.rel(instance_dir(name) / "qemu.log")))
        if watch is not None:
            try:
                s = watch[0].stat()
                now_sig = (s.st_ino, s.st_size, int(s.st_mtime))
            except OSError:
                now_sig = (0, 0, 0)
            if now_sig != watch[1]:
                raise BootFailure("stageA 在启动过程中重写了 rootfs %s（这个实例没有快照，客体会读到不一致的数据）"
                                  % watch[0])
        if _ssh_banner(tgt.port):
            if _ssh_ok(tgt, timeout=60):
                return time.time() - t0
            banner_since = banner_since or time.time()
            if time.time() - banner_since > 180:
                raise BootFailure("sshd 已经在应答，但开发密钥登录一直失败（凭据 tmpfiles.extra 没生效？）")
        now = time.time()
        if now - t0 > timeout:
            raise BootFailure("%d 秒内 SSH 没有起来" % timeout)
        if now >= next_note:
            C.info("仍在启动（%s）：%s" % (_dur(now - t0), last_line or "（串口还没有输出）"))
            next_note = now + 30
        time.sleep(1.5)


def _qemu_log_tail(name: str, n: int = 3) -> str:
    try:
        lines = [x.strip() for x in (instance_dir(name) / "qemu.log").read_text(errors="replace").splitlines() if x.strip()]
    except OSError:
        return ""
    return " / ".join(lines[-n:])[-600:]


def _mount_share(tgt: T.Target) -> bool:
    cmd = ("sudo mkdir -p {m} && {{ mountpoint -q {m} || sudo mount -t 9p -o trans=virtio,version=9p2000.L {tag} {m}; }}"
           .format(m=GUEST_SHARE, tag=SHARE_TAG))
    try:
        cp = tgt.ssh(cmd, check=False, capture=True, timeout=60)
    except C.PslError as e:
        C.warn("客体里挂载共享目录失败：%s" % e)
        return False
    if cp.returncode != 0:
        C.warn("客体里挂载共享目录失败：%s" % (cp.stderr or "").strip()[-300:])
        return False
    return True


def start(name: str = DEFAULT_NAME, backend: Optional[str] = None, ssh_port: Optional[int] = None,
          memory: Optional[int] = None, smp: Optional[int] = None, share: Optional[str] = None,
          timeout: int = DEFAULT_TIMEOUT, fresh: bool = False, allow_boot_update: bool = False,
          runner: Optional[str] = None, accel: Optional[str] = None) -> dict:
    """启动实例并等到 SSH 可用、登记目标 emu:<名字>。已在运行时只返回状态（没有 boot_seconds）。
    返回 status(name) 的字典，另加 boot_seconds。同一实例的 start/stop/reset 互斥（实例锁）。
    runner：native|docker（缺省：PSL_EMU_RUNNER，再缺省沿用实例上次的，再缺省 default_runner()）；
    accel：hvf|tcg，只对 native 有意义（缺省：PSL_EMU_ACCEL，再缺省沿用上次给过的，再缺省 hvf）。"""
    name = check_name(name)
    try:
        with _instance_lock(name, "start"):
            return _start(name, backend, ssh_port, memory, smp, share, timeout, fresh, allow_boot_update,
                          runner, accel)
    finally:
        # 放在最后（成功或失败都做）：--fresh 删掉的实例原来用的快照，如果 stageA 没变，新实例直接复用
        for r in gc_shared():
            C.info("已删除没有实例再用的 %s" % r)


def _start(name: str, backend: Optional[str], ssh_port: Optional[int], memory: Optional[int], smp: Optional[int],
           share: Optional[str], timeout: int, fresh: bool, allow_boot_update: bool,
           runner: Optional[str] = None, accel: Optional[str] = None) -> dict:
    cname = container_name(name)
    d = instance_dir(name)
    if d.exists() and not d.is_dir():
        C.die("%s 不是目录：换一个实例名" % C.rel(d))
    for what, v, allowed in (("--runner", runner, RUNNERS), ("--accel", accel, ACCELS)):
        if v and v not in allowed:
            C.die("%s 只能是 %s：%r" % (what, " 或 ".join(allowed), v))
    cstate = runtime_state(name)
    if cstate == "running" and not fresh:
        st = load_state(name)
        was = instance_runner(name, st)
        C.info("模拟器 %s 已在运行（%s），不重复启动" % (name, "容器 " + cname if was == "docker" else "原生 QEMU"))
        if (backend and backend != st.get("backend")) or (ssh_port and ssh_port != _state_port(st)) \
                or (runner and runner != was) or (accel and accel != st.get("accel")):
            C.warn("这次给的 --backend/--ssh-port/--runner/--accel 没有生效：先 psl emu stop%s" % _opt(name))
        if _state_port(st):
            _register(name, _state_port(st), was, "QEMU 模拟器（后端 %s）" % st.get("backend"))   # 幂等
        return status(name)
    if fresh:
        if cstate is not None:
            _stop(name)
        _delete_instance_dir(name)
        _unregister(name)
    elif cstate is not None:
        C.info("清理上次留下的%s（状态 %s）" % ("容器 " + cname if instance_runner(name) == "docker" else "原生 QEMU 进程记录",
                                          cstate))
        _remove_runtime(name, kill=True)

    st = load_state(name)
    be = load_backend(backend or st.get("backend") or default_backend())
    if not be["available"]:
        C.die("后端 %s 还不能用（available=false）：%s" % (be["name"], be.get("description", "")))
    env_runner = (os.environ.get(RUNNER_ENV) or "").strip().lower() or None
    runner = runner or env_runner or st.get("runner") or default_runner()
    if runner not in RUNNERS:
        C.die("运行方式只能是 %s：%r（%s）" % (" 或 ".join(RUNNERS), runner, RUNNER_ENV))
    accel_requested = accel or st.get("accel_requested")       # 只记命令行给的：环境变量不沿用到下次
    accel = resolve_accel(runner, be, accel or (os.environ.get(ACCEL_ENV) or "").strip().lower() or accel_requested)
    cpu_cfg = qemu_cpu_config(runner, be, accel)
    if runner == "native":
        qemu_bin = native_qemu_binary(be)
        problem = check_model_qemu(qemu_bin) if _has_device_model(be) else \
            (None if qemu_bin.is_file() else "没有 %s（brew install qemu，或用 %s 指定）" % (qemu_bin, NATIVE_QEMU_ENV))
        if problem:
            C.die("原生运行方式用不了后端 %s：%s" % (be["name"], problem))
        _qemu_img()
    port = int(ssh_port or _state_port(st) or DEFAULT_SSH_PORT)
    if not 1 <= port <= 65535:
        C.die("端口不对：%d" % port)
    if C.port_open("127.0.0.1", port, timeout=0.5):
        C.die("宿主端口 127.0.0.1:%d 已被占用（别的程序或别的模拟器实例）：换一个 --ssh-port" % port)
    memory = int(memory or st.get("memory") or DEFAULT_MEMORY)
    smp = int(smp or st.get("smp") or DEFAULT_SMP)
    if memory < 512 or smp < 1 or smp > 16:
        C.die("--memory 至少 512（MiB），--smp 在 1–16 之间")
    if memory > DEFAULT_MEMORY and runner == "docker":
        C.warn("客体内存 %d MiB 超过默认的 %d MiB：注意 Docker VM 的内存上限（psl doctor 的“docker 资源”一行显示总量），"
               "QEMU 容器和同时运行的编译也要内存" % (memory, DEFAULT_MEMORY))
    if share:
        share_dir = Path(os.path.expanduser(share)).resolve()
    elif st.get("share") and Path(st["share"]).is_dir():
        share_dir = Path(st["share"])
    else:
        share_dir = d / "share"
    if C.disk_free_gib(C.DEVTOOLS) < 2:
        C.warn("磁盘只剩 %.1f GiB：覆盖层会随客体写入增长" % C.disk_free_gib(C.DEVTOOLS))

    image = None
    if runner == "docker":
        image = backend_image(be)
        if image != (be.get("qemu_image") or C.EMU_IMAGE):
            C.info("模型镜像用环境变量 %s 指定的 %s（后端描述里是 %s）" % (IMAGE_PIN_ENV, image, be.get("qemu_image")))
        ensure_image(C.EMU_IMAGE)          # qemu-img、lz4 总在这个镜像里跑
        ensure_image(image)
        C.ensure_network()
    elif (os.environ.get(IMAGE_PIN_ENV) or "").strip() and _has_device_model(be):
        C.warn("%s 只对 docker 运行方式有效；原生运行方式用 %s" % (IMAGE_PIN_ENV, C.rel(native_qemu_binary(be))))
    _priv, pub = C.ensure_dev_key()
    ov0 = st.get("overlay") or {}
    reuse_snapshot = bool((d / "root.qcow2").exists() and ov0.get("snapshot") and ov0.get("backing_host")
                          and Path(ov0["backing_host"]).is_file())
    art = locate_artefacts(be, need_rootfs=not reuse_snapshot)

    new_dir = not d.exists()
    d.mkdir(parents=True, exist_ok=True)
    overlay = d / "root.qcow2"
    knew = d / "kernel.new"
    try:
        # 内核：零拷贝快照进实例目录再算 sha256（QEMU 启动的就是核对过的这份）；initramfs：读一次、算 sha256、
        # 用同一份字节拼 initrd。现算值与 SHA256SUMS 不一致 = stageA 正在重建。
        ksha, _ = _snapshot_small(Path(art["kernel"]["path"]), knew)
        ibytes = Path(art["initramfs"]["path"]).read_bytes()
        cur = {"kernel": _verified("内核", ksha, art["kernel"]),
               "initramfs": _verified("initramfs", _sha(ibytes), art["initramfs"])}
        extras = []
        for x in art["initrd_extra"]:
            data = Path(x).read_bytes()
            extras.append(data)
            cur.setdefault("initrd_extra", []).append({"path": x, "sha256": _sha(data)})

        if overlay.exists():
            if not st.get("overlay") or not (st.get("base") or {}).get("rootfs"):
                C.die("覆盖层 %s 存在，但 emu.json 里没有它的后备记录（emu.json 丢了？）：psl emu reset%s 后重新 start"
                      % (C.rel(overlay), _opt(name)))
            if not st["overlay"].get("backing_host"):
                C.die("实例 %s 是旧版 psl（emu.json 版本 %s）建的，没有 rootfs 快照记录，这一版不能接着用：\n"
                      "  psl emu reset%s 后重新 start（或 psl emu start%s --fresh）；客体里的改动会丢失。"
                      % (name, st.get("version", 1), _opt(name), _opt(name)))
            want = st["overlay"].get("backing")
            got = qcow2_info(overlay).get("backing")
            if got != want:
                C.die("覆盖层的后备文件（%s）和 emu.json 的记录（%s）不一致：psl emu reset%s" % (got, want, _opt(name)))
            check_rootfs(name, st, art)
            if runner == "native" and want != st["overlay"]["backing_host"]:
                native_rebase(d, st["overlay"]["backing_host"])     # docker 建的覆盖层：后备文件记的是容器内路径
                st["overlay"]["backing"] = st["overlay"]["backing_host"]
                save_state(name, st)
            for k in check_base(name, st, cur, allow_boot_update):
                st["base"][k] = cur[k]
            for k in ("kernel", "initramfs"):
                st["base"].setdefault(k, cur[k])
        else:
            with _shared_lock():
                base = ensure_base_snapshot(art)
                backing = create_overlay(d, base, runner)
                rootfs_rec = dict(art["rootfs"], sha256=base["sha256"], snapshot=base["snapshot"],
                                  getty_override=image_has_getty_override(Path(art["rootfs_dir"])),
                                  sha256_from=("快照现算，与 %s 一致" if base["snapshot"] else "现算，与 %s 一致（没有快照）")
                                  % C.rel(Path(art["rootfs"]["sums"])))
                rootfs_rec.pop("sums", None)
                st = {"version": 2, "name": name, "created": _now(),
                      "base": {"kernel": cur["kernel"], "initramfs": cur["initramfs"], "rootfs": rootfs_rec},
                      "overlay": {"file": "root.qcow2", "backing": backing, "backing_host": base["path"],
                                  "snapshot": base["snapshot"]},
                      "boots": []}
                save_state(name, st)          # 在 shared 锁里写：清理快照的进程看得到这个引用
        os.replace(str(knew), str(d / "kernel"))
    finally:
        with contextlib.suppress(OSError):
            knew.unlink()
        if new_dir and not overlay.exists():
            with contextlib.suppress(OSError):
                d.rmdir()             # 第一次 start 在建覆盖层之前就失败了：不留下空的实例目录

    with _shared_lock():
        vr, vr_bytes = ensure_vendor_ramdisk(cur["kernel"]["sha256"], art, be, runner)
    initrd_sha = compose_initrd(d / "initrd.img", ([vr_bytes] if vr else []) + [ibytes] + extras)
    getty_override = st["base"]["rootfs"].get("getty_override")
    if "getty_override" not in st["base"]["rootfs"]:
        getty_override = image_has_getty_override(Path(art["rootfs_dir"]))
    legacy_getty = legacy_getty_wanted(getty_override)
    cmdline = kernel_cmdline(pub.read_text(), be, legacy_getty=legacy_getty)
    C.write_text(d / "cmdline", cmdline + "\n")

    share_dir.mkdir(parents=True, exist_ok=True)
    if share_dir == d / "share":
        # Docker Desktop 把宿主文件呈现为 root 所有，9p（security_model=none）原样转给客体：目录不是所有人可写时
        # 客体的 psl 用户写不进去。默认共享目录是专用的，放开写权限；客体新建的文件属主是 psl（uid 1000）。
        os.chmod(str(share_dir), 0o777)
    elif not os.stat(str(share_dir)).st_mode & 0o002:
        C.warn("共享目录 %s 不是所有人可写：客体里只有 root（sudo）能写，psl 用户只能读" % share_dir)

    ov = st["overlay"]
    backing_host = Path(ov["backing_host"])
    model = virtfs_security_model(runner)
    cfg = {"name": name, "container": cname, "image": image, "backend": be["name"], "cpu": cpu_cfg["cpu"],
           "qemu_binary": be.get("qemu_binary") or QEMU_BINARY,
           "machine": cpu_cfg["machine"], "accel": cpu_cfg["accel"], "qemu_args": be.get("qemu_args") or [],
           "smp": smp, "memory": memory, "port": port, "cmdline": cmdline, "virtfs_model": model,
           "base_dir": str(backing_host.parent), "base_mount": str(PurePosixPath(ov["backing"]).parent),
           "state_dir": str(d), "share": str(share_dir)}
    new_st = dict(st)
    for k in ("docker_run", "qemu_argv", "image", "image_id", "qemu_binary", "qemu_binary_sha256", "run_dir"):
        new_st.pop(k, None)
    if runner == "native":
        run_dir = native_run_root() / name
        cfg.update({"qemu_binary": str(qemu_bin), "run_dir": str(run_dir)})
        run_argv = native_qemu_argv(cfg)
        new_st.update({"qemu_argv": run_argv, "run_dir": str(run_dir), "qemu_binary": str(qemu_bin),
                       "qemu_binary_sha256": C.sha256_file(qemu_bin)})
    else:
        run_argv = docker_run_argv(cfg)
        new_st.update({"image": image, "image_id": C.image_id(image), "docker_run": run_argv})
    new_st.update({"name": name, "container": cname, "runner": runner, "accel": accel, "accel_requested": accel_requested,
                   "machine": cpu_cfg["machine"],
                   "backend": be["name"], "backend_descriptor": be, "ports": {"ssh": port}, "memory": memory,
                   "smp": smp, "cpu": cpu_cfg["cpu"], "virtfs_model": model, "share": str(share_dir),
                   "kernel_modules": art["kernel_modules"], "vendor_ramdisk": vr, "initrd_sha256": initrd_sha,
                   "initrd_parts": ([vr["file"]] if vr else []) + [art["initramfs"]["path"]] + art["initrd_extra"],
                   "legacy_getty": legacy_getty, "cmdline": cmdline,
                   "last_start": _now(), "share_mounted": False})
    watch = None
    if not ov.get("snapshot"):
        s = backing_host.stat()
        watch = (backing_host, (s.st_ino, s.st_size, int(s.st_mtime)))
    _rotate_serial(d)

    C.info("启动模拟器 %s（后端 %s，%s，%d 核 / %d MiB，%s；SSH 端口 %d）" % (
        name, be["name"], "原生 QEMU " + C.rel(Path(cfg["qemu_binary"])) if runner == "native" else "Docker 容器",
        smp, memory, accel.upper() + ("，-M " + cpu_cfg["machine"] if cpu_cfg["machine"] != QEMU_MACHINE else ""), port))
    t0 = time.time()
    if runner == "native":
        prepare_run_dir(name, run_dir, be.get("qemu_args") or [])
        save_state(name, new_st)       # 先记下运行方式和套接字目录：等 SSH 时按它查进程
        _native_run(name, d, run_dir, run_argv)
    else:
        _docker_run(name, run_argv, port)
        save_state(name, new_st)           # 容器起来以后才记下这次的设置（下次不给参数时沿用）
    tgt = _target(name, port)
    try:
        elapsed = _wait_for_ssh(name, tgt, timeout, t0, watch)
    except BootFailure as e:
        tail = serial_tail(name)
        _remove_runtime(name, kill=True)
        _unregister(name)
        C.die("模拟器 %s 启动失败：%s\n串口日志最后几行（全文 %s）：\n%s" % (name, e, C.rel(serial_log_path(name)), tail))
    except KeyboardInterrupt:
        C.warn("已中断等待；模拟器还在后台启动：psl emu status%s / psl emu stop%s" % (_opt(name), _opt(name)))
        raise
    C.info("SSH 可用：启动到 SSH 用了 %.1f 秒" % elapsed)
    mounted = _mount_share(tgt)
    _register(name, port, runner, "QEMU 模拟器（后端 %s%s）" % (be["name"], "，原生 " + accel.upper() if runner == "native" else ""))
    st = load_state(name)
    st["last_boot_seconds"] = round(elapsed, 1)
    st["share_mounted"] = mounted
    with contextlib.suppress(OSError, IndexError):
        st["qemu_version"] = (d / "qemu.started").read_text().split(None, 1)[1].strip()
    st["boots"] = (st.get("boots") or [])[-19:] + [{"started": st.get("last_start"), "ssh_seconds": round(elapsed, 1),
                                                     "backend": be["name"], "runner": runner, "accel": accel}]
    save_state(name, st)
    res = status(name, check_ssh=False)
    res["boot_seconds"] = round(elapsed, 1)
    return res


def _print_started(res: dict) -> None:
    name = res["name"]
    key = C.KEYS / "psl_ed25519"
    print("模拟器 %s 已启动（后端 %s%s）：启动到 SSH 可用 %.1f 秒"
          % (name, res["backend"], "，local" if res.get("backend_local_only") else "", res["boot_seconds"]))
    print("  目标：emu:%s       psl shell -t emu:%s" % (name, name))
    print("  宿主：ssh -i %s -p %d %s@127.0.0.1" % (key, res["ssh_port"], GUEST_USER))
    if res.get("runner") == "native":
        print("  QEMU：原生 %s，%s，-M %s（%s）" % (C.rel(Path(res.get("qemu_binary") or "?")), (res.get("accel") or "?").upper(),
                                              res.get("machine") or QEMU_MACHINE, res.get("qemu_version") or "?"))
        print("  Docker 容器里（例如 SDK 容器）：%s@%s:%d" % (GUEST_USER, DOCKER_HOST_ALIAS, res["ssh_port"]))
    else:
        print("  容器（docker 网络 %s）：%s@%s:%d" % (C.NETWORK, GUEST_USER, res["container"], res["ssh_port"]))
    print("  共享目录：%s → 客体 %s%s" % (res["share"], GUEST_SHARE, "" if res.get("share_mounted") else "（挂载失败）"))
    print("  串口：psl emu console%s（日志 %s）" % (_opt(name), C.rel(Path(res["serial_log"]))))
    print("  停止：psl emu stop%s" % _opt(name))


# ---------------------------------------------------------------- 停止 / 状态 / 重置
def _wait_exit(name: str, seconds: float) -> bool:
    return C.wait_until(lambda: runtime_state(name) != "running", seconds, interval=1.0)


def stop(name: str = DEFAULT_NAME, force: bool = False) -> bool:
    """停止实例并删除容器（实例目录保留）。返回之前是否有容器。
    正常路径：ssh sudo systemctl poweroff → 等 QEMU 退出（≤90 秒）→ 监视器 system_powerdown → docker stop。"""
    name = check_name(name)
    with _instance_lock(name, "stop"):
        return _stop(name, force)


def _stop(name: str, force: bool = False) -> bool:
    cname = container_name(name)
    cstate = runtime_state(name)
    if cstate is None:
        C.info("模拟器 %s 没有在运行" % name)
        return False
    st = load_state(name)
    native = instance_runner(name, st) == "native"
    t0 = time.time()
    if cstate == "running" and force:
        C.warn("--force：直接结束 QEMU（客体没有正常关机，ext4 下次启动时回放日志）")
        if native:
            _native_signal(name, signal.SIGKILL)
        else:
            C.docker("kill", cname, check=False, capture=True)
    elif cstate == "running":
        port = _state_port(st)
        if port:
            C.info("关机：ssh sudo systemctl poweroff")
            try:
                _target(name, port).ssh("sudo systemctl poweroff", check=False, capture=True, timeout=30)
            except C.PslError as e:
                C.warn("ssh poweroff：%s" % e)
        if not _wait_exit(name, POWEROFF_WAIT if port else 1):
            C.warn("QEMU 还在运行：经监视器发 system_powerdown")
            monitor_command(name, "system_powerdown")
            if not _wait_exit(name, POWERDOWN_WAIT):
                if native:
                    C.warn("还在运行：给 QEMU 发 SIGTERM")
                    _native_signal(name, signal.SIGTERM)
                    if not _wait_exit(name, 10):
                        _native_signal(name, signal.SIGKILL)
                else:
                    C.warn("还在运行：docker stop")
                    C.docker("stop", "-t", "10", cname, check=False, capture=True)
    _remove_runtime(name)
    code = ""
    try:
        code = (instance_dir(name) / "qemu.exit").read_text().split()[0]
    except (OSError, IndexError):
        pass
    C.info("模拟器 %s 已停止（用时 %s%s）%s" % (name, _dur(time.time() - t0), "，QEMU 退出码 " + code if code else "",
                                         "" if native else "，容器已删除"))
    if st and instance_dir(name).is_dir():
        st["last_stop"] = _now()
        save_state(name, st)
    return True


def _base_changes(st: dict) -> List[str]:
    """记录的 stageA 产物与现在的比较（内核、initramfs 现算 sha256；rootfs 看 SHA256SUMS），返回变了的项。
    有 rootfs 快照的实例不受 rootfs 变化影响（status 只提示）。"""
    rec = st.get("base") or {}
    if not rec:
        return []
    be = st.get("backend_descriptor") or {"name": st.get("backend") or "?"}
    try:
        art = locate_artefacts(be, need_rootfs=not (st.get("overlay") or {}).get("snapshot"))
        cur = {"kernel": {"sha256": C.sha256_file(Path(art["kernel"]["path"]))},
               "initramfs": {"sha256": C.sha256_file(Path(art["initramfs"]["path"]))}}
    except (C.PslError, OSError):
        return ["missing"]
    out = _boot_changes(rec, cur)
    if (rec.get("rootfs") or {}).get("sha256") and art["rootfs"]["sha256"] \
            and rec["rootfs"]["sha256"] != art["rootfs"]["sha256"]:
        out.insert(0, "rootfs")
    return out


def status(name: str = DEFAULT_NAME, check_ssh: bool = True) -> dict:
    """实例状态（字典，即 psl emu status --json 的内容）。"""
    name = check_name(name)
    d = instance_dir(name)
    st = load_state(name)
    cname = container_name(name)
    cstate = runtime_state(name)
    runner = instance_runner(name, st) if st else None
    port = _state_port(st)
    bd = st.get("backend_descriptor") or {}
    res = {"name": name, "exists": (d / "emu.json").exists(), "container": cname, "container_state": cstate,
           "running": cstate == "running", "backend": st.get("backend"), "backend_local_only": bd.get("local_only"),
           "backend_source": bd.get("source"), "ssh_port": port,
           "container_endpoint": ("%s:%s" % (DOCKER_HOST_ALIAS if runner == "native" else cname, port)) if port else None,
           "runner": runner, "accel": st.get("accel") or ("tcg" if st else None), "machine": st.get("machine"),
           "qemu_binary": st.get("qemu_binary"), "qemu_binary_sha256": st.get("qemu_binary_sha256"),
           "run_dir": st.get("run_dir"), "pid": None,
           "memory": st.get("memory"), "smp": st.get("smp"), "cpu": st.get("cpu"), "image": st.get("image"),
           "image_id": st.get("image_id"), "qemu_version": st.get("qemu_version"),
           "virtfs_model": st.get("virtfs_model"), "legacy_getty": st.get("legacy_getty"),
           "share": st.get("share"), "share_mounted": st.get("share_mounted"), "guest_share": GUEST_SHARE,
           "serial_log": str(serial_log_path(name)), "state_dir": str(d),
           "last_boot_seconds": st.get("last_boot_seconds"), "last_start": st.get("last_start"),
           "last_stop": st.get("last_stop"), "base": st.get("base"), "uptime_seconds": None,
           "ssh_reachable": None, "overlay": None, "last_exit": None}
    if cstate == "running" and runner == "native":
        res["pid"] = _native_pids(name, st)[1] or None
        try:
            stamp = (d / "qemu.started").read_text().split()[0]
            res["uptime_seconds"] = int(time.time() - calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")))
        except (OSError, IndexError, ValueError):
            pass
    elif cstate == "running":
        cp = C.docker("container", "inspect", "--format", "{{.State.StartedAt}}", cname, check=False, capture=True)
        started = _parse_docker_time(cp.stdout or "") if cp.returncode == 0 else None
        if started:
            res["uptime_seconds"] = int(time.time() - started)
    ovp = d / "root.qcow2"
    if ovp.exists():
        s = ovp.stat()
        rec = st.get("overlay") or {}
        q = qcow2_info(ovp)
        res["overlay"] = {"path": str(ovp), "disk_bytes": s.st_blocks * 512, "apparent_bytes": s.st_size,
                          "virtual_bytes": q.get("virtual_size"), "backing": rec.get("backing_host"),
                          "backing_container": q.get("backing"), "snapshot": rec.get("snapshot")}
    try:
        res["last_exit"] = (d / "qemu.exit").read_text().strip() or None
    except OSError:
        pass
    res["base_changed"] = _base_changes(st)
    if check_ssh and res["running"] and port:
        res["ssh_reachable"] = _ssh_banner(port) and _ssh_ok(_target(name, port), timeout=30)
    return res


def _print_status(res: dict) -> None:
    name = res["name"]
    if not res["exists"] and not res["container_state"]:
        print("没有模拟器实例 %s（psl emu start%s 创建）" % (name, _opt(name)))
        return
    native = res.get("runner") == "native"
    state = {"running": "运行中", "exited": "已退出（%s）" % ("还没有收拾：psl emu stop" if native else "容器还在"),
             "created": "已创建（未运行）"}.get(res["container_state"] or "", res["container_state"] or "已停止")
    up = "，已运行 %s" % _dur(res["uptime_seconds"]) if res.get("uptime_seconds") is not None else ""
    where = ("原生 QEMU%s" % ("，进程 %d" % res["pid"] if res.get("pid") else "")) if native else "容器 " + res["container"]
    print("模拟器 %s：%s（%s%s）" % (name, state, where, up))
    if res["running"]:
        ssh = {True: "可达", False: "不可达", None: "未检查"}[res["ssh_reachable"]]
        print("  SSH：%s（127.0.0.1:%s；Docker 容器里 %s）  psl shell -t emu:%s"
              % (ssh, res["ssh_port"], res["container_endpoint"], name))
    elif res.get("last_exit"):
        print("  上次 QEMU 退出：退出码 %s" % res["last_exit"].replace(" ", "，"))
    if res["backend"]:
        print("  后端：%s（%s，%s）" % (res["backend"], "local，只在本地" if res.get("backend_local_only") else "公开",
                                   res.get("backend_source") or "?"))
    else:
        print("  后端：—")
    if res.get("smp") and native:
        print("  QEMU：原生 %s%s，-M %s -cpu %s -accel %s，%s 核 / %s MiB；SSH 端口 %s"
              % (C.rel(Path(res.get("qemu_binary") or "?")), "（%s）" % res["qemu_version"] if res.get("qemu_version") else "",
                 res.get("machine") or QEMU_MACHINE, res.get("cpu") or "?", (res.get("accel") or "?").upper(),
                 res["smp"], res["memory"], res["ssh_port"]))
        print("  套接字：%s（串口、监视器%s）" % (res.get("run_dir") or "?", "" if res["running"] else "；没有运行时不在"))
    elif res.get("smp"):
        print("  QEMU：Docker 容器，-cpu %s，%s 核 / %s MiB，TCG，镜像 %s%s；SSH 端口 %s"
              % (res.get("cpu") or "max", res["smp"], res["memory"], res["image"],
                 "（%s）" % res["qemu_version"] if res.get("qemu_version") else "", res["ssh_port"]))
    else:
        print("  QEMU：还没有启动过")
    ov = res.get("overlay")
    if ov:
        vsize = "，虚拟大小 %s" % _size(ov["virtual_bytes"]) if ov.get("virtual_bytes") else ""
        print("  覆盖层：%s，磁盘占用 %s（文件大小 %s%s）"
              % (C.rel(Path(ov["path"])), _mib(ov["disk_bytes"]), _mib(ov["apparent_bytes"]), vsize))
        if ov.get("backing"):
            kind = "stageA rootfs 的零拷贝快照" if ov.get("snapshot") else "直接用 stageA 的 ext4（没有快照）"
            print("  后备：%s（%s）" % (C.rel(Path(ov["backing"])), kind))
    else:
        print("  覆盖层：还没有（下次 start 时创建）")
    if res.get("share"):
        print("  共享目录：%s → 客体 %s" % (res["share"], GUEST_SHARE))
    print("  串口日志：%s（psl emu console%s 接入）" % (C.rel(Path(res["serial_log"])), _opt(name)))
    if res.get("last_boot_seconds") is not None:
        print("  上次启动到 SSH：%.1f 秒" % res["last_boot_seconds"])
    base = res.get("base") or {}
    if base:
        print("  启动产物（sha256）：%s" % "、".join(
            "%s %s" % (k, (base.get(k) or {}).get("sha256", "?")[:12]) for k in ("kernel", "initramfs", "rootfs")))
    changed = res.get("base_changed") or []
    snap = bool(ov and ov.get("snapshot"))
    if "missing" in changed:
        print("  注意：stageA 的产物现在读不到（正在重建？）")
    if "rootfs" in changed:
        if snap:
            print("  注意：stageA 的 rootfs 在实例创建后变了；实例用自己的快照，不受影响（psl emu reset%s 换到新的）"
                  % _opt(name))
        else:
            print("  警告：stageA 的 rootfs 在实例创建后变了，覆盖层不能再用：psl emu reset%s%s"
                  % (_opt(name), "（运行中的客体可能已经读到不一致的数据）" if res["running"] else ""))
    boot = [k for k in changed if k in ("kernel", "initramfs")]
    if boot:
        print("  注意：stageA 的 %s 在上次启动后变了：下次 start 需要 --allow-boot-update 或 reset" % "、".join(boot))


def _delete_instance_dir(name: str) -> None:
    d = instance_dir(name)
    if not d.exists():
        return
    real = d.resolve()
    if real.parent != STATE_ROOT.resolve() or not NAME_RE.match(real.name) or not real.is_dir():
        C.die("拒绝删除 %s（不是 %s 下的实例目录）" % (real, STATE_ROOT))
    share = real / "share"
    if share.is_dir():
        n = sum(len(files) for _, _, files in os.walk(str(share)))
        if n:
            C.warn("默认共享目录 %s 里的 %d 个文件也会删除" % (C.rel(share), n))
    try:
        shutil.rmtree(str(real))
    except OSError as e:
        C.die("删除实例目录 %s 失败：%s\n  多半是客体以 root 建的文件（Linux 宿主上 9p 的新文件属 root）。可以用\n"
              "  docker run --rm -v %s:/x %s rm -rf /x/%s\n  删掉后再运行一次" % (C.rel(real), e, STATE_ROOT, C.EMU_IMAGE,
                                                                     real.name))
    C.info("已删除实例目录 %s" % C.rel(d))


def reset(name: str = DEFAULT_NAME, force: bool = False) -> None:
    """停止并删除实例目录（覆盖层、日志、默认共享目录），注销目标 emu:<名字>，再删掉没有实例再用的 rootfs 快照和
    ramdisk 缓存。stageA 的文件不受影响。"""
    name = check_name(name)
    with _instance_lock(name, "reset"):
        _stop(name, force=force)
        _delete_instance_dir(name)
        _unregister(name, permanent=True)
    for r in gc_shared():
        C.info("已删除没有实例再用的 %s" % r)


# ---------------------------------------------------------------- 命令
def cmd_start(args) -> int:
    res = start(args.name, backend=args.backend, ssh_port=args.ssh_port, memory=args.memory, smp=args.smp,
                share=args.share, timeout=args.timeout, fresh=args.fresh, allow_boot_update=args.allow_boot_update,
                runner=getattr(args, "runner", None), accel=getattr(args, "accel", None))
    if "boot_seconds" in res:
        _print_started(res)
    else:
        _print_status(res)
    return 0


def cmd_stop(args) -> int:
    stop(args.name, force=args.force)
    return 0


def cmd_status(args) -> int:
    res = status(args.name)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        _print_status(res)
    return 0 if (res["exists"] or res["container_state"]) else 1


def cmd_console(args) -> int:
    name = check_name(args.name)
    if not is_running(name):
        C.die("模拟器 %s 没有在运行" % name)
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if instance_runner(name) == "native":
        if interactive:
            C.info("串口控制台 %s（Ctrl-] 断开；按回车显示提示符；开发镜像的串口自动以 root 登录）" % name)
        return _console_relay(str(native_run_dir(name) / "serial.sock"), interactive)
    if interactive:
        C.info("串口控制台 %s（Ctrl-] 断开；按回车显示提示符；开发镜像的串口自动以 root 登录）" % name)
        argv = ["exec", "-it", container_name(name), "socat", "-,raw,echo=0,escape=0x1d", "UNIX-CONNECT:" + CT_SERIAL_SOCK]
    else:
        argv = ["exec", "-i", container_name(name), "socat", "-", "UNIX-CONNECT:" + CT_SERIAL_SOCK]
    return C.docker(*argv, check=False).returncode


def cmd_reset(args) -> int:
    reset(args.name, force=args.force)
    return 0


def cmd_list(args) -> int:
    names = set()
    if STATE_ROOT.is_dir():
        for p in STATE_ROOT.iterdir():
            if p.is_dir() and NAME_RE.match(p.name) and (p / "emu.json").exists():
                names.add(p.name)
    states = {}
    runners = {n: instance_runner(n) for n in names}
    for n in names:
        if runners[n] == "native":
            states[n] = runtime_state(n) or ""
    # Docker 只在有 docker 实例（或默认用 docker）时才问：没装 Docker 的宿主上 psl emu list 照样能用
    if C.have("docker") and ("docker" in runners.values() or default_runner() == "docker"):
        try:
            cp = C.docker("ps", "-a", "--filter", "label=psl.emu", "--format", '{{.Label "psl.emu"}}\t{{.State}}',
                          check=False, capture=True, timeout=30)
        except C.PslError as e:
            C.warn("查不了 Docker 容器：%s" % e)
            cp = None
        for line in ((cp.stdout if cp is not None else "") or "").splitlines():
            n, _, s = line.partition("\t")
            if n and runners.get(n, "docker") == "docker":
                states[n] = s
                names.add(n)
                runners.setdefault(n, "docker")
    if not names:
        print("（没有模拟器实例；psl emu start 创建 default）")
    else:
        print(C.pad("名字", 16) + C.pad("状态", 10) + C.pad("运行方式", 12) + C.pad("端口", 7) + C.pad("后端", 20)
              + C.pad("覆盖层占用", 12) + "rootfs 后备")
        for n in sorted(names):
            st = load_state(n) if NAME_RE.match(n) else {}
            ov = STATE_ROOT / n / "root.qcow2"
            size = _mib(ov.stat().st_blocks * 512) if ov.exists() else "—"
            state = {"running": "运行中", "exited": "已退出"}.get(states.get(n, ""), states.get(n) or "已停止")
            bd = st.get("backend_descriptor") or {}
            be = (st.get("backend") or "—") + ("（local）" if bd.get("local_only") else "")
            rec = st.get("overlay") or {}
            back = (C.rel(Path(rec["backing_host"])) + ("" if rec.get("snapshot") else "（无快照）")) \
                if rec.get("backing_host") else "—"
            rn = runners.get(n, "docker")
            if rn == "native" and st.get("accel"):
                rn += "/" + st["accel"]
            print(C.pad(n, 16) + C.pad(state, 10) + C.pad(rn, 12) + C.pad(str(_state_port(st) or "—"), 7) + C.pad(be, 20)
                  + C.pad(size, 12) + back)
    print()
    print("新启动的运行方式：%s（%s 或 psl emu start --runner 可改）" % (default_runner(), RUNNER_ENV))
    print("后端（%s 优先于 %s；默认 %s）：" % (C.rel(LOCAL_BACKENDS_DIR), C.rel(BACKENDS_DIR), default_backend()))
    for n, p in sorted(backend_index().items()):
        try:
            be = load_backend(n)
            avail = "可用" if be["available"] else "不可用"
            kind = "local" if be["local_only"] else "公开"
        except C.PslError as e:
            avail, kind = "描述文件有错", str(e).splitlines()[0][:60]
        print("  " + C.pad(n, 16) + C.pad(avail, 8) + C.pad(kind, 8) + C.rel(p))
    return 0


def register(sub) -> None:
    p = sub.add_parser("emu", help="虚拟设备：QEMU arm64 + 测试内核 + PSL initramfs + stageA rootfs（qcow2 覆盖层）")
    sp = p.add_subparsers(dest="emu_cmd", metavar="<子命令>")

    def add_name(q) -> None:
        q.add_argument("--name", default=DEFAULT_NAME, help="实例名（默认 %s）" % DEFAULT_NAME)

    q = sp.add_parser("start", help="启动并等到 SSH 可用（第一次会建 QEMU 镜像、rootfs 快照和覆盖层）；已在运行时只报告状态",
                      description="启动虚拟设备并等到 SSH 可用，登记为目标 emu:<名字>。--backend/--ssh-port/--memory/"
                                  "--smp/--share 会记在实例的 emu.json 里，下次不给时沿用。")
    add_name(q)
    q.add_argument("--backend", help="协处理器后端：%s（默认 %s 或上次的）" % (", ".join(list_backends()) or "无",
                                                                   default_backend()))
    q.add_argument("--ssh-port", type=int, help="宿主 127.0.0.1 上的 SSH 端口（默认 %d 或上次的）" % DEFAULT_SSH_PORT)
    q.add_argument("--memory", type=int, metavar="MiB", help="客体内存（默认 %d）" % DEFAULT_MEMORY)
    q.add_argument("--smp", type=int, help="客体 CPU 数（默认 %d）" % DEFAULT_SMP)
    q.add_argument("--share", metavar="目录", help="9p 共享目录（客体 /mnt/host；默认 out/emu/<名字>/share）")
    q.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="等 SSH 的秒数（默认 %d）" % DEFAULT_TIMEOUT)
    q.add_argument("--fresh", action="store_true", help="先删掉这个实例（覆盖层、日志、默认共享目录）再启动")
    q.add_argument("--allow-boot-update", action="store_true",
                   help="stageA 的内核/initramfs 变了时保留覆盖层继续用（rootfs 有快照，不受 stageA 重建影响）")
    q.add_argument("--runner", choices=RUNNERS,
                   help="QEMU 怎么跑：native（宿主上的原生 QEMU）或 docker（容器里，TCG）；默认 %s 或上次的（%s）"
                        % (default_runner(), RUNNER_ENV))
    q.add_argument("--accel", choices=ACCELS,
                   help="原生运行时的 CPU 加速：hvf（默认）或 tcg；描述里固定了 qemu_accel 的后端总是 TCG（%s）" % ACCEL_ENV)
    q.set_defaults(func=cmd_start)

    q = sp.add_parser("stop", help="关机（ssh poweroff → 监视器 system_powerdown → docker stop / SIGTERM）并收拾容器或进程记录")
    add_name(q)
    q.add_argument("--force", action="store_true", help="不等客体关机，直接结束 QEMU")
    q.set_defaults(func=cmd_stop)

    q = sp.add_parser("status", help="运行状态（容器或原生进程）、SSH 是否可达、运行时间、后端、端口、覆盖层占用")
    add_name(q)
    q.add_argument("--json", action="store_true", help="输出 JSON")
    q.set_defaults(func=cmd_status)

    q = sp.add_parser("console", help="接入串口控制台（Ctrl-] 断开）")
    add_name(q)
    q.set_defaults(func=cmd_console)

    q = sp.add_parser("reset", help="停止并删除实例目录（覆盖层、日志、默认共享目录）和没有实例再用的快照；不碰 stageA 的文件")
    add_name(q)
    q.add_argument("--force", action="store_true", help="不等客体关机")
    q.set_defaults(func=cmd_reset)

    q = sp.add_parser("screenshot", help="把客体显卡的扫描输出存成 PPM（后端要给了显卡，例如 vivian-qemu）")
    add_name(q)
    q.add_argument("-o", "--output", required=True, metavar="文件", help="输出的 PPM 文件")
    q.set_defaults(func=cmd_screenshot)

    q = sp.add_parser("list", help="列出模拟器实例和后端")
    q.set_defaults(func=cmd_list)

    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])
