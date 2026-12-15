#!/usr/bin/env python3
"""SDK 自测：镜像卫生（需要 Docker 和已构建的 psl-sdk:latest，几十秒）。在宿主上运行：
【Docker 后端测试】测的就是 Docker 版 SDK（psl-sdk 镜像、run_in_sdk 的一次性容器）：只在 PSL_BUILD_BACKEND=docker / CI 用到，
不算“本地要 Docker”。本地默认的 Builder VM 后端（SDK 根、sdk_run）由 tests/unit/test_builder_sdk.py 等覆盖。
    /usr/bin/python3 devtools/sdk/tests/hygiene-test.py
A. ensure_base 的临时标签：底座先导入成 <sha12>-unverified，核对通过才打正式标签；核对失败、Ctrl-C、导入失败时
   什么标签都不留。导出用一个很小的假 tar 流代替（不读 stageA 的 ext4），核对函数用替身。
B. clean()：一个假的“被顶替的 SDK 镜像”（锁不是当前的）+ 它引用的假底座。正被容器使用时跳过（docker 拒绝）、
   它引用的底座也保留；容器停了以后两个都删掉。真正的 psl-sdk:latest 和它的底座始终保留。
   假镜像都是 FROM 现有底座只加 LABEL（共享层，不占空间），名字 psl-sdk:hygiene-* / psl-sdk-base:hygiene-*。
C. put_files：docker cp 中途失败（容器不存在）时写管道 BrokenPipeError → PslError，带 docker 的错误输出。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

DEVTOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DEVTOOLS))

from psl import common as C  # noqa: E402
from psl import sdk  # noqa: E402

FAILS = []
PID = os.getpid()


def check(name, cond, detail=""):
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, ("  — " + detail) if detail else ""))
    if not cond:
        FAILS.append(name)


def tags_like(prefix):
    cp = C.docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}", check=False, capture=True)
    return [l for l in cp.stdout.split() if l.startswith(prefix)]


def label_build(base, tag, labels):
    df = "FROM %s\nLABEL %s\n" % (base, " ".join("%s=%s" % kv for kv in labels.items()))
    C.docker("build", "--platform", C.PLATFORM, "--pull=false", "-q", "-t", tag, "-", input=df, capture=True)
    return C.image_id(tag)


# ---------------------------------------------------------------- A
def part_a():
    print("== A. ensure_base：临时标签 -unverified，核对通过才打正式标签")
    tiny = Path(tempfile.mkdtemp(prefix="psl-sdk-hyg-"))
    (tiny / "hello").write_text("not a rootfs\n")
    fake_sha = ("%012d" % PID) + "0" * 52
    ref, tmp = sdk.base_ref(fake_sha), sdk.base_ref(fake_sha) + sdk.UNVERIFIED
    pkgs = {"psl-hygiene-fake": "1-%d" % PID}
    real_popen = subprocess.Popen

    def fake_popen(cmd, *a, **kw):
        if any("export-rootfs.sh" in str(c) for c in cmd):              # 代替导出容器：很小的 tar 流
            fail = os.environ.get("PSL_HYG_EXPORT_FAIL")
            cmd = ["sh", "-c", "exit 3"] if fail else ["tar", "-cf", "-", "-C", str(tiny), "."]
        return real_popen(cmd, *a, **kw)

    def scenario(name, verify, expect_exc, export_fail=False):
        seen = {}

        def verify_wrapper(r, caps, p):
            seen["tags_during_verify"] = tags_like(ref)
            return verify(r, caps, p)
        if export_fail:
            os.environ["PSL_HYG_EXPORT_FAIL"] = "1"
        try:
            with mock.patch.object(sdk, "find_base", return_value=None), \
                    mock.patch.object(sdk.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(sdk, "_verify_base", side_effect=verify_wrapper), \
                    mock.patch.object(C, "host_alarm_image", return_value="unused"):
                got = None
                try:
                    got = sdk.ensure_base(fake_sha, pkgs)
                except BaseException as e:      # noqa: B902 —— 要验证 KeyboardInterrupt 也会清理
                    got = e
        finally:
            os.environ.pop("PSL_HYG_EXPORT_FAIL", None)
        left = tags_like(ref)
        if expect_exc:
            check("%s：抛出 %s，不留任何标签" % (name, expect_exc.__name__),
                  isinstance(got, expect_exc) and left == [], "异常 %r，剩下的标签 %s" % (type(got).__name__, left))
        else:
            check("%s：核对时只有临时标签，之后只有正式标签" % name,
                  got == ref and seen.get("tags_during_verify") == [tmp] and left == [ref],
                  "返回 %r，核对时 %s，之后 %s" % (got, seen.get("tags_during_verify"), left))
        return got

    def interrupt(*a):
        raise KeyboardInterrupt()

    def bad(*a):
        C.die("核对失败（测试）")

    scenario("核对时 Ctrl-C", interrupt, KeyboardInterrupt)
    scenario("核对失败", bad, C.PslError)
    scenario("导出失败", lambda *a: None, C.PslError, export_fail=True)
    scenario("核对通过", lambda *a: None, None)
    meta = sdk._inspect(ref) or {}
    lab = sdk._labels(meta)
    check("正式底座带包集合与底座配方标签", lab.get("org.psl.rootfs.packages") == sdk.package_set_hash(pkgs)
          and lab.get("org.psl.sdk.base.recipe") == sdk.base_recipe_sha256() and lab.get("org.psl.kind") == "sdk-base")
    found = sdk.find_base(sdk.package_set_hash(pkgs))
    check("find_base 按包集合找到它", bool(found) and sdk._verified_base_ref(found) == ref)
    C.docker("rmi", ref, check=False, capture=True)
    shutil.rmtree(str(tiny), ignore_errors=True)
    check("测试底座已删除", tags_like(ref) == [])


# ---------------------------------------------------------------- B
def part_b():
    print("== B. clean()：被顶替的镜像删掉，正被使用的跳过，当前的保留")
    latest = sdk._inspect(C.SDK_IMAGE)
    base_id = sdk._labels(latest).get("org.psl.sdk.base.id")
    base_ref = sdk._labels(latest).get("org.psl.sdk.base")
    old_tag, orphan_tag = "psl-sdk:hygiene-old-%d" % PID, "psl-sdk-base:hygiene-orphan-%d" % PID
    orphan_id = label_build(base_ref, orphan_tag, {"org.psl.rootfs.packages": "e" * 64})
    old_id = label_build(base_ref, old_tag, {"org.psl.kind": "sdk", "org.psl.sdk.lock": "f" * 64,
                                             "org.psl.sdk.base.id": orphan_id, "org.psl.sdk.base": orphan_tag})
    print("  假镜像：%s %s → 引用 %s %s" % (old_tag, old_id[7:19], orphan_tag, orphan_id[7:19]))
    removed, skipped = sdk.clean(dry_run=True)
    print("  --dry-run 将删除：" + "；".join(removed))
    check("dry-run 列出假的旧 SDK 镜像和它的底座", any(old_tag in r for r in removed) and any(orphan_tag in r for r in removed))
    check("dry-run 不列当前镜像和当前底座", not any(C.image_id(C.SDK_IMAGE)[7:19] in r for r in removed)
          and not any(base_id[7:19] in r for r in removed))
    check("dry-run 什么都没删", C.image_id(old_tag) == old_id and C.image_id(orphan_tag) == orphan_id)
    cname = "psl-sdk-hygiene-inuse-%d" % PID
    C.docker("run", "-d", "--rm", "--name", cname, "--pull", "never", "--platform", C.PLATFORM, "--network", "none",
             old_tag, "sleep", "300", capture=True)
    try:
        removed, skipped = sdk.clean(dry_run=False)
        print("  容器在用时：删除 %s；跳过 %s" % (removed, skipped))
        check("正被容器使用的旧 SDK 镜像被跳过（docker 拒绝删除）", C.image_id(old_id) == old_id
              and any(old_id[7:19] in s for s in skipped))
        check("它引用的底座也保留", C.image_id(orphan_id) == orphan_id)
    finally:
        C.docker("rm", "-f", cname, check=False, capture=True)
    removed, skipped = sdk.clean(dry_run=False)
    print("  容器停了以后：删除 %s；跳过 %s" % (removed, skipped))
    check("容器停了以后旧 SDK 镜像和它的底座都删掉", C.image_id(old_id) is None and C.image_id(orphan_id) is None)
    check("当前 psl-sdk:latest 和它的底座还在", C.image_id(C.SDK_IMAGE) == latest["Id"] and C.image_id(base_id) == base_id)


# ---------------------------------------------------------------- C
def part_c():
    print("== C. put_files：docker cp 失败 → PslError（带 docker 的错误输出）")
    files = sorted((p for p in C.PKG_CACHE.glob("*.pkg.tar.*") if not p.name.endswith(".sig")),
                   key=lambda p: -p.stat().st_size)[:2]
    ctr = sdk._Container.__new__(sdk._Container)
    ctr.name = "psl-sdk-hygiene-nonexistent-%d" % PID
    try:
        ctr.put_files("/tmp", [(p.name, p) for p in files])
        check("put_files 失败时抛 PslError", False, "没有抛异常")
    except C.PslError as e:
        msg = str(e)
        print("  " + msg[:300].replace("\n", " "))
        # docker 对不存在的容器报 'destination "<名字>:/tmp" must be a directory'（或 No such container）
        check("put_files 失败时抛 PslError（BrokenPipeError 被接住），带 docker 自己的错误输出",
              "docker cp" in msg and "BrokenPipeError" in msg and ctr.name in msg.split("）", 1)[-1])
    except BaseException as e:      # noqa: B902
        check("put_files 失败时抛 PslError", False, "抛了 %s: %s" % (type(e).__name__, e))


def main() -> int:
    print("python", sys.version.split()[0])
    sdk.sdk_image()
    part_a()
    part_b()
    part_c()
    print("\n%d 项失败" % len(FAILS) if FAILS else "\n全部通过")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
