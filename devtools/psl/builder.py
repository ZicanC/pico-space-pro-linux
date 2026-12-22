"""psl builder init|start|stop|status|rebuild|shell|lock|build|verify|handoff|compare：Builder VM（里程碑 M5.7）。

Mac 上用原生 QEMU（Homebrew，-accel hvf -cpu host）运行一台 Arch Linux ARM 虚拟机，专门做 Linux 构建，整个流程不用 Docker：
  psl builder init [--cpus N] [--mem MB]   第一次初始化：校验基础镜像，造磁盘，在虚拟机里解包、按锁装工具链（之后关机）
  psl builder start | stop | status         启动（后台，SSH 就绪才返回）/ 关机 / 状态（磁盘占用、缓存、锁）
  psl builder shell [命令…]                 SSH 进虚拟机（用户 psl）；带命令时执行后返回
  psl builder rebuild [--refetch]           删掉根盘和缓存盘，从固定输入重新初始化（--refetch 连下载的输入也重下）
  psl builder lock                          联网解析 packages.txt，重写 packages.lock（会重建虚拟机）
  psl builder build <配方目录> [--ccache]   在虚拟机里按基础仓库的流程构建一个包，导出到 export/（带版本、sha256 的清单）
  psl builder verify <包或清单>             核对导出的包：sha256、.PKGINFO 里的名字和版本
  psl builder handoff <包或清单>            启动设备虚拟机（桌面测试镜像，snapshot=on），校验后 pacman -U 安装并检查文件
  psl builder compare <包A> <包B>           比较两个包：成员清单、各文件 sha256、.PKGINFO/.BUILDINFO
  psl builder sdk-run [选项] -- 命令…       （M5.8）在 SDK 根上的一次性 chroot 里运行命令：run_in_sdk 的等价物
  psl builder compare-image <A> <B>         （M5.8）比较两个 ext4 镜像的文件树（元数据、sha256、capability）
SDK 根（M5.8）：psl-sdk 镜像在虚拟机里的等价物（psl sdk build 默认生成它，见 sdk/README.md）；psl repo build、psl pkg build
和 compositor/、desktop/ 的构建经 sdk_run() 在它上面的一次性 chroot 里运行（PSL_BUILD_BACKEND=docker 换回容器）。

固定输入（devtools/builder/，进仓库）：base.json（基础镜像的 URL、大小、sha256、签名文件的 sha256、签名密钥指纹）、
archlinuxarm-build-key.asc（Arch Linux ARM 构建密钥的公钥）、packages.txt（要装的包）、packages.lock（实际装上的每个包的
版本、文件名、sha256）。Arch Linux ARM 没有官方的历史快照，所以锁里的包文件下载后留在本机的输入目录（cache/pkgs/），
rebuild 不删；镜像站换了版本之后，只有本机还留着这些文件时才能从同一份锁重建（见 devtools/docs/builder-vm.md）。

目录（WORK/builder/，可以用 PSL_BUILDER_DIR 换位置）：
  cache/dl/  基础镜像和签名    cache/pkgs/  锁定的包文件（固定输入，rebuild 保留）   cache/boot/  引导用的内核和 initramfs
  disks/root.img  根盘   disks/cache.img  缓存盘（pacman 包缓存、ccache、源码缓存；重启后复用，rebuild 清空）
  state/  SSH 密钥、内核、初始化记录   run/  进程号、QMP、串口日志   jobs/  构建输入（只读共享）
  out/  虚拟机可写的共享（构建结果）   export/  导出的包和清单   handoff/  设备虚拟机的共享目录

共享目录（virtio-9p，security_model=none，客体用户 psl 的 uid 等于宿主用户，不需要映射）：
  pslsrc → WORK（只读，/psl/src）  psljobs → jobs/（只读，/psl/jobs）  pslout → out/（可写，/psl/out）
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from psl import common as C

SPEC = C.DEVTOOLS / "builder"                  # 进仓库的固定输入和客体脚本
BASE_PIN = SPEC / "base.json"
PACKAGES_TXT = SPEC / "packages.txt"
PACKAGES_LOCK = SPEC / "packages.lock"
LOCK_FORMAT = "psl-builder-lock/1"
QEMU = os.environ.get("PSL_QEMU") or shutil.which("qemu-system-aarch64") or "/opt/homebrew/bin/qemu-system-aarch64"
E2FS_SBIN = Path(os.environ.get("PSL_E2FS_SBIN") or "/opt/homebrew/opt/e2fsprogs/sbin")
HOSTNAME = "psl-builder"
DEFAULT_CPUS = 4
DEFAULT_MEM = 4096
ROOT_SIZE = "48G"
CACHE_SIZE = "32G"
INIT_TIMEOUT = 3 * 3600
BUILD_ENV_LINE = "BUILDENV=(!distcc !color !ccache check !sign)"


def builder_dir() -> Path:
    if os.environ.get("PSL_BUILDER_DIR"):
        return Path(os.environ["PSL_BUILDER_DIR"]).expanduser().resolve()
    if (C.WORK / ".git").exists():
        C.die("WORK 指向源码检出（%s）：经 tools/workspace.py psl … 运行，或设 PSL_WORK / PSL_BUILDER_DIR" % C.WORK)
    return C.WORK / "builder"


class Paths:
    """Builder VM 在宿主上的全部位置。"""

    def __init__(self, base: Optional[Path] = None):
        self.base = Path(base) if base else builder_dir()
        b = self.base
        self.dl = b / "cache" / "dl"
        self.pkgs = b / "cache" / "pkgs"
        self.boot_cache = b / "cache" / "boot"
        self.disks = b / "disks"
        self.root_img = self.disks / "root.img"
        self.cache_img = self.disks / "cache.img"
        self.seed_img = self.disks / "seed.img"
        self.state = b / "state"
        self.ssh_key = self.state / "ssh" / "id_ed25519"
        self.known_hosts = self.state / "ssh" / "known_hosts"
        self.kernel = self.state / "boot" / "Image"
        self.info = self.state / "builder.json"
        self.run = b / "run"
        self.pidfile = self.run / "qemu.pid"
        self.runinfo = self.run / "run.json"
        self.serial = self.run / "serial.log"
        self.jobs = b / "jobs"
        self.out = b / "out"
        self.provision = self.out / "provision"
        self.export = b / "export"
        self.handoff = b / "handoff"

    def qmp(self) -> Path:
        p = self.run / "qmp.sock"
        if len(str(p)) > 100:                       # macOS 的 UNIX 套接字路径上限 104 字节
            p = Path("/tmp") / ("psl-builder-%d-%s.sock" % (os.getuid(), hashlib.sha256(str(self.base).encode()).hexdigest()[:8]))
        return p


# ================================================================ 固定输入：基础镜像
def load_pin(path: Path = BASE_PIN) -> Dict[str, object]:
    d = json.loads(path.read_text(encoding="utf-8"))
    for k in ("url", "file", "size", "sha256", "sig_sha256", "key_file", "key_fingerprint", "mirror"):
        if not d.get(k):
            C.die("%s 缺少 %s" % (C.rel(path), k))
    if not re.fullmatch(r"[0-9a-f]{64}", str(d["sha256"])) or not re.fullmatch(r"[0-9A-F]{40}", str(d["key_fingerprint"])):
        C.die("%s：sha256 或密钥指纹格式不对" % C.rel(path))
    return d


def gpgv_bin() -> str:
    for c in (shutil.which("gpgv"), "/opt/homebrew/bin/gpgv", "/usr/local/bin/gpgv"):
        if c and os.access(c, os.X_OK):
            return c
    C.die("没有 gpgv（brew install gnupg）：基础镜像的签名要用 Arch Linux ARM 的构建密钥核对")
    return ""


def gpg_bin() -> str:
    g = gpgv_bin()
    cand = str(Path(g).with_name("gpg"))
    return cand if os.access(cand, os.X_OK) else (shutil.which("gpg") or "gpg")


def parse_validsig(status: str) -> List[str]:
    """gpgv --status-fd 的输出 → 有效签名的主密钥指纹（VALIDSIG 第 10 个字段；没有时用签名密钥指纹）。"""
    out = []
    for line in status.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "[GNUPG:]" and parts[1] == "VALIDSIG":
            out.append((parts[11] if len(parts) >= 12 else parts[2]).upper())
    return out


def verify_signature(data: Path, sig: Path, key_asc: Path, fingerprint: str) -> str:
    """用仓库里的公钥（只信指纹对得上的那把）核对分离签名。返回签名的主密钥指纹。"""
    with tempfile.TemporaryDirectory(prefix="psl-gpg-") as home:
        keyring = Path(home) / "key.gpg"
        env = dict(os.environ, GNUPGHOME=home, LANG="C", LC_ALL="C")
        cp = subprocess.run([gpg_bin(), "--batch", "--yes", "--dearmor", "-o", str(keyring), str(key_asc)],
                            env=env, capture_output=True, text=True)
        if cp.returncode:
            C.die("公钥 %s 转换失败：%s" % (key_asc, cp.stderr.strip()[-500:]))
        cp = subprocess.run([gpgv_bin(), "--keyring", str(keyring), "--status-fd", "1", str(sig), str(data)],
                            env=env, capture_output=True, text=True)
    fprs = parse_validsig(cp.stdout)
    if cp.returncode or not fprs:
        C.die("签名核对失败（%s）：%s" % (sig.name, (cp.stderr or cp.stdout).strip()[-800:]))
    if fingerprint.upper() not in fprs:
        C.die("签名来自 %s，不是 base.json 固定的 %s" % (", ".join(fprs), fingerprint))
    return fingerprint.upper()


def download(url: str, dest: Path, sha256: Optional[str] = None, size: Optional[int] = None) -> str:
    """下载到 dest（先写 .part），返回 sha256；给了 sha256/size 时不符就删掉并报错。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    n = 0
    C.info("下载 %s" % url)
    req = urllib.request.Request(url, headers={"User-Agent": "psl-builder"})
    with urllib.request.urlopen(req, timeout=60) as r, open(str(part), "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            f.write(chunk)
            n += len(chunk)
    got = h.hexdigest()
    if (sha256 and got != sha256) or (size is not None and n != int(size)):
        part.unlink()
        C.die("%s 与固定值不符：sha256 %s（应为 %s），%d 字节（应为 %s）" % (url, got, sha256, n, size))
    part.replace(dest)
    return got


def ensure_base(p: Paths, pin: Dict[str, object], update_pin: bool = False) -> Path:
    """基础镜像：缓存里有就核对，没有就下载；sha256 对 base.json，签名对构建密钥。--update-pin 时接受上游的新文件并改写 base.json。"""
    tar = p.dl / str(pin["file"])
    sig = p.dl / (str(pin["file"]) + ".sig")
    key = SPEC / str(pin["key_file"])
    if update_pin:
        for f in (tar, sig):
            if f.exists():
                f.rename(f.with_name(f.name + ".old"))
    if not sig.is_file():
        download(str(pin["url"]) + ".sig", sig, None if update_pin else str(pin["sig_sha256"]))
    if not tar.is_file():
        download(str(pin["url"]), tar, None if update_pin else str(pin["sha256"]), None if update_pin else int(pin["size"]))  # type: ignore[arg-type]
    t0 = time.time()
    got = C.sha256_file(tar)
    sig_sha = C.sha256_file(sig)
    verify_signature(tar, sig, key, str(pin["key_fingerprint"]))
    if update_pin:
        new = dict(pin, sha256=got, sig_sha256=sig_sha, size=tar.stat().st_size)
        new["signed"] = time.strftime("%Y-%m-%d", time.gmtime(tar.stat().st_mtime))
        new.pop("last_modified", None)
        for dest in filter(None, (BASE_PIN, checkout_copy(BASE_PIN))):
            C.write_text(dest, json.dumps(new, indent=1, ensure_ascii=False) + "\n")
        C.warn("base.json 已更新为 %s…：packages.lock 随之过期，运行 psl builder lock" % got[:16])
        return tar
    if got != pin["sha256"] or sig_sha != pin["sig_sha256"]:
        C.die("缓存里的基础镜像与 base.json 不符（sha256 %s…，签名 %s…）。上游换了新文件时：psl builder init --update-pin"
              % (got[:16], sig_sha[:16]))
    C.info("基础镜像 %s：sha256 与 base.json 一致，签名来自 %s（%.1fs）" % (tar.name, pin["key_fingerprint"], time.time() - t0))
    return tar


# ================================================================ 固定输入：软件包锁
def requested_packages(text: str) -> List[str]:
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            if not re.fullmatch(r"[A-Za-z0-9@._+-]+", line):
                C.die("packages.txt 里的包名不合规：%r" % line)
            out.append(line)
    return out


def requested_hash(text: str) -> str:
    return hashlib.sha256(("\n".join(sorted(requested_packages(text))) + "\n").encode()).hexdigest()


class LockEntry:
    __slots__ = ("kind", "repo", "name", "version", "file", "sha256")

    def __init__(self, kind: str, repo: str, name: str, version: str, file: str, sha256: str):
        self.kind, self.repo, self.name, self.version, self.file, self.sha256 = kind, repo, name, version, file, sha256

    def line(self) -> str:
        return " ".join((self.kind, self.repo, self.name, self.version, self.file, self.sha256))


class Lock:
    def __init__(self, base_sha: str, req_hash: str, entries: Sequence[LockEntry]):
        self.base_sha, self.req_hash, self.entries = base_sha, req_hash, list(entries)

    def files(self) -> List[LockEntry]:
        return [e for e in self.entries if e.kind == "P"]

    def installed(self) -> Dict[str, str]:
        return {e.name: e.version for e in self.entries}

    def text(self) -> str:
        head = ["# psl builder：Builder VM 的软件包锁（psl builder lock 生成，不要手改；格式见 psl/builder.py）",
                "# P 仓库 名字 版本 文件 sha256 = 从镜像站下载的包；T - 名字 版本 - - = 基础镜像里原有的版本",
                "V " + LOCK_FORMAT, "B " + self.base_sha, "W " + self.req_hash]
        body = [e.line() for e in sorted(self.entries, key=lambda e: e.name)]
        return "\n".join(head + body) + "\n"

    def digest(self) -> str:
        return hashlib.sha256(self.text().encode()).hexdigest()


def parse_lock(text: str, where: str = "packages.lock") -> Lock:
    base = req = ""
    version = None
    entries: List[LockEntry] = []
    seen = set()
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        f = line.split()
        if f[0] == "V":
            version = f[1] if len(f) > 1 else ""
        elif f[0] == "B" and len(f) == 2:
            base = f[1]
        elif f[0] == "W" and len(f) == 2:
            req = f[1]
        elif f[0] in ("P", "T") and len(f) == 6:
            kind, repo, name, ver, fname, sha = f
            if name in seen:
                C.die("%s:%d 重复的包 %s" % (where, n, name))
            seen.add(name)
            if kind == "P":
                if not re.fullmatch(r"[0-9a-f]{64}", sha) or "/" in fname or not fname.startswith(name + "-" + ver + "-") \
                        or not re.search(r"\.pkg\.tar\.(xz|zst|gz)$", fname) or repo in ("-", ""):
                    C.die("%s:%d 不合规的 P 行：%s" % (where, n, line))
            entries.append(LockEntry(kind, repo, name, ver, fname, sha))
        else:
            C.die("%s:%d 看不懂的行：%s" % (where, n, line))
    if version != LOCK_FORMAT:
        C.die("%s 的格式不是 %s（%s）" % (where, LOCK_FORMAT, version))
    if not base or not req or not entries:
        C.die("%s 不完整（缺 B、W 或包）" % where)
    return Lock(base, req, entries)


def load_lock(pin: Dict[str, object], path: Path = PACKAGES_LOCK) -> Lock:
    if not path.is_file():
        C.die("没有 %s：先运行 psl builder lock（联网解析一次 packages.txt）" % C.rel(path))
    lock = parse_lock(path.read_text(encoding="utf-8"), C.rel(path))
    if lock.base_sha != pin["sha256"]:
        C.die("packages.lock 是按另一个基础镜像（%s…）解析的：运行 psl builder lock" % lock.base_sha[:16])
    if lock.req_hash != requested_hash(PACKAGES_TXT.read_text(encoding="utf-8")):
        C.die("packages.txt 改过了，packages.lock 过期：运行 psl builder lock")
    return lock


def ensure_pkgs(p: Paths, pin: Dict[str, object], lock: Lock) -> Tuple[int, int]:
    """锁定的包文件放进本机的输入目录：有就核对 sha256，没有就按文件名从镜像站下载。返回 (已有, 新下载)。"""
    p.pkgs.mkdir(parents=True, exist_ok=True)
    have = fetched = 0
    for e in lock.files():
        dest = p.pkgs / e.file
        if dest.is_file():
            if C.sha256_file(dest) == e.sha256:
                have += 1
                continue
            C.warn("%s 的 sha256 不对，重新下载" % e.file)
            dest.unlink()
        url = "%s/aarch64/%s/%s" % (str(pin["mirror"]).rstrip("/"), e.repo, e.file)
        try:
            download(url, dest, e.sha256)
        except (OSError, ValueError) as ex:
            C.die("锁定的包 %s 下载不到（%s）：镜像站可能已经换成新版本。Arch Linux ARM 没有历史快照，"
                  "只能用留在 %s 的文件，或运行 psl builder lock 换成新的锁" % (e.file, ex, C.rel(p.pkgs)))
        fetched += 1
    return have, fetched


# ================================================================ 引导 initramfs（宿主直接从 tar 写 cpio，不解包到 macOS 文件系统）
BOOT_KEEP = ("etc/", "usr/bin/", "usr/lib/")
BOOT_DROP = ("usr/lib/firmware/", "usr/lib/modules/", "usr/lib/python", "usr/lib/gconv/", "usr/lib/perl5/")
BOOT_TOPLINKS = ("bin", "sbin", "lib", "lib64")


def boot_member_wanted(name: str) -> bool:
    if name in BOOT_TOPLINKS:
        return True
    if not name.startswith(BOOT_KEEP) or name.startswith(BOOT_DROP):
        return False
    return not name.endswith(".a")


def norm_name(name: str) -> str:
    while name.startswith("./"):
        name = name[2:]
    return name.rstrip("/")


class CpioWriter:
    """newc 格式（内核 initramfs）。属主、权限、设备节点都写在头里，宿主不需要 root；硬链接按内核的规则
    （同一个 inode 号、nlink>=2，后出现的那份长度为 0）。父目录缺了先补。"""

    def __init__(self, f):
        self.f = f
        self.ino = 1000
        self.dirs = {""}
        self.inodes: Dict[str, int] = {}
        self.count = 0

    def _entry(self, name: str, mode: int, uid: int, gid: int, mtime: int, data: bytes = b"",
               nlink: int = 1, ino: Optional[int] = None, rdev: Tuple[int, int] = (0, 0), size: Optional[int] = None):
        if ino is None:
            self.ino += 1
            ino = self.ino
        nb = name.encode() + b"\0"
        length = len(data) if size is None else size
        hdr = "070701" + "".join("%08X" % v for v in (ino, mode, uid, gid, nlink, mtime & 0xFFFFFFFF, length, 0, 0,
                                                      rdev[0], rdev[1], len(nb), 0))
        self.f.write(hdr.encode() + nb)
        self.f.write(b"\0" * ((4 - (110 + len(nb)) % 4) % 4))
        self.count += 1
        return ino, length

    def _pad(self, n: int):
        self.f.write(b"\0" * ((4 - n % 4) % 4))

    def parents(self, name: str, mtime: int = 0):
        parts = name.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            d = "/".join(parts[:i])
            if d not in self.dirs:
                self.dir(d, 0o755, 0, 0, mtime)

    def dir(self, name: str, perm: int, uid: int, gid: int, mtime: int):
        if name in self.dirs:
            return
        self.parents(name, mtime)
        self._entry(name, stat.S_IFDIR | perm, uid, gid, mtime, nlink=2)
        self.dirs.add(name)

    def file(self, name: str, perm: int, uid: int, gid: int, mtime: int, data: bytes):
        self.parents(name, mtime)
        ino, n = self._entry(name, stat.S_IFREG | perm, uid, gid, mtime, nlink=2, size=len(data))
        self.inodes[name] = ino
        self.f.write(data)
        self._pad(n)

    def hardlink(self, name: str, target: str, perm: int, uid: int, gid: int, mtime: int) -> bool:
        ino = self.inodes.get(target)
        if ino is None:
            return False
        self.parents(name, mtime)
        self._entry(name, stat.S_IFREG | perm, uid, gid, mtime, nlink=2, ino=ino, size=0)
        return True

    def symlink(self, name: str, target: str, uid: int, gid: int, mtime: int):
        self.parents(name, mtime)
        data = target.encode()
        _, n = self._entry(name, stat.S_IFLNK | 0o777, uid, gid, mtime, data=data)
        self.f.write(data)
        self._pad(n)

    def node(self, name: str, kind: int, perm: int, major: int, minor: int):
        self.parents(name)
        self._entry(name, kind | perm, 0, 0, 0, rdev=(major, minor))

    def trailer(self):
        self._entry("TRAILER!!!", 0, 0, 0, 0, nlink=1, ino=0)
        self._pad(self.f.tell())


def bootstrap_cpio(tar_path: Path, init_script: bytes, dest: Path) -> Dict[str, int]:
    """基础镜像 → 引导 initramfs：程序和库（不含固件、内核模块、静态库），/init = stage1-init，/dev/console。"""
    stats = {"members": 0, "skipped_links": 0, "bytes": 0}
    tmp = dest.with_name(dest.name + ".part")
    with tarfile.open(str(tar_path), "r|gz") as t, open(str(tmp), "wb") as f:
        w = CpioWriter(f)
        for d in ("dev", "proc", "sys", "run", "tmp", "root", "seed", "new", "mnt"):
            w.dir(d, 0o1777 if d == "tmp" else 0o755, 0, 0, 0)
        w.node("dev/console", stat.S_IFCHR, 0o600, 5, 1)
        w.node("dev/null", stat.S_IFCHR, 0o666, 1, 3)
        for m in t:
            name = norm_name(m.name)
            if not name or not boot_member_wanted(name):
                continue
            mt = int(m.mtime)
            perm = m.mode & 0o7777
            if m.isdir():
                w.dir(name, perm, m.uid, m.gid, mt)
            elif m.issym():
                w.symlink(name, m.linkname, m.uid, m.gid, mt)
            elif m.islnk():
                if not w.hardlink(name, norm_name(m.linkname), perm, m.uid, m.gid, mt):
                    stats["skipped_links"] += 1
                    continue
            elif m.isreg():
                fo = t.extractfile(m)
                data = fo.read() if fo else b""
                w.file(name, perm, m.uid, m.gid, mt, data)
                stats["bytes"] += len(data)
            else:
                continue
            stats["members"] += 1
        w.file("init", 0o755, 0, 0, 0, init_script)
        w.trailer()
    tmp.replace(dest)
    return stats


def extract_member(tar_path: Path, member: str, dest: Path) -> int:
    with tarfile.open(str(tar_path), "r|gz") as t:
        for m in t:
            if norm_name(m.name) == member and m.isreg():
                fo = t.extractfile(m)
                tmp = dest.with_name(dest.name + ".part")
                with open(str(tmp), "wb") as out:
                    shutil.copyfileobj(fo, out, 1 << 20)  # type: ignore[arg-type]
                tmp.replace(dest)
                return m.size
    C.die("%s 里没有 %s" % (tar_path.name, member))
    return 0


def ensure_bootstrap(p: Paths, tar: Path, pin: Dict[str, object]) -> Tuple[Path, Path]:
    """引导内核（基础镜像里的 boot/Image）和引导 initramfs：按基础镜像和 stage1-init 的哈希缓存。"""
    init = (SPEC / "guest" / "stage1-init").read_bytes()
    key = hashlib.sha256(str(pin["sha256"]).encode() + init + b"cpio/2").hexdigest()[:16]
    d = p.boot_cache / key
    kernel, initrd = d / "Image", d / "bootstrap.cpio"
    if kernel.is_file() and initrd.is_file():
        return kernel, initrd
    shutil.rmtree(str(p.boot_cache), ignore_errors=True)
    d.mkdir(parents=True)
    t0 = time.time()
    extract_member(tar, "boot/Image", kernel)
    st = bootstrap_cpio(tar, init, initrd)
    C.info("引导 initramfs：%d 个条目，%d MiB（%.1fs）" % (st["members"], initrd.stat().st_size >> 20, time.time() - t0))
    return kernel, initrd


# ================================================================ 磁盘
def mke2fs(img: Path, label: str, size: str, src_dir: Optional[Path] = None) -> None:
    exe = E2FS_SBIN / "mke2fs"
    if not exe.is_file():
        C.die("没有 %s（brew install e2fsprogs；它是 keg-only，路径固定在 /opt/homebrew/opt/e2fsprogs/sbin）" % exe)
    img.parent.mkdir(parents=True, exist_ok=True)
    if img.exists():
        img.unlink()
    cmd = [str(exe), "-q", "-F", "-t", "ext4", "-L", label, "-E", "lazy_itable_init=1,lazy_journal_init=1,root_owner=0:0"]
    if src_dir:
        cmd += ["-d", str(src_dir)]
    C.run(cmd + [str(img), size], capture=True)


def allocated(path: Path) -> int:
    try:
        return path.stat().st_blocks * 512
    except OSError:
        return 0


def tree_bytes(path: Path) -> int:
    total = 0
    if path.is_file():
        return allocated(path)
    for dirpath, _, files in os.walk(str(path)):
        for f in files:
            fp = os.path.join(dirpath, f)
            if not os.path.islink(fp):
                total += allocated(Path(fp))
    return total


# ================================================================ QEMU
def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def qemu_argv(p: Paths, *, kernel: Path, append: str, cpus: int, mem: int, ssh_port: int,
              initrd: Optional[Path] = None, seed: bool = False, shares: Sequence[Tuple[str, Path, bool]] = (),
              daemon: bool = False) -> List[str]:
    """Builder VM 的 QEMU 命令行。磁盘按固定的 PCI 槽位排：根盘总是 /dev/vda，缓存盘 /dev/vdb，种子盘 /dev/vdc。
    shares：(mount_tag, 宿主目录, 只读)。"""
    argv = [QEMU, "-name", HOSTNAME, "-M", "virt", "-accel", "hvf", "-cpu", "host",
            "-smp", str(cpus), "-m", str(mem), "-kernel", str(kernel), "-append", append]
    if initrd:
        argv += ["-initrd", str(initrd)]
    disks = [("root", p.root_img, "0x4", False), ("cache", p.cache_img, "0x5", False)]
    if seed:
        disks.append(("seed", p.seed_img, "0x6", True))
    for name, img, addr, ro in disks:
        # discard=unmap：客体的 TRIM 在镜像里打洞；detect-zeroes=unmap：整块写零也打洞（稀疏镜像不会被写满）
        argv += ["-drive", "file=%s,format=raw,if=none,id=%s,discard=unmap%s" % (
                     img, name, ",readonly=on" if ro else ",detect-zeroes=unmap"),
                 "-device", "virtio-blk-pci,drive=%s,addr=%s" % (name, addr)]
    argv += ["-netdev", "user,id=n0,hostfwd=tcp:127.0.0.1:%d-:22" % ssh_port,
             "-device", "virtio-net-pci,netdev=n0,romfile=,addr=0x7", "-device", "virtio-rng-pci"]
    for i, (tag, path, ro) in enumerate(shares):
        if "," in str(path):
            C.die("共享目录的路径里不能有逗号：%s" % path)
        argv += ["-fsdev", "local,id=fs%d,path=%s,security_model=none%s" % (i, path, ",readonly=on" if ro else ""),
                 "-device", "virtio-9p-pci,fsdev=fs%d,mount_tag=%s" % (i, tag)]
    argv += ["-serial", "file:%s" % p.serial, "-display", "none", "-monitor", "none", "-no-reboot",
             "-qmp", "unix:%s,server=on,wait=off" % p.qmp()]
    if daemon:
        argv += ["-daemonize", "-pidfile", str(p.pidfile)]
    return argv


def kernel_append(stage: str) -> str:
    if stage == "bootstrap":
        return "console=ttyAMA0 panic=-1 rdinit=/init"
    return "console=ttyAMA0 panic=-1 root=/dev/vda rw rootfstype=ext4 init=/usr/lib/systemd/systemd quiet"


def running_pid(p: Paths) -> Optional[int]:
    try:
        pid = int(p.pidfile.read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return pid
    try:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    except OSError:
        cmd = ""
    return pid if "qemu-system" in cmd else None


def qmp_command(sock: Path, name: str, timeout: float = 10.0) -> Dict[str, object]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(sock))
    f = s.makefile("rwb")

    def read():
        while True:
            line = f.readline()
            if not line:
                raise EOFError("QMP closed")
            msg = json.loads(line)
            if "event" not in msg:
                return msg
    try:
        read()
        for cmd in ("qmp_capabilities", name):
            f.write((json.dumps({"execute": cmd}) + "\n").encode())
            f.flush()
            rep = read()
        return rep
    finally:
        f.close()     # the makefile() file keeps the connection open until it is closed as well
        s.close()


def ssh_base(p: Paths, port: int) -> List[str]:
    return ["ssh", "-p", str(port), "-i", str(p.ssh_key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=accept-new", "-o", "UserKnownHostsFile=%s" % p.known_hosts,
            "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=15", "-o", "LogLevel=ERROR", "psl@127.0.0.1"]


def run_info(p: Paths) -> Dict[str, object]:
    try:
        return json.loads(p.runinfo.read_text())
    except (OSError, ValueError):
        return {}


def ssh(p: Paths, command: str, *, capture: bool = False, input: Optional[str] = None, tty: bool = False,
        check: bool = True, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    port = int(run_info(p).get("ssh_port") or 0)
    if not port or running_pid(p) is None:
        C.die("Builder VM 没有运行：psl builder start")
    argv = ssh_base(p, port)
    if tty:
        argv.insert(1, "-t")
    argv.append(command)
    return C.run(argv, capture=capture, input=input, check=check, timeout=timeout)


def wait_ssh(p: Paths, port: int, timeout: float = 180.0) -> float:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if running_pid(p) is None:
            C.die("QEMU 已经退出（串口日志 %s）" % C.rel(p.serial))
        cp = subprocess.run(ssh_base(p, port) + ["true"], capture_output=True)
        if cp.returncode == 0:
            return time.time() - t0
        time.sleep(1)
    C.die("%ds 内 SSH 没有就绪（串口日志 %s）" % (timeout, C.rel(p.serial)))
    return 0.0


def serial_marks(path: Path, prefix: str = "PSL-BUILDER") -> List[str]:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return []
    return [l.split(prefix, 1)[1].strip() for l in text.splitlines() if prefix in l]


# ================================================================ 状态
def read_info(p: Paths) -> Dict[str, object]:
    try:
        return json.loads(p.info.read_text())
    except (OSError, ValueError):
        return {}


def write_info(p: Paths, **upd) -> Dict[str, object]:
    d = read_info(p)
    d.update(upd)
    C.write_text(p.info, json.dumps(d, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
    return d


class Flock:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(str(self.path), "a")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            C.die("另一个 psl builder 命令正在运行（%s）" % self.path)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def ensure_ssh_key(p: Paths) -> Path:
    if not p.ssh_key.is_file():
        p.ssh_key.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(str(p.ssh_key.parent), 0o700)
        C.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "psl-builder", "-f", str(p.ssh_key)], capture=True)
    return p.ssh_key.with_name(p.ssh_key.name + ".pub")


# ================================================================ init / rebuild / lock
def provision(p: Paths, *, refresh: bool, cpus: int, mem: int, update_pin: bool = False, timeout: float = INIT_TIMEOUT) -> Dict[str, object]:
    """从固定输入造一台新的 Builder VM：根盘必须是新的；缓存盘有就复用（rebuild 会先删掉它）。"""
    t_all = time.time()
    if running_pid(p):
        C.die("Builder VM 正在运行：先 psl builder stop")
    if p.root_img.exists():
        C.die("已经初始化过（%s）。重新初始化：psl builder rebuild" % C.rel(p.root_img))
    pin = load_pin()
    tar = ensure_base(p, pin, update_pin=update_pin)
    if update_pin:
        pin = load_pin()
    lock = None
    t_fetch = time.time()
    if not refresh:
        lock = load_lock(pin)
        have, fetched = ensure_pkgs(p, pin, lock)
        C.info("锁定的包文件：%d 个已在本机，%d 个刚下载（%s）" % (have, fetched, C.rel(p.pkgs)))
    t_fetch = time.time() - t_fetch
    pub = ensure_ssh_key(p)
    kernel, initrd = ensure_bootstrap(p, tar, pin)

    # 种子盘：基础镜像原样 + 客体脚本和配置（mke2fs -d，不需要 root；属主在客体里改回 root）
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="seed-", dir=str(p.base)) as sd:
        seed = Path(sd)
        try:
            os.link(str(tar), str(seed / "alarm.tar.gz"))
        except OSError:
            shutil.copy2(str(tar), str(seed / "alarm.tar.gz"))
        psl = seed / "psl"
        psl.mkdir()
        for f in ("provision.sh", "psl-builder-provision.service"):
            shutil.copy2(str(SPEC / "guest" / f), str(psl / f))
        os.chmod(str(psl / "provision.sh"), 0o755)
        shutil.copy2(str(PACKAGES_TXT), str(psl / "packages.txt"))
        if lock:
            (psl / "packages.lock").write_text(lock.text())
        shutil.copy2(str(pub), str(psl / "authorized_keys"))
        (psl / "config.env").write_text("MODE=%s\nHOST_UID=%d\nBUILDER_HOSTNAME=%s\n"
                                        % ("refresh" if refresh else "lock", os.getuid(), HOSTNAME))
        size_mb = (tar.stat().st_size >> 20) + 96
        mke2fs(p.seed_img, "pslbseed", "%dM" % size_mb, seed)
    mke2fs(p.root_img, "pslbroot", ROOT_SIZE)
    if not p.cache_img.exists():
        mke2fs(p.cache_img, "pslbcache", CACHE_SIZE)
        cache_new = True
    else:
        cache_new = False
    t_disks = time.time() - t0

    shutil.rmtree(str(p.provision), ignore_errors=True)
    p.provision.mkdir(parents=True)
    p.pkgs.mkdir(parents=True, exist_ok=True)
    p.run.mkdir(parents=True, exist_ok=True)
    p.serial.write_text("")
    for f in (p.known_hosts,):
        if f.exists():
            f.unlink()
    argv = qemu_argv(p, kernel=kernel, initrd=initrd, append=kernel_append("bootstrap"), cpus=cpus, mem=mem,
                     ssh_port=free_port(), seed=True,
                     shares=[("pslpkgs", p.pkgs, True), ("pslout", p.out, False)])
    C.write_text(p.run / "init-argv.txt", C.quote(argv) + "\n")
    C.info("第一次启动（%s，%d CPU，%d MB）：解包基础镜像、%s，完成后关机"
           % ("联网解析" if refresh else "按 packages.lock 离线安装", cpus, mem, "安装工具链"))
    t_boot = time.time()
    proc = subprocess.Popen(argv, stdout=open(str(p.run / "qemu.out"), "w"), stderr=subprocess.STDOUT)
    shown = 0
    marks: Dict[str, float] = {}
    try:
        while proc.poll() is None:
            if time.time() - t_boot > timeout:
                proc.kill()
                C.die("初始化超过 %ds，已结束 QEMU（串口日志 %s）" % (timeout, C.rel(p.serial)))
            ms = serial_marks(p.serial)
            for m in ms[shown:]:
                C.info("客体 +%5.1fs  %s" % (time.time() - t_boot, m))
                marks.setdefault(m.split(" at ")[0][:60], round(time.time() - t_boot, 1))
            shown = len(ms)
            time.sleep(0.5)
    except KeyboardInterrupt:
        proc.kill()
        raise
    for m in serial_marks(p.serial)[shown:]:
        C.info("客体 +%5.1fs  %s" % (time.time() - t_boot, m))
    t_boot = time.time() - t_boot
    shutil.copy2(str(p.serial), str(p.state / "init-serial.log"))
    status = (p.provision / "status").read_text().strip() if (p.provision / "status").is_file() else ""
    if status != "ok":
        tail = "\n".join(p.serial.read_text(errors="replace").splitlines()[-40:])
        C.die("初始化失败（QEMU 退出码 %s）。串口日志最后几行：\n%s\n详见 %s、%s"
              % (proc.returncode, tail, C.rel(p.serial), C.rel(p.provision)))
    p.seed_img.unlink()

    installed = {}
    for line in (p.provision / "installed.txt").read_text().splitlines():
        if line.strip():
            n, v = line.split()
            installed[n] = v
    if refresh:
        new = parse_lock_lines((p.provision / "packages.lock.new").read_text(), str(pin["sha256"]),
                               requested_hash(PACKAGES_TXT.read_text(encoding="utf-8")))
        for e in new.files():
            src = p.provision / "pkgs" / e.file
            if C.sha256_file(src) != e.sha256:
                C.die("导出的 %s 的 sha256 与客体算的不一样" % e.file)
            os.replace(str(src), str(p.pkgs / e.file))
        C.write_text(PACKAGES_LOCK, new.text())
        mirror = checkout_copy(PACKAGES_LOCK)
        if mirror:
            C.write_text(mirror, new.text())
            C.info("packages.lock 同时写进源码检出：%s" % mirror)
        lock = new
        C.info("packages.lock 已重写：%d 个包（%d 个包文件，%d 个来自基础镜像）→ %s"
               % (len(new.entries), len(new.files()), len(new.entries) - len(new.files()), PACKAGES_LOCK))
    elif installed != lock.installed():  # type: ignore[union-attr]
        C.die("客体里装上的包与 packages.lock 不一致")
    kdir = p.kernel.parent
    kdir.mkdir(parents=True, exist_ok=True)
    os.replace(str(p.provision / "boot" / "Image"), str(p.kernel))
    kver = (p.provision / "boot" / "modules.txt").read_text().split()
    info = write_info(p, initialized=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), mode="refresh" if refresh else "lock",
                      base_sha256=pin["sha256"], packages_lock_sha256=lock.digest(),  # type: ignore[union-attr]
                      packages=len(installed), kernel=" ".join(kver),
                      kernel_package=(p.provision / "boot" / "kernel-package.txt").read_text().strip(),
                      cpus=cpus, mem=mem, cache_disk_new=cache_new,
                      timings={"fetch_s": round(t_fetch, 1), "disks_s": round(t_disks, 1), "first_boot_s": round(t_boot, 1),
                               "total_s": round(time.time() - t_all, 1), "marks": marks},
                      root_mib_in_guest=(p.provision / "root-mib.txt").read_text().strip()
                      if (p.provision / "root-mib.txt").is_file() else None)
    C.info("Builder VM 初始化完成：%d 个包，内核 %s，用时 %.0fs（首次启动 %.0fs）"
           % (len(installed), info["kernel"], time.time() - t_all, t_boot))
    return info


def checkout_copy(path: Path) -> Optional[Path]:
    """经 tools/workspace.py 运行时（构建副本），固定文件也要写回源码检出（PSL_ARCHIVE_REPO）。"""
    repo = os.environ.get("PSL_ARCHIVE_REPO")
    if not repo:
        return None
    try:
        rel = path.resolve().relative_to(C.DEVTOOLS.resolve())
    except ValueError:
        return None
    dest = Path(repo) / "devtools" / rel
    return dest if dest.resolve() != path.resolve() else None


def parse_lock_lines(text: str, base_sha: str, req_hash: str) -> Lock:
    lines = [l for l in text.splitlines() if l.strip()]
    return parse_lock("\n".join(["V " + LOCK_FORMAT, "B " + base_sha, "W " + req_hash] + lines) + "\n", "客体生成的锁")


def wipe(p: Paths, refetch: bool = False) -> None:
    """删掉虚拟机的状态：根盘、缓存盘、引导缓存、内核和 SSH 密钥、共享目录里的结果。--refetch 连固定输入的下载也删。"""
    for f in (p.root_img, p.cache_img, p.seed_img):
        if f.exists():
            f.unlink()
    for d in (p.boot_cache, p.state, p.provision):
        shutil.rmtree(str(d), ignore_errors=True)
    if refetch:
        shutil.rmtree(str(p.dl), ignore_errors=True)
        shutil.rmtree(str(p.pkgs), ignore_errors=True)


# ================================================================ start / stop
MIN_FREE_GB = float(os.environ.get("PSL_BUILDER_MIN_FREE_GB", "8"))


def check_host_space(p: Paths) -> None:
    """宿主磁盘剩余太少时拒绝启动（M5.8：磁盘镜像是稀疏文件，构建会让它们长大；宿主被写满过）。"""
    st = os.statvfs(str(p.base))
    free_gb = st.f_bavail * st.f_frsize / 2 ** 30
    if free_gb < MIN_FREE_GB:
        C.die("宿主磁盘只剩 %.1f GiB（下限 %.0f GiB，PSL_BUILDER_MIN_FREE_GB 可改）：先腾出空间再启动 Builder VM" % (free_gb, MIN_FREE_GB))


def trim(p: Paths) -> None:
    """把客体里删掉的块还给宿主（fstrim → discard=unmap 在镜像里打洞）。关机前和作业后各做一次。"""
    if running_pid(p) is None or not run_info(p).get("ssh_port"):
        return
    try:
        ssh(p, "sudo fstrim -a >/dev/null 2>&1 || true", check=False, capture=True, timeout=120)
    except (subprocess.SubprocessError, OSError, C.PslError):
        pass


def start(p: Paths, cpus: Optional[int] = None, mem: Optional[int] = None) -> Dict[str, object]:
    pid = running_pid(p)
    if pid:
        C.info("Builder VM 已在运行（进程 %d）" % pid)
        return run_info(p)
    if not p.root_img.is_file() or not p.kernel.is_file():
        C.die("还没有初始化：psl builder init")
    check_host_space(p)
    info = read_info(p)
    cpus = cpus or int(info.get("cpus") or DEFAULT_CPUS)
    mem = mem or int(info.get("mem") or DEFAULT_MEM)
    port = free_port()
    p.run.mkdir(parents=True, exist_ok=True)
    for d in (p.jobs, p.out):
        d.mkdir(parents=True, exist_ok=True)
    p.serial.write_text("")
    argv = qemu_argv(p, kernel=p.kernel, append=kernel_append("normal"), cpus=cpus, mem=mem, ssh_port=port, daemon=True,
                     shares=[("pslsrc", C.WORK, True), ("psljobs", p.jobs, True), ("pslout", p.out, False)])
    t0 = time.time()
    C.run(argv, capture=True)
    C.write_text(p.runinfo, json.dumps({"ssh_port": port, "cpus": cpus, "mem": mem, "started": time.time(),
                                        "argv": argv}, indent=1) + "\n")
    waited = wait_ssh(p, port)
    boot_s = time.time() - t0
    write_info(p, last_start_s=round(boot_s, 1))
    C.info("Builder VM 已启动：进程 %s，SSH 127.0.0.1:%d，%d CPU，%d MB，%.1fs 就绪"
           % (running_pid(p), port, cpus, mem, boot_s))
    return run_info(p)


def users(p: Paths) -> List[str]:
    """谁在用运行着的虚拟机：每个作业、每个 shell 都是本机的一个 ssh 进程，带着它的密钥。返回这些进程的命令行。
    （在客体里找不全：psl builder job 的作业在那里只剩一个脚本名。）"""
    out = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line.startswith("ssh ") and " -i %s " % p.ssh_key in line]


