"""目标上的 pacman 包与本地仓库 psl-local（DESIGN.md §5）：psl pkg build|list|remove|install。

psl pkg build <PKGBUILD 目录>... [--no-check] [--rebuild] [--allow-older]
                                     （--all：标准包，按依赖顺序；没有 local/ 时只构建原创包）
  每个目录两个一次性 SDK 容器，整个过程持有 out/repo/psl-local.lock（flock）：
  1. 构建容器（sdk.run_in_sdk，用户 psl，免密 sudo），挂载：
       /psl/pkgbuild  PKGBUILD 目录（只读）。复制到容器里的 ~/psl-build/recipe 再构建（不带 .git、build-psl/
                      和包文件；src/ 等其它内容原样保留）：绑定挂载上编译慢，makepkg 还会改写 PKGBUILD
       /psl/repo      out/repo/psl-local（只读）：给 pacman 当本地仓库和缓存目录，依赖里的本地包从这里装
       /psl/result    本次构建的临时目录（读写，0777：容器里的 uid 不必等于宿主用户）
       /psl/lib/psl   devtools/psl（只读）：版本决定这一步就是本模块的 container_stamp()
       /psl/work/pico-copro、/psl/work/monado-pico、/psl/work/simulator（WORK_SOURCES 里存在的那些）
                      只给 local/ 下的 PKGBUILD，只读，PSL_WORK=/psl/work。WORK 的其它内容（固件、OTA、
                      stageA、devtools/out/keys…）一律不挂进容器
     步骤：makepkg --nobuild --syncdeps（装依赖、解包、prepare()、pkgver()）→ 计算“输入”的哈希、决定版本
     （见下）→ makepkg --noextract（build()、check()、package()；PKGDEST 在容器自己的文件系统里）→
     把生成的包复制到 /psl/result。Ctrl-C（SIGINT）/ SIGTERM（例如 timeout 命令）时宿主先 docker kill 容器、
     等它消失，再释放锁（容器里 TINI_KILL_PROCESS_GROUP=1）。psl 被 SIGKILL 时来不及清理，但构建容器本来就
     写不了 psl-local（只有下面的发布容器能写，它只运行一两秒）。
  2. 发布容器（root，没有网络）：/psl/result 只读，/psl/repo 读写。包先复制成 .<文件名>.part-psl，
     改名成正式文件名后马上 repo-add --prevent-downgrade（--allow-older 时不加），属主改成仓库目录的属主。
     被顶替的旧包文件在 repo-add 之后才由宿主删掉（不用 repo-add --remove，那样会先删旧文件再换数据库）。
     发布成功后状态文件记下这个包发布过的所有版本（max_version / published：原来记的 + 发布前 psl-local 里的
     版本 + 这次的版本；状态记录缺失或是旧格式时，发布前的版本只能从数据库里知道）。
  repo-add 拒绝某个包（仓库里已有更新的版本）时 psl pkg build 失败（PslError，退出码非 0），刚放进去的文件删掉。

版本（每个包在 psl-local 里的版本只升不降；内容没变时不变）：
  输入 = PKGBUILD 目录（不含点文件/点目录、编辑器备份、build-psl/、包文件）+ prepare() 之后的 $srcdir
  （不含点文件，所以 local 包从 WORK 复制来的源码也算在内）+ SDK 的包清单和 makepkg.conf + 构建时装上的本地依赖
  （depends/makedepends，不含 checkdepends）的版本。哈希记在 out/repo/psl-local.inputs.json（只对文件名和
  sha256 都与数据库一致的条目有效）。
  - 输入和登记的一样、登记的文件完好：不构建，沿用仓库里的包（--rebuild：照样构建并跑 check()，但仍保留原来的包）
  - 输入一样、登记的文件缺失或 sha256 不符：按登记的版本重新构建，替换坏文件
  - 输入变了：PKGBUILD 的版本（有 pkgver() 时是它算出的版本）比登记的新就用它；否则沿用登记的 [epoch:]pkgver、
    pkgrel 加 1。例外：没有 pkgver() 的 PKGBUILD 写的 epoch:pkgver 比登记的旧 = 真的要回退，报错，
    除非给了 --allow-older（那时数据库里换成这个旧版本）。“登记的”取数据库里的版本和状态文件记下的发布过的最高版本
    中更高的那个：--allow-older 回退之后再往前走，也不会重复使用以前发布过的版本号
psl pkg list [--json]   psl-local 里的包：名字、版本、架构、大小、构建时间，并逐个核对包文件的 sha256
                        （MISSING / MISMATCH 时退出码 1）；还列出没登记的包文件
psl pkg remove <包名>…  从 psl-local 删除包：持有同一把锁（out/repo/psl-local.lock），先把要删的版本记进发布历史，
                        再在一次性容器（root，没有网络）里 repo-remove，然后删掉这些包的包文件（数据库登记的、被顶替
                        留下的旧版本，以及 .sig）。状态文件里只留下发布历史（max_version / published）、来源和删除时间：
                        以后重新构建同名的包也不会重复使用这些版本号。有名字不在 psl-local 里时什么都不改，退出码 1。
                        成功时每个包只打印一行（psl-local 里还有别的包依赖它时，另有一行警告）。不卸载目标上已经装了的包
psl pkg install …       解析器挂在这里，实现在 devkit.py（devkit.add_pkg_install_args / devkit.cmd_pkg_install）

给其它模块的 API：
  STANDARD_DIRS                    标准包的目录（相对 devtools），按依赖顺序
  repo_dir() -> Path               out/repo/psl-local
  repo_db() -> Optional[Path]      out/repo/psl-local/psl-local.db.tar.gz（还没有时 None）
  read_repo(db=None, verify=False) -> Dict[str, Dict]
                                   数据库内容：包名 → {name, version, filename, arch, csize, isize, desc, base,
                                   builddate, depends, sha256, file_exists}；verify=True 时另有
                                   file_status = "ok" | "missing" | "mismatch"（现算包文件的 sha256）
  verify_repo(entries=None) -> Dict[str, str]
                                   包名 → file_status（doctor 可以用）
  build(dirs, check=True, rebuild=False, allow_older=False) -> List[Dict]
                                   按给出的顺序逐个构建；每个目录返回 {dir, action, version, packages（构建后
                                   psl-local 里这个 PKGBUILD 的包文件名）, added, kept, rejected, removed, seconds}
                                   action = build | skip | verify。任何失败都抛 PslError
  remove(names) -> List[Dict]      从 psl-local 删除包，返回 [{name, version, files（删掉的包文件名）}]
  cleanup_superseded() / orphan_files() / split_pkgfile() / vercmp() / resolve_pkgbuild_dir()
  状态文件的更新（纯函数，返回新字典）：version_history() / record_published() / record_verified() /
  record_removing() / record_removed()
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import itertools
import json
import os
import re
import shutil
import signal
import stat
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from psl import common as C

DB_NAME = C.LOCAL_REPO + ".db.tar.gz"
LOCK_NAME = C.LOCAL_REPO + ".lock"
STATE_NAME = C.LOCAL_REPO + ".inputs.json"    # out/repo/psl-local.inputs.json（不在仓库目录里，不对外提供）

# 标准包（DESIGN.md §5），按依赖顺序：monado-pico 的 check() 用 psl-copro-sim；psl-emu-copro 依赖其余几个
STANDARD_DIRS = ("pkgs/psl-devkit", "local/pkgs/pico-copro", "local/pkgs/psl-copro-sim",
                 "local/pkgs/monado-pico", "pkgs/psl-emu-guest", "local/pkgs/psl-emu-copro")

# local/ 下的 PKGBUILD 从 WORK 的这些子目录复制源码：只把它们（只读）挂进容器
# simulator：psl-copro-sim 的录制回放要它的 backend/ 里两个头文件，psl-simulator 打包它的房间应用和 psl-sim
WORK_SOURCES = ("pico-copro", "monado-pico", "stageb-qemu/out/export/emu", "simulator")

# 输入来自别的会话的导出的包：导出目录（相对 WORK）在时才算标准包（排在标准包之后）
# psl-simulator（M4 的模拟器在客体里用的部分）：源码在 WORK/simulator，在时才算标准包
OPTIONAL_DIRS = (("local/pkgs/psl-emu-vivian", "stageb-qemu/out/export/emu"),
                 ("local/pkgs/psl-simulator", "simulator/app"))


def standard_rel_dirs() -> List[str]:
    """标准包的目录（相对 devtools，按依赖顺序）：STANDARD_DIRS，加上输入已经到位的 OPTIONAL_DIRS。"""
    return list(STANDARD_DIRS) + [d for d, need in OPTIONAL_DIRS if (C.WORK / need).is_dir()]

IN_PKGBUILD = "/psl/pkgbuild"
IN_WORK = "/psl/work"
IN_REPO = "/psl/repo"
IN_RESULT = "/psl/result"
IN_LIB = "/psl/lib"

# 包文件名：<名字>-<[epoch:]pkgver>-<pkgrel>-<arch>.pkg.tar[.压缩]
PKG_RE = re.compile(r"^(?P<name>.+)-(?P<ver>[^-]+-[^-]+)-(?P<arch>[^-]+)\.pkg\.tar(\.[A-Za-z0-9]+)?$")
INPUTS_FORMAT = "psl-pkg-inputs/1"     # 改了输入的算法就改这里（所有包的输入随之变化）

# 构建容器（以 psl 运行，bash -lc）。环境：PSL_PKG_NOCHECK、PSL_PKG_LABEL、PSL_WORK（只给 local/）；挂载见模块文档
BUILD_SH = r"""
set -euo pipefail
log() { printf '[psl-pkg %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
B=$HOME/psl-build                 # 容器自己的文件系统（不是绑定挂载）
R=/psl/repo                       # 只读
OUT=/psl/result
DB=psl-local.db.tar.gz
rm -rf "$B"
mkdir -p "$B/recipe" "$B/build" "$B/srcdest" "$B/logs" "$B/pkgdest"
tar -C /psl/pkgbuild --exclude=./.git --exclude=./build-psl --exclude='*.pkg.tar*' --exclude='*.src.tar*' -cf - . \
  | tar -C "$B/recipe" -xf -
log "挂载：$(awk '$5 ~ "^/psl/" { split($6, o, ","); printf "%s(%s) ", $5, o[1] }' /proc/self/mountinfo)"

# 已有本地仓库：数据库放进同步库目录；[psl-local] 排在第一个仓库前面（与 repo.py 给目标的配置一致）；
# /psl/repo（只读）同时作为缓存目录，本地包原地读，不会被复制进 devtools/cache/pkg，pacman 也删不了它。
# SigLevel = Never：本地包没有签名（Optional 时 pacman 找不到 .sig 会把包“重新下载”进官方包的缓存）
if [ -f "$R/$DB" ]; then
  dbpath=$(pacman-conf DBPath)
  sudo install -m 0644 "$R/$DB" "${dbpath%/}/sync/psl-local.db"
  awk -v repo="$R" '
    !done && /^\[/ && $0 != "[options]" {
      print "CacheDir    = " repo "/"
      print ""
      print "[psl-local]"
      print "SigLevel = Never"
      print "Server = file://" repo
      print ""
      done = 1
    }
    { print }' /etc/pacman.conf > "$B/pacman.conf"
  sudo install -m 0644 "$B/pacman.conf" /etc/pacman.conf
  log "psl-local 已加入容器的 pacman 配置（仓库顺序：$(pacman-conf --repo-list | tr '\n' ' ')）：$(pacman -Sl psl-local | awk '{printf "%s-%s ", $2, $3}')"
fi

cd "$B/recipe"
export BUILDDIR="$B/build" SRCDEST="$B/srcdest" PKGDEST="$B/pkgdest" LOGDEST="$B/logs"
args=(--syncdeps --noconfirm --noprogressbar)
if [ "${PSL_PKG_NOCHECK:-0}" = 1 ]; then args+=(--nocheck); fi
log "makepkg --nobuild ${args[*]}：依赖、源码、prepare()、pkgver()（${PSL_PKG_LABEL:-?}）"
makepkg --nobuild "${args[@]}"
makepkg --printsrcinfo > "$B/srcinfo"
pacman -Sl psl-local > "$B/local-repo.txt" 2>/dev/null || : > "$B/local-repo.txt"
action=$(python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from psl import pkg; sys.exit(pkg.container_stamp(sys.argv[2:]))' \
         /psl/lib "$B" /psl/pkgbuild "$OUT")
case "$action" in
  skip) exit 0 ;;
  build|verify) ;;
  *) log "版本决定步骤的结果不对：'$action'"; exit 1 ;;
