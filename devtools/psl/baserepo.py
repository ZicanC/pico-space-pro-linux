"""可复现的基础层软件包仓库 `psl`（base/DESIGN.md §2、§4、§5）：psl repo build|verify|list|sign|key。

psl repo build [包名…] [--update-lock]
    按 base/repo.conf 的顺序，每个配方一个一次性 SDK 容器（没有网络）构建，结果放进 out/repo/psl，
    并重写 psl.db / psl.files。版本和包文件的 sha256 由 base/versions.lock 决定：
      - 输入哈希与锁相同：已有的包文件 sha256 相符就不构建；否则按锁里的版本构建，结果的 sha256 必须等于锁
        （不相等 = 不可复现，失败，并列出与参考包不同的成员）
      - 输入哈希与锁不同（或锁里没有这个包）：失败并说明变了什么；加 --update-lock 才接受：
        版本用配方里的（比锁里的新时）或锁里的版本 pkgrel 加 1，构建，写回锁。定下的版本一定比这个包写进过锁的
        最高版本（versions.history）新：一个版本号只对应一份内容
    锁有两个文件：入库的 base/versions.lock，和本机的 out/repo/psl.local/versions.lock（输入里有本机密钥或别的
    流水线的构建产物的包：@repo-pubkey、stageA/out/initramfs、kernel/out/psl——它们的哈希只在这台机器上成立）。
psl repo verify [--strict] [--sigs] [--rebuild [包名…]]
    锁 ↔ 配方输入 ↔ 包文件 ↔ psl.db/psl.files 是否一致（不起容器；元数据缺失时才起一个只读容器）。
    --strict：包在仓库里而输入不在（unchecked，没法核对输入）也算失败；并在只读容器里从包文件重新取元数据，
    核对数据库所依据的缓存（镜像构建和自测用这个）。
    --sigs：再核对每个 .sig（一次性容器，只挂仓库目录和公钥）。
    --rebuild：在全新的临时仓库目录里按锁重建（不给包名 = 全部；没被重建的依赖从现有仓库复制），逐个比较
    sha256，再比较 psl.db、psl.files；不相同时列出两个包里不同的成员和它们的 sha256。
psl repo list [--json]      清单里的包：版本、包文件、状态（ok / missing / mismatch / drift / new / no-input / unchecked /
                            skipped，见 status()）、是否有签名
psl repo sign               给每个包文件和 psl.db、psl.files 生成分离签名（一次性容器，只挂密钥目录（只读）和仓库目录）；
                            签之前核对仓库与锁一致，并从包文件重新取元数据核对数据库
psl repo key init           在 out/keys/repo 生成 ed25519 签名密钥（不设口令；已有密钥时拒绝）
psl repo key export [-o F]  输出公钥（ASCII）
公共选项（主要给测试用）：--conf 文件、--lock 文件、--repo-dir 目录、--work 目录、--key-dir 目录（必须在 out/keys/repo 里）

配方接口（给写配方的人）
  清单 repo.conf：`键 = 值`；`pkg = <相对 devtools 的配方目录>` 可以重复，顺序 = 构建顺序。
    local/ 下的配方目录不存在（公开检出）时跳过；其它目录不存在是错误。
  配方目录：PKGBUILD + 它的源文件 + 可选的 psl-inputs。
  psl-inputs（每行一个 WORK 输入，# 注释）：
      [?]<输入> [only=<名字>,<名字>…] [exclude=<通配>,<通配>…] [require=<名字>,<名字>…]
    <输入> 只能是 ALLOWED_INPUTS 里的：stageA/rootfs/overlay、stageA/rootfs/packages.txt、stageA/out/initramfs、
    kernel/out/psl、pico-copro、monado-pico、simulator（相对 WORK），以及 @repo-pubkey（out/keys/repo 的公钥和指纹，
    在容器里是 $PSL_WORK/repo-pubkey/{pubkey.asc,fingerprint}）。
    前面加 ? = 可选：输入不存在时这个包跳过（不算失败）；不加 ? 时输入不存在是错误。
    only= 只取输入目录顶层的这些名字；exclude= 按文件/目录名（不是路径）排除，任何层级。
    require= 输入目录顶层必须有这些名字，缺一个就当作“输入不存在”（产物还没生成完的目录：kernel/out/psl 里
    只有 config-diff.txt 时 linux-pico-swan 跳过，而不是构建失败）。
    点文件/点目录和编辑器备份总是排除；空目录不算输入、不复制。
  构建前宿主把配方目录和声明的输入复制成规范化的副本（out/tmp 下），输入哈希按副本算，容器只读挂副本：
    别的会话在构建期间改 WORK 不会让锁里的哈希和包的内容对不上。
  容器里（用户 psl，没有网络，一次性）：
    $PSL_WORK=/psl/work          声明的输入的规范化副本（可写的普通目录）：$PSL_WORK/<输入>，所有文件
                                 mtime = SOURCE_DATE_EPOCH，权限 0644/0755。没声明的输入不存在。
    $PSL_FIXED_PKGVER            锁定的 pkgver（不含 epoch 和 pkgrel）。有 pkgver() 的配方必须先看它：
                                     pkgver() { if [ -n "${PSL_FIXED_PKGVER:-}" ]; then printf '%s' "$PSL_FIXED_PKGVER"; return; fi; … }
    $PSL_BASE_REPO=1             正在给基础仓库构建（psl pkg build 不设）
    $SOURCE_DATE_EPOCH、LANG=C、LC_ALL=C、TZ=UTC、umask 022、PACKAGER、固定的 BUILDDIR（/home/psl/psl-base-build/build）
    $startdir = /home/psl/psl-base-build/recipe（配方目录的规范化副本；PKGBUILD 的 pkgver=/pkgrel=/epoch= 已改成锁定的版本）
  PKGBUILD 的限制：pkgname、pkgver、pkgrel、epoch、arch、depends、makedepends、checkdepends、provides 必须是顶格的字面量
    （不含 $ 展开）；arch 只有一个值（any 或 aarch64）。构建后引擎用 makepkg --printsrcinfo 核对。
  依赖：makepkg 以 --nodeps 运行；引擎在构建前安装 makedepends + checkdepends，arch 不是 any 的包再加 depends
    （arch=any 的包不装运行依赖：构建时要用就同时写进 makedepends）。ALARM 的包来自锁定的快照缓存
    （SDK 镜像里的同步库 + cache/pkg、stageA/cache/pkg），本仓库的包来自 out/repo/psl（必须排在清单前面）。
    check() 总是运行（.BUILDINFO 记录了装上的包，跳过 check() 会改变包的字节）。
  版本：versions.lock 决定。新包用 PKGBUILD 里写的 [epoch:]pkgver-pkgrel；输入变了且 --update-lock 时
    pkgrel 加 1，除非 PKGBUILD 里写的版本比锁里的新。pkgver() 的结果不等于 $PSL_FIXED_PKGVER 时构建失败。

输入哈希（"sha256:…"）= 引擎格式版本 + repo.conf 里影响构建的项（SOURCE_DATE_EPOCH、PACKAGER、zstd 级别）+
  sdk/packages.lock 和 SDK 配方的哈希 + 配方目录（同 psl pkg 的规则）+ 声明的输入的规范化内容 + 构建时装上的
  本仓库包的版本（要装的依赖里属于本仓库的 + 它们的运行依赖的闭包，认 provides；构建后与容器里实际装着的核对）。
  每个包的输入清单存在 out/repo/psl.state/inputs/<包>.txt（只用来说明“变了什么”，不是依据）。

数据库（§4.3）：自己生成，不用 repo-add。psl.db / psl.files 是 gzip（头部不带时间和文件名，只用“存储”块，
  所以不依赖 zlib 的版本）包着的 tar（GNU 格式，成员按名字排序，mtime = SOURCE_DATE_EPOCH，uid/gid 0）；
  desc 的字段和顺序与 repo-add 相同。包的 .PKGINFO 和文件清单在只读的一次性容器里从包文件本身取出（不用构建容器
  写的任何旁路文件），缓存在 out/repo/psl.state/meta/<包文件名>.json（按包文件的 sha256 认；缺失时重新取；
  签名前和 verify --strict 时重新取一遍与缓存比较）。

签名（§5）：密钥目录 out/keys/repo 就是 GNUPGHOME 的内容（pubring.kbx、private-keys-v1.d/），另有公开的
  pubkey.asc 和 fingerprint。生成密钥和签名都在一次性容器里（root，没有网络）；签名容器把密钥目录只读挂进去、
  复制到容器自己的 /tmp 再用。密钥的创建时间和签名时间都固定为 SOURCE_DATE_EPOCH（--faked-system-time），
  同一把密钥重签得到相同的 .sig。验签只用 pubkey.asc + fingerprint，不挂密钥目录。私钥内容不打印、不复制到别处。

给其它模块的 API：
  load_config(conf=None, repo_dir=None, lock=None, work=None, key_dir=None) -> Config
  build(cfg, names=(), update_lock=False, reference_dir=None) -> List[Dict]
  verify(cfg, sig_presence=True, strict=False) -> List[str]（问题列表，空 = 一致）
  rebuild_check(cfg, names=()) -> List[str]            check_meta(cfg) -> List[str]
  status(cfg) -> List[Dict]                             write_db(cfg) -> bool（数据库变了没有）
  read_locks(cfg) -> Dict（两个锁文件合并）             write_locks(cfg, lock)（拆回两个文件并更新版本历史）
  sign(cfg) -> List[str]      verify_signatures(cfg) -> Dict[str, str]
  key_init(cfg) -> str（指纹）   key_export(cfg) -> str     has_key(cfg) -> bool
  db_bytes(entries, files_db, mtime) / desc_text(pkginfo, filename, csize, sha256) / parse_pkginfo(text)
"""
from __future__ import annotations

import argparse
import fcntl
import fnmatch
import hashlib
import io
import itertools
import json
import os
import re
import shlex
import shutil
import stat
import struct
import sys
import tarfile
import tempfile
import time
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from psl import common as C
from psl import pkg as P

BASE_DIR = C.DEVTOOLS / "base"
DEFAULT_CONF = BASE_DIR / "repo.conf"
LOCK_BASENAME = "versions.lock"
KEY_DIR = C.KEYS / "repo"              # 私钥只能在这个目录里（或它的子目录：测试用的临时密钥）
PUBKEY_NAME = "pubkey.asc"
FPR_NAME = "fingerprint"
INPUTS_FILE = "psl-inputs"
PUBKEY_INPUT = "@repo-pubkey"
# 配方可以声明的 WORK 输入（相对 WORK）。WORK 的其它内容（固件、OTA、密钥…）一律不挂进容器
ALLOWED_INPUTS = ("stageA/rootfs/overlay", "stageA/rootfs/packages.txt", "stageA/out/initramfs",
                  "kernel/out/psl", "pico-copro", "monado-pico", "simulator", PUBKEY_INPUT)
# 配方的输入里有这些 = “本机的包”：内容取决于本机的密钥或别的流水线的构建产物，它的锁条目不进入库的锁（§4.2）
LOCAL_ONLY_INPUTS = (PUBKEY_INPUT, "stageA/out/initramfs", "kernel/out/psl")
# 改了影响包字节的构建逻辑（BUILD_SH、规范化规则）就改这里。tests/unit/test_baserepo.py 的 EnginePinTest 把这个值和
# 那些代码的摘要钉在一起：只改其中一个测试就失败
ENGINE_FORMAT = "psl-base-build/1"
PKGEXT = ".pkg.tar.zst"
PKGNAME_RE = re.compile(r"^[a-z0-9@_+][a-z0-9@._+-]*$")     # pacman 的包名规则

IN_PKGBUILD = "/psl/pkgbuild"
IN_INPUTS = "/psl/in"
IN_WORK = "/psl/work"
IN_REPO = "/psl/repo"
IN_RESULT = "/psl/result"
IN_LIB = "/psl/lib"
IN_KEY = "/psl/key"
BUILD_ROOT = "/home/psl/psl-base-build"

CONF_KEYS = ("name", "source_date_epoch", "packager", "zstd_level", "key_uid")


# ================================================================ 配置
class Config:
    """repo.conf + 各个路径。"""

    def __init__(self) -> None:
        self.conf: Path = DEFAULT_CONF
        self.name = "psl"
        self.sde = 0
        self.packager = ""
        self.zstd_level = 19
        self.key_uid = ""
        self.pkgs: List[str] = []           # 相对 devtools 的配方目录，按构建顺序
        self.repo_dir: Path = C.REPO_DIR / "psl"
        self.lock: Path = BASE_DIR / LOCK_BASENAME
        self.work: Path = C.WORK
        self.key_dir: Path = KEY_DIR

    @property
    def state_dir(self) -> Path:
        return self.repo_dir.with_name(self.repo_dir.name + ".state")

    @property
    def flock_path(self) -> Path:
        return self.repo_dir.with_name(self.repo_dir.name + ".lock")

    @property
    def local_dir(self) -> Path:
        """本机的锁（不入库、不能删）：输入取决于本机密钥或别的流水线产物的包的条目。"""
        return self.repo_dir.with_name(self.repo_dir.name + ".local")

    @property
    def local_lock(self) -> Path:
        return self.local_dir / LOCK_BASENAME

    @property
    def history(self) -> Path:
        """每个包写进过锁的最高版本（与锁同目录；锁条目被去掉后仍然保留）。"""
        return self.lock.with_name(self.lock.stem + ".history")

    @property
    def local_history(self) -> Path:
        return self.local_dir / (LOCK_BASENAME.rsplit(".", 1)[0] + ".history")

    @property
    def db_names(self) -> Tuple[str, str]:
        return self.name + ".db", self.name + ".files"

    def build_items(self) -> List[str]:
        """repo.conf 里影响包字节的项（进输入哈希）。"""
        return ["format=" + ENGINE_FORMAT, "source_date_epoch=%d" % self.sde, "packager=" + self.packager,
                "zstd_level=%d" % self.zstd_level]


