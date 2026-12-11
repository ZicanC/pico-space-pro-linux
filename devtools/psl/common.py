"""公共工具：路径、日志、子进程、docker、开发密钥、stageA 产物定位。所有子命令共用。

约定（所有模块都遵守）：
- 只用标准库，兼容 Python 3.9（不用 match、不用运行期的 `X | None` 注解）。
- docker 一律经 docker() 调用：它保证 DOCKER_CONFIG 指向只含 {} 的配置（不弹 macOS 钥匙串）。
  跑目标代码的容器（SDK、rootfs 导出、包构建）由调用方传 --platform PLATFORM（linux/arm64）；
  模拟器的 QEMU 容器用宿主原生平台（psl emu）。只删除带 org.psl.kind 标签的镜像，绝不 prune。
- 出错时 raise PslError（cli 统一打印并以其 code 退出），不要直接 sys.exit。
- 日志写 stderr（info/warn/error），命令的“结果”写 stdout，便于脚本使用。
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

# ---------------------------------------------------------------- 路径
DEVTOOLS = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get("PSL_WORK") or DEVTOOLS.parent).resolve()
STAGEA = Path(os.environ.get("PSL_STAGEA") or (WORK / "stageA")).resolve()
OUT = Path(os.environ.get("PSL_OUT") or (DEVTOOLS / "out")).resolve()
CACHE = Path(os.environ.get("PSL_CACHE") or (DEVTOOLS / "cache")).resolve()
LOGS = DEVTOOLS / "logs"
KEYS = OUT / "keys"
REPO_DIR = OUT / "repo"            # 本地 pacman 仓库根：REPO_DIR / LOCAL_REPO / {*.pkg.tar.zst, psl-local.db.tar.gz}
LOCAL_REPO = "psl-local"
PKG_CACHE = CACHE / "pkg"          # devtools 自己的包缓存（可写）；stageA/cache/pkg 只读复用

# ---------------------------------------------------------------- docker
PLATFORM = os.environ.get("PSL_DOCKER_PLATFORM", "linux/arm64")
NETWORK = os.environ.get("PSL_DOCKER_NETWORK", "psl-net")   # SDK 容器与模拟器容器互通用的用户网络
JOBS = int(os.environ.get("PSL_JOBS", "6"))                  # 并行编译数：Docker VM 的核数/内存有限时调小
SDK_REPO = "psl-sdk"                                         # 镜像 psl-sdk:<锁哈希> 与 psl-sdk:latest
SDK_IMAGE = os.environ.get("PSL_SDK_IMAGE", SDK_REPO + ":latest")
EMU_IMAGE = os.environ.get("PSL_EMU_IMAGE", "psl-emu-qemu:1")

VERBOSE = bool(os.environ.get("PSL_VERBOSE"))


class PslError(Exception):
    """可预期的错误：cli 打印消息并以 code 退出。"""

    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- 日志
def _ts() -> str:
    return time.strftime("%H:%M:%S")


def info(msg: str) -> None:
    print("[psl %s] %s" % (_ts(), msg), file=sys.stderr, flush=True)


def warn(msg: str) -> None:
    print("[psl %s] 警告: %s" % (_ts(), msg), file=sys.stderr, flush=True)


def error(msg: str) -> None:
    print("[psl %s] 错误: %s" % (_ts(), msg), file=sys.stderr, flush=True)


def debug(msg: str) -> None:
    if VERBOSE:
        print("[psl %s] %s" % (_ts(), msg), file=sys.stderr, flush=True)


def die(msg: str, code: int = 1) -> "None":
    raise PslError(msg, code)


def quote(cmd: Iterable) -> str:
    return " ".join(shlex.quote(str(c)) for c in cmd)


# ---------------------------------------------------------------- 子进程
def run(cmd: Sequence, *, check: bool = True, capture: bool = False, text: bool = True,
        env: Optional[Dict[str, str]] = None, input: Union[str, bytes, None] = None,
        timeout: Optional[float] = None, cwd: Union[str, Path, None] = None,
        stdin=None, stdout=None, stderr=None) -> subprocess.CompletedProcess:
    """运行命令。capture=False 时继承 stdio（交互命令、实时输出）。check=True 时非零退出码抛 PslError。"""
    cmd = [str(c) for c in cmd]
    debug("$ " + quote(cmd))
    full_env = None
    if env is not None:
        full_env = os.environ.copy()
        full_env.update({k: str(v) for k, v in env.items()})
    kw = dict(check=False, text=text, env=full_env, input=input, timeout=timeout,
              cwd=str(cwd) if cwd else None)
    if capture:
        kw["stdout"] = subprocess.PIPE
        kw["stderr"] = subprocess.PIPE
    else:
        if stdout is not None:
            kw["stdout"] = stdout
        if stderr is not None:
            kw["stderr"] = stderr
    if stdin is not None and input is None:
        kw["stdin"] = stdin
    try:
        cp = subprocess.run(cmd, **kw)
    except FileNotFoundError:
        die("找不到命令：%s" % cmd[0], 127)
    except subprocess.TimeoutExpired:
        die("命令超时（%ss）：%s" % (timeout, quote(cmd)), 124)
    if check and cp.returncode != 0:
        detail = ""
        if capture and cp.stderr:
            err = cp.stderr if isinstance(cp.stderr, str) else cp.stderr.decode("utf-8", "replace")
            detail = "\n" + err.strip()[-3000:]
        die("命令失败（退出码 %d）：%s%s" % (cp.returncode, quote(cmd)[:400], detail), cp.returncode or 1)
    return cp


def have(cmd: str) -> bool:
    from shutil import which
    return which(cmd) is not None


# ---------------------------------------------------------------- docker
def _config_is_safe(cfg_dir: Path) -> bool:
    cfg = cfg_dir / "config.json"
    try:
        data = json.loads(cfg.read_text() or "{}")
    except (OSError, ValueError):
        return False
    return not (data.get("credsStore") or data.get("credHelpers"))


def docker_config_dir() -> Path:
    """返回只含 {} 的 DOCKER_CONFIG 目录并导出到环境（避免 macOS 钥匙串弹窗）。

    已设置的 DOCKER_CONFIG 只要没有 credsStore/credHelpers 就沿用（例如 `mktemp -d` + `{}`），
    否则改用 devtools 自己的 out/dockercfg。
    """
    cur = os.environ.get("DOCKER_CONFIG")
    if cur and _config_is_safe(Path(cur)):
        return Path(cur)
    if cur:
        warn("DOCKER_CONFIG=%s 里有凭据助手，改用 devtools 自己的空配置" % cur)
    d = OUT / "dockercfg"
    d.mkdir(parents=True, exist_ok=True)
    cfg = d / "config.json"
    if not cfg.exists() or cfg.read_text().strip() != "{}":
        cfg.write_text("{}\n")
    os.environ["DOCKER_CONFIG"] = str(d)
    return d


def docker(*args, **kw) -> subprocess.CompletedProcess:
    docker_config_dir()
    return run(["docker", *args], **kw)


def image_exists(ref: str, timeout: Optional[float] = None) -> bool:
    return docker("image", "inspect", ref, check=False, capture=True, timeout=timeout).returncode == 0


def image_id(ref: str) -> Optional[str]:
    cp = docker("image", "inspect", "--format", "{{.Id}}", ref, check=False, capture=True)
    return cp.stdout.strip() if cp.returncode == 0 else None


def container_state(name: str) -> Optional[str]:
    """容器状态（running/exited/created…），不存在返回 None。"""
    cp = docker("container", "inspect", "--format", "{{.State.Status}}", name, check=False, capture=True)
    return cp.stdout.strip() if cp.returncode == 0 else None


def ensure_network() -> str:
    if docker("network", "inspect", NETWORK, check=False, capture=True).returncode != 0:
        docker("network", "create", NETWORK, capture=True)
        info("已创建 docker 网络 %s" % NETWORK)
    return NETWORK


def host_alarm_image() -> str:
    """stageA 的宿主镜像 psl-alarm-host:<tarball sha256 前 12 位>（stageA/rootfs/fetch-bootstrap.sh 生成）。"""
    lock = STAGEA / "rootfs" / "bootstrap.lock"
    sha = None
    try:
        for line in lock.read_text().splitlines():
            if line.startswith("ALARM_TARBALL_SHA256="):
                sha = line.split("=", 1)[1].strip()
    except OSError:
        pass
    if not sha:
        die("读不到 %s：先在 stageA 里运行 rootfs/fetch-bootstrap.sh" % lock)
    ref = "psl-alarm-host:" + sha[:12]
    if not image_exists(ref, timeout=30):
        die("没有宿主镜像 %s：先运行 %s/rootfs/fetch-bootstrap.sh" % (ref, STAGEA))
    return ref


# ---------------------------------------------------------------- stageA 产物
def stagea_paths() -> Dict[str, Path]:
    """stageA 的输入/产物位置（只读引用，绝不修改）。"""
    tk = STAGEA / "out" / "test-kernel"
    krel = ""
    try:
        krel = (tk / "kernelrelease").read_text().strip()
    except OSError:
        pass
    return {
        "kernel": tk / "Image",
        "kernel_dir": tk,
        "kernel_config": tk / "config",
        "kernel_modules": tk / "mods" / "lib" / "modules" / krel if krel else tk / "mods",
        "kernelrelease": tk / "kernelrelease",
        "rootfs_dir": STAGEA / "out" / "rootfs",
        "rootfs_ext4": STAGEA / "out" / "rootfs" / "psl-rootfs-aarch64.ext4",
        "rootfs_erofs": STAGEA / "out" / "rootfs" / "psl-rootfs-aarch64.erofs",
        "rootfs_sums": STAGEA / "out" / "rootfs" / "SHA256SUMS",
        "rootfs_manifest": STAGEA / "out" / "rootfs" / "packages.manifest",
        "initramfs": STAGEA / "out" / "initramfs" / "psl-initramfs.cpio.lz4",
        "initramfs_sums": STAGEA / "out" / "initramfs" / "SHA256SUMS",
        "lock_db": STAGEA / "cache" / "rootfs-lock-db",
        "pkg_cache": STAGEA / "cache" / "pkg",
        "packages_lock": STAGEA / "rootfs" / "packages.lock",
        "rootfs_conf": STAGEA / "rootfs" / "rootfs.conf",
    }


def recorded_sha256(sums_file: Path, name: str) -> Optional[str]:
    """从 SHA256SUMS 里取某个文件记录的 sha256（不重新计算）。"""
    try:
        for line in sums_file.read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].lstrip("*").endswith(name):
                return parts[0]
    except OSError:
        pass
    return None


def require(path: Path, hint: str) -> Path:
    if not path.exists():
        die("缺少 %s\n  %s" % (path, hint))
    return path


# ---------------------------------------------------------------- 杂项
def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def save_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_dev_key() -> Tuple[Path, Path]:
    """devtools 的开发 SSH 密钥（out/keys/psl_ed25519），没有就生成。只在本地使用。

    已有的私钥绝不删除或替换（设备镜像里可能装着它的公钥，换了就再也登不上）：只缺 .pub 时用
    ssh-keygen -y 从私钥重新导出公钥；只有私钥不存在时才生成新的一对。"""
    KEYS.mkdir(parents=True, exist_ok=True)
    os.chmod(KEYS, 0o700)
    priv = KEYS / "psl_ed25519"
    pub = KEYS / "psl_ed25519.pub"
    if not priv.exists():
        if pub.exists():
            pub.unlink()           # 没有私钥的公钥没有用处（公钥不是机密）
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "psl-devtools", "-f", str(priv)])
        info("已生成开发密钥 %s" % priv)
    elif not pub.exists():
        # -P ""：私钥万一带口令就直接失败，不在这里等输入
        cp = run(["ssh-keygen", "-y", "-P", "", "-f", str(priv)], check=False, capture=True)
        line = (cp.stdout or "").strip()
        if cp.returncode != 0 or len(line.split()) < 2:
            die("开发密钥 %s 的公钥 %s 不见了，从私钥导出也失败（%s）。psl 不会删除或替换已有的私钥：请检查它"
                "（权限应为 600、不带口令）" % (priv, pub.name, (cp.stderr or "").strip()[-300:] or "没有输出"))
        tmp = pub.with_name(pub.name + ".tmp")
        tmp.write_text(line.splitlines()[0] + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, pub)
        info("已从私钥重新导出开发公钥 %s" % pub)
    return priv, pub


def disk_free_gib(path: Path) -> float:
    st = os.statvfs(str(path))
    return st.f_bavail * st.f_frsize / (1 << 30)


def wait_until(pred, timeout: float, interval: float = 2.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(interval)
    return pred()


def write_text(path: Path, text: str, mode: Optional[int] = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mode is not None:
        os.chmod(path, mode)
    return path


def rel(path: Path) -> str:
    """相对 devtools 的路径（日志里用）。"""
    try:
        return str(Path(path).resolve().relative_to(DEVTOOLS))
    except ValueError:
        return str(path)


def display_width(s: str) -> int:
    """终端显示宽度（中日韩宽字符算 2）。"""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def pad(s: str, width: int) -> str:
    """按显示宽度右侧补空格（表格对齐用）。"""
    return s + " " * max(0, width - display_width(s))


def list_str(items: Iterable) -> List[str]:
    return [str(i) for i in items]