esac
log "makepkg --noextract ${args[*]}：build()、check()、package()（MAKEFLAGS=${MAKEFLAGS:-}）"
makepkg --noextract "${args[@]}"

shopt -s nullglob
built=()
for f in "$B/pkgdest"/*.pkg.tar*; do
  case "$f" in *.sig) continue ;; esac
  built+=("${f##*/}")
done
if [ ${#built[@]} -eq 0 ]; then log "makepkg 没有生成包文件"; exit 1; fi
for f in "${built[@]}"; do
  log "生成 $f（$(du -h "$B/pkgdest/$f" | cut -f1)）"
  { pacman -Qip "$B/pkgdest/$f" | grep -E '^(Name|Version|Architecture|Licenses|Depends On|Provides|Conflicts With|Installed Size) ' | sed 's/^/    /' >&2; } || true
  cp "$B/pkgdest/$f" "$OUT/$f"
  chmod 0644 "$OUT/$f"
done
printf '%s\n' "${built[@]}" > "$OUT/built.txt"
"""

# 发布容器（root，没有网络）："$@" = 要加入的包文件名（在 /psl/result 里）
PUBLISH_SH = r"""
set -euo pipefail
cd /psl/repo
own=$(stat -c %u:%g .)
for f in "$@"; do
  cp "/psl/result/$f" ".$f.part-psl"
  chmod 0644 ".$f.part-psl"
  chown "$own" ".$f.part-psl" 2>/dev/null || true
done
for f in "$@"; do mv -f ".$f.part-psl" "$f"; done
args=()
if [ "${PSL_PKG_ALLOW_OLDER:-0}" != 1 ]; then args+=(--prevent-downgrade); fi
rm -f psl-local.db.tar.gz.lck     # 宿主持有 psl-local.lock：这里的 repo-add 锁文件只能是被 docker kill 的容器留下的
repo-add "${args[@]}" psl-local.db.tar.gz "$@"
chown -h "$own" psl-local.db psl-local.db.tar.gz psl-local.files psl-local.files.tar.gz 2>/dev/null || true
chown "$own" psl-local.db.tar.gz.old psl-local.files.tar.gz.old 2>/dev/null || true
"""

# psl pkg remove 的容器（root，没有网络）："$@" = 要删的包名（宿主已核对过都在数据库里）。输出由宿主收集，
# 成功时不显示（repo-remove 删掉最后一个包时会警告 "No packages remain"）；包文件由宿主在这之后删掉
REMOVE_SH = r"""
set -euo pipefail
cd /psl/repo
own=$(stat -c %u:%g .)
rm -f psl-local.db.tar.gz.lck
repo-remove --nocolor --quiet psl-local.db.tar.gz "$@"
chown -h "$own" psl-local.db psl-local.db.tar.gz psl-local.files psl-local.files.tar.gz 2>/dev/null || true
chown "$own" psl-local.db.tar.gz.old psl-local.files.tar.gz.old 2>/dev/null || true
"""


# ================================================================ 版本比较（pacman 的 alpm_pkg_vercmp）
def _isdigit(c: str) -> bool:
    return "0" <= c <= "9"


def _isalpha(c: str) -> bool:
    return "a" <= c <= "z" or "A" <= c <= "Z"


def _rpmvercmp(a: str, b: str) -> int:
    """libalpm/version.c 的 rpmvercmp（只认 ASCII 字母数字，与 C locale 相同）。"""
    if a == b:
        return 0
    i = j = 0
    la, lb = len(a), len(b)
    while i < la and j < lb:
        si, sj = i, j
        while i < la and not (_isdigit(a[i]) or _isalpha(a[i])):
            i += 1
        while j < lb and not (_isdigit(b[j]) or _isalpha(b[j])):
            j += 1
        if i >= la or j >= lb:
            break
        if (i - si) != (j - sj):                 # 分隔符长度不同
            return -1 if (i - si) < (j - sj) else 1
        isnum = _isdigit(a[i])
        same = _isdigit if isnum else _isalpha
        ei, ej = i, j
        while ei < la and same(a[ei]):
            ei += 1
        while ej < lb and same(b[ej]):
            ej += 1
        s1, s2 = a[i:ei], b[j:ej]
        if not s2:                               # 一边是数字段、另一边是字母段：数字段更新
            return 1 if isnum else -1
        if isnum:
            s1, s2 = s1.lstrip("0"), s2.lstrip("0")
            if len(s1) != len(s2):
                return 1 if len(s1) > len(s2) else -1
        if s1 != s2:
            return -1 if s1 < s2 else 1
        i, j = ei, ej
    if i >= la and j >= lb:
        return 0
    if (i >= la and not (j < lb and _isalpha(b[j]))) or (i < la and _isalpha(a[i])):
        return -1
    return 1


def parse_evr(v: str) -> Tuple[str, str, Optional[str]]:
    """[epoch:]pkgver[-pkgrel] → (epoch（默认 "0"）, pkgver, pkgrel 或 None)，同 libalpm 的 parseEVR。"""
    i = 0
    while i < len(v) and _isdigit(v[i]):
        i += 1
    if i < len(v) and v[i] == ":":
        epoch, rest = (v[:i] or "0"), v[i + 1:]
    else:
        epoch, rest = "0", v
    k = rest.rfind("-")
    if k >= 0:
        return epoch, rest[:k], rest[k + 1:]
    return epoch, rest, None


def vercmp(a: str, b: str) -> int:
    """pacman 的 vercmp：a 比 b 旧 -1、相同 0、新 1（只有两边都带 pkgrel 时才比较 pkgrel）。"""
    if a == b:
        return 0
    e1, v1, r1 = parse_evr(a)
    e2, v2, r2 = parse_evr(b)
    ret = _rpmvercmp(e1, e2)
    if ret == 0:
        ret = _rpmvercmp(v1, v2)
        if ret == 0 and r1 is not None and r2 is not None:
            ret = _rpmvercmp(r1, r2)
    return ret


def join_version(epoch: str, pkgver: str, pkgrel: str) -> str:
    return ("%s:" % epoch if epoch and epoch != "0" else "") + "%s-%s" % (pkgver, pkgrel)


def bump_pkgrel(version: str) -> str:
    """[epoch:]pkgver-N[.M] → [epoch:]pkgver-(N+1)。"""
    e, v, r = parse_evr(version)
    head = (r or "0").split(".", 1)[0]
    n = int(head) if head.isdigit() else 0
    return join_version(e, v, str(n + 1))


# ================================================================ 版本决定
class VersionRefused(Exception):
    """PKGBUILD 写的版本比 psl-local 里登记的旧（而且没有 --allow-older）。"""


def decide_version(cand: str, derived: bool, reg: Optional[str], same_inputs: bool, files_ok: bool,
                   rebuild: bool = False, allow_older: bool = False, unchecked: bool = False,
                   current: Optional[str] = None, published: Sequence[str] = ()) -> Tuple[str, str, str]:
    """决定这次构建的动作和版本，返回 (action, version, reason)。

    cand：PKGBUILD 给出的完整版本（有 pkgver() 时是它算出的）；derived：PKGBUILD 有 pkgver()；
    reg：比较基准，即发布过的最高版本（输入没变时是登记的版本），没有时 None；same_inputs：输入哈希与登记的相同
    （而且这个 pkgbase 的每个包都登记了）；files_ok：登记的包文件都在、sha256 都对；unchecked：登记的包构建时
    跳过了 check()（--no-check）而这次要跑 check()；current：psl-local 现在登记的版本（只用于提示；None = psl-local
    里没有这个包，reg 只来自状态文件记下的发布历史）；
    published：发布过的所有版本（--allow-older 回退时避开它们：版本号永不重复使用）。
    action：build（构建并加入仓库）、skip（不构建）、verify（构建、跑 check()，结果丢掉，仓库不变）。
    reason：new / unchanged / unchanged-rebuild / unchecked / repair / newer / bumped / older-allowed。
    """
    if reg is None:
        return "build", cand, "new"
    if same_inputs:
        if not files_ok:
            return "build", reg, "repair"
        if rebuild:
            return "verify", reg, "unchanged-rebuild"
        if unchecked:
            return "verify", reg, "unchecked"
        return "skip", reg, "unchanged"
    if vercmp(cand, reg) > 0:
        return "build", cand, "newer"
    ce, cv, _ = parse_evr(cand)
    re_, rv, _ = parse_evr(reg)
    if derived or vercmp("%s:%s" % (ce, cv), "%s:%s" % (re_, rv)) == 0:
        return "build", bump_pkgrel(reg), "bumped"
    if allow_older:
        used = set(published) | {v for v in (current, reg) if v}
        v = cand
        while v in used:                       # 同名同版本、内容不同的包文件会让装过它的目标永远看不到变化
            v = bump_pkgrel(v)
        return "build", v, "older-allowed"
    if current is None:
        where = "发布过的最高版本 %s（psl-local 里现在没有这个包）" % reg
    elif current == reg:
        where = "psl-local 里登记的 %s" % reg
    else:
        where = "发布过的最高版本 %s（psl-local 现在登记的是 %s）" % (reg, current)
    raise VersionRefused(
        "PKGBUILD 的版本 %s 比%s旧（比较 epoch:pkgver；pkgrel 只在 pkgver 相同时才起作用）。"
        "确实要用这个旧版本替换：加 --allow-older；要让它成为新版本：提高 pkgver 或 epoch" % (cand, where))


# ================================================================ 输入哈希
JUNK_SUFFIXES = ("~", ".swp", ".swo", ".orig", ".rej", ".bak", ".tmp")
RECIPE_SKIP_TOP = ("build-psl",)


def is_junk(name: str) -> bool:
    """不算输入的文件/目录名：点文件和点目录（.git、.DS_Store、.*.swp、makepkg 之外的隐藏状态）、编辑器备份。"""
    return (name.startswith(".") or name.endswith(JUNK_SUFFIXES)
            or (len(name) > 1 and name.startswith("#") and name.endswith("#")))


def _is_pkgfile_name(name: str) -> bool:
    return ".pkg.tar" in name or ".src.tar" in name


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree_entries(root: Path, tag: str, recipe: bool = False, build_root: Optional[str] = None) -> List[str]:
    """目录树里算作输入的条目（排好序）："<tag> F 路径 x|- sha256" 或 "<tag> L 路径 -> 目标"。

    recipe=True（PKGBUILD 目录）时另外跳过顶层的 build-psl/ 和包文件。软链接只记目标（不跟进）；
    目标里的 build_root 前缀换成 @B，容器里构建目录的位置变了也不影响结果。"""
    out: List[str] = []
    root_s = str(root)
    if not os.path.isdir(root_s):
        return out

    def link(full: str, relp: str) -> None:
        t = os.readlink(full)
        if build_root and (t == build_root or t.startswith(build_root.rstrip("/") + "/")):
            t = "@B" + t[len(build_root.rstrip("/")):]
        out.append("%s L %s -> %s" % (tag, relp, t))

    for dirpath, dirnames, filenames in os.walk(root_s):
        rel_dir = os.path.relpath(dirpath, root_s)
        top = rel_dir == "."
        keep = []
        for d in sorted(dirnames):
            full = os.path.join(dirpath, d)
            relp = os.path.normpath(os.path.join(rel_dir, d))
            if is_junk(d) or (recipe and top and d in RECIPE_SKIP_TOP):
                continue
            if os.path.islink(full):
                link(full, relp)
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            if is_junk(f) or (recipe and (_is_pkgfile_name(f) or (top and f in RECIPE_SKIP_TOP))):
                continue
            full = os.path.join(dirpath, f)
            relp = os.path.normpath(os.path.join(rel_dir, f))
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                link(full, relp)
            elif stat.S_ISREG(st.st_mode):
                out.append("%s F %s %s %s" % (tag, relp, "x" if st.st_mode & 0o111 else "-", _sha256(full)))
    return sorted(out)


def inputs_hash(recipe: Path, srcdir: Optional[Path] = None, env_files: Sequence = (),
                local_deps: Optional[Dict[str, str]] = None, build_root: Optional[str] = None) -> Tuple[str, int]:
    """一次构建的输入哈希（"sha256:…"）和条目数。见模块文档“版本”。"""
    lines = ["V " + INPUTS_FORMAT]
    lines += tree_entries(Path(recipe), "R", recipe=True)
    if srcdir is not None:
        lines += tree_entries(Path(srcdir), "S", build_root=build_root)
    for p in env_files:
        if os.path.isfile(str(p)):
            lines.append("E %s %s" % (p, _sha256(str(p))))
    for name, ver in sorted((local_deps or {}).items()):
        lines.append("D %s %s" % (name, ver))
    data = ("\n".join(lines) + "\n").encode()
    return "sha256:" + hashlib.sha256(data).hexdigest(), len(lines)


# ================================================================ 容器里的版本决定步骤
def parse_srcinfo(text: str) -> Dict[str, object]:
    """makepkg --printsrcinfo 的输出 → {pkgbase, epoch, pkgver, pkgrel, version, pkgname: [], deps: []}。

    deps = 所有 depends / makedepends（含 _<arch> 变体和拆分包里的），去掉版本约束；不含 checkdepends。"""
    info: Dict[str, object] = {"pkgbase": "", "epoch": "0", "pkgver": "", "pkgrel": "", "pkgname": [], "deps": []}
    seen = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or " = " not in line:
            continue
        k, v = line.split(" = ", 1)
        k = k.strip()
        if k == "pkgbase":
            info["pkgbase"] = v
        elif k in ("epoch", "pkgver", "pkgrel") and k not in seen:
            seen.add(k)
            info[k] = v
        elif k == "pkgname":
            info["pkgname"].append(v)          # type: ignore[union-attr]
        elif re.match(r"^(make)?depends(_[A-Za-z0-9_]+)?$", k):
            name = re.split(r"[<>=]", v, maxsplit=1)[0].strip()
            if name and name not in info["deps"]:   # type: ignore[operator]
                info["deps"].append(name)       # type: ignore[union-attr]
    if not info["pkgbase"] and info["pkgname"]:
        info["pkgbase"] = info["pkgname"][0]    # type: ignore[index]
    info["version"] = join_version(str(info["epoch"]), str(info["pkgver"]), str(info["pkgrel"]))
    return info


def has_pkgver_func(pkgbuild_text: str) -> bool:
    return re.search(r"^[ \t]*(function[ \t]+)?pkgver[ \t]*\([ \t]*\)", pkgbuild_text, re.M) is not None


def parse_repo_list(text: str) -> Dict[str, str]:
    """`pacman -Sl psl-local` → 已安装的本地包 {名字: 已安装的版本}。"""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or "[installed" not in line:
            continue
        m = re.search(r"\[installed: ([^\]]+)\]", line)
        out[parts[1]] = m.group(1) if m else parts[2]
    return out


def stamp_pkgbuild(text: str, version: str, note: str = "") -> str:
    """把最终版本写进（容器里的）PKGBUILD 副本：改写顶格的 pkgver=/pkgrel=/epoch= 行，末尾再赋值一次并覆盖
    pkgver()。第二遍 makepkg 里 pkgver() 的结果与 pkgver 相同，makepkg 不再改写 PKGBUILD（否则会把 pkgrel 重置成 1）。"""
    epoch, pkgver, pkgrel = parse_evr(version)
    pkgrel = pkgrel or "1"
    out = []
    for line in text.splitlines():
        if line.startswith("pkgver="):
            line = "pkgver=" + pkgver
        elif line.startswith("pkgrel="):
            line = "pkgrel=" + pkgrel
        elif line.startswith("epoch="):
            line = "epoch=" + epoch
        out.append(line)
    out += ["", "# ---- psl pkg build：最终版本%s" % ((" " + note) if note else ""),
            "epoch=%s" % epoch, "pkgver=%s" % pkgver, "pkgrel=%s" % pkgrel,
            "pkgver() { printf '%%s\\n' '%s'; }" % pkgver, ""]
    return "\n".join(out)


SDK_ENV_FILES = ("/opt/psl-sdk/manifest.txt", "/etc/makepkg.conf")


def container_stamp(argv: Sequence[str]) -> int:
    """（在构建容器里运行）第一遍 makepkg 之后：算输入哈希、决定版本、改写 PKGBUILD 副本。

    argv = <构建根目录 $B> <原始 PKGBUILD 目录> <结果目录>。读 <结果目录>/registered.json（宿主写的），
    写 <结果目录>/decision.json，stdout 打印动作（build / skip / verify）。版本被拒绝时退出码 3。"""
    b, pristine, out = Path(argv[0]), Path(argv[1]), Path(argv[2])
    srcinfo = parse_srcinfo((b / "srcinfo").read_text(encoding="utf-8", errors="replace"))
    reg_all = json.loads((out / "registered.json").read_text(encoding="utf-8"))
    entries = reg_all.get("entries") or {}
    installed_local = parse_repo_list((b / "local-repo.txt").read_text()) if (b / "local-repo.txt").exists() else {}
    names = list(srcinfo["pkgname"])                                    # type: ignore[arg-type]
    pkgbase = str(srcinfo["pkgbase"])
    local_deps = {d: installed_local[d] for d in srcinfo["deps"] if d in installed_local}   # type: ignore[union-attr]
    env_files = list(SDK_ENV_FILES) + sorted(str(p) for p in Path("/etc/makepkg.conf.d").glob("*.conf"))
    h, n = inputs_hash(pristine, b / "build" / pkgbase / "src", env_files, local_deps, build_root=str(b))
    derived = has_pkgver_func((pristine / "PKGBUILD").read_text(encoding="utf-8", errors="replace"))
    cand = str(srcinfo["version"])
    regs = [entries[x] for x in names if x in entries and entries[x].get("version")]
    reg = highest = None
    for e in regs:
        if reg is None or vercmp(e["version"], reg) > 0:
            reg = e["version"]
    published = set()
    for x in names:            # 发布过的最高版本（--allow-older 回退过也记得）：版本号永不重复使用
        ex = entries.get(x) or {}
        published.update(v for v in ex.get("published") or [] if v)
        for v in (ex.get("version"), ex.get("max_version")):
            if v:
                published.add(v)
                if highest is None or vercmp(v, highest) > 0:
                    highest = v
    same = bool(regs) and len(regs) == len(names) and all(e.get("inputs") == h for e in regs)
    files_ok = all(e.get("file_ok") for e in regs)
    # 登记的包是 --no-check 构建的、这次要跑 check()：输入没变也重新构建一次跑 check()（结果不替换登记的包）
    unchecked = bool(reg_all.get("check", True)) and any(e.get("checked") is False for e in regs)
    decision = {"pkgbase": pkgbase, "pkgnames": names, "candidate": cand, "derived": derived,
                "registered": reg, "highest": highest, "inputs": h, "input_entries": n, "local_deps": local_deps}
    if same and reg is not None:
        highest = reg          # 输入没变：沿用登记的版本（skip / verify / repair）
    try:
        action, version, reason = decide_version(cand, derived, highest, same, files_ok,
                                                 rebuild=bool(reg_all.get("rebuild")),
                                                 allow_older=bool(reg_all.get("allow_older")),
                                                 unchecked=unchecked, current=reg, published=sorted(published))
    except VersionRefused as e:
        decision.update(action="refused", error=str(e))
        (out / "decision.json").write_text(json.dumps(decision, indent=2) + "\n", encoding="ascii")
        print("[psl-pkg] %s" % e, file=sys.stderr)
        return 3
    decision.update(action=action, version=version, reason=reason)
    if action != "skip":
        p = b / "recipe" / "PKGBUILD"
        text = p.read_text(encoding="utf-8", errors="surrogateescape")
        p.write_text(stamp_pkgbuild(text, version, "(%s; inputs %s)" % (reason, h[:19])),
                     encoding="utf-8", errors="surrogateescape")
    # 纯 ASCII 的 JSON：宿主是什么 locale（例如 Linux 上的 LANG=C + Python 3.9）都能读
    (out / "decision.json").write_text(json.dumps(decision, indent=2) + "\n", encoding="ascii")
    print("[psl-pkg] 输入 %s（%d 项）；PKGBUILD 给出 %s，psl-local 里 %s%s → %s %s（%s）"
          % (h[:23], n, cand, reg or "没有", ("（发布过的最高版本 %s）" % highest) if highest and highest != reg else "",
             action, version, reason), file=sys.stderr)
    print(action)
    return 0


# ================================================================ 仓库
def repo_dir() -> Path:
    return C.REPO_DIR / C.LOCAL_REPO


def repo_db() -> Optional[Path]:
    p = repo_dir() / DB_NAME
    return p if p.is_file() else None


def state_path() -> Path:
    return C.REPO_DIR / STATE_NAME


def split_pkgfile(filename: str) -> Optional[Tuple[str, str, str]]:
    """包文件名 → (名字, 版本, 架构)；不是包文件（含 .sig、隐藏的临时文件）返回 None。"""
    if filename.endswith(".sig") or filename.startswith("."):
        return None
    m = PKG_RE.match(filename)
    if not m:
        return None
    return m.group("name"), m.group("ver"), m.group("arch")


def _parse_desc(text: str) -> Dict[str, List[str]]:
    fields: Dict[str, List[str]] = {}
    key = None
    for line in text.splitlines():
        if len(line) > 2 and line.startswith("%") and line.endswith("%"):
            key = line[1:-1]
            fields[key] = []
        elif not line:
            key = None
        elif key is not None:
            fields[key].append(line)
    return fields


def read_repo(db: Optional[Path] = None, verify: bool = False) -> Dict[str, Dict[str, object]]:
    """psl-local 数据库的内容（不起容器，宿主上直接读 tar.gz）。没有数据库时返回空字典。

    verify=True：现算每个包文件的 sha256，file_status = ok / missing / mismatch。"""
    db = db or repo_db()
    if db is None:
        return {}
    out: Dict[str, Dict[str, object]] = {}
    try:
        with tarfile.open(str(db), "r:*") as tf:
            for m in tf:
                if not m.isfile() or not m.name.endswith("/desc"):
                    continue
                f = tf.extractfile(m)
                if f is None:
                    continue
                d = _parse_desc(f.read().decode("utf-8", "replace"))

                def one(k: str, default: str = "") -> str:
                    v = d.get(k) or [default]
                    return v[0]
                name = one("NAME")
                if not name:
                    continue
                fn = one("FILENAME")
                out[name] = {
                    "name": name,
                    "base": one("BASE", name),
                    "version": one("VERSION"),
                    "filename": fn,
                    "arch": one("ARCH"),
                    "csize": int(one("CSIZE", "0") or 0),
                    "isize": int(one("ISIZE", "0") or 0),
                    "desc": one("DESC"),
                    "builddate": int(one("BUILDDATE", "0") or 0),
                    "depends": list(d.get("DEPENDS") or []),
                    "sha256": one("SHA256SUM"),
                    "file_exists": bool(fn) and (db.parent / fn).is_file(),
                }
    except (OSError, tarfile.TarError, EOFError, ValueError) as e:
        C.die("读不了本地仓库数据库 %s：%s" % (db, e))
    if verify:
        for e in out.values():
            e["file_status"] = _file_status(db.parent, e)
    return out


def _file_status(d: Path, e: Dict[str, object]) -> str:
    p = d / str(e["filename"])
    if not e["filename"] or not p.is_file():
        return "missing"
    return "ok" if C.sha256_file(p) == e["sha256"] else "mismatch"


def verify_repo(entries: Optional[Dict[str, Dict[str, object]]] = None) -> Dict[str, str]:
    """包名 → ok / missing / mismatch（包文件与数据库里的 sha256 对比）。"""
    entries = read_repo() if entries is None else entries
    return {n: _file_status(repo_dir(), e) for n, e in entries.items()}


def _pkg_files(d: Optional[Path] = None) -> List[Path]:
    d = d or repo_dir()
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and split_pkgfile(p.name))


def cleanup_superseded(entries: Optional[Dict[str, Dict[str, object]]] = None) -> List[str]:
    """删掉“数据库里登记了同名包、但文件名不是登记的那个”的包文件（及其 .sig）。返回删掉的文件名。

    数据库里没有的包的文件不动（psl pkg list 会提示）。只在持有仓库锁、repo-add 换好数据库之后调用。"""
    entries = read_repo() if entries is None else entries
    keep = {str(e["filename"]) for e in entries.values()}
    removed = []
    for p in _pkg_files():
        sp = split_pkgfile(p.name)
        if sp and sp[0] in entries and p.name not in keep:
            for x in (p, p.with_name(p.name + ".sig")):
                if x.exists():
                    x.unlink()
            removed.append(p.name)
    return removed


def orphan_files(entries: Optional[Dict[str, Dict[str, object]]] = None) -> List[str]:
    """仓库目录里有、数据库里没登记的包文件。"""
    entries = read_repo() if entries is None else entries
    keep = {str(e["filename"]) for e in entries.values()}
    return [p.name for p in _pkg_files() if p.name not in keep]


def classify_published(built: Sequence[str], entries: Dict[str, Dict[str, object]]) -> Tuple[List[str], List[str]]:
    """repo-add 之后：哪些包文件进了数据库（added），哪些被拒绝（rejected：数据库里这个包登记的是别的文件）。"""
    added, rejected = [], []
    for fn in built:
        sp = split_pkgfile(fn)
        e = entries.get(sp[0]) if sp else None
        (added if e and e["filename"] == fn else rejected).append(fn)
    return added, rejected


def rejection_message(rejected: Sequence[str], entries: Dict[str, Dict[str, object]]) -> str:
    parts = []
    for fn in rejected:
        sp = split_pkgfile(fn)
        e = entries.get(sp[0]) if sp else None
        parts.append("%s（psl-local 里是 %s）" % (fn, e["version"] if e else "?"))
    return ("repo-add 没有把 %s加进 psl-local：仓库里已有更新的版本。确实要回退到这个版本：psl pkg build "
            "--allow-older；要让它成为新版本：提高 pkgver 或 epoch（pkgrel 只在 pkgver 相同时起作用）"
            % "、".join(parts))


def load_state() -> Dict[str, Dict[str, object]]:
    data = C.load_json(state_path(), {})
    pk = data.get("packages") if isinstance(data, dict) else None
    return pk if isinstance(pk, dict) else {}


def save_state(pk: Dict[str, Dict[str, object]]) -> None:
    C.save_json(state_path(), {"format": 1, "packages": pk})


def recorded_inputs(entries: Dict[str, Dict[str, object]], state: Dict[str, Dict[str, object]]) -> Dict[str, Optional[str]]:
    """包名 → 登记的输入哈希；只有状态文件里的文件名和 sha256 都与数据库一致时才算数。"""
    out: Dict[str, Optional[str]] = {}
    for n, e in entries.items():
        s = state.get(n) or {}
        ok = s.get("filename") == e["filename"] and s.get("sha256") == e["sha256"]
        out[n] = str(s.get("inputs")) if ok and s.get("inputs") else None
    return out


# ---------------------------------------------------------------- 状态文件的更新（纯函数：返回新字典，不改参数）
def _state_entry(state: Dict[str, Dict[str, object]], name: str) -> Dict[str, object]:
    s = state.get(name)
    return s if isinstance(s, dict) else {}


def version_history(old: Dict[str, object], *versions: Optional[str]) -> Tuple[Optional[str], List[str]]:
    """一个包发布过的版本：状态记录里的 max_version、published 再加上 versions（None 忽略）。
    返回 (最高版本, 全部版本按字符串排序)；什么都没有时 (None, [])。"""
    pub = old.get("published")
    vs = {str(v) for v in [old.get("max_version")] + (list(pub) if isinstance(pub, list) else []) + list(versions)
          if v}
    top: Optional[str] = None
    for v in sorted(vs):                     # 按字符串顺序扫：vercmp 相等的不同写法也总选同一个
        if top is None or vercmp(v, top) > 0:
            top = v
    return top, sorted(vs)


def record_published(state: Dict[str, Dict[str, object]], added: Sequence[str],
                     after: Dict[str, Dict[str, object]], before: Dict[str, Dict[str, object]],
                     decision: Dict[str, object], label: str, now: str, checked: bool) -> Dict[str, Dict[str, object]]:
    """repo-add 收下 added（包文件名）之后的状态。after / before：发布后 / 构建开始时（持有仓库锁）读的数据库。

    max_version / published 记住这个包发布过的所有版本：状态里原来记的、发布前 psl-local 里的版本和这次的版本。
    发布前的版本一定要记：状态记录缺失（状态文件被删或读不了、上次发布后来不及写状态）或是还没有这两项的旧格式时，
    它只在数据库里，而数据库里它刚被这次的版本顶替 —— 不记下来，以后就可能把这个版本号再发布一次（内容不同），
    装过它的目标永远看不到变化。"""
    new = dict(state)
    for fn in added:
        sp = split_pkgfile(fn)
        e = after.get(sp[0]) if sp else None
        if e is None:
            continue
        name = str(e["name"])
        top, pub = version_history(_state_entry(state, name), (before.get(name) or {}).get("version"),
                                   str(e["version"]))
        new[name] = {"filename": fn, "sha256": e["sha256"], "inputs": decision.get("inputs"),
                     "pkgbase": decision.get("pkgbase"), "dir": label, "built": now,
                     "max_version": top, "published": pub, "checked": bool(checked)}
    return new


def record_verified(state: Dict[str, Dict[str, object]], names: Sequence[str],
                    kept: Sequence[str]) -> Dict[str, Dict[str, object]]:
    """验证构建（输入没变，重新构建并跑过 check()，结果丢掉）之后：文件名与登记的包（kept）一致的记录标记为跑过 check()。"""
    new = dict(state)
    for n in names:
        s = state.get(n)
        if isinstance(s, dict) and s.get("filename") in kept:
            new[n] = dict(s, checked=True)
    return new


def record_removing(state: Dict[str, Dict[str, object]], entries: Dict[str, Dict[str, object]],
                    names: Sequence[str]) -> Dict[str, Dict[str, object]]:
    """psl pkg remove 动手之前：把要删的包现在的版本记进发布历史，其余字段不动（repo-remove 失败时状态照样一致）。"""
    new = dict(state)
    for n in names:
        old = _state_entry(state, n)
        top, pub = version_history(old, (entries.get(n) or {}).get("version"))
        new[n] = dict(old, max_version=top, published=pub)
    return new


def record_removed(state: Dict[str, Dict[str, object]], entries: Dict[str, Dict[str, object]],
                   names: Sequence[str], now: str) -> Dict[str, Dict[str, object]]:
    """psl pkg remove 成功之后：这些包的记录只留发布历史（含刚删掉的版本；以后重新构建时避开这些版本号）、
    来源（pkgbase、dir）和删除时间。_registered_payload 把这样的记录当作“数据库里已经没有、但发布过的包”。"""
    new = dict(state)
    for n in names:
        old = _state_entry(state, n)
        top, pub = version_history(old, (entries.get(n) or {}).get("version"))
        rec: Dict[str, object] = {"max_version": top, "published": pub, "removed": now}
        rec.update({k: old[k] for k in ("pkgbase", "dir") if old.get(k)})
        new[n] = rec
    return new


class _RepoLock:
    """out/repo/psl-local.lock 上的 flock：同一时间只有一个 psl pkg build / remove 写 psl-local（和状态文件）。"""

    def __init__(self) -> None:
        self.path = C.REPO_DIR / LOCK_NAME
        self.fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(str(self.path), "a+")
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            C.info("另一个 psl pkg build / remove 正在写 psl-local，等它结束…")
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc) -> None:
        if self.fh is not None:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            self.fh.close()
            self.fh = None


# ================================================================ 构建
def resolve_pkgbuild_dir(d: str) -> Path:
    """PKGBUILD 目录：相对当前目录；找不到时再相对 devtools（psl pkg build pkgs/psl-devkit 在哪都能用）。"""
    p = Path(d).expanduser()
    if not p.exists() and not p.is_absolute() and (C.DEVTOOLS / p).exists():
        p = C.DEVTOOLS / p
    p = p.resolve()
    if not p.is_dir():
        C.die("PKGBUILD 目录不存在：%s" % d)
    if not (p / "PKGBUILD").is_file():
        C.die("%s 里没有 PKGBUILD" % p)
    if ":" in str(p):
        C.die("路径里有冒号，docker -v 挂不了：%s" % p)
    return p


def is_local_recipe(pkgdir: Path) -> bool:
    """devtools/local/ 下的 PKGBUILD（只有它们能拿到 WORK 里的逆向源码）。"""
    try:
        Path(pkgdir).resolve().relative_to((C.DEVTOOLS / "local").resolve())
        return True
    except ValueError:
        return False


def work_mounts(pkgdir: Path) -> List[Tuple[Path, str, str]]:
    """构建容器里 /psl/work 下的只读挂载：local/ 的 PKGBUILD 才有，而且只有 WORK_SOURCES。"""
    if not is_local_recipe(pkgdir):
        return []
    return [(C.WORK / s, "%s/%s" % (IN_WORK, s), "ro") for s in WORK_SOURCES if (C.WORK / s).is_dir()]


def _size(n: object) -> str:
    v = float(n or 0)
    for unit in ("B", "KiB", "MiB"):
        if v < 1024:
            return ("%d %s" % (v, unit)) if unit == "B" else ("%.1f %s" % (v, unit))
        v /= 1024
    return "%.2f GiB" % v


def _dur(s: float) -> str:
    s = int(s)
    return ("%d 分 %02d 秒" % (s // 60, s % 60)) if s >= 60 else ("%d 秒" % s)


def _kill_container(name: str) -> None:
    """强制停掉容器并等它消失（--rm 会删掉它）。在持有仓库锁时调用：之后不会再有人写 psl-local。"""
    try:
        if C.container_state(name) is None:
            return
        C.docker("kill", name, check=False, capture=True)
        end = time.time() + 30
        while time.time() < end and C.container_state(name) is not None:
            time.sleep(0.5)
        if C.container_state(name) is not None:
            C.docker("rm", "-f", name, check=False, capture=True)
        C.warn("已停止容器 %s" % name)
    except BaseException as e:  # 第二次 Ctrl-C 等：尽力而为
        C.warn("停止容器 %s 时出错：%s" % (name, e))


def _run_container(cmd, *, name: str, mounts, env: Dict[str, str], user: str, network: bool,
                   capture: bool = False):
    from psl import sdk
    if sdk.active_backend() == "builder":
        # M5.8：Builder VM 里 SDK 根上的一次性 chroot（同样的挂载、用户、网络设置）
        from psl import builder as BV
        return BV.sdk_run(cmd, mounts=mounts, env=env, user=user, network=network, name=name, capture=capture)
    try:
        return sdk.run_in_sdk(cmd, mounts=mounts, env=env, user=user, network=network, name=name,
                              keys=False, check=False, capture=capture)
    except C.PslError:
        raise                       # 容器还没起来（没有镜像、挂载路径不对…）
    except BaseException:
        _kill_container(name)
        raise


_seq = itertools.count(1)


def _cname(kind: str) -> str:
    """一次性容器的名字：同一个进程里先后的容器也不重名（--rm 删除是异步的）。"""
    return "psl-pkg-%s-%d-%d" % (re.sub(r"[^A-Za-z0-9_.-]", "-", kind), os.getpid(), next(_seq))


def _registered_payload(entries: Dict[str, Dict[str, object]], state: Dict[str, Dict[str, object]],
                        rebuild: bool, allow_older: bool, check: bool = True) -> Dict[str, object]:
    rec = recorded_inputs(entries, state)
    out: Dict[str, Dict[str, object]] = {}
    for n, e in entries.items():
        st = state.get(n) or {}
        out[n] = {"version": e["version"], "filename": e["filename"], "inputs": rec.get(n),
                  "file_ok": e.get("file_status", "ok") == "ok",
                  "max_version": st.get("max_version"), "published": list(st.get("published") or []),
                  # 状态文件里没有这一项（旧记录）时当作跑过 check()
                  "checked": st.get("checked", True) if rec.get(n) else True}
    for n, st in state.items():                  # 数据库里已经没有、但发布过的包：只记得发布过的版本
        if n not in out and (st.get("max_version") or st.get("published")):
            out[n] = {"version": None, "filename": None, "inputs": None, "file_ok": False,
                      "max_version": st.get("max_version"), "published": list(st.get("published") or [])}
    return {"rebuild": rebuild, "allow_older": allow_older, "check": check, "entries": out}


def _publish(res_dir: Path, built: Sequence[str], label: str, allow_older: bool) -> None:
    rd = repo_dir()
    for p in rd.glob(".*.part-psl"):                 # 上一次被打断的发布留下的
        p.unlink()
    pname = _cname("publish")
    cp = _run_container(["bash", "-c", PUBLISH_SH, "psl-publish"] + list(built), name=pname,
                        mounts=[(res_dir, IN_RESULT, "ro"), (rd, IN_REPO, "rw")],
                        env={"PSL_PKG_ALLOW_OLDER": "1" if allow_older else "0", "TINI_KILL_PROCESS_GROUP": "1"},
                        user="root", network=False)
    if cp.returncode != 0:
        C.die("把 %s 的包加入 psl-local 失败（repo-add 退出码 %d）" % (label, cp.returncode), cp.returncode)


def build_one(pkgdir: Path, check: bool = True, rebuild: bool = False, allow_older: bool = False) -> Dict[str, object]:
    """在一次性 SDK 容器里构建一个 PKGBUILD 目录并加入 psl-local（调用者持有 _RepoLock）。"""
    rd = repo_dir()
    rd.mkdir(parents=True, exist_ok=True)
    entries = read_repo(verify=True)
    state = load_state()
    tmp_root = C.OUT / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    res_dir = Path(tempfile.mkdtemp(prefix="pkg-", dir=str(tmp_root)))
    os.chmod(str(res_dir), 0o777)          # 容器里的 psl（uid 1000）要往这里写：宿主用户不是 1000 时也行
    label = C.rel(pkgdir)
    cname = _cname(pkgdir.name)
    t0 = time.time()
    result: Dict[str, object] = {"dir": str(pkgdir), "packages": [], "added": [], "kept": [], "rejected": [],
                                 "removed": []}
    try:
        (res_dir / "registered.json").write_text(json.dumps(
            _registered_payload(entries, state, rebuild, allow_older, check), indent=1), encoding="ascii")
        env = {"PSL_PKG_NOCHECK": "0" if check else "1", "PSL_PKG_LABEL": label, "TINI_KILL_PROCESS_GROUP": "1"}
        mounts = [(pkgdir, IN_PKGBUILD, "ro"), (rd, IN_REPO, "ro"), (res_dir, IN_RESULT, "rw"),
                  (C.DEVTOOLS / "psl", IN_LIB + "/psl", "ro")]
        wm = work_mounts(pkgdir)
        if is_local_recipe(pkgdir):
            if not wm:
                C.die("local 包要从 WORK 复制源码，但 %s 下没有 %s" % (C.WORK, " / ".join(WORK_SOURCES)))
            mounts += wm
            env["PSL_WORK"] = IN_WORK
        C.info("构建 %s（一次性 SDK 容器 %s%s%s）" % (label, cname, "" if check else "，跳过 check()",
                                                 "，WORK 只挂 " + " ".join(s for _, s, _ in wm) if wm else ""))
        cp = _run_container(BUILD_SH, name=cname, mounts=mounts, env=env, user="psl", network=True)
        try:
            decision = json.loads((res_dir / "decision.json").read_text(encoding="ascii"))
        except (OSError, ValueError):
            decision = {}
        if cp.returncode != 0:
            if decision.get("action") == "refused":
                C.die("%s：%s" % (label, decision.get("error")), 1)
            C.die("构建 %s 失败（退出码 %d，用时 %s）：见上面的 makepkg 输出"
                  % (label, cp.returncode, _dur(time.time() - t0)), cp.returncode)
        action = str(decision.get("action") or "")
        if action not in ("build", "skip", "verify"):
            C.die("构建 %s：容器没有给出版本决定（%s）" % (label, res_dir / "decision.json"))
        names = [str(n) for n in decision.get("pkgnames") or []]
        result.update(action=action, version=decision.get("version"), reason=decision.get("reason"),
                      inputs=decision.get("inputs"))
        if action == "skip":
            kept = [str(entries[n]["filename"]) for n in names if n in entries]
            result.update(packages=kept, kept=kept)
            C.info("%s：输入没变（%s），沿用 psl-local 里的 %s（--rebuild 可以强制重新构建）"
                   % (label, str(decision.get("inputs"))[:23], "、".join(kept)))
        else:
            res = res_dir / "built.txt"
            built = [l.strip() for l in res.read_text(encoding="utf-8").splitlines() if l.strip()] if res.exists() else []
            if not built:
                C.die("构建 %s 没有报告生成的包" % label)
            if action == "verify":
                kept = [str(entries[n]["filename"]) for n in names if n in entries]
                result.update(packages=kept, kept=kept)
                if check:                         # 登记的包（输入相同）现在算跑过 check() 了
                    save_state(record_verified(load_state(), names, kept))
                why = "登记的包构建时跳过了 check()，" if decision.get("reason") == "unchecked" else "按 --rebuild "
                C.info("%s：输入没变，%s重新构建%s；保留 psl-local 里原来的 %s"
                       % (label, why, "并通过了 check()" if check else "（跳过 check()）", "、".join(kept)))
            else:
                _publish(res_dir, built, label, allow_older)
                after = read_repo()
                added, rejected = classify_published(built, after)
                if rejected:
                    for fn in rejected:
                        p = rd / fn
                        if p.exists() and fn not in {str(e["filename"]) for e in after.values()}:
                            p.unlink()
                    C.die(rejection_message(rejected, after), 1)
                removed = cleanup_superseded(after)
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                # entries = 构建开始时读的数据库（一直持有仓库锁）：发布前 psl-local 里的版本也记进发布历史
                save_state(record_published(load_state(), added, after, entries, decision, label, now, check))
                for fn in added:
                    e = after[split_pkgfile(fn)[0]]           # type: ignore[index]
                    C.info("已加入 psl-local：%s %s（%s，安装后 %s；%s）"
                           % (e["name"], e["version"], _size(e["csize"]), _size(e["isize"]),
                              publish_reason(decision)))
                for fn in removed:
                    C.info("删除被顶替的包文件 %s" % fn)
                result.update(packages=added, added=added, removed=removed)
    finally:
        shutil.rmtree(str(res_dir), ignore_errors=True)
    result["seconds"] = round(time.time() - t0, 1)
    C.info("%s 完成，用时 %s" % (label, _dur(time.time() - t0)))
    return result


_REASONS = {
    "new": "新包",
    "newer": "输入变了，PKGBUILD 的版本更新",
    "bumped": "输入变了但 PKGBUILD 的版本不比登记的新：pkgrel 加 1",
    "repair": "输入没变，登记的文件缺失或损坏：按原版本重建",
    "older-allowed": "--allow-older：换成更旧的版本（避开发布过的版本号）",
}


def publish_reason(decision: Dict[str, object]) -> str:
    """“已加入 psl-local”那一行括号里的原因。psl-local 里没有这个包、但发布过（psl pkg remove 删掉过，或仓库目录
    被删而状态文件还在）时，比较的是发布历史，不是“登记的”版本，输入也不一定变了。"""
    reason = str(decision.get("reason"))
    if reason in ("newer", "bumped") and decision.get("registered") is None and decision.get("highest"):
        return "psl-local 里没有这个包，发布过的最高版本是 %s：%s" % (
            decision["highest"], "PKGBUILD 的版本更新" if reason == "newer" else "pkgrel 加 1（版本号不重复使用）")
    return _REASONS.get(reason, reason)


class _Terminated(SystemExit):
    pass


@contextlib.contextmanager
def _sigterm_as_exit():
    """这段时间里 SIGTERM（例如 timeout 命令）当作中断：先停掉容器、再释放锁，进程以 143 退出。只在主线程里生效。"""
    old_term = None
    if threading.current_thread() is threading.main_thread():
        def on_term(signum, frame):
            raise _Terminated(128 + signum)
        old_term = signal.signal(signal.SIGTERM, on_term)
    try:
        yield
    finally:
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)


def build(dirs: Sequence, check: bool = True, rebuild: bool = False, allow_older: bool = False) -> List[Dict[str, object]]:
    """按给出的顺序构建 PKGBUILD 目录（依赖本地包的要排在被依赖的后面）。任何一个失败就抛 PslError。

    SIGTERM 在构建期间当作中断处理（先停掉容器、再释放锁），进程以 143 退出。"""
    paths = [resolve_pkgbuild_dir(str(d)) for d in dirs]
    if not paths:
        C.die("没有要构建的 PKGBUILD 目录")
    results = []
    t0 = time.time()
    with _sigterm_as_exit(), _RepoLock():
        for i, p in enumerate(paths, 1):
            if len(paths) > 1:
                C.info("—— [%d/%d] %s ——" % (i, len(paths), C.rel(p)))
            results.append(build_one(p, check=check, rebuild=rebuild, allow_older=allow_older))
    if len(paths) > 1:
        acts = {}
        for r in results:
            acts[r.get("action")] = acts.get(r.get("action"), 0) + 1
        C.info("%d 个 PKGBUILD 完成（构建 %d、没变跳过 %d、只验证 %d），用时 %s"
               % (len(paths), acts.get("build", 0), acts.get("skip", 0), acts.get("verify", 0),
                  _dur(time.time() - t0)))
    return results


# ================================================================ 删除
def dependents(entries: Dict[str, Dict[str, object]], names: Sequence[str]) -> Dict[str, List[str]]:
    """psl-local 里留下的包中，depends 直接写了 names 里某个包的：{被依赖的包: [依赖它的包]}。"""
    gone = set(names)
    out: Dict[str, List[str]] = {}
    for n in sorted(entries):
        if n in gone:
            continue
        for dep in entries[n].get("depends") or []:          # type: ignore[union-attr]
            d = re.split(r"[<>=]", str(dep), maxsplit=1)[0].strip()
            if d in gone and n not in out.get(d, []):
                out.setdefault(d, []).append(n)
    return out


def not_in_repo_message(unknown: Sequence[str], entries: Dict[str, Dict[str, object]],
                        state: Dict[str, Dict[str, object]]) -> str:
    parts = []
    for n in unknown:
        when = _state_entry(state, n).get("removed")
        parts.append("%s（%s 已经删除过）" % (n, when) if when else n)
    have = "现有的包：%s" % "、".join(sorted(entries)) if entries else "psl-local 是空的"
    return "psl-local 里没有 %s，什么都没有删（%s）" % ("、".join(parts), have)


def _delete_pkg_files(d: Path, names: Sequence[str], entries: Dict[str, Dict[str, object]]) -> Dict[str, List[str]]:
    """删掉 names 的包文件：数据库登记的那个、被顶替留下的旧版本，以及它们的 .sig。返回 {包名: [删掉的包文件名]}。"""
    gone = set(names)
    targets: Dict[str, str] = {}
    for p in _pkg_files(d):
        sp = split_pkgfile(p.name)
        if sp and sp[0] in gone:
            targets[p.name] = sp[0]
    for n in names:                                  # 登记的文件名不合包文件名的格式时也删（只认仓库目录里的文件）
        fn = str((entries.get(n) or {}).get("filename") or "")
        if fn and "/" not in fn and not fn.startswith(".") and (d / fn).is_file():
            targets.setdefault(fn, n)
    out: Dict[str, List[str]] = {n: [] for n in names}
    for fn, n in sorted(targets.items()):
        for x in (d / fn, d / (fn + ".sig")):
            if x.is_file() or x.is_symlink():
                x.unlink()
        out[n].append(fn)
    return out


def remove(names: Sequence[str]) -> List[Dict[str, object]]:
    """从 psl-local 删除包（见模块文档 psl pkg remove）。返回 [{name, version, files}]。

    有名字不在 psl-local 里：不起容器、什么都不改，PslError（退出码 1）。SIGTERM 的处理同 build()。"""
    want: List[str] = []
    for n in names:
        n = str(n).strip()
        if n and n not in want:
            want.append(n)
    if not want:
        C.die("给出要从 psl-local 删除的包名（psl pkg list 的第一列）", 2)
    rd = repo_dir()
    with _sigterm_as_exit(), _RepoLock():
        entries = read_repo()
        unknown = [n for n in want if n not in entries]
        if unknown:
            C.die(not_in_repo_message(unknown, entries, load_state()), 1)
        for dep, users in sorted(dependents(entries, want).items()):
            C.warn("psl-local 里的 %s 依赖 %s：删掉 %s 之后目标上装不了它们（一起删掉，或重新构建去掉这个依赖）"
                   % ("、".join(users), dep, dep))
        save_state(record_removing(load_state(), entries, want))
        cp = _run_container(["bash", "-c", REMOVE_SH, "psl-remove"] + want, name=_cname("remove"),
                            mounts=[(rd, IN_REPO, "rw")], env={"TINI_KILL_PROCESS_GROUP": "1"},
                            user="root", network=False, capture=True)
        if cp.returncode != 0:
            out = "\n".join(s.strip() for s in (cp.stdout, cp.stderr) if s and s.strip())
            C.die("从 psl-local 删除 %s 失败（repo-remove 退出码 %d；包文件都还在，psl pkg list 可以核对）%s"
                  % ("、".join(want), cp.returncode, ("：\n" + out[-3000:]) if out else ""), cp.returncode)
        after = read_repo()
        still = [n for n in want if n in after]
        if still:
            C.die("repo-remove 之后 psl-local 的数据库里仍有 %s" % "、".join(still))
        files = _delete_pkg_files(rd, want, entries)
        save_state(record_removed(load_state(), entries, want, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    results = []
    for n in want:
        fs = files.get(n) or []
        results.append({"name": n, "version": entries[n]["version"], "files": fs})
        C.info("已从 psl-local 删除 %s %s（%s）" % (n, entries[n]["version"],
                                              "删掉 " + "、".join(fs) if fs else "包文件本来就不在"))
    return results


# ================================================================ 命令
def standard_dirs() -> List[str]:
    """--all 的目录：没有 local/ 的检出（公开仓库）只构建原创包。"""
    have_local = (C.DEVTOOLS / "local").is_dir()
    out = []
    for d in standard_rel_dirs():
        if d.startswith("local/") and not have_local:
            continue
        out.append(str(C.DEVTOOLS / d))
    if not have_local:
        C.info("没有 local/ 目录：--all 只构建原创包（%s）" % " ".join(d for d in STANDARD_DIRS if not d.startswith("local/")))
    return out


def cmd_build(args) -> int:
    from psl import sdk
    with sdk.use_backend(getattr(args, "backend", None)):
        return _cmd_build(args)


def _cmd_build(args) -> int:
    dirs: List[str] = list(args.dirs or [])
    if args.all:
        dirs = standard_dirs() + dirs
    if not dirs:
        C.die("给出 PKGBUILD 目录（可以多个，按依赖顺序），或者用 --all 构建标准包")
    results = build(dirs, check=not args.no_check, rebuild=args.rebuild, allow_older=args.allow_older)
    for r in results:
        for fn in r["packages"]:                        # type: ignore[union-attr]
            print(str(repo_dir() / fn))
    return 0


def cmd_remove(args) -> int:
    from psl import sdk
    with sdk.use_backend(getattr(args, "backend", None)):
        return _cmd_remove(args)


def _cmd_remove(args) -> int:
    remove(args.names)
    return 0


def _fmt_time(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


STATUS_LABEL = {"ok": "ok", "missing": "MISSING", "mismatch": "MISMATCH"}


def cmd_list(args) -> int:
    entries = read_repo(verify=True)
    orphans = orphan_files(entries)
    rec = recorded_inputs(entries, load_state())
    bad = sorted(n for n, e in entries.items() if e["file_status"] != "ok")
    if args.json:
        pk = []
        for k in sorted(entries):
            e = dict(entries[k])
            e["inputs"] = rec.get(k)
            pk.append(e)
        print(json.dumps({"repo": str(repo_dir()), "db": str(repo_db() or ""), "packages": pk, "orphans": orphans,
                          "problems": bad}, ensure_ascii=False, indent=2))
        return 1 if bad else 0
    if not entries:
        print("（psl-local 还是空的：psl pkg build <PKGBUILD 目录>，或 psl pkg build --all）")
    else:
        rows = [("名字", "版本", "架构", "下载大小", "安装大小", "构建时间", "文件")]
        total_c = total_i = 0
        for name in sorted(entries):
            e = entries[name]
            total_c += int(e["csize"])                  # type: ignore[arg-type]
            total_i += int(e["isize"])                  # type: ignore[arg-type]
            rows.append((name, str(e["version"]), str(e["arch"]), _size(e["csize"]), _size(e["isize"]),
                         _fmt_time(int(e["builddate"])), STATUS_LABEL.get(str(e["file_status"]), "?")))  # type: ignore[arg-type]
        widths = [max(C.display_width(r[i]) for r in rows) for i in range(len(rows[0]))]
        for r in rows:
            print("  ".join(C.pad(c, w) for c, w in zip(r, widths)).rstrip())
        print("共 %d 个包，下载 %s，安装后 %s（%s；sha256 已逐个核对）"
              % (len(entries), _size(total_c), _size(total_i), C.rel(repo_dir())))
    for n in bad:
        e = entries[n]
        if e["file_status"] == "missing":
            C.warn("MISSING %s：数据库登记的 %s 不在仓库目录里（重新 psl pkg build 它的 PKGBUILD）" % (n, e["filename"]))
        else:
            C.warn("MISMATCH %s：%s 的 sha256 与数据库不符（文件被改过或损坏；重新 psl pkg build 它的 PKGBUILD）"
                   % (n, e["filename"]))
    if orphans:
        C.warn("仓库目录里有没登记的包文件（构建中途失败留下的？）：%s" % ", ".join(orphans))
    return 1 if bad else 0


def register(sub) -> None:
    p = sub.add_parser("pkg", help="目标上的 pacman 包：在 SDK 里 makepkg、本地仓库 psl-local、装到目标")
    sp = p.add_subparsers(dest="pkg_cmd", metavar="<子命令>")
    q = sp.add_parser("build", help="在 SDK 里构建 PKGBUILD（可以多个，按给出的顺序），结果加入 psl-local")
    q.add_argument("dirs", nargs="*", metavar="PKGBUILD目录",
                   help="含 PKGBUILD 的目录；依赖本地包的排在后面（相对路径找不到时按 devtools 目录解析）")
    q.add_argument("--all", action="store_true",
                   help="按依赖顺序构建标准包：" + " ".join(STANDARD_DIRS))
    q.add_argument("--no-check", action="store_true", help="跳过 check()（makepkg --nocheck）")
    q.add_argument("--rebuild", action="store_true",
                   help="输入没变也重新构建并跑 check()（仍保留 psl-local 里原来的包）")
    q.add_argument("--allow-older", action="store_true",
                   help="PKGBUILD 的版本比 psl-local 里的旧时，仍然构建并替换（默认报错）")
    q.add_argument("--backend", choices=("builder", "docker"), default=None,
                   help="构建环境：builder = Builder VM 里 SDK 根上的一次性 chroot（默认，M5.8）；docker = SDK 容器。"
                        "默认取环境变量 PSL_BUILD_BACKEND")
    q.set_defaults(func=cmd_build)
    q = sp.add_parser("list", help="列出 psl-local 里的包，并核对包文件的 sha256（MISSING/MISMATCH 时退出码 1）")
    q.add_argument("--json", action="store_true", help="JSON 输出")
    q.set_defaults(func=cmd_list)
    q = sp.add_parser("remove", help="从 psl-local 删除包并删掉包文件（发布过的版本号仍然记着，以后重新构建不会"
                                     "重复使用；不卸载目标上已装的包）")
    q.add_argument("names", nargs="+", metavar="包名",
                   help="psl-local 里的包名（psl pkg list 的第一列）；有一个不在 psl-local 里就什么都不删，退出码 1")
    q.add_argument("--backend", choices=("builder", "docker"), default=None,
                   help="同 psl pkg build --backend")
    q.set_defaults(func=cmd_remove)
    q = sp.add_parser("install", help="在目标上安装包（锁定快照里的官方包，或 psl-local 里的本地包）")
    try:
        from psl import devkit
        devkit.add_pkg_install_args(q)
        q.set_defaults(func=devkit.cmd_pkg_install)
    except Exception as e:  # devkit 坏了不影响 build/list
        msg = "%s: %s" % (type(e).__name__, e)
        q.add_argument("rest", nargs=argparse.REMAINDER)
        q.set_defaults(func=lambda a, _m=msg: C.die("psl pkg install 不可用（psl.devkit 加载失败：%s）" % _m))
    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])
