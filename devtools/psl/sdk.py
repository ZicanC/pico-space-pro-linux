"""SDK 镜像（DESIGN.md §3）：psl sdk build|shell|run|info|clean，以及给其它模块用的 sdk_image() / run_in_sdk()。

镜像：
  psl-sdk-base:<导出时 rootfs ext4 sha256 前 12 位>
      stageA 的 out/rootfs/psl-rootfs-aarch64.ext4 在 stageA 宿主镜像（--privileged）里只读 loop 挂载，
      tar 流（数字属主、权限、xattr/capability、ACL）直接 `docker import`，不落盘；导出前后各核对一次 ext4 的
      sha256。先导入成临时标签 <sha12>-unverified，与 stageA 的 tree.list（权限/属主/大小/mtime/软链接）、
      tree.sha256（每个文件的内容）、包集合、文件 capability 逐条比对通过后才打正式标签（中断时删掉临时标签）。
      标签：org.psl.kind=sdk-base、org.psl.rootfs.packages=<rootfs 包集合哈希>、
      org.psl.sdk.base.recipe=<底座配方哈希：export-rootfs.sh + BASE_RECIPE_VERSION>、
      org.psl.rootfs.sha256=<导出时的 ext4 sha256，仅供参考>。
      复用：包集合哈希和底座配方都相同的底座直接复用，不管它导出自哪一次 rootfs 构建 —— stageA 经常用同样的
      包重建 rootfs（ext4 字节不同），这既不需要新底座，也不需要 --relock。找不到才从当前 stageA rootfs 导出。
  psl-sdk:<sdk/packages.lock 的 sha256 前 12 位>（并打 psl-sdk:latest = common.SDK_IMAGE）
      在底座容器里用与 rootfs 相同的锁定同步数据库（stageA/cache/rootfs-lock-db）按 sdk/packages.lock
      精确安装开发包，核对“已安装集合 = rootfs 集合 ∪ 锁”，配置 makepkg/pacman/工具链后 `docker commit`。
      要 commit 的构建容器没有绑定挂载、没有网络：锁里的包文件（宿主核对过 sha256）用 docker cp 放进去离线安装；
      缓存里缺的包先由一个挂载缓存的临时容器按锁定版本下载（fetch）。
      镜像存在、配方标签等于当前配方哈希时 psl sdk build 什么都不做。配方哈希 = RECIPE_VERSION + 底座配方哈希 +
      放进构建容器的配方文件（_recipe_files()：packages.txt、in-container/build-sdk.sh、in-container/entry.sh、
      toolchain/ 的四个文件），正好是进镜像的那些；镜像内容不依赖构建机（不烤入 PSL_JOBS）。
      构建成功后自动清理被顶替的 SDK 镜像和不再被引用的底座（同 psl sdk clean）。

rootfs 包集合哈希（锁头 #rootfs-packages、标签 org.psl.rootfs.packages）—— 规范化规则：
  stageA/out/rootfs/packages.manifest 去掉 # 开头的行和空行，每行取前两列写成 "名字 版本"（一个空格），
  按字节序排序（= LC_ALL=C sort），每行以 \\n 结尾，对整体（UTF-8）求 sha256。等价于
      grep -v '^#' packages.manifest | awk 'NF {print $1" "$2}' | LC_ALL=C sort | sha256sum
  底座容器里 `pacman -Q | LC_ALL=C sort | sha256sum` 得到同一个值（build-sdk.sh 的 check_base 会核对）。

锁文件 sdk/packages.lock（`psl sdk build --relock` 生成，正文格式同 stageA 的 packages.lock）：
  头部 `#db <repo> <sha256>`（必须等于 stageA/rootfs/packages.lock 记录的值）、`#rootfs-packages <包集合哈希>`、
  `#toplevel <sha256> <顶层包…>`；正文 `repo 名字 版本 文件名 sha256` = 顶层包的闭包减去 rootfs 已有的包。
  锁不记 rootfs ext4 的 sha256：包集合不变时 stageA 重建 rootfs 不改锁、不需要 --relock。
  另外要求 stageA rootfs 的每个包版本等于 stageA/rootfs/packages.lock（锁定数据库）里的版本（rootfs_db_problems）。

给其它模块的 API（签名保持不变）：
  sdk_image() -> str
      common.SDK_IMAGE（默认 psl-sdk:latest）存在就返回，否则 PslError（提示 psl sdk build）。
      镜像不是按当前锁/配方构建的只警告一次，不报错。
  run_in_sdk(cmd, *, workdir=None, mounts=(), env=None, user="psl", network=True, interactive=False,
             check=True, capture=False, name=None, keys=True, work_mount="/work", tty=None)
      -> subprocess.CompletedProcess
      cmd 为 list 时 exec 形式直接运行；为 str 时 `bash -lc <cmd>`（登录 shell，会加载 /opt/psl-sdk/env.sh）。
      总是 --rm --init --pull never --platform linux/arm64 --hostname psl-sdk，
      -e MAKEFLAGS=-j<JOBS> -e CMAKE_BUILD_PARALLEL_LEVEL=<JOBS>，
      devtools/cache/pkg → /var/cache/pacman/pkg（rw），stageA/cache/pkg → /psl/cache/stagea（ro）。
      workdir：宿主目录 rw 挂到 work_mount 并作为工作目录（不给时工作目录是镜像的 /work）。
      mounts：(宿主路径, 容器路径, "ro"|"rw") 的序列；宿主路径必须存在。
      env：{名字: 值}，值为 None 时透传宿主的同名变量。
      user："psl"（uid 1000，免密 sudo）或 "root"（也可以是 docker -u 接受的其它写法）。
        uid 映射：Linux 宿主且宿主 uid 不是 1000（也不是 0）时，user="psl" 的容器以 root 启动、经
        /opt/psl-sdk/entry.sh 把 psl 改成宿主的 uid/gid 后再降权成 psl（sudo 照常可用），这样写进绑定挂载的文件
        属于宿主用户、0600 的开发密钥可读。PSL_SDK_FORCE_UID=<uid>（可加 PSL_SDK_FORCE_GID）在任何宿主上强制
        启用（测试用）。macOS/Docker Desktop 默认不启用：容器直接 -u psl（virtiofs 本来就把文件映射成宿主用户）。
      network=True 加入 common.NETWORK（psl-net，能按名字连模拟器容器）；False 时 --network none。
      interactive=True 加 -i；tty=None 时 interactive 且 stdin、stdout 都是终端（且不 capture）才加 -t，
      tty=True/False 强制。
      keys=True 把开发 SSH 密钥的两个文件（out/keys/psl_ed25519、psl_ed25519.pub）只读挂到 /psl/keys 下
      （target.KEY_IN_CONTAINER = /psl/keys/psl_ed25519），密钥不存在时先 common.ensure_dev_key()。
      out/keys 的其它内容（仓库签名密钥 out/keys/repo）不挂。
      check=True 时非零退出码抛 PslError；capture=True 时 stdout/stderr 以文本返回。
  status() -> dict
      不起容器的快速状态 {"image", "exists", "up_to_date", "reason", "id"}（doctor/selftest 用），
      另有仅供参考的 "base_rootfs_sha256"（底座导出自的 rootfs ext4）。
  clean(dry_run=False) -> (删除的, 跳过的)：见 psl sdk clean。
  注意：containerd 镜像存储下 `docker image inspect` 的 .Size 是压缩层大小；解包后的真实大小见镜像里
  /opt/psl-sdk/sdk-info.json 的 fs_bytes（psl sdk info 会显示）。
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

from psl import common as C
from psl import target as T

SDK_DIR = C.DEVTOOLS / "sdk"
PACKAGES_TXT = SDK_DIR / "packages.txt"
PACKAGES_LOCK = SDK_DIR / "packages.lock"
IN_CONTAINER = SDK_DIR / "in-container"
TOOLCHAIN_DIR = SDK_DIR / "toolchain"
EXPORT_SCRIPT = IN_CONTAINER / "export-rootfs.sh"
TOOLCHAIN_FILES = ("toolchain.cmake", "meson-native.ini", "meson-cross.ini", "env.sh")
BASE_REPO = "psl-sdk-base"
ROOTFS_IMG = "psl-rootfs-aarch64.ext4"
UNVERIFIED = "-unverified"          # 还没核对完的底座的临时标签后缀
# 配方版本：改了本文件里影响 SDK 镜像内容的逻辑（commit 的配置、放进容器的文件）时加 1。
# _recipe_files() 里的文件内容自动算进配方哈希，改了它们 psl sdk build 会自动重建。
RECIPE_VERSION = "2"
# 底座配方版本：改了 ensure_base() 里影响底座内容的逻辑（docker import 的 -c 配置）时加 1。
# export-rootfs.sh 的内容自动算进底座配方哈希（底座标签 org.psl.sdk.base.recipe）。
BASE_RECIPE_VERSION = "1"
SDK_UID = 1000                      # 镜像里 psl 的 uid/gid（与目标一致）

CACHE_IN = "/var/cache/pacman/pkg"         # 容器里的可写包缓存 = devtools/cache/pkg
STAGEA_CACHE_IN = "/psl/cache/stagea"      # 容器里的只读包缓存 = stageA/cache/pkg
KEYS_IN = os.path.dirname(T.KEY_IN_CONTAINER)   # /psl/keys
SDK_INFO_IN = "/opt/psl-sdk/sdk-info.json"
MANIFEST_IN = "/opt/psl-sdk/manifest.txt"
ENTRY_IN = "/opt/psl-sdk/entry.sh"
KEY_PACKAGES = ("gcc", "binutils", "glibc", "cmake", "ninja", "meson", "python", "gdb", "git", "pkgconf",
                "openxr", "vulkan-headers", "vulkan-icd-loader", "glslang", "eigen", "systemd-libs", "pacman")
ROOTFS_WAIT = 30.0                  # stageA 正在重建 rootfs（清单与 SHA256SUMS 暂时不一致）时最多等这么久
DOWNLOAD_DIR_MIN_AGE = 600          # 清理包缓存里遗留的空 download-* 目录：只删 10 分钟前的

_warned = set()


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _warn_once(key: str, msg: str) -> None:
    if key not in _warned:
        _warned.add(key)
        C.warn(msg)


# ================================================================ 输入：stageA 产物与锁
def rootfs_snapshot(wait: float = ROOTFS_WAIT) -> Tuple[Optional[str], Dict[str, str]]:
    """一致地读一次 stageA rootfs：(SHA256SUMS 记录的 ext4 sha256, {包名: 版本})。

    packages.manifest 的 sha256 必须等于同一份 SHA256SUMS 里记录的值。stageA 重建 rootfs 时这两个文件会短暂
    不一致（先写清单、几分钟后才写 SHA256SUMS；包集合不变时清单内容其实不变），这时每 3 秒重读一次，最多等 wait 秒。
    """
    p = C.stagea_paths()
    deadline = time.time() + wait
    while True:
        problem = None
        ext4_sha = C.recorded_sha256(p["rootfs_sums"], ROOTFS_IMG)
        want = C.recorded_sha256(p["rootfs_sums"], "packages.manifest")
        try:
            raw = p["rootfs_manifest"].read_bytes()
        except OSError:
            raw = None
            problem = "缺少 %s（先在 stageA 里构建 rootfs：%s/rootfs/build-rootfs.sh）" % (p["rootfs_manifest"], C.STAGEA)
        if raw is not None and want and hashlib.sha256(raw).hexdigest() != want:
            problem = "%s 与 SHA256SUMS 不符（stageA 可能正在重建 rootfs，稍后再试）" % p["rootfs_manifest"]
        if problem is None:
            break
        if time.time() >= deadline:
            C.die(problem)
        C.debug(problem + "：3 秒后重读")
        time.sleep(3)
    pkgs = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        parts = line.split()
        if len(parts) < 2:
            C.die("%s 里有格式不对的行：%s" % (p["rootfs_manifest"], line))
        pkgs[parts[0]] = parts[1]
    if not pkgs:
        C.die("%s 里没有包" % p["rootfs_manifest"])
    return ext4_sha, pkgs


def rootfs_sha256() -> str:
    """stageA rootfs ext4 记录在 SHA256SUMS 里的 sha256（不重新计算；导出时在容器里再核对）。仅供参考/导出用。"""
    p = C.stagea_paths()
    C.require(p["rootfs_ext4"], "先在 stageA 里构建 rootfs：%s/rootfs/build-rootfs.sh" % C.STAGEA)
    sha = C.recorded_sha256(p["rootfs_sums"], ROOTFS_IMG)
    if not sha:
        C.die("%s 里没有 %s 的 sha256" % (p["rootfs_sums"], ROOTFS_IMG))
    return sha


def rootfs_packages() -> Dict[str, str]:
    """stageA rootfs 的包集合（packages.manifest：名字 → 版本），已核对 SHA256SUMS。"""
    return rootfs_snapshot()[1]


def package_set_hash(pkgs: Dict[str, str]) -> str:
    """rootfs 包集合哈希（规范化规则见模块文档）："名字 版本" 行按字节序排序、每行 \\n 结尾，整体 sha256。"""
    lines = sorted("%s %s" % (n, v) for n, v in pkgs.items())
    return C.sha256_text("".join(l + "\n" for l in lines))


def base_ref(rootfs_sha: str) -> str:
    return "%s:%s" % (BASE_REPO, rootfs_sha[:12])


def sdk_ref(lock_sha: str) -> str:
    return "%s:%s" % (C.SDK_REPO, lock_sha[:12])


def mirror_conf() -> Dict[str, object]:
    """stageA/rootfs/rootfs.conf 里的镜像站和仓库（shell 赋值语法）。"""
    conf = C.stagea_paths()["rootfs_conf"]
    C.require(conf, "stageA 的 rootfs.conf 不见了")
    vals = {}
    for line in conf.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        try:
            parts = shlex.split(v)
        except ValueError:
            continue
        vals[k.strip()] = parts[0] if parts else ""
    mirror = vals.get("ALARM_MIRROR")
    repos = (vals.get("ALARM_REPOS") or "").split()
    if not mirror or not repos:
        C.die("%s 里没有 ALARM_MIRROR / ALARM_REPOS" % conf)
    return {"mirror": mirror, "repos": repos}


def _stagea_lock() -> Tuple[Dict[str, str], Dict[str, str]]:
    """stageA/rootfs/packages.lock：({repo: 数据库 sha256}（"#db core <sha>"）, {包名: 锁定版本})。"""
    lock = C.stagea_paths()["packages_lock"]
    C.require(lock, "stageA 的 rootfs/packages.lock 不见了")
    dbs, vers = {}, {}
    for line in lock.read_text().splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "#db":
            dbs[parts[1]] = parts[2]
        elif len(parts) == 5 and not parts[0].startswith("#"):
            vers[parts[1]] = parts[2]
    if not dbs:
        C.die("%s 头部没有 #db 行" % lock)
    return dbs, vers


def stagea_db_shas() -> Dict[str, str]:
    """stageA/rootfs/packages.lock 头部记录的同步数据库 sha256（"#db core <sha>"）。"""
    return _stagea_lock()[0]


def check_lock_dbs() -> Dict[str, str]:
    """核对 stageA/cache/rootfs-lock-db/<repo>.db 的 sha256 与 stageA packages.lock 头部一致，返回 {repo: sha}。"""
    want = stagea_db_shas()
    dbdir = C.stagea_paths()["lock_db"]
    repos = mirror_conf()["repos"]
    for repo in repos:
        db = C.require(dbdir / (repo + ".db"), "stageA 的锁定数据库缺失（rootfs/build-rootfs.sh --relock 生成）")
        got = C.sha256_file(db)
        if want.get(repo) != got:
            C.die("锁定数据库 %s 的 sha256 与 stageA/rootfs/packages.lock 不符（记录 %s，实际 %s）"
                  % (db, want.get(repo), got))
    return {r: want[r] for r in repos}


def stagea_local_packages() -> List[str]:
    """stageA 预装的本地包的名字（stageA/rootfs/local-packages.txt：包名 sha256 路径）。它们不在 Arch Linux ARM
    的仓库里，也就不在锁定数据库里；rootfs 里有它们不算“没有按锁构建”。文件不存在 = 没有本地包。"""
    f = C.STAGEA / "rootfs" / "local-packages.txt"
    if not f.is_file():
        return []
    out = []
    for line in f.read_text().splitlines():
        parts = line.split()
        if parts and not parts[0].startswith("#"):
            out.append(parts[0])
    return out


def rootfs_db_problems(pkgs: Dict[str, str]) -> List[str]:
    """stageA rootfs 的包（packages.manifest；预装的本地包除外）必须正好是 stageA/rootfs/packages.lock 锁定的包、版本相同 ——
    也就是 rootfs 确实是按那份锁定数据库构建的（否则 SDK 会在新数据库上解析、装到旧 rootfs 上）。
    这不是 --relock 能修的：要在 stageA 里重建 rootfs。容器里 build-sdk.sh 还会对照真正的数据库再查一次。"""
    locked = _stagea_lock()[1]
    local = stagea_local_packages()
    diff = sorted(n for n in set(pkgs) | set(locked) if pkgs.get(n) != locked.get(n) and n not in local)
    if not diff:
        return []
    shown = ", ".join("%s rootfs=%s 锁=%s" % (n, pkgs.get(n, "-"), locked.get(n, "-")) for n in diff[:8])
    return ["stageA rootfs 与 stageA 的锁定数据库不一致（%d 个包：%s%s）：rootfs 不是按 stageA/rootfs/packages.lock "
            "构建的，先在 stageA 里重建 rootfs（rootfs/build-rootfs.sh）" % (len(diff), shown, "…" if len(diff) > 8 else "")]


def read_toplevel() -> List[str]:
    """sdk/packages.txt 的顶层包（去掉注释，保持顺序，去重）。"""
    C.require(PACKAGES_TXT, "SDK 的顶层包列表缺失")
    seen, out = set(), []
    for line in PACKAGES_TXT.read_text().splitlines():
        for name in line.split("#", 1)[0].split():
            if name not in seen:
                seen.add(name)
                out.append(name)
    if not out:
        C.die("%s 里没有包" % PACKAGES_TXT)
    return out


def toplevel_hash(names: Sequence[str]) -> str:
    return C.sha256_text("\n".join(sorted(names)) + "\n")


def parse_lock(path: Path = PACKAGES_LOCK) -> Dict[str, object]:
    """解析 sdk/packages.lock：{"db": {repo: sha}, "rootfs_packages": 包集合哈希, "toplevel": sha,
    "toplevel_names": [...], "entries": [(repo,名字,版本,文件,sha)], "legacy_rootfs": 旧格式的 #rootfs 值}。"""
    db, entries = {}, []
    hdr = {"db": db, "rootfs_packages": None, "legacy_rootfs": None, "toplevel": None, "toplevel_names": [],
           "entries": entries}
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "#db" and len(parts) == 3:
            db[parts[1]] = parts[2]
        elif parts[0] == "#rootfs-packages" and len(parts) >= 2:
            hdr["rootfs_packages"] = parts[1]
        elif parts[0] == "#rootfs" and len(parts) >= 2:
            hdr["legacy_rootfs"] = parts[1]          # 旧格式：把锁绑在 ext4 的字节上
        elif parts[0] == "#toplevel" and len(parts) >= 2:
            hdr["toplevel"] = parts[1]
            hdr["toplevel_names"] = parts[2:]
        elif parts[0].startswith("#"):
            continue
        elif len(parts) == 5:
            entries.append(tuple(parts))
        else:
            C.die("%s 里有格式不对的行：%s" % (path, line))
    return hdr


def lock_sha256() -> Optional[str]:
    return C.sha256_file(PACKAGES_LOCK) if PACKAGES_LOCK.exists() else None


def _recipe_files() -> List[Tuple[str, Path]]:
    """SDK 层的配方文件：(构建容器里 /tmp/psl-sdk/src 下的相对路径, 宿主文件)。

    _inputs() 正好把这些（外加决定镜像标签的 packages.lock）放进构建容器，build-sdk.sh 把 toolchain/* 和
    entry.sh 原样装进 /opt/psl-sdk、packages.txt 复制一份；recipe_sha256() 也只算这些。export-rootfs.sh 属于底座配方。
    """
    files = [("packages.txt", PACKAGES_TXT),
             ("in-container/build-sdk.sh", IN_CONTAINER / "build-sdk.sh"),
             ("in-container/entry.sh", IN_CONTAINER / "entry.sh")]
    files += [("toolchain/" + n, TOOLCHAIN_DIR / n) for n in TOOLCHAIN_FILES]
    for _, f in files:
        C.require(f, "SDK 配方文件缺失")
    return files


def base_recipe_sha256() -> str:
    """底座配方哈希：BASE_RECIPE_VERSION + export-rootfs.sh 的内容（底座标签 org.psl.sdk.base.recipe）。"""
    C.require(EXPORT_SCRIPT, "SDK 配方文件缺失")
    return C.sha256_text("psl-sdk-base-recipe %s\nin-container/export-rootfs.sh %s\n"
                         % (BASE_RECIPE_VERSION, C.sha256_file(EXPORT_SCRIPT)))


def recipe_sha256() -> str:
    """SDK 配方哈希：RECIPE_VERSION + 底座配方哈希 + _recipe_files() 的相对路径和内容。"""
    h = hashlib.sha256(("psl-sdk-recipe %s\nbase-recipe %s\n" % (RECIPE_VERSION, base_recipe_sha256())).encode())
    for rel, f in _recipe_files():
        h.update(("%s %s\n" % (rel, C.sha256_file(f))).encode())
    return h.hexdigest()


def lock_problems(lock: Dict[str, object], dbshas: Dict[str, str], pkgset: str) -> List[str]:
    """锁文件与当前输入（stageA 的锁定数据库、rootfs 包集合、packages.txt）不对应的地方 —— 都要 --relock。
    pkgset = 当前 rootfs 的包集合哈希。rootfs ext4 的字节变了（包集合没变）不算问题。"""
    probs = []
    if lock["db"] != dbshas:
        probs.append("锁里的同步数据库 sha256 与 stageA/rootfs/packages.lock 不同（stageA 重新锁定过）")
    if not lock.get("rootfs_packages"):
        probs.append("锁文件是旧格式（%s）" % ("#rootfs 绑定的是 ext4 的字节" if lock.get("legacy_rootfs")
                                            else "没有 #rootfs-packages"))
    elif lock["rootfs_packages"] != pkgset:
        probs.append("锁是对 rootfs 包集合 %s 解析的，stageA rootfs 的包集合现在是 %s"
                     % (str(lock["rootfs_packages"])[:12], pkgset[:12]))
    if lock["toplevel"] != toplevel_hash(read_toplevel()):
        probs.append("sdk/packages.txt 在上次 --relock 之后改过")
    if not lock["entries"]:
        probs.append("锁里没有包")
    return probs


# ================================================================ docker 小工具
def _inspect(ref: str) -> Optional[dict]:
    cp = C.docker("image", "inspect", ref, check=False, capture=True, timeout=30)
    if cp.returncode != 0:
        return None
    try:
        return json.loads(cp.stdout)[0]
    except (ValueError, IndexError):
        return None


def _labels(meta: Optional[dict]) -> Dict[str, str]:
    if not meta:
        return {}
    return (meta.get("Config") or {}).get("Labels") or {}


def _images(kind: str, *labels: str) -> List[dict]:
    """标签 org.psl.kind=<kind>（且带给定 label 过滤条件）的镜像：docker image inspect 的结果，按 Id 去重。"""
    args = ["image", "ls", "--no-trunc", "--format", "{{.ID}}", "--filter", "label=org.psl.kind=" + kind]
    for lab in labels:
        args += ["--filter", "label=" + lab]
    cp = C.docker(*args, check=False, capture=True)
    ids = list(dict.fromkeys(l.strip() for l in cp.stdout.splitlines() if l.strip()))
    if cp.returncode != 0 or not ids:
        return []
    cp = C.docker("image", "inspect", *ids, check=False, capture=True)
    try:
        metas = json.loads(cp.stdout or "[]")
    except ValueError:
        return []
    return [m for m in metas if _labels(m).get("org.psl.kind") == kind]


def _disk_usage(ref: str) -> str:
    """docker image ls 报的磁盘占用（containerd 镜像存储：解包后的快照 + 压缩层）。"""
    cp = C.docker("image", "ls", "--format", "{{.Size}}", ref, check=False, capture=True)
    return (cp.stdout.strip().splitlines() or ["?"])[0]


def _gib(n: Union[int, float]) -> str:
    return "%.2f GiB" % (float(n) / (1 << 30))


def _tar_bytes(entries: Sequence[Tuple[str, Union[bytes, Path], int]]) -> bytes:
    """内存里的 tar（docker cp - 用）：[(归档内路径, 内容或文件, 权限)]，自动补上级目录。"""
    buf = io.BytesIO()
    now = int(time.time())
    dirs = set()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for arc, data, mode in entries:
            parts = arc.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                d = "/".join(parts[:i])
                if d not in dirs:
                    dirs.add(d)
                    ti = tarfile.TarInfo(d)
                    ti.type, ti.mode, ti.mtime = tarfile.DIRTYPE, 0o755, now
                    tf.addfile(ti)
            raw = data.read_bytes() if isinstance(data, Path) else data
            ti = tarfile.TarInfo(arc)
            ti.size, ti.mode, ti.mtime = len(raw), mode, now
            tf.addfile(ti, io.BytesIO(raw))
    return buf.getvalue()


def _env_file(values: Dict[str, object]) -> bytes:
    return "".join("%s=%s\n" % (k, shlex.quote(str(v))) for k, v in values.items()).encode()


class _BuildLock:
    """同一时间只允许一个 psl sdk build / clean（out/sdk-build.lock，flock）。"""

    def __enter__(self):
        C.OUT.mkdir(parents=True, exist_ok=True)
        self.f = open(str(C.OUT / "sdk-build.lock"), "w")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            C.die("另一个 psl sdk build/clean 正在运行（%s）" % (C.OUT / "sdk-build.lock"))
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()
        return False


class _Container:
    """临时构建容器：docker create + docker cp（输入 tar）+ docker start -a；退出时一定 docker rm -f。

    caches=True（relock/fetch）：挂载两个包缓存、联网，用完即删、不 commit。
    caches=False（build）：没有任何绑定挂载、--network none —— 要 commit 的容器不能有绑定挂载，否则
    Docker Desktop 记录绑定的标签（desktop.docker.io/binds/*，含宿主路径）会被 commit 进镜像。包文件由
    put_files() 用 docker cp 放进去，脚本装完自己删掉。
    """

    def __init__(self, image: str, mode: str, inputs: bytes, caches: bool):
        self.name = "psl-sdk-%s-%d-%d" % (mode, os.getpid(), int(time.time()))
        self.image, self.mode, self.inputs, self.caches = image, mode, inputs, caches

    def __enter__(self):
        args = ["create", "--name", self.name, "--platform", C.PLATFORM, "--pull", "never",
                "--hostname", "psl-sdk-build"]
        if self.caches:
            C.PKG_CACHE.mkdir(parents=True, exist_ok=True)
            args += ["-v", "%s:%s" % (C.PKG_CACHE, CACHE_IN)]
            stagea_pkg = C.stagea_paths()["pkg_cache"]
            if stagea_pkg.is_dir():
                args += ["-v", "%s:%s:ro" % (stagea_pkg, STAGEA_CACHE_IN)]
        else:
            args += ["--network", "none"]
        args += [self.image, "bash", "/tmp/psl-sdk/src/in-container/build-sdk.sh", self.mode]
        C.docker(*args, capture=True)
        try:
            C.docker("cp", "-", self.name + ":/tmp", input=self.inputs, text=False, capture=True)
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def put_files(self, dest: str, files: Sequence[Tuple[str, Path]]) -> None:
        """把宿主文件流式打成 tar 交给 docker cp -（不在内存或磁盘上攒整个归档）。

        docker cp 中途退出时写管道会 BrokenPipeError：转成 PslError，带上 docker 自己的错误输出。"""
        C.docker_config_dir()
        cmd = ["docker", "cp", "-", "%s:%s" % (self.name, dest)]
        C.debug("$ " + C.quote(cmd) + "  < tar(%d 个文件)" % len(files))
        errf = tempfile.TemporaryFile()
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errf)
        write_err = None
        try:
            with tarfile.open(fileobj=proc.stdin, mode="w|", format=tarfile.GNU_FORMAT) as tf:
                for arcname, path in files:
                    ti = tf.gettarinfo(str(path), arcname=arcname)
                    ti.uid = ti.gid = 0
                    ti.uname = ti.gname = "root"
                    ti.mode = 0o644
                    with open(str(path), "rb") as f:
                        tf.addfile(ti, f)
        except OSError as e:               # BrokenPipeError（docker cp 已退出）或读宿主文件失败
            write_err = e
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            rc = proc.wait()
            errf.seek(0)
            err = errf.read().decode("utf-8", "replace").strip()
            errf.close()
        if rc != 0 or write_err is not None:
            what = "退出码 %d" % rc if rc != 0 else ""
            if write_err is not None:
                what = (what + "；" if what else "") + "%s: %s" % (type(write_err).__name__, write_err)
            C.die("docker cp 包文件失败（%s）%s" % (what, ("：" + err[-500:]) if err else ""))

    def start(self) -> int:
        # 容器的 stdout 也转到 stderr：psl sdk build 的 stdout 只有镜像名
        return C.docker("start", "-a", self.name, check=False, stdout=2).returncode

    def fetch(self, path: str) -> bytes:
        cp = C.docker("cp", self.name + ":" + path, "-", text=False, capture=True)
        with tarfile.open(fileobj=io.BytesIO(cp.stdout)) as tf:
            for m in tf.getmembers():
                if m.isfile():
                    return tf.extractfile(m).read()
        C.die("容器里没有 %s" % path)
        return b""

    def __exit__(self, *exc):
        if os.environ.get("PSL_KEEP_BUILD_CONTAINER") and exc[0] is not None:
            C.warn("保留构建容器 %s 以便调试（用完 docker rm -f %s）" % (self.name, self.name))
            return False
        C.docker("rm", "-f", self.name, check=False, capture=True)
        return False


