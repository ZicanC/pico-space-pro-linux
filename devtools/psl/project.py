"""项目脚手架与构建（DESIGN.md §6）：psl new / psl build，以及给 deploy 等模块用的 load_project() / build_project()。

模板：templates/<名字>/（原创）和 local/templates/<名字>/（只在本地，依赖逆向代码）。每个模板目录里有
psl-template.json（{"description": …, "local": true|false}，不复制）和项目文件；文件内容和文件名里的
@PSL_NAME@ 换成项目名、@PSL_NAME_C@ 换成 C 标识符形式（连字符变下划线）、@PSL_TEMPLATE@ 换成模板名。
psl new 先生成到目标旁边的临时目录，清单检查通过后才改名成 <父目录>/<名字>；失败时不留下半成品。

psl.json（项目清单，JSON；load_project 补齐默认值并规范化）：
  name         必填：小写字母开头，只含小写字母、数字、单个连字符，最长 64（同时是 pacman 包名、CMake 目标、
               可执行文件名）。psl new 另外拒绝 CMake/构建系统保留的目标名（all、clean、install、test…）
  version      默认 "0.0.0"
  build        "cmake"（默认）| "meson" | "make" | "none"
  run          相对安装目录的可执行文件，默认 "bin/<name>"；不能是绝对路径、不能有 .. 段、不能以 / 结尾。
               构建后必须是普通文件（不可执行时警告）
  args         默认参数（psl run 时放在命令行参数之前），默认 []
  sdk_deps     构建前装进 SDK 容器的包：psl-local 里有的（同名取版本最新的文件）用 sudo pacman -U，
               其余按锁定快照 sudo pacman -S；默认 []。-U 只从官方仓库补依赖，所以本地包之间的依赖要一起列出来。
               devtools 自己的包（pkgs/、local/pkgs/ 里有配方）还没构建时直接报错并提示 psl pkg build <配方目录>
  target_deps  目标上需要的包（psl deploy 负责），默认 []
  deploy_dir   目标上的部署目录，默认 "~/apps/<name>"。psl deploy 会先删掉它再整体替换，所以只接受
               ~/<相对路径> 或至少两段的绝对路径，拒绝家目录本身、~/apps、家目录下的点目录、系统目录等
               （规则见 check_deploy_dir）；返回规范化后的写法
  env          运行时环境变量 {名字: 字符串}，默认 {}
  service      可选：systemd 单元名（psl deploy --pkg 装包后 daemon-reload + enable + restart，并确认它在运行），默认 None
  其它键原样保留（例如 package、description）。

构建（psl build；SDK 的一次性容器，项目目录挂到 /work，以 psl 用户运行）：
  build-psl/debug            默认 Debug（-g -O0，psl gdb 用）
  build-psl/relwithdebinfo   --release（RelWithDebInfo：-O2 -g）
  build-psl/install          安装目录，前缀布局 bin/ lib/ share/；psl deploy 推的就是它。只在构建和安装都成功、
                             且 run 是普通文件之后才整体替换：新结果先装进 build-psl/install.new（cmake/meson 经
                             DESTDIR=build-psl/install.stage 暂存，再把前缀那一层移过去），宿主检查 run 后改名换上。
                             构建失败时上一次的安装目录（和 last-build.json）原样保留
  build-psl/last-build.json  最近一次成功构建的类型（load_project 据此给出 build_dir/build_type）
  容器脚本第一行 exec 1>&2：编译输出全在 stderr，psl build 的 stdout 只有安装目录这一行。
  cmake：CMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake，-G Ninja，CMAKE_INSTALL_PREFIX=/work/build-psl/install
         （安装目录本身就是前缀；前缀为 / 时 GNUInstallDirs 会强制改成 usr/bin、usr/lib），CMAKE_INSTALL_LIBDIR=lib，
         CMAKE_INSTALL_RPATH=$ORIGIN/../lib（项目自带的库部署后也能找到）。部署目录可以随便放，所以程序应按
         可执行文件的位置找资源（$ORIGIN/../share/…），不要依赖编进去的前缀路径
  meson：--native-file /opt/psl-sdk/meson-native.ini，--prefix=/work/build-psl/install，--libdir=lib；
         RPATH 由项目自己给可执行文件设 install_rpath（meson 没有全局开关）
  make ：在源码树里构建（CFLAGS/CXXFLAGS 经环境给），make install PREFIX=/ prefix=/ DESTDIR=build-psl/install.new；
         RPATH 由项目自己设
  none ：不编译、不起容器：把项目文件（除 build-psl/、.git）复制成新的安装目录

给其它模块的 API（签名保持不变）：
  load_project(path=None) -> dict
      path：项目目录或其中的 psl.json；None 时从当前目录向上找 psl.json。
      返回 psl.json 的内容（默认值已补齐、run/deploy_dir 已规范化）+ "root"、"manifest"、"build_dir"、
      "install_dir"、"run_path"（宿主上的绝对路径，str）+ "build_type"（"Debug"/"RelWithDebInfo"：最近一次
      构建的，没有构建过就是 Debug）。
  build_project(path=None, release=False, clean=False) -> dict
      在 SDK 里构建并安装到 build-psl/install，检查 run_path 是普通文件，返回构建后的 load_project() 结果。
      失败时 PslError（退出码 = 容器里的退出码），build-psl/install 不变。
  check_deploy_dir(value, src="psl.json", name=None) -> str
      deploy_dir 的检查和规范化（deploy 模块也可以直接用它做第二道防线）。
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from psl import common as C

MANIFEST = "psl.json"
TEMPLATE_META = "psl-template.json"
BUILD_ROOT = "build-psl"
INSTALL_SUBDIR = "install"
INSTALL_NEW = INSTALL_SUBDIR + ".new"        # 这次构建的安装结果，检查过 run 之后才替换 install
INSTALL_STAGE = INSTALL_SUBDIR + ".stage"    # cmake/meson 安装时的 DESTDIR 暂存
INSTALL_OLD = INSTALL_SUBDIR + ".old"        # 替换时短暂存在
STATE_FILE = "last-build.json"
TEMPLATE_DIRS: Tuple[Tuple[Path, bool], ...] = (
    (C.DEVTOOLS / "templates", False),
    (C.DEVTOOLS / "local" / "templates", True),
)
# devtools 自己的打包配方：sdk_deps 里的包在 psl-local 里找不到、但这里有配方时，提示先 psl pkg build
RECIPE_DIRS: Tuple[Path, ...] = (C.DEVTOOLS / "pkgs", C.DEVTOOLS / "local" / "pkgs")

# 下面的正则一律用 fullmatch（re.match + "$" 会放过结尾的换行）
NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
NAME_MAX = 64
# 项目名同时是 CMake 目标名：CMake（CMP0037）和各生成器（Ninja/Makefile）保留的目标名，再加上 meson 和常见
# 构建脚本的保留目标；带下划线/大写的保留名（edit_cache、ALL_BUILD…）本来就过不了 NAME_RE
RESERVED_NAMES = frozenset((
    "all", "clean", "depend", "help", "install", "preinstall", "package", "test",
    "uninstall", "dist", "distcheck", "check", "benchmark", "coverage", "reconfigure", "scan-build",
))
PKG_NAME_RE = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]*")
ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SERVICE_RE = re.compile(r"[A-Za-z0-9:_.\\@-]+")
PKG_FILE_RE = re.compile(r"(?P<name>.+)-(?P<ver>[^-]+)-(?P<rel>[^-]+)-(?P<arch>[^-]+)\.pkg\.tar(?:\.[a-z0-9]+)?")
BUILD_SYSTEMS = ("cmake", "meson", "make", "none")
# release → (CMake 构建类型, 构建子目录, meson buildtype, make 的 CFLAGS)
BUILD_TYPES = {
    False: ("Debug", "debug", "debug", "-g -O0"),
    True: ("RelWithDebInfo", "relwithdebinfo", "debugoptimized", "-O2 -g"),
}
KNOWN_KEYS = {"name", "version", "description", "build", "run", "args", "sdk_deps", "target_deps",
              "deploy_dir", "env", "service", "package"}
SKIP_NAMES = {BUILD_ROOT, ".git", ".DS_Store", "__pycache__"}
WORK_IN = "/work"                          # 项目目录在 SDK 容器里的位置（sdk.run_in_sdk 的 work_mount）
REPO_IN = "/psl/repo/" + C.LOCAL_REPO      # psl-local 在 SDK 容器里的位置（只读）
SDK_TOOLCHAIN = "/opt/psl-sdk/toolchain.cmake"
SDK_MESON_NATIVE = "/opt/psl-sdk/meson-native.ini"

# deploy_dir：psl deploy 在目标上执行 rm -rf "$d" 再把新树改名过去，这些位置一律不接受
DEPLOY_SYSTEM_TOPS = frozenset(("bin", "boot", "dev", "efi", "etc", "lib", "lib32", "lib64", "libx32",
                                "lost+found", "proc", "root", "run", "sbin", "sys", "usr", "var"))
DEPLOY_MOUNT_TOPS = frozenset(("mnt", "media"))     # /mnt/<x>、/media/<x> 是挂载点（模拟器的 /mnt/host 是宿主共享目录）
APPS_ROOT = "apps"                                  # ~/apps：所有已部署应用的父目录

_warned = set()


def _warn_once(msg: str) -> None:
    if msg not in _warned:
        _warned.add(msg)
        C.warn(msg)


def _has_control(s: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s)


def _rmtree(p: Path) -> None:
    """删掉 p（目录、文件或符号链接；不存在就算了）。删不掉只警告。"""
    try:
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(str(p))
    except OSError as e:
        C.warn("删不掉 %s：%s" % (C.rel(p), e))


# ================================================================ 模板
def list_templates() -> List[Dict[str, object]]:
    """所有模板：[{"name", "path", "local", "description"}]，原创的在前。"""
    out = []
    seen = set()
    for base, local in TEMPLATE_DIRS:
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            if not d.is_dir() or d.name.startswith(".") or not (d / MANIFEST).exists() or d.name in seen:
                continue
            meta = C.load_json(d / TEMPLATE_META, {}) or {}
            seen.add(d.name)
            # local/templates 下的一律算 local（依赖逆向代码），不看元数据怎么写
            out.append({"name": d.name, "path": d, "local": local or bool(meta.get("local")),
                        "description": str(meta.get("description") or "")})
    return out


def find_template(name: str) -> Dict[str, object]:
    for t in list_templates():
        if t["name"] == name:
            return t
    names = "、".join(str(t["name"]) for t in list_templates()) or "（没有）"
    C.die("没有名为 %s 的模板（可用：%s；psl new --list 查看说明）" % (name, names), 2)
    raise AssertionError("unreachable")


def check_name(name: str) -> str:
    """psl new 的项目名检查：NAME_RE、长度，以及 CMake/构建系统保留的目标名。"""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or len(name) > NAME_MAX:
        C.die("项目名 %r 不合适：要小写字母开头，只含小写字母、数字和单个连字符（例如 openxr-hello），最长 %d 个字符；"
              "它同时用作 pacman 包名、CMake 目标和可执行文件名" % (name, NAME_MAX), 2)
    if name in RESERVED_NAMES:
        C.die("项目名 %r 是 CMake/构建系统保留的目标名（%s）：项目名同时是 CMake 目标名，换一个（例如 %s-app）"
              % (name, "、".join(sorted(RESERVED_NAMES)), name), 2)
    return name


def _substitutions(template: str, name: str) -> List[Tuple[str, str]]:
    return [("@PSL_NAME_C@", name.replace("-", "_")), ("@PSL_NAME@", name), ("@PSL_TEMPLATE@", template)]


def _subst(text: str, subs: Sequence[Tuple[str, str]]) -> str:
    for a, b in subs:
        text = text.replace(a, b)
    return text


def _skip(name: str) -> bool:
    return name in SKIP_NAMES or name.startswith("._")


def dump_manifest(data: dict) -> str:
    """psl.json 的稳定格式：每个顶层键一行，值写成单行 JSON（保持键顺序）。"""
    items = ["  %s: %s" % (json.dumps(k, ensure_ascii=False), json.dumps(v, ensure_ascii=False))
             for k, v in data.items()]
    return "{\n" + ",\n".join(items) + "\n}\n"


def _copy_template(src: Path, dest: Path, subs: Sequence[Tuple[str, str]]) -> int:
    """复制模板目录（跳过 psl-template.json 和杂项文件），替换文件名和文本内容里的占位符；返回文件数。"""
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for root, dirs, files in os.walk(str(src)):
        dirs[:] = sorted(d for d in dirs if not _skip(d))
        rel_root = Path(root).relative_to(src)
        for fname in sorted(files):
            if _skip(fname) or (rel_root == Path(".") and fname == TEMPLATE_META):
                continue
            sp = Path(root) / fname
            dp = dest / _subst((rel_root / fname).as_posix(), subs)
            dp.parent.mkdir(parents=True, exist_ok=True)
            if sp.is_symlink():
                os.symlink(_subst(os.readlink(str(sp)), subs), str(dp))
                continue
            data = sp.read_bytes()
            try:
                data = _subst(data.decode("utf-8"), subs).encode("utf-8")
            except UnicodeDecodeError:
                pass                                   # 二进制文件原样复制
            dp.write_bytes(data)
            shutil.copymode(str(sp), str(dp))
            n += 1
    return n


def _umask() -> int:
    m = os.umask(0o022)
    os.umask(m)
    return m


def new_project(template: str, name: str, parent: Optional[str] = None) -> Path:
    """从模板生成项目 <parent>/<name>/，返回项目目录。目标已存在且不是空目录时报错。

    先生成到同一父目录下的临时目录（.<name>.psl-new-*），清单检查通过后一次改名到位；
    任何一步失败都删掉临时目录，不留下半成品（目标原来是空目录的话保持原样）。
    """
    check_name(name)
    t = find_template(template)
    src = Path(t["path"])
    parent_dir = Path(parent).expanduser() if parent else Path.cwd()
    if parent_dir.exists() and not parent_dir.is_dir():
        C.die("%s 不是目录（--dir 要给父目录）" % parent_dir)
    dest = (parent_dir / name).resolve()
    if (dest.exists() or dest.is_symlink()) and (not dest.is_dir() or any(dest.iterdir())):
        C.die("%s 已存在且不是空目录：换个名字或 --dir，或先删掉它" % dest)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=".%s.psl-new-" % name, dir=str(dest.parent)))
    except OSError as e:
        C.die("不能在 %s 下创建项目：%s" % (dest.parent, e))
        raise AssertionError("unreachable")
    ok = False
    try:
        os.chmod(str(tmp), 0o777 & ~_umask())          # mkdtemp 是 0700，改成普通目录的权限
        n = _copy_template(src, tmp, _substitutions(template, name))
        # 清单：替换后按同样的规则检查，确保名字正确，用稳定格式写回（保留模板里的键顺序）
        mf = tmp / MANIFEST
        try:
            data = json.loads(mf.read_text())
        except ValueError as e:
            C.die("模板 %s 的 psl.json 不是合法 JSON：%s" % (template, e))
        if not isinstance(data, dict):
            C.die("模板 %s 的 psl.json 不是 JSON 对象" % template)
        data["name"] = name
        validate_manifest(dict(data), str(dest / MANIFEST))
        mf.write_text(dump_manifest(data))
        os.rename(str(tmp), str(dest))                 # dest 不存在或是空目录：rename(2) 一步到位
        ok = True
    except OSError as e:
        C.die("从模板 %s 生成 %s 失败：%s" % (template, dest, e))
    finally:
        if not ok:
            _rmtree(tmp)
    C.info("已从模板 %s%s 生成 %s：%s（%d 个文件）"
           % (template, "（local：只在本地使用）" if t["local"] else "", name, dest, n))
    return dest


# ================================================================ 清单
def _str_list(data: dict, key: str, src: str, pkg: bool = False) -> List[str]:
    v = data.get(key)
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        C.die("%s：%s 必须是字符串数组" % (src, key), 2)
    if pkg:
        bad = [x for x in v if not PKG_NAME_RE.fullmatch(x)]
        if bad:
            C.die("%s：%s 里有不像包名的项：%s（只写包名，不带版本约束）" % (src, key, ", ".join(map(repr, bad))), 2)
    elif any("\0" in x for x in v):
        C.die("%s：%s 里有含 NUL 字符的项" % (src, key), 2)
    return list(v)


def _check_run(run, src: str, name: str) -> str:
    """run：相对安装目录的文件路径；返回规范化后的写法（./bin/x → bin/x）。"""
    def bad(why: str) -> None:
        C.die("%s：run %r 不合适：%s；它是相对安装目录（build-psl/install，部署后是 deploy_dir）的可执行文件，"
              "例如 bin/%s" % (src, run, why, name), 2)
    if not isinstance(run, str):
        bad("必须是字符串")
    if _has_control(run):
        bad("含控制字符")
    if run.startswith("/"):
        bad("不能是绝对路径")
    if run.endswith("/"):
        bad("以 / 结尾，指的是目录")
    if ".." in run.split("/"):
        bad("不能有 .. 段")
    norm = posixpath.normpath(run)
    if norm in ("", "."):
        bad("指的是安装目录本身")
    return norm


def _home_rule(segs: Sequence[str], what: str) -> Optional[str]:
    """家目录下的路径段 segs（相对家目录）不能用时返回原因。"""
    if not segs:
        return "这是%s本身" % what
    if len(segs) == 1 and segs[0] == APPS_ROOT:
        return "%s/apps 是所有已部署应用的父目录，替换它会删掉别的应用" % what
    if segs[0].startswith(".") and len(segs) < 3:
        return ("%s下的点目录（.ssh、.config、.local/share 等）放的是密钥、配置和别的程序的数据；"
                "要部署到点目录里至少写三层，例如 ~/.local/share/<名字>" % what)
    return None


def check_deploy_dir(value, src: str = MANIFEST, name: Optional[str] = None) -> str:
    """deploy_dir 的检查和规范化（psl deploy 会在目标上先 rm -rf 这个目录再整体替换，写错一个字符就可能删掉
    整个家目录）。返回规范化后的写法；不合格时 PslError（退出码 2）。

    接受：~/<相对路径>（至少一段），或至少两段的绝对路径；重复的 / 和末尾的 / 规范化掉（posixpath.normpath）。
    拒绝：. 和 .. 段、控制字符、首尾空白、~ 和 ~/ 本身、/、~用户/…、不带 ~/ 的相对路径；
          家目录本身（/home/<用户>）、所有应用的父目录（~/apps、/home/<用户>/apps）、家目录下不到三层的点目录
          （~/.ssh、~/.config、~/.local/share…）、系统目录（/usr、/etc、/var、/root、/boot…下的任何位置）、
          挂载点（/mnt/<x>、/media/<x>）。
    """
    example = "~/apps/%s" % (name or "<名字>")

    def bad(why: str) -> None:
        C.die("%s：deploy_dir %r 不能用：%s（psl deploy 会先删掉这个目录再整体替换；用 %s 这样的专用目录）"
              % (src, value, why, example), 2)
    if not isinstance(value, str) or not value:
        bad("必须是非空字符串")
    if _has_control(value):
        bad("含控制字符（换行等）")
    if value != value.strip():
        bad("首尾有空白")
    parts = value.split("/")
    if "." in parts or ".." in parts:
        bad("不能有 . 或 .. 段")
    if parts[0] == "~":                                # "~"、"~/" 和 "~/…"
        rel = "/".join(parts[1:]).strip("/")
        rel = posixpath.normpath(rel) if rel else ""
        segs = [s for s in rel.split("/") if s]
        why = _home_rule(segs, "家目录")
        if why:
            bad(why)
        return "~/" + "/".join(segs)
    if value.startswith("~"):
        bad("只支持 ~/…（部署用户自己的家目录），不支持 ~用户/…")
    if not value.startswith("/"):
        bad("相对路径：家目录下的位置要写成 ~/%s" % value.strip("/"))
    segs = [s for s in posixpath.normpath(value).split("/") if s]
    if len(segs) < 2:
        bad("这是 / 或顶层目录")
    top = segs[0]
    if top in DEPLOY_SYSTEM_TOPS:
        bad("/%s 下是系统目录" % top)
    if top == "home":
        why = _home_rule(segs[2:], "用户的家目录")
        if why:
            bad(why)
    if top in DEPLOY_MOUNT_TOPS and len(segs) == 2:
        bad("这是挂载点（模拟器里的 /mnt/host 是宿主上的共享目录）")
    return "/" + "/".join(segs)


def validate_manifest(data: dict, src: str = MANIFEST) -> dict:
    """检查 psl.json 的内容并补齐默认值、规范化 run 和 deploy_dir；不合法时 PslError（退出码 2）。返回新的 dict。"""
    if not isinstance(data, dict):
        C.die("%s 不是 JSON 对象" % src, 2)
    name = data.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or len(name) > NAME_MAX:
        C.die("%s：name 必须是小写字母开头、只含小写字母/数字/单个连字符的字符串（最长 %d），现在是 %r"
              % (src, NAME_MAX, name), 2)
    out = dict(data)
    version = out.get("version", "0.0.0")
    if not isinstance(version, str) or not version or _has_control(version):
        C.die("%s：version 必须是非空字符串" % src, 2)
    out["version"] = version
    build = out.get("build", "cmake")
    if build not in BUILD_SYSTEMS:
        C.die("%s：build 必须是 %s 之一，现在是 %r" % (src, " / ".join(BUILD_SYSTEMS), build), 2)
    out["build"] = build
    run = out.get("run")
    out["run"] = _check_run("bin/" + name if run is None or run == "" else run, src, name)
    out["args"] = _str_list(out, "args", src)
    out["sdk_deps"] = _str_list(out, "sdk_deps", src, pkg=True)
    out["target_deps"] = _str_list(out, "target_deps", src, pkg=True)
    deploy_dir = out.get("deploy_dir")
    out["deploy_dir"] = check_deploy_dir("~/apps/" + name if deploy_dir is None or deploy_dir == "" else deploy_dir,
                                         src, name)
    env = out.get("env")
    env = {} if env is None else env
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        C.die("%s：env 必须是 {名字: 字符串} 对象" % src, 2)
    bad = [k for k in env if not ENV_KEY_RE.fullmatch(k)]
    if bad:
        C.die("%s：env 里有不合法的变量名：%s" % (src, ", ".join(map(repr, bad))), 2)
    bad = [k for k, v in env.items() if "\0" in v]
    if bad:
        C.die("%s：env 里 %s 的值含 NUL 字符" % (src, ", ".join(bad)), 2)
    out["env"] = dict(env)
    service = out.get("service")
    if service is not None and (not isinstance(service, str) or not SERVICE_RE.fullmatch(service)):
        C.die("%s：service 必须是 systemd 单元名（例如 %s.service），现在是 %r" % (src, name, service), 2)
    out["service"] = service
    unknown = sorted(k for k in data if k not in KNOWN_KEYS and not k.startswith(("_", "x-")))
    if unknown:
        _warn_once("%s：不认识的键 %s（原样保留；拼错了吗？）" % (src, ", ".join(unknown)))
    return out


def find_root(path: Optional[str] = None) -> Path:
    """项目根目录：path（目录或 psl.json）；None 时从当前目录向上找 psl.json。"""
    if path:
        p = Path(path).expanduser().resolve()
        if p.is_file() and p.name == MANIFEST:
            return p.parent
        if not p.exists():
            C.die("项目目录不存在：%s" % p)
        if not p.is_dir():
            C.die("%s 不是目录（给项目目录或其中的 psl.json）" % p)
        if not (p / MANIFEST).is_file():
            C.die("%s 里没有 %s：不是 psl 项目（psl new <模板> <名字> 新建一个）" % (p, MANIFEST))
        return p
    cwd = Path.cwd().resolve()
    for d in [cwd] + list(cwd.parents):
        if (d / MANIFEST).is_file():
            return d
    C.die("当前目录 %s 及其上级都没有 %s：给出项目目录，或先 psl new <模板> <名字>" % (cwd, MANIFEST))
    raise AssertionError("unreachable")


def _build_dir(root: Path, build: str, subdir: str) -> Path:
    return root if build == "make" else root / BUILD_ROOT / subdir


def load_project(path=None) -> dict:
    """读 psl.json（默认值补齐）+ root/manifest/build_dir/install_dir/run_path（宿主绝对路径）+ build_type。"""
    root = find_root(path)
    mf = root / MANIFEST
    try:
        data = json.loads(mf.read_text())
    except OSError as e:
        C.die("读不到 %s：%s" % (mf, e))
    except ValueError as e:
        C.die("%s 不是合法 JSON：%s" % (mf, e), 2)
    proj = validate_manifest(data, str(mf))
    state = C.load_json(root / BUILD_ROOT / STATE_FILE, {}) or {}
    release = isinstance(state, dict) and state.get("build_type") == BUILD_TYPES[True][0]
    build_type, subdir = BUILD_TYPES[release][0], BUILD_TYPES[release][1]
    install_dir = root / BUILD_ROOT / INSTALL_SUBDIR
    proj.update({
        "root": str(root),
        "manifest": str(mf),
        "build_type": build_type,
        "build_dir": str(_build_dir(root, proj["build"], subdir)),
        "install_dir": str(install_dir),
        "run_path": str(install_dir / proj["run"]),
    })
    return proj


# ================================================================ sdk_deps
def _isdigit(c: str) -> bool:
    return "0" <= c <= "9"


def _isalpha(c: str) -> bool:
    return ("a" <= c <= "z") or ("A" <= c <= "Z")


def _isalnum(c: str) -> bool:
    return _isdigit(c) or _isalpha(c)


def _rpmvercmp(a: str, b: str) -> int:
    """pacman 的 rpmvercmp（lib/libalpm/version.c）的移植：逐段比较版本号。"""
    if a == b:
        return 0
    i = j = 0
    la, lb = len(a), len(b)
    while i < la and j < lb:
        si, sj = i, j
        while i < la and not _isalnum(a[i]):
            i += 1
        while j < lb and not _isalnum(b[j]):
            j += 1
        if i >= la or j >= lb:
            break
        if (i - si) != (j - sj):                       # 分隔符长度不同
            return -1 if (i - si) < (j - sj) else 1
        isnum = _isdigit(a[i])
        seg = _isdigit if isnum else _isalpha
        ei, ej = i, j
        while ei < la and seg(a[ei]):
            ei += 1
        while ej < lb and seg(b[ej]):
            ej += 1
        one, two = a[i:ei], b[j:ej]
        if not two:                                    # 类型不同：数字段比字母段新
            return 1 if isnum else -1
        if isnum:
            one, two = one.lstrip("0"), two.lstrip("0")
            if len(one) != len(two):
                return 1 if len(one) > len(two) else -1
        if one != two:
            return 1 if one > two else -1
        i, j = ei, ej
    if i >= la and j >= lb:
        return 0
    rest_a, rest_b = a[i:], b[j:]
    if (not rest_a and not _isalpha(rest_b[:1] or " ")) or _isalpha(rest_a[:1] or " "):
        return -1
    return 1


def vercmp(a: str, b: str) -> int:
    """pacman 的 alpm_pkg_vercmp：[epoch:]version[-release]，返回 -1 / 0 / 1。"""
    def split(v: str) -> Tuple[str, str, Optional[str]]:
        epoch = "0"
        m = re.fullmatch(r"([0-9]*):(.*)", v, re.S)
        if m:
            epoch, v = (m.group(1) or "0"), m.group(2)
        rel = None
        if "-" in v:
            v, rel = v.rsplit("-", 1)
        return epoch, v, rel
    if a == b:
        return 0
    ea, va, ra = split(a)
    eb, vb, rb = split(b)
    r = _rpmvercmp(ea, eb) or _rpmvercmp(va, vb)
    if r == 0 and ra is not None and rb is not None:
        r = _rpmvercmp(ra, rb)
    return r


def local_repo_dir() -> Path:
    return C.REPO_DIR / C.LOCAL_REPO


def newest_local_packages(repo_dir: Optional[Path] = None) -> Dict[str, Tuple[str, Path]]:
    """psl-local 里每个包名版本最新的文件：{名字: (版本-发布号, 路径)}（按文件名解析，版本用 vercmp 比较）。"""
    d = repo_dir or local_repo_dir()
    best: Dict[str, Tuple[str, Path]] = {}
    if not d.is_dir():
        return best
    for f in d.iterdir():
        if f.name.endswith(".sig") or not f.is_file():
            continue
        m = PKG_FILE_RE.fullmatch(f.name)
        if not m:
            continue
        name, ver = m.group("name"), "%s-%s" % (m.group("ver"), m.group("rel"))
        if name not in best or vercmp(ver, best[name][0]) > 0:
            best[name] = (ver, f)
    return best


def resolve_sdk_deps(deps: Sequence[str]) -> Tuple[List[Path], List[str]]:
    """sdk_deps → (psl-local 里的包文件, 要按锁定快照安装的包名)。"""
    local = newest_local_packages()
    files, sync = [], []
    for dep in deps:
        if dep in local:
            files.append(local[dep][1])
        else:
            sync.append(dep)
    return files, sync


def _recipe_pkgnames(pkgbuild: Path) -> List[str]:
    """PKGBUILD 里 pkgname=… 的值（单个名字或数组；粗略解析，够判断名字用）。"""
    try:
        src = pkgbuild.read_text(errors="replace")
    except OSError:
        return []
    m = re.search(r"^pkgname=(?:\(([^)]*)\)|(\S+))", src, re.M)
    if not m:
        return []
    raw = m.group(1) if m.group(1) is not None else m.group(2)
    return [x.strip("'\"") for x in raw.split()]


def find_recipe(pkg: str) -> Optional[Path]:
    """devtools 自己产出包 pkg 的配方目录（pkgs/<名字> 或 local/pkgs/<名字>），没有返回 None。"""
    for base in RECIPE_DIRS:
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            pb = d / "PKGBUILD"
            if pb.is_file() and (d.name == pkg or pkg in _recipe_pkgnames(pb)):
                return d
    return None


def _check_unbuilt_recipes(sync_pkgs: Sequence[str]) -> None:
    """psl-local 里没有、但 devtools 有配方的 sdk_deps：锁定快照里不会有，pacman -S 只会报 target not found。"""
    hits = [(p, d) for p, d in ((p, find_recipe(p)) for p in sync_pkgs) if d is not None]
    if hits:
        C.die("sdk_deps 里的 %s 是 devtools 自己的包，本地仓库 %s 里还没有（锁定快照里也没有）：先 %s，再 psl build"
              % ("、".join(p for p, _ in hits), C.rel(local_repo_dir()),
                 "；".join("psl pkg build %s" % C.rel(d) for _, d in hits)))


# ================================================================ 构建
def _take_stage_lines(stage: str, prefix: str, new: str) -> List[str]:
    """DESTDIR 暂存树里前缀那一层 → 新的安装目录；前缀以外的文件只警告（不会部署）。"""
    q = shlex.quote
    staged = stage + prefix
    return [
        "if [ -d %s ]; then mv %s %s; else mkdir -p %s; fi" % (q(staged), q(staged), q(new), q(new)),
        "if [ -d %s ]; then" % q(stage),
        "  extra=$(cd %s && find . -mindepth 1 ! -type d | sed 's|^\\.||' | head -20) || true" % q(stage),
        '  [ -z "$extra" ] || log "警告：这些文件装到了前缀（build-psl/install）以外，不会部署：$extra"',
        "  rm -rf %s" % q(stage),
        "fi",
    ]


def _container_script(proj: dict, release: bool, clean: bool, local_files: Sequence[Path],
                      sync_pkgs: Sequence[str]) -> str:
    """SDK 容器里执行的 bash 脚本（工作目录 /work = 项目根目录）。

    第一行把 stdout 并到 stderr：psl build 的 stdout 只留给宿主打印的安装目录。脚本不碰 build-psl/install：
    编译成功后才安装，而且是装进 build-psl/install.new（cmake/meson 经 DESTDIR=build-psl/install.stage 暂存，
    前缀那一层移过去），由宿主检查 run 之后替换 build-psl/install。
    """
    q = shlex.quote
    build_type, subdir, meson_type, cflags = BUILD_TYPES[release]
    bdir = "%s/%s" % (BUILD_ROOT, subdir)
    broot = "%s/%s" % (WORK_IN, BUILD_ROOT)
    idir = "%s/%s" % (broot, INSTALL_SUBDIR)       # 前缀 = 最终的安装目录（编进程序的路径都指向它）
    new = "%s/%s" % (broot, INSTALL_NEW)
    stage = "%s/%s" % (broot, INSTALL_STAGE)
    lines = [
        "exec 1>&2",
        "set -euo pipefail",
        "cd %s" % q(WORK_IN),
        'log() { printf "[psl build] %s\\n" "$*"; }',
        "mkdir -p %s && rm -rf %s %s" % (q(broot), q(new), q(stage)),
    ]
    if local_files:
        lines.append("log %s" % q("安装 sdk_deps（psl-local）：" + " ".join(f.name for f in local_files)))
        lines.append("sudo pacman -U --needed --noconfirm "
                     + " ".join(q("%s/%s" % (REPO_IN, f.name)) for f in local_files))
    if sync_pkgs:
        lines.append("log %s" % q("安装 sdk_deps（锁定快照）：" + " ".join(sync_pkgs)))
        lines.append("sudo pacman -S --needed --noconfirm " + " ".join(q(p) for p in sync_pkgs))
    if clean and proj["build"] in ("cmake", "meson"):
        lines.append("log %s && rm -rf %s" % (q("--clean：删除 " + bdir), q(bdir)))
    b = proj["build"]
    if b == "cmake":
        # 前缀就是安装目录（不用 / + DESTDIR：前缀为 / 时 GNUInstallDirs 会强制改成 usr/bin、usr/lib…）
        common = ["-Wno-unused-cli", "-DCMAKE_BUILD_TYPE=" + build_type, "-DCMAKE_INSTALL_PREFIX=" + idir,
                  "-DCMAKE_INSTALL_LIBDIR=lib", "-DCMAKE_INSTALL_RPATH=$ORIGIN/../lib"]
        if not release:
            common += ["-DCMAKE_C_FLAGS_DEBUG=-g -O0", "-DCMAKE_CXX_FLAGS_DEBUG=-g -O0"]
        first = ["-G", "Ninja", "-DCMAKE_TOOLCHAIN_FILE=" + SDK_TOOLCHAIN]
        lines += [
            # 工具链文件和生成器只在第一次配置时给
            "if [ -f %s/CMakeCache.txt ]; then" % q(bdir),
            "  cmake -S . -B %s %s" % (q(bdir), " ".join(q(a) for a in common)),
            "else",
            "  cmake -S . -B %s %s" % (q(bdir), " ".join(q(a) for a in first + common)),
            "fi",
            "cmake --build %s" % q(bdir),
            "DESTDIR=%s cmake --install %s" % (q(stage), q(bdir)),
        ] + _take_stage_lines(stage, idir, new)
    elif b == "meson":
        lines += [
            "if [ -f %s/meson-private/coredata.dat ]; then" % q(bdir),
            "  meson configure %s -Dbuildtype=%s -Dprefix=%s" % (q(bdir), meson_type, q(idir)),
            "else",
            "  meson setup %s . --native-file %s -Dbuildtype=%s --prefix=%s --libdir=lib"
            % (q(bdir), SDK_MESON_NATIVE, meson_type, q(idir)),
            "fi",
            "meson compile -C %s" % q(bdir),
            "DESTDIR=%s meson install -C %s --no-rebuild" % (q(stage), q(bdir)),
        ] + _take_stage_lines(stage, idir, new)
    elif b == "make":
        lines.append("export CFLAGS=%s CXXFLAGS=%s" % (q(cflags), q(cflags)))
        if clean:
            lines.append("make clean || log 'make clean 失败（忽略）'")
        lines += [
            "make",
            "make install PREFIX=/ prefix=/ DESTDIR=%s" % q(new),
        ]
    lines.append("log %s" % q("新的安装结果 build-psl/%s（宿主检查 run 之后替换 build-psl/%s）："
                              % (INSTALL_NEW, INSTALL_SUBDIR)))
    lines.append("(cd %s && find . -mindepth 1 | sed 's|^\\./|  |' | sort | head -50) || true" % q(new))
    return "\n".join(lines) + "\n"


def _copy_for_none(root: Path, dest: Path) -> None:
    _rmtree(dest)
    shutil.copytree(str(root), str(dest), symlinks=True,
                    ignore=lambda d, names: [n for n in names if _skip(n)])


def _replace_tree(new_dir: Path, install_dir: Path) -> None:
    """new_dir 整体换成 install_dir（旧的先改名再删；中途被打断时 install_dir 要么是旧的、要么是新的、要么不存在）。"""
    old = install_dir.with_name(INSTALL_OLD)
    try:
        _rmtree(old)
        if install_dir.exists() or install_dir.is_symlink():
            os.rename(str(install_dir), str(old))
        os.rename(str(new_dir), str(install_dir))
    except OSError as e:
        C.die("用 %s 替换 %s 失败：%s" % (C.rel(new_dir), C.rel(install_dir), e))
    _rmtree(old)


def _finish_install(proj: dict, new_dir: Path, install_dir: Path) -> None:
    """新的安装结果里 psl.json 的 run 必须是普通文件，然后才替换 build-psl/install；否则删掉新结果、保留旧的。"""
    run = proj["run"]
    target = new_dir / run
    problem = None
    if not new_dir.is_dir():
        problem = "没有生成安装结果 %s" % C.rel(new_dir)
    elif not target.exists():
        problem = "安装结果里没有 psl.json 的 run（%s）：检查 install() 规则或 psl.json 的 run" % run
    elif not target.is_file():
        problem = ("安装结果里 psl.json 的 run（%s）不是普通文件（是目录？）：run 要指向可执行文件本身，例如 bin/%s"
                   % (run, proj["name"]))
    if problem:
        _rmtree(new_dir)
        C.die("构建完成，但%s；build-psl/%s 保持上一次构建的内容" % (problem, INSTALL_SUBDIR))
    if not os.access(str(target), os.X_OK):
        C.warn("%s 不可执行（psl run 会失败）：检查安装规则，例如 install(TARGETS …) 或 install(PROGRAMS …)" % run)
    _replace_tree(new_dir, install_dir)


def _tree_stats(d: Path) -> Tuple[int, int]:
    n = size = 0
    for p in d.rglob("*"):
        if p.is_file() and not p.is_symlink():
            n += 1
            size += p.stat().st_size
    return n, size


def build_project(path=None, release=False, clean=False) -> dict:
    """在 SDK 里按 psl.json 配置、编译、安装到 build-psl/install；返回构建后的 load_project() 结果。"""
    proj = load_project(path)
    root = Path(proj["root"])
    release = bool(release)
    build_type, subdir = BUILD_TYPES[release][0], BUILD_TYPES[release][1]
    install_dir = Path(proj["install_dir"])
    new_dir = install_dir.with_name(INSTALL_NEW)
    stage_dir = install_dir.with_name(INSTALL_STAGE)
    bdir = _build_dir(root, proj["build"], subdir)
    t0 = time.time()
    prev = C.load_json(root / BUILD_ROOT / STATE_FILE, {}) or {}
    if not isinstance(prev, dict):
        prev = {}
    if proj["build"] == "make" and not clean and prev.get("build_type") not in (None, build_type):
        # make 在源码树里构建，换构建类型时它看不出 CFLAGS 变了，会沿用旧的目标文件
        C.info("构建类型从 %s 换成 %s：先 make clean" % (prev.get("build_type"), build_type))
        clean = True
    if proj["build"] == "none":
        if proj["sdk_deps"]:
            C.warn("build 是 none：不起 SDK 容器，sdk_deps（%s）不会安装" % " ".join(proj["sdk_deps"]))
        C.info("构建 %s（none：复制项目文件）→ %s" % (proj["name"], C.rel(install_dir)))
        try:
            _copy_for_none(root, new_dir)
        except (OSError, shutil.Error) as e:
            _rmtree(new_dir)
            C.die("复制项目文件到 %s 失败：%s" % (C.rel(new_dir), e))
    else:
        local_files, sync_pkgs = resolve_sdk_deps(proj["sdk_deps"])
        _check_unbuilt_recipes(sync_pkgs)           # 在起容器之前
        from psl import sdk
        if local_files:
            C.info("sdk_deps 来自 psl-local：%s" % ", ".join(f.name for f in local_files))
        if sync_pkgs:
            C.info("sdk_deps 不在 %s 里，按锁定快照安装：%s" % (C.rel(local_repo_dir()), " ".join(sync_pkgs)))
        mounts = [(str(local_repo_dir()), REPO_IN, "ro")] if local_files else []
        script = _container_script(proj, release, bool(clean), local_files, sync_pkgs)
        C.debug("容器脚本：\n" + script)
        if sdk.active_backend() == "builder":
            # M5.8：Builder VM 里 SDK 根上的一次性 chroot，同样的脚本、同样的 /work 和 /psl/repo。项目目录是 bind 挂载
            # （9p 上叠 overlay，结束后把变化改回来）；install.new / install.stage 宿主这边先删掉，和容器脚本开头一样
            from psl import builder as BV
            _rmtree(new_dir)
            _rmtree(stage_dir)
            C.info("在 Builder VM 的 SDK 根里构建 %s：%s，%s → %s" % (proj["name"], proj["build"], build_type, C.rel(bdir)))
            cp = BV.sdk_run(script, mounts=[(root, WORK_IN, "bind")] + mounts, network=True, workdir=WORK_IN,
                            name="build-" + proj["name"])
        else:
            image = sdk.sdk_image()
            C.info("在 SDK（%s）里构建 %s：%s，%s → %s" % (image, proj["name"], proj["build"], build_type, C.rel(bdir)))
            cp = sdk.run_in_sdk(script, workdir=root, mounts=mounts, network=True, keys=False, check=False)
        if cp.returncode != 0:
            _rmtree(new_dir)
            _rmtree(stage_dir)
            C.die("在 SDK 里构建 %s 失败（退出码 %d），输出见上；build-psl/%s 保持上一次构建的内容"
                  % (proj["name"], cp.returncode, INSTALL_SUBDIR), cp.returncode)
    _finish_install(proj, new_dir, install_dir)
    C.save_json(root / BUILD_ROOT / STATE_FILE, {
        "build": proj["build"], "build_type": build_type, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "build_dir": os.path.relpath(str(bdir), str(root)),
    })
    n, size = _tree_stats(install_dir)
    C.info("构建完成：%s（%d 个文件，%.0f KiB），运行文件 %s，用时 %.1fs"
           % (C.rel(install_dir), n, size / 1024.0, proj["run"], time.time() - t0))
    return load_project(str(root))


def build_package(path=None) -> int:
    """--pkg：调用 `psl pkg build <项目目录>`（pkg 模块负责 makepkg 和 psl-local）。"""
    proj = load_project(path)
    root = Path(proj["root"])
    if not (root / "PKGBUILD").exists():
        C.die("%s 没有 PKGBUILD：--pkg 需要项目自带 PKGBUILD（模板生成的项目都有）" % root)
    cmd = [sys.executable, str(C.DEVTOOLS / "bin" / "psl"), "pkg", "build", str(root)]
    C.info("打包：psl pkg build %s" % root)
    rc = C.run(cmd, check=False).returncode
    if rc != 0:
        C.die("psl pkg build %s 失败（退出码 %d），输出见上（psl pkg 由 pkg 模块提供；它不可用时可以在 SDK 里"
              "直接打包：psl sdk run -w %s -- makepkg -s）" % (root, rc, root), rc)
    return 0


# ================================================================ 命令
def cmd_new(args) -> int:
    if args.list:
        ts = list_templates()
        if not ts:
            print("（没有模板：%s）" % "、".join(C.rel(b) for b, _ in TEMPLATE_DIRS))
            return 0
        width = max(C.display_width(str(t["name"])) for t in ts) + 2
        for t in ts:
            desc = ("（local，只在本地用）" if t["local"] else "") + str(t["description"])
            print("%s%s" % (C.pad(str(t["name"]), width), desc))
        return 0
    if not args.template or not args.name:
        C.die("用法：psl new <模板> <名字> [--dir 父目录]；psl new --list 列出模板", 2)
    dest = new_project(args.template, args.name, args.dir)
    print(dest)
    C.info("下一步：psl build %s，然后 psl run %s（在目标上运行）" % (dest, dest))
    return 0


def cmd_build(args) -> int:
    # psl build system：全量构建（M5.9，psl/regress.py）；只在没有叫 system 的项目目录时
    if args.dir == "system" and not (Path("system") / "psl.json").is_file():
        from psl import regress
        return regress.build_system(getattr(args, "rest", None) or [])
    if getattr(args, "rest", None):
        C.die("不认识的参数：%s" % " ".join(args.rest))
    if args.pkg:
        if args.release or args.clean:
            C.warn("--pkg 按 PKGBUILD 打包，忽略 --release/--clean")
        return build_package(args.dir)
    from psl import sdk
    with sdk.use_backend(None):         # 后端：环境变量 PSL_BUILD_BACKEND，默认 Builder VM（M5.8）
        proj = build_project(args.dir, release=args.release, clean=args.clean)
    print(proj["install_dir"])
    return 0


def register(sub) -> None:
    p = sub.add_parser("new", help="从模板新建项目：psl new <模板> <名字> [--dir 父目录]；--list 列出模板",
                       description="把模板复制到 <父目录>/<名字>/，文件内容和文件名里的 @PSL_NAME@ 换成名字，写 psl.json。")
    p.add_argument("template", nargs="?", metavar="模板", help="模板名（psl new --list）")
    p.add_argument("name", nargs="?", metavar="名字", help="项目名：小写字母/数字/连字符")
    p.add_argument("--dir", metavar="父目录", help="在这个目录下创建 <名字>/（默认当前目录）")
    p.add_argument("--list", action="store_true", help="列出可用模板")
    p.set_defaults(func=cmd_new)

    p = sub.add_parser("build", help="按 psl.json 在 SDK 里配置+编译+安装到 build-psl/install",
                       description="默认 Debug（-g -O0）构建到 build-psl/debug，成功后整体替换 build-psl/install"
                                   "（psl deploy 推这个目录；构建失败时它保持不变）。psl.json 的 sdk_deps 先装进这个"
                                   "一次性 SDK 容器。stdout 只输出安装目录。")
    p.add_argument("dir", nargs="?", help="项目目录（默认：从当前目录向上找 psl.json）")
    p.add_argument("--clean", action="store_true", help="先删掉这个构建类型的构建目录（make：make clean）")
    p.add_argument("--release", action="store_true", help="RelWithDebInfo（-O2 -g），构建到 build-psl/relwithdebinfo")
    p.add_argument("--pkg", action="store_true",
                   help="改为按项目的 PKGBUILD 打包（调用 psl pkg build），结果进本地仓库 psl-local")
    # passthrough：psl build system 的选项（--only/--skip/--no-docker/…）交给 psl/regress.py
    p.set_defaults(func=cmd_build, passthrough=True)
