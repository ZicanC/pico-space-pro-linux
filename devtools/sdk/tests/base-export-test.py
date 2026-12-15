#!/usr/bin/env python3
"""SDK 自测：真正从当前 stageA rootfs 导出一个底座（不复用已有底座），走完整条路径：
【Docker 后端测试】测的就是 Docker 版 SDK（psl-sdk 镜像、run_in_sdk 的一次性容器）：只在 PSL_BUILD_BACKEND=docker / CI 用到，
不算“本地要 Docker”。本地默认的 Builder VM 后端（SDK 根、sdk_run）由 tests/unit/test_builder_sdk.py 等覆盖。
export-rootfs.sh（psl-alarm-host，--privileged，只读 loop 挂载，导出前后核对 ext4 sha256）→ docker import 成
<sha12>-unverified → 与 tree.list / tree.sha256 / 包集合 / capability 逐条核对 → 打正式标签。
然后 clean() 把这个没有 SDK 镜像引用的底座删掉（当前 SDK 镜像和它的底座保留）。
改了 export-rootfs.sh 或 ensure_base() 之后跑一下。临时占用约 1.15 GB，测完删除。需要 stageA 的 rootfs 和宿主镜像。
    /usr/bin/python3 devtools/sdk/tests/base-export-test.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest import mock

DEVTOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DEVTOOLS))

from psl import common as C  # noqa: E402
from psl import sdk  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, ("  — " + detail) if detail else ""), flush=True)
    if not cond:
        FAILS.append(name)


def main() -> int:
    print("python", sys.version.split()[0], flush=True)
    latest = sdk._inspect(C.SDK_IMAGE)
    cur_base = sdk._labels(latest).get("org.psl.sdk.base.id")
    sha, pkgs = sdk.rootfs_snapshot()
    pset = sdk.package_set_hash(pkgs)
    ref = sdk.base_ref(sha)
    print("当前 stageA rootfs ext4 %s，包集合 %s；当前 SDK 镜像的底座 %s" % (sha[:12], pset[:12], str(cur_base)[7:19]))
    if C.image_exists(ref):
        print("%s 已存在（就是当前底座？）：不重复导出" % ref)
        return 0
    t0 = time.time()
    with mock.patch.object(sdk, "find_base", return_value=None):       # 强制导出，不复用
        got = sdk.ensure_base(sha, pkgs)
    dt = time.time() - t0
    meta = sdk._inspect(got) or {}
    lab = sdk._labels(meta)
    check("从当前 rootfs 导出并核对通过，打了正式标签", got == ref and C.image_exists(ref)
          and not C.image_exists(ref + sdk.UNVERIFIED), "%s（%.0f 秒）" % (got, dt))
    check("新底座的标签：包集合、底座配方、导出自的 ext4", lab.get("org.psl.rootfs.packages") == pset
          and lab.get("org.psl.sdk.base.recipe") == sdk.base_recipe_sha256() and lab.get("org.psl.rootfs.sha256") == sha)
    found = sdk.find_base(pset)
    check("find_base 优先当前 SDK 镜像用的底座", bool(found) and found.get("Id") == cur_base,
          str((found or {}).get("Id"))[7:19])
    removed, skipped = sdk.clean(dry_run=False)
    print("clean：删除 %s；跳过 %s" % (removed, skipped), flush=True)
    check("clean() 删掉这个没有 SDK 镜像引用的新底座", not C.image_exists(ref) and any(ref in r for r in removed))
    check("当前 SDK 镜像和它的底座还在", C.image_id(C.SDK_IMAGE) == latest["Id"] and C.image_id(cur_base) == cur_base)
    print("\n%d 项失败" % len(FAILS) if FAILS else "\n全部通过")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
