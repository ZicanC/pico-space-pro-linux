#!/usr/bin/env python3
"""对照 psl.pkg.vercmp 与 pacman 自己的 vercmp：tests/unit/test_pkg.py 的版本表，加一批边界情况。

在 SDK 容器里跑（那里有 pacman 的 vercmp 和 python3），devtools 挂在 /work：

    bin/psl sdk run -n -- python3 pkgs/tests/vercmp-vs-pacman.py

每一对 (a, b) 都比较两个方向。全部一致时退出码 0，否则列出不一致的对并退出 1。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "unit"))

from psl import pkg          # noqa: E402
import test_pkg              # noqa: E402

EDGE = [
    ("1.0-1", "1.0-1.1"), ("1.0-2", "1.0-1.9"), ("1:0", "0:99"),
    ("0.1.0.r20261210.235658-1", "0.1.0.r20261210.223451-1"), ("1.0.0", "1.0.0.0"),
    ("1.0~rc1", "1.0"), ("1.0+git1", "1.0"), ("a", "1"), ("", "1"), ("1.0a1", "1.0a"),
    ("0.0.9-2", "0.0.9-1"), ("0.1.0-3", "0.0.9-2"), ("25.1.0.r20261211.002953-1", "25.1.0.r20261210.224844-9"),
]


def main() -> int:
    vc = shutil.which("vercmp")
    if not vc:
        print("没有 pacman 的 vercmp：在 SDK 容器里运行（bin/psl sdk run -n -- python3 %s）"
              % os.path.relpath(__file__, ROOT), file=sys.stderr)
        return 2
    pairs = [(a, b) for a, b, _ in test_pkg.VercmpTest.CASES] + EDGE
    n = bad = 0
    for a, b in pairs:
        for x, y in ((a, b), (b, a)):
            want = int(subprocess.run([vc, x, y], stdout=subprocess.PIPE, text=True, check=True).stdout.strip())
            got = pkg.vercmp(x, y)
            n += 1
            if got != want:
                bad += 1
                print("不一致：vercmp(%r, %r) pacman=%d psl=%d" % (x, y, want, got))
    ver = subprocess.run(["pacman", "-Q", "pacman"], stdout=subprocess.PIPE, text=True).stdout.strip()
    print("与 pacman 的 vercmp（%s）对照了 %d 个有序版本对：%d 个不一致" % (ver or "?", n, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