def _inputs(env: Dict[str, object], with_lock: bool) -> bytes:
    """放进构建容器 /tmp/psl-sdk 的输入（tar，内存里）：配方文件、（锁）、锁定数据库、rootfs 清单、参数。"""
    files = [("psl-sdk/src/" + rel, f, 0o755 if f.suffix == ".sh" else 0o644) for rel, f in _recipe_files()]
    if with_lock:
        files.append(("psl-sdk/src/packages.lock", PACKAGES_LOCK, 0o644))
    dbdir = C.stagea_paths()["lock_db"]
    for repo in mirror_conf()["repos"]:
        files.append(("psl-sdk/lockdb/%s.db" % repo, dbdir / (repo + ".db"), 0o644))
    files.append(("psl-sdk/rootfs.manifest", C.stagea_paths()["rootfs_manifest"], 0o644))
    files.append(("psl-sdk/env", _env_file(env), 0o644))
    return _tar_bytes(files)


def _common_env(dbshas: Dict[str, str], pkgset: str) -> Dict[str, object]:
    mc = mirror_conf()
    return {"MIRROR": mc["mirror"], "REPOS": " ".join(mc["repos"]),
            "DB_SHAS": " ".join("%s:%s" % (r, dbshas[r]) for r in mc["repos"]), "ROOTFS_PACKAGES": pkgset,
            "ROOTFS_LOCAL_PACKAGES": " ".join(stagea_local_packages())}


