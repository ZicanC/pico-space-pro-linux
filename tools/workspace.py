#!/usr/bin/env python3
"""Prepare the flat Docker build tree from this checkout. Never import into Git."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BUILD = Path(os.environ.get("PSL_BUILD_DIR", ROOT.parent / "pico-space-linux-build.nosync")).expanduser().resolve()
WORK = BUILD / "work"
DATA = ROOT.parent / "pico-space-linux-data.nosync"
MODULES = {
    "stages/stageA": "stageA", "stages/stageB": "stageb-qemu",
    "stages/hybris": "hybris", "research/reverse-engineering": "re",
    "monado/pico-swan": "monado-pico", "lib/pico-copro": "pico-copro",
    "compositor": "compositor", "devtools": "devtools", "desktop": "desktop",
    "simulator": "simulator",
}


def sources():
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
         "--", *MODULES], cwd=ROOT)
    for raw in names.split(b"\0"):
        if not raw:
            continue
        name = os.fsdecode(raw)
        for prefix, module in MODULES.items():
            if name.startswith(prefix + "/"):
                rel = Path(name[len(prefix)+1:])
                if rel.parts[0] in ("logs", "out", "cache") or "build-psl" in rel.parts:
                    break
                src = ROOT / name
                if src.is_symlink() or src.is_file():
                    yield str(Path(module) / rel), src
                break


def digest(path):
    if path.is_symlink():
        return "link:" + os.readlink(path)
    if not path.exists():
        return None
    if not path.is_file():
        raise SystemExit(f"目标不是文件 {path}")
    return str(path.stat().st_mode & 0o111) + ":" + hashlib.sha256(path.read_bytes()).hexdigest()


def link_inputs():
    # Only attach private inputs to the default local workspace.
    if BUILD != ROOT.parent / "pico-space-linux-build.nosync":
        return
    items = {"tools": DATA / "tools", "firmware": DATA / "firmware",
             "kernel": DATA / "legacy/kernel", "official": DATA / "official",
             "casefs.sparseimage": DATA / "casefs.sparseimage"}
    for version in (DATA / "extracted").glob("*-b[0-9]*"):
        if version.is_dir():
            items[version.name] = version
    for name, target in items.items():
        link = WORK / name
        if target.exists() and not os.path.lexists(link):
            link.symlink_to(os.path.relpath(target, WORK))


def prepare(check):
    state = BUILD / ".sources.json"
    old = json.loads(state.read_text()) if state.exists() else {}
    if old and old["root"] != str(ROOT):
        raise SystemExit("构建目录属于其他检出，请指定单独的 PSL_BUILD_DIR")
    previous = old.get("files", {})
    inputs = dict(sources())
    current = {}
    changes = []
    for name in sorted(set(inputs) | set(previous)):
        dst = WORK / name
        if ".." in Path(name).parts or Path(name).is_absolute() or dst.parent.resolve() != dst.parent:
            raise SystemExit(f"拒绝越界或经链接写入 {dst}")
        actual = digest(dst)
        wanted = digest(inputs[name]) if name in inputs else None
        if wanted is not None:
            current[name] = wanted
        if actual == wanted:
            continue
        if actual is not None and actual != previous.get(name):
            raise SystemExit(f"构建副本有独立修改，已停止，请先比对 {dst}")
        changes.append(name)
    print(f"{len(current)} 个源文件，{len(changes)} 项待更新，构建目录 {WORK}", flush=True, file=sys.stderr)
    if check:
        if changes:
            print(*changes[:20], sep="\n")
            raise SystemExit(1)
        return
    WORK.mkdir(exist_ok=True)
    link_inputs()
    for name in changes:
        dst = WORK / name
        if name not in current:
            # Only obsolete files matching the last generated digest reach here.
            dst.unlink()
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
            staged = Path(tmp) / "source"
            shutil.copy2(inputs[name], staged, follow_symlinks=False)
            staged.replace(dst)
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps({"root": str(ROOT), "files": current}, ensure_ascii=False))
    tmp.replace(state)


def main(args):
    if not args or args[0] not in ("check", "prepare", "run", "psl"):
        print("tools/workspace.py check | prepare | run <模块/脚本> [参数...] | psl [参数...]")
        return 0 if args == ["--help"] else 2
    if BUILD == ROOT or ROOT in BUILD.parents or WORK.is_symlink():
        raise SystemExit("构建目录须在仓库外，work 不能是链接")
    BUILD.mkdir(parents=True, exist_ok=True)
    with (BUILD / ".prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prepare(args[0] == "check")
    if args[0] in ("check", "prepare"):
        return 0
    cmd = ["devtools/bin/psl", *args[1:]] if args[0] == "psl" else args[1:]
    parts = Path(cmd[0]).parts if cmd else ()
    if not parts or parts[0] not in MODULES.values() or ".." in parts:
        raise SystemExit("请指定构建目录下的模块/脚本，例如 stageb-qemu/run-all.sh --list")
    os.environ.update(PSL_WORK=str(WORK), WORK=str(WORK), PSL_ARCHIVE_REPO=str(ROOT))
    if args[0] == "run":
        os.chdir(WORK)
    os.execv(str(WORK / cmd[0]), cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