def stop(p: Paths, timeout: float = 90.0, if_idle: bool = False) -> bool:
    pid = running_pid(p)
    if not pid:
        C.info("Builder VM 没有运行")
        return False

    def busy() -> bool:
        n = len(users(p)) if if_idle else 0
        if n:
            C.info("Builder VM 里还有别的作业（%d 个），没有关。都完了以后：psl builder stop" % n)
        return n > 0

    if busy():
        return False
    t0 = time.time()
    trim(p)
    if busy():                                  # 刚才它正好在两次 ssh 之间，或者刚刚才来
        return False
    try:
        qmp_command(p.qmp(), "system_powerdown")
    except (OSError, EOFError, ValueError) as e:
        C.warn("QMP 关机失败（%s），直接结束 QEMU" % e)
        os.kill(pid, signal.SIGTERM)
    asked = time.time()
    while time.time() - t0 < timeout and running_pid(p):
        time.sleep(0.5)
        if time.time() - asked > 3:             # 还在启动的客体没有人接电源键（logind 要几秒才起来）：再按一次
            asked = time.time()
            try:
                qmp_command(p.qmp(), "system_powerdown")
            except (OSError, EOFError, ValueError):
                pass                            # 正好关完了
    if running_pid(p):
        C.warn("客体 %ds 内没有关机，结束 QEMU" % timeout)
        os.kill(pid, signal.SIGTERM)
        time.sleep(2)
        if running_pid(p):
            os.kill(pid, signal.SIGKILL)
    for f in (p.pidfile, p.runinfo):
        if f.exists():
            f.unlink()
    write_info(p, last_stop_s=round(time.time() - t0, 1))
    C.info("Builder VM 已关机（%.1fs）" % (time.time() - t0))
    return True


