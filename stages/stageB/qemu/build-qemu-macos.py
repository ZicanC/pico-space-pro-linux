#!/usr/bin/env python3
"""Build the stage B QEMU (vivian-ep model) natively on macOS (Apple silicon), without Docker (M5.6).

    build-qemu-macos.py            extract (once per pin), sync overlay + patches, configure, build
    build-qemu-macos.py --check    only report whether the build is current (exit 0 current, 3 stale)

The same source as the Linux container build (build-qemu.sh / in-container-build.sh): the pinned
QEMU release from VERSION, overlay/ copied in (it may only add files), patches/*.patch applied to
pristine copies of the files they touch. What differs is the configuration: HVF and Cocoa are on,
plus what the interactive simulator needs from QEMU (slirp user networking, virtfs, pixman for
virtio-gpu). TCG stays on for the tests that need deterministic execution.

Where things live (WORK = the build tree, see tools/workspace.py):
    WORK/stageb-qemu/cache/qemu/qemu-<ver>.tar.xz   the tarball fetch-qemu.sh downloaded and verified
    WORK/stageb-qemu/out/macos/src|build|state       source, meson build tree, stamps
    WORK/stageb-qemu/out/macos/qemu-system-aarch64   the signed binary (HVF entitlement, ad hoc)
    WORK/stageb-qemu/out/macos/BUILD-INFO.txt        pin, overlay/patch tree hashes, binary hash

Needs: Xcode command line tools, Homebrew glib pixman libslirp dtc ninja pkgconf python-setuptools.
Python 3.9 standard library only.
"""
import argparse
import filecmp
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time

HERE = Path(__file__).resolve().parent

CONFIGURE = [
    "--target-list=aarch64-softmmu",
    "--without-default-features",
    "--disable-download",
    "--enable-tcg",
    "--enable-hvf",
    "--enable-cocoa",
    "--enable-pixman",
    "--enable-slirp",
    "--enable-virtfs",
    "--enable-fdt=system",
    "--disable-docs",
    "--disable-tools",
    "--disable-guest-agent",
    "--disable-plugins",
    "--disable-rust",
    "--disable-debug-info",
    "--enable-werror",
    "--audio-drv-list=",
    # configure otherwise probes for docker/podman (cross-compile test containers): never needed here,
    # and a no-Docker build must not call it (M5.9)
    "--disable-containers",
    # ... and configure runs the docker/podman probe whenever no container command is given, even
    # with containers disabled: name one so it does not probe ("no" is never used: containers are off)
    "--container-command=no",
    # libfdt is looked up with find_library, not pkg-config: tell the compiler where Homebrew keeps it
    "--extra-cflags=-I/opt/homebrew/include",
    "--extra-ldflags=-L/opt/homebrew/lib",
]


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def die(msg):
    log("错误: " + msg)
    sys.exit(1)


def read_pin():
    pin = {}
    for line in (HERE / "VERSION").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            pin[k.strip()] = v.strip()
    return pin


