#!/usr/bin/env python3
"""Stage B QEMU (vivian-ep model) plus rutabaga/gfxstream, for M5.10.5 (Monado on gfxstream, full mode).

Reuses stages/stageB/qemu/build-qemu-macos.py read-only: its pinned tarball, overlay/ and patches/
and its configure line, with --enable-rutabaga-gfx added and the rutabaga_gfx_ffi from
build-host.sh on PKG_CONFIG_PATH. Everything goes to the gfxstream build root; the stage B macOS
binary (WORK/stageb-qemu/out/macos) is not touched.

    simulator/gpu/gfxstream/build-vivian-qemu.py [--jobs 4]
Output: <root>/prefix/bin/qemu-system-aarch64-vivian (signed with the HVF entitlement),
        <root>/logs/vivian-qemu.log
"""
import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
STAGEB = REPO / "stages" / "stageB" / "qemu" / "build-qemu-macos.py"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    spec = importlib.util.spec_from_file_location("stageb_qemu_macos", STAGEB)
    B = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(B)                       # only defines functions/constants
    work = B.find_work()
    root = Path(os.environ.get("PSL_GFXSTREAM_ROOT", work / "gpu" / "gfxstream"))
    prefix = root / "prefix"
    if not (prefix / "lib/pkgconfig/rutabaga_gfx_ffi.pc").is_file():
        B.die("先跑 build-host.sh gfxstream rutabaga")
    pin = B.read_pin()
    base = root / "build" / "qemu-vivian"
    src = base / "src" / ("qemu-%s" % pin["QEMU_VERSION"])
    build, state = base / "build", base / "state"
    tarball = work / "stageb-qemu" / "cache" / "qemu" / ("qemu-%s.tar.xz" % pin["QEMU_VERSION"])
    overlay, patches = STAGEB.parent / "overlay", STAGEB.parent / "patches"
    base.mkdir(parents=True, exist_ok=True)
    B.extract(pin, tarball, src, state)
    ov = B.sync_overlay(overlay, src, state)
    B.apply_patches(patches, src, state, set(ov))
    conf = [c for c in B.CONFIGURE if c != "--enable-werror"] + ["--enable-rutabaga-gfx"]
    env = dict(os.environ)
    env["PKG_CONFIG_PATH"] = "%s:/opt/homebrew/lib/pkgconfig:/opt/homebrew/share/pkgconfig" % (prefix / "lib/pkgconfig")
    logf = open(root / "logs" / "vivian-qemu.log", "a")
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
    out = prefix / "bin" / "qemu-system-aarch64-vivian"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(build / "qemu-system-aarch64", out)
    ent = subprocess.run(["codesign", "-d", "--entitlements", "-", str(out)], capture_output=True, text=True)
    if "com.apple.security.hypervisor" not in ent.stdout + ent.stderr:
        B.die("%s 没有 HVF 授权" % out)
    dev = subprocess.run([str(out), "-M", "virt", "-device", "help"], capture_output=True, text=True).stdout
    for d in ('"vivian-ep"', '"virtio-gpu-rutabaga-pci"'):
        if d not in dev:
            B.die("%s 没有 %s" % (out, d))
    B.log("%s：vivian-ep 和 virtio-gpu-rutabaga-pci 都在" % out)


if __name__ == "__main__":
    sys.exit(main())