# ================================================================ 构建
GUEST_PREP = r"""
set -euo pipefail
J=/psl/jobs/{job}/stage
R=/psl/out/jobs/{job}/result
for d in /psl/src /psl/jobs /psl/out; do mountpoint -q "$d" || {{ echo "[psl-builder] $d is not mounted" >&2; exit 1; }}; done
sudo rm -rf /psl/pkgbuild /psl/in /psl/result /psl/lib /psl/repo /psl/work
sudo ln -s "$J/recipe" /psl/pkgbuild
sudo ln -s "$J/in" /psl/in
sudo ln -s "$R" /psl/result
sudo mkdir -p /psl/lib /psl/repo
sudo ln -s "$J/lib/psl" /psl/lib/psl
export CCACHE_DIR=/var/cache/psl/ccache CCACHE_BASEDIR=/home/psl
{env}
"""


def build_script(job: str, env: Dict[str, str], ccache: bool) -> str:
    from psl import baserepo as B
    body = B.BUILD_SH
    if ccache:
        if BUILD_ENV_LINE not in body:
            C.die("baserepo.BUILD_SH 里找不到 %s，--ccache 没法打开" % BUILD_ENV_LINE)
        body = body.replace(BUILD_ENV_LINE, BUILD_ENV_LINE.replace("!ccache", "ccache"))
    exports = "\n".join("export %s=%s" % (k, shlex.quote(v)) for k, v in sorted(env.items()))
    return GUEST_PREP.format(job=job, env=exports) + "\n" + body + (
        "\nccache -s > \"$OUT/ccache-stats.txt\" 2>&1 || true\n" if ccache else "")


