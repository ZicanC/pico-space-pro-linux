#!/usr/bin/env python3
"""Build the macOS front end of the interactive simulator (M5.12): PSLSim.app and the pslsim CLI.

    build-app.py            swift build -c release, then PSLSim.app (text Info.plist, ad-hoc signature, no
                            entitlements, not sandboxed) and pslsim in WORK/simulator/out/macos-app/
    build-app.py --check    exit 0 when the built app matches the inputs (sources, Swift version, repo path),
                            3 otherwise (psl build system: run the build, no Builder VM needed)
    build-app.py --test     build, swift test (swift-testing), then `pslsim selftest --fake` (launch.py's stand-in,
                            no QEMU); a report in WORK/simulator/out/macos-app/test-report.json
    build-app.py --open     build, then open PSLSim.app
    build-app.py --real fast|full-bypass|debug
                            build, then `pslsim selftest --real` against real QEMU (the app's core path; regress
                            sim-app-fast / -full-bypass / -debug), launch.py run directly from this build copy;
                            a report in WORK/simulator/out/macos-app/selftest-real-<which>.json

Normally run as `tools/workspace.py psl simulator app [...]` (in the build copy). The Swift package builds with the
Command Line Tools; xcode-select is never changed. Only if swift-testing cannot be found under the active developer
dir, the test child (only) is retried with DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer.

Python 3.9 standard library only.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("PSL_WORK") or HERE.parents[1]).resolve()
OUT = WORK / "simulator" / "out" / "macos-app"
SCRATCH = OUT / "build"
APP = OUT / "PSLSim.app"
CLI = OUT / "pslsim"
STAMP = OUT / "inputs.sha256"
APP_PRODUCT = "PSLSimApp"            # the product is not called PSLSim: it would clash with pslsim on APFS
BUNDLE_EXE = "PSLSim"
BUNDLE_ID = "org.picospacelinux.pslsim"
XCODE_DEV = Path("/Applications/Xcode.app/Contents/Developer")
EXIT_STALE = 3                       # regress.py CHECK_NO_VM: run the command, no VM needed


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def die(msg, code=1):
    log("错误: " + msg)
    sys.exit(code)


def swift_missing():
    """None when this host can build the app, else the reason (Chinese)."""
    if sys.platform != "darwin":
        return "macOS 应用只在 macOS 上构建"
    if not shutil.which("swift"):
        return "没有 swift（装 Xcode 命令行工具：xcode-select --install）"
    try:
        cp = subprocess.run(["swift", "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return "swift 运行不了：%s" % e
    if cp.returncode != 0:
        return "swift 运行不了（%s）" % (cp.stderr.strip().splitlines() or ["?"])[-1]
    return None


def repo_root():
    """The checkout: BUILD/.sources.json "root" (the build copy), or this tree itself when run from the checkout."""
    try:
        root = json.loads((WORK.parent / ".sources.json").read_text())["root"]
        if (Path(root) / "tools" / "workspace.py").is_file():
            return root
    except (OSError, ValueError, KeyError):
        pass
    if (HERE.parents[1] / "tools" / "workspace.py").is_file():
        return str(HERE.parents[1])
    return ""


def inputs_digest():
    h = hashlib.sha256()
    files = [HERE / "Package.swift", Path(__file__).resolve()] + sorted((HERE / "Sources").rglob("*.swift"))
    for f in files:
        h.update(str(f.relative_to(HERE)).encode() + b"\0" + f.read_bytes() + b"\0")
    ver = subprocess.run(["swift", "--version"], capture_output=True, text=True).stdout
    h.update(ver.encode() + b"\0" + os.environ.get("DEVELOPER_DIR", "").encode() + b"\0" + repo_root().encode())
    return h.hexdigest()


def info_plist(root):
    keys = [
        ("CFBundleDevelopmentRegion", "zh_CN"), ("CFBundleExecutable", BUNDLE_EXE), ("CFBundleIdentifier", BUNDLE_ID),
        ("CFBundleName", "PSLSim"), ("CFBundleDisplayName", "PICO Space 模拟器"), ("CFBundlePackageType", "APPL"),
        ("CFBundleShortVersionString", "0.1"), ("CFBundleVersion", "1"), ("LSMinimumSystemVersion", "14.0"),
        ("LSApplicationCategoryType", "public.app-category.developer-tools"), ("NSPrincipalClass", "NSApplication"),
        # where the checkout is (RepoLocator); this file is only in the built, untracked bundle
        ("PSLRepoRoot", root), ("PSLWork", str(WORK)),
    ]
    body = "".join("\t<key>%s</key>\n\t<string>%s</string>\n" % (escape(k), escape(v)) for k, v in keys)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n%s\t<key>NSHighResolutionCapable</key>\n\t<true/>\n</dict>\n</plist>\n' % body)


def run(cmd, env=None, capture=False, timeout=3600):
    log("$ " + " ".join(str(c) for c in cmd))
    if capture:
        cp = subprocess.run([str(c) for c in cmd], env=env, capture_output=True, text=True, timeout=timeout)
        sys.stdout.write(cp.stdout)
        sys.stdout.write(cp.stderr)
        sys.stdout.flush()
        return cp
    return subprocess.run([str(c) for c in cmd], env=env, timeout=timeout)


def check():
    if not APP.is_dir() or not CLI.is_file() or not STAMP.is_file():
        log("还没有构建过（%s）" % APP)
        return EXIT_STALE
    if STAMP.read_text().strip() != inputs_digest():
        log("输入变了，要重新构建")
        return EXIT_STALE
    log("PSLSim.app 已是最新：%s" % APP)
    return 0


def build():
    t0 = time.time()
    digest = inputs_digest()
    cp = run(["swift", "build", "-c", "release", "--package-path", HERE, "--scratch-path", SCRATCH])
    if cp.returncode != 0:
        die("swift build 失败（退出码 %d）" % cp.returncode)
    bindir = Path(subprocess.run(["swift", "build", "-c", "release", "--package-path", str(HERE), "--scratch-path",
                                  str(SCRATCH), "--show-bin-path"], capture_output=True, text=True).stdout.strip())
    exe, cli = bindir / APP_PRODUCT, bindir / "pslsim"
    for f in (exe, cli):
        if not f.is_file():
            die("构建产物不在：%s" % f)
    OUT.mkdir(parents=True, exist_ok=True)
    root = repo_root()
    tmp = OUT / "PSLSim.app.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "Contents" / "MacOS").mkdir(parents=True)
    (tmp / "Contents" / "Resources").mkdir()
    shutil.copy2(exe, tmp / "Contents" / "MacOS" / BUNDLE_EXE)
    (tmp / "Contents" / "Info.plist").write_text(info_plist(root))
    (tmp / "Contents" / "PkgInfo").write_text("APPL????")
    # ad hoc, no entitlements: not sandboxed, may spawn python and QEMU (HVF is QEMU's own entitlement)
    cp = run(["codesign", "-s", "-", "--force", "--timestamp=none", tmp], capture=True)
    if cp.returncode != 0:
        die("codesign 失败")
    # before it gets its name: where iCloud looks after ~/Documents, macOS puts a Finder attribute on a folder called .app 0.1 to 0.3 s after
    # that, and --strict refuses it
    cp = run(["codesign", "--verify", "--strict", tmp], capture=True)
    if cp.returncode != 0:
        die("codesign --verify 不通过")
    shutil.rmtree(APP, ignore_errors=True)
    tmp.rename(APP)
    shutil.copy2(cli, CLI)
    STAMP.write_text(digest + "\n")
    log("PSLSim.app：%s（%.1f 秒）" % (APP, time.time() - t0))
    log("pslsim：%s" % CLI)
    if not root:
        log("注意：找不到检出（BUILD/.sources.json），应用启动后要在侧栏里选择仓库")


def swift_test(report):
    env = dict(os.environ)
    cmd = ["swift", "test", "--package-path", HERE, "--scratch-path", SCRATCH]
    cp = run(cmd, env=env, capture=True)
    text = cp.stdout + cp.stderr
    report["swift_test"] = {"exit": cp.returncode, "developer_dir": env.get("DEVELOPER_DIR", "")}
    missing = "no such module 'Testing'" in text or "Testing.framework" in text and "not found" in text
    if cp.returncode != 0 and missing and XCODE_DEV.is_dir() and not env.get("DEVELOPER_DIR"):
        log("当前的开发者目录里没有 swift-testing：只给这次测试设 DEVELOPER_DIR=%s 再跑（不改 xcode-select）" % XCODE_DEV)
        env["DEVELOPER_DIR"] = str(XCODE_DEV)
        cmd[-1] = str(SCRATCH) + "-xcode"
        cp = run(cmd, env=env, capture=True)
        text = cp.stdout + cp.stderr
        report["swift_test"] = {"exit": cp.returncode, "developer_dir": str(XCODE_DEV)}
    for line in text.splitlines()[::-1]:
        if line.startswith(("✔ Test run", "✘ Test run")) or "Test run with" in line:
            report["swift_test"]["summary"] = line.strip()
            break
    return cp.returncode == 0


def selftest(report):
    launcher = WORK / "simulator" / "interactive" / "launch.py"
    out = OUT / "selftest-fake.json"
    cp = run([CLI, "selftest", "--fake", "--launcher", launcher, "--json", out], timeout=300)
    try:
        rep = json.loads(out.read_text())
        report["selftest_fake"] = {"exit": cp.returncode, "ok": rep.get("ok"), "seconds": rep.get("seconds"),
                                   "checks": "%d/%d" % (sum(1 for c in rep["checks"] if c["ok"]), len(rep["checks"]))}
    except (OSError, ValueError, KeyError):
        report["selftest_fake"] = {"exit": cp.returncode, "ok": False}
    return cp.returncode == 0


# regress sim-app-*: which session and which scenarios (RealSelftest)
REAL = {
    "fast": ["--mode", "fast", "--scenario", "basic"],
    "full-bypass": ["--mode", "full", "--link", "bypass", "--scenario", "all"],
    "debug": ["--mode", "debug", "--scenario", "basic,stop-preparing"],
}


def real(which):
    launcher = WORK / "simulator" / "interactive" / "launch.py"
    out = OUT / ("selftest-real-%s.json" % which)
    save = OUT / ("selftest-real-%s" % which)
    shutil.rmtree(save, ignore_errors=True)
    cmd = [CLI, "selftest", "--real", "--launcher", launcher, "--display", "none", "--size", "1280x720",
           "--save", save, "--json", out] + REAL[which]
    cp = run(cmd, timeout=2400)
    try:
        rep = json.loads(out.read_text())
        log("真 QEMU 端到端（%s）：%d/%d 项通过，%.0f 秒；报告 %s"
            % (which, sum(1 for c in rep["checks"] if c["ok"]), len(rep["checks"]), rep.get("seconds", 0), out))
    except (OSError, ValueError, KeyError):
        log("没有报告：%s" % out)
    return cp.returncode


def main():
    ap = argparse.ArgumentParser(prog="build-app.py", description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="产物是否已是最新（0 是，3 否）")
    g.add_argument("--test", action="store_true", help="构建，swift test，再跑替身端到端自测")
    g.add_argument("--open", action="store_true", help="构建，然后打开 PSLSim.app")
    g.add_argument("--real", choices=sorted(REAL), help="构建，然后让应用的核心对真 QEMU 跑一遍端到端")
    args = ap.parse_args()
    why = swift_missing()
    if why:
        die("不能构建 macOS 应用：" + why)
    if args.check:
        return check()
    if check() != 0:
        build()
    if args.open:
        run(["open", APP])
        return 0
    if args.real:
        return real(args.real)
    if args.test:
        t0 = time.time()
        report = {"started": round(t0, 3)}
        ok = swift_test(report)
        ok = selftest(report) and ok
        report.update(ok=ok, seconds=round(time.time() - t0, 1))
        (OUT / "test-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
        log("macOS 应用测试%s：swift test %s；替身端到端 %s（%.0f 秒）"
            % ("通过" if ok else "失败", report["swift_test"].get("summary", "退出码 %d" % report["swift_test"]["exit"]),
               report["selftest_fake"].get("checks", "失败"), time.time() - t0))
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