def find_work():
    for c in ([Path(os.environ["PSL_WORK"])] if os.environ.get("PSL_WORK") else []) + [
            HERE.parents[1],                                              # run from the build copy (stageb-qemu/qemu)
            HERE.parents[3] / "pico-space-linux-build.nosync" / "work"]:  # run from the checkout
        if (c / "stageb-qemu" / "cache").is_dir():
            return c.resolve()
    die("找不到构建目录（设 PSL_WORK）")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree_sha(root):
    """sha256 over (relative path, content) of every file under root, sorted: the same idea as MODEL_VERSION."""
    h = hashlib.sha256()
    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith(".") and "__pycache__" not in p.parts)
    for p in files:
        h.update(str(p.relative_to(root)).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest(), len(files)


def files_under(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")
                  if p.is_file() and not p.name.startswith(".") and not p.name.endswith(("~", ".orig", ".rej")))


def extract(pin, tarball, src, state):
    want = "%s %s" % (pin["QEMU_VERSION"], pin["QEMU_SHA256"])
    stamp = state / "extracted"
    if src.is_dir() and stamp.is_file() and stamp.read_text().strip() == want:
        return
    if not tarball.is_file():
        die("没有 %s（先在 Linux 那边运行 stages/stageB/qemu/fetch-qemu.sh 下载并校验签名）" % tarball)
    log("核对 %s 的 sha256" % tarball.name)
    if sha256(tarball) != pin["QEMU_SHA256"]:
        die("%s 的 sha256 和 VERSION 里的不一致" % tarball)
    log("解开 qemu-%s（新的版本固定或第一次：源码、构建和状态目录都重置）" % pin["QEMU_VERSION"])
    for d in (src.parent, state.parent / "build"):
        shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(state, ignore_errors=True)
    src.parent.mkdir(parents=True)
    state.mkdir(parents=True)
    top = "qemu-%s/" % pin["QEMU_VERSION"]
    with tarfile.open(tarball) as tf:
        # roms/<project>/ are firmware source trees an aarch64-softmmu build never reads
        members = [m for m in tf.getmembers()
                   if not (m.name.startswith(top + "roms/") and m.name.count("/") >= 3)]
        for m in members:
            if m.issym() or m.islnk():
                # the release tarball has a few links inside the tree; refuse anything pointing out of it
                target = os.path.normpath(os.path.join(os.path.dirname(m.name), m.linkname))
                if not target.startswith(top.rstrip("/")):
                    die("链接指向源码树外面：%s -> %s" % (m.name, m.linkname))
            elif not (m.isfile() or m.isdir()):
                continue
            if os.path.isabs(m.name) or ".." in Path(m.name).parts:
                die("压缩包里有不安全的路径：%s" % m.name)
        tf.extractall(src.parent, members=members)
    (state / "upstream.files").write_text("\n".join(files_under(src)) + "\n")
    stamp.write_text(want + "\n")


def sync_overlay(overlay, src, state):
    """overlay/<path> -> src/<path>; only changed files are written; files that left the overlay are removed."""
    upstream = set((state / "upstream.files").read_text().split())
    old_m = state / "overlay.manifest"
    old = set(old_m.read_text().split()) if old_m.is_file() else set()
    new = files_under(overlay)
    for f in sorted(old - set(new)):
        (src / f).unlink(missing_ok=True)
        log("overlay：删掉 %s" % f)
    for f in new:
        if f in upstream:
            die("overlay/%s 会覆盖上游文件；上游文件要用 patches/*.patch 改" % f)
        dst = src / f
        if not dst.is_file() or not filecmp.cmp(overlay / f, dst, shallow=False):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(overlay / f, dst)
            log("overlay：更新 %s" % f)
    old_m.write_text("\n".join(new) + "\n")
    return new


def patch_targets(p):
    out = set()
    for line in p.read_text(errors="replace").splitlines():
        if line.startswith(("--- ", "+++ ")):
            path = line[4:].split()[0]
            if path != "/dev/null" and "/" in path:
                out.add(path.split("/", 1)[1])
    return out


def apply_patches(patches_dir, src, state, overlay_files):
    """Apply every patch to pristine copies in a staging tree, then copy into src where different."""
    patches = sorted(patches_dir.glob("*.patch"))
    pristine, absent, stage = state / "pristine", state / "pristine-absent", state / "stage"
    touched = set()
    for p in patches:
        touched |= patch_targets(p)
    for f in touched:
        if f in overlay_files:
            die("补丁改了 overlay 文件 %s；改 overlay 文件本身" % f)
        if not (pristine / f).exists() and not (absent / f).exists():
            if (src / f).exists():
                (pristine / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / f, pristine / f)
            else:
                (absent / f).parent.mkdir(parents=True, exist_ok=True)
                (absent / f).write_text("")
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    for f in touched:
        if (pristine / f).exists():
            (stage / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pristine / f, stage / f)
    for p in patches:
        # BSD patch (macOS): -t batch mode, -N ignore reversed, -F0 no fuzz, -s quiet; no backups by default
        r = subprocess.run(["patch", "-d", str(stage), "-p1", "-F0", "-N", "-s", "-t", "-i", str(p)])
        if r.returncode:
            die("patches/%s 打不上原版 QEMU" % p.name)
    known = {str(x.relative_to(pristine)) for x in pristine.rglob("*") if x.is_file()} if pristine.is_dir() else set()
    known |= {str(x.relative_to(absent)) for x in absent.rglob("*") if x.is_file()} if absent.is_dir() else set()
    for f in sorted(known):
        want = (stage / f) if f in touched else (pristine / f)
        if want.exists():
            if not (src / f).exists() or not filecmp.cmp(want, src / f, shallow=False):
                (src / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(want, src / f)            # new mtime: ninja must see the change
                shutil.copymode(want, src / f)
                log("补丁：更新 %s" % f)
        elif (src / f).exists():
            (src / f).unlink()
            log("补丁：删掉 %s" % f)
    shutil.rmtree(stage, ignore_errors=True)
    log("补丁：%d 个（改了 %d 个上游文件）" % (len(patches), len(touched)))
    return patches


def configure(src, build, jobs_env):
    want = "\n".join(CONFIGURE) + "\n"
    stamp = build / ".psl-configure-args"
    if (build / "build.ninja").is_file() and stamp.is_file() and stamp.read_text() == want:
        return
    log("configure：%s" % " ".join(CONFIGURE))
    shutil.rmtree(build, ignore_errors=True)
    build.mkdir(parents=True)
    # QEMU's configure builds an offline venv from the wheels in python/wheels; that needs tomllib
    # (Python >= 3.11) and setuptools in the base interpreter: Homebrew python3 + python-setuptools.
    py = os.environ.get("PSL_QEMU_PYTHON", "/opt/homebrew/bin/python3")
    r = subprocess.run([str(src / "configure"), "--python=%s" % py] + CONFIGURE, cwd=build, env=jobs_env)
    if r.returncode:
        die("configure 失败（缺的库用 Homebrew 装：glib pixman libslirp dtc ninja pkgconf python-setuptools）")
    stamp.write_text(want)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="只看构建是不是最新的")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    args = ap.parse_args()
    if sys.platform != "darwin":
        die("这个脚本只在 macOS 上用；Linux 用 build-qemu.sh")
    pin = read_pin()
    work = find_work()
    base = work / "stageb-qemu"
    out = base / "out" / "macos"
    src = out / "src" / ("qemu-%s" % pin["QEMU_VERSION"])
    build, state = out / "build", out / "state"
    tarball = base / "cache" / "qemu" / ("qemu-%s.tar.xz" % pin["QEMU_VERSION"])
    overlay, patches_dir = HERE / "overlay", HERE / "patches"
    binary = out / "qemu-system-aarch64"
    info = out / "BUILD-INFO.txt"
    ov_sha, ov_n = tree_sha(overlay)
    pa_sha, _ = tree_sha(patches_dir)
    key = "qemu=%s overlay=%s patches=%s configure=%s" % (
        pin["QEMU_SHA256"], ov_sha, pa_sha, hashlib.sha256("\n".join(CONFIGURE).encode()).hexdigest()[:16])
    current = binary.is_file() and info.is_file() and key in info.read_text()
    if args.check:
        log("macOS 版 QEMU %s" % ("是最新的" if current else "需要重新构建"))
        sys.exit(0 if current else 3)
    for tool in ("ninja", "pkg-config", "codesign"):
        if not shutil.which(tool):
            die("没有 %s（brew install ninja pkgconf；codesign 来自 Xcode 命令行工具）" % tool)
    t_all = time.time()
    out.mkdir(parents=True, exist_ok=True)
    extract(pin, tarball, src, state)
    ov_files = sync_overlay(overlay, src, state)
    apply_patches(patches_dir, src, state, set(ov_files))
    env = dict(os.environ)
    env.setdefault("PKG_CONFIG_PATH", "/opt/homebrew/lib/pkgconfig:/opt/homebrew/share/pkgconfig")
    configure(src, build, env)
    t = time.time()
    # Only the emulator: "ninja all" would also build ~200 test programs. On macOS meson signs the
    # binary with accel/hvf/entitlements.plist (ad hoc) as part of this target.
    r = subprocess.run(["ninja", "-C", str(build), "-j%d" % args.jobs, "qemu-system-aarch64"], env=env)
    if r.returncode:
        die("构建失败")
    log("构建用时 %.0f 秒" % (time.time() - t))
    shutil.copy2(build / "qemu-system-aarch64", binary)
    # copy2 keeps the signature (it is inside the Mach-O); check it is there and carries the HVF entitlement
    ent = subprocess.run(["codesign", "-d", "--entitlements", "-", str(binary)], capture_output=True, text=True)
    if "com.apple.security.hypervisor" not in ent.stdout + ent.stderr:
        die("%s 没有 HVF 授权（com.apple.security.hypervisor）" % binary)
    # pc-bios data (efi-virtio.rom is not needed: the device VM boots with -kernel), keymaps for cocoa
    for d in ("pc-bios",):
        if (build / d).is_dir():
            shutil.rmtree(out / d, ignore_errors=True)
            shutil.copytree(build / d, out / d, symlinks=False, ignore=shutil.ignore_patterns("*.d", "meson.build"))
    ver = subprocess.run([str(binary), "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    dev = subprocess.run([str(binary), "-M", "virt", "-device", "help"], capture_output=True, text=True).stdout
    if '"vivian-ep"' not in dev:
        die("构建出来的 qemu-system-aarch64 不认识 vivian-ep")
    acc = subprocess.run([str(binary), "-accel", "help"], capture_output=True, text=True).stdout.split()
    info.write_text("\n".join([
        "# stage B QEMU, macOS build (stages/stageB/qemu/build-qemu-macos.py). Not committed: a build product.",
        "version=%s" % ver,
        "key=%s" % key,
        "overlay_tree_sha256=%s" % ov_sha,
        "overlay_files=%d" % ov_n,
        "patches_tree_sha256=%s" % pa_sha,
        "qemu_binary_sha256=%s" % sha256(binary),
        "accelerators=%s" % ",".join(a for a in acc if a in ("hvf", "tcg")),
        "built=%s" % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "configure=%s" % " ".join(CONFIGURE),
    ]) + "\n")
    log("%s；vivian-ep 在；加速器 %s" % (ver, ",".join(a for a in acc if a in ("hvf", "tcg"))))
    log("二进制 %s（%.0f 秒）" % (binary, time.time() - t_all))


if __name__ == "__main__":
    main()