# ================================================================ 底座镜像
_TREE_SKIP = {"./dev", "./proc", "./sys", "./.dockerenv", "./etc/hostname", "./etc/hosts", "./etc/resolv.conf",
              "./etc/mtab"}          # docker 运行容器时管理的路径
_TREE_SKIP_MTIME = {".", "./etc"}    # 上面那些路径所在的目录


def _parse_tree(text: str) -> Dict[str, Tuple[str, ...]]:
    """stageA tree.list 的格式：'%M %U %G %s %T@ %p -> %l'。"""
    out = {}
    for line in text.splitlines():
        head, _, link = line.partition(" -> ")
        parts = head.split(" ", 5)
        if len(parts) != 6:
            continue
        mode, uid, gid, size, mtime, path = parts
        out[path] = (mode, uid, gid, size, mtime.split(".")[0], link)
    return out


def _verify_base(ref: str, caps_src: List[str], rootfs_pkgs: Dict[str, str]) -> None:
    """导入后的核对：包集合、文件 capability、与 stageA 的 tree.list（元数据）和 tree.sha256（内容）逐条比对。"""
    script = r"""set -e
echo '##Q'; pacman -Q 2>/dev/null
echo '##CAP'; getcap -r /usr 2>/dev/null | LC_ALL=C sort || true
echo '##TREE'; cd / && find . -xdev \( -path ./proc -o -path ./sys -o -path ./dev \) -prune -o -printf '%M %U %G %s %T@ %p -> %l\n'
echo '##SHA'; cd / && find . -xdev \( -path ./proc -o -path ./sys -o -path ./dev \) -prune -o -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum
"""
    cp = C.docker("run", "--rm", "--pull", "never", "--platform", C.PLATFORM, "--network", "none",
                  ref, "bash", "-c", script, capture=True, text=False)
    verify_tree_listing(cp.stdout.decode("utf-8", "surrogateescape"), caps_src, rootfs_pkgs, what="底座镜像")


