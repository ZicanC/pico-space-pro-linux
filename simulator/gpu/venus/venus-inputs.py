#!/usr/bin/env python3
"""M5.10 Venus: pinned inputs (host.lock) and strict input stamps for build-host.sh, mesa-build.py and the Venus QEMU.

    simulator/gpu/venus/venus-inputs.py lock-verify host|mesa       # this machine against host.lock (exit 1: reasons)
    simulator/gpu/venus/venus-inputs.py update-lock host|mesa|all   # rewrite host.lock from this machine (explicit only)
    simulator/gpu/venus/venus-inputs.py fetch host|mesa             # pinned downloads/clones into WORK, checked
    simulator/gpu/venus/venus-inputs.py host-check                  # exit 0: up to date, 1: build, 4: machine differs from host.lock
    simulator/gpu/venus/venus-inputs.py host-inputs                 # build-host.sh records these before it builds
    simulator/gpu/venus/venus-inputs.py host-stamp <record>         # after a successful build: HOST-BUILD-INPUTS.txt
    simulator/gpu/venus/venus-inputs.py qemu [--check] [--jobs N]   # build-vivian-qemu.py + the virglrenderer it links
    simulator/gpu/venus/venus-inputs.py src-ok virgl                # exit 0: virglrenderer tree = locked commit + patches
    simulator/gpu/venus/venus-inputs.py src-ok qemu <patch-sum>     # exit 0: QEMU tree = what src-mark recorded
    simulator/gpu/venus/venus-inputs.py src-mark qemu <patch-sum>   # build-host.sh, right after extract + patch

host.lock (next to this file) holds one entry per line, "<kind> <name> <fields...>":
  tool  clang|macos-sdk  <text>              Xcode command line tools (clang --version, xcrun --show-sdk-version)
  brew  <formula> <version> <keg digest>     a Homebrew keg as installed (tree digest below)
  git   <name> <commit> <url>                fetched over the network, checked by commit
  file  <file> <sha256> <url>                downloaded into WORK/gpu/venus/src/dl/, checked by sha256
  wheel <file> <sha256> <url>                same, WORK/gpu/venus/src/dl/wheels/
Scope: tool, brew, git virglrenderer are the host backend's (build-host.sh); file, git venus-protocol are the guest
Mesa job's (mesa-build.py, mesa-job.sh); wheels are both (the venv build-host.sh's virglrenderer codegen runs in, and
the pure-Python pylib the Builder VM job imports).
Keg digest: sha256 over "F <path> <x|-> <sha256>" / "L <path> <target>" lines of every file and symlink in the keg,
sorted by path, without INSTALL_RECEIPT.json, sbom.spdx.json (install time) and __pycache__/*.pyc (written at run time).
update-lock keeps git commits and file/wheel names (edit those by hand to move a pin) and recomputes everything else:
tool texts, the brew list (the fixed BREW_BASE plus every Homebrew formula the products link, recursively, plus the
interpreters of the build tools) with versions and digests, and sha256 of files and wheels. A file/wheel whose cached
copy still has the locked sha256 is kept; otherwise the URL's last part must be the entry's name (a renamed entry needs
its URL changed too; wheels may use URL "-"), wheels are checked against PyPI's sha256 and files are downloaded again.
The tool and brew lines describe this machine: --update-lock is a per-machine step, its result is not for committing
unless the lock is meant to move for everyone.

Stamps (like kernel-build.py's BUILD-INPUTS.txt): one line per input ("<sha256>  <path>", "missing  <path>", lock
entries verbatim, the content digests of the source trees, the venv and the python, ...), then "out <sha256>  <path>"
per product. Removed before a build, written only after it
succeeded, with the inputs taken before the build and compared again after it. --check: any input or product line
added, removed or changed means "rebuild"; nothing is rebuilt or rewritten when everything matches.
"""
import argparse
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
LOCK = HERE / "host.lock"
BREW = Path(os.environ.get("PSL_BREW_PREFIX", "/opt/homebrew"))
QEMU_PY = os.environ.get("PSL_QEMU_PYTHON", "/opt/homebrew/bin/python3.14")
# what build-host.sh's header asks to brew install, plus the python that runs QEMU's configure and the venv
BREW_BASE = ("dtc", "glib", "libepoxy", "libslirp", "meson", "molten-vk", "ninja", "pixman", "pkgconf",
             "python-setuptools", "python@3.14", "vulkan-headers", "vulkan-loader", "vulkan-tools")
BREW_TOOLS = ("meson",)                       # build tools whose interpreter (shebang) is an input too
KEG_SKIP = ("INSTALL_RECEIPT.json", "sbom.spdx.json")
HOST_STAMP = "HOST-BUILD-INPUTS.txt"
MESA_V = "26.3.1"
VP_DIR = "gpu/venus/src/venus-protocol-1.1.3"  # the directory name Mesa's subprojects/venus-protocol.wrap expects
PYLIB_PACKAGES = ("mako", "markupsafe", "yaml", "packaging")  # what mesa-job.sh imports (markupsafe: mako's)
PYLIB_MARK = ".psl-pylib"
VENV_MARK = ".psl-venv"
QEMU_SIDE = "VIVIAN-QEMU-VIRGL.txt"
QEMU_OUT = "qemu-system-aarch64-vivian"