def parse_conf(text: str, where: str = "repo.conf") -> Dict[str, object]:
    out: Dict[str, object] = {"pkg": []}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
        if not line:
            continue
        if "=" not in line:
            C.die("%s 第 %d 行不是 `键 = 值`：%s" % (where, n, raw.strip()))
        k, v = [s.strip() for s in line.split("=", 1)]
        if k == "pkg":
            if not v or v.startswith("/") or ".." in Path(v).parts:
                C.die("%s 第 %d 行：pkg 要写相对 devtools 的配方目录：%s" % (where, n, v))
            if v in out["pkg"]:                     # type: ignore[operator]
                C.die("%s 第 %d 行：pkg %s 重复了" % (where, n, v))
            out["pkg"].append(v)                    # type: ignore[union-attr]
        elif k in CONF_KEYS:
            if k in out:
                C.die("%s 第 %d 行：%s 重复了" % (where, n, k))
            out[k] = v
        else:
            C.die("%s 第 %d 行：不认识的键 %s" % (where, n, k))
    return out


def _check_key_dir(p: Path) -> Path:
    p = Path(p).expanduser().resolve()
    base = KEY_DIR.resolve()
    if p != base and base not in p.parents:
        C.die("签名密钥只能放在 %s 里（或它的子目录）：%s" % (C.rel(base), p))
    return p


def load_config(conf=None, repo_dir=None, lock=None, work=None, key_dir=None) -> Config:
    cfg = Config()
    cfg.conf = Path(conf).expanduser().resolve() if conf else DEFAULT_CONF
    if not cfg.conf.is_file():
        C.die("没有仓库配置 %s" % cfg.conf)
    d = parse_conf(cfg.conf.read_text(encoding="utf-8"), C.rel(cfg.conf))
    for k in ("name", "source_date_epoch", "packager"):
        if not d.get(k):
            C.die("%s 里缺少 %s" % (C.rel(cfg.conf), k))
    cfg.name = str(d["name"])
    if not re.match(r"^[a-z][a-z0-9_-]*$", cfg.name) or cfg.name == C.LOCAL_REPO:
        C.die("仓库名不合适：%s" % cfg.name)
    if not str(d["source_date_epoch"]).isdigit():
        C.die("source_date_epoch 必须是秒数：%s" % d["source_date_epoch"])
    cfg.sde = int(str(d["source_date_epoch"]))
    cfg.packager = str(d["packager"])
    z = str(d.get("zstd_level", "19"))
    if not z.isdigit() or not 1 <= int(z) <= 19:
        C.die("zstd_level 必须是 1–19：%s" % z)
    cfg.zstd_level = int(z)
    cfg.key_uid = str(d.get("key_uid") or "PSL repository signing key <psl-repo@localhost.invalid>")
    cfg.pkgs = list(d["pkg"])                       # type: ignore[arg-type]
    cfg.repo_dir = Path(repo_dir).expanduser().resolve() if repo_dir else C.REPO_DIR / cfg.name
    cfg.lock = Path(lock).expanduser().resolve() if lock else cfg.conf.parent / LOCK_BASENAME
    cfg.work = Path(work).expanduser().resolve() if work else C.WORK
    cfg.key_dir = _check_key_dir(key_dir) if key_dir else KEY_DIR
    for p in (cfg.repo_dir, cfg.work, cfg.key_dir):
        if ":" in str(p):
            C.die("路径里有冒号，docker -v 挂不了：%s" % p)
    return cfg


# ================================================================ 配方：静态解析
class Recipe:
    def __init__(self) -> None:
        self.dir: Path = Path()
        self.label = ""
        self.base = ""
        self.names: List[str] = []
        self.arch = ""
        self.version = ""                   # PKGBUILD 里写的 [epoch:]pkgver-pkgrel
        self.depends: List[str] = []
        self.makedepends: List[str] = []
        self.checkdepends: List[str] = []
        self.provides: List[str] = []
        self.has_pkgver_func = False
        self.inputs: List["InputSpec"] = []

    @property
    def machine_local(self) -> bool:
        """输入里有本机密钥或别的流水线的构建产物：锁条目放在本机的锁里（cfg.local_lock）。"""
        return any(s.path in LOCAL_ONLY_INPUTS for s in self.inputs)

    def install_deps(self) -> List[str]:
        """构建前要装的依赖（带版本约束的原样）：makedepends + checkdepends，arch 不是 any 时再加 depends。"""
        out: List[str] = []
        for d in self.makedepends + self.checkdepends + ([] if self.arch == "any" else self.depends):
            if d not in out:
                out.append(d)
        return out


def dep_name(dep: str) -> str:
    return re.split(r"[<>=]", dep, maxsplit=1)[0].strip()


_FUNC_RE = re.compile(r"^[ \t]*(function[ \t]+)?[A-Za-z_][A-Za-z0-9_]*[ \t]*\([ \t]*\)", re.M)


def _pkgbuild_value(head: str, key: str, where: str) -> Optional[List[str]]:
    """PKGBUILD 顶格的 key=值 / key=(…)（最后一次赋值）→ 词的列表；没有时 None。"""
    val: Optional[List[str]] = None
    for m in re.finditer(r"^%s=(\((?P<arr>[^)]*)\)|(?P<scalar>[^\n]*))" % re.escape(key), head, re.M):
        raw = m.group("arr") if m.group("arr") is not None else m.group("scalar")
        if "$" in raw or "`" in raw:
            C.die("%s：%s 必须是字面量（引擎要在宿主上静态读取它）：%s" % (where, key, raw.strip()[:80]))
        try:
            val = shlex.split(raw, comments=True)
        except ValueError as e:
            C.die("%s：%s 的引号不对：%s" % (where, key, e))
    return val


def parse_pkgbuild(text: str, where: str = "PKGBUILD") -> Dict[str, object]:
    """静态读取 PKGBUILD 的全局字段（第一个函数定义之前的顶格赋值）。"""
    m = _FUNC_RE.search(text)
    head = text[:m.start()] if m else text
    out: Dict[str, object] = {}

    def one(key: str, default: Optional[str] = None) -> str:
        v = _pkgbuild_value(head, key, where)
        if v is None or len(v) != 1:
            if v is None and default is not None:
                return default
            C.die("%s：%s 没有写，或不是单个值" % (where, key))
        return v[0]                                 # type: ignore[index]

    names = _pkgbuild_value(head, "pkgname", where)
    if not names:
        C.die("%s：没有 pkgname" % where)
    out["names"] = names
    out["base"] = one("pkgbase", names[0])          # type: ignore[index]
    for n in list(names) + [str(out["base"])]:      # 这些名字会成为文件名的一部分
        if not PKGNAME_RE.match(n):
            C.die("%s：包名不合规（小写字母、数字和 @ . _ + -，不能以 . 或 - 开头）：%r" % (where, n))
    arch = _pkgbuild_value(head, "arch", where) or []
    if len(arch) != 1 or arch[0] not in ("any", "aarch64"):
        C.die("%s：arch 只能是 ('any') 或 ('aarch64')：%s" % (where, arch))
    out["arch"] = arch[0]
    out["version"] = P.join_version(one("epoch", "0"), one("pkgver"), one("pkgrel"))
    for key in ("depends", "makedepends", "checkdepends", "provides"):
        deps = list(_pkgbuild_value(head, key, where) or [])
        deps += list(_pkgbuild_value(head, key + "_aarch64", where) or [])
        out[key] = deps
    out["has_pkgver_func"] = P.has_pkgver_func(text)
    return out


class InputSpec:
    def __init__(self, path: str, optional: bool = False, only: Sequence[str] = (), exclude: Sequence[str] = (),
                 require: Sequence[str] = ()):
        self.path = path
        self.optional = optional
        self.only = tuple(only)
        self.exclude = tuple(exclude)
        self.require = tuple(require)       # 顶层必须有的名字；只决定“输入在不在”，不进输入哈希

    @property
    def rel(self) -> str:
        """容器里 /psl/in、$PSL_WORK 下的相对路径。"""
        return self.path.lstrip("@")

    def as_dict(self) -> Dict[str, object]:
        return {"path": self.path, "rel": self.rel, "only": list(self.only), "exclude": list(self.exclude)}

    def line(self) -> str:
        s = ("?" if self.optional else "") + self.path
        if self.only:
            s += " only=" + ",".join(self.only)
        if self.exclude:
            s += " exclude=" + ",".join(self.exclude)
        return s

    def missing_required(self, root: Path) -> List[str]:
        """root 下缺的 require= 名字。"""
        return [n for n in self.require if not os.path.lexists(os.path.join(str(root), n))]


def parse_inputs(text: str, where: str = INPUTS_FILE) -> List[InputSpec]:
    out: List[InputSpec] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
        if not line:
            continue
        parts = line.split()
        path, optional = parts[0], False
        if path.startswith("?"):
            path, optional = path[1:], True
        path = path.rstrip("/")
        if path not in ALLOWED_INPUTS:
            C.die("%s 第 %d 行：%s 不是允许的输入（%s）" % (where, n, path or "?", "、".join(ALLOWED_INPUTS)))
        if any(s.path == path for s in out):
            C.die("%s 第 %d 行：%s 重复了" % (where, n, path))
        only: List[str] = []
        exclude: List[str] = []
        require: List[str] = []
        for opt in parts[1:]:
            k, _, v = opt.partition("=")
            items = [i for i in v.split(",") if i]
            if k == "only" and items and all("/" not in i and i not in (".", "..") for i in items):
                only += items
            elif k == "exclude" and items and all("/" not in i for i in items):
                exclude += items
            elif k == "require" and items and all("/" not in i and i not in (".", "..") for i in items):
                require += items
            else:
                C.die("%s 第 %d 行：不认识的选项 %s（only=名字,… / exclude=通配,… / require=名字,…，都不能带 /）"
                      % (where, n, opt))
        out.append(InputSpec(path, optional, only, exclude, require))
    return out


def load_recipe(rel_dir: str) -> Recipe:
    d = (C.DEVTOOLS / rel_dir).resolve()
    if not (d / "PKGBUILD").is_file():
        C.die("%s 里没有 PKGBUILD" % rel_dir)
    if ":" in str(d):
        C.die("路径里有冒号，docker -v 挂不了：%s" % d)
    r = Recipe()
    r.dir, r.label = d, rel_dir
    info = parse_pkgbuild((d / "PKGBUILD").read_text(encoding="utf-8"), rel_dir + "/PKGBUILD")
    r.base = str(info["base"])
    r.names = list(info["names"])                   # type: ignore[arg-type]
    r.arch = str(info["arch"])
    r.version = str(info["version"])
    r.depends = list(info["depends"])               # type: ignore[arg-type]
    r.makedepends = list(info["makedepends"])       # type: ignore[arg-type]
    r.checkdepends = list(info["checkdepends"])     # type: ignore[arg-type]
    r.provides = list(info["provides"])             # type: ignore[arg-type]
    r.has_pkgver_func = bool(info["has_pkgver_func"])
    f = d / INPUTS_FILE
    if f.is_file():
        r.inputs = parse_inputs(f.read_text(encoding="utf-8"), rel_dir + "/" + INPUTS_FILE)
    return r


def recipe_missing_ok(rel_dir: str) -> bool:
    """local/ 下的配方在公开检出里不存在：跳过。"""
    return Path(rel_dir).parts[:1] == ("local",) and not (C.DEVTOOLS / rel_dir).exists()


def pkg_filenames(r: Recipe, version: str) -> List[str]:
    return ["%s-%s-%s%s" % (n, version, r.arch, PKGEXT) for n in r.names]


# ================================================================ 输入：规范化、哈希、复制
def input_files(root: Path, spec: InputSpec) -> List[Tuple[str, str, str]]:
    """输入里算数的条目，排好序：[(相对路径, "F"|"L", 完整路径)]。root 是文件时只有它自己（相对路径 ""）。"""
    root_s = str(root)
    if os.path.isfile(root_s):
        return [("", "F", root_s)]
    out: List[Tuple[str, str, str]] = []

    def skip(name: str) -> bool:
        return P.is_junk(name) or any(fnmatch.fnmatchcase(name, pat) for pat in spec.exclude)

    for dirpath, dirnames, filenames in os.walk(root_s):
        rel_dir = os.path.relpath(dirpath, root_s)
        top = rel_dir == "."
        keep = []
        for d in sorted(dirnames):
            if skip(d) or (top and spec.only and d not in spec.only):
                continue
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                out.append((os.path.normpath(os.path.join(rel_dir, d)), "L", full))
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            if skip(f) or (top and spec.only and f not in spec.only):
                continue
            full = os.path.join(dirpath, f)
            st = os.lstat(full)
            relp = os.path.normpath(os.path.join(rel_dir, f))
            if stat.S_ISLNK(st.st_mode):
                out.append((relp, "L", full))
            elif stat.S_ISREG(st.st_mode):
                out.append((relp, "F", full))
    return sorted(out)


def recipe_files(root: Path) -> List[Tuple[str, str, str]]:
    """配方目录里算数的条目（与 pkg.tree_entries(recipe=True) 的规则相同）：[(相对路径, "F"|"L", 完整路径)]。"""
    out: List[Tuple[str, str, str]] = []
    root_s = str(root)
    for dirpath, dirnames, filenames in os.walk(root_s):
        rel_dir = os.path.relpath(dirpath, root_s)
        top = rel_dir == "."
        keep = []
        for d in sorted(dirnames):
            full = os.path.join(dirpath, d)
            if P.is_junk(d) or (top and d in P.RECIPE_SKIP_TOP):
                continue
            if os.path.islink(full):
                out.append((os.path.normpath(os.path.join(rel_dir, d)), "L", full))
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            if P.is_junk(f) or P._is_pkgfile_name(f) or (top and f in P.RECIPE_SKIP_TOP):
                continue
            full = os.path.join(dirpath, f)
            st = os.lstat(full)
            relp = os.path.normpath(os.path.join(rel_dir, f))
            if stat.S_ISLNK(st.st_mode):
                out.append((relp, "L", full))
            elif stat.S_ISREG(st.st_mode):
                out.append((relp, "F", full))
    return sorted(out)