def verify_tree_listing(out: str, caps_src: List[str], rootfs_pkgs: Dict[str, str], what: str = "SDK 根的底座") -> None:
    """底座核对的比较部分（Docker 底座镜像和 Builder VM 的 SDK 根共用）：out 是 ##Q（pacman -Q）、##CAP（getcap -r /usr）、
    ##TREE（find -printf '%M %U %G %s %T@ %p -> %l'）、##SHA（sha256sum）四段。"""
    sec, cur = {"##Q": [], "##CAP": [], "##TREE": [], "##SHA": []}, None
    for line in out.splitlines():
        if line in sec:
            cur = line
        elif cur:
            sec[cur].append(line)
    got = dict(l.split()[:2] for l in sec["##Q"] if l.strip())
    if got != rootfs_pkgs:
        C.die("%s的包集合与 stageA packages.manifest 不同" % what)
    if sorted(sec["##CAP"]) != sorted(caps_src):
        C.die("文件 capability 没有完整导入：源 %s，镜像 %s" % (caps_src, sec["##CAP"]))
    tree_list = C.stagea_paths()["rootfs_dir"] / "tree.list"
    if not tree_list.exists():
        C.warn("没有 %s，跳过逐条比对" % tree_list)
        return
    want = _parse_tree(tree_list.read_text(encoding="utf-8", errors="surrogateescape"))
    have = _parse_tree("\n".join(sec["##TREE"]))
    bad = []
    for path in sorted(set(want) | set(have)):
        if path in _TREE_SKIP:
            continue
        a, b = want.get(path), have.get(path)
        if a is None or b is None:
            bad.append("%s 只在%s里" % (path, "副本" if a is None else "stageA tree.list"))
            continue
        for i, field in enumerate(("权限", "uid", "gid", "大小", "mtime", "软链接")):
            if a[i] == b[i]:
                continue
            if field == "大小" and a[0].startswith("d"):
                continue                                   # 目录大小取决于文件系统
            if field == "mtime" and path in _TREE_SKIP_MTIME:
                continue
            if field == "权限" and path == ".":
                continue
            bad.append("%s %s: %s ≠ %s" % (path, field, a[i], b[i]))
    if bad:
        C.die("%s与 stageA tree.list 不一致（%d 处）：\n  %s" % (what, len(bad), "\n  ".join(bad[:20])))
    # 内容：每个普通文件的 sha256 与 stageA 的 tree.sha256 相同（防止导出时 ext4 正被改写等情况）
    nsha = 0
    tree_sha = C.stagea_paths()["rootfs_dir"] / "tree.sha256"
    if tree_sha.exists():
        def parse_sha(lines):
            d = {}
            for line in lines:
                h, sep, path = line.partition("  ")
                if sep and len(h) == 64:
                    d[path] = h
            return d
        want_sha = parse_sha(tree_sha.read_text(encoding="utf-8", errors="surrogateescape").splitlines())
        have_sha = parse_sha(sec["##SHA"])
        bad = ["%s 内容不同" % p for p in sorted(set(want_sha) | set(have_sha))
               if p not in _TREE_SKIP and want_sha.get(p) != have_sha.get(p)]
        if bad:
            C.die("%s的文件内容与 stageA tree.sha256 不一致（%d 处）：\n  %s" % (what, len(bad), "\n  ".join(bad[:20])))
        nsha = len(set(want_sha) - _TREE_SKIP)
    else:
        C.warn("没有 %s，跳过逐文件内容核对" % tree_sha)
    C.info(what + "核对通过：%d 个包；%d 个文件 capability；%d 个条目的元数据与 stageA tree.list 一致；"
           "%d 个文件的 sha256 与 tree.sha256 一致" % (len(got), len(caps_src), len(set(want) - _TREE_SKIP), nsha))


def _base_tags(meta: dict) -> List[str]:
    return [t for t in meta.get("RepoTags") or [] if t.startswith(BASE_REPO + ":")]


def _verified_base_ref(meta: dict) -> Optional[str]:
    """底座的正式标签（核对通过后才打的那个）；只有临时 -unverified 标签或没有标签的不算。"""
    tags = [t for t in _base_tags(meta) if not t.endswith(UNVERIFIED)]
    return tags[0] if tags else None


def find_base(pkgset: str, base_recipe: Optional[str] = None) -> Optional[dict]:
    """可复用的底座：包集合哈希和底座配方都对得上、有正式标签。多个时优先当前 SDK 镜像用的那个，其次最新的。"""
    base_recipe = base_recipe or base_recipe_sha256()
    cands = [m for m in _images("sdk-base", "org.psl.rootfs.packages=" + pkgset,
                                "org.psl.sdk.base.recipe=" + base_recipe) if _verified_base_ref(m)]
    if not cands:
        return None
    cur = _labels(_inspect(C.SDK_IMAGE)).get("org.psl.sdk.base.id")
    cands.sort(key=lambda m: (m.get("Id") == cur, m.get("Created") or ""), reverse=True)
    return cands[0]


def ensure_base(rootfs_sha: Optional[str] = None, pkgs: Optional[Dict[str, str]] = None) -> str:
    """包集合与当前 stageA rootfs 相同、底座配方相同的底座：有就复用（不管它导出自哪一次 rootfs 构建），
    没有才从当前 stageA rootfs ext4 导入并核对。返回镜像引用 psl-sdk-base:<sha12>。"""
    if pkgs is None or rootfs_sha is None:
        snap_sha, snap_pkgs = rootfs_snapshot()
        rootfs_sha = rootfs_sha or snap_sha
        pkgs = snap_pkgs if pkgs is None else pkgs
    pkgset, brecipe = package_set_hash(pkgs), base_recipe_sha256()
    found = find_base(pkgset, brecipe)
    if found:
        ref = _verified_base_ref(found)
        src = _labels(found).get("org.psl.rootfs.sha256") or "?"
        note = "" if src == rootfs_sha else "；当前 stageA rootfs %s 的字节不同，但包集合相同" % str(rootfs_sha)[:12]
        C.info("复用底座 %s（rootfs 包集合 %s，底座导出自 rootfs %s%s）" % (ref, pkgset[:12], src[:12], note))
        return ref
    rootfs_sha = rootfs_sha256() if not rootfs_sha else rootfs_sha
    C.require(C.stagea_paths()["rootfs_ext4"], "先在 stageA 里构建 rootfs：%s/rootfs/build-rootfs.sh" % C.STAGEA)
    ref = base_ref(rootfs_sha)
    tmp = ref + UNVERIFIED
    host = C.host_alarm_image()
    rootfs_dir = C.stagea_paths()["rootfs_dir"]
    C.info("没有包集合为 %s 的底座：构建 %s（%s 只读 loop 挂载 → tar 流 → docker import，不落盘；先导入为 %s）"
           % (pkgset[:12], ref, ROOTFS_IMG, tmp))
    C.docker_config_dir()          # 导出只含 {} 的 DOCKER_CONFIG：下面的 Popen 继承它
    producer_cmd = ["docker", "run", "--rm", "--privileged", "--pull", "never", "--platform", C.PLATFORM,
                    "--network", "none",
                    "-v", "%s:/h/rootfs:ro" % rootfs_dir, "-v", "%s:/h/sdk:ro" % IN_CONTAINER,
                    host, "bash", "/h/sdk/export-rootfs.sh", rootfs_sha]
    C.debug("$ " + C.quote(producer_cmd))
    t0 = time.time()
    try:
        errf = tempfile.TemporaryFile()
        prod = subprocess.Popen(producer_cmd, stdout=subprocess.PIPE, stderr=errf)
        imp = None
        try:
            imp = C.docker("import", "--platform", C.PLATFORM,
                           "-m", "PSL rootfs %s (stageA) for psl sdk" % rootfs_sha[:12],
                           "-c", "ENV LANG=C.UTF-8", "-c", 'CMD ["/bin/bash"]',
                           "-c", "LABEL org.psl.kind=sdk-base",
                           "-c", "LABEL org.psl.rootfs.sha256=%s" % rootfs_sha,
                           "-c", "LABEL org.psl.rootfs.packages=%s" % pkgset,
                           "-c", "LABEL org.psl.sdk.base.recipe=%s" % brecipe,
                           "-", tmp, stdin=prod.stdout, check=False, capture=True)
        finally:
            if prod.stdout:
                prod.stdout.close()
            rc = prod.wait()
            errf.seek(0)
            err = errf.read().decode("utf-8", "replace")
            errf.close()
        for line in err.splitlines():
            if not line.startswith("PSL-CAP "):
                C.info("  " + line)
        caps = [l[len("PSL-CAP "):] for l in err.splitlines() if l.startswith("PSL-CAP ")]
        if rc != 0 or imp is None or imp.returncode != 0:
            detail = imp.stderr.strip() if imp is not None and imp.stderr else ""
            C.die("底座镜像导入失败（导出退出码 %d）%s" % (rc, ("：" + detail) if detail else ""))
        C.info("已导入 %s（%.0f 秒），开始核对" % (tmp, time.time() - t0))
        _verify_base(tmp, caps, pkgs)
        C.docker("tag", tmp, ref, capture=True)
    except BaseException:
        if C.image_exists(tmp):
            C.docker("rmi", tmp, check=False, capture=True)     # 没核对完（失败、Ctrl-C）的导入不留下
        raise
    C.docker("rmi", tmp, check=False, capture=True)             # 只去掉临时标签（镜像留在正式标签下）
    C.info("底座 %s 核对通过（包集合 %s）" % (ref, pkgset[:12]))
    return ref


# ================================================================ relock
def relock(base: str, dbshas: Dict[str, str], pkgs: Dict[str, str]) -> bool:
    """Docker 路径：在底座镜像的临时容器里解析顶层包的闭包（减去 rootfs）并写 sdk/packages.lock。返回锁文件内容是否变了。"""
    names = read_toplevel()
    env = _common_env(dbshas, package_set_hash(pkgs))
    C.info("--relock：在底座里用锁定的同步数据库解析 %d 个顶层包的闭包" % len(names))
    with _Container(base, "relock", _inputs(env, with_lock=False), caches=True) as ctr:
        rc = ctr.start()
        if rc != 0:
            C.die("解析失败（退出码 %d，见上面的输出）" % rc)
        resolved = ctr.fetch("/tmp/psl-sdk/resolved").decode()
    return write_lock(resolved, dbshas, pkgs, names)