def find_work() -> Path:
    for c in ([Path(os.environ["PSL_WORK"])] if os.environ.get("PSL_WORK") else []) + [
            HERE.parents[2],                                                   # build copy: WORK/simulator/gpu/venus
            HERE.parents[3] / "pico-space-linux-build.nosync" / "work"]:       # checkout
        if (c / "stageb-qemu" / "out").is_dir():
            return c.resolve()
    sys.exit("找不到构建目录（设 PSL_WORK）")


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def file_line(p: Path, rel: str) -> str:
    return "%s  %s" % (sha(p) if p.is_file() else "missing", rel)


# ---------------------------------------------------------------- host.lock

class Entry(NamedTuple):
    kind: str
    name: str
    fields: Tuple[str, ...]

    def line(self) -> str:
        return " ".join((self.kind, self.name) + self.fields)


def parse_lock(text: str) -> List[Entry]:
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split()
        if parts[0] == "tool":                    # tool <name> <free text>
            out.append(Entry("tool", parts[1], (ln.split(None, 2)[2] if len(parts) > 2 else "",)))
        else:
            out.append(Entry(parts[0], parts[1], tuple(parts[2:])))
    return out


def read_lock(path: Path = LOCK) -> List[Entry]:
    if not path.is_file():
        sys.exit("没有 %s" % path)
    return parse_lock(path.read_text())


def scope(e: Entry) -> str:
    if e.kind == "wheel":
        return "both"
    if e.kind in ("file",) or (e.kind == "git" and e.name != "virglrenderer"):
        return "mesa"
    return "host"


def entries_for(entries: Sequence[Entry], which: str) -> List[Entry]:
    return [e for e in entries if scope(e) in (which, "both")]


def get(entries: Sequence[Entry], kind: str, name: str) -> Optional[Entry]:
    return next((e for e in entries if e.kind == kind and e.name == name), None)


KIND_ORDER = ("tool", "git", "file", "wheel", "brew")


def format_lock(header: str, entries: Iterable[Entry]) -> str:
    es = sorted(entries, key=lambda e: (KIND_ORDER.index(e.kind) if e.kind in KIND_ORDER else 99, e.name))
    return header + "".join(e.line() + "\n" for e in es)


def lock_header(path: Path = LOCK) -> str:
    """The comment block at the top of host.lock (kept by update-lock)."""
    lines = []
    for ln in (path.read_text().splitlines() if path.is_file() else []):
        if ln.startswith("#") or not ln.strip():
            lines.append(ln + "\n")
        else:
            break
    return "".join(lines)


# ---------------------------------------------------------------- machine state (tests replace these)

def keg(formula: str) -> Optional[Path]:
    p = BREW / "opt" / formula
    return p.resolve() if p.exists() else None