def input_entries(root: Path, spec: InputSpec) -> List[str]:
    """输入清单的行："I <输入>[/路径] x|- sha256" 或 "I <输入>/路径 -> 链接目标"。"""
    lines = []
    for relp, kind, full in input_files(root, spec):
        name = spec.rel + ("/" + relp if relp else "")
        if kind == "L":
            lines.append("I %s -> %s" % (name, os.readlink(full)))
        else:
            x = "x" if os.stat(full).st_mode & 0o111 else "-"
            lines.append("I %s %s %s" % (name, x, C.sha256_file(Path(full))))
    return lines


def copy_normalised(root: Path, spec: InputSpec, dest: Path, sde: int) -> int:
    """把输入的规范化副本写到 dest（文件输入时 dest 就是那个文件）：权限 0644/0755，mtime = sde。返回条目数。"""
    items = input_files(root, spec)
    dirs = set()
    for relp, kind, full in items:
        target = str(dest) if not relp else os.path.join(str(dest), relp)
        parent = os.path.dirname(target)
        os.makedirs(parent, exist_ok=True)
        if relp:
            p = os.path.dirname(relp)
            while p:
                dirs.add(os.path.join(str(dest), p))
                p = os.path.dirname(p)
            dirs.add(str(dest))
        if kind == "L":
            os.symlink(os.readlink(full), target)
            os.utime(target, (sde, sde), follow_symlinks=False)
        else:
            shutil.copyfile(full, target)
            os.chmod(target, 0o755 if os.stat(full).st_mode & 0o111 else 0o644)
            os.utime(target, (sde, sde))
    for d in sorted(dirs, reverse=True):
        os.chmod(d, 0o755)
        os.utime(d, (sde, sde))
    return len(items)


def sdk_identity() -> List[str]:
    """SDK 镜像的身份（文件算出来的，不问 docker）：sdk/packages.lock 和 SDK 配方的哈希。"""
    from psl import sdk
    return ["K sdk-lock %s" % (sdk.lock_sha256() or "-"), "K sdk-recipe %s" % sdk.recipe_sha256()]


def copy_recipe(src: Path, dest: Path, sde: int) -> int:
    """配方目录的规范化副本（规则同 recipe_files；权限 0644/0755，mtime = sde）。返回条目数。"""
    n = 0
    for relp, kind, full in recipe_files(src):
        d = dest / relp
        d.parent.mkdir(parents=True, exist_ok=True)
        if kind == "L":
            os.symlink(os.readlink(full), str(d))
            os.utime(str(d), (sde, sde), follow_symlinks=False)
        else:
            shutil.copyfile(full, str(d))
            os.chmod(str(d), 0o755 if os.stat(full).st_mode & 0o111 else 0o644)
            os.utime(str(d), (sde, sde))
        n += 1
    dest.mkdir(parents=True, exist_ok=True)
    for dirpath, _, _ in os.walk(str(dest), topdown=False):
        os.utime(dirpath, (sde, sde))
    return n


def effective_spec(spec: InputSpec) -> InputSpec:
    """读取输入时实际用的规则：@repo-pubkey 只取公钥和指纹两个公开文件（密钥目录里的其它东西不读）。"""
    if spec.path == PUBKEY_INPUT:
        return InputSpec(spec.path, only=(PUBKEY_NAME, FPR_NAME))
    return spec


def live_root(cfg: Config, spec: InputSpec) -> Path:
    return cfg.key_dir if spec.path == PUBKEY_INPUT else cfg.work / spec.path


def stage_inputs(cfg: Config, r: Recipe, stage: Path) -> Tuple[Path, Dict[str, Path]]:
    """把配方目录和它声明的输入的规范化副本放到 stage 下（宿主上、只有 psl 写的目录）。构建容器只读挂这份副本，
    输入哈希也按这份副本算：算进哈希的就是构建用的（§4.1）。返回 (配方副本, {输入: 副本的位置})。"""
    recipe = stage / "recipe"
    copy_recipe(r.dir, recipe, cfg.sde)
    roots: Dict[str, Path] = {}
    for spec in r.inputs:
        src, dest = live_root(cfg, spec), stage / "in" / spec.rel
        copy_normalised(src, effective_spec(spec), dest, cfg.sde)
        if not os.path.lexists(str(dest)):          # 一个条目都没有的目录输入
            dest.mkdir(parents=True)
        roots[spec.path] = dest
    return recipe, roots


def input_root(cfg: Config, spec: InputSpec) -> Optional[Path]:
    """输入在宿主上的位置；不存在时 None。"""
    if spec.path == PUBKEY_INPUT:
        ok = (cfg.key_dir / PUBKEY_NAME).is_file() and (cfg.key_dir / FPR_NAME).is_file()
        return cfg.key_dir if ok else None
    p = cfg.work / spec.path
    if not p.exists() or spec.missing_required(p):
        return None
    return p


def missing_note(cfg: Config, spec: InputSpec) -> str:
    """输入为什么算“不存在”（给人看的）：路径，或路径 + 缺的 require= 名字。"""
    p = cfg.work / spec.path
    if spec.path != PUBKEY_INPUT and p.exists() and spec.missing_required(p):
        return "%s（还缺 %s）" % (spec.path, "、".join(spec.missing_required(p)))
    if spec.path == PUBKEY_INPUT:
        return "%s（没有签名密钥：psl repo key init）" % spec.path
    return spec.path


def manifest(cfg: Config, r: Recipe, dep_versions: Dict[str, str], recipe_dir: Optional[Path] = None,
             roots: Optional[Dict[str, Path]] = None) -> List[str]:
    """一次构建的全部输入（行的列表）。调用前已确认所有输入都在。
    recipe_dir / roots：按 stage_inputs() 的副本算（构建时）；不给 = 按现在的配方目录和 WORK 算（verify、list）。
    规范化是幂等的，所以内容没变时两种算法的结果相同。"""
    lines = ["V " + ENGINE_FORMAT]
    lines += ["C " + i for i in cfg.build_items()]
    lines += sdk_identity()
    lines += P.tree_entries(recipe_dir or r.dir, "R", recipe=True)
    for spec in r.inputs:
        lines.append("N " + InputSpec(spec.path, False, spec.only, spec.exclude).line())
        root = roots[spec.path] if roots is not None else live_root(cfg, spec)
        lines += input_entries(root, effective_spec(spec))
    for name, ver in sorted(dep_versions.items()):
        lines.append("D %s %s" % (name, ver))
    return lines


def manifest_hash(lines: Sequence[str]) -> str:
    return "sha256:" + hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest()


def manifest_diff(old: Sequence[str], new: Sequence[str], limit: int = 12) -> List[str]:
    """两份输入清单的差别（给人看的）。"""
    def key(line: str) -> str:
        parts = line.split(" ", 2)
        if parts[0] == "C":
            return "C " + parts[1].split("=", 1)[0]
        return " ".join(parts[:2])

    o = {key(l): l for l in old}
    n = {key(l): l for l in new}
    out = []
    for k in sorted(set(o) | set(n)):
        if o.get(k) == n.get(k):
            continue
        if k not in o:
            out.append("新增 " + n[k])
        elif k not in n:
            out.append("去掉 " + o[k])
        else:
            out.append("改了 %s（原来 %s）" % (n[k], o[k].split(" ", 2)[-1]))
    if len(out) > limit:
        out = out[:limit] + ["…（共 %d 处）" % len(out)]
    return out


# ================================================================ 锁
def load_lock(path: Path) -> Dict[str, Dict[str, object]]:
    if not Path(path).exists():
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as e:
        C.die("%s 不是合法的 JSON：%s" % (path, e))
    if not isinstance(data, dict):
        C.die("%s 的格式不对" % path)
    for name, e in data.items():
        if not (isinstance(e, dict) and isinstance(e.get("version"), str) and isinstance(e.get("inputs"), str)
                and isinstance(e.get("files"), dict)):
            C.die("%s：%s 的条目格式不对" % (path, name))
        for fn, sha in e["files"].items():
            # 文件名会拼进仓库目录的路径、交给签名容器：只接受包文件名
            if not (isinstance(fn, str) and "/" not in fn and "\x00" not in fn and P.split_pkgfile(fn) is not None
                    and isinstance(sha, str) and re.match(r"^[0-9a-f]{64}$", sha)):
                C.die("%s：%s 的 files 里有不合规的项：%r" % (path, name, fn))
    return data


def save_lock(path: Path, lock: Dict[str, Dict[str, object]]) -> None:
    C.save_json(Path(path), lock)


HISTORY_NOTE_PREFIX = "#"      # versions.history 里以它开头的键是给人看的说明（改了什么版本、为什么），不是包名


def load_history(path: Path) -> Dict[str, str]:
    """{包: 写进过锁的最高版本}。文件不存在 = 空。
    键以 # 开头的条目是说明（例如 "#2026-12-12 monado-pico": "25.1.0-7 → 25.1.0-20：…"）：包名不可能以 # 开头，
    version_floors 不看它们，write_locks 原样留着。"""
    data = C.load_json(Path(path), {}) if Path(path).exists() else {}
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        C.die("%s 的格式不对" % path)
    return data


def read_locks(cfg: Config) -> Dict[str, Dict[str, object]]:
    """入库的锁 + 本机的锁（同名时本机的为准）。"""
    lock = dict(load_lock(cfg.lock))
    lock.update(load_lock(cfg.local_lock))
    return lock


def version_floors(cfg: Config) -> Dict[str, str]:
    """每个包不能再用的最高版本：两份历史 + 现在的锁里的版本。"""
    out: Dict[str, str] = {}
    pairs = list(load_history(cfg.history).items()) + list(load_history(cfg.local_history).items())
    pairs += [(k, str(e["version"])) for k, e in read_locks(cfg).items()]
    for k, v in pairs:
        if k.startswith(HISTORY_NOTE_PREFIX):
            continue
        if k not in out or P.vercmp(v, out[k]) > 0:
            out[k] = v
    return out


def _save_json_if_changed(path: Path, data: Dict[str, object]) -> None:
    if not data and not path.exists():
        return
    if path.exists() and C.load_json(path) == data:
        return
    C.save_json(path, data)


def write_locks(cfg: Config, lock: Dict[str, Dict[str, object]]) -> None:
    """把合并的锁写回两个文件：本机的包（Recipe.machine_local）的条目进 cfg.local_lock，其余进 cfg.lock。
    清单里已经没有的包留在原来的文件里。同时更新版本历史（只增不减，去掉条目也不删）。"""
    recipes, _ = load_recipes(cfg)
    local_now = {r.base for r in recipes if r.machine_local}
    public_now = {r.base for r in recipes} - local_now
    old_local = set(load_lock(cfg.local_lock))
    loc = {k: v for k, v in lock.items() if k in local_now or (k in old_local and k not in public_now)}
    pub = {k: v for k, v in lock.items() if k not in loc}
    for path, hist_path, part in ((cfg.lock, cfg.history, pub), (cfg.local_lock, cfg.local_history, loc)):
        hist = load_history(hist_path)
        new = dict(hist)
        for k, e in part.items():
            v = str(e["version"])
            if k not in new or P.vercmp(v, new[k]) > 0:
                new[k] = v
        _save_json_if_changed(hist_path, new)                   # 先写历史：中途被打断也不会留下没记历史的版本
        _save_json_if_changed(path, part)                       # type: ignore[arg-type]


def decide(entry: Optional[Dict[str, object]], inputs: str, recipe_version: str, files_ok: bool,
           update_lock: bool, floor: Optional[str] = None) -> Tuple[str, str]:
    """→ (动作, 版本)。动作：skip（沿用现有文件）、rebuild（按锁重建，结果必须等于锁）、
    new / bump（改锁，只在 update_lock 时）、refuse-new / refuse-drift（要 --update-lock）。
    floor：这个包写进过锁的最高版本（version_floors）。new / bump 定的版本一定比它新——一个版本号只对应一份内容，
    版本也不会往回走（去掉又加回来的包、手工删掉的锁条目从历史里的版本接着加 pkgrel）。"""
    def above_floor(v: str) -> str:
        return P.bump_pkgrel(floor) if floor and P.vercmp(v, floor) <= 0 else v

    if entry is None:
        return ("new" if update_lock else "refuse-new"), above_floor(recipe_version)
    locked = str(entry["version"])
    if entry["inputs"] == inputs:
        return ("skip" if files_ok else "rebuild"), locked
    if not update_lock:
        return "refuse-drift", locked
    if P.vercmp(recipe_version, locked) > 0:
        return "bump", above_floor(recipe_version)
    return "bump", above_floor(P.bump_pkgrel(locked))


# ================================================================ 数据库
DESC_FIELDS = (("GROUPS", "group"), ("LICENSE", "license"), ("REPLACES", "replaces"), ("CONFLICTS", "conflict"),
               ("PROVIDES", "provides"), ("DEPENDS", "depend"), ("OPTDEPENDS", "optdepend"),
               ("MAKEDEPENDS", "makedepend"), ("CHECKDEPENDS", "checkdepend"))


def parse_pkginfo(text: str) -> Dict[str, List[str]]:
    """.PKGINFO → {键: [值…]}（同 repo-add：跳过 # 行，值里的连续空白压成一个空格）。"""
    out: Dict[str, List[str]] = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), re.sub(r"\s+", " ", v.strip())
        out.setdefault(k, []).append(v)
    return out


