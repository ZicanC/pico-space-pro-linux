#!/usr/bin/env python3
"""把从仓库构建的镜像与 stageA 的镜像逐路径比较，并给每一处不同归类（base/DESIGN.md §6）。

    compare-tree.py <stageA 的 out/rootfs> <out/image> [--overlay stageA/rootfs/overlay] [--json] [--examples N]

读两边的 tree.list（类型/权限、uid、gid、大小、mtime、路径、链接目标）和 tree.sha256（普通文件的内容），
以及仓库镜像的 packages.extra-files（锁以外的包各自的文件）、两边的 packages.manifest、build-info.txt，
还有仓库镜像的 etc-pacman.conf（/etc/pacman.conf 的全文）和 packages.desc-alt（每个本地库 desc 在“显式安装 /
作为依赖安装”两种情况下的 sha256）。按路径“预期会不同”的三处都核对差别的内容，不只看路径：
  /etc/pacman.conf   去掉注释掉的 [psl] 那一段（和正式镜像的 NoExtract 行）之后必须与 stageA 的逐字节相同
  /etc/ld.so.cache   只有多出的包确实带了共享库时才算预期
  本地库的 desc      stageA 的那份必须正好是“只差安装原因”的另一种形式
每一处不同归到一类；归不进任何一类的是“没有解释的”，有的话退出码 1。类别分三种：
  预期   从仓库构建必然带来的差别
  陈旧   stageA 发布的镜像比它现在的源码（overlay、mkrootfs.sh）旧——重建 stageA 的镜像后消失
  未解决 已知原因、还没有消除的差别（退出码仍是 0，但要写进报告）
目录的大小不比（取决于构建时所在的文件系统）。只用标准库，兼容 Python 3.9。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

EXPECTED, STALE, OPEN, UNEXPLAINED = "预期", "陈旧", "未解决", "没有解释"
LOCAL_DB = "./usr/lib/psl/pacman/local/"
ACCOUNT_FILES = ("./etc/passwd", "./etc/group", "./etc/shadow", "./etc/gshadow")
# 装包时 systemd-tmpfiles 的 pacman hook 按 psl-filesystem 的 tmpfiles.d 建出来的目录。stageA 是装完包才解 overlay，
# 构建时没有这一步；设备上首次启动时 systemd-tmpfiles-setup 照样会建。
TMPFILES_DIRS = ("./var/lib/psl", "./var/lib/psl/cores")

Entry = Tuple[str, str, str, str, str, str]      # (mode, uid, gid, size, mtime, link)


def load_tree(path: Path) -> Dict[str, Entry]:
    out: Dict[str, Entry] = {}
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            left, _, link = line.partition(" -> ")
            parts = left.split(" ", 5)
            if len(parts) != 6:
                raise ValueError("%s：看不懂的行：%r" % (path, line))
            out[parts[5]] = (parts[0], parts[1], parts[2], parts[3], parts[4], link)
    return out


def load_sums(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.is_file():
        return out
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            h, sep, p = line.rstrip("\n").partition("  ")
            if sep:
                out[p] = h
    return out


def load_manifest(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and not line.startswith("#"):
                out[parts[0]] = parts[1]
    return out


def load_extra_files(path: Path) -> Dict[str, str]:
    """packages.extra-files（`包 /路径`）→ {./路径: 包}。目录可能属于几个包：记第一个。"""
    out: Dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(errors="surrogateescape").splitlines():
            pkg, sep, p = line.partition(" ")
            if sep and p.startswith("/"):
                out.setdefault("." + p.rstrip("/"), pkg)
    return out


def load_info(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            for m in re.finditer(r"(\w+)=(\S*)", line):
                out.setdefault(m.group(1), m.group(2))
    return out


PSL_BLOCK_BEGIN, PSL_BLOCK_END = "# >>> psl", "# <<< psl"
NOEXTRACT_RE = re.compile(r"^NoExtract\s*=\s*etc/systemd/system/serial-getty@\.service\.d/10-psl-autologin\.conf$")
SHLIB_RE = re.compile(r"^\./usr/lib(/[^/]+)*/[^/]+\.so(\.[^/]*)?$")


def strip_psl_block(text: str) -> Tuple[Optional[str], List[str]]:
    """镜像的 pacman.conf 去掉 mkimage.sh 加的东西 → (应该与 stageA 相同的文本, 去掉了什么)。
    去掉的只有：从 "# >>> psl" 到 "# <<< psl" 的一段（里面每一行都必须是注释）和紧跟的一个空行；
    正式镜像的那一行 NoExtract。没有那一段、那一段不完整或里面有生效的行时返回 (None, 原因)。"""
    lines = text.split("\n")
    try:
        a = lines.index(PSL_BLOCK_BEGIN)
        b = lines.index(PSL_BLOCK_END, a)
    except ValueError:
        return None, ["没有 %s … %s 这一段" % (PSL_BLOCK_BEGIN, PSL_BLOCK_END)]
    block = lines[a:b + 1]
    live = [l for l in block if not l.startswith("#")]
    if live:
        return None, ["[psl] 那一段里有生效的行：%s" % live[0]]
    if lines.count(PSL_BLOCK_BEGIN) != 1 or lines.count(PSL_BLOCK_END) != 1:
        return None, ["%s 一段不止一处" % PSL_BLOCK_BEGIN]
    removed = ["注释掉的 [psl] 一段（%d 行）" % len(block)]
    rest = lines[:a] + lines[b + 1:]
    if a < len(rest) and rest[a] == "":
        del rest[a]
    kept = [l for l in rest if not NOEXTRACT_RE.match(l)]
    if len(kept) != len(rest):
        removed.append("正式镜像的 NoExtract 行")
    return "\n".join(kept), removed


def load_desc_alt(path: Path) -> Dict[str, Tuple[str, str]]:
    out: Dict[str, Tuple[str, str]] = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            parts = line.split()
            if len(parts) == 3:
                out[parts[0]] = (parts[1], parts[2])
    return out


def sha256_file(path: Path) -> Optional[str]:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class Result:
    def __init__(self) -> None:
        self.classes: "OrderedDict[Tuple[str, str], List[str]]" = OrderedDict()

    def add(self, kind: str, title: str, item: str) -> None:
        self.classes.setdefault((kind, title), []).append(item)

    def count(self, kind: str) -> int:
        return sum(len(v) for (k, _), v in self.classes.items() if k == kind)


def compare(stage: Path, image: Path, overlay: Optional[Path] = None) -> Tuple[Result, Dict[str, object]]:
    a, b = load_tree(stage / "tree.list"), load_tree(image / "tree.list")
    sa, sb = load_sums(stage / "tree.sha256"), load_sums(image / "tree.sha256")
    ma, mb = load_manifest(stage / "packages.manifest"), load_manifest(image / "packages.manifest")
    owner = load_extra_files(image / "packages.extra-files")
    ia, ib = load_info(stage / "build-info.txt"), load_info(image / "build-info.txt")
    desc_alt = load_desc_alt(image / "packages.desc-alt")
    extra_libs = sorted(p for p in owner if SHLIB_RE.match(p))
    extra_pkgs = {"%s-%s" % (n, v) for n, v in mb.items() if ma.get(n) != v}
    res = Result()
    for n in sorted(set(ma) - set(mb)):
        res.add(UNEXPLAINED, "stageA 的镜像里有、仓库镜像里没有的包", "%s %s" % (n, ma[n]))
    for n in sorted(set(ma) & set(mb)):
        if ma[n] != mb[n]:
            res.add(UNEXPLAINED, "两边版本不同的包", "%s：stageA %s，仓库镜像 %s" % (n, ma[n], mb[n]))
    for n in sorted(set(mb) - set(ma)):
        res.add(EXPECTED, "多出的包（[psl] 的包和它们带进来的依赖）", "%s %s" % (n, mb[n]))

    # 时间戳：两边各自应该只有一个值（SOURCE_DATE_EPOCH）
    ta, tb = {e[4] for e in a.values()}, {e[4] for e in b.values()}
    if len(tb) != 1:
        res.add(UNEXPLAINED, "仓库镜像里的 mtime 不止一个值", "%d 个不同的值" % len(tb))
    elif ta != tb:
        res.add(EXPECTED if len(ta) == 1 else UNEXPLAINED, "两边的 SOURCE_DATE_EPOCH 不同（已装的包里最新的构建时间）",
                "stageA %s，仓库镜像 %s" % (sorted(ta)[:3], sorted(tb)))

    stale_stage = "image_seq" not in ia and "image_seq" in ib      # stageA 的镜像是旧 mkrootfs.sh 建的
    for p in sorted(set(a) - set(b)):
        res.add(UNEXPLAINED, "stageA 的镜像里有、仓库镜像里没有的路径", p)
    for p in sorted(set(b) - set(a)):
        if p.startswith(LOCAL_DB):
            pkg = p[len(LOCAL_DB):].split("/", 1)[0]
            if pkg in extra_pkgs:
                res.add(EXPECTED, "pacman 本地库里多出的包的记录（desc、files、mtree、install）", p)
            else:
                res.add(UNEXPLAINED, "pacman 本地库里多出的路径", p)
        elif p in owner:
            res.add(EXPECTED, "%s 的文件" % owner[p], p)
        elif p in TMPFILES_DIRS:
            res.add(EXPECTED, "装包时 tmpfiles hook 按 psl-filesystem 的 tmpfiles.d 建的目录（设备上首次启动也会建）", p)
        else:
            res.add(UNEXPLAINED, "仓库镜像里多出、不属于多出的包的路径", p)

    for p in sorted(set(a) & set(b)):
        x, y = a[p], b[p]
        isdir = x[0].startswith("d") and y[0].startswith("d")
        meta_same = (x[0], x[1], x[2], x[5]) == (y[0], y[1], y[2], y[5])
        content_same = isdir or (x[3] == y[3] and sa.get(p) == sb.get(p))
        if meta_same and content_same:
            continue
        if not meta_same:
            if (x[0], x[5]) == (y[0], y[5]):
                res.add(OPEN, "动态分配的系统用户的 UID/GID 不同（取决于事务里包的先后；--meta-order 时出现）",
                        "%s：stageA %s:%s，仓库镜像 %s:%s" % (p, x[1], x[2], y[1], y[2]))
            else:
                res.add(UNEXPLAINED, "类型、权限或链接目标不同", "%s：stageA %s %s，仓库镜像 %s %s" % (p, x[0], x[5], y[0], y[5]))
            if content_same:
                continue
        if p == "./etc/pacman.conf":
            conf = image / "etc-pacman.conf"
            if not conf.is_file():
                res.add(UNEXPLAINED, "/etc/pacman.conf 不同，而且输出目录里没有 etc-pacman.conf，没法核对差别", p)
            elif sha256_file(conf) != sb.get(p):
                res.add(UNEXPLAINED, "输出目录里的 etc-pacman.conf 不是镜像里的 /etc/pacman.conf", p)
            else:
                base, removed = strip_psl_block(conf.read_text(encoding="utf-8", errors="surrogateescape"))
                if base is None:
                    res.add(UNEXPLAINED, "/etc/pacman.conf：%s" % removed[0], p)
                elif hashlib.sha256(base.encode("utf-8", "surrogateescape")).hexdigest() == sa.get(p):
                    res.add(EXPECTED, "/etc/pacman.conf：只多了%s，其余与 stageA 逐字节相同" % "、".join(removed), p)
                else:
                    res.add(UNEXPLAINED, "/etc/pacman.conf：去掉%s之后仍与 stageA 的不同" % "、".join(removed), p)
        elif p == "./etc/ld.so.cache":
            if extra_libs:
                res.add(EXPECTED, "/etc/ld.so.cache（多出的包带了 %d 个共享库，例如 %s）" % (len(extra_libs), extra_libs[0][1:]), p)
            else:
                res.add(UNEXPLAINED, "/etc/ld.so.cache 不同，但多出的包没有带共享库", p)
        elif p in ACCOUNT_FILES:
            res.add(OPEN, "动态分配的系统用户的 UID/GID 不同（取决于事务里包的先后；--meta-order 时出现）", p)
        elif p.startswith(LOCAL_DB) and p.endswith("/desc"):
            alt = desc_alt.get(p[len(LOCAL_DB):].split("/", 1)[0])
            if alt and sb.get(p) in alt and sa.get(p) in alt:
                res.add(EXPECTED, "pacman 本地库的 desc：只有安装原因（%REASON%）不同（--meta-order 时 packages.txt 的包是作为依赖装的）", p)
            elif not alt:
                res.add(UNEXPLAINED, "pacman 本地库的 desc 不同，而且没有 packages.desc-alt 可以核对", p)
            else:
                res.add(UNEXPLAINED, "pacman 本地库的 desc：不只是安装原因不同", p)
        elif p == "./usr/lib/psl/image-info" and stale_stage:
            res.add(STALE, "stageA 的镜像是旧的 mkrootfs.sh 建的（image-info 没有 IMAGE_SEQ、MIN_INITRAMFS_API）", p)
        elif overlay is not None and sha256_file(overlay / p[2:]) is not None:
            now = sha256_file(overlay / p[2:])
            if now == sb.get(p) and now != sa.get(p):
                res.add(STALE, "stageA 的镜像比它的 overlay 旧（仓库镜像里的 = overlay 现在的内容）", p)
            else:
                res.add(UNEXPLAINED, "overlay 的文件：仓库镜像里的内容与 overlay 现在的不同", p)
        else:
            res.add(UNEXPLAINED, "内容不同", p)
    summary = {
        "stage_paths": len(a), "image_paths": len(b), "common": len(set(a) & set(b)),
        "only_stage": len(set(a) - set(b)), "only_image": len(set(b) - set(a)),
        "stage_packages": len(ma), "image_packages": len(mb),
        "stage_built_at": ia.get("built_at"), "image_built_at": ib.get("built_at"),
        "install_order": ib.get("install_order"),
    }
    return res, summary


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="仓库镜像与 stageA 镜像的文件树比较")
    ap.add_argument("stage", help="stageA 的 out/rootfs 目录")
    ap.add_argument("image", help="从仓库构建的镜像目录（out/image）")
    ap.add_argument("--overlay", help="stageA/rootfs/overlay：用来判断“stageA 的镜像比 overlay 旧”")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--examples", type=int, default=6, metavar="N", help="每一类列出几个例子（默认 6；0 = 全部）")
    args = ap.parse_args(argv)
    stage, image = Path(args.stage), Path(args.image)
    for need in (stage / "tree.list", image / "tree.list"):
        if not need.is_file():
            print("缺少 %s" % need.name, file=sys.stderr)
            return 2
    res, summary = compare(stage, image, Path(args.overlay) if args.overlay else None)
    if args.json:
        print(json.dumps({"summary": summary,
                          "classes": [{"kind": k, "title": t, "count": len(v), "items": v}
                                      for (k, t), v in res.classes.items()]}, ensure_ascii=False, indent=2))
    else:
        print("路径：stageA %(stage_paths)d，仓库镜像 %(image_paths)d，共有 %(common)d，只在 stageA %(only_stage)d，"
              "只在仓库镜像 %(only_image)d；包：stageA %(stage_packages)d，仓库镜像 %(image_packages)d；"
              "事务顺序 %(install_order)s" % summary)
        for kind in (EXPECTED, STALE, OPEN, UNEXPLAINED):
            for (k, title), items in res.classes.items():
                if k != kind:
                    continue
                print("[%s] %s：%d" % (kind, title, len(items)))
                shown = items if args.examples == 0 else items[:args.examples]
                for it in shown:
                    print("    " + it)
                if len(shown) < len(items):
                    print("    …（还有 %d 个）" % (len(items) - len(shown)))
        print("合计：预期 %d，陈旧 %d，未解决 %d，没有解释 %d" % (
            res.count(EXPECTED), res.count(STALE), res.count(OPEN), res.count(UNEXPLAINED)))
    return 1 if res.count(UNEXPLAINED) else 0


if __name__ == "__main__":
    sys.exit(main())