def tree_lines(root: Path, skip_top: Sequence[str] = (), skip_names: Sequence[str] = ()) -> List[str]:
    """'F <rel> <x|-> <sha256>' / 'L <rel> <target>' for every file/symlink under root, sorted; no __pycache__/.pyc."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        links = [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]     # recorded, not descended
        dirnames[:] = [d for d in dirnames if d != "__pycache__" and d not in links]
        for n in filenames + links:
            p = Path(dirpath) / n
            rel = p.relative_to(root).as_posix()
            if rel in skip_top or n in skip_names or n.endswith(".pyc"):
                continue
            if p.is_symlink():
                out.append("L %s %s" % (rel, os.readlink(p)))
            elif p.is_file():
                out.append("F %s %s %s" % (rel, "x" if os.access(p, os.X_OK) else "-", sha(p)))
    return sorted(out, key=lambda s: s.split(" ", 2)[1])


def tree_digest(root: Path, skip_top: Sequence[str] = (), skip_dirs: Sequence[str] = (),
                cache: Optional[Path] = None) -> str:
    """sha256 over the same lines as tree_lines (content of every file, exec bit, symlink targets). With cache: a file
    whose size, mtime, ctime and inode are the ones cached keeps its cached sha256 (a large tree such as the QEMU
    sources then costs one lstat per file; any write changes ctime)."""
    old: Dict[str, list] = {}
    if cache is not None and cache.is_file():
        try:
            old = json.loads(cache.read_text())
        except ValueError:
            old = {}
    new: Dict[str, list] = {}
    lines = []
    for dirpath, dirnames, filenames in os.walk(root):
        links = [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]
        dirnames[:] = [d for d in dirnames if d != "__pycache__" and d not in links and d not in skip_dirs]
        for n in filenames + links:
            p = os.path.join(dirpath, n)
            rel = Path(p).relative_to(root).as_posix()
            if rel in skip_top or n.endswith(".pyc"):
                continue
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                lines.append((rel, "L %s %s" % (rel, os.readlink(p))))
            elif stat.S_ISREG(st.st_mode):
                key = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino]
                c = old.get(rel)
                h = c[4] if c and c[:4] == key else sha(Path(p))
                new[rel] = key + [h]
                lines.append((rel, "F %s %s %s" % (rel, "x" if os.access(p, os.X_OK) else "-", h)))
    lines.sort()
    if cache is not None and new != old:
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(json.dumps(new, separators=(",", ":")))
        tmp.replace(cache)
    return hashlib.sha256("".join(l + "\n" for _, l in lines).encode()).hexdigest()


def keg_digest(k: Path) -> str:
    return hashlib.sha256("".join(l + "\n" for l in tree_lines(k, skip_top=KEG_SKIP)).encode()).hexdigest()


def tool_values() -> Dict[str, str]:
    def first(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True).stdout.strip().splitlines()[0]
        except (OSError, IndexError):
            return "missing"
    return {"clang": first(["clang", "--version"]), "macos-sdk": first(["xcrun", "--show-sdk-version"])}


def linked_formulas(binaries: Iterable[Path]) -> List[str]:
    """Homebrew formulas the binaries link (otool -L), recursively."""
    seen, todo, libs = set(), [Path(b) for b in binaries if Path(b).is_file()], set()
    pat = re.compile(r"^\s*(%s/(?:opt|Cellar)/([^/]+)/\S+)" % re.escape(str(BREW)))
    while todo:
        b = todo.pop()
        try:
            out = subprocess.run(["otool", "-L", str(b)], capture_output=True, text=True).stdout
        except OSError:
            continue
        for ln in out.splitlines()[1:]:
            m = pat.match(ln)
            if m and m.group(1) not in libs:
                libs.add(m.group(1))
                seen.add(m.group(2))
                todo.append(Path(m.group(1)))
    return sorted(seen)


def interpreter_formulas(tools: Iterable[str]) -> List[str]:
    out = set()
    for t in tools:
        b = BREW / "bin" / t
        try:
            first = b.resolve().read_bytes()[:200].split(b"\n")[0].decode()
        except OSError:
            continue
        m = re.match(r"#!%s/(?:opt|Cellar)/([^/]+)/" % re.escape(str(BREW)), first)
        if m:
            out.add(m.group(1))
    return sorted(out)


# ---------------------------------------------------------------- verification against the lock

def verify_host(entries: Sequence[Entry]) -> List[str]:
    """Why this machine's host inputs are not the locked ones ([] = they are)."""
    why = []
    if not get(entries, "git", "virglrenderer"):
        why.append("host.lock 里没有 git virglrenderer")
    brews = [e for e in entries if e.kind == "brew"]
    if not brews:
        why.append("host.lock 里没有 brew 条目（build-host.sh --update-lock）")
    tv = tool_values()
    for e in entries:
        if e.kind == "tool":
            if tv.get(e.name) != e.fields[0]:
                why.append("%s 是 '%s'，host.lock 是 '%s'" % (e.name, tv.get(e.name, "missing"), e.fields[0]))
        elif e.kind == "brew":
            if len(e.fields) != 2:
                why.append("host.lock 的 brew %s 格式不对" % e.name)
                continue
            k = keg(e.name)
            if k is None:
                why.append("Homebrew 没有装 %s（host.lock：%s）" % (e.name, e.fields[0]))
            elif k.name != e.fields[0]:
                why.append("Homebrew 的 %s 是 %s，host.lock 是 %s" % (e.name, k.name, e.fields[0]))
            elif keg_digest(k) != e.fields[1]:
                why.append("Homebrew 的 %s %s 的文件和 host.lock 记的不同（重装过或被改过）" % (e.name, k.name))
    return why


def pylib_digest(root: Path) -> str:
    """Same as mesa-job.sh: sha256 of `find . -type f ! -name .psl-pylib ! -path '*/__pycache__/*' | sort | sha256sum`."""
    lines = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for n in filenames:
            p = Path(dirpath) / n
            if n == PYLIB_MARK and Path(dirpath) == root:
                continue
            if p.is_file() and not p.is_symlink():
                lines.append(("./" + p.relative_to(root).as_posix(), sha(p)))
    lines.sort(key=lambda t: t[0].encode())
    return hashlib.sha256("".join("%s  %s\n" % (h, r) for r, h in lines).encode()).hexdigest()


def symlinks(root: Path) -> List[str]:
    """Symlinks under root (pylib must have none: the digests here and in mesa-job.sh cover regular files only)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            if os.path.islink(os.path.join(dirpath, n)):
                out.append(Path(dirpath, n).relative_to(root).as_posix())
    return sorted(out)


def wheel_marks(entries: Sequence[Entry]) -> List[str]:
    return ["wheel %s %s" % (e.name, e.fields[0]) for e in entries if e.kind == "wheel"]


def verify_mesa(work: Path, entries: Sequence[Entry]) -> List[str]:
    """Why the guest Mesa job's cached inputs are not the locked ones or are not there yet ([] = all present, locked)."""
    why = []
    f = get(entries, "file", "mesa-%s.tar.xz" % MESA_V)
    g = get(entries, "git", "venus-protocol")
    if not f:
        why.append("host.lock 里没有 file mesa-%s.tar.xz" % MESA_V)
    else:
        tb = work / "gpu/venus/src/dl" / f.name
        if not tb.is_file():
            why.append("还没有 %s（mesa-build.py 会按 host.lock 下载）" % tb.relative_to(work))
        elif sha(tb) != f.fields[0]:
            why.append("%s 的 sha256 和 host.lock 不同" % tb.relative_to(work))
    if not g:
        why.append("host.lock 里没有 git venus-protocol")
    else:
        head, clean = git_state(work / VP_DIR)
        if head is None:
            why.append("还没有 %s（mesa-build.py 会按 host.lock 取）" % VP_DIR)
        elif head != g.fields[0] or not clean:
            why.append("%s 是 %s%s，host.lock 是 %s" % (VP_DIR, head, "" if clean else "（有改动）", g.fields[0]))
    pl = work / "gpu/venus/pylib"
    mark = pl / PYLIB_MARK
    if not mark.is_file():
        why.append("gpu/venus/pylib 不是按 host.lock 的 wheel 做的（没有 %s）" % PYLIB_MARK)
    else:
        have = mark.read_text().splitlines()
        if [l for l in have if l.startswith("wheel ")] != wheel_marks(entries):
            why.append("gpu/venus/pylib 的 wheel 和 host.lock 不同")
        if "tree %s" % pylib_digest(pl) not in have:
            why.append("gpu/venus/pylib 的文件被改过")
        links = symlinks(pl)
        if links:
            why.append("gpu/venus/pylib 里有符号链接（不是 wheel 做出来的）：%s" % "、".join(links[:5]))
    return why