def relock_builder() -> bool:
    """Builder VM 路径（M5.8 之后）：同样的输入核对，然后在虚拟机里的 SDK 底座（stageA rootfs 的复制，核对过 tree.list）
    上的一次性 overlay 里原样运行 build-sdk.sh relock（联网；包缓存可写），写锁的规则与 Docker 路径相同（write_lock）。"""
    from psl import builder as BV
    dbshas = check_lock_dbs()
    rootfs_sha, pkgs = rootfs_snapshot()
    probs = rootfs_db_problems(pkgs)
    if probs:
        C.die("\n  ".join(probs))
    if not rootfs_sha:
        rootfs_sha = rootfs_sha256()
    names = read_toplevel()
    env = _common_env(dbshas, package_set_hash(pkgs))
    C.info("--relock（Builder VM）：在 SDK 底座里用锁定的同步数据库解析 %d 个顶层包的闭包" % len(names))
    with BV.vm_session() as p:
        resolved = BV.sdkbase_run(p, "relock", env, rootfs_sha, pkgs)
    return write_lock(resolved, dbshas, pkgs, names)


def parse_resolved(resolved: str, dbshas: Dict[str, str], pkgs: Dict[str, str],
                   names: Sequence[str]) -> List[Tuple[str, ...]]:
    """build-sdk.sh relock 的结果（"repo 名字 版本 文件名 sha256"）→ 按名字排序的锁条目；格式不对、混进 rootfs 已有的包、
    漏了顶层包时报错。"""
    entries = []
    for line in resolved.splitlines():
        parts = line.split()
        if len(parts) != 5 or parts[0] not in dbshas or len(parts[4]) != 64:
            C.die("解析结果里有格式不对的行：%s" % line)
        if parts[1] in pkgs:
            C.die("闭包里出现了 rootfs 已有的包 %s" % parts[1])
        entries.append(tuple(parts))
    entries.sort(key=lambda e: e[1])
    resolved_names = {e[1] for e in entries}
    missing = [n for n in names if n not in pkgs and n not in resolved_names]
    if missing:
        C.die("顶层包没有出现在解析结果里：%s" % " ".join(missing))
    return entries


def lock_body(entries: Sequence[Sequence[str]], dbshas: Dict[str, str], pkgs: Dict[str, str],
              names: Sequence[str], mc: Optional[Dict[str, object]] = None) -> List[str]:
    """锁文件除第一行（生成时间）以外的全部内容。两个后端写出的锁只由这些输入决定。"""
    mc = mc or mirror_conf()
    body = ["# 镜像站: %s" % mc["mirror"]]
    body += ["#db %s %s" % (r, dbshas[r]) for r in mc["repos"]]           # type: ignore[union-attr]
    body += ["#rootfs-packages %s" % package_set_hash(pkgs),
             "#toplevel %s %s" % (toplevel_hash(names), " ".join(names)),
             "# #rootfs-packages = stageA rootfs 包集合的哈希：packages.manifest 的 \"名字 版本\" 行按字节序排序、"
             "每行以换行结尾后的 sha256",
             "#   （= grep -v '^#' packages.manifest | awk 'NF {print $1\" \"$2}' | LC_ALL=C sort | sha256sum）。"
             "包集合不变时 stageA 重建 rootfs 不影响本锁。",
             "# 顶层包（sdk/packages.txt）的依赖闭包减去 rootfs 已有的 %d 个包（stageA/out/rootfs/packages.manifest）"
             % len(pkgs),
             "# repo name version filename sha256"]
    body += [" ".join(e) for e in entries]
    return body


def lock_body_of(text: str) -> List[str]:
    """已有锁文件的正文（去掉第一行的生成时间）：relock 拿它和新的解析结果比，相同就不改写。"""
    return text.splitlines()[1:]


def write_lock(resolved: str, dbshas: Dict[str, str], pkgs: Dict[str, str], names: Sequence[str]) -> bool:
    """把解析结果写成 sdk/packages.lock（两个后端共用）。正文与现有锁相同就不改写（锁哈希不变），返回是否改写了。"""
    entries = parse_resolved(resolved, dbshas, pkgs, names)
    body = lock_body(entries, dbshas, pkgs, names)
    old = lock_body_of(PACKAGES_LOCK.read_text()) if PACKAGES_LOCK.exists() else None
    if old == body:
        C.info("解析结果与现有 sdk/packages.lock 相同（%d 个包），锁文件不变" % len(entries))
        return False
    stamp = _utc_now()
    text = "\n".join(["# 由 psl sdk build --relock 于 %s 生成。不要手改。" % stamp] + body) + "\n"
    tmp = PACKAGES_LOCK.with_name(PACKAGES_LOCK.name + ".tmp")
    C.write_text(tmp, text)
    os.replace(str(tmp), str(PACKAGES_LOCK))
    C.info("已写 %s：%d 个包（rootfs 之外）" % (C.rel(PACKAGES_LOCK), len(entries)))
    return True


# ================================================================ build
def lock_files(lock: Dict[str, object]) -> Tuple[List[Tuple[str, Path]], List[str]]:
    """在宿主的两个包缓存里找锁里的包文件（核对 sha256）和它的 .sig：返回 ([(文件名, 路径)], [缺失的文件名])。

    .sig 也要：pacman 在 SigLevel 要求包签名时，缓存里没有 .sig 就会重新下载包（即使数据库里有 PGPSIG）。
    """
    dirs = [C.PKG_CACHE, C.stagea_paths()["pkg_cache"]]
    found, missing = [], []
    for repo, name, ver, fname, sha in lock["entries"]:
        path = next((d / fname for d in dirs if (d / fname).is_file()), None)
        sig = next((d / (fname + ".sig") for d in dirs if (d / (fname + ".sig")).is_file()), None)
        if path is None or sig is None:
            missing.append(fname if path is None else fname + ".sig")
            continue
        got = C.sha256_file(path)
        if got != sha:
            C.die("缓存里的 %s sha256 不符（锁 %s，实际 %s）" % (path, sha, got))
        found += [(fname, path), (fname + ".sig", sig)]
    return found, missing


def fetch(base: str, env: Dict[str, object]) -> None:
    """按锁定版本把缓存里缺的包下载到 devtools/cache/pkg（临时容器，挂载缓存，不 commit）。"""
    with _Container(base, "fetch", _inputs(env, with_lock=True), caches=True) as ctr:
        rc = ctr.start()
        if rc != 0:
            C.die("下载锁定的包失败（退出码 %d，见上面的输出）" % rc)


def build(relock_first: bool = False, force: bool = False) -> str:
    """psl sdk build 的实现，返回 psl-sdk:<锁哈希前 12 位>。

    顺序：核对输入（锁定数据库、rootfs 包集合、rootfs 与数据库一致）→（--relock 时才先要底座、重新解析）→
    核对锁 → 镜像已存在且配方相同就什么都不做 → 需要构建时才找/建底座 → 构建 → 清理被顶替的镜像。
    """
    with _BuildLock():
        dbshas = check_lock_dbs()
        rootfs_sha, pkgs = rootfs_snapshot()
        pkgset = package_set_hash(pkgs)
        probs = rootfs_db_problems(pkgs)
        if probs:
            C.die("\n  ".join(probs))
        C.info("stageA rootfs：%d 个包，包集合 %s（ext4 %s，仅供参考）；锁定数据库与 stageA/rootfs/packages.lock 一致（%s）"
               % (len(pkgs), pkgset[:12], str(rootfs_sha)[:12],
                  " ".join("%s:%s" % (r, s[:12]) for r, s in dbshas.items())))
        base = None
        if relock_first:
            base = ensure_base(rootfs_sha, pkgs)
            relock(base, dbshas, pkgs)
        if not PACKAGES_LOCK.exists():
            C.die("没有 %s：先运行 psl sdk build --relock" % C.rel(PACKAGES_LOCK))
        lock = parse_lock()
        probs = lock_problems(lock, dbshas, pkgset)
        if probs:
            C.die("sdk/packages.lock 与当前输入不对应：\n  %s\n  运行 psl sdk build --relock"
                  % "\n  ".join(probs))
        clash = sorted(e[1] for e in lock["entries"] if e[1] in pkgs)
        if clash:
            C.die("sdk/packages.lock 里有 rootfs 已有的包：%s（运行 --relock）" % " ".join(clash))
        lsha, recipe = lock_sha256(), recipe_sha256()
        ref = sdk_ref(lsha)
        old = _inspect(ref)
        if old and not force:
            if _labels(old).get("org.psl.sdk.recipe") == recipe:
                if _tag_latest(ref):
                    _clean_after_build()
                C.info("%s 已是最新（锁 %s，配方 %s），不需要重建；--force 可强制重建"
                       % (ref, lsha[:12], recipe[:12]))
                return ref
            C.info("%s 存在，但 SDK 配方（sdk/in-container、sdk/toolchain、sdk/packages.txt）改过：重建" % ref)
        if base is None:
            base = ensure_base(rootfs_sha, pkgs)
        base_meta = _inspect(base) or {}
        base_labels = _labels(base_meta)
        created = _utc_now()
        env = _common_env(dbshas, pkgset)
        env.update({"LOCK_SHA256": lsha, "RECIPE_SHA256": recipe, "BASE_IMAGE": base,
                    "BASE_IMAGE_ID": base_meta.get("Id", ""),
                    "BASE_ROOTFS_SHA256": base_labels.get("org.psl.rootfs.sha256", ""),
                    "BASE_RECIPE_SHA256": base_labels.get("org.psl.sdk.base.recipe", ""),
                    "IMAGE": ref, "CREATED": created, "N_ROOTFS": len(pkgs), "N_LOCK": len(lock["entries"])})
        t0 = time.time()
        files, missing = lock_files(lock)
        if missing:
            C.info("缓存里缺 %d 个锁定的包，先按锁定版本下载到 %s" % (len(missing), C.rel(C.PKG_CACHE)))
            fetch(base, env)
            files, missing = lock_files(lock)
            if missing:
                C.die("下载后仍缺包文件：%s" % " ".join(missing))
        C.info("构建 %s：在 %s 里离线安装锁定的 %d 个包（包文件已核对 sha256，连同 .sig 来自 %s 和 stageA/cache/pkg）"
               % (ref, base, len(lock["entries"]), C.rel(C.PKG_CACHE)))
        with _Container(base, "build", _inputs(env, with_lock=True), caches=False) as ctr:
            ctr.put_files(CACHE_IN, files)
            rc = ctr.start()
            if rc != 0:
                C.die("SDK 构建失败（退出码 %d，见上面的输出）" % rc)
            changes = ["WORKDIR /work", "ENV LANG=C.UTF-8", 'CMD ["/bin/bash", "-l"]',
                       "LABEL org.psl.kind=sdk",
                       "LABEL org.psl.sdk.lock=%s" % lsha,
                       "LABEL org.psl.sdk.recipe=%s" % recipe,
                       "LABEL org.psl.rootfs.packages=%s" % pkgset,
                       "LABEL org.psl.rootfs.sha256=%s" % base_labels.get("org.psl.rootfs.sha256", ""),
                       "LABEL org.psl.sdk.base=%s" % base,
                       "LABEL org.psl.sdk.base.id=%s" % base_meta.get("Id", ""),
                       "LABEL org.psl.sdk.entry=%s" % ENTRY_IN,
                       "LABEL org.psl.sdk.created=%s" % created]
            args = ["commit"]
            for c in changes:
                args += ["--change", c]
            args += ["-m", "psl sdk build: lock %s on %s" % (lsha[:12], base), ctr.name, ref]
            C.docker(*args, capture=True)
        new_id = C.image_id(ref)
        _tag_latest(ref)
        C.info("已生成 %s 并标记 %s（%.0f 秒）：镜像 %s，磁盘占用 %s"
               % (ref, C.SDK_REPO + ":latest", time.time() - t0, (new_id or "?")[:19], _disk_usage(ref)))
        _clean_after_build()
        return ref