def export_manifest(*, name: str, version: str, file: str, sha256: str, size: int, recipe: str, inputs: str,
                    lock_entry: Optional[Dict[str, object]], info: Dict[str, object], job: str, seconds: float,
                    ccache: bool) -> Dict[str, object]:
    ref = None
    if lock_entry:
        ref = {"version": lock_entry.get("version"), "inputs": lock_entry.get("inputs"),
               "sha256": (lock_entry.get("files") or {}).get(file)}       # type: ignore[union-attr]
    return {"format": "psl-builder-export/1", "name": name, "version": version, "file": file, "sha256": sha256,
            "size": size, "recipe": recipe, "inputs": inputs, "docker_lock": ref,
            "builder": {"base_sha256": info.get("base_sha256"), "packages_lock_sha256": info.get("packages_lock_sha256"),
                        "kernel": info.get("kernel")},
            "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "seconds": round(seconds, 1),
            "ccache": ccache, "job": job}


def build(p: Paths, recipe_dir: str, ccache: bool = False) -> Dict[str, object]:
    from psl import baserepo as B
    cfg = B.load_config()
    r = B.load_recipe(recipe_dir)
    recipes, _ = B.load_recipes(cfg)
    lock = B.read_locks(cfg)
    deps = B.repo_dep_versions(r, recipes, lock, cfg)
    if deps:
        C.die("%s 的构建要装本仓库的其他包（%s）：Builder VM 现在只在虚拟机本身里构建，没有一次性的干净根，"
              "这类配方留给 M5.8（每次构建一个 chroot）" % (r.label, " ".join(sorted(deps))))
    missing = [s.path for s in r.inputs if B.input_root(cfg, s) is None]
    if missing:
        C.die("%s 的输入不存在：%s" % (r.label, " ".join(missing)))
    lines = B.manifest(cfg, r, deps)
    inputs = B.manifest_hash(lines)
    entry = lock.get(r.base)
    if not entry:
        C.die("%s 不在基础仓库的锁里（%s）：Builder VM 按锁里的版本构建" % (r.base, C.rel(cfg.lock)))
    if entry["inputs"] != inputs:
        C.die("%s 的输入与锁不一致（锁 %s…，现在 %s…）：输入变了以后版本号要由 psl repo build --update-lock 决定"
              % (r.base, str(entry["inputs"])[:23], inputs[:23]))
    version = str(entry["version"])
    if not running_pid(p):
        start(p)
    t0 = time.time()
    job = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), r.base)
    stage = p.jobs / job / "stage"
    res = p.out / "jobs" / job / "result"
    recipe_copy, roots = B.stage_inputs(cfg, r, stage)
    if B.manifest_hash(B.manifest(cfg, r, deps, recipe_copy, roots)) != inputs:
        C.die("%s：输入在读取的过程中变了，再运行一次" % r.label)
    lib = stage / "lib" / "psl"
    lib.mkdir(parents=True)
    for f in sorted((C.DEVTOOLS / "psl").glob("*.py")):
        shutil.copy2(str(f), str(lib / f.name))
    res.mkdir(parents=True)
    job_json = {"name": r.base, "version": version, "sde": cfg.sde, "install": r.install_deps(),
                "inputs": [s.as_dict() for s in r.inputs], "repo_deps": {}}
    (res / "job.json").write_text(json.dumps(job_json, indent=1, sort_keys=True), encoding="utf-8")
    env = B._build_env(cfg, r, version)
    env.pop("TINI_KILL_PROCESS_GROUP", None)
    env["MAKEFLAGS"] = "-j%d" % int(run_info(p).get("cpus") or DEFAULT_CPUS)
    C.info("在 Builder VM 里构建 %s %s（作业 %s%s）" % (r.label, version, job, "，ccache" if ccache else ""))
    script = build_script(job, env, ccache)
    (p.jobs / job / "build.sh").write_text(script)
    cp = ssh(p, "bash -s", input=script, check=False)
    if cp.returncode:
        C.die("构建失败（退出码 %d），见上面的输出" % cp.returncode)
    built = sorted(l.strip() for l in B._read_result(res, "built.txt").splitlines() if l.strip())
    expected = sorted(B.pkg_filenames(r, version))
    if built != expected:
        C.die("生成的包文件与预期不符：预期 %s，实际 %s" % (" ".join(expected), " ".join(built)))
    probs = B.srcinfo_problems(r, B.parse_srcinfo(B._read_result(res, "srcinfo")))
    if probs:
        C.die("PKGBUILD 的静态解析与 makepkg 不一致：%s" % "；".join(probs))
    p.export.mkdir(parents=True, exist_ok=True)
    seconds = time.time() - t0
    info = read_info(p)
    out = []
    for fn in built:
        tmp = p.export / (fn + ".part")
        sha = B._collect_result(res, fn, tmp)
        os.replace(str(tmp), str(p.export / fn))
        man = export_manifest(name=pkg_name_from_file(fn, version), version=version, file=fn, sha256=sha,
                              size=(p.export / fn).stat().st_size, recipe=r.label, inputs=inputs, lock_entry=entry,
                              info=info, job=job, seconds=seconds, ccache=ccache)
        C.write_text(p.export / (fn + ".json"), json.dumps(man, indent=1, ensure_ascii=False) + "\n")
        ref = (man["docker_lock"] or {}).get("sha256")      # type: ignore[union-attr]
        C.info("导出 %s（sha256 %s…，%.1fs）；基础仓库锁里 Docker 构建的 sha256 %s…：%s"
               % (fn, sha[:16], seconds, str(ref)[:16], "相同" if ref == sha else "不同"))
        out.append(man)
    if ccache and (res / "ccache-stats.txt").is_file():
        C.info("ccache：\n" + (res / "ccache-stats.txt").read_text().strip())
    return {"job": job, "packages": out, "seconds": round(seconds, 1)}


# ================================================================ SDK 根和一次性 chroot（M5.8）
# psl-sdk 镜像在 Builder VM 里的等价物：缓存盘上的 /var/cache/psl/sdk/<id>/root，由 stageA 的 rootfs ext4（和 Docker 底座
# 同样的 tar 参数复制）+ sdk/packages.lock 的包（在 chroot 里原样运行 build-sdk.sh build）组成，所以包集合和 psl-sdk 镜像
# 逐包相同。每次运行在它上面叠一层 overlay（上层用完删掉）：和一次性容器一样干净（devtools/sdk/in-builder/sdkroot.sh）。
# --relock 和缺包时的下载不能在 SDK 根上做（锁里的包已经装上了）：在底座 /var/cache/psl/sdkbase/<ext4 sha256 前 16 位>/root
# 上叠一次性 overlay 运行 build-sdk.sh relock|fetch（sdkbase_run）。
SDKROOT_GUEST = "/var/cache/psl/sdk"
SCRATCH_GUEST = "/var/cache/psl/scratch"
SDKROOT_FORMAT = "psl-builder-sdkroot/1"
_session_depth = 0
_session_started = False
_job_seq = __import__("itertools").count(1)


def sdkroot_script() -> Path:
    return C.DEVTOOLS / "sdk" / "in-builder" / "sdkroot.sh"


def guest_path(p: Paths, host: Path, job: str, idx: int) -> str:
    """宿主路径在虚拟机里的位置：WORK 下的直接经 9p（/psl/src，只读）；别处的先复制到 jobs/<作业>/in<序号>（/psl/jobs）。"""
    host = Path(host).resolve()
    try:
        return "/psl/src/" + host.relative_to(C.WORK.resolve()).as_posix()
    except ValueError:
        pass
    dst = p.jobs / job / ("in%d" % idx)
    if host.is_dir():
        shutil.copytree(str(host), str(dst), symlinks=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(host), str(dst))
    return "/psl/jobs/%s/in%d" % (job, idx)


def sdkroot_id(lock_sha: str, recipe_sha: str) -> str:
    """SDK 根的身份：SDK 锁 + SDK 配方（与镜像标签相同的两项）+ sdkroot.sh。三者任一变了就是新的根。"""
    return "%s-%s-%s" % (lock_sha[:12], recipe_sha[:12], C.sha256_file(sdkroot_script())[:8])


def sdkroot_inputs() -> Dict[str, object]:
    """核对 SDK 的输入（与 psl sdk build 相同的检查），返回构建 SDK 根要的全部值。"""
    from psl import sdk as S
    dbshas = S.check_lock_dbs()
    rootfs_sha, pkgs = S.rootfs_snapshot()
    pkgset = S.package_set_hash(pkgs)
    probs = S.rootfs_db_problems(pkgs)
    if probs:
        C.die("\n  ".join(probs))
    if not S.PACKAGES_LOCK.exists():
        C.die("没有 %s：先运行 psl sdk build --relock" % C.rel(S.PACKAGES_LOCK))
    lock = S.parse_lock()
    probs = S.lock_problems(lock, dbshas, pkgset)
    if probs:
        C.die("sdk/packages.lock 与当前输入不对应：\n  %s\n  运行 psl sdk build --relock" % "\n  ".join(probs))
    lsha, recipe = S.lock_sha256(), S.recipe_sha256()
    return {"dbshas": dbshas, "rootfs_sha": rootfs_sha, "pkgs": pkgs, "pkgset": pkgset, "lock": lock,
            "lock_sha": lsha, "recipe": recipe, "id": sdkroot_id(lsha, recipe)}


def _guest_json(p: Paths, path: str) -> Optional[Dict[str, object]]:
    cp = ssh(p, "cat %s 2>/dev/null || true" % shlex.quote(path), capture=True)      # 出错只可能是没有连上
    try:
        return json.loads(cp.stdout) if cp.stdout.strip() else None
    except ValueError:
        return None


def sdkroot_status(p: Paths) -> Dict[str, object]:
    """虚拟机里有哪些 SDK 根、当前输入要的是哪一个（虚拟机要在运行）。"""
    want = sdkroot_inputs()["id"]
    cp = ssh(p, "ls -1 %s 2>/dev/null || true" % SDKROOT_GUEST, capture=True)        # 同上
    have = sorted(l.strip() for l in cp.stdout.splitlines() if l.strip() and not l.strip().endswith(".new"))
    info = _guest_json(p, "%s/%s/sdk-root.json" % (SDKROOT_GUEST, want)) if want in have else None
    return {"want": want, "have": have, "up_to_date": info is not None, "info": info}