def git_state(d: Path) -> Tuple[Optional[str], bool]:
    if not (d / ".git").exists():
        return None, False
    def git(*a):
        return subprocess.run(["git", "-c", "safe.directory=*", "-C", str(d)] + list(a), capture_output=True,
                              text=True)
    r = git("rev-parse", "HEAD")
    if r.returncode:
        return None, False
    # --ignored: files .gitignore hides (build/, __pycache__ ...) count too, mesa-job.sh copies the whole tree
    return r.stdout.strip(), not git("status", "--porcelain", "--ignored").stdout.strip()


# ---------------------------------------------------------------- fetching (network only here, every byte checked)

def download(url: str, dest: Path, want: Optional[str]) -> str:
    """Download url to dest (atomically) and return its sha256; refuse (no file left) when it is not want."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    print("下载 %s" % url, flush=True)
    r = subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(tmp), url])
    if r.returncode:
        tmp.unlink(missing_ok=True)
        sys.exit("下载失败：%s" % url)
    got = sha(tmp)
    if want and got != want:
        tmp.unlink()
        sys.exit("%s 的 sha256 是 %s，host.lock 是 %s：不用" % (url, got, want))
    tmp.replace(dest)
    return got


def ensure_file(dest: Path, e: Entry) -> None:
    want, url = e.fields[0], e.fields[1]
    if dest.is_file():
        got = sha(dest)
        if got != want:
            sys.exit("%s 的 sha256 是 %s，host.lock 是 %s（删掉它重新下载，或 --update-lock 接受它）" % (dest, got, want))
        return
    download(url, dest, want)


def wheel_dir(work: Path) -> Path:
    return work / "gpu/venus/src/dl/wheels"


def ensure_wheels(work: Path, entries: Sequence[Entry]) -> List[Path]:
    out = []
    for e in entries:
        if e.kind == "wheel":
            ensure_file(wheel_dir(work) / e.name, e)
            out.append(wheel_dir(work) / e.name)
    if not out:
        sys.exit("host.lock 里没有 wheel 条目")
    return out


def ensure_git(d: Path, commit: str, url: str) -> bool:
    """Check out commit (shallow fetch when needed). True if the work tree was (re)checked out."""
    def git(*a, check=True):
        return subprocess.run(["git", "-C", str(d)] + list(a), check=check, capture_output=True, text=True)
    if not (d / ".git").exists():
        d.mkdir(parents=True, exist_ok=True)
        git("init", "-q")
        git("remote", "add", "origin", url)
    head = git("rev-parse", "HEAD", check=False).stdout.strip()
    if head == commit:
        return False
    print("取 %s %s" % (url, commit), flush=True)
    if git("cat-file", "-e", commit + "^{commit}", check=False).returncode:
        git("fetch", "-q", "--depth", "1", "origin", commit)
    git("checkout", "-q", "-f", commit)
    if git("rev-parse", "HEAD").stdout.strip() != commit:
        sys.exit("%s 取出来不是 %s" % (d, commit))
    return True


def set_aside(d: Path, mark: str, digest: Callable[[Path], str]) -> None:
    """Make room for a rebuilt directory: one this script made and nobody changed since (mark present, its "tree"
    line is digest(d)) is removed; anything else is kept as <name>.old-<time> (never delete what someone made or
    edited by hand)."""
    if not d.exists():
        return
    m = d / mark
    if m.is_file() and "tree %s" % digest(d) in m.read_text().splitlines():
        shutil.rmtree(d)
        return
    old = d.with_name("%s.old-%s" % (d.name, time.strftime("%Y%m%d-%H%M%S")))
    d.rename(old)
    print("原来的 %s 不是按 host.lock 做的或被改过，挪到 %s" % (d, old.name))


@functools.lru_cache(maxsize=None)
def python_line(py: str) -> str:
    """'python <path> <version>' of the interpreter QEMU's configure and the venv use (PSL_QEMU_PYTHON)."""
    try:
        ver = subprocess.run([py, "--version"], capture_output=True, text=True).stdout.strip() or "missing"
    except OSError:
        ver = "missing"
    return "python %s %s" % (py, ver)


def venv_mark(entries: Sequence[Entry]) -> str:
    return python_line(QEMU_PY) + "\n" + "".join(l + "\n" for l in wheel_marks(entries))


def venv_tree(v: Path) -> str:
    return tree_digest(v, skip_top=(VENV_MARK,))