def _tag_latest(ref: str) -> bool:
    """psl-sdk:latest → ref。返回标签是否移动了。"""
    latest = C.SDK_REPO + ":latest"
    if C.image_id(latest) != C.image_id(ref):
        C.docker("tag", ref, latest, capture=True)
        return True
    return False


# ================================================================ 清理
def _rmi(ref: str) -> Tuple[bool, str]:
    cp = C.docker("rmi", ref, check=False, capture=True)
    return cp.returncode == 0, (cp.stderr or "").strip()


def _remove_image(meta: dict, repo: str, dry_run: bool) -> Tuple[bool, str]:
    """删一个镜像：先去掉它在 repo 里的标签，没有别的标签了再按 id 删。正被容器使用时 docker 拒绝（不加 -f）。
    返回 (是否删掉/将删掉, 说明)。"""
    tags = [t for t in meta.get("RepoTags") or [] if t.startswith(repo + ":")]
    others = [t for t in meta.get("RepoTags") or [] if not t.startswith(repo + ":")]
    if dry_run:
        return (not others), ("还有别的标签 %s，只会去掉 %s" % (" ".join(others), " ".join(tags)) if others else "")
    for t in tags:
        ok, err = _rmi(t)
        if not ok:
            return False, err[-300:]
    if others:
        return False, "还有别的标签 %s：只去掉了 %s" % (" ".join(others), " ".join(tags))
    if C.image_id(meta["Id"]):
        ok, err = _rmi(meta["Id"])
        if not ok:
            return False, err[-300:]
    return True, ""


def _clean_download_dirs(dry_run: bool) -> int:
    """包缓存里遗留的空 download-XXXXXX 目录（pacman 7 的 DownloadUser 临时目录，要下载的包都已在缓存里时不删）。
    只删 10 分钟前建的空目录 —— 别的容器正在用的下载目录要么更新、要么不空；rmdir 本身也只删空目录。"""
    n = 0
    now = time.time()
    for d in sorted(C.PKG_CACHE.glob("download-*")):
        try:
            if not d.is_dir() or d.is_symlink() or now - d.stat().st_mtime < DOWNLOAD_DIR_MIN_AGE:
                continue
            if any(d.iterdir()):
                continue
            if not dry_run:
                d.rmdir()
            n += 1
        except OSError:
            continue
    return n


def clean(dry_run: bool = False) -> Tuple[List[str], List[str]]:
    """删掉被顶替的 SDK 镜像和不再被引用的底座。返回 ([删掉/将删掉的], [跳过的及原因])。

    - SDK 镜像（标签 org.psl.kind=sdk）：锁不是当前的 sdk/packages.lock，或者已经没有任何标签的 → 删。
      psl-sdk:latest（common.SDK_IMAGE）指向的镜像和当前锁对应的 psl-sdk:<锁哈希> 永远保留。
    - 底座（org.psl.kind=sdk-base）：不被任何剩下的 SDK 镜像引用（标签 org.psl.sdk.base.id，旧镜像按
      org.psl.sdk.base 的名字解析）→ 删；没核对完的 -unverified 导入也在这里删掉。
    - 正被容器使用的镜像 docker 会拒绝删除：跳过并警告。没有这两种 org.psl.kind 标签的镜像一概不碰。
    - 顺带删掉包缓存里遗留的空 download-* 目录（10 分钟前的）。
    """
    lsha = lock_sha256()
    keep = {i for i in (C.image_id(C.SDK_IMAGE), C.image_id(C.SDK_REPO + ":latest"),
                        C.image_id(sdk_ref(lsha)) if lsha else None) if i}
    removed, skipped = [], []

    def name(m):
        return " ".join(m.get("RepoTags") or []) or "<无标签>"

    sdk_imgs = _images("sdk")
    remaining = []
    for m in sdk_imgs:
        lab = _labels(m)
        if m["Id"] in keep or (lab.get("org.psl.sdk.lock") == lsha and m.get("RepoTags")):
            remaining.append(m)
            continue
        ok, why = _remove_image(m, C.SDK_REPO, dry_run)
        desc = "SDK %s %s（锁 %s）" % (m["Id"][7:19], name(m), str(lab.get("org.psl.sdk.lock"))[:12])
        if ok:
            removed.append(desc)
        else:
            skipped.append("%s：%s" % (desc, why))
            if C.image_id(m["Id"]):
                remaining.append(m)
    referenced = set()
    for m in remaining:
        lab = _labels(m)
        bid = lab.get("org.psl.sdk.base.id") or (C.image_id(lab["org.psl.sdk.base"]) if lab.get("org.psl.sdk.base")
                                                  else None)
        if bid:
            referenced.add(bid)
    for m in _images("sdk-base"):
        if m["Id"] in referenced:
            continue
        ok, why = _remove_image(m, BASE_REPO, dry_run)
        desc = "底座 %s %s（包集合 %s，导出自 rootfs %s）" % (
            m["Id"][7:19], name(m), str(_labels(m).get("org.psl.rootfs.packages"))[:12],
            str(_labels(m).get("org.psl.rootfs.sha256"))[:12])
        (removed if ok else skipped).append(desc if ok else "%s：%s" % (desc, why))
    ndl = _clean_download_dirs(dry_run)
    if ndl:
        removed.append("包缓存里 %d 个遗留的空 download-* 目录" % ndl)
    return removed, skipped


def _clean_after_build() -> None:
    try:
        removed, skipped = clean(dry_run=False)
    except C.PslError as e:
        C.warn("清理旧镜像失败：%s" % e)
        return
    for r in removed:
        C.info("已删除 " + r)
    for s in skipped:
        C.warn("没有删除 " + s + "（psl sdk clean 可以稍后再试）")


# ================================================================ 给其它模块的 API
def _stale_reasons(labels: Dict[str, str]) -> List[str]:
    """镜像（标签）与当前锁、配方不对应的地方。rootfs ext4 的 sha256 不参与：只有包集合（锁）绑定 SDK。"""
    reasons = []
    lsha = lock_sha256()
    if lsha and labels.get("org.psl.sdk.lock") != lsha:
        reasons.append("sdk/packages.lock 变了")
    if labels.get("org.psl.sdk.recipe") != recipe_sha256():
        reasons.append("SDK 配方（sdk/in-container、sdk/toolchain、sdk/packages.txt）变了")
    return reasons


def _input_problems(pkgs: Optional[Dict[str, str]] = None) -> List[str]:
    """锁与当前输入（stageA 数据库、rootfs 包集合、packages.txt）以及 rootfs 与数据库的一致性。

    只读查询（status/info/doctor）不等 stageA 重建：清单与 SHA256SUMS 不一致时立刻报告（wait=0）；
    只有 build() 才等。"""
    if not PACKAGES_LOCK.exists():
        return ["没有 sdk/packages.lock（psl sdk build --relock）"]
    try:
        dbshas = check_lock_dbs()
        if pkgs is None:
            _, pkgs = rootfs_snapshot(wait=0)
        return rootfs_db_problems(pkgs) + lock_problems(parse_lock(), dbshas, package_set_hash(pkgs))
    except C.PslError as e:
        return [str(e)]


def status() -> Dict[str, object]:
    """快速状态（不起容器，doctor/selftest 用）：{"image", "exists", "up_to_date", "reason", "id", "base_rootfs_sha256"}。

    up_to_date = 镜像存在，按当前 sdk/packages.lock 和配方构建，且锁与 stageA 的锁定数据库、rootfs 包集合、
    sdk/packages.txt 对得上。底座导出自哪次 rootfs 构建（base_rootfs_sha256）只供参考。
    """
    meta = _inspect(C.SDK_IMAGE)
    if meta is None:
        return {"image": C.SDK_IMAGE, "exists": False, "up_to_date": False, "id": None, "base_rootfs_sha256": None,
                "reason": "没有镜像 %s（psl sdk build）" % C.SDK_IMAGE}
    labels = _labels(meta)
    reasons = _stale_reasons(labels) + _input_problems()
    return {"image": C.SDK_IMAGE, "exists": True, "up_to_date": not reasons, "id": meta.get("Id"),
            "base_rootfs_sha256": labels.get("org.psl.rootfs.sha256"),
            "reason": "；".join(dict.fromkeys(reasons))}


def _sdk_meta() -> Tuple[str, dict]:
    ref = C.SDK_IMAGE
    meta = _inspect(ref)
    if meta is None:
        C.die("没有 SDK 镜像 %s：先运行 psl sdk build" % ref)
    if "PSL_SDK_IMAGE" not in os.environ and "stale" not in _warned:
        reasons = _stale_reasons(_labels(meta))
        if reasons:
            _warn_once("stale", "SDK 镜像 %s 不是最新的（%s）：运行 psl sdk build" % (ref, "；".join(reasons)))
        else:
            _warned.add("stale")
    return ref, meta


def sdk_image() -> str:
    """SDK 镜像名（common.SDK_IMAGE，默认 psl-sdk:latest）；不存在时 PslError。过期只警告一次。"""
    return _sdk_meta()[0]


def uid_map() -> Optional[Tuple[int, int]]:
    """要把容器里的 psl 映射成的 (uid, gid)；None = 不映射（容器直接 -u psl）。

    PSL_SDK_FORCE_UID 设了就用它（gid 取 PSL_SDK_FORCE_GID，默认同 uid；测试用）；否则只在 Linux 宿主、
    宿主 uid 不是 1000 也不是 0 时映射（root 宿主：psl 保持 1000，root 本来就能读写一切；makepkg 也不许以 root 运行）。
    """
    forced = os.environ.get("PSL_SDK_FORCE_UID", "").strip()
    if forced:
        g = os.environ.get("PSL_SDK_FORCE_GID", "").strip() or forced
        if not (forced.isdigit() and g.isdigit()):
            C.die("PSL_SDK_FORCE_UID / PSL_SDK_FORCE_GID 必须是数字：%r %r" % (forced, g))
        return int(forced), int(g)
    if sys.platform.startswith("linux"):
        uid = os.getuid()
        if uid not in (0, SDK_UID):
            return uid, os.getgid()
    return None