def desc_text(pkginfo: Dict[str, List[str]], filename: str, csize: int, sha256: str) -> str:
    """数据库的 desc 条目：字段和顺序与 repo-add（pacman 7）的 db_write_entry 相同，空字段不写。"""
    multi = dict(DESC_FIELDS)

    def one(key: str) -> List[str]:
        v = pkginfo.get(key) or []
        return v[-1:] if v else []

    def many(field: str) -> List[str]:
        return [v for v in pkginfo.get(multi[field]) or [] if v]

    fields = [("FILENAME", [filename]), ("NAME", one("pkgname")), ("BASE", one("pkgbase")),
              ("VERSION", one("pkgver")), ("DESC", one("pkgdesc")), ("GROUPS", many("GROUPS")),
              ("CSIZE", [str(csize)]), ("ISIZE", one("size")), ("SHA256SUM", [sha256]),
              ("URL", one("url")), ("LICENSE", many("LICENSE")), ("ARCH", one("arch")),
              ("BUILDDATE", one("builddate")), ("PACKAGER", one("packager")), ("REPLACES", many("REPLACES")),
              ("CONFLICTS", many("CONFLICTS")), ("PROVIDES", many("PROVIDES")), ("DEPENDS", many("DEPENDS")),
              ("OPTDEPENDS", many("OPTDEPENDS")), ("MAKEDEPENDS", many("MAKEDEPENDS")),
              ("CHECKDEPENDS", many("CHECKDEPENDS"))]
    out = []
    for name, vals in fields:
        if vals and vals[0]:
            out.append("%%%s%%\n%s\n\n" % (name, "\n".join(vals)))
    return "".join(out)


def files_text(files: Sequence[str]) -> str:
    return "%FILES%\n" + "".join(f + "\n" for f in files)