def ensure_venv(work: Path, entries: Sequence[Entry]) -> Path:
    """WORK/gpu/venus/venv: QEMU_PY's venv with exactly the locked wheels (no index, no dependencies resolved).
    .psl-venv: the python and wheel lines, then "tree <digest>" of the venv's files; a venv whose files are no longer
    that digest (edited, or made before the digest was recorded) is set aside and made again."""
    wheels = ensure_wheels(work, entries)
    v = work / "gpu/venus/venv"
    want = venv_mark(entries)
    m = v / VENV_MARK
    if m.is_file() and (v / "bin/python3").exists():
        have = m.read_text().splitlines()
        if [l for l in have if not l.startswith("tree ")] == want.splitlines() and "tree %s" % venv_tree(v) in have:
            return v
    print("建 venv（%s，host.lock 的 wheel）" % QEMU_PY, flush=True)
    set_aside(v, VENV_MARK, venv_tree)
    subprocess.run([QEMU_PY, "-m", "venv", str(v)], check=True)
    subprocess.run([str(v / "bin/python3"), "-m", "pip", "-q", "install", "--no-index", "--no-deps",
                    "--no-cache-dir", "--disable-pip-version-check"] + [str(w) for w in wheels], check=True)
    m.write_text(want + "tree %s\n" % venv_tree(v))
    return v


def build_pylib(wheels: Sequence[Path], dest: Path) -> None:
    """Pure-Python parts of the wheels' PYLIB_PACKAGES (no compiled extensions: the Builder VM is Linux)."""
    dest.mkdir(parents=True)
    for w in wheels:
        with zipfile.ZipFile(w) as z:
            for n in z.namelist():
                top = n.split("/", 1)[0]
                if top not in PYLIB_PACKAGES or n.endswith("/") or re.search(r"\.(so|dylib|pyd)$", n) \
                        or "/__pycache__/" in n:
                    continue
                p = dest / n
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(z.read(n))
    missing = [m for m in PYLIB_PACKAGES if not (dest / m / "__init__.py").is_file()]
    if missing:
        sys.exit("host.lock 的 wheel 里没有 %s" % "、".join(missing))


def ensure_pylib(work: Path, entries: Sequence[Entry]) -> None:
    wheels = ensure_wheels(work, entries)
    pl = work / "gpu/venus/pylib"
    tmp = Path(tempfile.mkdtemp(prefix=".pylib-", dir=str(pl.parent)))
    try:
        build_pylib(wheels, tmp / "pylib")
        digest = pylib_digest(tmp / "pylib")
        mark = "".join(l + "\n" for l in wheel_marks(entries)) + "tree %s\n" % digest
        if pl.is_dir() and pylib_digest(pl) == digest and not symlinks(pl):
            if not (pl / PYLIB_MARK).is_file() or (pl / PYLIB_MARK).read_text() != mark:
                (pl / PYLIB_MARK).write_text(mark)          # same files as the wheels give: just record that
            return
        print("重做 gpu/venus/pylib（host.lock 的 wheel）", flush=True)
        set_aside(pl, PYLIB_MARK, lambda d: "symlinks" if symlinks(d) else pylib_digest(d))
        (tmp / "pylib" / PYLIB_MARK).write_text(mark)
        (tmp / "pylib").rename(pl)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch(work: Path, which: str, entries: Sequence[Entry]) -> None:
    if which == "host":
        ensure_venv(work, entries)
        g = get(entries, "git", "virglrenderer")
        v = work / "gpu/venus/src/virglrenderer-main"
        if ensure_git(v, g.fields[0], g.fields[1]):
            (v / ".psl-patches").unlink(missing_ok=True)    # build-host.sh applies the patches again
    else:
        f = get(entries, "file", "mesa-%s.tar.xz" % MESA_V)
        g = get(entries, "git", "venus-protocol")
        if not f or not g:
            sys.exit("host.lock 里缺 file mesa-%s.tar.xz 或 git venus-protocol" % MESA_V)
        ensure_file(work / "gpu/venus/src/dl" / f.name, f)
        d = work / VP_DIR
        ensure_git(d, g.fields[0], g.fields[1])
        head, clean = git_state(d)
        if not clean:
            sys.exit("%s 有本地改动（git -C %s status）" % (d, d))
        ensure_pylib(work, entries)


# ---------------------------------------------------------------- update-lock