def _run_args(cmd, *, image: str, labels: Dict[str, str], workdir=None, mounts=(), env=None, user="psl",
              network=True, interactive=False, capture=False, name=None, keys=True, work_mount="/work",
              tty=None) -> List[str]:
    """run_in_sdk 的 docker run 参数（不含开头的 docker）。"""
    if isinstance(cmd, (str, bytes)):
        argv = ["bash", "-lc", cmd if isinstance(cmd, str) else cmd.decode()]
    else:
        argv = [str(c) for c in cmd]
        if not argv:
            C.die("run_in_sdk：命令为空")
    args = ["run", "--rm", "--init", "--pull", "never", "--platform", C.PLATFORM, "--hostname", "psl-sdk"]
    if name:
        args += ["--name", str(name)]
    umap = uid_map() if user == "psl" else None
    if umap and labels.get("org.psl.sdk.entry") != ENTRY_IN:
        _warn_once("entry", "SDK 镜像 %s 太旧，没有 %s：不能把 psl 映射成宿主 uid %d（容器里写的文件会属于 uid %d）；"
                            "运行 psl sdk build" % (image, ENTRY_IN, umap[0], SDK_UID))
        umap = None
    if umap:
        # 以 root 启动，entry.sh 把 psl 改成宿主的 uid/gid 后降权成 psl（带 wheel，sudo 照常可用）
        args += ["-u", "0:0", "--entrypoint", ENTRY_IN,
                 "-e", "PSL_HOST_UID=%d" % umap[0], "-e", "PSL_HOST_GID=%d" % umap[1]]
    elif user:
        args += ["-u", str(user)]
    if interactive:
        args.append("-i")
    if tty is None:
        use_tty = interactive and not capture and sys.stdin.isatty() and sys.stdout.isatty()
    else:
        use_tty = bool(tty)
    if use_tty:
        args.append("-t")
    args += ["-e", "MAKEFLAGS=-j%d" % C.JOBS, "-e", "CMAKE_BUILD_PARALLEL_LEVEL=%d" % C.JOBS]
    for k, v in (env or {}).items():
        args += ["-e", str(k) if v is None else "%s=%s" % (k, v)]
    C.PKG_CACHE.mkdir(parents=True, exist_ok=True)
    args += ["-v", "%s:%s" % (C.PKG_CACHE, CACHE_IN)]
    stagea_pkg = C.stagea_paths()["pkg_cache"]
    if stagea_pkg.is_dir():
        args += ["-v", "%s:%s:ro" % (stagea_pkg, STAGEA_CACHE_IN)]
    if keys:
        try:
            # 只挂开发 SSH 密钥的两个文件，不挂整个 out/keys：那里面还有仓库签名密钥（out/keys/repo），
            # 它只该出现在 psl repo sign 自己的一次性容器里（base/DESIGN.md §5）
            for f in C.ensure_dev_key():
                args += ["-v", "%s:%s/%s:ro" % (f, KEYS_IN, f.name)]
        except C.PslError as e:
            C.warn("开发密钥不可用，SDK 容器里没有 %s：%s" % (T.KEY_IN_CONTAINER, e))
    args += ["--network", C.ensure_network() if network else "none"]
    if workdir is not None:
        wd = Path(workdir).expanduser().resolve()
        if not wd.is_dir():
            C.die("工作目录不存在：%s" % wd)
        _check_mount_path(wd)
        args += ["-v", "%s:%s" % (wd, work_mount), "-w", work_mount]
    for m in mounts:
        m = tuple(m)
        if len(m) == 2:
            m = (m[0], m[1], "rw")
        if len(m) != 3 or m[2] not in ("ro", "rw") or not str(m[1]).startswith("/"):
            C.die("run_in_sdk：挂载要写成 (宿主路径, 容器绝对路径, 'ro'|'rw')：%r" % (m,))
        hp = Path(m[0]).expanduser().resolve()
        if not hp.exists():
            C.die("要挂载的宿主路径不存在：%s" % hp)
        _check_mount_path(hp)
        args += ["-v", "%s:%s:%s" % (hp, m[1], m[2])]
    args.append(image)
    args += argv
    return args


def run_in_sdk(cmd, *, workdir=None, mounts=(), env=None, user="psl", network=True, interactive=False,
               check=True, capture=False, name=None, keys=True, work_mount="/work",
               tty=None) -> subprocess.CompletedProcess:
    """在 SDK 镜像的一次性容器里运行命令（参数说明见模块文档）。"""
    image, meta = _sdk_meta()
    args = _run_args(cmd, image=image, labels=_labels(meta), workdir=workdir, mounts=mounts, env=env, user=user,
                     network=network, interactive=interactive, capture=capture, name=name, keys=keys,
                     work_mount=work_mount, tty=tty)
    return C.docker(*args, check=check, capture=capture)


def _check_mount_path(p: Path) -> None:
    if ":" in str(p):
        C.die("路径里有冒号，docker -v 挂不了：%s" % p)


# ================================================================ 命令
BACKENDS = ("builder", "docker")


def backend(arg: Optional[str] = None) -> str:
    """构建后端（M5.8）：命令行 --backend，否则环境变量 PSL_BUILD_BACKEND，默认 builder（Builder VM）。
    docker = 原来的 psl-sdk 镜像和一次性容器。"""
    b = arg or os.environ.get("PSL_BUILD_BACKEND") or "builder"
    if b not in BACKENDS:
        C.die("未知的构建后端 %r（builder 或 docker；环境变量 PSL_BUILD_BACKEND）" % b)
    return b


_active = "docker"          # 库函数的默认后端（单元测试、别的模块直接调用）；命令行经 use_backend() 改


def active_backend() -> str:
    """当前生效的后端：pkg._run_container、baserepo._plain_container / check_sdk 按它选 docker 容器还是 Builder VM。"""
    return _active


class use_backend:
    """命令行入口用：with use_backend(args.backend): …  选后端（见 backend()）；builder 时整个命令共用一次开机（lazy）。"""

    def __init__(self, arg: Optional[str] = None):
        self.b = backend(arg)

    def __enter__(self) -> str:
        global _active
        self.vm = None
        if self.b == "builder":
            from psl import builder as BV
            vm = BV.vm_session(lazy=True)
            vm.__enter__()
            self.vm = vm
        self.prev, _active = _active, self.b
        return self.b

    def __exit__(self, *exc):
        global _active
        _active = self.prev
        if self.vm is not None:
            self.vm.__exit__(*exc)
        return False


def cmd_build(args) -> int:
    if backend(getattr(args, "backend", None)) == "builder":
        from psl import builder as BV
        with BV.vm_session() as p:
            if args.relock:
                with _BuildLock():
                    relock_builder()
            info = BV.sdkroot_build(p, force=args.force)
        print("builder-vm:sdkroot/%s" % info["id"])
        return 0
    ref = build(relock_first=args.relock, force=args.force)
    print(ref)
    return 0


def _builder_run(cmd, *, wd: Path, root: bool, env=None, tty: bool = False, stdin_null: bool = False) -> int:
    """psl sdk run/shell 的 Builder VM 路径：同 run_in_sdk 的默认（当前目录 → /work，可写；开发密钥在 /psl/keys；联网；
    两个包缓存；MAKEFLAGS）。/work 是 bind 挂载：虚拟机里在 9p 上叠 overlay，结束后改过、新建、删掉的东西改回宿主目录
    （运行期间宿主看不到容器里的改动，反过来也一样）。"""
    from psl import builder as BV
    wd = wd.expanduser().resolve()
    if not wd.is_dir():
        C.die("工作目录不存在：%s" % wd)
    try:
        keys = BV.dev_key_mounts()
    except C.PslError as e:
        C.warn("开发密钥不可用，SDK 根里没有 %s：%s" % (T.KEY_IN_CONTAINER, e))
        keys = []
    with BV.vm_session():
        cp = BV.sdk_run(cmd, mounts=[(wd, "/work", "bind")] + keys, env=env, user="root" if root else "psl",
                        network=True, workdir="/work", name="sdk-run", tty=tty, stdin_null=stdin_null)
    return cp.returncode


def cmd_shell(args) -> int:
    wd = Path(args.workdir or os.getcwd())
    if backend(getattr(args, "backend", None)) == "builder":
        return _builder_run(["bash", "-l"], wd=wd, root=args.root, tty=sys.stdin.isatty() and sys.stdout.isatty())
    cp = run_in_sdk(["bash", "-l"], workdir=wd, user="root" if args.root else "psl", interactive=True,
                    check=False)
    return cp.returncode


RUN_USAGE = ("用法：psl sdk run [--root] [-n] [-w 目录] [-e 名字=值]… -- 命令 [参数…]\n"
             "  或：psl sdk run [--root] [-n] [-w 目录] [-e 名字=值]… -c '命令行'")


