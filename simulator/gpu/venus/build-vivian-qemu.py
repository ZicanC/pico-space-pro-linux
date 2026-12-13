#!/usr/bin/env python3
"""Stage B QEMU (vivian-ep model) plus Venus (virglrenderer), for M5.10 second round (Vivian frame tap on Venus).

Reuses stages/stageB/qemu/build-qemu-macos.py read-only: its pinned tarball, overlay/, patches/ and configure
line. On top: this directory's patches/qemu-*.patch (the five Venus patches of build-host.sh), and
--enable-virglrenderer --disable-opengl with the virglrenderer that build-host.sh installed into
WORK/gpu/venus/prefix on PKG_CONFIG_PATH. Everything goes to WORK/gpu/venus/build/qemu-vivian; the stage B
macOS binary (WORK/stageb-qemu/out/macos) is not touched.

    simulator/gpu/venus/build-vivian-qemu.py [--jobs 4]
    simulator/gpu/venus/build-vivian-qemu.py --check    # builds nothing: is the binary still the current overlay/patches?
Output: WORK/gpu/venus/prefix/bin/qemu-system-aarch64-vivian (signed with the HVF entitlement),
        WORK/gpu/venus/vivian-qemu.log,
        WORK/gpu/venus/VIVIAN-QEMU-INFO.txt: the inputs of the binary (QEMU tarball, configure line, overlay digest over
        the files sync_overlay copies, sha256 of every patch) and the binary's sha256. It is removed before a build
        starts and written only after the build and its checks succeeded, so a failed build leaves no record and
        --check (also run by psl displaytest --gpu venus before it starts) says "rebuild needed".
Works from the checkout (stages/stageB/qemu) and from the build copy (WORK/stageb-qemu/qemu).
"""
import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
# the checkout has stages/stageB/qemu; the build copy (tools/workspace.py prepare) has it as WORK/stageb-qemu/qemu
STAGEB = next((c for c in (REPO / "stages" / "stageB" / "qemu" / "build-qemu-macos.py",
                           REPO / "stageb-qemu" / "qemu" / "build-qemu-macos.py") if c.is_file()),
              REPO / "stages" / "stageB" / "qemu" / "build-qemu-macos.py")
OUT_NAME = "qemu-system-aarch64-vivian"


def inputs(B, pin, conf):
    """What the binary is made of, one 'key: value' line each; written to VIVIAN-QEMU-INFO.txt after a successful
    build and compared by --check. The overlay file set is the one sync_overlay copies (B.files_under), so files
    it skips (.DS_Store, editor backups) never make --check ask for a rebuild."""
    overlay = STAGEB.parent / "overlay"
    files = B.files_under(overlay)
    h = hashlib.sha256()
    for f in files:
        h.update(("%s %s\n" % (f, B.sha256(overlay / f))).encode())
    lines = ["qemu: %s %s" % (pin["QEMU_VERSION"], pin["QEMU_SHA256"]),
             "configure: %s" % " ".join(conf),
             "overlay: %s (%d files)" % (h.hexdigest(), len(files))]
    for p in series(B):
        lines.append("patch %s: %s" % (p[0], B.sha256(p[1])))
    return lines


def series(B):
    """One patch series: stage B's (in order), then ours. [(name, path)]"""
    return [("stageB/" + p.name, p) for p in sorted((STAGEB.parent / "patches").glob("*.patch"))] + \
           [("venus/" + p.name, p) for p in sorted(HERE.glob("patches/qemu-*.patch"))]