def gzip_stored(data: bytes) -> bytes:
    """确定的 gzip：头部不带时间和文件名，正文只用“存储”块（不压缩），结果不依赖 zlib 的版本和实现。"""
    out = [b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03"]
    n = len(data)
    if n == 0:
        out.append(b"\x01\x00\x00\xff\xff")
    for i in range(0, n, 0xFFFF):
        chunk = data[i:i + 0xFFFF]
        out.append(struct.pack("<BHH", 1 if i + 0xFFFF >= n else 0, len(chunk), len(chunk) ^ 0xFFFF))
        out.append(chunk)
    out.append(struct.pack("<II", zlib.crc32(data) & 0xFFFFFFFF, n & 0xFFFFFFFF))
    return b"".join(out)


def db_bytes(entries: Sequence[Dict[str, object]], files_db: bool, mtime: int) -> bytes:
    """entries: [{"name","version","desc","files"}] → psl.db（files_db=False）或 psl.files 的字节。"""
    members: List[Tuple[str, Optional[bytes]]] = []
    for e in entries:
        d = "%s-%s" % (e["name"], e["version"])
        members.append((d, None))
        members.append((d + "/desc", str(e["desc"]).encode("utf-8")))
        if files_db:
            members.append((d + "/files", files_text(e["files"]).encode("utf-8")))     # type: ignore[arg-type]
    names = [m[0] for m in members]
    if len(set(names)) != len(names):
        C.die("数据库里有重名的条目")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in sorted(members, key=lambda m: m[0].encode("utf-8")):
            ti = tarfile.TarInfo(name)
            ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = mtime, 0, 0, "", ""
            if data is None:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
            else:
                ti.mode, ti.size = 0o644, len(data)
                tf.addfile(ti, io.BytesIO(data))
    return gzip_stored(buf.getvalue())


def _meta_path(cfg: Config, filename: str) -> Path:
    return cfg.state_dir / "meta" / (filename + ".json")


def save_meta(cfg: Config, filename: str, sha256: str, pkginfo: str, files: Sequence[str]) -> None:
    C.save_json(_meta_path(cfg, filename), {"sha256": sha256, "pkginfo": pkginfo, "files": list(files)})


def load_meta(cfg: Config, filename: str, sha256: str) -> Optional[Dict[str, object]]:
    m = C.load_json(_meta_path(cfg, filename))
    if isinstance(m, dict) and m.get("sha256") == sha256 and isinstance(m.get("pkginfo"), str) \
            and isinstance(m.get("files"), list):
        return m
    return None


# 只读容器里从包文件取 .PKGINFO 和文件清单（与 repo-add 相同的 bsdtar 命令；文件清单按字节排序去重）。
# 输出是一个 JSON：包里的内容再怪（.PKGINFO 里有像分隔符的行）也混不进别的字段
EXTRACT_PY = r"""
import json, os, subprocess, sys
os.chdir("/psl/repo")
out = {}
for f in sys.argv[1:]:
    info = subprocess.run(["bsdtar", "-xOqf", "./" + f, ".PKGINFO"], check=True, stdout=subprocess.PIPE).stdout
    names = subprocess.run(["bsdtar", "--exclude=^.*", "-tf", "./" + f], check=True, stdout=subprocess.PIPE).stdout
    out[f] = {"pkginfo": info.decode("utf-8", "replace"),
              "files": [n.decode("utf-8", "replace") for n in sorted(set(names.split(b"\n"))) if n]}
json.dump(out, sys.stdout)
"""


def _extract_meta(directory: Path, filenames: Sequence[str]) -> Dict[str, Tuple[str, List[str]]]:
    """{包文件名: (.PKGINFO 的文本, 文件清单)}：在一次性容器里（root，没有网络，只读挂 directory）从包文件本身取。
    数据库的内容只来自这里（包文件的 sha256 已经核对过），不来自构建容器另外写的任何文件。单元测试替换这个函数。"""
    for fn in filenames:
        if "/" in fn or P.split_pkgfile(fn) is None:
            C.die("不是包文件名：%r" % fn)
    cp = _plain_container(["python3", "-I", "-c", EXTRACT_PY] + list(filenames),
                          mounts=[(directory, IN_REPO, "ro")], capture=True, kind="meta")
    if cp.returncode != 0:
        C.die("读取包的元数据失败：%s" % (cp.stderr or "").strip()[-500:])
    try:
        data = json.loads(cp.stdout or "")
    except ValueError:
        C.die("读取包的元数据失败：容器的输出不是 JSON")
    out: Dict[str, Tuple[str, List[str]]] = {}
    for fn in filenames:
        m = data.get(fn) if isinstance(data, dict) else None
        if not (isinstance(m, dict) and isinstance(m.get("pkginfo"), str) and isinstance(m.get("files"), list)
                and all(isinstance(x, str) for x in m["files"])):
            C.die("读取 %s 的元数据失败" % fn)
        out[fn] = (m["pkginfo"], list(m["files"]))
    return out


def ensure_meta(cfg: Config, wanted: Dict[str, str]) -> Dict[str, Dict[str, object]]:
    """wanted: {包文件名: sha256} → {包文件名: 元数据}；缺的在只读容器里从包文件取。"""
    out: Dict[str, Dict[str, object]] = {}
    missing = []
    for fn, sha in sorted(wanted.items()):
        m = load_meta(cfg, fn, sha)
        if m is None:
            missing.append(fn)
        else:
            out[fn] = m
    if missing:
        C.info("从包文件读取元数据（一次性容器）：%s" % "、".join(missing))
        got = _extract_meta(cfg.repo_dir, missing)
        for fn in missing:
            save_meta(cfg, fn, wanted[fn], got[fn][0], got[fn][1])
            out[fn] = load_meta(cfg, fn, wanted[fn])        # type: ignore[assignment]
    return out


def check_meta(cfg: Config, lock: Optional[Dict[str, Dict[str, object]]] = None) -> List[str]:
    """元数据缓存（psl.db / psl.files 是按它生成的）是否就是包文件里的内容：在只读容器里重新取一遍再比较。
    返回问题列表。签名之前、verify --strict 时做——缓存只按包文件的 sha256 认，自己没有别的保护。"""
    lock = read_locks(cfg) if lock is None else lock
    files = present_files(cfg, lock)
    if not files:
        return []
    got = _extract_meta(cfg.repo_dir, sorted(files))
    problems = []
    for fn, sha in sorted(files.items()):
        m = load_meta(cfg, fn, sha)
        if m is None:
            save_meta(cfg, fn, sha, got[fn][0], got[fn][1])
        elif parse_pkginfo(str(m["pkginfo"])) != parse_pkginfo(got[fn][0]) or list(m["files"]) != got[fn][1]:   # type: ignore[arg-type]
            problems.append("%s：元数据缓存与包文件里的 .PKGINFO / 文件清单不符（数据库不可信）。删掉 %s 再运行 psl repo build"
                            % (fn, C.rel(_meta_path(cfg, fn))))
    return problems


def present_files(cfg: Config, lock: Dict[str, Dict[str, object]]) -> Dict[str, str]:
    """锁里登记、仓库目录里存在且 sha256 相符的包文件 {文件名: sha256}。"""
    out = {}
    for _, e in sorted(lock.items()):
        for fn, sha in sorted(e["files"].items()):          # type: ignore[union-attr]
            p = cfg.repo_dir / fn
            if p.is_file() and C.sha256_file(p) == sha:
                out[fn] = sha
    return out


def render_db(cfg: Config, lock: Dict[str, Dict[str, object]]) -> Tuple[bytes, bytes, List[str]]:
    """按锁和仓库目录里完好的包文件生成 (psl.db, psl.files, 收进数据库的包文件名)。"""
    files = present_files(cfg, lock)
    meta = ensure_meta(cfg, files)
    entries = []
    for fn, sha in sorted(files.items()):
        info = parse_pkginfo(str(meta[fn]["pkginfo"]))
        if not info.get("pkgname") or not info.get("pkgver"):
            C.die("%s 的 .PKGINFO 不完整" % fn)
        entries.append({"name": info["pkgname"][-1], "version": info["pkgver"][-1],
                        "desc": desc_text(info, fn, (cfg.repo_dir / fn).stat().st_size, sha),
                        "files": list(meta[fn]["files"])})      # type: ignore[arg-type]
    return db_bytes(entries, False, cfg.sde), db_bytes(entries, True, cfg.sde), sorted(files)


def _write_atomic(path: Path, data: bytes) -> bool:
    if path.is_file() and path.read_bytes() == data:
        return False
    tmp = path.with_name("." + path.name + ".part-psl")
    tmp.write_bytes(data)
    os.chmod(str(tmp), 0o644)
    os.replace(str(tmp), str(path))
    return True


def write_db(cfg: Config, lock: Optional[Dict[str, Dict[str, object]]] = None) -> bool:
    """重写 psl.db / psl.files；内容变了的那个文件原来的 .sig 作废（删掉）。返回是否有变化。"""
    lock = read_locks(cfg) if lock is None else lock
    cfg.repo_dir.mkdir(parents=True, exist_ok=True)
    db, fdb, _ = render_db(cfg, lock)
    changed = False
    for name, data in zip(cfg.db_names, (db, fdb)):
        if _write_atomic(cfg.repo_dir / name, data):
            changed = True
            sig = cfg.repo_dir / (name + ".sig")
            if sig.exists():
                sig.unlink()
                C.warn("%s 变了：原来的签名 %s 已删除（重新运行 psl repo sign）" % (name, sig.name))
    return changed


# ================================================================ 容器
_seq = itertools.count(1)


def _cname(kind: str) -> str:
    return "psl-repo-%s-%d-%d" % (re.sub(r"[^A-Za-z0-9_.-]", "-", kind), os.getpid(), next(_seq))


def _plain_container(cmd: Sequence[str], *, mounts: Sequence[Tuple[Path, str, str]] = (),
                     env: Optional[Dict[str, str]] = None, capture: bool = False, kind: str = "tool"):
    """最小的一次性容器（SDK 镜像，root，没有网络）：只有给出的挂载，没有包缓存、没有开发密钥。"""
    from psl import sdk
    name = _cname(kind)
    if sdk.active_backend() == "builder":
        # M5.8：Builder VM 里 SDK 根上的一次性 chroot（root，没有网络，不挂包缓存）
        from psl import builder as BV
        return BV.sdk_run([str(c) for c in cmd], mounts=mounts, env=env, user="root", network=False, name=name,
                          capture=capture, caches=False)
    image = sdk.sdk_image()
    args = ["run", "--rm", "--init", "--pull", "never", "--platform", C.PLATFORM, "--network", "none",
            "--name", name, "-u", "0:0", "-e", "TINI_KILL_PROCESS_GROUP=1"]
    for k, v in sorted((env or {}).items()):
        args += ["-e", "%s=%s" % (k, v)]
    for host, inside, mode in mounts:
        hp = Path(host).resolve()
        if not hp.exists():
            C.die("要挂载的宿主路径不存在：%s" % hp)
        if ":" in str(hp):
            C.die("路径里有冒号，docker -v 挂不了：%s" % hp)
        args += ["-v", "%s:%s:%s" % (hp, inside, mode)]
    args.append(image)
    args += [str(c) for c in cmd]
    try:
        return C.docker(*args, check=False, capture=capture)
    except C.PslError:
        raise
    except BaseException:
        P._kill_container(name)
        raise


def _build_container(script: str, *, mounts, env: Dict[str, str], name: str):
    """构建容器（sdk.run_in_sdk：用户 psl，没有网络，不挂开发密钥）。单元测试替换这个函数。"""
    return P._run_container(script, name=name, mounts=mounts, env=env, user="psl", network=False)


# 构建容器的脚本（bash -lc，用户 psl）。环境见 _build_env()；挂载见 build_one()
BUILD_SH = r"""
set -euo pipefail
umask 022
export LANG=C LC_ALL=C TZ=UTC
log() { printf '[psl-repo] %s\n' "$*" >&2; }
B=/home/psl/psl-base-build        # 固定的构建目录（容器自己的文件系统）
OUT=/psl/result
NAME=$PSL_BASE_REPO_NAME
rm -rf "$B"
mkdir -p "$B/recipe" "$B/build" "$B/srcdest" "$B/pkgdest" "$B/logs"
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 0755 /psl/work
log "挂载：$(awk '$5 ~ "^/psl/" { split($6, o, ","); printf "%s(%s) ", $5, o[1] }' /proc/self/mountinfo)"
python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from psl import baserepo; sys.exit(baserepo.container_prepare(sys.argv[2:]))' \
  /psl/lib "$OUT/job.json" "$B"

# makepkg 配置：镜像的配置 + 固定的压缩、打包者
{
  printf 'source /etc/makepkg.conf\n'
  printf 'for _f in /etc/makepkg.conf.d/*.conf; do [ -r "$_f" ] && source "$_f"; done; unset _f\n'
  printf 'COMPRESSZST=(zstd -c -T1 -%s -)\n' "$PSL_BASE_ZSTD"
  printf "PKGEXT='.pkg.tar.zst'\n"
  printf 'PACKAGER=%q\n' "$PSL_BASE_PACKAGER"
  printf 'BUILDENV=(!distcc !color !ccache check !sign)\n'
} > "$B/makepkg.conf"

# 本仓库已经构建好的包：数据库放进同步库目录，仓库目录（只读）同时当缓存目录
dbpath=$(pacman-conf DBPath)
if [ -f "/psl/repo/$NAME.db" ]; then
  sudo install -m 0644 "/psl/repo/$NAME.db" "${dbpath%/}/sync/$NAME.db"
  awk -v name="$NAME" '
    !done && /^\[/ && $0 != "[options]" {
      print "CacheDir    = /psl/repo/"
      print ""
      print "[" name "]"
      print "SigLevel = Never"
      print "Server = file:///psl/repo"
      print ""
      done = 1
    }
    { print }' /etc/pacman.conf > "$B/pacman.conf"
  sudo install -m 0644 "$B/pacman.conf" /etc/pacman.conf
fi
# 镜像里本来就装着的包（SDK 底座 = stageA 的 rootfs，可能预装了与本仓库同名的本地包）：它们属于 SDK 镜像，
# 已经由输入哈希里的 SDK 身份覆盖，不算“构建时装进来的本仓库的包”
pacman -Q | LC_ALL=C sort > "$B/preinstalled.txt"
mapfile -t deps < "$B/install.txt"
if [ ${#deps[@]} -gt 0 ]; then
  mapfile -t missing < <(pacman -T "${deps[@]}" || true)
  if [ ${#missing[@]} -gt 0 ]; then
    log "安装构建依赖（离线：锁定的快照缓存 + 本仓库）：${missing[*]}"
    sudo pacman -S --needed --noconfirm --noprogressbar --asdeps "${missing[@]}" >&2
  fi
fi
log "环境：$(pacman -Q | wc -l) 个包，集合哈希 $(pacman -Q | LC_ALL=C sort | sha256sum | cut -c1-16)"

cd "$B/recipe"
export BUILDDIR="$B/build" SRCDEST="$B/srcdest" PKGDEST="$B/pkgdest" LOGDEST="$B/logs" SRCPKGDEST="$B/srcdest"
export PSL_WORK=/psl/work PSL_BASE_REPO=1
log "makepkg（$PSL_BASE_LABEL，版本 $PSL_BASE_VERSION，SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH，MAKEFLAGS=${MAKEFLAGS:-}）"
makepkg --config "$B/makepkg.conf" --nodeps --noconfirm --noprogressbar --nocolor >&2
makepkg --config "$B/makepkg.conf" --printsrcinfo > "$OUT/srcinfo"

shopt -s nullglob
built=()
for f in "$B/pkgdest"/*.pkg.tar.zst; do built+=("${f##*/}"); done
if [ ${#built[@]} -eq 0 ]; then log "makepkg 没有生成包文件"; exit 1; fi
for f in "${built[@]}"; do
  cp "$B/pkgdest/$f" "$OUT/$f"
  chmod 0644 "$OUT/$f"
  log "生成 $f（$(wc -c < "$B/pkgdest/$f") 字节，sha256 $(sha256sum "$B/pkgdest/$f" | cut -c1-16)…）"
done
printf '%s\n' "${built[@]}" > "$OUT/built.txt"
# 构建环境里实际装着的本仓库的包（名字 版本）：宿主拿它和输入哈希里记的依赖版本比较，不一致就失败
if [ -f "/psl/repo/$NAME.db" ]; then
  comm -12 <(pacman -Slq "$NAME" | LC_ALL=C sort -u) <(pacman -Qq | LC_ALL=C sort -u) | while read -r p; do pacman -Q "$p"; done \
    | { grep -vxF -f "$B/preinstalled.txt" || true; } > "$OUT/repo-installed.txt"
else
  : > "$OUT/repo-installed.txt"
fi
"""


def stamp_pkgbuild(text: str, version: str) -> str:
    """把锁定的版本写进（容器里的）PKGBUILD 副本：改写顶格的 pkgver=/pkgrel=/epoch= 行；pkgver() 不动
    （它要自己遵守 PSL_FIXED_PKGVER）。"""
    epoch, pkgver, pkgrel = P.parse_evr(version)
    has_epoch = re.search(r"^epoch=", text, re.M) is not None
    out = []
    for line in text.splitlines():
        if line.startswith("pkgver="):
            line = "pkgver=" + pkgver
        elif line.startswith("pkgrel="):
            line = "pkgrel=%s" % (pkgrel or "1")
            if epoch != "0" and not has_epoch:
                line += "\nepoch=" + epoch
        elif line.startswith("epoch="):
            line = "epoch=" + epoch
        out.append(line)
    return "\n".join(out) + "\n"


def container_prepare(argv: Sequence[str]) -> int:
    """构建容器里的准备步骤：配方目录和声明的输入 → 规范化副本；PKGBUILD 写入锁定的版本；依赖清单。"""
    job_path, build_root = argv[0], Path(argv[1])
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    sde = int(job["sde"])
    recipe = build_root / "recipe"
    n = copy_recipe(Path(IN_PKGBUILD), recipe, sde)
    pb = recipe / "PKGBUILD"
    pb.write_text(stamp_pkgbuild(pb.read_text(encoding="utf-8"), str(job["version"])), encoding="utf-8")
    os.utime(str(pb), (sde, sde))
    for dirpath, _, _ in os.walk(str(recipe), topdown=False):
        os.utime(dirpath, (sde, sde))
    (build_root / "install.txt").write_text("".join(d + "\n" for d in job["install"]), encoding="utf-8")
    for i in job["inputs"]:
        spec = InputSpec(i["path"], only=i["only"], exclude=i["exclude"])
        root = Path(IN_INPUTS) / spec.rel
        if not root.exists():
            print("[psl-repo] 输入 %s 没有挂进容器" % spec.path, file=sys.stderr)
            return 1
        c = copy_normalised(root, spec, Path(IN_WORK) / spec.rel, sde)
        print("[psl-repo] 输入 %s：%d 个条目 → %s/%s" % (spec.path, c, IN_WORK, spec.rel), file=sys.stderr)
    print("[psl-repo] 配方 %d 个文件 → %s" % (n, recipe), file=sys.stderr)
    return 0


def parse_srcinfo(text: str) -> Dict[str, List[str]]:
    """makepkg --printsrcinfo → {"pkgname": [...], "arch": [...], "depends": [...], …}（全局段和各包段合并）。"""
    out: Dict[str, List[str]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or " = " not in line:
            continue
        k, v = line.split(" = ", 1)
        k = re.sub(r"_aarch64$", "", k.strip())
        if v not in out.setdefault(k, []):
            out[k].append(v)
    return out


def srcinfo_problems(r: Recipe, info: Dict[str, List[str]]) -> List[str]:
    """静态解析的结果与 makepkg 自己读到的不一致的地方。"""
    out = []
    for key, mine in (("pkgname", r.names), ("arch", [r.arch]), ("depends", r.depends),
                      ("makedepends", r.makedepends), ("checkdepends", r.checkdepends), ("provides", r.provides)):
        theirs = info.get(key) or []
        if sorted(set(mine)) != sorted(set(theirs)):
            out.append("%s：静态读到 %s，makepkg 读到 %s" % (key, " ".join(mine) or "（空）", " ".join(theirs) or "（空）"))
    return out


MEMBERS_SH = r"""
set -euo pipefail
for t in a b; do
  mkdir -p "/tmp/m/$t"
  bsdtar -xf "/psl/$t.pkg" -C "/tmp/m/$t"
  cd "/tmp/m/$t"
  find . -mindepth 1 | LC_ALL=C sort | while IFS= read -r p; do
    if [ -L "$p" ]; then printf '%s l %s %s\n' "$t" "$(readlink "$p")" "${p#./}"
    elif [ -d "$p" ]; then printf '%s d %s %s\n' "$t" "$(stat -c %a "$p")" "${p#./}"
    else printf '%s f %s:%s %s\n' "$t" "$(stat -c %a "$p")" "$(sha256sum "$p" | cut -d' ' -f1)" "${p#./}"
    fi
  done
done
"""


def member_diff(a: Path, b: Path, limit: int = 40) -> List[str]:
    """两个包文件里不同的成员（一次性容器里解开后比较）：["路径：a=… b=…", …]。"""
    cp = _plain_container(["bash", "-c", MEMBERS_SH], mounts=[(a, "/psl/a.pkg", "ro"), (b, "/psl/b.pkg", "ro")],
                          capture=True, kind="diff")
    if cp.returncode != 0:
        return ["（比较成员失败：%s）" % (cp.stderr or "").strip()[-300:]]
    return diff_members(cp.stdout, limit)


def diff_members(listing: str, limit: int = 40) -> List[str]:
    sides: Dict[str, Dict[str, str]] = {"a": {}, "b": {}}
    for line in listing.splitlines():
        parts = line.split(" ", 3)
        if len(parts) == 4 and parts[0] in sides:
            sides[parts[0]][parts[3]] = parts[1] + " " + parts[2]
    out = []
    for path in sorted(set(sides["a"]) | set(sides["b"])):
        x, y = sides["a"].get(path), sides["b"].get(path)
        if x != y:
            out.append("%s：参考 %s / 这次 %s" % (path, x or "（没有）", y or "（没有）"))
    if len(out) > limit:
        out = out[:limit] + ["…（共 %d 个成员不同）" % len(out)]
    return out


# ================================================================ 构建
class _Flock:
    def __init__(self, path: Path) -> None:
        self.path, self.fh = path, None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(str(self.path), "a+")
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            C.info("另一个 psl repo 命令正在写 %s，等它结束…" % C.rel(self.path.with_suffix("")))
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc) -> None:
        if self.fh is not None:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            self.fh.close()
            self.fh = None


def check_sdk(update_lock: bool = False) -> None:
    """可复现的前提：SDK 镜像是按当前的锁和配方构建的。PSL_BASE_ALLOW_STALE_SDK=1 把它降为警告——但不能同时改锁：
    输入哈希里 SDK 的身份是按文件算的，用别的镜像构建出来的包写进锁，就成了“哈希说 A、包是 B 建的”。"""
    from psl import sdk
    if sdk.active_backend() == "builder":
        # Builder VM 的 SDK 根由同一份锁和配方决定（sdkroot_id），没有“旧镜像”可言：不是最新就生成
        from psl import builder as BV
        with BV.vm_session() as p:
            if not BV.sdkroot_status(p)["up_to_date"]:
                BV.sdkroot_build(p)
        return
    st = sdk.status()
    if st.get("up_to_date"):
        return
    msg = "SDK 镜像 %s 与锁不一致（%s）：先运行 psl sdk build" % (st.get("image"), st.get("reason"))
    if os.environ.get("PSL_BASE_ALLOW_STALE_SDK") == "1" and not update_lock:
        C.warn(msg + "（PSL_BASE_ALLOW_STALE_SDK=1：继续，但结果不保证可复现）")
    elif update_lock and os.environ.get("PSL_BASE_ALLOW_STALE_SDK") == "1":
        C.die(msg + "（PSL_BASE_ALLOW_STALE_SDK=1 不能和 --update-lock 一起用：锁只能由与锁一致的 SDK 镜像来写）")
    else:
        C.die(msg)


def _inputs_state_path(cfg: Config, base: str) -> Path:
    return cfg.state_dir / "inputs" / (base + ".txt")


def _files_ok(cfg: Config, entry: Optional[Dict[str, object]]) -> bool:
    if not entry or not entry.get("files"):
        return False
    for fn, sha in entry["files"].items():          # type: ignore[union-attr]
        p = cfg.repo_dir / fn
        if not p.is_file() or C.sha256_file(p) != sha:
            return False
    return True


def repo_dep_versions(r: Recipe, recipes: Sequence[Recipe], lock: Dict[str, Dict[str, object]],
                      cfg: Config) -> Dict[str, str]:
    """构建容器里会装上的本仓库的包 {包名: 版本}：构建前要装的依赖（install_deps）里属于本仓库的，加上它们的运行
    依赖的闭包（pacman 装一个包时把它的 depends 一起装上）；名字按 pkgname 找，找不到再按 provides 找。
    静态算不到的路径（经 ALARM 的包绕回本仓库）由构建后的核对兜底：run_build 比较容器里实际装着的集合。"""
    by_name = {n: x for x in recipes for n in x.names}
    by_prov: Dict[str, Recipe] = {}
    for x in recipes:
        for p in x.provides:
            by_prov.setdefault(dep_name(p), x)
    out: Dict[str, str] = {}
    queue = [dep_name(d) for d in r.install_deps()]
    seen = set()
    while queue:
        n = queue.pop(0)
        if n in seen:
            continue
        seen.add(n)
        x = by_name.get(n) or by_prov.get(n)
        if x is None or x is r:
            continue
        e = lock.get(x.base)
        if not e or not _files_ok(cfg, e):
            C.die("%s 构建时要装本仓库的 %s，但它还没有构建好（清单里要排在前面；可选输入缺失而跳过的包不能被依赖）"
                  % (r.label, n if n in by_name else "%s（由 %s 提供）" % (n, x.base)))
        for pn in ([n] if n in by_name else x.names):
            out[pn] = str(e["version"])
        queue += [dep_name(d) for d in x.depends]
    return out


def cleanup_stale(cfg: Config, lock: Dict[str, Dict[str, object]], names: Sequence[str] = ()) -> List[str]:
    """删掉仓库目录里锁没有登记的包文件（及其 .sig、元数据）。names 给出时只管这些包名的旧版本。"""
    keep = {fn for e in lock.values() for fn in e["files"]}     # type: ignore[union-attr]
    removed = []
    if not cfg.repo_dir.is_dir():
        return removed
    for p in sorted(cfg.repo_dir.iterdir()):
        sp = P.split_pkgfile(p.name)
        if sp is None or p.name in keep or (names and sp[0] not in names):
            continue
        p.unlink()
        for extra in (cfg.repo_dir / (p.name + ".sig"), _meta_path(cfg, p.name)):
            if extra.exists():
                extra.unlink()
        removed.append(p.name)
    for p in sorted(cfg.repo_dir.glob("*.sig")):                # 没有主人的签名
        if not (cfg.repo_dir / p.name[:-4]).exists():
            p.unlink()
    return removed


def _build_env(cfg: Config, r: Recipe, version: str) -> Dict[str, str]:
    return {"SOURCE_DATE_EPOCH": str(cfg.sde), "LANG": "C", "LC_ALL": "C", "TZ": "UTC",
            "PSL_BASE_REPO_NAME": cfg.name, "PSL_BASE_PACKAGER": cfg.packager,
            "PSL_BASE_ZSTD": str(cfg.zstd_level), "PSL_BASE_VERSION": version, "PSL_BASE_LABEL": r.label,
            "PSL_FIXED_PKGVER": P.parse_evr(version)[1], "TINI_KILL_PROCESS_GROUP": "1"}


# ---- 结果目录是构建容器可写的：宿主从里面读任何东西都不跟软链接、只认普通文件
def _open_result(res_dir: Path, name: str) -> int:
    """打开结果目录里的一个文件（只读 fd）。名字不能带路径；是软链接、目录、设备、管道都拒绝。"""
    if not name or "/" in name or "\x00" in name or name in (".", ".."):
        C.die("构建结果里的文件名不合规：%r" % name)
    try:
        fd = os.open(os.path.join(str(res_dir), name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        C.die("构建结果 %s 读不了（不存在，或者是软链接——宿主不跟结果目录里的软链接）：%s" % (name, e.strerror))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        C.die("构建结果 %s 不是普通文件" % name)
    return fd


def _read_result(res_dir: Path, name: str, limit: int = 4 << 20) -> str:
    with os.fdopen(_open_result(res_dir, name), "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        C.die("构建结果 %s 太大" % name)
    return data.decode("utf-8", "replace")


def _collect_result(res_dir: Path, name: str, dest: Path) -> str:
    """把结果目录里的一个包文件复制到宿主自己的目录（dest，构建容器碰不到），返回复制出来的字节的 sha256。
    之后的核对、发布、签名用的都是这份副本。"""
    h = hashlib.sha256()
    with os.fdopen(_open_result(res_dir, name), "rb") as src, open(str(dest), "wb") as out:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            h.update(chunk)
            out.write(chunk)
    os.chmod(str(dest), 0o644)
    return h.hexdigest()


def run_build(cfg: Config, r: Recipe, version: str, job_dir: Path, recipe_dir: Path, roots: Dict[str, Path],
              dep_versions: Dict[str, str]) -> Dict[str, str]:
    """在一次性容器里构建。job_dir（宿主的临时目录）下：result/ 是容器唯一可写的挂载，collect/ 是宿主取回的包文件。
    recipe_dir / roots 是 stage_inputs() 的副本（只读挂载）。返回 {包文件名: sha256}（已核对名字、srcinfo、
    容器里装着的本仓库包）；包文件在 job_dir/collect/。"""
    res_dir, collect = job_dir / "result", job_dir / "collect"
    res_dir.mkdir()
    collect.mkdir()
    os.chmod(str(res_dir), 0o777)
    mounts: List[Tuple[Path, str, str]] = [(recipe_dir, IN_PKGBUILD, "ro"), (cfg.repo_dir, IN_REPO, "ro"),
                                           (res_dir, IN_RESULT, "rw"), (C.DEVTOOLS / "psl", IN_LIB + "/psl", "ro")]
    for spec in r.inputs:
        mounts.append((roots[spec.path], "%s/%s" % (IN_INPUTS, spec.rel), "ro"))
    job = {"name": r.base, "version": version, "sde": cfg.sde, "install": r.install_deps(),
           "inputs": [s.as_dict() for s in r.inputs], "repo_deps": dict(sorted(dep_versions.items()))}
    (res_dir / "job.json").write_text(json.dumps(job, indent=1, sort_keys=True), encoding="utf-8")
    cname = _cname(r.base)
    C.info("构建 %s %s（一次性 SDK 容器 %s，没有网络%s）"
           % (r.label, version, cname, "；输入 " + " ".join(s.path for s in r.inputs) if r.inputs else ""))
    cp = _build_container(BUILD_SH, mounts=mounts, env=_build_env(cfg, r, version), name=cname)
    if cp.returncode != 0:
        C.die("构建 %s 失败（退出码 %d）：见上面的输出" % (r.label, cp.returncode, ), cp.returncode or 1)
    built = []
    if os.path.lexists(str(res_dir / "built.txt")):
        built = sorted(l.strip() for l in _read_result(res_dir, "built.txt").splitlines() if l.strip())
    expected = sorted(pkg_filenames(r, version))
    if built != expected:
        hint = ""
        if r.has_pkgver_func:
            hint = "\n  这个配方有 pkgver()：它必须先看 PSL_FIXED_PKGVER（见 base/DESIGN.md §4.2）"
        C.die("%s：生成的包文件与预期不符\n  预期 %s\n  实际 %s%s" % (r.label, " ".join(expected),
                                                       " ".join(built) or "（没有）", hint))
    probs = ["没有 srcinfo"]
    if os.path.lexists(str(res_dir / "srcinfo")):
        probs = srcinfo_problems(r, parse_srcinfo(_read_result(res_dir, "srcinfo")))
    if probs:
        C.die("%s：PKGBUILD 的静态解析与 makepkg 不一致（相关字段要写成顶格的字面量）：\n  %s"
              % (r.label, "\n  ".join(probs)))
    installed: Dict[str, str] = {}
    for line in _read_result(res_dir, "repo-installed.txt").splitlines():
        parts = line.split()
        if len(parts) == 2:
            installed[parts[0]] = parts[1]
    if installed != dict(dep_versions):
        def show(d: Dict[str, str]) -> str:
            return " ".join("%s-%s" % kv for kv in sorted(d.items())) or "（没有）"
        C.die("%s：构建容器里实际装着的本仓库的包与输入哈希里记的不一样（哈希没有覆盖全部构建环境）\n  哈希里记的 %s\n"
              "  实际装着的 %s\n把间接用到的本仓库的包直接写进 makedepends" % (r.label, show(dict(dep_versions)), show(installed)))
    return {fn: _collect_result(res_dir, fn, collect / fn) for fn in built}


def _publish(cfg: Config, collect: Path, shas: Dict[str, str]) -> None:
    """collect 里的包文件（宿主自己的副本，sha256 已知）→ 仓库目录；元数据从包文件本身取（只读容器）。"""
    cfg.repo_dir.mkdir(parents=True, exist_ok=True)
    meta = _extract_meta(collect, sorted(shas))
    for fn, sha in sorted(shas.items()):
        dst = cfg.repo_dir / fn
        same = dst.is_file() and C.sha256_file(dst) == sha
        if not same:
            tmp = cfg.repo_dir / ("." + fn + ".part-psl")
            shutil.copyfile(str(collect / fn), str(tmp))
            os.chmod(str(tmp), 0o644)
            if C.sha256_file(tmp) != sha:
                tmp.unlink()
                C.die("发布 %s 时内容变了（sha256 与刚才取回的不同）" % fn)
            os.replace(str(tmp), str(dst))
            sig = cfg.repo_dir / (fn + ".sig")
            if sig.exists():
                sig.unlink()
        save_meta(cfg, fn, sha, meta[fn][0], meta[fn][1])


def build_one(cfg: Config, r: Recipe, lock: Dict[str, Dict[str, object]], recipes: Sequence[Recipe],
              update_lock: bool, reference_dir: Optional[Path] = None) -> Dict[str, object]:
    """构建一个配方（调用者持有仓库锁）。lock 原地更新并写回 cfg.lock / cfg.local_lock。"""
    t0 = time.time()
    res: Dict[str, object] = {"name": r.base, "dir": r.label, "packages": []}
    missing = [s for s in r.inputs if input_root(cfg, s) is None]
    hard = [missing_note(cfg, s) for s in missing if not s.optional]
    if hard:
        C.die("%s：输入不存在：%s" % (r.label, "、".join(hard)))
    if missing:
        why = "可选输入不存在：" + "、".join(missing_note(cfg, s) for s in missing)
        C.warn("%s 跳过（%s）" % (r.label, why))
        res.update(action="skipped", reason=why, version=(lock.get(r.base) or {}).get("version"))
        return res
    deps = repo_dep_versions(r, recipes, lock, cfg)
    lines = manifest(cfg, r, deps)
    inputs = manifest_hash(lines)
    entry = lock.get(r.base)
    action, version = decide(entry, inputs, r.version, _files_ok(cfg, entry), update_lock,
                             version_floors(cfg).get(r.base))
    res.update(action=action, version=version, inputs=inputs)
    state = _inputs_state_path(cfg, r.base)
    if action == "refuse-new":
        C.die("%s：%s 里没有 %s。确认要加入仓库：psl repo build --update-lock"
              % (r.label, C.rel(cfg.local_lock if r.machine_local else cfg.lock), r.base))
    if action == "refuse-drift":
        old = state.read_text(encoding="utf-8").splitlines() if state.is_file() else []
        diff = manifest_diff(old, lines) if old and manifest_hash(old) == entry["inputs"] else []      # type: ignore[index]
        detail = ("\n  " + "\n  ".join(diff)) if diff else "\n  （没有上次的输入清单，说不出具体变了什么）"
        C.die("%s 的输入变了（锁里 %s…，现在 %s…）：%s\n接受这次改动（pkgrel 加 1 并重建）：psl repo build --update-lock"
              % (r.base, str(entry["inputs"])[:23], inputs[:23], detail))     # type: ignore[index]
    if action == "skip":
        res["packages"] = sorted(entry["files"])                   # type: ignore[index]
        if not state.is_file():
            C.write_text(state, "\n".join(lines) + "\n")
        C.info("%s %s：输入和包文件都与锁一致，不构建" % (r.base, version))
        return res
    tmp_root = C.OUT / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    job_dir = Path(tempfile.mkdtemp(prefix="repo-", dir=str(tmp_root)))
    os.chmod(str(job_dir), 0o755)
    try:
        cfg.repo_dir.mkdir(parents=True, exist_ok=True)
        # 输入先复制成宿主上的规范化副本，哈希按副本再算一遍，容器只读挂副本：算进哈希的就是构建用的。
        # 副本的哈希和刚才（决定版本时）按原处算的不一样 = 有人正在改输入：停下，不拿一半新一半旧的东西去构建
        recipe_dir, roots = stage_inputs(cfg, r, job_dir / "stage")
        lines = manifest(cfg, r, deps, recipe_dir, roots)
        if manifest_hash(lines) != inputs:
            C.die("%s：输入在读取的过程中变了（另一个会话正在改 %s？）。等它改完再运行一次"
                  % (r.label, "、".join(s.path for s in r.inputs) or "配方目录"))
        shas = run_build(cfg, r, version, job_dir, recipe_dir, roots, deps)
        collect = job_dir / "collect"
        if action == "rebuild":
            want = dict(entry["files"])                            # type: ignore[index]
            bad = sorted(fn for fn in shas if shas[fn] != want.get(fn))
            if bad or sorted(shas) != sorted(want):
                msg = ["%s %s 不可复现：输入哈希与锁相同，但构建结果的 sha256 不等于锁里的值" % (r.base, version)]
                keep = None if reference_dir else cfg.state_dir / "unreproducible"   # 临时仓库（--rebuild）里不留
                for fn in bad:
                    msg.append("  %s\n    锁   %s\n    这次 %s" % (fn, want.get(fn), shas[fn]))
                    if keep:
                        keep.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(str(collect / fn), str(keep / fn))
                    for d in (reference_dir, cfg.repo_dir):
                        ref = d / fn if d else None
                        if ref and ref.is_file() and C.sha256_file(ref) == want.get(fn):
                            msg += ["    " + l for l in member_diff(ref, collect / fn)]
                            break
                    else:
                        msg.append("    （没有 sha256 与锁相符的参考包，无法列出不同的成员）")
                if keep:
                    msg.append("这次的包留在 %s" % C.rel(keep))
                C.die("\n".join(msg))
        _publish(cfg, collect, shas)
        if action in ("new", "bump"):
            lock[r.base] = {"version": version, "inputs": inputs, "files": dict(sorted(shas.items()))}
            write_locks(cfg, lock)
        C.write_text(state, "\n".join(lines) + "\n")
        removed = cleanup_stale(cfg, lock, names=r.names)
        write_db(cfg, lock)
        res.update(packages=sorted(shas), removed=removed)
        what = {"new": "新包，已写入锁", "bump": "输入变了，新版本已写入锁", "rebuild": "按锁重建，sha256 与锁相符"}[action]
        for fn in sorted(shas):
            C.info("%s：%s（sha256 %s…）" % (what, fn, shas[fn][:16]))
    finally:
        shutil.rmtree(str(job_dir), ignore_errors=True)
    res["seconds"] = round(time.time() - t0, 1)
    return res


def load_recipes(cfg: Config) -> Tuple[List[Recipe], List[str]]:
    """→ (存在的配方（按清单顺序）, 跳过的 local 目录)。"""
    recipes, skipped = [], []
    for rel_dir in cfg.pkgs:
        if recipe_missing_ok(rel_dir):
            skipped.append(rel_dir)
            continue
        recipes.append(load_recipe(rel_dir))
    seen: Dict[str, str] = {}
    for r in recipes:
        for n in [r.base] + r.names:
            if seen.get(n, r.label) != r.label:
                C.die("包名 %s 同时出现在 %s 和 %s" % (n, seen[n], r.label))
            seen[n] = r.label
    return recipes, skipped


def _select(recipes: Sequence[Recipe], names: Sequence[str]) -> List[Recipe]:
    if not names:
        return list(recipes)
    known = {n: r for r in recipes for n in [r.base] + r.names}
    unknown = [n for n in names if n not in known]
    if unknown:
        C.die("清单里没有这些包：%s" % "、".join(unknown))
    return [r for r in recipes if any(known[n] is r for n in names)]


def build(cfg: Config, names: Sequence[str] = (), update_lock: bool = False,
          reference_dir: Optional[Path] = None) -> List[Dict[str, object]]:
    recipes, skipped = load_recipes(cfg)
    if not recipes:
        C.die("%s 里没有可以构建的包（pkg = …）" % C.rel(cfg.conf))
    for d in skipped:
        C.info("跳过 %s（local/ 不在这个检出里）" % d)
    todo = _select(recipes, names)
    check_sdk(update_lock)
    results = []
    with _Flock(cfg.flock_path), P._sigterm_as_exit():
        lock = read_locks(cfg)
        if update_lock and not names:
            gone = sorted(set(lock) - {r.base for r in recipes} - {Path(d).name for d in skipped})
            for g in gone:
                C.info("%s 已不在清单里：从锁里去掉（它的最高版本 %s 留在版本历史里）" % (g, lock[g]["version"]))
            if gone:
                write_locks(cfg, lock)      # 去掉之前先把它们的版本记进历史
                for g in gone:
                    del lock[g]
                write_locks(cfg, lock)
        cfg.repo_dir.mkdir(parents=True, exist_ok=True)
        write_db(cfg, lock)             # 后面的构建容器从这里装本仓库的依赖：先保证数据库与现有文件一致
        for r in todo:
            results.append(build_one(cfg, r, lock, recipes, update_lock, reference_dir))
        if update_lock:
            write_locks(cfg, lock)      # 条目在两个锁文件之间的归属（配方的输入改了）也在这里整理
        if not names:
            for fn in cleanup_stale(cfg, lock):
                C.info("删除锁里没有登记的包文件 %s" % fn)
        write_db(cfg, lock)
    return results


# ================================================================ 核对
def _not_in_checkout(cfg: Config, spec: InputSpec) -> bool:
    """这份检出里根本没有这个输入所在的工作树（公开检出没有 WORK/stageA 等）——不同于“工作树在、产物暂时不全”。"""
    if spec.path == PUBKEY_INPUT:
        return False
    return not (cfg.work / Path(spec.path).parts[0]).exists()


def status(cfg: Config) -> List[Dict[str, object]]:
    """清单里每个包的状态（不起容器）。state：
      ok         输入哈希、包文件都与锁相符
      drift      输入与锁不同            new       锁里没有
      missing    锁里登记的包文件不在    mismatch  包文件的 sha256 与锁不符
      no-input   必需的（不带 ? 的）输入不存在：psl repo build 会失败
      unchecked  可选输入不存在、锁里有它、包文件与锁相符：包还在仓库里，但没法核对它是否仍与输入相符
      skipped    不属于这份检出（local/ 的配方不在；或可选输入不存在而且锁里没有它 / 输入所在的工作树整个不在）"""
    recipes, skipped = load_recipes(cfg)
    lock = read_locks(cfg)
    out: List[Dict[str, object]] = []
    for d in skipped:
        e = lock.get(Path(d).name) or {}
        out.append({"name": Path(d).name, "dir": d, "state": "skipped", "note": "local/ 不在这个检出里",
                    "version": e.get("version"), "files": {}, "local": False})
    for r in recipes:
        e = lock.get(r.base)
        row: Dict[str, object] = {"name": r.base, "dir": r.label, "version": (e or {}).get("version"),
                                  "arch": r.arch, "files": {}, "note": "", "local": r.machine_local}
        files: Dict[str, str] = {}
        for fn, sha in sorted(((e or {}).get("files") or {}).items()):     # type: ignore[union-attr]
            p = cfg.repo_dir / fn
            files[fn] = "missing" if not p.is_file() else ("ok" if C.sha256_file(p) == sha else "mismatch")
        row["files"] = files
        row["signed"] = bool(files) and all((cfg.repo_dir / (fn + ".sig")).is_file() for fn in files)
        absent = [s for s in r.inputs if input_root(cfg, s) is None]
        hard = [missing_note(cfg, s) for s in absent if not s.optional]
        if hard:
            row.update(state="no-input", note="必需的输入不存在：" + "、".join(hard))
        elif absent:
            note = "输入不存在：" + "、".join(missing_note(cfg, s) for s in absent)
            if e is None:
                row.update(state="skipped", note=note)
            elif "mismatch" in files.values():
                row.update(state="mismatch", note=note + "（无法重建）")
            elif "missing" in files.values():
                if all(_not_in_checkout(cfg, s) for s in absent):
                    row.update(state="skipped", note=note)
                else:
                    row.update(state="missing", note=note + "（无法重建）")
            else:
                row.update(state="unchecked", note=note + "：包文件与锁相符，但没有核对它是否仍与输入相符")
        elif e is None:
            row.update(state="new", note="锁里没有（psl repo build --update-lock）")
        else:
            try:
                deps = repo_dep_versions(r, recipes, lock, cfg)
                h = manifest_hash(manifest(cfg, r, deps))
            except C.PslError as err:
                h = None
                row["note"] = str(err).splitlines()[0]
            if h is not None and h != e["inputs"]:
                row.update(state="drift", note="输入与锁不同（psl repo build --update-lock）")
            elif "mismatch" in files.values():
                row["state"] = "mismatch"
            elif "missing" in files.values() or h is None:
                row["state"] = "missing"
            else:
                row["state"] = "ok"
        out.append(row)
    return out


GOOD_STATES = ("ok", "skipped", "unchecked")


def verify(cfg: Config, sig_presence: bool = True, strict: bool = False) -> List[str]:
    """锁 ↔ 输入 ↔ 包文件 ↔ 数据库。返回问题列表（空 = 一致）。skipped 的包不算问题；unchecked 的包（包在、输入不在）
    只在 strict 时算问题。sig_presence：只有一部分文件有 .sig 也算问题。
    strict（镜像构建、自测用）：另外在只读容器里核对元数据缓存就是包文件里的内容（check_meta）。"""
    problems = []
    rows = status(cfg)
    lock = read_locks(cfg)
    for row in rows:
        st = row["state"]
        if st == "ok" or st == "skipped":
            continue
        if st == "unchecked":
            if strict:
                problems.append("%s：%s" % (row["name"], row["note"]))
            continue
        if st in ("missing", "mismatch"):
            for fn, fs in row["files"].items():                 # type: ignore[union-attr]
                if fs != "ok":
                    problems.append("%s：包文件 %s %s%s" % (row["name"], fn, "不存在" if fs == "missing" else "的 sha256 与锁不符",
                                                        "；" + str(row["note"]) if row["note"] else ""))
            if row["note"] and all(fs == "ok" for fs in row["files"].values()):    # type: ignore[union-attr]
                problems.append("%s：%s" % (row["name"], row["note"]))
        else:
            problems.append("%s：%s" % (row["name"], row["note"]))
    known = {str(r["name"]) for r in rows}
    for name in sorted(set(lock) - known):
        problems.append("%s：锁里有，清单里没有（psl repo build --update-lock 会去掉它）" % name)
    keep = {fn for e in lock.values() for fn in e["files"]}     # type: ignore[union-attr]
    if cfg.repo_dir.is_dir():
        for p in sorted(cfg.repo_dir.iterdir()):
            if P.split_pkgfile(p.name) is not None and p.name not in keep:
                problems.append("仓库目录里有锁没有登记的包文件 %s" % p.name)
    try:
        if strict:
            problems += check_meta(cfg, lock)
        db, fdb, _ = render_db(cfg, lock)
        for name, data in zip(cfg.db_names, (db, fdb)):
            p = cfg.repo_dir / name
            if not p.is_file():
                problems.append("没有数据库 %s（psl repo build）" % name)
            elif p.read_bytes() != data:
                problems.append("数据库 %s 与按锁和包文件生成的不一致（psl repo build 会重写）" % name)
    except C.PslError as e:
        problems.append("生成数据库失败：%s" % str(e).splitlines()[0])
    sigs = signature_presence(cfg, lock) if sig_presence else {}
    if any(sigs.values()) and not all(sigs.values()):
        problems.append("只有一部分文件有签名，缺：%s（psl repo sign）" % "、".join(f for f, ok in sorted(sigs.items()) if not ok))
    return problems


def rebuild_check(cfg: Config, names: Sequence[str] = ()) -> List[str]:
    """§4.4：在全新的临时仓库目录里按锁重建，比较每个包和数据库。返回问题列表。"""
    recipes, _ = load_recipes(cfg)
    todo = _select(recipes, names)
    lock = read_locks(cfg)
    tmp_root = C.OUT / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="repo-rebuild-", dir=str(tmp_root)))
    problems: List[str] = []
    try:
        t = load_config(cfg.conf, tmp / cfg.name, tmp / LOCK_BASENAME, cfg.work, cfg.key_dir)
        t.repo_dir.mkdir(parents=True)
        for src, dst in ((cfg.lock, t.lock), (cfg.local_lock, t.local_lock)):
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(src), str(dst))
        rebuilt = {r.base for r in todo}
        buildable = []
        for r in recipes:
            if any(input_root(cfg, s) is None for s in r.inputs):
                if r.base in rebuilt:
                    C.warn("%s 跳过（输入不存在）" % r.base)
                continue
            if r.base in rebuilt:
                buildable.append(r.base)
                continue
            # 不重建的包（可能被依赖）：从现有仓库复制 sha256 与锁相符的文件
            for fn, sha in sorted(((lock.get(r.base) or {}).get("files") or {}).items()):   # type: ignore[union-attr]
                src = cfg.repo_dir / fn
                if src.is_file() and C.sha256_file(src) == sha:
                    shutil.copyfile(str(src), str(t.repo_dir / fn))
                    m = load_meta(cfg, fn, sha)
                    if m:
                        save_meta(t, fn, sha, str(m["pkginfo"]), list(m["files"]))     # type: ignore[arg-type]
        if not buildable:
            return ["没有可以重建的包"]
        try:
            build(t, buildable, update_lock=False, reference_dir=cfg.repo_dir)
        except C.PslError as e:
            return [str(e)]
        for base in buildable:
            for fn, sha in sorted(lock[base]["files"].items()):            # type: ignore[union-attr]
                got = C.sha256_file(t.repo_dir / fn)
                cur = cfg.repo_dir / fn
                if got != sha:
                    problems.append("%s：重建的 sha256 %s ≠ 锁 %s" % (fn, got, sha))
                elif not cur.is_file() or C.sha256_file(cur) != got:
                    problems.append("%s：重建的结果与锁相符，但现有仓库里的文件%s" % (fn, "不存在" if not cur.is_file() else "不同"))
                else:
                    C.info("重建相同：%s（sha256 %s…）" % (fn, got[:16]))
        for name in cfg.db_names:
            a, b = cfg.repo_dir / name, t.repo_dir / name
            if not a.is_file():
                problems.append("现有仓库没有 %s" % name)
            elif a.read_bytes() != b.read_bytes():
                problems.append("%s：重建的数据库与现有的不同（%s ≠ %s）" % (name, C.sha256_file(b)[:16], C.sha256_file(a)[:16]))
            else:
                C.info("重建相同：%s（sha256 %s…）" % (name, C.sha256_file(a)[:16]))
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)
    return problems