def sdkroot_build(p: Paths, force: bool = False) -> Dict[str, object]:
    """psl sdk build --backend builder：在虚拟机里生成（或确认已有）当前的 SDK 根。返回 sdk-root.json 的内容。"""
    from psl import sdk as S
    inp = sdkroot_inputs()
    rid = str(inp["id"])
    gdir = "%s/%s" % (SDKROOT_GUEST, rid)
    if not force:
        info = _guest_json(p, gdir + "/sdk-root.json")
        if info:
            C.info("SDK 根 %s 已是最新（锁 %s，配方 %s）；--force 可强制重建"
                   % (rid, str(inp["lock_sha"])[:12], str(inp["recipe"])[:12]))
            return info
    lock = inp["lock"]
    files, missing = S.lock_files(lock)                         # type: ignore[arg-type]
    if missing:
        # 和 Docker 路径的 fetch 一样：在底座上的一次性 overlay 里（联网）按锁定版本下载到 devtools/cache/pkg
        C.info("缓存里缺 %d 个锁定的包，先按锁定版本下载到 %s" % (len(missing), C.rel(C.PKG_CACHE)))
        env = S._common_env(inp["dbshas"], str(inp["pkgset"]))     # type: ignore[arg-type]
        sdkbase_run(p, "fetch", env, str(inp["rootfs_sha"]), inp["pkgs"])     # type: ignore[arg-type]
        files, missing = S.lock_files(lock)                     # type: ignore[arg-type]
        if missing:
            C.die("下载后包缓存里仍缺 %d 个锁定的包文件（%s…）：镜像站可能已经没有这些版本（Arch Linux ARM 没有历史快照），"
                  "把这些文件放进 %s，或 psl sdk build --relock 换新锁"
                  % (len(missing), " ".join(missing[:4]), C.rel(C.PKG_CACHE)))
    t0 = time.time()
    job = "%s-sdkroot" % time.strftime("%Y%m%d-%H%M%S")
    jd = p.jobs / job
    jd.mkdir(parents=True)
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    env = S._common_env(inp["dbshas"], str(inp["pkgset"]))     # type: ignore[arg-type]
    env.update({"LOCK_SHA256": inp["lock_sha"], "RECIPE_SHA256": inp["recipe"],
                "BASE_IMAGE": "builder-vm:stageA-rootfs-ext4", "BASE_IMAGE_ID": "",
                "BASE_ROOTFS_SHA256": inp["rootfs_sha"], "BASE_RECIPE_SHA256": S.base_recipe_sha256(),
                "IMAGE": "builder-vm:sdkroot/%s" % rid, "CREATED": created,
                "N_ROOTFS": len(inp["pkgs"]), "N_LOCK": len(lock["entries"])})     # type: ignore[index,arg-type]
    (jd / "inputs.tar").write_bytes(S._inputs(env, with_lock=True))
    lines = [guest_path(p, path, job, 100 + i) for i, (_, path) in enumerate(files)]
    (jd / "pkgs.txt").write_text("".join(l + "\n" for l in lines))
    img = C.stagea_paths()["rootfs_dir"] / "psl-rootfs-aarch64.ext4"
    script = guest_path(p, sdkroot_script(), job, 0)
    C.info("构建 SDK 根 %s：stageA rootfs（ext4 %s…，%d 个包）+ SDK 锁的 %d 个包（离线，来自 %s 和 stageA/cache/pkg）"
           % (rid, str(inp["rootfs_sha"])[:12], len(inp["pkgs"]), len(lock["entries"]), C.rel(C.PKG_CACHE)))  # type: ignore
    cmd = "sudo bash %s build %s %s %s %s %s" % tuple(shlex.quote(x) for x in (
        script, gdir, guest_path(p, img, job, 1), str(inp["rootfs_sha"]), "/psl/jobs/%s/inputs.tar" % job,
        "/psl/jobs/%s/pkgs.txt" % job))
    if ssh(p, cmd, check=False).returncode:
        C.die("SDK 根构建失败，见上面的输出（半成品留在虚拟机的 %s.new）" % gdir)
    # 底座核对：与 Docker 路径的底座镜像相同的检查（包集合、文件 capability、stageA tree.list / tree.sha256）
    res = p.out / "jobs" / job
    res.mkdir(parents=True, exist_ok=True)
    ssh(p, "cp %s.new/base-check.txt %s.new/caps-src.txt /psl/out/jobs/%s/" % (gdir, gdir, job))
    caps = [l for l in (res / "caps-src.txt").read_text(errors="surrogateescape").splitlines() if l.strip()]
    S.verify_tree_listing((res / "base-check.txt").read_text(encoding="utf-8", errors="surrogateescape"),
                          caps, inp["pkgs"])                     # type: ignore[arg-type]
    seconds = round(time.time() - t0, 1)
    info = {"format": SDKROOT_FORMAT, "id": rid, "lock_sha256": inp["lock_sha"], "recipe_sha256": inp["recipe"],
            "rootfs_sha256": inp["rootfs_sha"], "rootfs_packages_sha256": inp["pkgset"],
            "sdkroot_sh_sha256": C.sha256_file(sdkroot_script()), "created": created, "seconds": seconds,
            "packages": {"rootfs": len(inp["pkgs"]), "sdk": len(lock["entries"])}}     # type: ignore[index,arg-type]
    (res / "sdk-root.json").write_text(json.dumps(info, indent=1, sort_keys=True) + "\n")
    # 发布：sdk-root.json 放进去再整体改名；旧的根（别的 id）删掉，和 docker 路径清理被顶替的镜像一样
    ssh(p, "set -e; sudo install -m 0644 /psl/out/jobs/{j}/sdk-root.json {d}.new/sdk-root.json; sudo rm -f {d}.new/base-check.txt "
           "{d}.new/caps-src.txt; sudo rm -rf {d}; sudo mv {d}.new {d}; for o in {s}/*; do [ \"$o\" = {d} ] || sudo rm -rf \"$o\"; done"
        .format(j=job, d=gdir, s=SDKROOT_GUEST))
    shutil.rmtree(str(jd), ignore_errors=True)
    shutil.rmtree(str(res), ignore_errors=True)
    C.info("SDK 根 %s 已生成（%.0f 秒）" % (rid, seconds))
    return info


SDKBASE_GUEST = "/var/cache/psl/sdkbase"


def sdkbase_ensure(p: Paths, rootfs_sha: str, pkgs: Dict[str, str]) -> str:
    """虚拟机里的 SDK 底座（stageA rootfs ext4 的复制，sdkroot.sh base；和 SDK 根共用同一个按 ext4 sha256 的缓存），
    宿主按 stageA 的 tree.list / tree.sha256 核对（和 Docker 路径导入底座镜像后的核对相同）。返回底座根目录在虚拟机里的路径。"""
    from psl import sdk as S
    job = "%s-sdkbase-%d" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid())
    img = C.stagea_paths()["rootfs_dir"] / S.ROOTFS_IMG
    C.require(img, "先在 stageA 里构建 rootfs：%s/rootfs/build-rootfs.sh" % C.STAGEA)
    res = p.out / "jobs" / job
    try:
        script = guest_path(p, sdkroot_script(), job, 0)
        cmd = "sudo bash %s base %s %s %s %s" % tuple(shlex.quote(x) for x in (
            script, SDKBASE_GUEST, guest_path(p, img, job, 1), rootfs_sha, "/psl/out/jobs/%s" % job))
        if ssh(p, cmd, check=False).returncode:
            C.die("准备 SDK 底座失败，见上面的输出")
        caps = [l for l in (res / "caps-src.txt").read_text(errors="surrogateescape").splitlines() if l.strip()]
        S.verify_tree_listing((res / "base-check.txt").read_text(encoding="utf-8", errors="surrogateescape"), caps, pkgs)
    finally:
        shutil.rmtree(str(p.jobs / job), ignore_errors=True)
        shutil.rmtree(str(res), ignore_errors=True)
    return "%s/%s/root" % (SDKBASE_GUEST, rootfs_sha[:16])


def sdkbase_run(p: Paths, mode: str, env: Dict[str, object], rootfs_sha: str, pkgs: Dict[str, str]) -> str:
    """在 SDK 底座上的一次性 overlay 里（root、联网）原样运行 in-container/build-sdk.sh relock|fetch：Docker 路径
    _Container(..., caches=True) 的等价物。输入（sdk._inputs()，relock 不带锁）放在 /tmp/psl-sdk；包缓存
    devtools/cache/pkg 是可写的 bind 挂载（新下载的包结束后写回宿主），stageA/cache/pkg 只读。
    返回 relock 的解析结果（/tmp/psl-sdk/resolved 的内容），fetch 返回 ""。"""
    from psl import sdk as S
    if mode not in ("relock", "fetch"):
        C.die("sdkbase_run：未知模式 %r" % mode)
    with vm_session(p) as p:
        root = sdkbase_ensure(p, rootfs_sha, pkgs)
        tmp = Path(tempfile.mkdtemp(prefix="sdk-%s-" % mode, dir=str(p.jobs)))
        try:
            with tarfile.open(fileobj=io.BytesIO(S._inputs(env, with_lock=(mode == "fetch")))) as tf:
                kw = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
                tf.extractall(str(tmp), **kw)                   # type: ignore[arg-type]
            C.PKG_CACHE.mkdir(parents=True, exist_ok=True)
            mounts = sdkbase_mounts(tmp / "psl-sdk")
            cp = _run_in_root(p, root, ["bash", "/tmp/psl-sdk/src/in-container/build-sdk.sh", mode], name="sdk-" + mode,
                              mounts=mounts, env={}, user="root", network=True, capture=False, workdir="/",
                              caches=False, shm="64m", check=False, privileged=False)
            if cp.returncode:
                C.die("%s失败（退出码 %d，见上面的输出）" % ("解析" if mode == "relock" else "下载锁定的包", cp.returncode))
            if mode == "fetch":
                return ""
            out = tmp / "psl-sdk" / "resolved"
            if not out.is_file():
                C.die("build-sdk.sh relock 没有写出解析结果")
            return out.read_text()
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)


def sdkbase_mounts(inputs: Path) -> List[Tuple[object, str, str]]:
    """sdkbase_run 的挂载：输入目录（rw：脚本写的 resolved 要取回）、可写的包缓存（bind：只把新下载的包写回）、
    只读的 stageA 包缓存。容器里的位置与 Docker 路径 _Container 的 -v 相同。"""
    from psl import sdk as S
    m: List[Tuple[object, str, str]] = [(inputs, "/tmp/psl-sdk", "rw"), (C.PKG_CACHE, S.CACHE_IN, "bind")]
    stagea_pkg = C.stagea_paths()["pkg_cache"]
    if stagea_pkg.is_dir():
        m.append((stagea_pkg, S.STAGEA_CACHE_IN, "ro"))
    return m


class vm_session:
    """虚拟机没运行时启动，最外层退出时关机；已经在运行的不动。嵌套使用只启动一次。
    lazy=True（只用在最外层）：进来时不启动，里面第一次真正要用虚拟机（内层的 vm_session）时才启动，最外层退出时关机
    ——psl repo build 这类命令一次命令只开一次机，不需要虚拟机的路径（例如全部跳过）根本不开机。"""

    def __init__(self, p: Optional[Paths] = None, cpus: Optional[int] = None, mem: Optional[int] = None,
                 lazy: bool = False):
        self._p, self.cpus, self.mem, self.lazy = p, cpus, mem, lazy

    @property
    def p(self) -> Paths:
        """Builder VM 的目录在真正要用时才定（lazy 的最外层不开机时根本用不到：源码检出里跑单元测试也不报错）。"""
        if self._p is None:
            self._p = Paths()
        return self._p

    def __enter__(self) -> Paths:
        global _session_depth, _session_started
        if _session_depth == 0:
            _session_started = False
        need = not (self.lazy and _session_depth == 0)
        if need and running_pid(self.p) is None:
            try:
                start(self.p, self.cpus, self.mem)
            except BaseException:               # Ctrl+C：QEMU 是后台进程，自己还会开下去
                if running_pid(self.p) is not None:
                    stop(self.p, if_idle=True)
                raise
            _session_started = True
        _session_depth += 1
        return self.p if need else self._p          # type: ignore[return-value]

    def __exit__(self, *exc):
        global _session_depth, _session_started
        _session_depth -= 1
        if _session_depth == 0 and _session_started:
            _session_started = False
            stop(self.p, if_idle=True)
        return False


def _spec_line(name: str, value) -> str:
    if isinstance(value, (list, tuple)):
        return "%s=(%s)\n" % (name, " ".join(shlex.quote(str(v)) for v in value))
    return "%s=%s\n" % (name, shlex.quote(str(value)))


def _merge_back(src: Path, dst: Path) -> int:
    """可写挂载的结果（虚拟机拷到 out/ 的目录）并回宿主原来的目录：同名的替换，不删多出来的（和 docker 绑定挂载里
    只新增、覆盖文件的用法相同）。同一个卷上直接改名（大镜像不再复制一遍）。返回条目数。"""
    n = 0
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        target = dst / item.name
        if item.is_dir() and not item.is_symlink():
            if target.is_dir() and not target.is_symlink():
                n += _merge_back(item, target)
                continue
            if target.exists() or target.is_symlink():
                target.unlink()
        elif target.is_dir() and not target.is_symlink():
            shutil.rmtree(str(target))
        try:
            os.replace(str(item), str(target))
        except OSError:
            if item.is_dir() and not item.is_symlink():
                shutil.copytree(str(item), str(target), symlinks=True)
            else:
                shutil.copy2(str(item), str(target), follow_symlinks=False)
        n += 1
    return n


CHANGES_FILE = ".psl-changes.json"


def _safe_rel(rel: str) -> str:
    parts = Path(rel).parts
    if not rel or Path(rel).is_absolute() or ".." in parts or rel == ".":
        C.die("变化清单里的路径不合规：%r" % rel)
    return rel


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(str(path))
    elif path.exists() or path.is_symlink():
        path.unlink()


def apply_changes(src: Path, dst: Path) -> None:
    """可写挂载的结果并回宿主目录。src 里有 .psl-changes.json（bind：overlay 上层的变化）时先照它删掉删除了的路径、
    清空整个换掉的目录，再把 src 的内容并过去；没有时（rw/out）只并过去（_merge_back）。"""
    ch = src / CHANGES_FILE
    if ch.is_file():
        data = json.loads(ch.read_text())
        ch.unlink()
        for rel in data.get("deleted") or []:
            _remove(dst / _safe_rel(rel))
        for rel in data.get("opaque") or []:
            d = dst / _safe_rel(rel)
            if d.is_dir() and not d.is_symlink():
                for child in list(d.iterdir()):
                    _remove(child)
            elif d.exists() or d.is_symlink():
                _remove(d)
    _merge_back(src, dst)