def run_command(args) -> Union[str, List[str]]:
    """psl sdk run 要执行的东西：-c 的字符串（bash -lc），否则 -- 之后的参数列表（exec 形式，原样传给容器）。"""
    cmd = list(args.cmd or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if args.shell is not None:
        if cmd:
            C.die("-c 和 -- 之后的命令只能给一个（-c '命令行' 由 bash -lc 解释；-- 之后的参数按 exec 形式原样执行）\n"
                  + RUN_USAGE, 2)
        return args.shell
    if not cmd:
        C.die(RUN_USAGE, 2)
    return cmd


def cmd_run(args) -> int:
    cmd = run_command(args)
    env = {}
    for item in args.env or []:
        k, sep, v = item.partition("=")
        env[k] = v if sep else None
    wd = Path(args.workdir or os.getcwd())
    if backend(getattr(args, "backend", None)) == "builder":
        return _builder_run(cmd, wd=wd, root=args.root, env=env, stdin_null=args.no_stdin,
                            tty=not args.no_stdin and sys.stdin.isatty() and sys.stdout.isatty())
    cp = run_in_sdk(cmd, workdir=wd, user="root" if args.root else "psl", env=env,
                    interactive=not args.no_stdin, check=False)
    return cp.returncode


def cmd_clean(args) -> int:
    t = "（演习：什么都不删）" if args.dry_run else ""
    with _BuildLock():
        removed, skipped = clean(dry_run=args.dry_run)
    for r in removed:
        print(("将删除 " if args.dry_run else "已删除 ") + r)
    for s in skipped:
        print("跳过   " + s)
    if not removed and not skipped:
        print("没有要清理的 SDK 镜像" + t)
    elif args.dry_run:
        print(t.strip("（）"))
    return 0


def _image_details(ref: str) -> Tuple[Optional[dict], Dict[str, str]]:
    """镜像里的 sdk-info.json 和包清单（一次性容器读取）。"""
    cp = C.docker("run", "--rm", "--pull", "never", "--platform", C.PLATFORM, "--network", "none", ref,
                  "sh", "-c", "cat %s; echo '##MANIFEST'; cat %s" % (SDK_INFO_IN, MANIFEST_IN),
                  check=False, capture=True)
    if cp.returncode != 0:
        return None, {}
    head, _, man = cp.stdout.partition("##MANIFEST")
    try:
        info = json.loads(head)
    except ValueError:
        info = None
    pkgs = {}
    for line in man.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            pkgs[parts[0]] = parts[1]
    return info, pkgs


def info_dict() -> Dict[str, object]:
    """psl sdk info 的数据（--json 原样输出；doctor/selftest 也可以用）。"""
    d = {"image": C.SDK_IMAGE, "exists": False, "up_to_date": False, "problems": []}
    probs = d["problems"]
    pkgs = None
    try:
        rootfs_sha, pkgs = rootfs_snapshot(wait=0)
        d["stagea_rootfs_sha256"] = rootfs_sha
        d["rootfs_packages_sha256"] = package_set_hash(pkgs)
        d["rootfs_packages"] = len(pkgs)
    except C.PslError as e:
        d["stagea_rootfs_sha256"] = d["rootfs_packages_sha256"] = None
        probs.append(str(e))
    lsha = lock_sha256()
    d["lock_sha256"] = lsha
    if lsha:
        lock = parse_lock()
        d["lock_packages"] = len(lock["entries"])
        d["lock_rootfs_packages_sha256"] = lock["rootfs_packages"]
    if pkgs is not None:
        probs.extend(p for p in _input_problems(pkgs) if p not in probs)
    elif not PACKAGES_LOCK.exists():
        probs.append("没有 sdk/packages.lock（psl sdk build --relock）")
    d["recipe_sha256"] = recipe_sha256()
    meta = _inspect(C.SDK_IMAGE)
    if meta is None:
        probs.append("没有镜像 %s（psl sdk build）" % C.SDK_IMAGE)
    else:
        labels = _labels(meta)
        d.update({"exists": True, "id": meta.get("Id"), "tags": meta.get("RepoTags") or [],
                  "created": labels.get("org.psl.sdk.created") or meta.get("Created"),
                  "content_size": meta.get("Size"), "disk_usage": _disk_usage(C.SDK_IMAGE),
                  "image_lock_sha256": labels.get("org.psl.sdk.lock"),
                  "image_rootfs_packages_sha256": labels.get("org.psl.rootfs.packages"),
                  "image_rootfs_sha256": labels.get("org.psl.rootfs.sha256"),
                  "image_recipe_sha256": labels.get("org.psl.sdk.recipe"),
                  "base_image": labels.get("org.psl.sdk.base"),
                  "base_image_id": labels.get("org.psl.sdk.base.id"),
                  "uid_map_entrypoint": labels.get("org.psl.sdk.entry")})
        probs.extend(_stale_reasons(labels))
        sinfo, ipkgs = _image_details(C.SDK_IMAGE)
        d["sdk_info"] = sinfo
        d["packages_total"] = len(ipkgs)
        d["key_versions"] = {k: ipkgs[k] for k in KEY_PACKAGES if k in ipkgs}
    lines = C.docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}} {{.ID}} {{.Size}}",
                     check=False, capture=True).stdout.splitlines()
    d["all_images"] = [l for l in lines if l.startswith(C.SDK_REPO + ":") or l.startswith(BASE_REPO + ":")]
    try:
        d["cache_bytes"] = sum(f.stat().st_size for f in C.PKG_CACHE.glob("*") if f.is_file())
    except OSError:
        d["cache_bytes"] = None
    d["uid_map"] = list(uid_map() or []) or None
    d["up_to_date"] = bool(d["exists"]) and not probs
    return d


def cmd_info(args) -> int:
    if backend(getattr(args, "backend", None)) == "builder":
        from psl import builder as BV
        with BV.vm_session() as p:
            st = BV.sdkroot_status(p)
        if args.json:
            print(json.dumps(st, indent=2, ensure_ascii=False, sort_keys=True))
            return 0 if st["up_to_date"] else 1
        print("Builder VM 的 SDK 根  需要 %s：%s" % (st["want"], "已有" if st["up_to_date"] else "没有（psl sdk build）"))
        print("虚拟机里现有          %s" % (" ".join(st["have"]) or "（无）"))   # type: ignore[arg-type]
        if st["info"]:
            print("                      " + json.dumps(st["info"], ensure_ascii=False, sort_keys=True))
        return 0 if st["up_to_date"] else 1
    d = info_dict()
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False, sort_keys=True))
        return 0 if d["up_to_date"] else 1
    s12 = (lambda v: str(v)[:12] if v else "-")
    if d["exists"]:
        print("镜像        %s → %s" % (d["image"], " ".join(d["tags"])))
        print("            id %s，创建于 %s" % (str(d["id"])[:19], d["created"]))
        fs = (d.get("sdk_info") or {}).get("fs_bytes")
        print("            文件系统 %s（解包后）；docker 磁盘占用 %s（containerd：快照 + 压缩层），压缩层 %s"
              % (_gib(fs) if fs else "?", d["disk_usage"], _gib(d["content_size"] or 0)))
        print("            底座 %s，共 %d 个包" % (d["base_image"], d["packages_total"]))
        print("锁哈希      镜像 %s / sdk/packages.lock %s（rootfs 之外 %s 个包）"
              % (s12(d["image_lock_sha256"]), s12(d["lock_sha256"]), d.get("lock_packages", "?")))
        print("包集合      镜像 %s / 锁 %s / stageA rootfs 现在 %s（%s 个包的“名字 版本”集合的哈希）"
              % (s12(d.get("image_rootfs_packages_sha256")), s12(d.get("lock_rootfs_packages_sha256")),
                 s12(d.get("rootfs_packages_sha256")), d.get("rootfs_packages", "?")))
        same = d.get("image_rootfs_sha256") == d.get("stagea_rootfs_sha256")
        print("rootfs ext4 底座导出自 %s，stageA 现在 %s（仅供参考%s）"
              % (s12(d.get("image_rootfs_sha256")), s12(d.get("stagea_rootfs_sha256")),
                 "" if same else "；字节不同不影响 SDK，只看包集合"))
        print("配方        镜像 %s / 当前 %s" % (s12(d["image_recipe_sha256"]), s12(d["recipe_sha256"])))
        kv = d.get("key_versions") or {}
        print("关键版本    " + "，".join("%s %s" % (k, v) for k, v in kv.items()))
    else:
        print("镜像        %s 不存在" % d["image"])
        print("锁哈希      sdk/packages.lock %s" % s12(d["lock_sha256"]))
    um = d.get("uid_map")
    print("uid 映射    " + ("psl → 宿主 uid %d / gid %d（entry.sh）" % tuple(um) if um else
                           "不需要（容器里直接 -u psl；Linux 宿主 uid ≠ 1000 时自动启用）"))
    print("状态        " + ("最新" if d["up_to_date"] else "需要 psl sdk build：" + "；".join(d["problems"])))
    if d["all_images"]:
        print("本机镜像    " + "\n            ".join(d["all_images"]))
    if d.get("cache_bytes") is not None:
        print("包缓存      %s：%.0f MiB" % (C.rel(C.PKG_CACHE), d["cache_bytes"] / (1 << 20)))
    return 0 if d["up_to_date"] else 1


def backend_opt(q) -> None:
    q.add_argument("--backend", choices=BACKENDS, default=None,
                   help="builder = Builder VM 里的 SDK 根（默认，M5.8）；docker = psl-sdk 镜像。默认取环境变量 PSL_BUILD_BACKEND")


def register(sub) -> None:
    p = sub.add_parser("sdk", help="SDK 镜像：以锁定 rootfs 为底的 arm64 开发容器",
                       description="SDK = stageA 的锁定 rootfs + 同一份锁定数据库解析出的开发包（sdk/packages.lock）。")
    sp = p.add_subparsers(dest="sdk_cmd", metavar="<子命令>")

    q = sp.add_parser("build", help="构建 SDK 镜像 psl-sdk:<锁哈希>（并标记 psl-sdk:latest）",
                      description="stdout 只输出镜像名。镜像已存在且配方没变时什么都不做；构建成功后清理被顶替的"
                                  "镜像（同 psl sdk clean）。")
    q.add_argument("--relock", action="store_true",
                   help="先按 sdk/packages.txt 重新解析闭包并写 sdk/packages.lock（下载新包）")
    q.add_argument("--force", action="store_true",
                   help="镜像已存在也重建（底座镜像只在没有包集合相同的底座时才重建）")
    backend_opt(q)
    q.set_defaults(func=cmd_build)

    q = sp.add_parser("shell", help="在 SDK 里开交互 bash（当前目录挂到 /work）")
    q.add_argument("--root", action="store_true", help="以 root 运行（默认 psl，uid 1000，免密 sudo）")
    q.add_argument("-w", "--workdir", metavar="目录", help="挂到 /work 的目录（默认当前目录）")
    backend_opt(q)
    q.set_defaults(func=cmd_shell)

    q = sp.add_parser("run", help="在 SDK 里执行命令：psl sdk run [-n] -- 命令… 或 psl sdk run -c '命令行'",
                      description="当前目录（或 -w）挂到 /work 并作为工作目录。-- 之后的参数总是按 exec 形式原样运行"
                                  "（一个带空格的参数仍是一个参数）；-c '命令行' 交给 bash -lc 解释。默认把 stdin 接进"
                                  "容器（docker run -i），-n 不接（像 ssh -n，适合 while read 循环）。返回命令的退出码。")
    q.add_argument("--root", action="store_true", help="以 root 运行（默认 psl）")
    q.add_argument("-w", "--workdir", metavar="目录", help="挂到 /work 的目录（默认当前目录）")
    q.add_argument("-e", "--env", action="append", metavar="名字=值", help="传给容器的环境变量（可重复）")
    q.add_argument("-c", dest="shell", metavar="命令行", help="用 bash -lc 执行这一整行（可以用管道、重定向、变量）")
    q.add_argument("-n", "--no-stdin", action="store_true", help="不把 stdin 接进容器（docker run 不加 -i）")
    backend_opt(q)
    q.add_argument("cmd", nargs=argparse.REMAINDER, help="要执行的命令（写在 -- 之后）")
    q.set_defaults(func=cmd_run)

    q = sp.add_parser("info", help="SDK 镜像信息：id/标签/大小、锁哈希、包集合、关键版本、是否最新")
    q.add_argument("--json", action="store_true", help="输出 JSON")
    backend_opt(q)
    q.set_defaults(func=cmd_info)

    q = sp.add_parser("clean", help="删掉被顶替的 SDK 镜像和不再被引用的底座镜像",
                      description="只动带 org.psl.kind=sdk / sdk-base 标签的镜像：锁不是当前 sdk/packages.lock 的 SDK "
                                  "镜像（psl-sdk:latest 指向的除外），以及没有 SDK 镜像再引用的底座。正被容器使用的跳过。"
                                  "也删掉包缓存里遗留的空 download-* 目录。psl sdk build 成功后会自动做同样的清理。")
    q.add_argument("--dry-run", action="store_true", help="只列出会删什么")
    q.set_defaults(func=cmd_clean)

    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])
