"""PSL 安装 / 还原（provision/DESIGN.md §4–§7）：计划、前提检查、日志式执行（journal）、回滚、真机闸门。

状态：**只在模拟设备上验证过**（psl simdev + provision/fake-fastboot）。没有真机，没有刷写过任何东西。

只有一条执行路径：永远通过 fastboot 命令行操作设备（Fastboot 类，list argv，不经过 shell）。模拟时命令行是
provision/fake-fastboot（环境变量 PSL_SIMDEV），真机时才是 PATH 里的 fastboot——而真机要先过 gate_real_device()，
其中的代码常量 REAL_DEVICE_STAGE0_DONE 现在是 False：没有任何环境变量或参数能绕过它，闸门关着时连只读的
演练也不会启动真的 fastboot。

发给设备的命令只可能是白名单里的（check_command，在启动子进程之前检查）：
  getvar / devices / fetch（只读）、reboot [bootloader|fastboot]、
  create-logical-partition psl_* <大小>、delete-logical-partition psl_*、flash psl_*|init_boot|vbmeta <文件>。
没有 erase、format、-w、flashing、oem、set_active，也没有别的分区。

标了“仅模拟设备”的函数（sim_*）直接读模拟设备目录做额外核对（逐 extent 比分区表、整机摘要），真机上没有
对应手段；其余代码只依赖 fastboot 的输出。标准库，兼容 Python 3.9。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from psl import avb, lp, simdev
from psl import common as C

try:
    import fcntl
except ImportError:                                   # 非 POSIX：没有宿主侧的互斥锁（见 HostLock）
    fcntl = None

# ---------------------------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------------------------
# 阶段 0（能否解锁、可靠的恢复手段）确认之后由维护者改成 True。为 False 时真机一律拒绝，包括只读的演练。
# 不要加任何能在运行时改它的环境变量或命令行参数。
REAL_DEVICE_STAGE0_DONE = False

UNLOCK_FILE = C.DEVTOOLS / "local" / "provision" / "REAL-DEVICE-UNLOCK"
UNLOCK_LINES = ("stage0-confirmed: yes", "serial: %s", "i-accept-the-risk-of-bricking-this-device")

FB = simdev.FB_WORD                 # 命令行工具的名字，也是 reboot 进 fastbootd 的目标词
MIB = 1024 * 1024
BLOCK = 4096
SCHEMA = 1
GATE_EXIT = 3

PSL_NAME_RE = re.compile(r"^psl_[a-z0-9]{1,16}$")
PHYS_FLASH_RE = re.compile(r"^(init_boot|vbmeta)(_[ab])?$")
GETVAR_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")
SIZE_RE = re.compile(r"^(0x[0-9A-Fa-f]{1,16}|[0-9]{1,20})$")
SERIAL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

READ_COMMANDS = ("getvar", "devices", "fetch")
WRITE_COMMANDS = ("flash", "create-logical-partition", "delete-logical-partition")

# 创建顺序；删除按相反的顺序
PSL_ORDER = ("psl_meta", "psl_home", "psl_var0", "psl_var1", "psl_root0", "psl_root1")
PSL_DATA = ("psl_home", "psl_var0", "psl_var1")          # --keep-data 保留的分区

# journal 的整体状态
J_RUNNING, J_INSTALLED = "running", "installed"
J_ROLLING_BACK, J_ROLLED_BACK, J_ROLLBACK_FAILED = "rolling-back", "rolled-back", "rollback-failed"
J_RESTORING, J_RESTORE_FAILED, J_RESTORED = "restoring", "restore-failed", "restored"
J_RESTORE_PARTIAL = "restore-partial"               # psl restore --init-boot-only：init_boot 已刷回，psl_* 还在
J_UNFINISHED = (J_RUNNING, J_ROLLING_BACK, J_ROLLBACK_FAILED, J_RESTORING, J_RESTORE_FAILED, J_RESTORE_PARTIAL)
J_CLOSED = (J_ROLLED_BACK, J_RESTORED)
J_KNOWN = J_UNFINISHED + J_CLOSED + (J_INSTALLED,)
J_RESTORE_STATES = (J_RESTORING, J_RESTORE_FAILED, J_RESTORE_PARTIAL)
# 每一步的状态
S_PLANNED, S_RUNNING, S_DONE, S_UNDONE, S_FAILED = "planned", "running", "done", "undone", "failed"

# 测试钩子：callable(阶段, 参数)。阶段 = "command"（子进程启动前）/ "after"（子进程返回后）/ "step" / "step-done"。
# 只给单元测试用（模拟“进程在某条命令前后被杀”）；正常运行时是 None。
_test_hook = None


class ProvisionError(C.PslError):
    """安装/还原里可预期的错误（cli 打印消息并以 code 退出）。"""


class CommandFailed(ProvisionError):
    """一条 fastboot 命令失败（非零退出码或超时）。"""

    def __init__(self, args: Sequence[str], result: "Result"):
        tail = (result.stderr or "").strip().splitlines()[-3:]
        super().__init__("%s %s 失败（退出码 %d%s）：%s" % (FB, " ".join(args), result.rc,
                                                       "，超时" if result.timed_out else "", " | ".join(tail)))
        self.args_sent = list(args)
        self.result = result


class _Killed(BaseException):
    """测试里模拟进程被杀：不是 Exception，执行器不会接住它做回滚。"""


def _hook(stage: str, arg) -> None:
    if _test_hook is not None:
        _test_hook(stage, arg)


# ---------------------------------------------------------------------------------------------
# 命令白名单（DESIGN §6.6）
# ---------------------------------------------------------------------------------------------
def check_command(args: Sequence[str]) -> str:
    """检查一条 fastboot 命令（不含可执行文件和 -s 序列号）在不在白名单里。
    返回 "read" / "write" / "reboot"；不在白名单 → ProvisionError（在启动任何子进程之前）。"""
    a = [str(x) for x in args]

    def bad(why: str):
        raise ProvisionError("拒绝发出不在白名单里的 %s 命令（%s）：%s" % (FB, why, " ".join(a) or "（空）"))

    if not a:
        bad("空命令")
    for x in a:
        if x.startswith("-"):
            bad("不允许任何选项")
        if not x or "\0" in x or "\n" in x:
            bad("参数不合法")
    cmd = a[0]
    if cmd == "devices":
        if len(a) != 1:
            bad("devices 不带参数")
        return "read"
    if cmd == "getvar":
        if len(a) != 2 or not GETVAR_RE.match(a[1]):
            bad("getvar 只带一个变量名")
        return "read"
    if cmd == "fetch":
        if len(a) != 3 or not (PHYS_FLASH_RE.match(a[1]) or PSL_NAME_RE.match(a[1])):
            bad("fetch 只读 init_boot、vbmeta、psl_*")
        return "read"
    if cmd == "reboot":
        if len(a) == 1 or (len(a) == 2 and a[1] in ("bootloader", FB)):
            return "reboot"
        bad("reboot 的目标只能是 bootloader 或 %s" % FB)
    if cmd == "create-logical-partition":
        if len(a) != 3 or not PSL_NAME_RE.match(a[1]) or not SIZE_RE.match(a[2]):
            bad("只能创建 psl_* 逻辑分区")
        return "write"
    if cmd == "delete-logical-partition":
        if len(a) != 2 or not PSL_NAME_RE.match(a[1]):
            bad("只能删除 psl_* 逻辑分区")
        return "write"
    if cmd == "flash":
        if len(a) != 3 or not (PHYS_FLASH_RE.match(a[1]) or PSL_NAME_RE.match(a[1])):
            bad("只能写 psl_*、init_boot、vbmeta")
        if not os.path.isabs(a[2]):
            bad("镜像要给绝对路径")
        return "write"
    bad("命令 %s 不在白名单" % cmd)
    return ""                                         # 到不了这里


# ---------------------------------------------------------------------------------------------
# 传输层
# ---------------------------------------------------------------------------------------------
@dataclass
class Result:
    rc: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.timed_out


class Fastboot:
    """运行 fastboot 命令行。binary 是 argv 前缀（模拟：[python, provision/fake-fastboot]；真机：[fastboot]）。
    每条命令先过 check_command；真机实例在常量 REAL_DEVICE_STAGE0_DONE 为 False 时拒绝启动任何进程。"""

    COLON_VALUE_VARS = ("system-fingerprint", "vendor-fingerprint")
    TIMEOUTS = {"getvar": 30, "devices": 30, "reboot": 60, "create-logical-partition": 120,
                "delete-logical-partition": 120, "flash": 3600, "fetch": 3600}

    def __init__(self, binary: Sequence[str], serial: str, env: Optional[Dict[str, str]] = None,
                 real: bool = False, wait_timeout: float = 60.0):
        if not SERIAL_RE.match(str(serial or "")):
            raise ProvisionError("序列号不合法：%r" % (serial,))
        self.binary = [str(b) for b in binary]
        self.serial = str(serial)
        self.env = dict(os.environ if env is None else env)
        self.real = bool(real)
        self.wait_timeout = float(wait_timeout)
        self.sent: List[List[str]] = []                # 实际启动过的命令（不含前缀）
        self._fetch_ok: Dict[str, bool] = {}           # 模式 → 这个模式下 fetch 能不能用（见 fetch()）
        self.hook = None                               # 测试钩子（只这个实例）：callable(阶段, 参数)，同 _test_hook
        self._mode = "?"

    def argv(self, args: Sequence[str]) -> List[str]:
        check_command(args)
        return self.binary + ["-s", self.serial] + [str(a) for a in args]

    def display(self, args: Sequence[str]) -> str:
        return "%s -s %s %s" % (FB, self.serial, " ".join(str(a) for a in args))

    def run(self, args: Sequence[str], timeout: Optional[float] = None) -> Result:
        """发一条命令，返回 Result（失败不抛；不在白名单、闸门关着、找不到可执行文件才抛 ProvisionError）。"""
        argv = self.argv(args)                          # 白名单检查在这里，先于一切
        if self.real and not REAL_DEVICE_STAGE0_DONE:
            raise ProvisionError("真机闸门关着（REAL_DEVICE_STAGE0_DONE = False）：不启动 %s" % FB)
        _hook("command", list(args))
        if self.hook is not None:
            self.hook("command", list(args))
        self.sent.append([str(a) for a in args])
        C.debug("$ " + C.quote(argv))
        try:
            cp = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self.env, timeout=timeout or self.TIMEOUTS.get(args[0], 60))
            res = Result(cp.returncode, cp.stdout.decode("utf-8", "replace"), cp.stderr.decode("utf-8", "replace"))
        except subprocess.TimeoutExpired as e:
            res = Result(124, "", (e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes) else "",
                         timed_out=True)
        except OSError as e:
            raise ProvisionError("启动不了 %s：%s" % (self.binary[0], e.strerror or e))
        _hook("after", list(args))
        if self.hook is not None:
            self.hook("after", list(args))
        return res

    def check(self, args: Sequence[str], timeout: Optional[float] = None) -> Result:
        res = self.run(args, timeout)
        if not res.ok:
            raise CommandFailed(args, res)
        return res

    # ---- 只读
    def getvar(self, name: str) -> Optional[str]:
        """getvar 的值（输出在 stderr，格式 `名: 值`）；失败或读不到 → None。"""
        res = self.run(["getvar", name])
        if not res.ok:
            return None
        prefix = name + ":"
        for line in (res.stderr + "\n" + res.stdout).splitlines():
            if line.startswith(prefix):
                return line[len(prefix):].strip()
        return None

    def getvar_all(self) -> Optional[Dict[str, str]]:
        """getvar all → {变量: 值}；失败 → None。行的格式是 `(bootloader) 名:值`，名字里可以有冒号。"""
        res = self.run(["getvar", "all"])
        if not res.ok:
            return None
        out: Dict[str, str] = {}
        for line in (res.stderr + "\n" + res.stdout).splitlines():
            line = line.strip()
            if not line.startswith("(bootloader)"):
                continue
            body = line[len("(bootloader)"):].strip()
            if ":" not in body:
                continue
            key, val = body.rsplit(":", 1)
            for name in self.COLON_VALUE_VARS:          # 这些变量的值里本身有冒号（构建指纹）
                if body.startswith(name + ":"):
                    key, val = name, body[len(name) + 1:]
            out[key.strip()] = val.strip()
        if "is-userspace" in out:
            self._mode = "fastbootd" if out["is-userspace"] == "yes" else "bootloader"
        return out

    def devices(self) -> Optional[List[Tuple[str, str]]]:
        res = self.run(["devices"])
        if not res.ok:
            return None
        out = []
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                out.append((parts[0], parts[1]))
        return out

    # fetch 失败时，输出里有这些字样才算“设备（或这个客户端）不支持 fetch”。前四条是 AOSP 的 fastboot 客户端和
    # fastbootd 的原文；真机上的实际文字没有确认过（README“真机前还缺什么”）。
    FETCH_UNSUPPORTED = ("does not support fetch", "max-fetch-size", "fetch is not allowed on user build",
                         "fetch is only allowed on", "fetch not supported", "unknown command",
                         "unrecognized command")

    def fetch(self, partition: str, out_path) -> Optional[bool]:
        """fetch 到文件。True = 读到了；None = 这个模式下设备不支持 fetch（设备还在线）。

        “不支持”只在这个模式下**还没有成功过**、而且失败信息明确是“不支持”时才认（FETCH_UNSUPPORTED）。
        其它任何失败——设备掉线、这个模式下 fetch 明明成功过又失败、认不出的错误——都抛 CommandFailed：
        读回校验失败不能悄悄变成“未能核对”。"""
        if self._fetch_ok.get(self._mode) is False:
            return None
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            out_path.unlink()
        except OSError:
            pass
        res = self.run(["fetch", partition, str(out_path)])
        if res.ok and out_path.exists():
            self._fetch_ok[self._mode] = True
            return True
        text = (res.stderr + "\n" + res.stdout).lower()
        if (res.rc != 0 and not res.timed_out and self._fetch_ok.get(self._mode) is None
                and any(w in text for w in self.FETCH_UNSUPPORTED)):
            self._fetch_ok[self._mode] = False
            return None
        raise CommandFailed(["fetch", partition, str(out_path)], res)

    def reboot_to(self, target: Optional[str]) -> None:
        """reboot [bootloader|fastboot]，并等设备进入目标模式。

        真的客户端在 `reboot fastboot` 之后会一直等到设备在 fastbootd 里重新出现（AOSP fastboot.cpp
        reboot_to_userspace_fastboot），耗时 = 设备重启进 recovery 的时间，事先不知道。所以这条命令的子进程
        超时给到 wait_timeout；超时不算失败（设备多半还在重启），接着用 getvar 轮询，再等最多 wait_timeout。"""
        args = ["reboot"] + ([target] if target else [])
        if target == FB:
            res = self.run(args, timeout=self.wait_timeout)
            if not res.ok and not res.timed_out:
                raise CommandFailed(args, res)
            self.wait_userspace(True)
        else:
            self.check(args)
            if target == "bootloader":
                self.wait_userspace(False)

    def wait_userspace(self, want: bool) -> None:
        """reboot bootloader / reboot fastboot 之后：轮询 is-userspace 直到变成想要的值，超时抛错。"""
        target = "yes" if want else "no"
        end = time.time() + self.wait_timeout
        got = None
        while True:
            got = self.getvar("is-userspace")
            if got is None and not want and self.getvar("product") is not None:
                got = "no"                              # 有的 bootloader 不认识 is-userspace：能读 product 就算在 bootloader
            if got == target:
                self._mode = "fastbootd" if want else "bootloader"
                return
            if time.time() >= end:
                break
            time.sleep(0.2 if not self.real else 1.0)
        raise ProvisionError("等设备进入 %s 超时（%.0f 秒；is-userspace = %s）"
                             % ("fastbootd" if want else "bootloader", self.wait_timeout, got))


# ---------------------------------------------------------------------------------------------
# 真机闸门（DESIGN §7）
# ---------------------------------------------------------------------------------------------
def gate_real_device(unlock_file, serial_arg, flag, isatty, typed, stage0_done, execute: bool = True):
    """真机闸门，纯函数：返回 (ok, [拒绝原因])。全部条件同时满足才 ok。

    unlock_file：REAL-DEVICE-UNLOCK 的路径（None = 没有）；serial_arg：--serial 的值；flag：有没有 --real-device；
    isatty：stdin 是不是交互式终端；typed：用户在终端里再输入一次的序列号（None = 还没问）；
    stage0_done：代码常量 REAL_DEVICE_STAGE0_DONE。execute=False（演练）时不要求解锁文件和终端确认，
    但常量、--real-device、--serial 仍然必须满足。"""
    reasons: List[str] = []
    if stage0_done is not True:
        reasons.append("代码常量 provision.REAL_DEVICE_STAGE0_DONE 是 False：阶段 0（能否解锁、恢复手段）还没有确认，"
                       "真机一律拒绝（包括只读的演练）")
    if not flag:
        reasons.append("没有 --real-device")
    serial = str(serial_arg or "")
    if not serial:
        reasons.append("没有 --serial <设备序列号>")
    elif not SERIAL_RE.match(serial):
        reasons.append("--serial 的值不合法")
    if execute:
        text = None
        if unlock_file is not None:
            try:
                text = Path(unlock_file).read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                text = None
        if text is None:
            reasons.append("没有解锁文件 local/provision/REAL-DEVICE-UNLOCK（只能由用户手工创建，psl 不会创建它）")
        else:
            lines = [l.strip() for l in text.splitlines() if l.strip()]
            want = [UNLOCK_LINES[0], UNLOCK_LINES[1] % serial, UNLOCK_LINES[2]]
            if not serial or lines != want:
                reasons.append("解锁文件的内容不对（要正好三行：stage0-confirmed: yes / serial: <与 --serial 相同> / "
                               "i-accept-the-risk-of-bricking-this-device）")
        if not isatty:
            reasons.append("不是交互式终端：真机执行需要人在终端里再输入一次序列号")
        elif typed is None:
            reasons.append("还没有在终端里再输入一次序列号")
        elif not serial or typed.strip() != serial:
            reasons.append("终端里输入的序列号与 --serial 不一致")
    return (not reasons, reasons)


# ---------------------------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------------------------
@dataclass
class Device:
    kind: str                       # "sim" | "real"
    name: str                       # sim:<名字> 或 real:<序列号>
    serial: str
    layout: dict
    state_dir: Path                 # journal.json、backup.json
    work_dir: Path                  # 读回的镜像、生成的镜像（可以随时删）
    fb: Fastboot
    sim: Optional[simdev.SimDevice] = None

    @property
    def is_sim(self) -> bool:
        return self.kind == "sim"

    @property
    def journal_path(self) -> Path:
        return self.state_dir / "journal.json"

    @property
    def backup_path(self) -> Path:
        return self.state_dir / "backup.json"

    @property
    def candidate_path(self) -> Path:
        """演练时写的候选备份清单；执行到 I1 才启用成 backup.json（已有的安装前记录不会被演练覆盖）。"""
        return self.state_dir / "backup.candidate.json"

    @property
    def lock_path(self) -> Path:
        return self.state_dir / "lock"


class HostLock:
    """宿主侧的互斥：同一台设备（同一个状态目录）同时只允许一个执行中的 install / restore / rollback。
    flock(LOCK_EX | LOCK_NB)，拿不到就立刻报错——不排队，因为后来的那个手里的计划已经过时了。
    进程死掉时内核自动放锁，所以“锁被占着”= 真的有一个活着的进程在操作。没有 fcntl 的平台上不加锁。"""

    def __init__(self, dev: "Device", what: str):
        self.dev, self.what, self.fd = dev, what, None

    def __enter__(self):
        if fcntl is None:
            return self
        self.dev.state_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.dev.lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder = ""
            try:
                holder = os.read(fd, 200).decode("utf-8", "replace").strip()
            except OSError:
                pass
            os.close(fd)
            raise ProvisionError("另一个进程正在对这台设备执行 psl install / restore（%s）：等它结束再来。"
                                 "没有执行任何操作" % (holder or "锁 %s 被占着" % self.dev.lock_path))
        try:
            os.ftruncate(fd, 0)
            os.write(fd, ("pid %d，%s，%s 开始" % (os.getpid(), self.what, time.strftime("%H:%M:%S"))).encode())
        except OSError:
            pass
        self.fd = fd
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None
        return False


def open_sim_device(path_or_name, wait_timeout: float = 15.0, env: Optional[Dict[str, str]] = None) -> Device:
    """打开模拟设备：名字（out/simdev/<名字>）或目录。传输层 = 用当前解释器运行 provision/fake-fastboot。"""
    text = str(path_or_name)
    path = Path(text) if (os.sep in text or text.startswith(".")) else simdev.default_dir(text)
    sim = simdev.load(path)
    fb = Fastboot([sys.executable, str(simdev.FAKE_FASTBOOT)], simdev.SERIAL, env=sim.fastboot_env(env),
                  real=False, wait_timeout=wait_timeout)
    return Device("sim", "sim:" + text, simdev.SERIAL, sim.layout(), sim.host_state_dir,
                  sim.host_state_dir / "work", fb, sim)


def _open_real_device(serial: str, wait_timeout: float) -> Device:
    """只在 gate_real_device() 通过之后调用。常量为 False 时这里再拒绝一次。"""
    if not REAL_DEVICE_STAGE0_DONE:
        raise ProvisionError("真机闸门关着（REAL_DEVICE_STAGE0_DONE = False）")
    fb = Fastboot([FB], serial, real=True, wait_timeout=wait_timeout)
    return Device("real", "real:" + serial, serial, simdev.load_layout("swan"),
                  C.DEVTOOLS / "local" / "provision" / serial, C.OUT / "provision" / serial, fb, None)


# ---------------------------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------------------------
def _round_up(n: int, unit: int) -> int:
    return -(-n // unit) * unit


def _parse_int(text) -> Optional[int]:
    try:
        return int(str(text).strip(), 0)
    except (TypeError, ValueError):
        return None


def _fmt_size(n: Optional[int]) -> str:
    if n is None:
        return "?"
    if n % MIB == 0:
        return "%d MiB" % (n // MIB)
    if n % 1024 == 0:
        return "%d KiB" % (n // 1024)
    return "%d 字节" % n


def sha256_prefix(path, length: Optional[int] = None) -> str:
    """文件前 length 字节的 SHA-256（None = 整个文件）。文件比 length 短 → 只算已有的部分。"""
    h = hashlib.sha256()
    left = length
    with open(path, "rb") as f:
        while left is None or left > 0:
            b = f.read(MIB if left is None else min(MIB, left))
            if not b:
                break
            h.update(b)
            if left is not None:
                left -= len(b)
    return h.hexdigest()


def save_json_atomic(path, obj) -> None:
    """原子写：临时文件 + fsync + os.replace（journal 和备份清单都用它）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    data = json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def install_file_if_changed(tmp: Path, dest: Path) -> Path:
    """把刚生成的 tmp 放到 dest：内容和已有的 dest 相同就不动 dest（删掉 tmp），否则原子替换。
    演练会生成一些宿主侧的工作文件（假 init_boot、flags=2 的 vbmeta）；另一个进程可能正拿着同一个文件在执行，
    所以不能原地重写，内容没变时更不能碰它。"""
    tmp, dest = Path(tmp), Path(dest)
    if dest.is_file() and dest.stat().st_size == tmp.stat().st_size and C.sha256_file(dest) == C.sha256_file(tmp):
        tmp.unlink()
    else:
        os.replace(str(tmp), str(dest))
    return dest