def sdk_run(cmd, *, mounts: Sequence[Tuple] = (), env: Optional[Dict[str, Optional[str]]] = None, user: str = "psl",
            network: bool = False, capture: bool = False, name: Optional[str] = None, workdir: str = "/work",
            caches: bool = True, shm: str = "64m", check: bool = False, privileged: bool = False,
            tty: bool = False, stdin_null: bool = False, p: Optional[Paths] = None) -> subprocess.CompletedProcess:
    """sdk.run_in_sdk 在 Builder VM 里的等价物：在 SDK 根上的一次性 overlay chroot 里运行 cmd。

    cmd：字符串 → bash -lc（同 run_in_sdk）；列表 → 原样执行。mounts：(宿主路径, 容器里的路径, 'ro'|'rw'|'out'|'in')，
    'rw' 先把宿主目录的内容拷进去、结束后并回去；'out' 开始是空的、结束后并回去（只写的结果目录不必先拷一遍）；
    'in' 只拷进去（属于运行的用户，不拷回）：宿主上 0600 的文件（开发密钥）经 9p 只有宿主 uid 能读，要这样给 psl。
    'bind' 像 docker 的可写绑定挂载：不先拷，虚拟机里在 9p 上叠一层 overlay，结束后只把改过、新建、删掉的东西改回
    宿主目录（用户 psl 时 overlay 里的 psl 映射成宿主 uid，才能写 9p 上的文件）。psl sdk run 的 /work、psl build 的项目目录用它。
    tty=True：ssh -t（交互的 shell、gdb）；stdin_null=True：不接 stdin（psl sdk run -n）。
    caches=True 时同 run_in_sdk 挂两个包缓存（这里只读：没有网络，本来也不下载）、设 MAKEFLAGS。
    虚拟机没运行时自动启动、用完关机（vm_session）。SDK 根不是最新时先生成它。"""
    with vm_session(p) as p:
        st = sdkroot_status(p)
        if not st["up_to_date"]:
            C.info("Builder VM 里没有当前的 SDK 根（需要 %s）：先生成" % st["want"])
            sdkroot_build(p)
        return _run_in_root(p, "%s/%s/root" % (SDKROOT_GUEST, st["want"]), cmd, name=name, mounts=mounts, env=env,
                            user=user, network=network, capture=capture, workdir=workdir, caches=caches, shm=shm,
                            check=check, privileged=privileged, tty=tty, stdin_null=stdin_null)


def _run_in_root(p: Paths, root: str, cmd, *, name: Optional[str], **kw) -> subprocess.CompletedProcess:
    """sdk_run 的一次运行：在虚拟机里的 root（SDK 根，或 --relock 用的底座）上叠一次性 overlay。作业目录用完删掉。"""
    job = "%s-%s-%d-%d" % (time.strftime("%Y%m%d-%H%M%S"), re.sub(r"[^A-Za-z0-9_.-]", "-", name or "sdkrun"),
                           os.getpid(), next(_job_seq))
    jd = p.jobs / job
    outd = p.out / "jobs" / job
    try:
        jd.mkdir(parents=True)
        outd.mkdir(parents=True)
        return _sdk_run_job(p, root, job, jd, outd, cmd, **kw)
    finally:
        shutil.rmtree(str(jd), ignore_errors=True)
        shutil.rmtree(str(outd), ignore_errors=True)


VOL_GUEST = "/var/cache/psl/vol"        # 'vol' 挂载：缓存盘上留着的目录（相当于 docker 的命名卷）
_VOL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*$")


def vol_path(name: str) -> str:
    if not _VOL_NAME.match(str(name)):
        C.die("vol 挂载的名字只能用字母、数字和 _.-：%r" % (name,))
    return "%s/%s" % (VOL_GUEST, name)


def _sdk_run_job(p: Paths, root: str, job: str, jd: Path, outd: Path, cmd, *, mounts, env, user, network, capture,
                 workdir, caches, shm, check, privileged, tty=False, stdin_null=False) -> subprocess.CompletedProcess:
    allm = list(mounts)
    envs: Dict[str, Optional[str]] = {}
    if caches:
        from psl import sdk as S
        C.PKG_CACHE.mkdir(parents=True, exist_ok=True)
        allm.append((C.PKG_CACHE, S.CACHE_IN, "ro"))
        stagea_pkg = C.stagea_paths()["pkg_cache"]
        if stagea_pkg.is_dir():
            allm.append((stagea_pkg, S.STAGEA_CACHE_IN, "ro"))
        jobs = int(run_info(p).get("cpus") or DEFAULT_CPUS)
        envs.update({"MAKEFLAGS": "-j%d" % jobs, "CMAKE_BUILD_PARALLEL_LEVEL": str(jobs)})
    envs.update(env or {})
    spec_mounts, backs = [], []
    for i, m in enumerate(allm):
        host, inside, mode = (tuple(m) + ("rw",))[:3]
        if mode not in ("ro", "rw", "out", "in", "bind", "vol") or not str(inside).startswith("/") or "|" in str(inside):
            C.die("sdk_run：挂载要写成 (宿主路径, 容器里的绝对路径, 'ro'|'rw'|'out'|'in'|'bind')，"
                  "或 (名字, 容器里的绝对路径, 'vol')：%r" % (m,))
        if mode == "vol":
            spec_mounts.append("vol|%s|%s|" % (vol_path(str(host)), inside))
            continue
        hp = Path(host).expanduser().resolve()
        if mode == "bind" and not hp.is_dir():
            C.die("bind 挂载只能是目录：%s" % hp)
        if mode != "out" and not hp.exists():
            C.die("要挂载的宿主路径不存在：%s" % hp)
        if mode == "ro":
            spec_mounts.append("ro|%s|%s|" % (guest_path(p, hp, job, i), inside))
        elif mode == "in":
            spec_mounts.append("rw|%s|%s|" % (guest_path(p, hp, job, i), inside))
        elif mode == "bind":
            spec_mounts.append("bind|%s|%s|/psl/out/jobs/%s/rw%d" % (guest_path(p, hp, job, i), inside, job, i))
            backs.append((outd / ("rw%d" % i), hp))
        else:
            src = guest_path(p, hp, job, i) if mode == "rw" else ""
            spec_mounts.append("rw|%s|%s|/psl/out/jobs/%s/rw%d" % (src, inside, job, i))
            backs.append((outd / ("rw%d" % i), hp))
    argv = ["bash", "-lc", cmd] if isinstance(cmd, str) else [str(c) for c in cmd]
    envl = [k if v is None else "%s=%s" % (k, v) for k, v in envs.items()]
    envl = ["%s=%s" % (k, os.environ.get(k, "")) if "=" not in k else k for k in envl]
    spec = "".join([
        _spec_line("ROOT", root), _spec_line("SCRATCH", "%s/%s" % (SCRATCH_GUEST, job)),
        _spec_line("RUN_USER", user or "root"), _spec_line("NETWORK", "1" if network else "0"),
        _spec_line("PRIVILEGED", "1" if privileged else "0"), _spec_line("SHM", shm),
        _spec_line("HOSTNAME_", "psl-sdk"), _spec_line("WORKDIR", workdir), _spec_line("MAP_UID", os.getuid()),
        _spec_line("ENVS", envl), _spec_line("MOUNTS", spec_mounts), _spec_line("CMD", argv)])
    (jd / "spec.sh").write_text(spec)
    script = guest_path(p, sdkroot_script(), job, 9999)
    t0 = time.time()
    try:
        cp = ssh(p, "sudo bash %s run /psl/jobs/%s/spec.sh" % (shlex.quote(script), job), capture=capture, check=False,
                 tty=tty, input="" if stdin_null else None)
    except BaseException:
        kill_job(p, job)            # Ctrl-C / SIGTERM（psl pkg build 把它变成 SystemExit）：ssh 断了，虚拟机里的作业不会自己停
        raise
    for src, dst in backs:
        if src.is_dir():
            if dst.exists() and not dst.is_dir():
                C.die("可写挂载的宿主路径不是目录：%s" % dst)
            apply_changes(src, dst)
    C.debug("sdk_run %s：退出码 %d，%.1fs" % (job, cp.returncode, time.time() - t0))
    if check and cp.returncode:
        C.die("SDK 根里的命令失败（退出码 %d）" % cp.returncode, cp.returncode)
    return cp


def kill_job_script(job: str) -> str:
    """停掉虚拟机里一个 sdk_run 作业的 shell 脚本：找命令行里有 /psl/jobs/<作业>/spec.sh 的 unshare（sdkroot.sh run 的
    那个，带 --kill-child），SIGKILL 它，它的 PID 命名空间（作业里的全部进程）随之结束；外层的 sdkroot.sh 接着收尾。"""
    pat = shlex.quote("/psl/jobs/%s/spec.sh" % job)
    return ("for pid in $(pgrep -f %s); do [ \"$(cat /proc/$pid/comm 2>/dev/null)\" = unshare ] && kill -KILL $pid && echo $pid; "
            "done; true" % pat)


def kill_job(p: Paths, job: str) -> None:
    """中断时停掉还在虚拟机里跑的作业（docker 后端的 docker kill 的等价物）。尽力而为，不抛出。"""
    try:
        cp = ssh(p, "sudo bash -c %s" % shlex.quote(kill_job_script(job)), capture=True, check=False, timeout=30)
        if (cp.stdout or "").strip():
            C.warn("已停止 Builder VM 里的作业 %s" % job)
    except BaseException as e:      # noqa: BLE001  第二次 Ctrl-C、虚拟机已经没了…
        C.warn("停止 Builder VM 里的作业 %s 时出错：%s" % (job, e))


# ================================================================ 镜像对照（M5.8：RootFS 的文件树清单和 sha256）
IMAGE_LIST_SH = r"""
set -euo pipefail
out=$1; shift
unshare --mount bash -euo pipefail -c '
  mount --make-rprivate /
  out=$1; shift; i=0
  for img in "$@"; do
    m=/tmp/psl-ci-$i; mkdir -p "$m"
    mount -o loop,ro,noload -t ext4 "$img" "$m"
    ( cd "$m" && find . -xdev -path ./lost+found -prune -o -printf "%y\t%m\t%U\t%G\t%s\t%T@\t%l\t%p\n" ) > "$out/tree$i.txt"
    ( cd "$m" && find . -xdev -path ./lost+found -prune -o -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum ) > "$out/sha$i.txt"
    ( cd "$m" && getcap -r . 2>/dev/null | LC_ALL=C sort ) > "$out/caps$i.txt" || true
    umount "$m"; i=$((i + 1))
  done
' _ "$out" "$@"
"""


def parse_image_listing(tree: str, sha: str, caps: str = "") -> Dict[str, Dict[str, object]]:
    """IMAGE_LIST_SH 的输出 → {路径: {type, mode, uid, gid, size, mtime, link, sha256, cap}}。"""
    d: Dict[str, Dict[str, object]] = {}
    for line in tree.splitlines():
        parts = line.split("\t", 7)
        if len(parts) != 8:
            continue
        y, mode, uid, gid, size, mtime, link, path = parts
        d[path] = {"type": y, "mode": mode, "uid": uid, "gid": gid, "size": int(size) if y != "d" else 0,
                   "mtime": mtime.split(".")[0], "link": link, "sha256": None, "cap": None}
    for line in sha.splitlines():
        h, sep, path = line.partition("  ")
        if sep and path in d:
            d[path]["sha256"] = h
    for line in caps.splitlines():
        path, sep, cap = line.partition(" ")
        if sep and path in d:
            d[path]["cap"] = cap.strip()
    return d


def compare_listings(a: Dict[str, Dict[str, object]], b: Dict[str, Dict[str, object]]) -> Dict[str, object]:
    """两棵树逐条比较。content：类型、权限、属主、大小、软链接、sha256、capability 有不同；mtime 单独列（只有 mtime 不同）。"""
    only_a = sorted(set(a) - set(b))
    only_b = sorted(set(b) - set(a))
    content, mtime_only, same = [], [], 0
    for path in sorted(set(a) & set(b)):
        x, y = a[path], b[path]
        diff = [k for k in ("type", "mode", "uid", "gid", "size", "link", "sha256", "cap") if x[k] != y[k]]
        if diff:
            content.append({"path": path, "fields": diff, "a": {k: x[k] for k in diff}, "b": {k: y[k] for k in diff}})
        elif x["mtime"] != y["mtime"] and x["type"] != "d":
            mtime_only.append(path)
        else:
            same += 1
    return {"entries_a": len(a), "entries_b": len(b), "same": same, "only_a": only_a, "only_b": only_b,
            "content": content, "mtime_only": mtime_only}


def compare_images(p: Paths, img_a: Path, img_b: Path) -> Dict[str, object]:
    """两个 ext4 镜像（通常一个是 Docker 构建的、一个是 Builder VM 构建的）的文件树对照：在虚拟机里只读挂载，列出每个条目的
    类型、权限、属主、大小、mtime、软链接、普通文件的 sha256、文件 capability。"""
    with vm_session(p) as p:
        job = "%s-compare-image-%d" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid())
        jd, outd = p.jobs / job, p.out / "jobs" / job
        jd.mkdir(parents=True)
        outd.mkdir(parents=True)
        try:
            (jd / "list.sh").write_text(IMAGE_LIST_SH)
            ga, gb = guest_path(p, img_a, job, 0), guest_path(p, img_b, job, 1)
            ssh(p, "sudo bash /psl/jobs/%s/list.sh /psl/out/jobs/%s %s %s" % (job, job, shlex.quote(ga), shlex.quote(gb)))
            rd = lambda n: (outd / n).read_text(encoding="utf-8", errors="surrogateescape")   # noqa: E731
            a = parse_image_listing(rd("tree0.txt"), rd("sha0.txt"), rd("caps0.txt"))
            b = parse_image_listing(rd("tree1.txt"), rd("sha1.txt"), rd("caps1.txt"))
        finally:
            shutil.rmtree(str(jd), ignore_errors=True)
            shutil.rmtree(str(outd), ignore_errors=True)
    res = compare_listings(a, b)
    res.update({"a": str(img_a), "b": str(img_b)})
    return res