def pypi_wheel(filename: str) -> Tuple[str, str]:
    name, version = filename.split("-")[:2]
    r = subprocess.run(["curl", "-fsSL", "--retry", "3", "https://pypi.org/pypi/%s/%s/json" % (name, version)],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit("PyPI 上查不到 %s %s" % (name, version))
    for u in json.loads(r.stdout)["urls"]:
        if u["filename"] == filename:
            return u["url"], u["digests"]["sha256"]
    sys.exit("PyPI 上 %s %s 没有 %s" % (name, version, filename))


def host_binaries(work: Path) -> List[Path]:
    g = work / "gpu/venus"
    return [g / "prefix/lib/libvirglrenderer.1.dylib", g / "prefix/libexec/virgl_render_server",
            g / "build/qemu/qemu-system-aarch64"]


def update_lock(work: Path, which: str, path: Path = LOCK) -> None:
    entries = read_lock(path)
    new = []
    def same_name(e: Entry, url: str) -> None:
        if url.rstrip("/").rsplit("/", 1)[-1] != e.name:
            sys.exit("host.lock 的 %s %s 的 URL 指向 %s：换了文件名就要一起换 URL（wheel 可以写 '-'，按 PyPI 查）"
                     % (e.kind, e.name, url))

    for e in entries:
        locked = e.fields[0] if e.fields else ""
        if e.kind == "wheel":
            url = e.fields[1] if len(e.fields) > 1 else "-"
            cached = wheel_dir(work) / e.name
            if url != "-" and cached.is_file() and sha(cached) == locked:
                new.append(e)                              # pin unchanged, cached copy is the locked one
                continue
            purl, digest = pypi_wheel(e.name)              # PyPI's sha256 for this file name, always
            if url == "-":
                url = purl
            same_name(e, url)
            if not (cached.is_file() and sha(cached) == digest):
                download(url, cached, digest)
            new.append(Entry("wheel", e.name, (digest, url)))
        elif e.kind == "file" and which in ("mesa", "all"):
            cached = work / "gpu/venus/src/dl" / e.name
            if cached.is_file() and sha(cached) == locked:
                new.append(e)
                continue
            same_name(e, e.fields[1])
            got = download(e.fields[1], cached, None)      # a new pin: fetch it again, never trust an old cache
            new.append(Entry("file", e.name, (got, e.fields[1])))
        elif e.kind in ("tool", "brew") and which in ("host", "all"):
            continue                                       # recomputed below
        else:
            new.append(e)
    if which in ("host", "all"):
        new += [Entry("tool", k, (v,)) for k, v in sorted(tool_values().items())]
        names = sorted(set(BREW_BASE) | set(linked_formulas(host_binaries(work))) | set(interpreter_formulas(BREW_TOOLS))
                       | {e.name for e in entries if e.kind == "brew" and keg(e.name) is not None})
        for n in names:
            k = keg(n)
            if k is None:
                sys.exit("Homebrew 没有装 %s（brew install %s）" % (n, n))
            new.append(Entry("brew", n, (k.name, keg_digest(k))))
    text = format_lock(lock_header(path), new)
    old = path.read_text()
    if text != old:
        path.write_text(text)
        oldl, newl = set(old.splitlines()), set(text.splitlines())
        for l in sorted(newl - oldl):
            if not l.startswith("#"):
                print("+ " + l)
        for l in sorted(oldl - newl):
            if not l.startswith("#"):
                print("- " + l)
        print("已重写 %s" % path)
    else:
        print("%s 没有变化" % path)


# ---------------------------------------------------------------- stamps

def stale(stamp: Path, want: Sequence[str], outputs: Sequence[str], work: Path) -> List[str]:
    """Why the products are not the ones built from the current inputs ([] = up to date)."""
    if not stamp.is_file():
        return ["没有 %s（还没有按记录构建过，或上次构建没有完成）" % stamp.relative_to(work)]
    have = stamp.read_text().splitlines()
    why = ["输入变了：%s" % l for l in want if l not in have]
    why += ["输入没了：%s" % l for l in have if l not in want and not l.startswith("out ")]
    why += ["产物不是记录里的那个：%s" % l[4:] for l in outputs if l not in have]
    why += ["产物没了：%s" % l[4:] for l in have if l.startswith("out ") and l not in outputs]
    return why


def write_stamp(stamp: Path, record: Sequence[str], outputs: Sequence[str]) -> None:
    tmp = stamp.with_name(stamp.name + ".tmp")
    tmp.write_text("\n".join(list(record) + list(outputs)) + "\n")
    tmp.replace(stamp)


def qemu_pin(work: Path, here: Path = HERE) -> Tuple[str, str]:
    for vf in (here.parents[2] / "stages/stageB/qemu/VERSION", work / "stageb-qemu/qemu/VERSION"):
        if vf.is_file():
            kv = dict(l.split("=", 1) for l in vf.read_text().splitlines() if "=" in l and not l.startswith("#"))
            return kv.get("QEMU_VERSION", "?"), kv.get("QEMU_SHA256", "?")
    return "missing", "missing"


VIRGL_SRC = "gpu/venus/src/virglrenderer-main"
SRC_SKIP = (".psl-patches", "subprojects/.wraplock")    # .wraplock: empty lock file meson creates at configure


def qemu_src(work: Path, version: str) -> str:
    return "gpu/venus/src/qemu-%s" % version


def qemu_src_digest(work: Path, version: str) -> str:
    """Content digest of the extracted, patched QEMU tree (78k files: cached by stat in gpu/venus/src/)."""
    rel = qemu_src(work, version)
    return tree_digest(work / rel, skip_top=SRC_SKIP, cache=work / "gpu/venus/src" / (".psl-tree-qemu-%s.json" % version))


def src_lines(work: Path, here: Path = HERE) -> List[str]:
    """What build-host.sh actually compiles: the content of both source trees (virglrenderer including the
    subprojects meson fetched into it, and files .gitignore hides), the venv the virglrenderer codegen runs in, and
    the python QEMU's configure and the venv use."""
    lines = []
    v = work / VIRGL_SRC
    if (v / ".git").exists():
        head = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(v), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip() or "missing"
        lines.append("src %s %s %s" % (VIRGL_SRC, head, tree_digest(v, skip_top=SRC_SKIP, skip_dirs=(".git",))))
    else:
        lines.append("src %s missing" % VIRGL_SRC)
    ver, _ = qemu_pin(work, here)
    q = work / qemu_src(work, ver)
    lines.append("src %s %s" % (qemu_src(work, ver), qemu_src_digest(work, ver) if q.is_dir() else "missing"))
    venv = work / "gpu/venus/venv"
    lines.append("venv %s" % (venv_tree(venv) if venv.is_dir() else "missing"))
    lines.append(python_line(QEMU_PY))
    return lines


def host_inputs(work: Path, entries: Sequence[Entry], here: Path = HERE) -> List[str]:
    lines = ["lock " + e.line() for e in entries_for(entries, "host")]
    files = ["build-host.sh"] + sorted("patches/" + p.name for p in (here / "patches").glob("virglrenderer-*.patch")) \
        + sorted("patches/" + p.name for p in (here / "patches").glob("qemu-*.patch")) + ["mtltrace/mtltrace.m"]
    lines += [file_line(here / f, "simulator/gpu/venus/" + f) for f in files]
    v, s = qemu_pin(work, here)
    lines.append("qemu-pin %s %s" % (v, s))
    tb = "stageb-qemu/cache/qemu/qemu-%s.tar.xz" % v
    lines.append(file_line(work / tb, tb))
    return lines + src_lines(work, here)


def virgl_src_ok(work: Path, here: Path = HERE) -> List[str]:
    """Why the virglrenderer tree is not exactly its HEAD (the locked commit) plus patches/virglrenderer-*.patch, as
    git sees it (tracked and untracked files; .gitignore'd ones are meson's subprojects and are in the stamp)."""
    v = work / VIRGL_SRC
    if not (v / ".git").exists():
        return ["没有 %s" % VIRGL_SRC]
    tmp = Path(tempfile.mkdtemp(prefix=".psl-index-", dir=str(v.parent)))
    try:
        def git(index: str, *a: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", "-c", "safe.directory=*", "-C", str(v)] + list(a), capture_output=True,
                                  text=True, env=dict(os.environ, GIT_INDEX_FILE=str(tmp / index)))
        for idx in ("want", "have"):
            if git(idx, "read-tree", "HEAD").returncode:
                return ["%s 读不出 HEAD" % VIRGL_SRC]
        for p in sorted((here / "patches").glob("virglrenderer-*.patch")):
            if git("want", "apply", "--cached", str(p)).returncode:
                return ["%s 打不上 %s" % (VIRGL_SRC, p.name)]
        git("have", "add", "-A", "--", ".", ":(exclude).psl-patches")
        want, have = git("want", "write-tree").stdout.strip(), git("have", "write-tree").stdout.strip()
        return [] if want and want == have else ["%s 不是 HEAD + patches/virglrenderer-*.patch（有别的改动）" % VIRGL_SRC]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def qemu_src_record(work: Path, patch_sum: str, here: Path = HERE) -> Tuple[Path, str]:
    ver, tsha = qemu_pin(work, here)
    return (work / "gpu/venus/src" / (".psl-src-qemu-%s" % ver),
            "tarball %s patches %s tree %s" % (tsha, patch_sum, qemu_src_digest(work, ver)))


def qemu_src_ok(work: Path, patch_sum: str, here: Path = HERE) -> List[str]:
    """Why the QEMU tree is not the one build-host.sh extracted from the pinned tarball and patched (src-mark)."""
    ver, _ = qemu_pin(work, here)
    if not (work / qemu_src(work, ver)).is_dir():
        return ["没有 %s" % qemu_src(work, ver)]
    rec, want = qemu_src_record(work, patch_sum, here)
    if not rec.is_file():
        return ["没有 %s（不知道这棵树是不是从压缩包解出来、打完补丁就没动过）" % rec.name]
    return [] if rec.read_text().strip() == want else ["%s 和解包、打补丁时记的不同（补丁、压缩包或文件变了）" % qemu_src(work, ver)]


HOST_REQUIRED = ("prefix/lib/libvirglrenderer.1.dylib", "prefix/libexec/virgl_render_server",
                 "prefix/lib/pkgconfig/virglrenderer.pc", "build/qemu/qemu-system-aarch64",
                 "mtltrace/libpslmtltrace.dylib")


def host_outputs(work: Path) -> List[str]:
    g = work / "gpu/venus"
    rels = list(HOST_REQUIRED) + sorted("prefix/include/virgl/" + p.name for p in (g / "prefix/include/virgl").glob("*")
                                        if p.is_file())
    if (g / "prefix/bin/virgl_test_server").is_file():
        rels.append("prefix/bin/virgl_test_server")
    return ["out " + file_line(g / r, "gpu/venus/" + r) for r in rels]


LOCK_MISMATCH = 4          # host-check / build-host.sh --check: this machine is not what host.lock records


def host_check(work: Path, entries: Sequence[Entry], here: Path = HERE) -> Tuple[int, List[str]]:
    """(0, []) up to date; (1, why) build; (LOCK_MISMATCH, why) this machine differs from host.lock (a build would be
    refused until Homebrew/the tools match again, or --update-lock)."""
    why = ["和 host.lock 不符：" + w for w in verify_host(entries)]
    if why:
        return LOCK_MISMATCH, why
    why = stale(work / "gpu/venus" / HOST_STAMP, host_inputs(work, entries, here), host_outputs(work), work)
    return (1 if why else 0), why


def host_stamp(work: Path, entries: Sequence[Entry], record: Sequence[str], here: Path = HERE) -> int:
    stamp = work / "gpu/venus" / HOST_STAMP
    if host_inputs(work, entries, here) != list(record):
        stamp.unlink(missing_ok=True)
        print("输入在构建期间变了，不写 %s，重跑 build-host.sh" % HOST_STAMP)
        return 1
    missing = [r for r in HOST_REQUIRED if not (work / "gpu/venus" / r).is_file()]
    if missing:
        print("构建后缺产物：%s" % "、".join(missing))
        return 1
    locked = {e.name for e in entries if e.kind == "brew"}
    extra = [f for f in linked_formulas(host_binaries(work)) if f not in locked]
    if extra:
        print("产物链接了 host.lock 里没有的 Homebrew 包：%s（确认后 build-host.sh --update-lock）" % "、".join(extra))
        return 1
    write_stamp(stamp, record, host_outputs(work))
    print("已写 %s" % stamp.relative_to(work))
    return 0


# ---------------------------------------------------------------- Venus Vivian QEMU + the virglrenderer it links

def qemu_virgl_lines(root: Path) -> List[str]:
    pre = root / "prefix"
    hdr = hashlib.sha256("".join(l + "\n" for l in tree_lines(pre / "include/virgl")).encode()
                         + file_line(pre / "lib/pkgconfig/virglrenderer.pc", "virglrenderer.pc").encode()).hexdigest()
    return [file_line(pre / "lib/libvirglrenderer.1.dylib", "prefix/lib/libvirglrenderer.1.dylib"),
            "virglrenderer headers+pc %s" % hdr]


def qemu_bin_line(root: Path) -> str:
    return "out " + file_line(root / "prefix/bin" / QEMU_OUT, "prefix/bin/" + QEMU_OUT)


def qemu(work: Path, check_only: bool, jobs: int,
         run: Callable[[List[str]], int] = lambda c: subprocess.run(c).returncode) -> int:
    root = Path(os.environ.get("PSL_VENUS_ROOT", work / "gpu/venus"))
    side = root / QEMU_SIDE
    script = [sys.executable, str(HERE / "build-vivian-qemu.py")]
    if check_only:
        rc = run(script + ["--check"])
        why = [] if rc == 0 else ["build-vivian-qemu.py --check：要重编"]
        if not side.is_file():
            why.append("没有 %s（还没有记下这个 QEMU 是对着哪个 libvirglrenderer 编的）" % QEMU_SIDE)
        else:
            have = side.read_text().splitlines()
            why += ["virglrenderer 变了：%s" % l for l in qemu_virgl_lines(root) if l not in have]
            if qemu_bin_line(root) not in have:
                why.append("%s 不是 %s 记的那个" % (QEMU_OUT, QEMU_SIDE))
        for w in why:
            print(w)
        print("venus-qemu: %s（%s）" % ("要重编" if why else "已是最新", qemu_virgl_lines(root)[0][:16]))
        return 1 if why else 0
    side.unlink(missing_ok=True)
    before = qemu_virgl_lines(root)
    rc = run(script + ["--jobs", str(jobs)])
    if rc:
        return rc
    if qemu_virgl_lines(root) != before:
        print("libvirglrenderer 在构建期间变了，不写 %s" % QEMU_SIDE)
        return 1
    write_stamp(side, before, [qemu_bin_line(root)])
    print("venus-qemu: 已构建，记下 %s" % before[0])
    return 0


# ---------------------------------------------------------------- CLI

def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("lock-verify", "fetch"):
        sub.add_parser(n).add_argument("which", choices=["host", "mesa"])
    sub.add_parser("update-lock").add_argument("which", choices=["host", "mesa", "all"])
    sub.add_parser("host-check")
    sub.add_parser("host-inputs")
    sub.add_parser("host-stamp").add_argument("record")
    q = sub.add_parser("qemu")
    q.add_argument("--check", action="store_true")
    q.add_argument("--jobs", type=int, default=4)
    so = sub.add_parser("src-ok")
    so.add_argument("which", choices=["virgl", "qemu"])
    so.add_argument("patch_sum", nargs="?", default="")
    sm = sub.add_parser("src-mark")
    sm.add_argument("which", choices=["qemu"])
    sm.add_argument("patch_sum")
    a = ap.parse_args(argv)
    work = find_work()
    if a.cmd == "src-ok":
        why = virgl_src_ok(work) if a.which == "virgl" else qemu_src_ok(work, a.patch_sum)
        for w in why:
            print(w)
        return 1 if why else 0
    if a.cmd == "src-mark":
        rec, want = qemu_src_record(work, a.patch_sum)
        write_stamp(rec, [want], [])
        return 0
    if a.cmd == "update-lock":
        update_lock(work, a.which)
        return 0
    if a.cmd == "qemu":
        return qemu(work, a.check, a.jobs)
    entries = read_lock()
    if a.cmd == "lock-verify":
        why = verify_host(entries) if a.which == "host" else verify_mesa(work, entries)
        for w in why:
            print(w)
        return 1 if why else 0
    if a.cmd == "fetch":
        fetch(work, a.which, entries)
        return 0
    if a.cmd == "host-inputs":
        print("\n".join(host_inputs(work, entries)))
        return 0
    if a.cmd == "host-stamp":
        return host_stamp(work, entries, Path(a.record).read_text().splitlines())
    rc, why = host_check(work, entries)
    for w in why:
        print(w)
    print("venus-host: %s（libvirglrenderer %s）" % (
        {0: "已是最新", LOCK_MISMATCH: "本机和 host.lock 不符"}.get(rc, "要构建"),
        host_outputs(work)[0][4:20]))
    return rc


if __name__ == "__main__":
    sys.exit(main())