def logical_from_vars(v: Dict[str, str]) -> Dict[str, Optional[int]]:
    """getvar all（fastbootd）→ {逻辑分区名: 字节数}。"""
    out: Dict[str, Optional[int]] = {}
    for k, val in v.items():
        if k.startswith("is-logical:") and val == "yes":
            name = k[len("is-logical:"):]
            out[name] = _parse_int(v.get("partition-size:" + name))
    return out


def read_logical(fb: Fastboot) -> Dict[str, Optional[int]]:
    """当前的逻辑分区（要求设备在 fastbootd）。读不到 → ProvisionError。"""
    v = fb.getvar_all()
    if v is None:
        raise ProvisionError("读不到设备变量（设备掉线了，或者不在 %s 模式）" % FB)
    if v.get("is-userspace") != "yes":
        raise ProvisionError("设备不在 fastbootd，读不到逻辑分区")
    return logical_from_vars(v)


def ensure_userspace(fb: Fastboot) -> None:
    """撤销/还原里删逻辑分区之前用：不在 fastbootd 就 reboot fastboot 并等它起来。"""
    got = fb.getvar("is-userspace")
    if got == "yes":
        fb._mode = "fastbootd"
        return
    if got is None and fb.getvar("product") is None:
        raise ProvisionError("读不到设备变量（设备掉线了，或者不在 %s 模式）" % FB)
    fb.reboot_to(FB)


# ---------------------------------------------------------------------------------------------
# ramdisk：lz4 legacy / gzip / cpio newc（核对“PSL init_boot 里的原厂 ramdisk 来自同一个 kit”）
# ---------------------------------------------------------------------------------------------
LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"
_LZ4_LEGACY_BLOCK = 8 << 20