def cmd_compare_image(args) -> int:
    res = compare_images(_paths(), Path(args.a).resolve(), Path(args.b).resolve())
    if args.json:
        C.write_text(Path(args.json), json.dumps(res, indent=1, ensure_ascii=False) + "\n")
    print("A %s：%d 个条目；B %s：%d 个条目" % (res["a"], res["entries_a"], res["b"], res["entries_b"]))
    print("相同 %d；只有 mtime 不同 %d；内容或元数据不同 %d；只在 A %d；只在 B %d"
          % (res["same"], len(res["mtime_only"]), len(res["content"]), len(res["only_a"]), len(res["only_b"])))  # type: ignore
    for c in res["content"]:                                             # type: ignore[union-attr]
        print("  不同  %s  %s" % (c["path"], " ".join("%s: %s → %s" % (k, c["a"][k], c["b"][k]) if k != "sha256"
                                                    else "sha256" for k in c["fields"])))
    for path in res["only_a"]:                                           # type: ignore[union-attr]
        print("  只在 A  %s" % path)
    for path in res["only_b"]:                                           # type: ignore[union-attr]
        print("  只在 B  %s" % path)
    for path in res["mtime_only"][:args.show_mtime]:                     # type: ignore[index]
        print("  mtime  %s" % path)
    return 0 if not (res["content"] or res["only_a"] or res["only_b"]) else 1


def dev_key_mounts() -> List[Tuple[Path, str, str]]:
    """开发 SSH 密钥的两个文件，和 run_in_sdk(keys=True) 一样放在 /psl/keys/ 下（'in'：拷进去、属于运行的用户）。"""
    from psl import target as T
    return [(f, "%s/%s" % (os.path.dirname(T.KEY_IN_CONTAINER), f.name), "in") for f in C.ensure_dev_key()]


BUILDER_HOST_ALIAS = "10.0.2.2"     # Builder VM（QEMU 用户网络）里看宿主的回环口


def vm_host(host: str) -> str:
    """宿主上的地址在 Builder VM 里怎么连：127.0.0.1 / localhost（原生模拟器的端口转发）→ 10.0.2.2；别的原样。"""
    return BUILDER_HOST_ALIAS if host in ("127.0.0.1", "localhost", "::1") else host


def pkg_name_from_file(fn: str, version: str) -> str:
    m = re.match(r"^(.*)-%s-[^-]+\.pkg\.tar\.\w+$" % re.escape(version), fn)
    if not m:
        C.die("包文件名 %s 与版本 %s 对不上" % (fn, version))
    return m.group(1)  # type: ignore[union-attr]


# ================================================================ 包：读取、核对、比较
def pkg_members(path: Path) -> Dict[str, Dict[str, object]]:
    """包（.pkg.tar.zst/.xz/.gz）→ {成员名: {type, mode, uid, gid, size, sha256, link}}。zstd 用 zstd 命令解压。"""
    if path.name.endswith(".zst"):
        z = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
        cp = subprocess.run([z, "-dc", str(path)], capture_output=True)
        if cp.returncode:
            C.die("zstd 解压失败：%s" % cp.stderr.decode(errors="replace")[-300:])
        fobj = io.BytesIO(cp.stdout)
        tf = tarfile.open(fileobj=fobj, mode="r:")
    else:
        tf = tarfile.open(str(path), "r:*")
    out: Dict[str, Dict[str, object]] = {}
    with tf:
        for m in tf:
            d: Dict[str, object] = {"mode": "%04o" % (m.mode & 0o7777), "uid": m.uid, "gid": m.gid, "size": m.size,
                                    "mtime": int(m.mtime)}
            if m.isreg():
                fo = tf.extractfile(m)
                data = fo.read() if fo else b""
                d.update(type="file", sha256=hashlib.sha256(data).hexdigest())
                if m.name in (".PKGINFO", ".BUILDINFO"):
                    d["text"] = data.decode("utf-8", "replace")
            elif m.isdir():
                d["type"] = "dir"
            elif m.issym():
                d.update(type="link", link=m.linkname)
            elif m.islnk():
                d.update(type="hardlink", link=m.linkname)
            else:
                d["type"] = "other"
            out[m.name.rstrip("/")] = d
    return out


def pkginfo_fields(text: str) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for line in text.splitlines():
        if " = " in line and not line.startswith("#"):
            k, v = line.split(" = ", 1)
            out.setdefault(k.strip(), []).append(v)
    return out


def compare_members(a: Dict[str, Dict[str, object]], b: Dict[str, Dict[str, object]]) -> Dict[str, object]:
    names = sorted(set(a) | set(b))
    only_a = [n for n in names if n not in b]
    only_b = [n for n in names if n not in a]
    same, differ = [], []
    for n in names:
        if n in a and n in b:
            x, y = a[n], b[n]
            keys = [k for k in ("type", "mode", "uid", "gid", "sha256", "link", "mtime") if x.get(k) != y.get(k)]
            (differ if keys else same).append((n, keys))
    return {"only_a": only_a, "only_b": only_b, "same": [n for n, _ in same], "differ": differ}


def text_diff(a: str, b: str) -> List[str]:
    import difflib
    return [l for l in difflib.unified_diff(a.splitlines(), b.splitlines(), "A", "B", lineterm="", n=0)
            if not l.startswith(("---", "+++", "@@"))]


def resolve_pkg(arg: str, p: Paths) -> Tuple[Path, Optional[Dict[str, object]]]:
    path = Path(arg).expanduser()
    if not path.exists() and (p.export / arg).exists():
        path = p.export / arg
    if path.name.endswith(".json"):
        man = json.loads(path.read_text())
        return path.with_name(str(man["file"])), man
    man_path = path.with_name(path.name + ".json")
    return path, (json.loads(man_path.read_text()) if man_path.is_file() else None)


def verify_pkg(path: Path, man: Optional[Dict[str, object]]) -> List[str]:
    """导出的包：文件在、sha256 与清单相同、.PKGINFO 里的名字和版本与清单相同。返回问题列表。"""
    probs = []
    if not path.is_file():
        return ["没有包文件 %s" % path]
    if not man:
        return ["没有清单 %s.json" % path.name]
    sha = C.sha256_file(path)
    if sha != man.get("sha256"):
        probs.append("sha256 %s，清单里是 %s" % (sha, man.get("sha256")))
    if path.stat().st_size != man.get("size"):
        probs.append("大小 %d，清单里是 %s" % (path.stat().st_size, man.get("size")))
    info = pkginfo_fields(str(pkg_members(path).get(".PKGINFO", {}).get("text", "")))
    if info.get("pkgname") != [man.get("name")]:
        probs.append(".PKGINFO pkgname %s，清单里是 %s" % (info.get("pkgname"), man.get("name")))
    if info.get("pkgver") != [man.get("version")]:
        probs.append(".PKGINFO pkgver %s，清单里是 %s" % (info.get("pkgver"), man.get("version")))
    return probs


# ================================================================ 交给设备虚拟机
def device_artifacts() -> Dict[str, Path]:
    w = C.WORK
    a = {"kernel": w / "compositor/out/kernel/Image", "initrd": w / "stageA/out/initramfs/psl-initramfs.cpio.lz4",
         "rootfs": w / "desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4"}
    for k, v in a.items():
        if not v.is_file():
            C.die("设备虚拟机缺少 %s：%s（和 psl simulator 用的是同一套产物）" % (k, v))
    return a


def device_argv(art: Dict[str, Path], share: Path, serial: Path, mem: int = 2048, cpus: int = 2) -> List[str]:
    append = "console=ttyAMA0 panic=-1 psl.root=label:pslroot psl.comptest=builder-install"
    return [QEMU, "-name", "psl-device-handoff", "-M", "virt", "-cpu", "host", "-accel", "hvf",
            "-smp", str(cpus), "-m", str(mem), "-kernel", str(art["kernel"]), "-initrd", str(art["initrd"]),
            "-append", append,
            "-drive", "file=%s,format=raw,if=none,snapshot=on,id=d0" % art["rootfs"], "-device", "virtio-blk-pci,drive=d0",
            "-device", "virtio-gpu-pci", "-netdev", "user,id=n0", "-device", "virtio-net-pci,netdev=n0,romfile=",
            "-fsdev", "local,id=share,path=%s,security_model=none" % share,
            "-device", "virtio-9p-pci,fsdev=share,mount_tag=pslshare",
            "-serial", "file:%s" % serial, "-display", "none", "-monitor", "none", "-no-reboot"]


def handoff(p: Paths, pkgs: Sequence[Tuple[Path, Dict[str, object]]], timeout: float = 600.0) -> Dict[str, object]:
    for path, man in pkgs:
        probs = verify_pkg(path, man)
        if probs:
            C.die("交给设备虚拟机之前核对失败（%s）：%s" % (path.name, "；".join(probs)))
    art = device_artifacts()
    share = p.handoff / "share"
    shutil.rmtree(str(share), ignore_errors=True)
    (share / "guest").mkdir(parents=True)
    (share / "pkgs").mkdir()
    (share / "results").mkdir()
    shutil.copy2(str(SPEC / "device" / "install.sh"), str(share / "guest" / "run.sh"))
    for path, man in pkgs:
        shutil.copy2(str(path), str(share / "pkgs" / path.name))
        (share / "pkgs" / (path.name + ".json")).write_text(json.dumps(man, indent=1) + "\n")
    serial = p.handoff / "serial.log"
    serial.write_text("")
    argv = device_argv(art, share, serial)
    C.write_text(p.handoff / "qemu-argv.txt", C.quote(argv) + "\n")
    C.info("启动设备虚拟机（桌面测试镜像，snapshot=on，场景 builder-install）")
    t0 = time.time()
    proc = subprocess.Popen(argv, stdout=open(str(p.handoff / "qemu.out"), "w"), stderr=subprocess.STDOUT)
    shown = 0
    while proc.poll() is None:
        if time.time() - t0 > timeout:
            proc.kill()
            C.die("设备虚拟机 %ds 内没有结束（串口日志 %s）" % (timeout, C.rel(serial)))
        ms = serial_marks(serial, "PSL-COMPTEST")
        for m in ms[shown:]:
            C.info("设备 +%5.1fs  %s" % (time.time() - t0, m))
        shown = len(ms)
        time.sleep(0.5)
    res = share / "results" / "install.txt"
    text = res.read_text() if res.is_file() else ""
    keep = p.handoff / "last"
    shutil.rmtree(str(keep), ignore_errors=True)
    shutil.copytree(str(share / "results"), str(keep))
    fails = [l for l in text.splitlines() if l.startswith("FAIL")]
    ok = bool(text) and "fails 0" in text.splitlines() and not fails
    C.info("设备虚拟机里的安装检查（%.0fs）：\n%s" % (time.time() - t0, text.strip() or "（没有结果）"))
    if not ok:
        C.die("安装检查没有通过（结果 %s，串口日志 %s）" % (C.rel(keep), C.rel(serial)))
    return {"seconds": round(time.time() - t0, 1), "results": text}


# ================================================================ 命令
def _paths() -> Paths:
    return Paths()


def cmd_init(args) -> int:
    p = _paths()
    p.base.mkdir(parents=True, exist_ok=True)
    with Flock(p.base / ".lock"):
        provision(p, refresh=False, cpus=args.cpus, mem=args.mem, update_pin=args.update_pin)
    return 0


def cmd_lock(args) -> int:
    p = _paths()
    p.base.mkdir(parents=True, exist_ok=True)
    with Flock(p.base / ".lock"):
        stop(p)
        wipe(p)
        provision(p, refresh=True, cpus=args.cpus, mem=args.mem, update_pin=args.update_pin)
    return 0


def cmd_rebuild(args) -> int:
    p = _paths()
    p.base.mkdir(parents=True, exist_ok=True)
    with Flock(p.base / ".lock"):
        t0 = time.time()
        stop(p)
        wipe(p, refetch=args.refetch)
        C.info("已删除根盘、缓存盘和虚拟机状态%s，从固定输入重新初始化" % ("（连下载的输入）" if args.refetch else ""))
        provision(p, refresh=False, cpus=args.cpus, mem=args.mem)
        write_info(p, last_rebuild_s=round(time.time() - t0, 1), last_rebuild_refetch=bool(args.refetch))
    return 0


def cmd_start(args) -> int:
    start(_paths(), args.cpus, args.mem)
    return 0


def cmd_stop(args) -> int:
    p = _paths()
    stop(p, if_idle=args.if_idle)
    return 3 if args.if_idle and running_pid(p) else 0


def cmd_status(args) -> int:
    p = _paths()
    info = read_info(p)
    pid = running_pid(p)
    st: Dict[str, object] = {"dir": str(p.base), "initialized": info.get("initialized"), "running": bool(pid), "pid": pid,
                             "ssh_port": run_info(p).get("ssh_port") if pid else None,
                             "kernel": info.get("kernel"), "packages": info.get("packages"),
                             "base_sha256": info.get("base_sha256"), "packages_lock_sha256": info.get("packages_lock_sha256"),
                             "timings": info.get("timings"), "last_start_s": info.get("last_start_s"),
                             "disk_bytes": {"root.img": allocated(p.root_img), "cache.img": allocated(p.cache_img),
                                            "inputs (cache/dl + cache/pkgs)": tree_bytes(p.dl) + tree_bytes(p.pkgs),
                                            "export": tree_bytes(p.export)}}
    if PACKAGES_LOCK.is_file() and info.get("packages_lock_sha256"):
        cur = parse_lock(PACKAGES_LOCK.read_text(encoding="utf-8")).digest()
        st["lock_current"] = cur == info.get("packages_lock_sha256")
    if pid:
        cp = ssh(p, "uptime -p; df -BM --output=target,used,size / /var/cache/psl | tail -n +2; "
                    "du -sm /var/cache/psl/pacman /var/cache/psl/ccache /var/cache/psl/srcdest 2>/dev/null; "
                    "ccache -s 2>/dev/null | grep -Ei 'hits|cache size' || true", capture=True, check=False)
        st["guest"] = cp.stdout.strip().splitlines()
    if args.json:
        print(json.dumps(st, indent=1, ensure_ascii=False))
        return 0
    print("Builder VM  %s" % p.base)
    print("  初始化    %s（%s 个包，内核 %s）" % (st["initialized"] or "没有", st["packages"], st["kernel"]))
    print("  运行      %s" % ("是，进程 %s，SSH 127.0.0.1:%s" % (pid, st["ssh_port"]) if pid else "否"))
    if "lock_current" in st:
        print("  锁        %s" % ("与 packages.lock 一致" if st["lock_current"] else "packages.lock 已改动：psl builder rebuild"))
    for k, v in st["disk_bytes"].items():  # type: ignore[union-attr]
        print("  %-30s %8.1f MiB" % (k, v / 1048576.0))
    for line in st.get("guest", []):        # type: ignore[union-attr]
        print("  客体  " + line)
    return 0