# ================================================================ 签名
KEY_INIT_SH = r"""
set -euo pipefail
umask 077
export GNUPGHOME=/tmp/gnupg
mkdir -m 0700 "$GNUPGHOME"
gpg --batch --quiet --faked-system-time "${SOURCE_DATE_EPOCH}!" --pinentry-mode loopback --passphrase '' \
    --quick-generate-key "$PSL_KEY_UID" ed25519 sign never >/dev/null 2>/tmp/gen.log || { cat /tmp/gen.log >&2; exit 1; }
fpr=$(gpg --batch --with-colons --list-keys | awk -F: '$1 == "fpr" { print $10; exit }')
[ -n "$fpr" ]
gpg --batch --armor --export "$fpr" > /tmp/pubkey.asc
gpgconf --kill all || true
own=$(stat -c %u:%g /psl/key)
cp -R "$GNUPGHOME/private-keys-v1.d" /psl/key/private-keys-v1.d
cp "$GNUPGHOME/pubring.kbx" /psl/key/pubring.kbx
cp "$GNUPGHOME/trustdb.gpg" /psl/key/trustdb.gpg 2>/dev/null || true
cp /tmp/pubkey.asc /psl/key/pubkey.asc
printf '%s\n' "$fpr" > /psl/key/fingerprint
chown -R "$own" /psl/key 2>/dev/null || true
chmod 0700 /psl/key /psl/key/private-keys-v1.d
chmod 0600 /psl/key/private-keys-v1.d/* /psl/key/pubring.kbx
chmod 0644 /psl/key/pubkey.asc /psl/key/fingerprint
printf '%s\n' "$fpr"
"""