def _lz4_block(src: bytes, out: bytearray) -> None:
    i, n = 0, len(src)
    try:
        while i < n:
            tok = src[i]
            i += 1
            ll = tok >> 4
            if ll == 15:
                while True:
                    b = src[i]
                    i += 1
                    ll += b
                    if b != 255:
                        break
            if i + ll > n:
                raise ProvisionError("lz4 数据被截断")
            out += src[i:i + ll]
            i += ll
            if i >= n:
                break
            off = src[i] | (src[i + 1] << 8)
            i += 2
            ml = tok & 15
            if ml == 15:
                while True:
                    b = src[i]
                    i += 1
                    ml += b
                    if b != 255:
                        break
            ml += 4
            start = len(out) - off
            if off == 0 or start < 0:
                raise ProvisionError("lz4 数据损坏（偏移不合法）")
            if off >= ml:
                out += out[start:start + ml]
            else:
                chunk = bytes(out[start:])
                out += (chunk * (ml // off + 1))[:ml]
    except IndexError:
        raise ProvisionError("lz4 数据被截断")


def lz4_legacy_decompress(data: bytes) -> bytes:
    """lz4 legacy 帧（`lz4 -l`，内核 ramdisk 用的格式）：魔数 + 若干 [u32 压缩长度][块]。可以多帧相接。"""
    if data[:4] != LZ4_LEGACY_MAGIC:
        raise ProvisionError("不是 lz4 legacy 格式")
    out = bytearray()
    pos = 4
    n = len(data)
    while pos + 4 <= n:
        head = data[pos:pos + 4]
        if head == LZ4_LEGACY_MAGIC:
            pos += 4
            continue
        size = int.from_bytes(head, "little")
        if size == 0 or size > _LZ4_LEGACY_BLOCK + (_LZ4_LEGACY_BLOCK // 255) + 16 or pos + 4 + size > n:
            break
        _lz4_block(data[pos + 4:pos + 4 + size], out)
        pos += 4 + size
    return bytes(out)


def ramdisk_entries(data: bytes) -> Dict[str, tuple]:
    """ramdisk（可以是若干段相接：cpio newc、lz4 legacy、gzip）→ {路径: (类型位, 内容, rdev 主, rdev 次)}。
    后面的段覆盖前面的同名条目（和内核解 initramfs 的规则一样）；硬链接取到实际内容。"""
    out: Dict[str, tuple] = {}
    pos, n = 0, len(data)
    guard = 0
    while pos < n:
        if data[pos] == 0:
            pos += 1
            continue
        guard += 1
        if guard > 64:
            raise ProvisionError("ramdisk 段数太多")
        if data[pos:pos + 4] == LZ4_LEGACY_MAGIC:
            _cpio_members(lz4_legacy_decompress(data[pos:]), out, True)
            break
        if data[pos:pos + 2] == b"\x1f\x8b":
            d = zlib.decompressobj(31)
            try:
                plain = d.decompress(data[pos:])
            except zlib.error as e:
                raise ProvisionError("gzip ramdisk 解不开：%s" % e)
            _cpio_members(plain, out, True)
            pos = n - len(d.unused_data)
            continue
        if data[pos:pos + 5] in (b"07070", ):
            pos = _cpio_members(data, out, False, pos)
            continue
        raise ProvisionError("认不出的 ramdisk 格式（偏移 %d）" % pos)
    return out


def _cpio_members(data: bytes, out: Dict[str, tuple], many: bool, pos: int = 0) -> int:
    """从 pos 开始解 cpio newc 条目，直到 TRAILER!!!（many=True 时接着解后面相接的归档）。返回结束位置。"""
    n = len(data)
    links: Dict[tuple, bytes] = {}
    pending: List[Tuple[str, tuple]] = []
    while True:
        while pos < n and data[pos] == 0:
            pos += 1
        if pos >= n:
            break
        if pos + 110 > n or data[pos:pos + 6] not in (b"070701", b"070702"):
            raise ProvisionError("cpio 头不合法（偏移 %d）" % pos)
        try:
            f = [int(data[pos + 6 + 8 * i:pos + 14 + 8 * i], 16) for i in range(13)]
        except ValueError:
            raise ProvisionError("cpio 头不合法（偏移 %d）" % pos)
        ino, mode, nlink, size, dmaj, dmin, rmaj, rmin, nsize = f[0], f[1], f[4], f[6], f[7], f[8], f[9], f[10], f[11]
        name_end = pos + 110 + nsize
        body = _round_up(name_end, 4)
        end = body + size
        if nsize < 1 or end > n:
            raise ProvisionError("cpio 条目被截断（偏移 %d）" % pos)
        name = data[pos + 110:name_end - 1].decode("utf-8", "surrogateescape")
        content = data[body:end]
        pos = _round_up(end, 4)
        if name == "TRAILER!!!":
            _resolve_links(pending, links, out)
            pending, links = [], {}
            if not many:
                return pos
            continue
        while name.startswith("./"):
            name = name[2:]
        name = name.lstrip("/")
        if name in ("", "."):
            continue
        kind = mode & 0o170000
        key = (ino, dmaj, dmin)
        if kind == 0o100000 and nlink > 1:
            if size:
                links[key] = content
            pending.append((name, (kind, key, rmaj, rmin)))
        else:
            out[name] = (kind, content, rmaj, rmin)
    _resolve_links(pending, links, out)
    return pos


def _resolve_links(pending, links, out) -> None:
    for name, (kind, key, rmaj, rmin) in pending:
        out[name] = (kind, links.get(key, b""), rmaj, rmin)


def check_stock_ramdisk_in_psl(stock_rd: bytes, psl_rd: bytes) -> Tuple[bool, str]:
    """PSL init_boot 的 ramdisk 是否包含 kit 里原厂 init_boot 的 ramdisk。

    stageA 的做法（initramfs/in-container/build.sh）：把原厂 ramdisk（lz4 legacy 的 cpio）解开，/init 改名为
    /init.android，合并进 PSL 的文件，重新打成一个 lz4 legacy 的 cpio。所以这里逐条目比：原厂 ramdisk 的每个
    文件 / 符号链接 / 设备节点都要以相同的类型和内容出现在 PSL ramdisk 里（init 可以在 init.android），目录要存在。
    另一种合法的形状是“原厂 ramdisk 原样在前，后面接 PSL 的 cpio”（模拟设备的假镜像就是这样），按字节前缀认。"""
    if not stock_rd:
        return False, "kit 的 init_boot 里没有 ramdisk"
    if len(psl_rd) > len(stock_rd) and psl_rd.startswith(stock_rd):
        return True, "原厂 ramdisk（%d 字节）原样在 PSL ramdisk 的开头" % len(stock_rd)
    if psl_rd == stock_rd:
        return False, "给的 init_boot 就是原厂镜像，里面没有 PSL"
    try:
        stock = ramdisk_entries(stock_rd)
        mine = ramdisk_entries(psl_rd)
    except ProvisionError as e:
        return False, "解不开 ramdisk，无法核对：%s" % e
    if "init" not in stock:
        return False, "kit 的原厂 ramdisk 里没有 init，无法核对"
    missing: List[str] = []
    files = 0
    for name, entry in stock.items():
        if entry[0] == 0o040000:
            if name not in mine or mine[name][0] != 0o040000:
                missing.append(name + "/")
            continue
        files += 1
        cands = [name, "init.android"] if name == "init" else [name]
        if not any(mine.get(c) == entry for c in cands):
            missing.append(name)
    if missing:
        return False, ("PSL ramdisk 与 kit 的原厂 ramdisk 对不上：%d 个条目缺失或内容不同（例如 %s）。"
                       "init_boot.psl.img 多半是用另一个版本的原厂镜像构建的"
                       % (len(missing), ", ".join(sorted(missing)[:4])))
    return True, "原厂 ramdisk 的 %d 个文件条目都在 PSL ramdisk 里，内容相同" % files


# ---------------------------------------------------------------------------------------------
# kit、镜像
# ---------------------------------------------------------------------------------------------
def kit_vbmeta_digest(kit_dir, strict: bool) -> Tuple[Optional[str], str]:
    """从 kit 算 vbmeta digest（ro.boot.vbmeta.digest 的算法：顶层 vbmeta + 按 chain 描述符顺序的各个 chained
    vbmeta，SHA-256）。kit 里没有某个 chained 分区的镜像时：strict（真机）→ (None, 原因)；否则只算已有的。"""
    kit = Path(kit_dir)
    top = (kit / "vbmeta.img").read_bytes()
    vb = avb.parse_vbmeta(top)
    blobs = [top]
    missing = []
    for d in avb.find_chain_descriptors(vb):
        f = kit / (d.partition_name + ".img")
        if f.is_file():
            blobs.append(avb.read_image_vbmeta(f)[1])
        else:
            missing.append(d.partition_name)
    if missing and strict:
        return None, "kit 里缺 chained 分区的镜像（%s），算不出完整的 vbmeta digest" % ", ".join(missing)
    note = ""
    if missing:
        blobs = [top]
        note = "只含顶层 vbmeta（kit 里没有 chained 分区的镜像：%s）" % ", ".join(missing)
    return avb.vbmeta_digest(blobs), note


# 空白 var / home / meta 镜像：三种生成方式，同样的 mkfs.ext4 参数，结果逐字节相同（provision/README.md 第 2 节）。
#   host     宿主的 e2fsprogs（PSL_E2FS_SBIN，默认 Homebrew 的 keg-only 路径；Builder VM 造盘也用它）。版本必须等于
#            阶段 A rootfs 锁定的 e2fsprogs（SDK 根和 Docker 版 SDK 镜像里的 mkfs.ext4 都来自这个包），配置用
#            provision/mke2fs.conf（同一版本的默认配置），不读宿主的 /etc 或 Homebrew 的配置。
#   builder  Builder VM 的 SDK 根（psl builder sdk-run 的一次性 chroot，out 挂载取回）。
#   docker   原来的 psl-sdk 镜像（只在 PSL_PROVISION_MKFS=docker，或 PSL_PROVISION_RUNNER=docker 且没设前者时）。
# auto（默认）：host 能用就用 host，否则 builder；不会自动选 docker。
# 同一版本的 mkfs.ext4 在 macOS 和 Linux 上只有超级块（含备份）的两个字段不同，生成后统一改写（normalize_blank_superblocks）：
# s_flags 的目录哈希符号改成 Linux arm64 的值（看编译器的 char 有没有符号：macOS arm64 有，Linux arm64 没有，目标设备是后者）；
# s_kbytes_written（I/O 层统计的 mkfs 写入量：macOS 上给普通文件写零是真写，计数大；Linux 用 fallocate 清零不计数，但元数据的
# 写入照样计，也不是 0，2026-12-14 实测 16 MiB 的镜像 Linux 145、macOS 5341）一律清零。0 是约定的值，不是 Linux 上 mkfs 的结果。
BLANK_FAKE_TIME = 1700000000
MKFS_BACKENDS = ("auto", "host", "builder", "docker")
MKE2FS_CONF = C.DEVTOOLS / "provision" / "mke2fs.conf"


def blank_uuid(label: str) -> str:
    """空白镜像的 UUID（也是 hash 种子）：由卷标算出，同一个卷标永远相同。"""
    h = hashlib.sha256(("psl-provision-blank:" + label).encode()).hexdigest()
    return "%s-%s-4%s-8%s-%s" % (h[:8], h[8:12], h[13:16], h[17:20], h[20:32])


def blank_mkfs_args(label: str) -> List[str]:
    """三种生成方式共用的 mkfs.ext4 参数（不含程序名和镜像路径）。"""
    u = blank_uuid(label)
    return ["-q", "-F", "-b", "4096", "-L", label, "-U", u,
            "-E", "hash_seed=%s,lazy_itable_init=0,lazy_journal_init=0" % u]


def _check_blank_args(size: int, label: str) -> None:
    if size % BLOCK or size < 4 * MIB:
        raise ProvisionError("空白镜像的大小要是 4096 的倍数且不小于 4 MiB")
    if not re.match(r"^[A-Za-z0-9_-]{1,16}$", label):
        raise ProvisionError("卷标不合法：%r" % label)


def mkfs_backend() -> str:
    """PSL_PROVISION_MKFS（auto|host|builder|docker）；没设时 PSL_PROVISION_RUNNER=docker 表示 docker，否则 auto。"""
    v = (os.environ.get("PSL_PROVISION_MKFS") or "").strip()
    if not v:
        return "docker" if (os.environ.get("PSL_PROVISION_RUNNER") or "").strip() == "docker" else "auto"
    if v not in MKFS_BACKENDS:
        raise ProvisionError("PSL_PROVISION_MKFS 只能是 %s：%r" % ("、".join(MKFS_BACKENDS), v))
    return v


def pinned_e2fsprogs_version() -> Optional[str]:
    """阶段 A rootfs 锁定的 e2fsprogs 上游版本（packages.lock 的 `core e2fsprogs 1.47.4-1 …` → 1.47.4）。"""
    for lock in (C.stagea_paths()["packages_lock"], C.DEVTOOLS.parent / "stages" / "stageA" / "rootfs" / "packages.lock"):
        try:
            text = lock.read_text()
        except OSError:
            continue
        m = re.search(r"^\S+\s+e2fsprogs\s+(\d[\w.]*?)-\d+\s", text, re.M)
        if m:
            return m.group(1)
    return None


def e2fs_sbin() -> Path:
    return Path(os.environ.get("PSL_E2FS_SBIN") or "/opt/homebrew/opt/e2fsprogs/sbin")


def host_mkfs_available() -> Tuple[bool, str]:
    """宿主的 mkfs.ext4 能不能生成和 SDK 根里逐字节相同的镜像：有这个程序、版本等于锁定的版本、有配置文件。"""
    exe = e2fs_sbin() / "mkfs.ext4"
    if not exe.is_file():
        return False, "没有 %s（brew install e2fsprogs，或用 PSL_E2FS_SBIN 指定）" % exe
    want = pinned_e2fsprogs_version()
    if not want:
        return False, "读不到阶段 A 锁定的 e2fsprogs 版本（stageA/rootfs/packages.lock）"
    if not MKE2FS_CONF.is_file():
        return False, "没有 %s" % C.rel(MKE2FS_CONF)
    try:
        cp = C.run([str(exe), "-V"], check=False, capture=True, timeout=30)
    except (C.PslError, OSError, subprocess.SubprocessError) as e:
        return False, "运行 %s -V 失败：%s" % (exe, e)
    m = re.search(r"mke2fs (\d[\w.]*)", (cp.stdout or "") + (cp.stderr or ""))
    got = m.group(1) if m else "?"
    if got != want:
        return False, "%s 是 e2fsprogs %s，阶段 A 锁定的是 %s（版本不同，镜像的字节会不同）" % (exe, got, want)
    return True, "%s（e2fsprogs %s）" % (exe, got)


def builder_mkfs_available() -> Tuple[bool, str]:
    """Builder VM 能不能用（初始化过）。SDK 根不是最新时 sdk_run 会先生成它。"""
    try:
        from psl import builder as BL
        p = BL.Paths()
        info = BL.read_info(p)
    except Exception as e:                             # noqa: BLE001  状态目录读不了也只是“不能用”
        return False, "读不到 Builder VM 的状态：%s" % e
    if not info.get("initialized"):
        return False, "Builder VM 没有初始化（psl builder init）：%s" % p.base
    return True, "Builder VM 的 SDK 根（%s）" % p.base


def docker_mkfs_available() -> Tuple[bool, str]:
    """能不能用 docker 里的 mkfs.ext4 生成空白镜像。"""
    if not C.have("docker"):
        return False, "没有 docker"
    try:
        if not C.image_exists(C.SDK_IMAGE, timeout=30):
            return False, "没有镜像 %s（先 psl sdk build --backend docker）" % C.SDK_IMAGE
        cp = C.docker("run", "--rm", "--platform", C.PLATFORM, C.SDK_IMAGE, "sh", "-c", "command -v mkfs.ext4",
                      check=False, capture=True, timeout=120)
    except C.PslError as e:
        return False, "docker 不可用：%s" % str(e).splitlines()[0]
    if cp.returncode != 0:
        return False, "镜像 %s 里没有 mkfs.ext4" % C.SDK_IMAGE
    return True, "docker 镜像 %s" % C.SDK_IMAGE


_MKFS_PROBES = {"host": host_mkfs_available, "builder": builder_mkfs_available, "docker": docker_mkfs_available}


def choose_mkfs(backend: Optional[str] = None) -> Tuple[Optional[str], str]:
    """选生成方式。返回 (host|builder|docker, 说明)，都不能用时 (None, 原因)。auto 不会选 docker。"""
    backend = backend or mkfs_backend()
    if backend != "auto":
        ok, why = _MKFS_PROBES[backend]()
        return (backend, why) if ok else (None, "%s：%s" % (backend, why))
    reasons = []
    for b in ("host", "builder"):
        ok, why = _MKFS_PROBES[b]()
        if ok:
            return b, why
        reasons.append("%s：%s" % (b, why))
    return None, "；".join(reasons) + "（要用 Docker 设 PSL_PROVISION_MKFS=docker）"


EXT4_MAGIC = 0xEF53
EXT2_FLAGS_SIGNED_HASH, EXT2_FLAGS_UNSIGNED_HASH = 0x1, 0x2
RO_COMPAT_SPARSE_SUPER, RO_COMPAT_METADATA_CSUM = 0x1, 0x400
COMPAT_SPARSE_SUPER2, INCOMPAT_64BIT = 0x200, 0x80


def _crc32c_table() -> List[int]:
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC32C = _crc32c_table()


def crc32c_raw(data: bytes, crc: int = 0xFFFFFFFF) -> int:
    """ext4 用的 crc32c（ext2fs_crc32c_le：初值由调用方给，结果不取反）。"""
    for b in data:
        crc = _CRC32C[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc


def _is_power(n: int, base: int) -> bool:
    while n > 1 and n % base == 0:
        n //= base
    return n == 1


def superblock_offsets(sb: bytes) -> List[int]:
    """主超级块和全部备份在镜像里的字节偏移（sparse_super / sparse_super2 / 都没有）。"""
    u32 = lambda o: int.from_bytes(sb[o:o + 4], "little")       # noqa: E731
    bs = 1024 << u32(0x18)
    first, bpg = u32(0x14), u32(0x20)
    blocks = u32(0x04) | ((u32(0x150) << 32) if u32(0x60) & INCOMPAT_64BIT else 0)
    groups = (blocks - first + bpg - 1) // bpg
    if u32(0x5C) & COMPAT_SPARSE_SUPER2:
        backups = sorted(set(g for g in (u32(0x24C), u32(0x250)) if 0 < g < groups))
    elif u32(0x64) & RO_COMPAT_SPARSE_SUPER:
        backups = [g for g in range(1, groups) if g == 1 or _is_power(g, 3) or _is_power(g, 5) or _is_power(g, 7)]
    else:
        backups = list(range(1, groups))
    return [1024] + [(first + g * bpg) * bs for g in backups]


def normalize_blank_superblocks(path, dry_run: bool = False) -> int:
    """统一 mkfs.ext4 刚生成的镜像的超级块（主 + 备份）：目录哈希按无符号 char（Linux arm64 的值），s_kbytes_written
    清零（约定的值），有 metadata_csum 时重算校验和。已经是这样的不改。返回改过的超级块个数；dry_run 时只读不写，
    返回要改的个数。"""
    with open(path, "rb" if dry_run else "r+b") as f:
        f.seek(1024)
        primary = f.read(1024)
        if len(primary) != 1024 or int.from_bytes(primary[0x38:0x3A], "little") != EXT4_MAGIC:
            raise ProvisionError("%s 不是 ext2/3/4 镜像" % path)
        changed = 0
        for off in superblock_offsets(primary):
            f.seek(off)
            sb = bytearray(f.read(1024))
            if len(sb) != 1024 or int.from_bytes(sb[0x38:0x3A], "little") != EXT4_MAGIC:
                raise ProvisionError("%s：偏移 %d 处没有超级块的备份" % (path, off))
            flags = int.from_bytes(sb[0x160:0x164], "little")
            new = (flags & ~EXT2_FLAGS_SIGNED_HASH) | EXT2_FLAGS_UNSIGNED_HASH
            sb[0x160:0x164] = new.to_bytes(4, "little")
            sb[0x178:0x180] = bytes(8)
            if int.from_bytes(sb[0x64:0x68], "little") & RO_COMPAT_METADATA_CSUM:
                sb[0x3FC:0x400] = crc32c_raw(bytes(sb[:0x3FC])).to_bytes(4, "little")
            f.seek(off)
            if f.read(1024) != bytes(sb):
                if not dry_run:
                    f.seek(off)
                    f.write(sb)
                changed += 1
    return changed


def _blank_script(name: str, size: int, label: str) -> str:
    """builder / docker 在 /w 里生成镜像的 sh 脚本（E2FSPROGS_FAKE_TIME 由调用方放进环境）。"""
    return "set -e; rm -f /w/%s; truncate -s %d /w/%s; mkfs.ext4 %s /w/%s" % (
        name, size, name, " ".join(blank_mkfs_args(label)), name)


def make_blank_ext4(path, size: int, label: str, backend: Optional[str] = None) -> Path:
    """生成 size 字节的空白 ext4 镜像（mkfs.ext4 -b 4096；UUID、hash 种子由卷标算出，时间固定，结果确定）。
    backend：host|builder|docker（None = choose_mkfs() 选的）。三种方式的字节相同。"""
    path = Path(path)
    _check_blank_args(size, label)
    if backend is None:
        backend, why = choose_mkfs()
        if backend is None:
            raise ProvisionError("生成不了空白镜像：" + why)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    if backend == "host":
        if tmp.exists():
            tmp.unlink()
        with open(tmp, "wb") as f:
            f.truncate(size)
        env = dict(os.environ, E2FSPROGS_FAKE_TIME=str(BLANK_FAKE_TIME), MKE2FS_CONFIG=str(MKE2FS_CONF))
        try:
            C.run([str(e2fs_sbin() / "mkfs.ext4")] + blank_mkfs_args(label) + [str(tmp)], env=env, capture=True,
                  timeout=600)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    elif backend == "builder":
        from psl import builder as BL
        stage = path.parent / (".blank-%s.%d" % (label, os.getpid()))
        if stage.exists():
            raise ProvisionError("临时目录已存在：%s" % stage)
        stage.mkdir()
        try:
            cp = BL.sdk_run(["sh", "-c", _blank_script(tmp.name, size, label)], mounts=[(stage, "/w", "out")],
                            env={"E2FSPROGS_FAKE_TIME": str(BLANK_FAKE_TIME)}, name="provision-blank-" + label,
                            workdir="/tmp", caches=False, capture=True)
            if cp.returncode != 0:
                raise ProvisionError("Builder VM 里 mkfs.ext4 失败（退出码 %d）：%s"
                                     % (cp.returncode, ((cp.stderr or "") + (cp.stdout or "")).strip()[-300:]))
            os.replace(stage / tmp.name, tmp)
        finally:
            for f in stage.iterdir() if stage.is_dir() else ():
                f.unlink()
            if stage.is_dir():
                stage.rmdir()
    elif backend == "docker":
        C.docker("run", "--rm", "--platform", C.PLATFORM, "-e", "E2FSPROGS_FAKE_TIME=%d" % BLANK_FAKE_TIME,
                 "-v", "%s:/w" % path.parent, C.SDK_IMAGE, "sh", "-c", _blank_script(tmp.name, size, label),
                 capture=True, timeout=600)
    else:
        raise ProvisionError("未知的生成方式：%r" % backend)
    try:
        normalize_blank_superblocks(tmp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)
    return path


def _image_fs(path) -> Optional[dict]:
    with open(path, "rb") as f:
        return simdev.fs_superblock(f.read(4096))


# ---------------------------------------------------------------------------------------------
# 计划模型
# ---------------------------------------------------------------------------------------------
@dataclass
class Step:
    """一步。commands：要发的 fastboot 命令（不含可执行文件和 -s）。undo：撤销动作（也是 Step），或 None。
    irreversible：不可逆（计划里明确标出）。verify：执行后的校验（说明文字；机器执行的部分由 op 决定）。
    op：执行器看的结构化描述（写进 journal，回滚不用重新计算）。"""
    id: str
    title: str
    commands: List[List[str]] = field(default_factory=list)
    undo: Optional["Step"] = None
    irreversible: bool = False
    verify: str = ""
    op: dict = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "commands": [list(c) for c in self.commands],
                "undo": self.undo.to_dict() if self.undo else None, "irreversible": self.irreversible,
                "verify": self.verify, "op": dict(self.op), "note": self.note}

    @staticmethod
    def from_dict(d: dict) -> "Step":
        return Step(d["id"], d.get("title", ""), [list(c) for c in d.get("commands") or []],
                    Step.from_dict(d["undo"]) if d.get("undo") else None, bool(d.get("irreversible")),
                    d.get("verify", ""), dict(d.get("op") or {}), d.get("note", ""))


@dataclass
class Plan:
    kind: str                                   # "install" | "restore"
    device: dict                                # kind、name、serial、product、mode、slot
    steps: List[Step] = field(default_factory=list)
    preflight: List[dict] = field(default_factory=list)   # {"id", "title", "ok", "message", "deferred"}
    data: dict = field(default_factory=dict)    # 执行和回滚要用的数据（分区大小、布局参数、输入文件、选项）
    notes: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.preflight) and all(r["ok"] for r in self.preflight)

    def to_dict(self) -> dict:
        return {"schema": SCHEMA, "kind": self.kind, "device": dict(self.device), "ok": self.ok,
                "preflight": [dict(r) for r in self.preflight], "steps": [s.to_dict() for s in self.steps],
                "data": self.data, "notes": list(self.notes)}

    @staticmethod
    def from_dict(d: dict) -> "Plan":
        return Plan(d["kind"], dict(d.get("device") or {}), [Step.from_dict(s) for s in d.get("steps") or []],
                    [dict(r) for r in d.get("preflight") or []], dict(d.get("data") or {}),
                    list(d.get("notes") or []))


def _cmdline(serial: str, args: Sequence[str]) -> str:
    return "%s -s %s %s" % (FB, serial, " ".join(str(a) for a in args))


def render_plan(plan: Plan, executing: bool = False, already: str = "") -> str:
    """计划的可读文本：每一项前提检查（PASS/FAIL + 原因）、每一步的命令、撤销命令或“不可逆”。
    already：这次调用在这份计划之前已经对设备做过的事（--reinstall 的还原）；有的话结论里如实写出来。"""
    d = plan.device
    kind = "安装" if plan.kind == "install" else "还原"
    L = ["PSL %s计划（%s）" % (kind, "即将执行" if executing else "演练：只发只读命令，没有改动设备"),
         "设备：%s  序列号 %s  product %s  模式 %s  当前槽 %s" % (
             d.get("name"), d.get("serial"), d.get("product") or "?", d.get("mode") or "?", d.get("slot") or "?"),
         "", "前提检查："]
    for r in plan.preflight:
        tag = "PASS" if r["ok"] else "FAIL"
        if r["ok"] and r.get("deferred"):
            tag = "PASS（推迟）"
        L.append("  [%s] %s %s" % (tag, r["id"], r["title"]))
        for line in str(r["message"]).splitlines():
            L.append("         " + line)
    L += ["", "步骤："]
    if not plan.steps:
        L.append("  （前提检查没有通过到能生成步骤的程度）")
    serial = d.get("serial") or "?"
    for s in plan.steps:
        L.append("  %-4s %s" % (s.id, s.title))
        if s.commands:
            for c in s.commands:
                L.append("         命令：" + _cmdline(serial, c))
        else:
            L.append("         命令：（不发设备命令）")
        if s.irreversible:
            L.append("         撤销：不可逆" + ("（%s）" % s.note if s.note else ""))
        elif s.undo is not None:
            if s.undo.commands:
                for c in s.undo.commands:
                    L.append("         撤销：" + _cmdline(serial, c) + ("    # " + s.undo.title if s.undo.title else ""))
            else:
                L.append("         撤销：" + (s.undo.title or "无需撤销"))
        else:
            L.append("         撤销：不可逆")
        if s.verify:
            L.append("         校验：" + s.verify)
        if s.note and not s.irreversible:
            L.append("         说明：" + s.note)
    if plan.notes:
        L += ["", "注意："] + ["  - " + n for n in plan.notes]
    L.append("")
    if plan.ok:
        L.append("结论：前提检查全部通过。" + ("" if executing else "加 --execute 才会执行（只对模拟设备）。"))
    else:
        bad = [r["id"] for r in plan.preflight if not r["ok"]]
        if already:
            L.append("结论：前提检查没有通过（%s），这份计划没有执行。但在它之前，%s" % ("、".join(bad), already))
        else:
            L.append("结论：前提检查没有通过（%s），拒绝执行；没有发出任何写命令。" % "、".join(bad))
    return "\n".join(L)


# ---------------------------------------------------------------------------------------------
# journal
# ---------------------------------------------------------------------------------------------
def _journal_shape_problem(j) -> Optional[str]:
    """journal 的内容能不能用：返回 None（可以）或一句原因。只认本版本写得出来的形状。"""
    if not isinstance(j, dict):
        return "内容不是一个 JSON 对象"
    if j.get("status") not in J_KNOWN:
        return "状态 %r 不认识" % (j.get("status"),)
    if j.get("kind") not in ("install", "restore"):
        return "kind %r 不认识" % (j.get("kind"),)
    if j.get("kind") == "install" and not isinstance(j.get("plan"), dict):
        return "安装的 journal 里没有计划"
    for key in ("plan", "restore"):
        d = j.get(key)
        if d is None:
            continue
        if not isinstance(d, dict) or not isinstance(d.get("steps"), list) or not isinstance(d.get("data", {}), dict):
            return "%s 段的形状不对" % key
        for st in d["steps"]:
            if not isinstance(st, dict) or not isinstance(st.get("id"), str) or not isinstance(st.get("op"), dict):
                return "%s 段里有形状不对的步骤" % key
            undo = st.get("undo")
            if undo is not None and not (isinstance(undo, dict) and isinstance(undo.get("op"), dict)):
                return "%s 段里步骤 %s 的撤销动作形状不对" % (key, st.get("id"))
    return None


def read_journal(dev: Device) -> Tuple[Optional[dict], Optional[str]]:
    """读 journal.json → (journal, None)、(None, None)（文件不存在）或 (None, 原因)（文件在，但读不了 / 损坏 /
    形状不对）。**“文件在但读不了”不是“没有 journal”**：它不能证明没有进行到一半的安装，调用方要按
    “有未完成的安装”处理（只允许 psl restore）。"""
    path = dev.journal_path
    if not os.path.lexists(str(path)):
        return None, None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as e:
        return None, "读不了（%s）" % (getattr(e, "strerror", None) or e)
    try:
        j = json.loads(text)
    except ValueError:
        return None, "不是合法的 JSON（文件被截断或损坏）"
    problem = _journal_shape_problem(j)
    if problem:
        return None, problem
    return j, None


def load_journal(dev: Device) -> Optional[dict]:
    """可用的 journal，或 None。None 有两种含义（没有文件 / 文件坏了），要区分用 read_journal()。"""
    return read_journal(dev)[0]


def journal_problem(dev: Device) -> Optional[str]:
    return read_journal(dev)[1]


def _journal_stamp(j: Optional[dict]) -> Optional[list]:
    return None if j is None else [j.get("status"), j.get("created"), j.get("updated")]


def save_journal(dev: Device, j: dict) -> None:
    j["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_json_atomic(dev.journal_path, j)


def load_json_backup(dev: Device) -> Optional[dict]:
    b = C.load_json(dev.backup_path)
    return b if isinstance(b, dict) else None


def _same_record(a: Optional[dict], b: Optional[dict]) -> bool:
    """两份备份清单记录的是不是同一个恢复包、同一个槽。"""
    def key(x):
        files = ((x or {}).get("kit") or {}).get("files") or {}
        return ((x or {}).get("serial"), (x or {}).get("slot"),
                tuple(sorted((n, (r or {}).get("sha256")) for n, r in files.items())))
    return bool(a) and bool(b) and key(a) == key(b)


def activate_backup(dev: Device, data: dict) -> str:
    """I1：把演练时写的候选清单启用成 backup.json。规则（审查发现 safety F6 / bugs F4）：

    - 已有一份**确认过**的 backup.json（confirmed = I2 复查时确认过设备上没有 psl_*），而且记录的是同一个恢复包、
      同一个槽 → 保留它，不覆盖：它才是“安装前”的记录（例如 restore --keep-data 之后再装）。
    - 已有确认过的、但恢复包或槽不同 → 旧的改名保存成 backup.prev-<时间>.json，再启用新的。什么都不删。
    - 没有，或者已有的从没确认过 → 启用候选清单（confirmed 先是 False，I2 复查通过后才改成 True）。
    最后在清单里记下这次安装动了哪个槽、有没有改 vbmeta（last_install），journal 丢了还原时也能知道。"""
    cand_path = data.get("backup_candidate")
    cand = C.load_json(Path(cand_path)) if cand_path else None
    cur = load_json_backup(dev)
    if cur is not None and cur.get("confirmed") and (cand is None or _same_record(cur, cand)):
        msg = "保留已有的备份清单（安装前的记录，%s 写的），不覆盖" % cur.get("created")
    elif isinstance(cand, dict):
        if cur is not None and cur.get("confirmed"):
            old = dev.backup_path.with_name("backup.prev-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
            save_json_atomic(old, cur)
            msg = "已有的备份清单是另一个恢复包 / 槽的：另存为 %s，启用新的" % old.name
        else:
            msg = "启用备份清单 %s" % dev.backup_path
        cur = dict(cand, confirmed=False)
    elif cur is not None:
        msg = "沿用已有的备份清单（这次的计划没有候选清单）"
    else:
        raise ProvisionError("没有备份清单，也没有候选清单：不执行（重新生成计划）")
    cur["last_install"] = {"slot": data.get("slot"), "vbmeta": data.get("vbmeta") or "keep",
                           "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_json_atomic(dev.backup_path, cur)
    if C.load_json(dev.backup_path) != json.loads(json.dumps(cur)):
        raise ProvisionError("备份清单 %s 写入后读回的内容不一致" % dev.backup_path)
    return msg


def journal_unfinished(j: Optional[dict]) -> bool:
    return bool(j) and j.get("status") in J_UNFINISHED


def _journal_event(j: dict, text: str) -> None:
    j.setdefault("history", []).append("%s %s" % (time.strftime("%H:%M:%S"), text))
    del j["history"][:-200]


# ---------------------------------------------------------------------------------------------
# 前提检查
# ---------------------------------------------------------------------------------------------
class Ctx:
    """一次 install / restore 的上下文：设备、选项、读到的变量、输入文件、检查结果。"""

    def __init__(self, dev: Device, opts: dict, kind: str):
        self.dev, self.fb, self.opts, self.kind = dev, dev.fb, dict(opts), kind
        self.vars: Optional[Dict[str, str]] = None
        self.devices: Optional[List[Tuple[str, str]]] = None
        self.slot: Optional[str] = None
        self.mode: Optional[str] = None
        self.journal: Optional[dict] = None
        self.journal_problem: Optional[str] = None      # journal.json 在，但读不了 / 损坏（≠ 没有 journal）
        self.backup: Optional[dict] = None
        self.backup_candidate: Optional[str] = None     # 这次演练写的候选备份清单的路径
        self.target_slot: Optional[str] = None          # 还原：要刷回 init_boot 的槽（安装时记录的槽）
        self.slot_source = ""                           # 还原：target_slot 是从哪里知道的
        self.kit_fingerprint: Optional[str] = None      # kit/fingerprint.txt 的内容
        self.kit: Optional[Path] = None
        self.kit_hashes: Dict[str, dict] = {}
        self.kit_ok = False
        self.kit_digest: Optional[str] = None
        self.fetched: Dict[str, dict] = {}              # 分区 → {"sha256", "length", "matches_kit"}
        self.fetch_supported: Optional[bool] = None
        self.evidence: Optional[str] = None             # "fetch" | "vbmeta-digest" | "backup" | "unverified"
        self.images: Dict[str, dict] = {}               # psl 分区名 → {"path", "size", "sha256"}
        self.init_boot: Optional[dict] = None           # {"path", "size", "sha256"}
        self.partitions: List[List] = []                # [[名字, 字节数], …]（创建顺序）
        self.deferred: set = set()
        self.notes: List[str] = []
        self.reinstall = bool(self.opts.get("reinstall"))
        self.failed: List[str] = []                     # 到目前为止没通过的检查编号

    # ---- 便捷
    def var(self, name: str) -> Optional[str]:
        return (self.vars or {}).get(name)

    def part_size(self, name: str) -> Optional[int]:
        return _parse_int(self.var("partition-size:" + name))

    @property
    def logical(self) -> Optional[Dict[str, Optional[int]]]:
        if self.vars is None or self.mode != "fastbootd":
            return None
        return logical_from_vars(self.vars)

    def need_vars(self) -> Dict[str, str]:
        if self.vars is None:
            raise ProvisionError("读不到设备变量：设备不在线，或者不在 bootloader / fastbootd 模式"
                                 "（模拟设备：psl simdev reconnect --mode bootloader）")
        return self.vars


def gather(ctx: Ctx) -> None:
    """只读地收集设备状态：devices、getvar all。"""
    ctx.devices = ctx.fb.devices()
    ctx.vars = ctx.fb.getvar_all()
    if ctx.vars is not None:
        us = ctx.vars.get("is-userspace")
        ctx.mode = "fastbootd" if us == "yes" else "bootloader"
        slot = ctx.vars.get("current-slot", "").lstrip("_")
        ctx.slot = slot if slot in ("a", "b") else None
    ctx.journal, ctx.journal_problem = read_journal(ctx.dev)
    ctx.backup = C.load_json(ctx.dev.backup_path)
    if not isinstance(ctx.backup, dict):
        ctx.backup = None
    kit = ctx.opts.get("kit")
    if kit:
        ctx.kit = Path(kit).resolve()
    elif ctx.dev.is_sim:
        ctx.kit = ctx.dev.sim.kit_dir.resolve()


def chk_identity(ctx: Ctx) -> Tuple[bool, str]:
    v = ctx.need_vars()
    want = ctx.dev.layout.get("product")
    problems = []
    if v.get("product") != want:
        problems.append("product 是 %r，布局档案 %s 要求 %r" % (v.get("product"), ctx.dev.layout.get("name"), want))
    if v.get("serialno") != ctx.dev.serial:
        problems.append("serialno 是 %r，不是指定的 %r" % (v.get("serialno"), ctx.dev.serial))
    devs = ctx.devices
    if devs is None:
        problems.append("devices 命令失败")
    elif len(devs) != 1:
        problems.append("要求正好连着一台设备，现在是 %d 台：%s" % (len(devs), ", ".join(s for s, _ in devs) or "无"))
    elif devs[0][0] != ctx.dev.serial:
        problems.append("连着的设备是 %s，不是 %s" % (devs[0][0], ctx.dev.serial))
    if problems:
        return False, "；".join(problems)
    return True, "product=%s，serialno=%s，只有这一台设备" % (want, ctx.dev.serial)


def chk_unlocked(ctx: Ctx) -> Tuple[bool, str]:
    v = ctx.need_vars()
    if v.get("unlocked") == "yes":
        return True, "unlocked: yes"
    return False, ("bootloader 是锁定的（unlocked: %s）。锁定状态下换 init_boot 会让设备拒绝启动，也刷不进去。"
                   "本工具不提供解锁，也不会尝试。" % (v.get("unlocked") or "读不到"))


def chk_mode_slot(ctx: Ctx) -> Tuple[bool, str]:
    v = ctx.need_vars()
    if ctx.slot is None:
        return False, "读不到 current-slot（%r）" % v.get("current-slot")
    problems = []
    if v.get("slot-successful:" + ctx.slot) != "yes":
        problems.append("slot-successful:%s 是 %s" % (ctx.slot, v.get("slot-successful:" + ctx.slot) or "读不到"))
    if v.get("slot-unbootable:" + ctx.slot) != "no":
        problems.append("slot-unbootable:%s 是 %s" % (ctx.slot, v.get("slot-unbootable:" + ctx.slot) or "读不到"))
    if problems:
        return False, "当前槽 %s 的状态不对：%s" % (ctx.slot, "；".join(problems))
    return True, "模式 %s，当前槽 %s（successful: yes，unbootable: no）" % (ctx.mode, ctx.slot)


def chk_mode_slot_restore(ctx: Ctx) -> Tuple[bool, str]:
    """还原用的第 3 项：只要求在 fastboot 模式、current-slot 读得到。槽被标成 unsuccessful / unbootable 不拦
    ——PSL 启动失败把 A/B 的重试次数耗尽正是需要还原的时候（审查发现 bugs F5）；只在计划里提醒。"""
    v = ctx.need_vars()
    if ctx.slot is None:
        return False, "读不到 current-slot（%r）" % v.get("current-slot")
    warn = []
    if v.get("slot-successful:" + ctx.slot) != "yes":
        warn.append("slot-successful:%s 是 %s" % (ctx.slot, v.get("slot-successful:" + ctx.slot) or "读不到"))
    if v.get("slot-unbootable:" + ctx.slot) != "no":
        warn.append("slot-unbootable:%s 是 %s" % (ctx.slot, v.get("slot-unbootable:" + ctx.slot) or "读不到"))
    msg = "模式 %s，当前槽 %s" % (ctx.mode, ctx.slot)
    if warn:
        note = ("当前槽 %s 的状态不正常（%s）。还原照做（刷回原厂 init_boot 正是为了让它能启动）；本工具不改槽标志，"
                "刷回之后 bootloader 仍不启动这个槽的话，需要用别的办法恢复" % (ctx.slot, "；".join(warn)))
        ctx.notes.append(note)
        msg += "。警告：" + note
    return True, msg


def chk_snapshot(ctx: Ctx) -> Tuple[bool, str]:
    s = ctx.need_vars().get("snapshot-update-status")
    if s == "none":
        return True, "snapshot-update-status: none"
    if ctx.kind == "restore":
        # fastbootd 的 create / delete / resize 不查快照状态；它读当前槽的表、改完写回两个槽。更新进行到一半时
        # 当前槽的表可能是 OTA 的目标表（分区改了名、带 COW 分区），这样一写就把另一个槽（回退用的）的表盖掉了。
        if ctx.opts.get("init_boot_only"):
            return True, ("snapshot-update-status 是 %s：Virtual A/B 更新没有合并完。按 --init-boot-only 只刷回 "
                          "init_boot，不进 fastbootd、不删任何分区" % (s or "读不到"))
        return False, ("snapshot-update-status 是 %s：Virtual A/B 更新还在进行（或读不到）。这时删除逻辑分区会把"
                       "当前槽的分区表写到另一个槽上，可能毁掉回退用的那份表，所以拒绝。先让 Android 把更新合并完；"
                       "只想先让设备回到 Android：psl restore --init-boot-only（只刷回 init_boot，不删分区）"
                       % (s or "读不到"))
    return False, ("snapshot-update-status 是 %s：Virtual A/B 更新还在进行（或读不到）。先让 Android 把更新合并完"
                   % (s or "读不到"))


def chk_battery(ctx: Ctx) -> Tuple[bool, str]:
    s = ctx.need_vars().get("battery-soc-ok")
    if s == "yes":
        return True, "battery-soc-ok: yes"
    if ctx.opts.get("skip_battery_check"):
        if ctx.dev.is_sim:
            return True, "battery-soc-ok 是 %s；按 --skip-battery-check 跳过（只对模拟设备有效）" % (s or "读不到")
        return False, "--skip-battery-check 只对模拟设备有效"
    return False, "battery-soc-ok 是 %s：电量不足或读不到，拒绝" % (s or "读不到")


def chk_kit(ctx: Ctx) -> Tuple[bool, str]:
    """原厂恢复包齐全且自洽。通过后 ctx.kit_ok = True，ctx.kit_hashes 有每个文件的 sha256 / 大小。"""
    if ctx.kit is None:
        return False, "没有给原厂恢复包：--kit <目录>（里面要有 init_boot.img 和 vbmeta.img）"
    kit = ctx.kit
    ib, vbm = kit / "init_boot.img", kit / "vbmeta.img"
    for f in (ib, vbm):
        if not f.is_file():
            return False, "恢复包 %s 里没有 %s" % (kit, f.name)
    hdr = avb.parse_boot_header(ib)
    if hdr.version != 4:
        return False, "kit 的 init_boot.img 是 boot 头 v%d，要求 v4" % hdr.version
    if hdr.ramdisk_size == 0:
        return False, "kit 的 init_boot.img 里没有 ramdisk"
    data = vbm.read_bytes()
    vb = avb.parse_vbmeta(data)
    desc = avb.find_hash_descriptor(vb, "init_boot")
    if desc is None:
        return False, "kit 的 vbmeta.img 里没有 init_boot 的 hash 描述符"
    if not avb.verify_hash_descriptor(desc, ib):
        return False, "kit 不自洽：init_boot.img 与 vbmeta.img 里的 hash 描述符不符（两个文件来自不同的版本？）"
    hashes = {}
    for f in sorted(kit.iterdir()):
        if f.is_file() and f.suffix == ".img":
            hashes[f.name] = {"sha256": C.sha256_file(f), "size": f.stat().st_size}
    sums = kit / "SHA256SUMS"
    if sums.is_file():
        for name, h in hashes.items():
            rec = C.recorded_sha256(sums, name)
            if rec and rec != h["sha256"]:
                return False, "kit 的 %s 与 SHA256SUMS 里记录的不符" % name
    if ctx.vars is not None and ctx.slot:
        for slot in ("a", "b"):                         # 还原可能要刷另一个槽（安装时的槽）：两个槽都查
            for base, f in (("init_boot", ib), ("vbmeta", vbm)):
                psize = ctx.part_size("%s_%s" % (base, slot))
                if psize is None:
                    if slot != ctx.slot:
                        continue
                    return False, "读不到设备上 %s_%s 的大小" % (base, slot)
                if f.stat().st_size > psize:
                    return False, "kit 的 %s（%d 字节）比设备分区 %s_%s（%d 字节）大" % (
                        f.name, f.stat().st_size, base, slot, psize)
    fp = kit / "fingerprint.txt"
    if fp.is_file():
        text = fp.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        if len(text) != 1 or not re.match(r"^[\x21-\x7e]{1,256}$", text[0]):
            return False, "kit 的 fingerprint.txt 要正好一行构建指纹（可打印 ASCII，不含空格）"
        ctx.kit_fingerprint = text[0]
    ctx.kit_hashes = hashes
    ctx.kit_digest, note = kit_vbmeta_digest(kit, strict=not ctx.dev.is_sim)
    ctx.kit_ok = True
    return True, "%s：init_boot.img 是 boot 头 v4，与 vbmeta.img 的 hash 描述符相符（vbmeta 算法 %s）%s" % (
        kit, vb.algorithm, "；" + note if note else "")


def _fetch_slot_images(ctx: Ctx, bases: Sequence[str], slot: Optional[str] = None) -> Optional[bool]:
    """fetch 指定槽（默认当前槽）的 init_boot / vbmeta，和 kit 的同名文件比 SHA-256（只比 kit 文件长度那么多字节）。
    返回 True（都读到了）/ None（设备不支持 fetch）。结果在 ctx.fetched。"""
    for base in bases:
        part = "%s_%s" % (base, slot or ctx.slot)
        if part in ctx.fetched:
            continue
        out = ctx.dev.work_dir / ("fetch-%s.%d.bin" % (part, os.getpid()))
        got = ctx.fb.fetch(part, out)
        if got is None:
            ctx.fetch_supported = False
            return None
        length = ctx.kit_hashes[base + ".img"]["size"]
        sha = sha256_prefix(out, length)
        ctx.fetched[part] = {"sha256": sha, "length": length, "device_size": out.stat().st_size,
                             "matches_kit": sha == ctx.kit_hashes[base + ".img"]["sha256"]}
        try:
            out.unlink()
        except OSError:
            pass
    ctx.fetch_supported = True
    return True


def _digest_evidence(ctx: Ctx) -> Tuple[Optional[bool], str]:
    """证据 (b)：--vbmeta-digest 与 kit 算出的摘要一致。返回 (True/False/None=没给, 说明)。"""
    given = ctx.opts.get("vbmeta_digest")
    if not given:
        return None, ""
    given = str(given).strip().lower()
    if not HEX64_RE.match(given):
        return False, "--vbmeta-digest 不是 64 位十六进制的 SHA-256"
    if ctx.kit_digest is None:
        return False, "从 kit 算不出 vbmeta digest（kit 里缺 chained 分区的镜像）"
    if given != ctx.kit_digest:
        return False, "--vbmeta-digest（%s…）与从 kit 算出的（%s…）不一致：这个恢复包不是这台设备的版本" % (
            given[:12], ctx.kit_digest[:12])
    return True, "--vbmeta-digest 与从 kit 算出的 vbmeta 摘要一致（%s…）" % given[:12]


def chk_evidence(ctx: Ctx) -> Tuple[bool, str]:
    """恢复包与这台设备对得上：(a) fetch 读回当前槽的 init_boot、vbmeta 与 kit 相同；(b) --vbmeta-digest。"""
    if not ctx.kit_ok:
        return False, "恢复包没有通过第 6 项，无法核对"
    ctx.need_vars()
    if ctx.slot is None:
        return False, "读不到 current-slot，无法核对"
    if ctx.reinstall and ctx.backup:
        ok, msg = _kit_matches_backup(ctx)
        if ok:
            ctx.evidence = "backup"
        return ok, "（--reinstall）" + msg
    got = _fetch_slot_images(ctx, ("init_boot", "vbmeta"))
    if got:
        bad = [p for p, r in sorted(ctx.fetched.items()) if not r["matches_kit"]]
        if bad:
            return False, ("证据 (a)：设备上读回的 %s 与恢复包不同。恢复包不是这台设备现在的版本，或者设备已经被改过"
                           "（已装 PSL？先 psl restore）" % "、".join(bad))
        ctx.evidence = "fetch"
        return True, "证据 (a)：fetch 读回的 %s 与恢复包的 SHA-256 相同" % "、".join(sorted(ctx.fetched))
    ok, msg = _digest_evidence(ctx)
    if ok is None:
        return False, ("设备不支持 fetch，读不回分区；又没有给 --vbmeta-digest（设备在锁定且正常启动时 Android 属性 "
                       "ro.boot.vbmeta.digest 的值）。没有证据说明这个恢复包能把设备还原，拒绝")
    if ok:
        ctx.evidence = "vbmeta-digest"
        return True, ("证据 (b)：设备不支持 fetch；" + msg + "。注意：这个值是你提供的，工具没有办法向设备核实它"
                      "（只和恢复包对得上）；它必须是这台设备**现在这个版本**在锁定且正常启动时报告的值")
    return False, "证据 (b)：" + msg


def _kit_matches_backup(ctx: Ctx) -> Tuple[bool, str]:
    files = ((ctx.backup or {}).get("kit") or {}).get("files") or {}
    for name in ("init_boot.img", "vbmeta.img"):
        rec = (files.get(name) or {}).get("sha256")
        cur = (ctx.kit_hashes.get(name) or {}).get("sha256")
        if not rec:
            return False, "backup.json 里没有 %s 的记录" % name
        if rec != cur:
            return False, ("恢复包的 %s 与安装前 backup.json 记录的哈希不同：拿错了版本的原厂镜像" % name)
    return True, "恢复包与 backup.json（安装前写的备份清单）记录的哈希一致"


# ---- 仅模拟设备：直接读设备目录的额外核对（真机上没有对应手段）
def sim_snapshot(dev: Device) -> dict:
    """仅模拟设备：整机摘要、当前槽的完整分区表（含 extent）、各元数据槽的 SHA-256。
    设备上已经有 psl_* 分区时（例如 --keep-data 之后）不记整机摘要：那不是“原厂状态”的摘要。"""
    sim = dev.sim
    table = json.loads(json.dumps(sim.snapshot_table(sort=True)))
    has_psl = any(str(row[0]).startswith("psl_") for row in table)
    return {"note": "仅模拟设备：直接读设备目录得到，真机上没有对应手段",
            "digest": None if has_psl else sim.digest(),
            "parts": None if has_psl else sim.part_digests(),
            "table": table,
            "metadata_slot_sha256": lp.metadata_slot_digests(str(sim.super_path))}


def sim_android_table(dev: Device) -> list:
    return [row for row in json.loads(json.dumps(dev.sim.snapshot_table(sort=True)))
            if not str(row[0]).startswith("psl_")]


def sim_verify_android(dev: Device, backup: Optional[dict]) -> Tuple[Optional[bool], str]:
    """仅模拟设备：Android 逻辑分区逐 extent 与备份时相同，各分区开头的标记都还在。
    备份里没有分区表快照 → (None, 说明)：没有核对。"""
    want = ((backup or {}).get("sim") or {}).get("table")
    if want is None:
        return None, "（仅模拟）备份清单里没有分区表快照：没有做逐 extent 比对"
    want = [row for row in want if not str(row[0]).startswith("psl_")]
    if sim_android_table(dev) != want:
        return False, "（仅模拟）Android 逻辑分区的表（名字/属性/组/大小/extent）与安装前不同"
    touched = sorted(n for n, ok in dev.sim.untouched().items() if not ok)
    if touched:
        return False, "（仅模拟）这些分区开头的标记不见了：%s" % ", ".join(touched)
    return True, "（仅模拟）Android 逻辑分区逐 extent 相同，各分区的内容标记都在"


def sim_verify_pristine(dev: Device, backup: Optional[dict]) -> Tuple[Optional[bool], str]:
    """仅模拟设备：整机摘要与备份时相同。备份里没有摘要 → (None, 说明)：没有核对（调用方决定这算不算失败）。

    io-min 非 0 的模拟设备上 fastbootd 每次改表都会把块设备的 alignment 字段换掉（真机也是），super 的元数据
    回不到逐字节相同；这时改比：super 以外的每个分区文件相同，而且当前槽的分区表（逐 extent）与安装前相同。"""
    simrec = (backup or {}).get("sim") or {}
    want = simrec.get("digest")
    if not want:
        return None, "（仅模拟）备份清单里没有安装前的整机摘要：没有核对"
    sim = simdev.load(dev.sim.path)
    got = sim.digest()
    if got == want:
        return True, "（仅模拟）整机摘要与安装前相同（%s…）" % got[:12]
    io_min = int(sim.state.get("io-min") or 0)
    if io_min and simrec.get("parts") and simrec.get("table") is not None:
        parts = sim.part_digests()
        diff = sorted(n for n in set(parts) | set(simrec["parts"]) if parts.get(n) != simrec["parts"].get(n))
        table = json.loads(json.dumps(sim.snapshot_table(sort=True)))
        if diff == [sim.super_name] and table == simrec["table"]:
            return True, ("（仅模拟）io-min=%d：super 元数据里的 alignment 字段被改过，整机摘要必然不同；"
                          "super 以外的分区文件逐个相同，分区表（逐 extent）与安装前相同" % io_min)
    return False, "（仅模拟）整机摘要与安装前不同（现在 %s…，安装前 %s…）" % (got[:12], want[:12])


def build_backup(ctx: Ctx) -> dict:
    v = ctx.vars or {}
    b = {
        "schema": SCHEMA, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "serial": ctx.dev.serial, "product": v.get("product"), "slot": ctx.slot, "mode": ctx.mode,
        "kit": {"dir": str(ctx.kit), "files": ctx.kit_hashes, "vbmeta_digest": ctx.kit_digest,
                "fingerprint": ctx.kit_fingerprint},
        "evidence": ctx.evidence, "confirmed": False,   # I2 复查确认设备上没有 psl_* 之后才是 True
        "fingerprint": v.get("system-fingerprint"),     # fastbootd 里才读得到；bootloader 里是 null，I2 之后补上
        "device": {"fetch": bool(ctx.fetch_supported), "partitions": ctx.fetched},
        "logical": ctx.logical,                         # fastbootd 里才读得到；bootloader 里是 null，I2 之后补上
        "getvar_all": v,
    }
    if ctx.dev.is_sim:
        b["sim"] = sim_snapshot(ctx.dev)
    return b


def chk_backup(ctx: Ctx) -> Tuple[bool, str]:
    """备份清单。演练**从不改动已有的 backup.json**（那是安装前的记录）：这里把这次读到的状态写成候选清单
    backup.candidate.json 并读回校验，执行到 I1 才由 activate_backup() 决定启用还是保留已有的。
    设备不是“安装前”的状态（有没关闭的 journal）时不写候选清单，只核对已有的。"""
    if not ctx.kit_ok or ctx.evidence is None:
        return False, "第 6、7 项没有通过：没有可记录的恢复手段，不写备份清单"
    if ctx.journal_problem:
        return False, ("journal.json 存在但用不了（%s）：判断不了设备是不是安装前的状态，不写备份清单，也不动已有的"
                       % ctx.journal_problem)
    path = ctx.dev.backup_path
    j = ctx.journal
    pristine = (j is None or j.get("status") in J_CLOSED) and ctx.evidence in ("fetch", "vbmeta-digest")
    if not pristine:
        if ctx.backup is None:
            return False, "设备不是安装前的状态（journal：%s），而且没有已有的 backup.json" % (j or {}).get("status")
        ok, msg = _kit_matches_backup(ctx)
        return ok, "保留已有的 %s（不覆盖）：%s" % (path, msg)
    b = build_backup(ctx)
    cand = ctx.dev.candidate_path
    save_json_atomic(cand, b)
    back = C.load_json(cand)
    if back != json.loads(json.dumps(b)):
        return False, "候选备份清单 %s 写入后读回的内容不一致" % cand
    for name, rec in (back.get("kit") or {}).get("files", {}).items():
        if C.sha256_file(ctx.kit / name) != rec.get("sha256"):
            return False, "写备份清单期间 kit 的 %s 变了" % name
    ctx.backup_candidate = str(cand)
    what = "kit 的 %d 个文件、设备上读回的 %d 个分区、getvar all%s" % (
        len(ctx.kit_hashes), len(ctx.fetched), "、模拟设备的整机摘要和分区表" if ctx.dev.is_sim else "")
    cur = ctx.backup
    if cur is not None and cur.get("confirmed") and _same_record(cur, back):
        return True, ("已有的备份清单 %s（安装前的记录，%s 写的）与这个恢复包、这个槽一致：保留它，不覆盖。"
                      "这次读到的状态另存为候选清单 %s（%s），只作对照" % (path, cur.get("created"), cand.name, what))
    extra = ""
    if cur is not None and cur.get("confirmed"):
        extra = "；已有的 %s 记录的是另一个恢复包 / 槽，执行时会另存为 backup.prev-<时间>.json，不删除" % path.name
    if back.get("logical") is None:
        extra += "；逻辑分区表在 bootloader 里读不到，进 fastbootd（I2）之后补记"
    return True, "候选备份清单已写入并读回 %s（%s）；执行到 I1 时启用为 %s%s" % (cand, what, path.name, extra)


def _resolve_init_boot(ctx: Ctx) -> Tuple[Optional[Path], str]:
    given = ctx.opts.get("init_boot")
    if given:
        return Path(given).resolve(), "given"
    if ctx.dev.is_sim:
        # stageA 的 init_boot.psl.img 里是真的原厂 ramdisk，和模拟设备的假恢复包对不上：模拟时生成对应的假镜像
        out = ctx.dev.work_dir / "init_boot.psl-sim.img"
        tmp = out.with_name(out.name + ".tmp.%d" % os.getpid())
        simdev.make_fake_psl_init_boot(ctx.kit, tmp)
        return install_file_if_changed(tmp, out), "sim"
    return (C.STAGEA / "out" / "local-only" / "init_boot.psl.img").resolve(), "stagea"


def _resolve_rootfs(ctx: Ctx) -> Path:
    given = ctx.opts.get("rootfs")
    if given:
        return Path(given).resolve()
    p = C.stagea_paths()
    return (p["rootfs_erofs"] if ctx.opts.get("root_mode") == "ro" else p["rootfs_ext4"]).resolve()


def _layout_psl_sizes(ctx: Ctx) -> Dict[str, int]:
    return dict((e["name"], int(e["size"])) for e in (ctx.dev.layout.get("psl") or {}).get("partitions", []))


def _blank_target(ctx: Ctx, name: str) -> Tuple[Optional[int], Path, bool]:
    """(布局里的大小, 宿主状态目录里的镜像路径, 已经有一个能用的)。"""
    size = _layout_psl_sizes(ctx).get(name)
    out = ctx.dev.work_dir / "images" / (name + ".ext4")
    ready = bool(size) and out.is_file() and out.stat().st_size == size and (_image_fs(out) or {}).get("type") == "ext4"
    return size, out, ready


def _mkfs_probe(ctx: Ctx) -> Tuple[Optional[str], str]:
    """choose_mkfs() 的结果，一次检查只探测一次。"""
    probe = ctx.opts.get("_mkfs_probe")
    if probe is None:
        try:
            probe = choose_mkfs()
        except ProvisionError as e:
            probe = (None, str(e))
        ctx.opts["_mkfs_probe"] = probe
    return probe


def _blank_session(ctx: Ctx):
    """要在 Builder VM 里生成空白镜像时，三个镜像共用一次开机（vm_session：已经在运行就不动）；否则什么都不做。"""
    import contextlib
    need = [n for n, o in BLANK_IMAGES if not ctx.opts.get(o) and not _blank_target(ctx, n)[2]]
    if need and not ctx.failed and _mkfs_probe(ctx)[0] == "builder":
        from psl import builder as BL
        return BL.vm_session()
    return contextlib.nullcontext()


BLANK_IMAGES = (("psl_meta", "meta_image"), ("psl_home", "home_image"), ("psl_var0", "var_image"))


def _blank_image(ctx: Ctx, name: str, opt: str, problems: List[str]) -> Optional[Path]:
    """--var-image / --home-image / --meta-image；没给就在宿主状态目录里生成空白 ext4（choose_mkfs：默认宿主的
    e2fsprogs，不能用时 Builder VM；Docker 只在明确要求时）。"""
    given = ctx.opts.get(opt)
    if given:
        return Path(given).resolve()
    size, out, ready = _blank_target(ctx, name)
    if not size:
        problems.append("布局档案里没有 %s 的大小" % name)
        return None
    if ready:
        try:
            stale = normalize_blank_superblocks(out, dry_run=True)
        except ProvisionError:
            stale = 0
        if stale:   # 沿用旧镜像，不改它（若已被挂载写过，改目录哈希的符号会弄坏目录索引）
            C.warn("沿用宿主状态目录里已有的 %s：它有 %d 个超级块和现在生成的不同（多半是 2026-12-14 前用 Docker 生成的，"
                   "超级块里的写入量统计不为 0），所以字节和现在生成的不同。要用现在的字节，删掉这个文件再运行" % (out, stale))
        return out
    if ctx.failed:
        problems.append("没有给 --%s；前面的检查（%s）没有通过，暂不生成空白镜像" % (opt.replace("_", "-"), "、".join(ctx.failed)))
        return None
    backend, why = _mkfs_probe(ctx)
    if backend is None:
        problems.append("没有给 --%s，也生成不了空白镜像（%s）。用 mkfs.ext4 -b 4096 做一个 %s 的镜像再传进来"
                        % (opt.replace("_", "-"), why, _fmt_size(size)))
        return None
    try:
        C.info("生成空白 ext4 镜像 %s（%s，mkfs.ext4 -b 4096，%s）" % (out, _fmt_size(size), why))
        return make_blank_ext4(out, size, name, backend=backend)
    except C.PslError as e:
        problems.append("生成 %s 的空白镜像失败：%s" % (name, str(e).splitlines()[0]))
        return None


def chk_artifacts(ctx: Ctx) -> Tuple[bool, str]:
    """PSL 产物：init_boot.psl.img、rootfs、var / home / meta 镜像。通过后 ctx.images、ctx.init_boot、
    ctx.partitions 可用。"""
    if not ctx.kit_ok:
        return False, "恢复包没有通过第 6 项，无法核对 init_boot.psl.img 里的原厂 ramdisk"
    problems: List[str] = []
    notes: List[str] = []
    # ---- init_boot.psl.img
    ib, origin = _resolve_init_boot(ctx)
    if not ib.is_file():
        problems.append("没有 PSL init_boot 镜像 %s（stageA：initramfs/build-initramfs.sh 加原厂 init_boot）" % ib)
    else:
        hdr = avb.parse_boot_header(ib)
        size = ib.stat().st_size
        psize = ctx.part_size("init_boot_%s" % ctx.slot) if ctx.slot else None
        if hdr.version != 4:
            problems.append("PSL init_boot 是 boot 头 v%d，要求 v4" % hdr.version)
        if psize is not None and size > psize:
            problems.append("PSL init_boot（%d 字节）比分区（%d 字节）大" % (size, psize))
        if origin == "stagea":
            rec = C.recorded_sha256(ib.parent / "SHA256SUMS", ib.name)
            if not rec or rec != C.sha256_file(ib):
                problems.append("PSL init_boot 与 stageA out/local-only/SHA256SUMS 的记录不符（或没有记录）")
        ok, msg = check_stock_ramdisk_in_psl(avb.boot_ramdisk(ctx.kit / "init_boot.img"), avb.boot_ramdisk(ib))
        if ok:
            notes.append("init_boot：%s（boot 头 v4，%s）；%s" % (ib, _fmt_size(size), msg))
        elif ctx.opts.get("init_boot_unverified") and ctx.dev.is_sim:
            notes.append("init_boot：%s；未能核对原厂 ramdisk（%s），按 --init-boot-unverified 放行（只对模拟设备）"
                         % (ib, msg))
        else:
            if ctx.opts.get("init_boot_unverified"):
                msg += "（--init-boot-unverified 只对模拟设备有效）"
            problems.append("PSL init_boot 里的原厂 ramdisk 与 kit 核对不上：" + msg)
        ctx.init_boot = {"path": str(ib), "size": size, "sha256": C.sha256_file(ib)}
    # ---- rootfs
    want_fs = "erofs" if ctx.opts.get("root_mode") == "ro" else "ext4"
    with _blank_session(ctx):
        sources = {"psl_root0": _resolve_rootfs(ctx),
                   "psl_meta": _blank_image(ctx, "psl_meta", "meta_image", problems),
                   "psl_home": _blank_image(ctx, "psl_home", "home_image", problems),
                   "psl_var0": _blank_image(ctx, "psl_var0", "var_image", problems)}
    images: Dict[str, dict] = {}
    for name in ("psl_meta", "psl_home", "psl_var0", "psl_root0"):
        f = sources[name]
        if f is None:
            continue
        if not f.is_file():
            problems.append("%s 的镜像 %s 不存在" % (name, f))
            continue
        size = f.stat().st_size
        fs = _image_fs(f)
        if size == 0 or size % BLOCK:
            problems.append("%s 的镜像大小（%d 字节）不是 4096 的倍数" % (name, size))
            continue
        if name == "psl_root0":
            if fs is None or fs["type"] != want_fs:
                problems.append("rootfs 镜像 %s 不是 %s（--root-mode %s）" % (f, want_fs, ctx.opts.get("root_mode")))
                continue
            if want_fs == "ext4" and fs.get("block_size") != BLOCK:
                problems.append("rootfs 镜像不是 4 KiB 块的 ext4（块大小 %s）" % fs.get("block_size"))
                continue
            sha = C.sha256_file(f)
            sp = C.stagea_paths()
            if f.parent == sp["rootfs_dir"].resolve():
                rec = C.recorded_sha256(sp["rootfs_sums"], f.name)
                if rec != sha:
                    problems.append("rootfs 镜像与 stageA out/rootfs/SHA256SUMS 的记录不符（stageA 正在重建？）")
                    continue
                notes.append("rootfs：%s（%s，%s），与 stageA SHA256SUMS 相符" % (f, want_fs, _fmt_size(size)))
            elif ctx.dev.is_sim:
                notes.append("rootfs：%s（%s，%s）；不是 stageA 的产物，没有 SHA256SUMS 可核对（只对模拟设备允许）"
                             % (f, want_fs, _fmt_size(size)))
            else:
                problems.append("rootfs 镜像 %s 不是 stageA out/rootfs 里的产物，没有 SHA256SUMS 可核对" % f)
                continue
        else:
            if fs is None or fs["type"] != "ext4" or fs.get("block_size") != BLOCK:
                problems.append("%s 的镜像 %s 不是 4 KiB 块的 ext4（超级块：%s）" % (name, f, fs))
                continue
            sha = C.sha256_file(f)
            notes.append("%s：%s（4 KiB 块 ext4，%s）" % (name, f, _fmt_size(size)))
        images[name] = {"path": str(f), "size": size, "sha256": sha}
    if problems:
        return False, "\n".join(problems)
    ctx.images = images
    # ---- 分区大小。fastboot flash 会先把逻辑分区调整成镜像的大小，所以有镜像的分区按镜像大小创建
    lay = _layout_psl_sizes(ctx)
    sizes = {}
    for name in PSL_ORDER:
        if name in images:
            sizes[name] = images[name]["size"]
            if lay.get(name) and name != "psl_root0" and sizes[name] != lay[name]:
                notes.append("%s 按镜像大小 %s 创建（布局档案里是 %s；%s flash 会把逻辑分区调整成镜像大小）"
                             % (name, _fmt_size(sizes[name]), _fmt_size(lay[name]), FB))
        elif name == "psl_var1":
            sizes[name] = sizes.get("psl_var0") or lay.get(name, 0)
        elif name == "psl_root1":
            sizes[name] = sizes["psl_root0"] if want_fs == "erofs" else lay.get(name, 0)
        else:
            sizes[name] = lay.get(name, 0)
        if sizes[name] <= 0 or sizes[name] % BLOCK:
            return False, "%s 的大小（%s）不合法" % (name, sizes[name])
    ctx.partitions = [[n, sizes[n]] for n in PSL_ORDER]
    return True, "\n".join(notes)


def space_budget(super_size: int, existing: Dict[str, Optional[int]], wanted: Sequence[Sequence],
                 sup: dict, reserve: int = 0) -> Tuple[bool, str, int]:
    """super 空间预算（下界）：按 liblp 的规则（元数据区、对齐、首次适配）在一张“连续摆放”的模型表里先放
    已有的逻辑分区、再放要创建的分区，看放不放得下、还剩多少。fastboot 给不出 extent 级的信息，实际的表有
    碎片时会比这个估计更紧。返回 (ok, 说明, 剩余字节)。"""
    try:
        md = lp.new_metadata(super_size, metadata_max_size=int(sup.get("metadata_max_size", 65536)),
                             metadata_slots=int(sup.get("metadata_slots", 3)),
                             logical_block_size=int(sup.get("logical_block_size", BLOCK)),
                             alignment=int(sup.get("alignment", MIB)), virtual_ab=bool(sup.get("virtual_ab", True)))
        total = md.free_bytes()
        for name, size in existing.items():
            if size is None:
                return False, "读不到逻辑分区 %s 的大小" % name, 0
            md.add_partition(name, size)
        free_before = md.free_bytes()
    except lp.LpError as e:
        return False, "按现有分区建不出模型表（布局档案里的 super 参数与设备不符？）：%s" % e, 0
    need = sum(int(s) for _n, s in wanted)
    try:
        for name, size in wanted:
            md.add_partition(name, int(size))
    except lp.LpError as e:
        return False, ("super 放不下 PSL 分区：可用 %s（super %s，已用 %s），需要 %s。（%s）" % (
            _fmt_size(free_before), _fmt_size(super_size), _fmt_size(total - free_before), _fmt_size(need), e)), 0
    left = md.free_bytes()
    if left < reserve:
        return False, "super 放得下 PSL 分区，但只剩 %s，不够布局档案要求留给 Android OTA 的 %s" % (
            _fmt_size(left), _fmt_size(reserve)), left
    msg = "super %s，现有逻辑分区占 %s，可用 %s；PSL 需要 %s，装完剩 %s" % (
        _fmt_size(super_size), _fmt_size(total - free_before), _fmt_size(free_before), _fmt_size(need), _fmt_size(left))
    if reserve == 0:
        msg += "。警告：布局档案的 reserve 是 0，没有给 Android OTA 留余量"
    return True, msg, left


def _super_params(ctx: Ctx) -> dict:
    sup = dict(ctx.dev.layout.get("super") or {})
    return {k: sup.get(k) for k in ("partition", "metadata_max_size", "metadata_slots", "logical_block_size",
                                    "alignment", "virtual_ab") if k in sup}


def chk_space(ctx: Ctx) -> Tuple[bool, str]:
    ctx.need_vars()
    if not ctx.partitions:
        return False, "第 9 项没有通过：不知道 PSL 分区的大小，算不了预算"
    sup = _super_params(ctx)
    super_name = sup.get("partition") or "super"
    super_size = ctx.part_size(super_name)
    if super_size is None:
        return False, "读不到 partition-size:%s" % super_name
    reserve = int((ctx.dev.layout.get("psl") or {}).get("reserve_mib", 0)) * MIB
    logical = ctx.logical
    if logical is None:
        ok, msg, _left = space_budget(super_size, {}, ctx.partitions, sup, 0)
        if not ok:
            return False, "即使 super 是空的也放不下：" + msg
        ctx.deferred.add("10")
        return True, ("bootloader 模式读不到逻辑分区的大小：进 fastbootd（I2）之后、任何写命令之前再算一次，"
                      "不够就停下并回到 bootloader。现在只确认了 PSL 分区（%s）小于 super（%s）"
                      % (_fmt_size(sum(s for _n, s in ctx.partitions)), _fmt_size(super_size)))
    existing_psl = _has_psl(logical)
    if existing_psl and not ctx.reinstall:
        return False, "super 里已有 %s（见第 11 项），不重复计算预算" % "、".join(existing_psl)
    logical = dict((n, s) for n, s in logical.items() if not n.startswith("psl_"))
    ok, msg, _left = space_budget(super_size, logical, ctx.partitions, sup, reserve)
    return ok, msg


def _has_psl(logical: Dict[str, Optional[int]]) -> List[str]:
    return sorted(n for n in logical if n.startswith("psl_"))


def chk_no_psl(ctx: Ctx) -> Tuple[bool, str]:
    ctx.need_vars()
    j = ctx.journal
    if j and j.get("status") == J_INSTALLED and not ctx.reinstall:
        return False, "journal 记录这台设备已经装了 PSL。先 psl restore，或者用 --reinstall（= 先还原再安装）"
    logical = ctx.logical
    if logical is None:
        ctx.deferred.add("11")
        return True, "bootloader 模式读不到逻辑分区：进 fastbootd（I2）之后、任何写命令之前再查一次"
    found = _has_psl(logical)
    if not found:
        return True, "super 里没有 psl_* 分区"
    if ctx.reinstall:
        return True, "super 里已有 %s；--reinstall 会先还原（删除它们）再安装" % "、".join(found)
    return False, "super 里已有 %s。先 psl restore，或者用 --reinstall（= 先还原再安装）" % "、".join(found)


def chk_journal(ctx: Ctx) -> Tuple[bool, str]:
    j = ctx.journal
    if ctx.journal_problem:
        # 文件在、但读不了：不能证明“没有进行到一半的安装”，按“有未完成的安装”处理
        if ctx.reinstall:
            return True, ("journal.json 存在但用不了（%s）；--reinstall 会先还原（还原不依赖 journal，会把坏文件"
                          "改名留底）" % ctx.journal_problem)
        return False, ("journal.json（%s）存在但用不了：%s。这不等于“没有 journal”——上一次安装可能没有做完。"
                       "只允许 psl restore（它不依赖 journal，会把坏文件改名留底）"
                       % (ctx.dev.journal_path, ctx.journal_problem))
    if j is None:
        return True, "没有 journal"
    if journal_unfinished(j):
        if ctx.reinstall:
            return True, "有未完成的 journal（%s）；--reinstall 会先还原" % j.get("status")
        return False, ("有未完成的 journal（%s，状态 %s）：上一次安装/还原没有做完。只允许 psl restore 或 "
                       "psl install --rollback" % (ctx.dev.journal_path, j.get("status")))
    return True, "journal 的状态是 %s（已结束）" % j.get("status")


def _fingerprint_verdict(kit_fp: Optional[str], dev_fp: Optional[str], is_sim: bool) -> Tuple[bool, str]:
    """恢复包的构建指纹与设备在 fastbootd 里报告的 system-fingerprint 是否一致。这是唯一一项**设备自己说的**、
    能把恢复包和设备现在的系统版本对上的信息（证据 (b) 的 digest 是用户给的）。读不到或不一致都拒绝。"""
    if not kit_fp:
        if is_sim:
            return True, "恢复包里没有 fingerprint.txt：跳过（只对模拟设备允许）"
        return False, ("恢复包里没有 fingerprint.txt（一行：这个版本的构建指纹，来自 OTA 包的元数据）。"
                       "没有它就没有办法用设备自己的信息核对恢复包的版本")
    if not dev_fp:
        return False, "读不到设备的 system-fingerprint，无法核对恢复包的版本（恢复包：%s）" % kit_fp
    if dev_fp != kit_fp:
        return False, ("设备的 system-fingerprint（%s）与恢复包的 fingerprint.txt（%s）不一致：恢复包不是设备现在"
                       "这个版本的（装过 OTA？）" % (dev_fp, kit_fp))
    return True, "设备的 system-fingerprint 与恢复包的 fingerprint.txt 一致（%s）" % kit_fp


def chk_fingerprint(ctx: Ctx) -> Tuple[bool, str]:
    if not ctx.kit_ok:
        return False, "恢复包没有通过第 6 项，无法核对"
    ctx.need_vars()
    if ctx.kit_fingerprint and ctx.mode != "fastbootd":
        ctx.deferred.add("13")
        return True, ("system-fingerprint 只有 fastbootd 报告：进 fastbootd（I2）之后、任何写命令之前核对，"
                      "不一致或读不到就停下并回到 bootloader")
    return _fingerprint_verdict(ctx.kit_fingerprint, ctx.var("system-fingerprint"), ctx.dev.is_sim)


def recorded_install(ctx: Ctx) -> Tuple[Optional[str], str, Optional[str], Optional[bool]]:
    """安装时的记录：(槽, 出处, 冲突说明, vbmeta 有没有被安装改过)。槽 / vbmeta 不知道时是 None。
    出处有两个：journal（安装的计划）和 backup.json 的 last_install / slot。"""
    j = ctx.journal or {}
    b = ctx.backup or {}
    j_slot = j_vb = None
    if j.get("kind") == "install":
        plan = j.get("plan") or {}
        j_slot = (plan.get("data") or {}).get("slot")
        j_vb = any(s.get("id") == "I13" and s.get("status", S_PLANNED) != S_PLANNED for s in plan.get("steps") or [])
    last = b.get("last_install") or {}
    b_slot = last.get("slot") or b.get("slot")
    b_vb = (last.get("vbmeta") == "disable-verification") if last else None
    j_slot = j_slot if j_slot in ("a", "b") else None
    b_slot = b_slot if b_slot in ("a", "b") else None
    conflict = None
    if j_slot and b_slot and j_slot != b_slot:
        conflict = "journal 记录安装在槽 %s，backup.json 记录的是槽 %s" % (j_slot, b_slot)
    if j_slot:
        return j_slot, "journal", conflict, j_vb
    if b_slot:
        return b_slot, "backup.json", conflict, b_vb
    return None, "", conflict, None


def chk_restore_slot(ctx: Ctx) -> Tuple[bool, str]:
    """还原要刷回的是**安装时改过的那个槽**的 init_boot，不是“现在的当前槽”（审查发现：OTA 切槽之后两者不同，
    照当前槽刷会把旧版本的镜像写到刚更新的槽上，而装着 PSL init_boot 的那个槽没人管）。"""
    ctx.need_vars()
    if ctx.slot is None:
        return False, "读不到 current-slot"
    slot, source, conflict, _vb = recorded_install(ctx)
    if conflict:
        return False, conflict + "：两份记录对不上，不猜。核对之后删掉错的那份再来"
    if slot is None:
        ctx.target_slot, ctx.slot_source = ctx.slot, "current"
        note = ("没有安装时的记录（journal 和 backup.json 都没有槽的信息）：只能按当前槽 %s 处理。"
                "如果 PSL 是装在另一个槽上的，这次还原碰不到那个槽的 init_boot" % ctx.slot)
        ctx.notes.append(note)
        return True, note
    ctx.target_slot, ctx.slot_source = slot, source
    if slot == ctx.slot:
        return True, "%s 记录安装在槽 %s，就是当前槽" % (source, slot)
    note = ("当前槽是 %s，但 %s 记录 PSL 装在槽 %s（之后切过槽，多半是装了 OTA）。还原只刷回槽 %s 的 init_boot"
            "（原厂镜像是那个槽在安装前的内容）；**不会**把恢复包里的旧镜像写到当前槽 %s 上"
            % (ctx.slot, source, slot, slot, ctx.slot))
    ctx.notes.append(note)
    return True, note


def chk_kit_backup(ctx: Ctx) -> Tuple[bool, str]:
    """还原：kit 与 backup.json 记录的哈希一致；没有 backup.json 时要证据 (b) 或（仅模拟）显式放行。"""
    if not ctx.kit_ok:
        return False, "恢复包没有通过第 6 项，无法核对"
    if ctx.backup is not None:
        ok, msg = _kit_matches_backup(ctx)
        if ok:
            ctx.evidence = "backup"
        return ok, msg
    ok, msg = _digest_evidence(ctx)
    if ok:
        ctx.evidence = "vbmeta-digest"
        return True, "没有 backup.json；" + msg
    if ok is False:
        return False, "没有 backup.json；" + msg
    if ctx.opts.get("kit_unverified"):
        if ctx.dev.is_sim:
            ctx.evidence = "unverified"
            return True, "没有 backup.json，也没有 --vbmeta-digest；按 --kit-unverified-i-accept 放行（只对模拟设备有效）"
        return False, "--kit-unverified-i-accept 只对模拟设备有效"
    return False, ("没有 backup.json（安装前的备份清单），无法确认这个恢复包是这台设备的版本。给 --vbmeta-digest"
                   "（设备锁定且正常启动时的 ro.boot.vbmeta.digest）")


INSTALL_CHECKS = (
    ("1", "设备身份", chk_identity),
    ("2", "bootloader 已解锁", chk_unlocked),
    ("3", "模式与当前槽", chk_mode_slot),
    ("4", "没有进行中的 Virtual A/B 更新", chk_snapshot),
    ("5", "电量", chk_battery),
    ("6", "原厂恢复包齐全且自洽", chk_kit),
    ("7", "恢复包与这台设备对得上", chk_evidence),
    ("8", "备份清单已写入并读回", chk_backup),
    ("9", "PSL 产物", chk_artifacts),
    ("10", "super 空间预算", chk_space),
    ("11", "没有同名的 psl_* 分区", chk_no_psl),
    ("12", "没有未完成的 journal", chk_journal),
    ("13", "恢复包的构建指纹与设备一致", chk_fingerprint),
)
RESTORE_CHECKS = (
    ("1", "设备身份", chk_identity),
    ("2", "bootloader 已解锁", chk_unlocked),
    ("3", "模式与当前槽", chk_mode_slot_restore),
    ("4", "没有进行中的 Virtual A/B 更新", chk_snapshot),
    ("6", "原厂恢复包齐全且自洽", chk_kit),
    ("7", "恢复包与备份清单一致", chk_kit_backup),
    ("14", "要还原的槽", chk_restore_slot),
)


def run_checks(ctx: Ctx, checks) -> List[dict]:
    """跑完全部检查（不在第一个失败处停下），每项 {"id", "title", "ok", "message", "deferred"}。"""
    out = []
    for cid, title, fn in checks:
        try:
            ok, msg = fn(ctx)
        except (C.PslError, lp.LpError, OSError, ValueError) as e:
            ok, msg = False, str(e) or type(e).__name__
        if not ok:
            ctx.failed.append(cid)
        out.append({"id": cid, "title": title, "ok": bool(ok), "message": msg, "deferred": cid in ctx.deferred})
    return out


def _device_info(ctx: Ctx) -> dict:
    return {"kind": ctx.dev.kind, "name": ctx.dev.name, "serial": ctx.dev.serial,
            "product": ctx.var("product"), "mode": ctx.mode, "slot": ctx.slot}


# ---------------------------------------------------------------------------------------------
# 计划
# ---------------------------------------------------------------------------------------------
def _noop(title: str) -> Step:
    return Step("", title, [], None, False, "", {"op": "noop"})


def _delete_step(sid: str, name: str, why: str = "") -> Step:
    return Step(sid, "删除逻辑分区 %s（存在才删%s）" % (name, why), [["delete-logical-partition", name]],
                None, False, "getvar all 里不再有 %s" % name, {"op": "delete", "name": name})


def _flash_step(sid: str, title: str, part: str, img: dict, verify: str = "") -> Step:
    return Step(sid, title, [["flash", part, img["path"]]], None, False,
                verify or "设备支持 fetch 就读回比对 SHA-256", {"op": "flash", "partition": part, "path": img["path"],
                                                           "sha256": img["sha256"], "size": img["size"]})


def build_install_steps(ctx: Ctx) -> List[Step]:
    slot = ctx.slot
    steps: List[Step] = []
    back_mode = "bootloader" if ctx.mode != "fastbootd" else FB
    steps.append(Step("I1", "写 journal（完整的计划、备份清单路径、设备序列号）；启用备份清单", [],
                      _noop("关闭 journal（不发设备命令）；备份清单留着"),
                      False, "journal.json、backup.json 原子写入并读回", {"op": "journal"},
                      "之后每一步执行前后都原子更新 journal；已有的、确认过的安装前记录不会被覆盖"))
    steps.append(Step("I2", "重启进 fastbootd，等 is-userspace: yes；在任何写命令之前复查（4、10、11、13）", [["reboot", FB]],
                      Step("", "回到安装前的模式", [["reboot", back_mode]], None, False, "",
                           {"op": "reboot", "target": back_mode}),
                      False, "is-userspace: yes；snapshot-update-status、super 空间预算、“没有 psl_*”、构建指纹在写命令之前复查",
                      {"op": "reboot", "target": FB, "recheck": True}))
    n = 3
    for name, size in ctx.partitions:
        steps.append(Step("I%d" % n, "创建逻辑分区 %s（%s）" % (name, _fmt_size(size)),
                          [["create-logical-partition", name, str(size)]], _delete_step("", name), False,
                          "partition-size:%s = %d" % (name, size), {"op": "create", "name": name, "size": size}))
        n += 1
    for name in ("psl_meta", "psl_home", "psl_var0", "psl_root0"):
        img = ctx.images[name]
        st = _flash_step("I%d" % n, "写入 %s（%s）" % (name, _fmt_size(img["size"])), name, img,
                         "partition-size 仍是 %d；设备支持 fetch 就读回比对 SHA-256" % img["size"])
        st.undo = _delete_step("", name, "；与创建这一步的撤销相同，分区连同内容一起删除")
        steps.append(st)
        n += 1
    kit_ib = {"path": str(ctx.kit / "init_boot.img"), **ctx.kit_hashes["init_boot.img"]}
    kit_vb = {"path": str(ctx.kit / "vbmeta.img"), **ctx.kit_hashes["vbmeta.img"]}
    if ctx.opts.get("vbmeta") == "disable-verification":
        out = ctx.dev.work_dir / "vbmeta.flags2.img"
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp.%d" % os.getpid())
        tmp.write_bytes(avb.set_flags((ctx.kit / "vbmeta.img").read_bytes(), avb.FLAG_VERIFICATION_DISABLED))
        install_file_if_changed(tmp, out)
        img = {"path": str(out), "size": out.stat().st_size, "sha256": C.sha256_file(out)}
        st = _flash_step("I13", "写入 flags=2（关闭校验）的 vbmeta 副本到 vbmeta_%s" % slot, "vbmeta_" + slot, img)
        st.undo = _flash_step("", "刷回 kit 的原厂 vbmeta", "vbmeta_" + slot, kit_vb)
        st.note = "真机上是否需要待确认；默认不做（--vbmeta keep）"
        steps.append(st)
    st = _flash_step("I14", "提交点：把 init_boot_%s 换成 PSL 的 init_boot" % slot, "init_boot_" + slot, ctx.init_boot)
    st.undo = _flash_step("", "刷回 kit 的原厂 init_boot", "init_boot_" + slot, kit_ib)
    st.note = "这一步之前设备仍然只会启动 Android"
    steps.append(st)
    steps.append(Step("I15", "结束校验：Android 的逻辑分区与安装前一致；journal 标成 installed", [],
                      _noop("无需撤销：只读"), False,
                      "各 Android 逻辑分区的 partition-size 与备份清单相同（仅模拟：再逐 extent 比对、查内容标记）",
                      {"op": "final-verify"}))
    if not ctx.opts.get("no_reboot"):
        steps.append(Step("I16", "重启进系统", [["reboot"]],
                          _noop("无需撤销：重启不改动分区；要回到 Android 用 psl restore"), False, "",
                          {"op": "reboot", "target": None, "post": True}))
    return steps


def plan_install(dev: Device, opts: dict) -> Tuple[Plan, Ctx]:
    """只读：收集状态、跑全部前提检查、生成步骤。发出的命令只有 devices / getvar / fetch。"""
    ctx = Ctx(dev, opts, "install")
    gather(ctx)
    results = run_checks(ctx, INSTALL_CHECKS)
    plan = Plan("install", _device_info(ctx), [], results)
    if ctx.slot and ctx.kit_ok and ctx.partitions and ctx.init_boot and ctx.images:
        plan.steps = build_install_steps(ctx)
    plan.data = {
        "partitions": ctx.partitions, "super": _super_params(ctx),
        "reserve": int((dev.layout.get("psl") or {}).get("reserve_mib", 0)) * MIB,
        "slot": ctx.slot, "mode": ctx.mode, "kit": str(ctx.kit) if ctx.kit else None,
        "kit_files": ctx.kit_hashes, "evidence": ctx.evidence, "backup": str(dev.backup_path),
        "backup_candidate": ctx.backup_candidate, "kit_fingerprint": ctx.kit_fingerprint,
        "journal_seen": _journal_stamp(ctx.journal),
        "root_mode": opts.get("root_mode"), "vbmeta": opts.get("vbmeta"),
    }
    plan.notes.append("只在模拟设备上验证过；没有不可逆的步骤：安装只新增 psl_* 分区、替换 init_boot（有原厂镜像可刷回）。")
    if dev.layout.get("unconfirmed"):
        plan.notes.append("布局档案 %s 里有 %d 个字段没有在真机上确认过。" % (
            dev.layout.get("name"), len(dev.layout["unconfirmed"])))
    return plan, ctx


def build_restore_steps(ctx: Ctx) -> Tuple[List[Step], List[str]]:
    slot = ctx.target_slot or ctx.slot                 # 安装时改过的槽（chk_restore_slot）；不一定是当前槽
    only = bool(ctx.opts.get("init_boot_only"))
    notes: List[str] = list(ctx.notes)
    steps: List[Step] = []
    kit_ib = {"path": str(ctx.kit / "init_boot.img"), **ctx.kit_hashes["init_boot.img"]}
    kit_vb = {"path": str(ctx.kit / "vbmeta.img"), **ctx.kit_hashes["vbmeta.img"]}
    st = _flash_step("R1", "最先做：刷回原厂 init_boot 到 init_boot_%s" % slot, "init_boot_" + slot, kit_ib)
    st.undo = _noop("可逆：重新运行 psl install")
    st.note = "之后无论哪一步失败，槽 %s 都只会启动 Android" % slot
    steps.append(st)
    # R2：vbmeta 只有在“有记录说明安装改过它”或“读回来确实和恢复包不同”时才刷。判断不了就不刷：没有证据说明
    # 它被改过，而把旧版本的 vbmeta 写到一个可能已经被 OTA 更新过的槽上更危险。
    _slot, source, _conflict, vb_changed = recorded_install(ctx)
    if ctx.opts.get("flash_vbmeta"):
        changed, why = True, "--flash-vbmeta"
    elif vb_changed is True:
        changed, why = True, "%s 记录安装时改过 vbmeta" % source
    elif vb_changed is False:
        changed, why = False, "%s 记录安装时没有改 vbmeta" % source
    else:
        got = None
        try:
            got = _fetch_slot_images(ctx, ("vbmeta",), slot)
        except ProvisionError:
            got = None
        if got:
            changed = not ctx.fetched["vbmeta_" + slot]["matches_kit"]
            why = "fetch 读回的 vbmeta_%s 与恢复包%s" % (slot, "不同" if changed else "相同")
        else:
            changed = False
            why = ("没有安装记录，设备也读不回分区：判断不了 vbmeta 有没有被改过，默认不刷。"
                   "安装时确实用过 --vbmeta disable-verification 的话，加 --flash-vbmeta")
    if changed:
        st = _flash_step("R2", "刷回原厂 vbmeta 到 vbmeta_%s（%s）" % (slot, why), "vbmeta_" + slot, kit_vb)
        st.undo = _noop("可逆：重新运行 psl install")
        steps.append(st)
    else:
        notes.append("R2 跳过：%s。" % why)
    keep = list(PSL_DATA) if ctx.opts.get("keep_data") else []
    if only:
        keep = list(PSL_ORDER)
        notes.append("--init-boot-only：只刷回 init_boot，不进 fastbootd，不删任何 psl_* 分区。journal 标成 "
                     "restore-partial；等 snapshot-update-status 回到 none 之后再运行一次 psl restore 把分区删掉。")
    else:
        steps.append(Step("R3", "重启进 fastbootd，等 is-userspace: yes；删除之前再查一次 snapshot-update-status",
                          [["reboot", FB]],
                          Step("", "回到 bootloader", [["reboot", "bootloader"]], None, False, "",
                               {"op": "reboot", "target": "bootloader"}),
                          False, "is-userspace: yes；snapshot-update-status: none（不是就停下，不删任何分区）",
                          {"op": "reboot", "target": FB, "recheck_snapshot": True}))
        n = 4
        for name in reversed(PSL_ORDER):
            if name in keep:
                continue
            st = _delete_step("R%d" % n, name)
            st.irreversible = True
            st.note = "分区里的数据丢失"
            steps.append(st)
            n += 1
        if keep:
            notes.append("--keep-data：保留 %s（不删除），只删根分区和 psl_meta。" % "、".join(keep))
    if only:
        title = "校验：init_boot_%s 读回的哈希与恢复包相同" % slot
    else:
        title = ("校验：init_boot_%s（和 vbmeta）读回的哈希与恢复包相同；super 里不再有 psl_*%s；"
                 "Android 逻辑分区与备份清单一致" % (slot, "（保留的除外）" if keep else ""))
    steps.append(Step("R10", title, [], _noop("无需撤销：只读"), False,
                      "核对不了的项目（设备读不回分区、没有安装前的记录、切过槽）单独列成“未核对”，不算通过也不算失败"
                      "（仅模拟：再比整机摘要和分区表）",
                      {"op": "restore-verify", "keep": keep, "slot": slot, "current_slot": ctx.slot,
                       "init_boot": kit_ib, "vbmeta": kit_vb, "vbmeta_flashed": bool(changed),
                       "init_boot_only": only}))
    if only:
        cmds = [] if ctx.opts.get("no_reboot") else [["reboot"]]
        steps.append(Step("R11", "journal 标成 restore-partial（psl_* 还在）%s" % (
            "" if ctx.opts.get("no_reboot") else "，重启进系统"), cmds, _noop("无需撤销：不改动分区"), False, "",
            {"op": "finish-partial", "reboot": not ctx.opts.get("no_reboot")}))
    else:
        cmds = [["reboot", "bootloader"]] + ([] if ctx.opts.get("no_reboot") else [["reboot"]])
        steps.append(Step("R11", "关闭 journal（restored），回到 bootloader%s" % (
            "" if ctx.opts.get("no_reboot") else "，再重启进系统"), cmds, _noop("无需撤销：不改动分区"), False, "",
            {"op": "finish-restore", "reboot": not ctx.opts.get("no_reboot")}))
    notes.append("还原不会重新锁定 bootloader（flashing lock 会清数据，在改过的设备上锁定还可能变砖）；"
                 "要不要锁由你自己决定，本工具不做。")
    return steps, notes


def plan_restore(dev: Device, opts: dict) -> Tuple[Plan, Ctx]:
    ctx = Ctx(dev, opts, "restore")
    gather(ctx)
    results = run_checks(ctx, RESTORE_CHECKS)
    plan = Plan("restore", _device_info(ctx), [], results)
    if ctx.slot and ctx.kit_ok and ctx.target_slot:
        plan.steps, notes = build_restore_steps(ctx)
        plan.notes += notes
    if ctx.journal_problem:
        plan.notes.append("journal.json 存在但用不了（%s）：还原不依赖它；执行时会把它改名成 journal.corrupt-<时间>.json 留底。"
                          % ctx.journal_problem)
    plan.data = {"slot": ctx.slot, "target_slot": ctx.target_slot, "slot_source": ctx.slot_source,
                 "mode": ctx.mode, "kit": str(ctx.kit) if ctx.kit else None,
                 "kit_files": ctx.kit_hashes, "evidence": ctx.evidence, "backup": str(dev.backup_path),
                 "keep_data": bool(opts.get("keep_data")), "init_boot_only": bool(opts.get("init_boot_only"))}
    return plan, ctx


# ---------------------------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------------------------
def _say(text: str) -> None:
    C.info(text)


def _readback(dev: Device, part: str, sha256: str, length: int) -> Tuple[Optional[bool], str]:
    """fetch 读回分区，比前 length 字节的 SHA-256。None = 设备不支持 fetch（未能在设备上核对）。
    fetch 本身出错（不是“不支持”）时 Fastboot.fetch 抛 CommandFailed：调用它的那一步失败。"""
    out = dev.work_dir / ("readback-%s.%d.bin" % (part, os.getpid()))
    got = dev.fb.fetch(part, out)
    if got is None:
        return None, "%s：设备不支持 fetch，未能在设备上核对" % part
    try:
        sha = sha256_prefix(out, length)
    finally:
        try:
            out.unlink()
        except OSError:
            pass
    if sha != sha256:
        return False, "%s：读回的内容与镜像不同（SHA-256 %s…，应为 %s…）" % (part, sha[:12], sha256[:12])
    return True, "%s：读回的 SHA-256 与镜像相同" % part


def _recheck_after_fastbootd(dev: Device, j: dict) -> None:
    """I2 之后、任何写命令之前：复查 bootloader 里做不了或要再确认的检查（snapshot-update-status、没有 psl_*、
    空间预算、构建指纹），然后把备份清单补全并标成 confirmed。"""
    data = (j.get("plan") or {}).get("data") or {}
    v = dev.fb.getvar_all()
    if v is None or v.get("is-userspace") != "yes":
        raise ProvisionError("进了 fastbootd 却读不到变量")
    snap = v.get("snapshot-update-status")
    if snap != "none":
        raise ProvisionError("snapshot-update-status 是 %s（进 fastbootd 之后复查）：Virtual A/B 更新没有合并完，不安装"
                             % (snap or "读不到"))
    logical = logical_from_vars(v)
    found = _has_psl(logical)
    j["pre_existing_psl"] = found                       # 回滚用：这些不是这次安装建的，不能删，也说明设备不是原厂状态
    if found:
        raise ProvisionError("super 里已有 %s（不是这次安装建的）：先 psl restore，或者用 --reinstall" % "、".join(found))
    sup = data.get("super") or {}
    super_size = _parse_int(v.get("partition-size:" + (sup.get("partition") or "super")))
    if super_size is None:
        raise ProvisionError("读不到 super 的大小")
    ok, msg, _left = space_budget(super_size, logical, data.get("partitions") or [], sup, int(data.get("reserve") or 0))
    if not ok:
        raise ProvisionError("super 空间预算（进 fastbootd 之后复查）：" + msg)
    _say("复查通过：" + msg)
    ok, msg = _fingerprint_verdict(data.get("kit_fingerprint"), v.get("system-fingerprint"), dev.is_sim)
    if not ok:
        raise ProvisionError("构建指纹（进 fastbootd 之后复查）：" + msg)
    _say("复查通过：" + msg)
    backup = C.load_json(dev.backup_path)
    if not isinstance(backup, dict):
        raise ProvisionError("备份清单 %s 不见了：不继续" % dev.backup_path)
    if not backup.get("confirmed"):
        if backup.get("logical") is None:
            backup["logical"] = logical
        if backup.get("fingerprint") is None:
            backup["fingerprint"] = v.get("system-fingerprint")
        backup["confirmed"] = True                      # 到这里才确认：设备上没有 psl_*，这份清单记的是安装前
        save_json_atomic(dev.backup_path, backup)


def _android_sizes_unchanged(dev: Device, backup: Optional[dict]) -> Tuple[Optional[bool], str]:
    """Android 逻辑分区（名字不以 psl_ 开头的）的名字和大小与备份清单相同。真机上也能做（只用 getvar）。
    返回 True / False / None（清单里没有分区表：**没有核对**，不是通过）。"""
    want = (backup or {}).get("logical")
    if want is None:
        return None, "备份清单里没有安装前的逻辑分区表：Android 逻辑分区没有核对"
    want = dict((n, s) for n, s in want.items() if not n.startswith("psl_"))
    got = dict((n, s) for n, s in read_logical(dev.fb).items() if not n.startswith("psl_"))
    if got != want:
        diff = sorted(set(n for n in set(got) | set(want) if got.get(n) != want.get(n)))
        return False, "Android 逻辑分区与安装前不同：%s" % ", ".join(diff)
    return True, "Android 的 %d 个逻辑分区的名字和大小与安装前相同" % len(got)


def run_op(dev: Device, j: dict, step: dict) -> str:
    """执行一步（或一个撤销动作）。step 是 journal 里的 dict。返回一句结果说明；失败抛 ProvisionError。"""
    fb = dev.fb
    op = step.get("op") or {}
    kind = op.get("op")
    if kind == "noop":
        return ""
    if kind == "journal":
        return activate_backup(dev, (j.get("plan") or {}).get("data") or {})
    if kind == "reboot":
        target = op.get("target")
        fb.reboot_to(target)
        if target == FB and op.get("recheck"):
            _recheck_after_fastbootd(dev, j)
        if target == FB and op.get("recheck_snapshot"):
            snap = fb.getvar("snapshot-update-status")
            if snap != "none":
                raise ProvisionError("snapshot-update-status 是 %s（进 fastbootd 之后复查）：Virtual A/B 更新没有合并完，"
                                     "不删除任何分区" % (snap or "读不到"))
        return ""
    if kind == "create":
        name, size = op["name"], int(op["size"])
        fb.check(["create-logical-partition", name, str(size)])
        got = _parse_int(fb.getvar("partition-size:" + name))
        if got != size:
            raise ProvisionError("创建 %s 之后 partition-size 是 %s，应为 %d" % (name, got, size))
        return ""
    if kind == "delete":
        name = op["name"]
        ensure_userspace(fb)                            # 逻辑分区只有 fastbootd 里看得到
        # read_logical 读不到就抛错：“读不到”绝不能当成“分区不存在”（审查发现 safety F3）。真的 fastbootd 删除
        # 不存在的分区也返回 OKAY，所以“删没删掉”只能靠删除前后各读一次分区表来确认。
        if name not in read_logical(fb):
            return "%s 不存在，跳过" % name
        fb.check(["delete-logical-partition", name])
        if name in read_logical(fb):
            raise ProvisionError("删除 %s 之后它还在" % name)
        return ""
    if kind == "flash":
        part, path = op["partition"], op["path"]
        if not os.path.isfile(path):
            raise ProvisionError("镜像 %s 不见了" % path)
        if C.sha256_file(Path(path)) != op["sha256"]:
            raise ProvisionError("镜像 %s 在生成计划之后变了（SHA-256 不同），不写" % path)
        logical = bool(PSL_NAME_RE.match(part))
        fb.check(["flash", part, path])
        if logical:
            got = _parse_int(fb.getvar("partition-size:" + part))
            if got != int(op["size"]):
                raise ProvisionError("写入 %s 之后 partition-size 是 %s，应为 %d" % (part, got, int(op["size"])))
        ok, msg = _readback(dev, part, op["sha256"], int(op["size"]))
        if ok is False:
            raise ProvisionError(msg)
        return msg
    if kind == "final-verify":
        backup = C.load_json(dev.backup_path)
        ok, msg = _android_sizes_unchanged(dev, backup)
        if ok is not True:                              # 安装的结束校验：核对不了也算失败（I2 已经把分区表记进清单了）
            raise ProvisionError(msg)
        if dev.is_sim:                                  # 仅模拟设备的额外核对
            ok, more = sim_verify_android(dev, backup)
            if ok is False:
                raise ProvisionError(more)
            msg += "；" + more
        j["status"] = J_INSTALLED
        return msg
    if kind == "restore-verify":
        return _restore_verify(dev, j, op)
    if kind == "finish-restore":
        fb.reboot_to("bootloader")
        j["status"] = J_RESTORED
        save_journal(dev, j)
        if op.get("reboot"):
            res = fb.run(["reboot"])
            if not res.ok:
                return "还原已完成；最后的 reboot 没有成功，手动重启即可"
        return ""
    if kind == "finish-partial":
        j["status"] = J_RESTORE_PARTIAL
        save_journal(dev, j)
        if op.get("reboot"):
            res = fb.run(["reboot"])
            if not res.ok:
                return "init_boot 已刷回；最后的 reboot 没有成功，手动重启即可"
        return ""
    raise ProvisionError("journal 里有不认识的步骤类型 %r（journal 是别的版本写的？）" % kind)


def _restore_verify(dev: Device, j: dict, op: dict) -> str:
    """R10。能在设备上核对的都核对，不符就失败；核对不了的逐条记进 j["restore"]["unverified"]（不算通过）。"""
    backup = C.load_json(dev.backup_path)
    msgs: List[str] = []
    unverified: List[str] = []
    slot = op["slot"]
    img = op["init_boot"]
    ok, msg = _readback(dev, "init_boot_" + slot, img["sha256"], int(img["size"]))
    if ok is False:
        raise ProvisionError("还原后的校验：" + msg)
    (msgs if ok else unverified).append(msg)
    img = op["vbmeta"]
    ok, msg = _readback(dev, "vbmeta_" + slot, img["sha256"], int(img["size"]))
    if ok is False:
        if op.get("vbmeta_flashed", True):
            raise ProvisionError("还原后的校验：" + msg)
        unverified.append("vbmeta_%s 与恢复包不同，而这次还原没有刷它（没有记录说明安装改过它）：没有动它" % slot)
    else:
        (msgs if ok else unverified).append(msg)
    if op.get("init_boot_only"):
        msgs.append("psl_* 分区没有动（--init-boot-only）")
    else:
        keep = list(op.get("keep") or [])
        left = [n for n in _has_psl(read_logical(dev.fb)) if n not in keep]
        if left:
            raise ProvisionError("还原后 super 里还有 %s" % "、".join(left))
        msgs.append("super 里没有 psl_*" + ("（保留了 %s）" % "、".join(keep) if keep else ""))
        cur = op.get("current_slot")
        if cur and cur != slot:
            unverified.append("当前槽（%s）不是安装时的槽（%s）：切槽之后 Android 逻辑分区改了名，无法与安装前的记录比较"
                              % (cur, slot))
        else:
            ok, msg = _android_sizes_unchanged(dev, backup)
            if ok is False:
                raise ProvisionError("还原后的校验：" + msg)
            (msgs if ok else unverified).append(msg)
            if dev.is_sim:                              # 仅模拟设备的额外核对
                ok, msg = sim_verify_android(dev, backup)
                if ok is False:
                    raise ProvisionError("还原后的校验：" + msg)
                (msgs if ok else unverified).append(msg)
                if not keep:
                    ok, msg = sim_verify_pristine(dev, backup)
                    if ok is False:
                        raise ProvisionError("还原后的校验：" + msg)
                    (msgs if ok else unverified).append(msg)
    if isinstance(j.get("restore"), dict):
        j["restore"]["unverified"] = unverified
    if unverified:
        msgs.append("【未核对】" + "；".join(unverified))
    return "；".join(msgs)


def _new_journal(dev: Device, plan: Plan) -> dict:
    d = plan.to_dict()
    for s in d["steps"]:
        s["status"] = S_PLANNED
    return {"schema": SCHEMA, "kind": plan.kind, "serial": dev.serial, "device": dev.name, "status": J_RUNNING,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"), "backup": str(dev.backup_path), "plan": d, "history": []}


def _run_steps(dev: Device, j: dict, steps: List[dict]) -> Optional[dict]:
    """依次执行 steps（journal 里的 dict），每一步前后原子更新 journal。失败抛异常；失败的那一步标 failed。"""
    for s in steps:
        if s.get("status") == S_DONE:
            continue
        s["status"] = S_RUNNING
        _journal_event(j, "%s 开始" % s["id"])
        save_journal(dev, j)
        _say("%s %s" % (s["id"], s["title"]))
        _hook("step", s["id"])
        try:
            msg = run_op(dev, j, s)
        except (Exception, KeyboardInterrupt) as e:
            s["status"] = S_FAILED
            s["error"] = "%s: %s" % (type(e).__name__, e)
            _journal_event(j, "%s 失败：%s" % (s["id"], s["error"]))
            save_journal(dev, j)
            raise
        s["status"] = S_DONE
        if msg:
            s["result"] = msg
            _say("     " + msg)
        _journal_event(j, "%s 完成" % s["id"])
        save_journal(dev, j)
        _hook("step-done", s["id"])
    return None


def manual_commands(dev: Device, steps: List[dict]) -> List[str]:
    """还没撤销的步骤的撤销命令（按撤销的顺序），给人手工执行用。"""
    out = []
    for s in reversed(steps):
        if s.get("status") in (S_PLANNED, S_UNDONE):
            continue
        for c in ((s.get("undo") or {}).get("commands") or []):
            line = _cmdline(dev.serial, c)
            if c[0] == "delete-logical-partition":
                line += "        # 在 fastbootd 里（%s reboot %s），分区存在才需要" % (FB, FB)
            if line not in out:
                out.append(line)
    return out


def _started(step: dict) -> bool:
    return step.get("status", S_PLANNED) != S_PLANNED


def _rollback_device_check(dev: Device, j: dict, steps: List[dict]) -> str:
    """回滚里、离开 fastbootd 之前：在**设备上**确认这次安装创建过的 psl_* 分区都不在了（只用 getvar，真机也能做）。
    读不到分区表就抛错——回滚不能在没看到结果的情况下报告成功。"""
    names = [(s.get("op") or {}).get("name") for s in steps
             if (s.get("op") or {}).get("op") == "create" and _started(s)]
    if not names:
        return ""
    ensure_userspace(dev.fb)
    logical = read_logical(dev.fb)
    left = sorted(n for n in names if n in logical)
    if left:
        raise ProvisionError("撤销之后 super 里还有 %s" % "、".join(left))
    return "设备上核对过：这次安装创建的 %d 个 psl_* 分区都已删除" % len(names)


def rollback(dev: Device, j: dict) -> str:
    """按 journal 把已经开始过的步骤逆序撤销（撤销动作都是幂等的），核对，journal 标 rolled-back。
    某个撤销失败、或者撤销之后核对不过 → journal 标 rollback-failed，抛 ProvisionError（code 2）。"""
    steps = (j.get("plan") or {}).get("steps") or []
    j["status"] = J_ROLLING_BACK
    _journal_event(j, "开始回滚")
    save_journal(dev, j)
    touched = any(_started(s) and s.get("commands") for s in steps)
    msgs: List[str] = []

    def failed(what: str, e: BaseException, s: Optional[dict] = None):
        j["status"] = J_ROLLBACK_FAILED
        if s is not None:
            s["undo_error"] = "%s: %s" % (type(e).__name__, e)
        _journal_event(j, "%s失败：%s: %s" % (what, type(e).__name__, e))
        save_journal(dev, j)
        cmds = manual_commands(dev, steps)
        return ProvisionError(
            "回滚在%s时失败：%s\n设备现在处于中间状态，journal 标成 rollback-failed。\n"
            "先让设备回到 bootloader 或 fastbootd，然后运行 psl restore（幂等，会接着做完），或者手工执行：\n  %s"
            % (what, e, "\n  ".join(cmds) or "（没有剩余的设备命令）"), 2)

    checked = False
    for s in reversed(steps):
        if s.get("status") in (S_PLANNED, S_UNDONE):
            continue
        undo = s.get("undo")
        if s.get("irreversible") or not undo:
            continue
        if (s.get("op") or {}).get("recheck") and not checked:
            # 这一步的撤销会离开 fastbootd：离开之前在设备上确认 psl_* 都删掉了
            checked = True
            try:
                msg = _rollback_device_check(dev, j, steps)
            except (Exception, KeyboardInterrupt) as e:
                raise failed("核对 psl_* 分区是否都已删除", e)
            if msg:
                _say("     " + msg)
                _journal_event(j, msg)
                msgs.append(msg)
        _say("撤销 %s：%s" % (s["id"], undo.get("title") or ""))
        _hook("undo", s["id"])
        try:
            msg = run_op(dev, j, undo)
        except (Exception, KeyboardInterrupt) as e:
            raise failed("撤销 %s " % s["id"], e, s)
        s["status"] = S_UNDONE
        if msg:
            _say("     " + msg)
        _journal_event(j, "已撤销 %s" % s["id"])
        save_journal(dev, j)
    # 核对
    pre = list(j.get("pre_existing_psl") or [])
    if not touched:
        msgs.append("这次安装没有发出过任何设备命令")
    elif pre:
        msgs.append("设备上原来就有 %s（不是这次安装建的），没有动它们。设备因此不是原厂状态；要清掉它们用 psl restore"
                    % "、".join(pre))
    elif dev.is_sim:                                    # 仅模拟设备的额外核对
        ok, msg = sim_verify_pristine(dev, C.load_json(dev.backup_path))
        if ok is not True:
            j["status"] = J_ROLLBACK_FAILED
            _journal_event(j, "回滚后的核对没有通过：" + msg)
            save_journal(dev, j)
            raise ProvisionError("撤销动作都执行了，但回滚后的核对没有通过：%s\n运行 psl restore 再还原一次。" % msg, 2)
        msgs.append(msg)
    j["status"] = J_ROLLED_BACK
    _journal_event(j, "回滚完成")
    save_journal(dev, j)
    return "；".join(msgs)


def execute_install(dev: Device, plan: Plan) -> dict:
    """执行安装计划。任何一步失败 → 回滚 → 抛 ProvisionError。返回 journal。"""
    if not plan.ok or not plan.steps:
        raise ProvisionError("前提检查没有通过，不执行")
    with HostLock(dev, "install"):
        old, problem = read_journal(dev)
        if problem:
            raise ProvisionError("journal.json（%s）存在但用不了：%s。不执行，也不覆盖它；只允许 psl restore"
                                 % (dev.journal_path, problem))
        if journal_unfinished(old):
            raise ProvisionError("有未完成的 journal（%s）：只允许 psl restore 或 psl install --rollback" % old.get("status"))
        if "journal_seen" in plan.data and plan.data["journal_seen"] != _journal_stamp(old):
            raise ProvisionError("生成这份计划之后 journal 变了（别的 psl install / restore 运行过）：计划已经过时，"
                                 "重新生成。没有执行任何操作")
        if old is not None:
            save_json_atomic(dev.journal_path.with_name("journal.prev.json"), old)
        j = _new_journal(dev, plan)
        steps = j["plan"]["steps"]
        main = [s for s in steps if not (s.get("op") or {}).get("post")]
        post = [s for s in steps if (s.get("op") or {}).get("post")]
        try:
            _run_steps(dev, j, main)
        except (Exception, KeyboardInterrupt) as e:
            _say("安装失败：%s" % e)
            _say("开始回滚（按相反的顺序撤销已经开始过的步骤）")
            note = rollback(dev, j)                     # 回滚失败时抛它自己的 ProvisionError（code 2）
            raise ProvisionError("安装失败：%s\n已回滚：这次安装做过的步骤都撤销了。%s" % (e, note))
        if j.get("status") != J_INSTALLED:
            raise ProvisionError("内部错误：步骤都执行完了，journal 却不是 installed")
        save_journal(dev, j)
        try:
            _run_steps(dev, j, post)
        except ProvisionError as e:
            C.warn("安装已完成，但最后的重启没有成功（%s）：手动重启即可" % e)
        return j


def rollback_needs_confirmation(j: dict) -> bool:
    """按这份 journal 回滚会不会删掉可能已经有用户数据的 psl_* 分区：安装已经完成，或者提交点（换 init_boot）
    已经开始过——那之后设备可能启动过 PSL，psl_home / psl_var* 里就可能有数据。"""
    if j.get("status") == J_INSTALLED:
        return True
    for s in (j.get("plan") or {}).get("steps") or []:
        op = s.get("op") or {}
        if op.get("op") == "flash" and str(op.get("partition", "")).startswith("init_boot") and _started(s):
            return True
    return False


def _rollback_target(dev: Device) -> Tuple[Optional[dict], str]:
    """能不能按 journal 回滚：(journal, "") 或 (None, 没有可回滚的原因)；不该回滚的情况抛 ProvisionError。"""
    j, problem = read_journal(dev)
    if problem:
        raise ProvisionError("journal.json（%s）存在但用不了：%s。没法按它回滚；用 psl restore（不依赖 journal）"
                             % (dev.journal_path, problem))
    if j is None:
        return None, "没有 journal，没有可回滚的安装"
    if j.get("status") in J_CLOSED:
        return None, "journal 的状态是 %s：已经还原过了，没有要回滚的" % j.get("status")
    if j.get("kind") != "install" or j.get("status") in J_RESTORE_STATES:
        raise ProvisionError("journal 是一次没做完的还原（%s）：重新运行 psl restore" % j.get("status"))
    if j.get("serial") != dev.serial:
        raise ProvisionError("journal 是另一台设备（%s）的" % j.get("serial"))
    return j, ""


def plan_rollback(dev: Device) -> dict:
    """psl install --rollback 的演练：只读 journal，不发任何设备命令。返回 {"ok", "message", "status",
    "needs_confirmation", "steps": [{"id", "title", "undo", "commands"}]}（撤销的顺序）。"""
    j, why = _rollback_target(dev)
    if j is None:
        return {"ok": False, "message": why, "status": None, "needs_confirmation": False, "steps": []}
    steps = []
    for s in reversed((j.get("plan") or {}).get("steps") or []):
        undo = s.get("undo")
        if s.get("status") in (S_PLANNED, S_UNDONE) or s.get("irreversible") or not undo:
            continue
        steps.append({"id": s["id"], "title": s.get("title", ""), "status": s.get("status"),
                      "undo": undo.get("title", ""), "commands": [list(c) for c in undo.get("commands") or []]})
    return {"ok": True, "message": "", "status": j.get("status"), "serial": dev.serial,
            "needs_confirmation": rollback_needs_confirmation(j), "steps": steps}


def render_rollback_plan(rp: dict) -> str:
    if not rp["ok"]:
        return rp["message"]
    L = ["PSL 回滚计划（演练：只读了 journal，没有发任何设备命令）", "journal 状态：%s" % rp["status"], "",
         "要撤销的步骤（按这个顺序）："]
    for s in rp["steps"]:
        L.append("  %-4s %s（%s）" % (s["id"], s["title"], s["status"]))
        if s["commands"]:
            for c in s["commands"]:
                L.append("         撤销：" + _cmdline(rp["serial"], c) + ("    # " + s["undo"] if s["undo"] else ""))
        else:
            L.append("         撤销：" + (s["undo"] or "无需撤销"))
    if not rp["steps"]:
        L.append("  （没有需要撤销的步骤）")
    L.append("")
    if rp["needs_confirmation"]:
        L.append("注意：这次安装已经完成或者已经换过 init_boot，设备可能启动过 PSL；回滚会删除 psl_* 分区，"
                 "psl_home / psl_var* 里的数据会丢失（不可逆）。执行要同时加 --execute 和 --yes-delete-psl-data。")
    else:
        L.append("结论：加 --execute 才会执行。")
    return "\n".join(L)


def execute_rollback(dev: Device, confirm_delete_data: bool = False) -> Tuple[bool, str]:
    """psl install --rollback --execute：按 journal 撤销。返回 (做了没有, 说明)。
    安装已经完成或提交点已经开始过时会删掉可能有数据的分区：要 confirm_delete_data=True（--yes-delete-psl-data）。"""
    with HostLock(dev, "rollback"):
        j, why = _rollback_target(dev)
        if j is None:
            return False, why
        if rollback_needs_confirmation(j) and not confirm_delete_data:
            raise ProvisionError("这次安装已经完成或者已经换过 init_boot，回滚会删除 psl_* 分区（psl_home / psl_var* 里的"
                                 "数据丢失，不可逆）：确认要加 --yes-delete-psl-data。没有执行任何操作")
        v = dev.fb.getvar_all()
        if v is None:
            raise ProvisionError("读不到设备变量：设备不在线，或者不在 bootloader / fastbootd 模式")
        if v.get("serialno") != dev.serial or v.get("unlocked") != "yes":
            raise ProvisionError("设备的序列号不对或 bootloader 是锁定的，不回滚")
        snap = v.get("snapshot-update-status")
        if snap != "none" and any((s.get("op") or {}).get("op") == "create" and _started(s)
                                  for s in (j.get("plan") or {}).get("steps") or []):
            # 和还原的第 4 项同一个理由：更新进行中删逻辑分区会把当前槽的表写到另一个槽上
            raise ProvisionError("snapshot-update-status 是 %s：Virtual A/B 更新没有合并完，这时不能删除逻辑分区，不回滚。"
                                 "先让 Android 把更新合并完；只想先让设备回到 Android：psl restore --init-boot-only"
                                 % (snap or "读不到"))
        note = rollback(dev, j)
        return True, "已按 journal 回滚。" + note


def execute_restore(dev: Device, plan: Plan) -> dict:
    """执行还原计划（不回滚：还原本身就是“往回走”，失败了重跑即可，它是幂等的）。"""
    if not plan.ok or not plan.steps:
        raise ProvisionError("前提检查没有通过，不执行")
    with HostLock(dev, "restore"):
        j, problem = read_journal(dev)
        note = ""
        if problem:                                     # 还原不依赖 journal：坏文件改名留底，不删
            aside = dev.journal_path.with_name("journal.corrupt-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
            os.replace(str(dev.journal_path), str(aside))
            note = "原来的 journal.json 用不了（%s），已改名为 %s" % (problem, aside.name)
            C.warn(note)
        if j is None:
            j = {"schema": SCHEMA, "kind": "restore", "serial": dev.serial, "device": dev.name,
                 "created": time.strftime("%Y-%m-%d %H:%M:%S"), "backup": str(dev.backup_path), "history": []}
        d = plan.to_dict()
        for s in d["steps"]:
            s["status"] = S_PLANNED
        j["restore"] = d
        j["status"] = J_RESTORING
        _journal_event(j, "开始还原" + ("（%s）" % note if note else ""))
        save_journal(dev, j)
        want = J_RESTORE_PARTIAL if plan.data.get("init_boot_only") else J_RESTORED
        try:
            _run_steps(dev, j, d["steps"])
        except (Exception, KeyboardInterrupt) as e:
            if j.get("status") != want:
                j["status"] = J_RESTORE_FAILED
                save_journal(dev, j)
            raise ProvisionError("还原没有做完：%s\n让设备回到 bootloader 或 fastbootd 之后重新运行 psl restore（幂等）。" % e, 2)
        if j.get("status") != want:
            raise ProvisionError("内部错误：还原的步骤都执行完了，journal 却不是 %s" % want)
        _journal_event(j, "还原完成" if want == J_RESTORED else "init_boot 已刷回（psl_* 还在）")
        save_journal(dev, j)
        return j


# ---------------------------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------------------------
def _resolve_device(args, execute: bool) -> Optional[Device]:
    """--device sim:<名字或目录> → 模拟设备；其它 → 真机，先过闸门。闸门不通过时打印原因并返回 None。"""
    spec = getattr(args, "device", None)
    wait = getattr(args, "wait_timeout", None)
    if not spec:
        raise ProvisionError("要指定设备：--device sim:<名字>（模拟设备，先 psl simdev create）。"
                             "真机（--device real）在阶段 0 确认之前一律拒绝")
    if spec.startswith("sim:"):
        if getattr(args, "real_device", False):
            raise ProvisionError("--real-device 不能和模拟设备一起用")
        return open_sim_device(spec[4:], wait_timeout=wait if wait else 15.0)
    serial = getattr(args, "serial", None)
    isatty = bool(sys.stdin and sys.stdin.isatty())
    ok, reasons = gate_real_device(UNLOCK_FILE, serial, getattr(args, "real_device", False), isatty, None,
                                   REAL_DEVICE_STAGE0_DONE, execute=execute)
    typed_only = execute and reasons == ["还没有在终端里再输入一次序列号"]
    if typed_only:
        print("即将对真机执行。再输入一次设备序列号确认：", end="", file=sys.stderr, flush=True)
        typed = sys.stdin.readline()
        ok, reasons = gate_real_device(UNLOCK_FILE, serial, True, isatty, typed, REAL_DEVICE_STAGE0_DONE,
                                       execute=execute)
    if not ok:
        print("拒绝操作真机（没有启动 %s，没有执行任何操作）：" % FB, file=sys.stderr)
        for r in reasons:
            print("  - " + r, file=sys.stderr)
        print("今天可以做的：在模拟设备上演练（psl simdev create，然后 psl install --device sim:<名字>）。",
              file=sys.stderr)
        return None
    # 真机重启进 fastbootd（recovery）要多久不知道：默认等 5 分钟
    return _open_real_device(serial, wait if wait else 300.0)


def _opts(args, names) -> dict:
    return dict((n, getattr(args, n, None)) for n in names)


INSTALL_OPTS = ("kit", "rootfs", "init_boot", "var_image", "home_image", "meta_image", "root_mode", "vbmeta",
                "no_reboot", "reinstall", "skip_battery_check", "vbmeta_digest", "init_boot_unverified")
RESTORE_OPTS = ("kit", "keep_data", "no_reboot", "vbmeta_digest", "kit_unverified", "init_boot_only", "flash_vbmeta")


def _emit(plan_or_list, as_json: bool, executing: bool = False, already: str = "") -> None:
    plans = plan_or_list if isinstance(plan_or_list, list) else [plan_or_list]
    if as_json:
        obj = [p.to_dict() for p in plans]
        print(json.dumps(obj[0] if len(obj) == 1 else obj, indent=2, ensure_ascii=False))
    else:
        print("\n\n".join(render_plan(p, executing, already) for p in plans))
    sys.stdout.flush()


def cmd_install(args) -> int:
    execute = bool(args.execute)
    dev = _resolve_device(args, execute)
    if dev is None:
        return GATE_EXIT
    if args.rollback:
        if not execute:                                 # 演练：只读 journal，不发任何设备命令
            rp = plan_rollback(dev)
            print(json.dumps(rp, indent=2, ensure_ascii=False) if args.json else render_rollback_plan(rp))
            return 0
        _did, msg = execute_rollback(dev, confirm_delete_data=bool(args.yes_delete_psl_data))
        print(msg)
        return 0
    opts = _opts(args, INSTALL_OPTS)
    if args.reinstall:
        return _reinstall(dev, args, opts)
    plan, _ctx = plan_install(dev, opts)
    _emit(plan, args.json, execute and plan.ok)
    if not plan.ok:
        return 1
    if not execute:
        return 0
    execute_install(dev, plan)
    print("安装完成：journal 状态 installed（%s）。要回到原厂状态：psl restore --device %s" % (
        dev.journal_path, args.device))
    return 0


def _reinstall(dev: Device, args, opts: dict) -> int:
    """--reinstall = 先还原（删除 psl_* 分区，需要 --yes-delete-psl-data）再安装。
    还原是不可逆的（删数据），所以执行之前先把**安装**的前提检查也跑一遍：任何一项不过就什么都不做。"""
    ropts = {"kit": opts.get("kit"), "keep_data": False, "no_reboot": True,
             "vbmeta_digest": opts.get("vbmeta_digest"), "kit_unverified": False}
    rplan, _ = plan_restore(dev, ropts)
    iplan, _ = plan_install(dev, opts)                  # reinstall=True：容忍“已经装着”的那几项，其余照查
    if not args.execute:
        _emit([rplan, iplan], args.json)
        return 0 if (rplan.ok and iplan.ok) else 1
    if not (rplan.ok and iplan.ok):
        _emit([rplan, iplan], args.json)
        print("--reinstall：还原或安装的前提检查没有通过，什么都没有做（现有的 psl_* 分区没有动）。", file=sys.stderr)
        return 1
    if not args.yes_delete_psl_data:
        _emit(rplan, args.json)
        print("--reinstall 会删除现有的 psl_* 分区（数据丢失，不可逆）：确认要加 --yes-delete-psl-data。没有执行任何操作。",
              file=sys.stderr)
        return 1
    _emit(rplan, args.json, True)
    execute_restore(dev, rplan)
    iopts = dict(opts, reinstall=False)
    iplan, _ = plan_install(dev, iopts)
    done = "--reinstall 的还原已经执行：原厂 init_boot 已刷回、psl_* 分区已删除（数据已经没有了）；设备现在是还原后的状态。"
    _emit(iplan, args.json, iplan.ok, "" if iplan.ok else done)
    if not iplan.ok:
        print(done + "之后的安装没有执行。", file=sys.stderr)
        return 1
    execute_install(dev, iplan)
    print("重新安装完成：journal 状态 installed（%s）。" % dev.journal_path)
    return 0


def cmd_restore(args) -> int:
    execute = bool(args.execute)
    dev = _resolve_device(args, execute)
    if dev is None:
        return GATE_EXIT
    plan, _ctx = plan_restore(dev, _opts(args, RESTORE_OPTS))
    deletes = any(s.irreversible for s in plan.steps)
    if execute and plan.ok and deletes and not args.yes_delete_psl_data:
        _emit(plan, args.json)
        print("还原会删除 psl_* 分区（上面标“不可逆”的步骤，分区里的数据丢失）：确认要加 --yes-delete-psl-data。"
              "没有执行任何操作。", file=sys.stderr)
        return 1
    _emit(plan, args.json, execute and plan.ok)
    if not plan.ok:
        return 1
    if not execute:
        return 0
    j = execute_restore(dev, plan)
    slot = plan.data.get("target_slot")
    if args.init_boot_only:
        print("只刷回了槽 %s 的原厂 init_boot（--init-boot-only）；psl_* 分区还在，journal 状态 restore-partial。"
              "等 snapshot-update-status 回到 none 之后再运行 psl restore 删除它们。" % slot)
    else:
        print("还原完成：槽 %s 的原厂 init_boot 已刷回，%s；journal 状态 restored。bootloader 仍是解锁状态（本工具不会锁定它）。" % (
            slot, "保留了 %s，其余 psl_* 已删除" % "、".join(PSL_DATA) if args.keep_data else "psl_* 分区已删除"))
    unverified = (j.get("restore") or {}).get("unverified") or []
    if unverified:
        print("没有在设备上核对的项目（不是通过，也不是失败）：")
        for u in unverified:
            print("  - " + u)
    return 0


def _common_args(q) -> None:
    q.add_argument("--device", metavar="sim:<名字>|real",
                   help="sim:<名字>（out/simdev/<名字>）或 sim:<目录>；真机在阶段 0 确认之前一律拒绝")
    q.add_argument("--kit", metavar="目录", help="原厂恢复包（init_boot.img、vbmeta.img）；模拟设备默认用它自带的 stock-kit")
    q.add_argument("--execute", action="store_true", help="真的执行（默认只生成并打印计划）；只对模拟设备")
    q.add_argument("--json", action="store_true", help="计划以 JSON 输出")
    q.add_argument("--no-reboot", action="store_true", help="做完不重启进系统")
    q.add_argument("--vbmeta-digest", metavar="HEX",
                   help="设备锁定且正常启动时 Android 属性 ro.boot.vbmeta.digest 的值（设备不支持 fetch 时的证据；"
                        "模拟设备：psl simdev info 里的“恢复包的 vbmeta digest”）")
    q.add_argument("--yes-delete-psl-data", action="store_true",
                   help="确认删除 psl_* 分区（数据丢失，不可逆）；还原、--reinstall、对已完成的安装 --rollback 执行时需要")
    q.add_argument("--real-device", action="store_true", help="真机闸门的一部分（阶段 0 确认之前无效）")
    q.add_argument("--serial", metavar="序列号", help="真机的序列号（与 --real-device 一起）")
    q.add_argument("--wait-timeout", type=float, metavar="秒",
                   help="重启后等设备进入目标模式的时间（模拟设备默认 15，真机默认 300）")


def register(sub) -> None:
    p = sub.add_parser("install", help="把 PSL 装进设备（默认只演练；只在模拟设备上验证过，真机一律拒绝）",
                       description="生成并打印安装计划（前提检查、每一步的命令和撤销动作）。--execute 才执行，"
                                   "而且只对模拟设备（psl simdev create）。见 provision/DESIGN.md。")
    _common_args(p)
    p.add_argument("--rootfs", metavar="文件", help="根文件系统镜像（默认 stageA 的 ext4；--root-mode ro 时是 erofs）")
    p.add_argument("--init-boot", metavar="文件",
                   help="PSL 的 init_boot 镜像（默认 stageA out/local-only/init_boot.psl.img；模拟设备默认生成对应的假镜像）")
    p.add_argument("--var-image", metavar="文件", help="psl_var0 的 4 KiB 块 ext4 镜像（默认生成空白镜像：宿主的 e2fsprogs，不行时 Builder VM；PSL_PROVISION_MKFS=host|builder|docker 可指定）")
    p.add_argument("--home-image", metavar="文件", help="psl_home 的 4 KiB 块 ext4 镜像（默认同上）")
    p.add_argument("--meta-image", metavar="文件", help="psl_meta 的 4 KiB 块 ext4 镜像（默认同上）")
    p.add_argument("--root-mode", choices=("rw", "ro"), default="rw", help="rw = 可写 ext4 根（默认）；ro = erofs 只读根")
    p.add_argument("--vbmeta", choices=("keep", "disable-verification"), default="keep",
                   help="keep = 不碰 vbmeta（默认）；disable-verification = 另外写入 flags=2 的副本")
    p.add_argument("--reinstall", action="store_true", help="已经装过：先还原再安装")
    p.add_argument("--rollback", action="store_true",
                   help="按 journal 撤销一次没做完（或已完成）的安装。默认只打印要撤销的步骤；--execute 才执行")
    p.add_argument("--skip-battery-check", action="store_true", help="读不到电量时跳过电量检查（只对模拟设备有效）")
    p.add_argument("--init-boot-unverified", action="store_true",
                   help="核对不了 init_boot 里的原厂 ramdisk 时放行（只对模拟设备有效）")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("restore", help="还原：刷回原厂 init_boot、删除 psl_* 分区（默认只演练；真机一律拒绝）",
                       description="生成并打印还原计划。幂等，不依赖 journal（只要有原厂恢复包）。--execute 才执行，"
                                   "而且只对模拟设备。见 provision/DESIGN.md。")
    _common_args(p)
    p.add_argument("--keep-data", action="store_true", help="保留 psl_home 和 psl_var*，只删根分区和 psl_meta")
    p.add_argument("--init-boot-only", action="store_true",
                   help="只刷回原厂 init_boot，不删任何分区（Virtual A/B 更新没有合并完时只能这样；之后再运行一次完整的还原）")
    p.add_argument("--flash-vbmeta", action="store_true",
                   help="没有安装记录、也读不回分区时仍然刷回原厂 vbmeta（默认不刷）")
    p.add_argument("--kit-unverified-i-accept", dest="kit_unverified", action="store_true",
                   help="没有 backup.json 也没有 --vbmeta-digest 时放行（只对模拟设备有效）")
    p.set_defaults(func=cmd_restore)