def configure_args(B):
    return [c for c in B.CONFIGURE if c != "--enable-werror"] + ["--enable-virglrenderer", "--disable-opengl"]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--check", action="store_true",
                    help="build nothing; exit 1 if the overlay, the patch series or the binary differ from the last build")
    a = ap.parse_args()
    spec = importlib.util.spec_from_file_location("stageb_qemu_macos", STAGEB)
    B = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(B)                       # only defines functions/constants
    work = B.find_work()
    root = Path(os.environ.get("PSL_VENUS_ROOT", work / "gpu" / "venus"))
    prefix = root / "prefix"
    if not (prefix / "lib/pkgconfig/virglrenderer.pc").is_file():
        B.die("先跑 simulator/gpu/venus/build-host.sh（virglrenderer）")
    pin = B.read_pin()
    if a.check:
        return check(B, root, prefix, pin)
    info = root / "VIVIAN-QEMU-INFO.txt"
    info.unlink(missing_ok=True)                     # a build that fails from here on leaves no record: --check fails
    base = root / "build" / "qemu-vivian"
    src = base / "src" / ("qemu-%s" % pin["QEMU_VERSION"])
    build, state = base / "build", base / "state"
    tarball = work / "stageb-qemu" / "cache" / "qemu" / ("qemu-%s.tar.xz" % pin["QEMU_VERSION"])
    overlay = STAGEB.parent / "overlay"
    # apply_patches() works from pristine copies each time; the "1-"/"2-" prefixes keep stage B's patches first
    sdir = base / "patches"
    shutil.rmtree(sdir, ignore_errors=True)
    sdir.mkdir(parents=True)
    for name, p in series(B):
        shutil.copyfile(p, sdir / (("1-" if name.startswith("stageB/") else "2-") + p.name))
    conf = configure_args(B)
    record = inputs(B, pin, conf)                    # taken before the build: what this build is made of
    B.extract(pin, tarball, src, state)
    ov = B.sync_overlay(overlay, src, state)
    B.apply_patches(sdir, src, state, set(ov))
    env = dict(os.environ)
    env["PKG_CONFIG_PATH"] = "%s:/opt/homebrew/lib/pkgconfig:/opt/homebrew/share/pkgconfig" % (prefix / "lib/pkgconfig")
    logf = open(root / "vivian-qemu.log", "a")
    want = "\n".join(conf) + "\n"
    stamp = build / ".psl-configure-args"
    if not ((build / "build.ninja").is_file() and stamp.is_file() and stamp.read_text() == want):
        shutil.rmtree(build, ignore_errors=True)
        build.mkdir(parents=True)
        py = os.environ.get("PSL_QEMU_PYTHON", "/opt/homebrew/bin/python3.14")
        r = subprocess.run([str(src / "configure"), "--python=%s" % py] + conf, cwd=build, env=env,
                           stdout=logf, stderr=subprocess.STDOUT)
        if r.returncode:
            B.die("configure 失败，见 %s" % logf.name)
        stamp.write_text(want)
    r = subprocess.run(["ninja", "-C", str(build), "-j%d" % a.jobs, "qemu-system-aarch64"], env=env,
                       stdout=logf, stderr=subprocess.STDOUT)
    if r.returncode:
        B.die("构建失败，见 %s" % logf.name)
    out = prefix / "bin" / OUT_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(build / "qemu-system-aarch64", out)
    ent = subprocess.run(["codesign", "-d", "--entitlements", "-", str(out)], capture_output=True, text=True)
    if "com.apple.security.hypervisor" not in ent.stdout + ent.stderr:
        B.die("%s 没有 HVF 授权" % out)
    envq = dict(os.environ, DYLD_FALLBACK_LIBRARY_PATH="%s:/opt/homebrew/lib" % (prefix / "lib"))
    dev = subprocess.run([str(out), "-M", "virt", "-device", "help"], capture_output=True, text=True, env=envq).stdout
    for d in ('"vivian-ep"', '"virtio-gpu-gl-pci"'):
        if d not in dev:
            B.die("%s 没有 %s" % (out, d))
    gl = subprocess.run([str(out), "-device", "virtio-gpu-gl-pci,help"], capture_output=True, text=True, env=envq).stdout
    if "venus=" not in gl:
        B.die("%s 的 virtio-gpu-gl-pci 没有 venus 属性" % out)
    h = hashlib.sha256(out.read_bytes()).hexdigest()
    if inputs(B, pin, conf) != record:
        B.die("overlay 或补丁在构建期间变了：重新构建（不写 %s）" % info.name)
    info.write_text("\n".join(record + ["%s sha256: %s" % (OUT_NAME, h)]) + "\n")
    B.log("%s：vivian-ep 和 virtio-gpu-gl-pci,venus 都在（sha256 %s）" % (out, h[:16]))


def check(B, root, prefix, pin):
    """Compare the inputs recorded by the last successful build with the current overlay and patches, and the binary
    with its recorded sha256, without touching anything. Exit 0 = up to date, 1 = rebuild needed (reasons printed)."""
    info = root / "VIVIAN-QEMU-INFO.txt"
    out = prefix / "bin" / OUT_NAME
    want = inputs(B, pin, configure_args(B))
    if not info.is_file():
        print("%s: rebuild needed (no record of a successful build: %s)" % (OUT_NAME, info))
        return 1
    have = info.read_text().splitlines()
    problems = ["changed: %s" % ln for ln in want if ln not in have]
    problems += ["gone: %s" % ln for ln in have if ln not in want and not ln.startswith(OUT_NAME + " sha256: ")]
    h = hashlib.sha256(out.read_bytes()).hexdigest() if out.is_file() else None
    if "%s sha256: %s" % (OUT_NAME, h) not in have:
        problems.append("binary %s is not the one recorded in %s" % (h or "(missing)", info.name))
    for p in problems:
        print(p)
    print("%s: %s (%s; sha256 %s)" % (OUT_NAME, "rebuild needed" if problems else "up to date",
                                      want[2].split(" ", 1)[1], (h or "-")[:16]))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