def cmd_shell(args) -> int:
    p = _paths()
    port = int(run_info(p).get("ssh_port") or 0)
    if not port or running_pid(p) is None:
        C.die("Builder VM 没有运行：psl builder start")
    argv = ssh_base(p, port)
    cmd = [c for c in (args.cmd or []) if c != "--"] if args.cmd and args.cmd[0] == "--" else list(args.cmd or [])
    if cmd:
        argv += ["--"] + cmd                 # ssh 自己用空格把参数拼成远端的命令行（和 ssh host 命令… 相同）
    else:
        argv.insert(1, "-t")
    os.execvp(argv[0], argv)
    return 0


def cmd_job(args) -> int:
    """Run a script from WORK inside the VM (M5.8): the common step of every migrated build.

    The script runs as user psl (passwordless sudo) with cwd /psl/src (WORK, read-only) and
      PSL_SRC=/psl/src  PSL_OUT=/psl/out/jobs/<name>  PSL_IN_BUILDER=1  PSL_JOB=<name>
    PSL_OUT starts empty. With --collect <WORK-relative dir> its contents are moved there on the
    host afterwards (the VM cannot write WORK; same volume: rename, so only one copy remains;
    otherwise an APFS clone or copy). Exit status: the script's."""
    p = _paths()
    rel = args.script
    src = C.WORK / rel
    if not src.is_file():
        C.die("没有 %s（路径相对 WORK）" % rel)
    name = args.name or re.sub(r"[^A-Za-z0-9_.-]", "-", Path(rel).stem)
    started = False
    if running_pid(p) is None:
        if not args.start:
            C.die("Builder VM 没有运行：psl builder start（或加 --start，用完关机）")
        start(p, args.cpus, args.mem)
        started = True
    host_out = p.out / "jobs" / name
    try:
        shutil.rmtree(host_out, ignore_errors=True)
        host_out.mkdir(parents=True)
        env = "PSL_SRC=/psl/src PSL_OUT=/psl/out/jobs/%s PSL_IN_BUILDER=1 PSL_JOB=%s" % (name, name)
        cmd = "cd /psl/src && env %s bash %s %s" % (env, shlex.quote(rel), " ".join(shlex.quote(a) for a in args.args))
        t0 = time.time()
        rc = ssh(p, cmd, check=False).returncode
        C.info("作业 %s：退出码 %d，%.1fs" % (name, rc, time.time() - t0))
        trim(p)
        if rc == 0 and args.collect:
            dst = C.WORK / args.collect
            dst.mkdir(parents=True, exist_ok=True)
            for item in host_out.iterdir():
                target = dst / item.name
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                elif target.exists() or target.is_symlink():
                    target.unlink()
                # 同一卷上直接移走（rename）：结果只留一份。以前是 APFS 克隆，out/jobs/ 里的原件一直占着空间，
                # 删掉取回的目录也腾不出来（两个构建树的 QEMU 素材一共多占约 23 GB）。跨卷时退回 cp -c（APFS 克隆，
                # 稀疏文件保持稀疏；shutil.copy2 会把空洞写成零），再不行 cp -R
                try:
                    os.rename(item, target)
                    continue
                except OSError:
                    pass
                if subprocess.run(["cp", "-cRp", str(item), str(target)], capture_output=True).returncode:
                    if item.is_dir() and not item.is_symlink():
                        shutil.copytree(item, target, symlinks=True)
                    else:
                        shutil.copy2(item, target, follow_symlinks=False)
            C.info("结果取回到 %s" % C.rel(dst))
        return rc
    finally:
        if started:
            stop(p)


def cmd_sdk_run(args) -> int:
    """psl builder sdk-run：给 shell 脚本用的 sdk_run()（compositor/、desktop/ 的构建和容器回归经过它）。"""
    mounts = []
    for v in args.volume or []:
        parts = v.rsplit(":", 1) if v.rsplit(":", 1)[-1] in ("ro", "rw", "out", "bind", "vol") else [v, "rw"]
        host, _, inside = parts[0].partition(":")
        if not host or not inside:
            C.die("-v 要写成 宿主路径:容器里的路径[:ro|rw|out|bind]，或 名字:容器里的路径:vol：%s" % v)
        mounts.append((host if parts[1] == "vol" else Path(host), inside, parts[1]))
    env: Dict[str, Optional[str]] = {}
    for e in args.env or []:
        k, eq, val = e.partition("=")
        env[k] = val if eq else None
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        C.die("没有命令：psl builder sdk-run [选项] -- 命令…")
    with vm_session(_paths(), args.cpus, args.mem):
        cp = sdk_run(cmd, mounts=mounts, env=env, user="root" if args.root else "psl", network=args.net,
                     name=args.name, workdir=args.workdir, caches=not args.no_caches, shm=args.shm,
                     privileged=args.privileged)
    return cp.returncode


def cmd_build(args) -> int:
    p = _paths()
    with Flock(p.base / ".lock"):
        build(p, args.recipe, ccache=args.ccache)
    return 0


def cmd_verify(args) -> int:
    p = _paths()
    bad = 0
    for a in args.pkgs:
        path, man = resolve_pkg(a, p)
        probs = verify_pkg(path, man)
        if probs:
            bad += 1
            C.error("%s：%s" % (path.name, "；".join(probs)))
        else:
            print("OK %s %s %s sha256=%s" % (path.name, man["name"], man["version"], man["sha256"]))  # type: ignore[index]
    return 1 if bad else 0


def cmd_handoff(args) -> int:
    p = _paths()
    items = []
    for a in args.pkgs:
        path, man = resolve_pkg(a, p)
        if not man:
            C.die("%s 没有导出清单（.json）：只交接 psl builder build 导出的包" % path)
        items.append((path, man))
    handoff(p, items, timeout=args.timeout)
    return 0


def cmd_compare(args) -> int:
    a, b = Path(args.a), Path(args.b)
    ma, mb = pkg_members(a), pkg_members(b)
    r = compare_members(ma, mb)
    print("A %s\n  sha256 %s\nB %s\n  sha256 %s" % (a, C.sha256_file(a), b, C.sha256_file(b)))
    print("成员：A %d，B %d；相同 %d，不同 %d，只在 A %d，只在 B %d"
          % (len(ma), len(mb), len(r["same"]), len(r["differ"]), len(r["only_a"]), len(r["only_b"])))  # type: ignore[arg-type]
    for n, keys in r["differ"]:                                      # type: ignore[union-attr]
        print("  不同 %-50s %s" % (n, ",".join(keys)))
        if n in (".PKGINFO", ".BUILDINFO"):
            for l in text_diff(str(ma[n].get("text", "")), str(mb[n].get("text", "")))[:80]:
                print("       " + l)
    for n in r["only_a"]:                                            # type: ignore[union-attr]
        print("  只在 A  " + n)
    for n in r["only_b"]:                                            # type: ignore[union-attr]
        print("  只在 B  " + n)
    if args.json:
        C.write_text(Path(args.json), json.dumps({"a": str(a), "b": str(b), "result": r,
                                                  "members_a": ma, "members_b": mb}, indent=1, ensure_ascii=False) + "\n")
    return 0


def register(sub) -> None:
    p = sub.add_parser("builder", help="Builder VM（M5.7）：Mac 上原生 QEMU 运行的 Arch Linux ARM 构建虚拟机，不用 Docker",
                       description="Builder VM：init / start / stop / status / rebuild / shell / job / lock / build / verify / handoff / "
                                   "compare。说明见 devtools/docs/builder-vm.md。")
    s = p.add_subparsers(dest="builder_cmd", metavar="<子命令>")

    def vmopts(x):
        x.add_argument("--cpus", type=int, default=DEFAULT_CPUS, help="CPU 数（默认 %d）" % DEFAULT_CPUS)
        x.add_argument("--mem", type=int, default=DEFAULT_MEM, help="内存 MB（默认 %d）" % DEFAULT_MEM)

    x = s.add_parser("init", help="第一次初始化（校验基础镜像，按 packages.lock 离线安装）")
    vmopts(x)
    x.add_argument("--update-pin", action="store_true", help="接受上游新的基础镜像（核对签名后改写 base.json）")
    x.set_defaults(func=cmd_init)
    x = s.add_parser("lock", help="联网解析 packages.txt，重写 packages.lock（会删掉并重建虚拟机）")
    vmopts(x)
    x.add_argument("--update-pin", action="store_true", help="同时接受上游新的基础镜像")
    x.set_defaults(func=cmd_lock)
    x = s.add_parser("rebuild", help="删掉根盘和缓存盘，从固定输入重新初始化")
    vmopts(x)
    x.add_argument("--refetch", action="store_true", help="连下载的基础镜像和包文件一起删掉重下")
    x.set_defaults(func=cmd_rebuild)
    x = s.add_parser("start", help="后台启动，SSH 就绪后返回")
    x.add_argument("--cpus", type=int, default=None)
    x.add_argument("--mem", type=int, default=None)
    x.set_defaults(func=cmd_start)
    x = s.add_parser("stop", help="关机（QMP system_powerdown）")
    x.add_argument("--if-idle", action="store_true", help="还有别的作业或 shell 在用时不关（退出码 3）")
    x.set_defaults(func=cmd_stop)
    x = s.add_parser("status", help="状态：是否运行、磁盘占用、缓存、锁")
    x.add_argument("--json", action="store_true")
    x.set_defaults(func=cmd_status)
    x = s.add_parser("shell", help="SSH 进虚拟机；带命令时执行后返回")
    x.add_argument("cmd", nargs=argparse.REMAINDER, metavar="命令")
    x.set_defaults(func=cmd_shell)
    x = s.add_parser("job", help="在虚拟机里运行 WORK 里的一个脚本（M5.8）；选项写在脚本前面，脚本后面的都传给脚本")
    x.add_argument("script", help="脚本，路径相对 WORK（虚拟机里 /psl/src，只读）")
    x.add_argument("args", nargs=argparse.REMAINDER, metavar="参数")
    x.add_argument("--name", help="作业名（默认脚本名）：结果目录 /psl/out/jobs/<名字>")
    x.add_argument("--collect", metavar="目录", help="成功后把 PSL_OUT 的内容拷到 WORK 下的这个目录")
    x.add_argument("--start", action="store_true", help="虚拟机没运行时先启动，作业完了关机")
    x.add_argument("--cpus", type=int, default=None)
    x.add_argument("--mem", type=int, default=None)
    x.set_defaults(func=cmd_job)
    x = s.add_parser("sdk-run", help="在 SDK 根上的一次性 chroot 里运行命令（M5.8：psl sdk run / 一次性 SDK 容器的等价物）",
                     description="虚拟机没运行时先启动、用完关机；SDK 根不是最新时先生成（psl sdk build）。"
                                 "-v 的模式：ro 只读；rw 先拷进去、结束后并回宿主目录；out 开始为空、结束后并回去；"
                                 "bind 像 docker 的可写绑定挂载（不先拷，只把改过、新建、删掉的写回宿主目录）；"
                                 "名字:路径:vol 是虚拟机缓存盘上留着的目录（相当于 docker 的命名卷）。"
                                 "默认用户 psl、没有网络、挂两个包缓存（只读），和一次性 SDK 容器一样。")
    x.add_argument("-v", "--volume", action="append", metavar="宿主:容器[:ro|rw|out|bind]|名字:容器:vol")
    x.add_argument("-e", "--env", action="append", metavar="名字[=值]")
    x.add_argument("-w", "--workdir", default="/work", help="容器里的工作目录（默认 /work）")
    x.add_argument("--root", action="store_true", help="以 root 运行（默认 psl）")
    x.add_argument("--net", action="store_true", help="联网（默认没有网络）")
    x.add_argument("--privileged", action="store_true", help="/sys 可写（相当于 docker --privileged；loop 设备总是可用）")
    x.add_argument("--shm", default="64m", help="/dev/shm 的大小（默认 64m）")
    x.add_argument("--no-caches", action="store_true", help="不挂包缓存、不设 MAKEFLAGS")
    x.add_argument("--name", help="作业名（日志和临时目录用）")
    vmopts_none = x
    vmopts_none.add_argument("--cpus", type=int, default=None)
    vmopts_none.add_argument("--mem", type=int, default=None)
    x.add_argument("cmd", nargs=argparse.REMAINDER, metavar="-- 命令…")
    x.set_defaults(func=cmd_sdk_run)
    x = s.add_parser("compare-image", help="比较两个 ext4 镜像的文件树（M5.8：RootFS 对照）：每个条目的元数据、sha256、capability")
    x.add_argument("a")
    x.add_argument("b")
    x.add_argument("--json", help="把完整结果写到这个文件")
    x.add_argument("--show-mtime", type=int, default=20, help="最多列出多少个只有 mtime 不同的条目（默认 20）")
    x.set_defaults(func=cmd_compare_image)
    x = s.add_parser("build", help="在虚拟机里构建一个基础仓库的配方，导出到 export/")
    x.add_argument("recipe", help="配方目录（相对 devtools），例如 local/pkgs/psl-copro-sim")
    x.add_argument("--ccache", action="store_true", help="打开 ccache（缓存盘上的 /var/cache/psl/ccache）")
    x.set_defaults(func=cmd_build)
    x = s.add_parser("verify", help="核对导出的包（sha256、名字、版本）")
    x.add_argument("pkgs", nargs="+", metavar="包或清单")
    x.set_defaults(func=cmd_verify)
    x = s.add_parser("handoff", help="交给设备虚拟机：校验、pacman -U、检查文件和版本")
    x.add_argument("pkgs", nargs="+", metavar="包或清单")
    x.add_argument("--timeout", type=float, default=600.0)
    x.set_defaults(func=cmd_handoff)
    x = s.add_parser("compare", help="比较两个包的成员和各文件 sha256")
    x.add_argument("a")
    x.add_argument("b")
    x.add_argument("--json", help="把完整结果写到这个文件")
    x.set_defaults(func=cmd_compare)
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])