# "$@" = 要签名的文件名（在 /psl/repo 里）。密钥目录只读：复制到容器自己的 /tmp 再用
SIGN_SH = r"""
set -euo pipefail
umask 077
export GNUPGHOME=/tmp/gnupg
mkdir -m 0700 "$GNUPGHOME"
cp -R /psl/key/private-keys-v1.d "$GNUPGHOME/private-keys-v1.d"
cp /psl/key/pubring.kbx "$GNUPGHOME/pubring.kbx"
chmod -R go-rwx "$GNUPGHOME"
fpr=$(cat /psl/key/fingerprint)
own=$(stat -c %u:%g /psl/repo)
cd /psl/repo
for f in "$@"; do
  rm -f ".$f.sig.part-psl"
  gpg --batch --quiet --no-tty --faked-system-time "${SOURCE_DATE_EPOCH}!" --pinentry-mode loopback --passphrase '' \
      --local-user "$fpr" --digest-algo SHA512 --no-armor --output ".$f.sig.part-psl" --detach-sign "$f" 2>/tmp/sign.log \
    || { grep -v 'faked system time' /tmp/sign.log >&2 || true; exit 1; }
  chmod 0644 ".$f.sig.part-psl"
  chown "$own" ".$f.sig.part-psl" 2>/dev/null || true
  mv -f ".$f.sig.part-psl" "$f.sig"
done
gpgconf --kill all || true
"""

# "$@" = 要验签的文件名。只有公钥；输出每个文件一行 "ok|bad <文件名>"
VERIFY_SH = r"""
set -uo pipefail
umask 077
export GNUPGHOME=/tmp/gnupg
mkdir -m 0700 "$GNUPGHOME"
gpg --batch --quiet --import /psl/pubkey.asc 2>/dev/null || { echo "import-failed"; exit 2; }
fpr=$(cat /psl/fingerprint)
cd /psl/repo
for f in "$@"; do
  if [ -f "$f.sig" ] && gpg --batch --no-tty --status-fd 1 --verify "$f.sig" "$f" 2>/dev/null \
       | grep -q "^\[GNUPG:\] VALIDSIG $fpr "; then
    printf 'ok %s\n' "$f"
  else
    printf 'bad %s\n' "$f"
  fi
done
"""


def has_key(cfg: Config) -> bool:
    d = cfg.key_dir
    return (d / "pubring.kbx").is_file() and (d / "private-keys-v1.d").is_dir() \
        and (d / PUBKEY_NAME).is_file() and (d / FPR_NAME).is_file()


def fingerprint(cfg: Config) -> Optional[str]:
    try:
        return (cfg.key_dir / FPR_NAME).read_text().strip() or None
    except OSError:
        return None


def key_init(cfg: Config) -> str:
    d = cfg.key_dir
    if d.exists() and any(p.name in ("pubring.kbx", "private-keys-v1.d", PUBKEY_NAME, FPR_NAME) for p in d.iterdir()):
        C.die("%s 里已经有密钥：psl 不会覆盖或删除已有的签名密钥" % C.rel(d))
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(str(d), 0o700)
    cp = _plain_container(["bash", "-c", KEY_INIT_SH], mounts=[(d, IN_KEY, "rw")],
                          env={"SOURCE_DATE_EPOCH": str(cfg.sde), "PSL_KEY_UID": cfg.key_uid}, capture=True, kind="key")
    fpr = (cp.stdout or "").strip().splitlines()[-1:] or [""]
    if cp.returncode != 0 or not re.match(r"^[0-9A-F]{40}$", fpr[0]) or not has_key(cfg):
        C.die("生成签名密钥失败：%s" % (cp.stderr or "").strip()[-500:])
    C.info("已生成仓库签名密钥（ed25519，不设口令，只在本机）：%s，指纹 %s" % (C.rel(d), fpr[0]))
    return fpr[0]


def key_export(cfg: Config) -> str:
    if not has_key(cfg):
        C.die("没有签名密钥：先运行 psl repo key init")
    return (cfg.key_dir / PUBKEY_NAME).read_text()


def signable(cfg: Config, lock: Optional[Dict[str, Dict[str, object]]] = None) -> List[str]:
    """要签名的文件：锁里登记且完好的包文件 + 数据库。"""
    lock = read_locks(cfg) if lock is None else lock
    out = sorted(present_files(cfg, lock))
    out += [n for n in cfg.db_names if (cfg.repo_dir / n).is_file()]
    return out


def signature_presence(cfg: Config, lock: Optional[Dict[str, Dict[str, object]]] = None) -> Dict[str, bool]:
    return {f: (cfg.repo_dir / (f + ".sig")).is_file() for f in signable(cfg, lock)}


def sign(cfg: Config) -> List[str]:
    """给仓库里的每个包文件和数据库生成 .sig。返回签了名的文件名。"""
    if not has_key(cfg):
        C.die("没有签名密钥：先运行 psl repo key init")
    with _Flock(cfg.flock_path):
        # strict：数据库是按元数据缓存生成的——签名之前从包文件重新取一遍核对，不给没核对过的数据库签名
        problems = verify(cfg, sig_presence=False, strict=False)
        if not problems:
            problems = check_meta(cfg)
        if problems:
            C.die("仓库与锁不一致，不签名：\n  " + "\n  ".join(problems))
        files = signable(cfg)
        if not files:
            C.die("仓库里没有可以签名的文件：先运行 psl repo build")
        cp = _plain_container(["bash", "-c", SIGN_SH, "psl-sign"] + files,
                              mounts=[(cfg.key_dir, IN_KEY, "ro"), (cfg.repo_dir, IN_REPO, "rw")],
                              env={"SOURCE_DATE_EPOCH": str(cfg.sde)}, capture=True, kind="sign")
        if cp.returncode != 0:
            C.die("签名失败：%s" % (cp.stderr or "").strip()[-500:])
        miss = [f for f in files if not (cfg.repo_dir / (f + ".sig")).is_file()]
        if miss:
            C.die("签名容器没有生成：%s" % "、".join(f + ".sig" for f in miss))
        for p in sorted(cfg.repo_dir.glob("*.sig")):
            if p.name[:-4] not in files:
                p.unlink()
    return files


def verify_signatures(cfg: Config) -> Dict[str, str]:
    """{文件名: "ok" | "bad" | "missing"}。只用公钥和指纹。"""
    if not ((cfg.key_dir / PUBKEY_NAME).is_file() and fingerprint(cfg)):
        C.die("没有公钥 %s：先运行 psl repo key init" % C.rel(cfg.key_dir / PUBKEY_NAME))
    files = signable(cfg)
    out = {f: "missing" for f in files if not (cfg.repo_dir / (f + ".sig")).is_file()}
    todo = [f for f in files if f not in out]
    if todo:
        cp = _plain_container(["bash", "-c", VERIFY_SH, "psl-verify"] + todo,
                              mounts=[(cfg.repo_dir, IN_REPO, "ro"), (cfg.key_dir / PUBKEY_NAME, "/psl/pubkey.asc", "ro"),
                                      (cfg.key_dir / FPR_NAME, "/psl/fingerprint", "ro")], capture=True, kind="verify")
        seen = {}
        for line in (cp.stdout or "").splitlines():
            st, _, name = line.partition(" ")
            if st in ("ok", "bad") and name:
                seen[name] = st
        for f in todo:
            out[f] = seen.get(f, "bad")
    return out


# ================================================================ 命令
def _cfg(args) -> Config:
    return load_config(getattr(args, "conf", None), getattr(args, "repo_dir", None), getattr(args, "lock", None),
                       getattr(args, "work", None), getattr(args, "key_dir", None))


def cmd_build(args) -> int:
    from psl import sdk
    with sdk.use_backend(getattr(args, "backend", None)):
        return _cmd_build(args)


def _cmd_build(args) -> int:
    cfg = _cfg(args)
    results = build(cfg, args.names, update_lock=args.update_lock)
    for r in results:
        print("%s\t%s\t%s\t%s" % (r["name"], r.get("version") or "-", r["action"], " ".join(r["packages"])))    # type: ignore[arg-type]
    C.info("仓库 %s：%s" % (C.rel(cfg.repo_dir), "、".join(cfg.db_names)))
    return 0


def cmd_verify(args) -> int:
    from psl import sdk
    with sdk.use_backend(getattr(args, "backend", None)):
        return _cmd_verify(args)


def _cmd_verify(args) -> int:
    cfg = _cfg(args)
    problems = verify(cfg, strict=args.strict)
    if args.sigs and not problems:
        for f, st in sorted(verify_signatures(cfg).items()):
            if st != "ok":
                problems.append("%s：%s" % (f, "没有签名" if st == "missing" else "验签失败"))
    if args.rebuild is not None and not problems:
        problems += rebuild_check(cfg, args.rebuild)
    for p in problems:
        print(p)
    if problems:
        C.error("psl repo verify：%d 个问题" % len(problems))
        return 1
    rows = status(cfg)
    skipped = [str(r["name"]) for r in rows if r["state"] == "skipped"]
    unchecked = [str(r["name"]) for r in rows if r["state"] == "unchecked"]
    for r in rows:
        if r["state"] == "unchecked":
            C.warn("%s %s：%s" % (r["name"], r.get("version") or "-", r["note"]))
    C.info("仓库 %s 与 %s 一致%s%s%s%s" % (C.rel(cfg.repo_dir), C.rel(cfg.lock),
                                      "，签名有效" if args.sigs else "",
                                      "，重建结果逐字节相同" if args.rebuild is not None else "",
                                      "（跳过：%s）" % "、".join(skipped) if skipped else "",
                                      "（输入不在、没有核对输入的：%s；--strict 时算失败）" % "、".join(unchecked) if unchecked else ""))
    return 0


def cmd_list(args) -> int:
    from psl import sdk
    with sdk.use_backend(getattr(args, "backend", None)):
        return _cmd_list(args)


def _cmd_list(args) -> int:
    cfg = _cfg(args)
    rows = status(cfg)
    if args.json:
        print(json.dumps({"repo": str(cfg.repo_dir), "name": cfg.name, "fingerprint": fingerprint(cfg),
                          "packages": rows}, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for r in rows:
            files = " ".join(sorted(r["files"])) or "-"          # type: ignore[arg-type]
            print("%s %s %s %s %s%s" % (C.pad(str(r["name"]), 20), C.pad(str(r.get("version") or "-"), 14),
                                        C.pad(str(r["state"]), 9), "签名" if r.get("signed") else "未签",
                                        files, ("  # " + str(r["note"])) if r.get("note") else ""))
    return 0 if all(r["state"] in GOOD_STATES for r in rows) else 1


def cmd_sign(args) -> int:
    from psl import sdk
    with sdk.use_backend(getattr(args, "backend", None)):
        return _cmd_sign(args)


def _cmd_sign(args) -> int:
    cfg = _cfg(args)
    files = sign(cfg)
    for f in files:
        print(f + ".sig")
    C.info("已签名 %d 个文件（密钥 %s）" % (len(files), fingerprint(cfg)))
    return 0


def cmd_key(args) -> int:
    from psl import sdk
    with sdk.use_backend(getattr(args, "backend", None)):
        return _cmd_key(args)


def _cmd_key(args) -> int:
    cfg = _cfg(args)
    if args.key_command == "init":
        print(key_init(cfg))
    else:
        text = key_export(cfg)
        if args.output:
            C.write_text(Path(args.output), text, 0o644)
        else:
            sys.stdout.write(text)
    return 0


def register(sub) -> None:
    p = sub.add_parser("repo", help="可复现的基础层软件包仓库 psl：build / verify / list / sign / key",
                       description="基础层软件包仓库 psl（base/DESIGN.md）：按 base/repo.conf 和 base/versions.lock "
                                   "在一次性 SDK 容器里可复现地构建，自己生成数据库，可选签名。只在本机，不发布。")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--conf", metavar="文件", help="仓库配置（默认 base/repo.conf）")
    common.add_argument("--lock", metavar="文件", help="版本锁（默认与配置同目录的 versions.lock）")
    common.add_argument("--repo-dir", metavar="目录", help="仓库目录（默认 out/repo/<仓库名>）")
    common.add_argument("--work", metavar="目录", help="WORK 目录（默认 devtools 的上一级；测试用）")
    common.add_argument("--key-dir", metavar="目录", help="签名密钥目录（默认 out/keys/repo；只能在它里面）")
    common.add_argument("--backend", choices=("builder", "docker"), default=None,
                        help="构建环境：builder = Builder VM 里 SDK 根上的一次性 chroot（默认，M5.8）；docker = 一次性 SDK 容器。"
                             "默认取环境变量 PSL_BUILD_BACKEND")
    s = p.add_subparsers(dest="repo_command", metavar="<子命令>")
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])

    b = s.add_parser("build", parents=[common], help="构建清单里的包（默认全部），重写数据库")
    b.add_argument("names", nargs="*", metavar="包名")
    b.add_argument("--update-lock", action="store_true", help="接受输入的变化：提高版本、重建、写回 versions.lock")
    b.set_defaults(func=cmd_build)

    v = s.add_parser("verify", parents=[common], help="核对锁、输入、包文件、数据库（--sigs 验签，--rebuild 重建比较）")
    v.add_argument("--sigs", action="store_true", help="核对每个 .sig")
    v.add_argument("--strict", action="store_true",
                   help="严格：输入不在、没法核对的包（unchecked）也算失败；并在只读容器里核对元数据缓存与包文件一致")
    v.add_argument("--rebuild", nargs="*", metavar="包名", default=None,
                   help="在全新的临时仓库里重建（不给包名 = 全部）并逐字节比较")
    v.set_defaults(func=cmd_verify)

    l = s.add_parser("list", parents=[common], help="清单里的包和它们的状态")
    l.add_argument("--json", action="store_true")
    l.set_defaults(func=cmd_list)

    g = s.add_parser("sign", parents=[common], help="给包文件和数据库生成分离签名")
    g.set_defaults(func=cmd_sign)

    k = s.add_parser("key", help="签名密钥：init / export")
    ks = k.add_subparsers(dest="key_command", metavar="<init|export>")
    k.set_defaults(func=lambda a: (k.print_help(), 2)[1])
    ki = ks.add_parser("init", parents=[common], help="生成 ed25519 签名密钥（已有时拒绝）")
    ki.set_defaults(func=cmd_key)
    ke = ks.add_parser("export", parents=[common], help="输出公钥（ASCII）")
    ke.add_argument("-o", "--output", metavar="文件")
    ke.set_defaults(func=cmd_key)
