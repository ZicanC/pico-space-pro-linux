#!/usr/bin/env python3
"""SDK 单元测试：不需要 Docker、不碰 stageA（用临时目录里的假 stageA 产物），几秒钟。
    /usr/bin/python3 devtools/sdk/tests/unit-test.py      （Python ≥3.9，只用标准库）
覆盖：包集合哈希的规范化（与 shell 管道一致）、rootfs 快照与 SHA256SUMS、锁头解析与 lock_problems
（ext4 字节变了不算问题）、rootfs 与锁定数据库一致性、只读查询（_input_problems / status / info_dict）不等
stageA 重建且只读一次 rootfs、配方哈希只覆盖进镜像的文件且不依赖 PSL_JOBS、
psl sdk run 的参数（exec 形式、-c、-n）、uid 映射的启用条件和 docker 参数、clean() 选哪些镜像删。
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

DEVTOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DEVTOOLS))

from psl import cli  # noqa: E402
from psl import common as C  # noqa: E402
from psl import sdk  # noqa: E402

MANIFEST = """# name version (pacman -Q, root=/build/root)
zlib 1:1.3.1-2
acl 2.4.0-1
bash 5.3.20-1
bash-completion 2.19.0-1

"""


def fake_stagea(root: Path, manifest: str = MANIFEST, ext4_sha: str = "a" * 64, lock_versions=None):
    """在 root 下造一份最小的 stageA 产物：out/rootfs/{packages.manifest,SHA256SUMS}、rootfs/packages.lock。"""
    rd = root / "out" / "rootfs"
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "packages.manifest").write_text(manifest)
    msha = hashlib.sha256(manifest.encode()).hexdigest()
    (rd / "SHA256SUMS").write_text("%s  psl-rootfs-aarch64.ext4\n%s  psl-rootfs-aarch64.erofs\n%s  packages.manifest\n"
                                   % (ext4_sha, "b" * 64, msha))
    (root / "rootfs").mkdir(parents=True, exist_ok=True)
    vers = lock_versions
    if vers is None:
        vers = {}
        for line in manifest.splitlines():
            if line.strip() and not line.startswith("#"):
                n, v = line.split()[:2]
                vers[n] = v
    lines = ["# lock", "#db core %s" % ("c" * 64), "#db extra %s" % ("d" * 64), "# repo name version filename sha256"]
    lines += ["core %s %s %s-%s.pkg.tar.xz %s" % (n, v, n, v, "e" * 64) for n, v in sorted(vers.items())]
    (root / "rootfs" / "packages.lock").write_text("\n".join(lines) + "\n")


class StageA(unittest.TestCase):
    """用假的 stageA 目录（patch common.stagea_paths 的根）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-sdk-unit-"))
        self.root = self.tmp / "stageA"
        fake_stagea(self.root)
        real = C.stagea_paths

        def paths():
            d = real()
            return {k: Path(str(v).replace(str(C.STAGEA), str(self.root))) for k, v in d.items()}
        self.p = mock.patch.object(C, "stagea_paths", paths)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(str(self.tmp), ignore_errors=True)


class PackageSetHash(StageA):
    def test_matches_shell_pipeline(self):
        """宿主的规范化 = grep -v '^#' | awk 'NF {print $1\" \"$2}' | LC_ALL=C sort | sha256sum（容器里的
        build-sdk.sh 就这么算）。最后一步在这里用 hashlib：shasum 是 perl 脚本，精简安装的 Linux 宿主（没有 perl）
        上没有它，而宿主依赖只应有 python3（selftest 的 unit 步骤也跑这个测试）。"""
        _, pkgs = sdk.rootfs_snapshot(wait=0)
        man = self.root / "out" / "rootfs" / "packages.manifest"
        normalized = subprocess.run("grep -v '^#' '%s' | awk 'NF {print $1\" \"$2}' | LC_ALL=C sort" % man,
                                    shell=True, stdout=subprocess.PIPE, check=True).stdout
        self.assertEqual(sdk.package_set_hash(pkgs), hashlib.sha256(normalized).hexdigest())
        # "bash" 与 "bash-completion"：空格（0x20）排在 "-"（0x2d）前，同 C 排序
        self.assertEqual(len(pkgs), 4)

    def test_independent_of_order_header_and_ext4(self):
        a = sdk.package_set_hash({"b": "1", "a": "2"})
        self.assertEqual(a, sdk.package_set_hash({"a": "2", "b": "1"}))
        self.assertNotEqual(a, sdk.package_set_hash({"a": "2", "b": "1.1"}))
        _, p1 = sdk.rootfs_snapshot(wait=0)
        # 同样的包集合、不同的 ext4 sha256 和清单头注释、乱序 → 同一个哈希
        reordered = "# other header\nbash-completion 2.19.0-1\nbash 5.3.20-1\nacl 2.4.0-1\nzlib 1:1.3.1-2\n"
        fake_stagea(self.root, manifest=reordered, ext4_sha="f" * 64)
        sha2, p2 = sdk.rootfs_snapshot(wait=0)
        self.assertEqual(sha2, "f" * 64)
        self.assertEqual(sdk.package_set_hash(p1), sdk.package_set_hash(p2))

    def test_snapshot_refuses_inconsistent_manifest(self):
        man = self.root / "out" / "rootfs" / "packages.manifest"
        man.write_text(MANIFEST + "extra 1-1\n")                  # SHA256SUMS 还是旧的（stageA 正在重建）
        with self.assertRaises(C.PslError) as cm:
            sdk.rootfs_snapshot(wait=0)
        self.assertIn("SHA256SUMS", str(cm.exception))


class LockProblems(StageA):
    def write_lock(self, rootfs_line: str) -> dict:
        names = sdk.read_toplevel()
        txt = "\n".join(["# x", "#db core %s" % ("c" * 64), "#db extra %s" % ("d" * 64), rootfs_line,
                         "#toplevel %s %s" % (sdk.toplevel_hash(names), " ".join(names)),
                         "core cmake 4.5.1-1 cmake-4.5.1-1-aarch64.pkg.tar.xz %s" % ("1" * 64)]) + "\n"
        p = self.tmp / "packages.lock"
        p.write_text(txt)
        return sdk.parse_lock(p)

    def test_new_format_ok_and_ext4_bytes_do_not_matter(self):
        _, pkgs = sdk.rootfs_snapshot(wait=0)
        pset = sdk.package_set_hash(pkgs)
        lock = self.write_lock("#rootfs-packages %s" % pset)
        dbs = {"core": "c" * 64, "extra": "d" * 64}
        self.assertEqual(sdk.lock_problems(lock, dbs, pset), [])
        # stageA 用同样的包重建 rootfs（ext4 变了）：包集合哈希不变 → 仍然没有问题
        fake_stagea(self.root, ext4_sha="9" * 64)
        _, pkgs2 = sdk.rootfs_snapshot(wait=0)
        self.assertEqual(sdk.lock_problems(lock, dbs, sdk.package_set_hash(pkgs2)), [])

    def test_relock_needed(self):
        _, pkgs = sdk.rootfs_snapshot(wait=0)
        pset = sdk.package_set_hash(pkgs)
        dbs = {"core": "c" * 64, "extra": "d" * 64}
        lock = self.write_lock("#rootfs-packages %s" % pset)
        self.assertTrue(any("同步数据库" in p for p in sdk.lock_problems(lock, {"core": "0" * 64, "extra": "d" * 64}, pset)))
        pkgs["acl"] = "2.4.1-1"                                    # 包集合变了
        self.assertTrue(any("包集合" in p for p in sdk.lock_problems(lock, dbs, sdk.package_set_hash(pkgs))))
        legacy = self.write_lock("#rootfs %s" % ("a" * 64))          # 旧格式：绑定 ext4 字节
        probs = sdk.lock_problems(legacy, dbs, pset)
        self.assertTrue(any("旧格式" in p for p in probs), probs)
        self.assertEqual(legacy["legacy_rootfs"], "a" * 64)

    def test_real_lock_parses(self):
        lock = sdk.parse_lock()
        self.assertEqual(len(lock["rootfs_packages"] or ""), 64, "sdk/packages.lock 应当是新格式")
        self.assertIsNone(lock["legacy_rootfs"])
        self.assertGreater(len(lock["entries"]), 0)


class RootfsVsDb(StageA):
    def test_consistent(self):
        _, pkgs = sdk.rootfs_snapshot(wait=0)
        self.assertEqual(sdk.rootfs_db_problems(pkgs), [])

    def test_version_mismatch_and_extra_package(self):
        vers = {"zlib": "1:1.3.1-2", "acl": "2.4.0-0", "bash": "5.3.20-1", "bash-completion": "2.19.0-1",
                "only-in-lock": "1-1"}
        fake_stagea(self.root, lock_versions=vers)
        _, pkgs = sdk.rootfs_snapshot(wait=0)
        probs = sdk.rootfs_db_problems(pkgs)
        self.assertEqual(len(probs), 1)
        self.assertIn("acl rootfs=2.4.0-1 锁=2.4.0-0", probs[0])
        self.assertIn("only-in-lock", probs[0])
        self.assertIn("重建 rootfs", probs[0])


class InputProblems(StageA):
    """只读查询（status / info / doctor）不等 stageA 重建：清单与 SHA256SUMS 不一致时立刻报告（wait=0），
    info_dict 只读一次 rootfs。time.sleep 被换成报错：谁要是又去等（rootfs_snapshot 默认最多等 30 秒），测试立刻失败。"""

    NO_WAIT = AssertionError("只读查询不应等 stageA 重建（rootfs_snapshot 应当 wait=0）")

    def setUp(self):
        super().setUp()
        self.stack = mock.patch.multiple(sdk, check_lock_dbs=mock.DEFAULT, _inspect=mock.DEFAULT)
        mocks = self.stack.start()
        mocks["check_lock_dbs"].return_value = {"core": "c" * 64, "extra": "d" * 64}
        mocks["_inspect"].return_value = None
        self.p_docker = mock.patch.object(C, "docker", return_value=subprocess.CompletedProcess([], 0, "", ""))
        self.p_docker.start()

    def tearDown(self):
        self.p_docker.stop()
        self.stack.stop()
        super().tearDown()

    def break_manifest(self):
        (self.root / "out" / "rootfs" / "packages.manifest").write_text(MANIFEST + "extra 1-1\n")

    def test_input_problems_do_not_wait_for_stagea(self):
        self.break_manifest()                                       # SHA256SUMS 还是旧的（stageA 正在重建）
        t0 = time.time()
        with mock.patch.object(sdk.time, "sleep", side_effect=self.NO_WAIT):
            probs = sdk._input_problems()
            st = sdk.status()
            info = sdk.info_dict()
        self.assertLess(time.time() - t0, 10)
        self.assertTrue(any("SHA256SUMS" in p for p in probs), probs)
        self.assertFalse(st["up_to_date"])
        self.assertTrue(any("SHA256SUMS" in p for p in info["problems"]), info["problems"])
        self.assertIsNone(info["rootfs_packages_sha256"])

    def test_info_dict_reads_the_rootfs_once(self):
        calls = []
        real = sdk.rootfs_snapshot

        def counting(*a, **kw):
            calls.append(kw["wait"] if "wait" in kw else (a[0] if a else "默认"))
            return real(*a, **kw)
        with mock.patch.object(sdk, "rootfs_snapshot", counting), \
                mock.patch.object(sdk.time, "sleep", side_effect=self.NO_WAIT):
            d = sdk.info_dict()
        self.assertEqual(calls, [0], "info_dict 只读一次 rootfs（同一份快照传给 _input_problems），而且不等")
        self.assertEqual(d["rootfs_packages"], 4)
        _, pkgs = real(wait=0)
        self.assertEqual(d["rootfs_packages_sha256"], sdk.package_set_hash(pkgs))
        self.assertFalse(d["up_to_date"])                           # 没有镜像（_inspect → None）


class Recipe(unittest.TestCase):
    def test_recipe_is_exactly_the_copied_files(self):
        files = sdk._recipe_files()
        rels = [r for r, _ in files]
        self.assertIn("in-container/entry.sh", rels)
        self.assertNotIn("in-container/export-rootfs.sh", rels)   # 属于底座配方
        with mock.patch.object(sdk, "mirror_conf", return_value={"mirror": "m", "repos": []}), \
                mock.patch.object(C, "stagea_paths", return_value={"lock_db": Path("/nonexistent"),
                                                                  "rootfs_manifest": sdk.PACKAGES_TXT}):
            data = sdk._inputs({"A": 1}, with_lock=False)
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            src = sorted(m.name[len("psl-sdk/src/"):] for m in tf.getmembers()
                         if m.isfile() and m.name.startswith("psl-sdk/src/"))
        self.assertEqual(src, sorted(rels))

    def test_recipe_changes_with_files_and_base_recipe_not_with_jobs(self):
        h = sdk.recipe_sha256()
        with mock.patch.object(C, "JOBS", C.JOBS + 3):
            self.assertEqual(sdk.recipe_sha256(), h, "PSL_JOBS 不应进入配方（镜像里不烤入并行度）")
        with mock.patch.object(sdk, "base_recipe_sha256", return_value="0" * 64):
            self.assertNotEqual(sdk.recipe_sha256(), h, "底座配方变了，SDK 配方也要变")
        b = sdk.base_recipe_sha256()
        with mock.patch.object(sdk, "BASE_RECIPE_VERSION", "999"):
            self.assertNotEqual(sdk.base_recipe_sha256(), b, "底座配方版本号要进底座配方哈希")
            self.assertNotEqual(sdk.recipe_sha256(), h)


class RunArgs(unittest.TestCase):
    def parse(self, *argv):
        a, rest = cli.build_parser().parse_known_args(["sdk", "run"] + list(argv))
        self.assertEqual(rest, [])
        return a

    def test_exec_form_always(self):
        self.assertEqual(sdk.run_command(self.parse("--", "/work/my dir/run.sh")), ["/work/my dir/run.sh"])
        self.assertEqual(sdk.run_command(self.parse("--", "sh", "-c", "echo hi; exit 3")),
                         ["sh", "-c", "echo hi; exit 3"])
        self.assertEqual(sdk.run_command(self.parse("echo", "-n", "x")), ["echo", "-n", "x"])

    def test_dash_c_and_no_stdin(self):
        a = self.parse("-c", "echo $HOME | wc -c")
        self.assertEqual(sdk.run_command(a), "echo $HOME | wc -c")
        self.assertFalse(a.no_stdin)
        a = self.parse("-n", "--", "cc", "a b.c")
        self.assertTrue(a.no_stdin)
        self.assertEqual(sdk.run_command(a), ["cc", "a b.c"])
        for bad in (("-c", "x", "--", "y"), ()):
            with self.assertRaises(C.PslError) as cm:
                sdk.run_command(self.parse(*bad))
            self.assertEqual(cm.exception.code, 2)


class UidMap(unittest.TestCase):
    def env(self, **kw):
        e = {k: v for k, v in os.environ.items() if not k.startswith("PSL_SDK_FORCE_")}
        e.update(kw)
        return mock.patch.dict(os.environ, e, clear=True)

    def test_activation(self):
        with self.env(), mock.patch.object(sys, "platform", "darwin"):
            self.assertIsNone(sdk.uid_map())
        for uid, want in ((1000, None), (0, None), (1001, (1001, 1001))):
            with self.env(), mock.patch.object(sys, "platform", "linux"), \
                    mock.patch.object(os, "getuid", return_value=uid), mock.patch.object(os, "getgid", return_value=uid):
                self.assertEqual(sdk.uid_map(), want, uid)
        with self.env(PSL_SDK_FORCE_UID="1001"), mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(sdk.uid_map(), (1001, 1001))
        with self.env(PSL_SDK_FORCE_UID="1001", PSL_SDK_FORCE_GID="100"):
            self.assertEqual(sdk.uid_map(), (1001, 100))
        with self.env(PSL_SDK_FORCE_UID="abc"):
            with self.assertRaises(C.PslError):
                sdk.uid_map()

    def args(self, labels, user="psl", **envkw):
        with self.env(**envkw), mock.patch.object(C, "ensure_network", return_value="psl-net"):
            return sdk._run_args(["id"], image="img", labels=labels, user=user, keys=False)

    def test_docker_args(self):
        new = {"org.psl.sdk.entry": sdk.ENTRY_IN}
        with mock.patch.object(sys, "platform", "darwin"):         # macOS 默认：不变（不看宿主的 uid）
            a = self.args(new)
        self.assertIn("psl", a[a.index("-u") + 1])
        self.assertNotIn("--entrypoint", a)
        a = self.args(new, PSL_SDK_FORCE_UID="1001")
        self.assertEqual(a[a.index("-u") + 1], "0:0")
        self.assertEqual(a[a.index("--entrypoint") + 1], sdk.ENTRY_IN)
        self.assertIn("PSL_HOST_UID=1001", a)
        self.assertIn("PSL_HOST_GID=1001", a)
        self.assertEqual(a[-2:], ["img", "id"])
        a = self.args(new, user="root", PSL_SDK_FORCE_UID="1001")  # --root 不映射
        self.assertEqual(a[a.index("-u") + 1], "root")
        self.assertNotIn("--entrypoint", a)
        sdk._warned.discard("entry")
        with mock.patch.object(C, "warn") as warn:
            a = self.args({}, PSL_SDK_FORCE_UID="1001")           # 旧镜像没有 entry.sh：退回 -u psl 并警告
        self.assertEqual(a[a.index("-u") + 1], "psl")
        self.assertNotIn("--entrypoint", a)
        self.assertTrue(any("entry.sh" in c[0][0] for c in warn.call_args_list))


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class BuildOrder(unittest.TestCase):
    """build()：先核对输入和锁、做“已是最新”检查，需要构建时才 ensure_base（不再先导出 1.15 GB 的底座再报错）。"""

    class Built(Exception):
        pass

    def run_build(self, image_recipe, lock_hdr=None, db_probs=(), relock=False):
        pkgs = {"acl": "2.4.0-1", "bash": "5.3.20-1"}
        pset = sdk.package_set_hash(pkgs)
        dbs = {"core": "c" * 64}
        lock = {"db": dict(dbs), "rootfs_packages": pset, "legacy_rootfs": None,
                "toplevel": sdk.toplevel_hash(sdk.read_toplevel()), "toplevel_names": [],
                "entries": [("core", "cmake", "4.5.1-1", "cmake.pkg.tar.xz", "1" * 64)]}
        lock.update(lock_hdr or {})
        calls = []

        def ensure_base(*a, **kw):
            calls.append("ensure_base")
            raise self.Built()

        meta = {"Id": "sha256:" + "5" * 64, "Config": {"Labels": {"org.psl.sdk.recipe": image_recipe}}}
        with mock.patch.object(sdk, "_BuildLock", _NoLock), \
                mock.patch.object(sdk, "check_lock_dbs", return_value=dbs), \
                mock.patch.object(sdk, "rootfs_snapshot", return_value=("a" * 64, pkgs)), \
                mock.patch.object(sdk, "rootfs_db_problems", return_value=list(db_probs)), \
                mock.patch.object(sdk, "parse_lock", return_value=lock), \
                mock.patch.object(sdk, "lock_sha256", return_value="7" * 64), \
                mock.patch.object(sdk, "recipe_sha256", return_value="r" * 64), \
                mock.patch.object(sdk, "_inspect", return_value=meta), \
                mock.patch.object(sdk, "_tag_latest", side_effect=lambda ref: calls.append("tag") or False), \
                mock.patch.object(sdk, "ensure_base", side_effect=ensure_base), \
                mock.patch.object(sdk, "relock", side_effect=lambda *a: calls.append("relock")):
            try:
                return sdk.build(relock_first=relock), calls
            except (C.PslError, self.Built) as e:
                return e, calls

    def test_noop_never_touches_the_base(self):
        got, calls = self.run_build("r" * 64)
        self.assertEqual(got, "psl-sdk:" + "7" * 12)
        self.assertNotIn("ensure_base", calls)
        self.assertIn("tag", calls)

    def test_bad_lock_fails_before_the_base(self):
        got, calls = self.run_build("r" * 64, lock_hdr={"rootfs_packages": None, "legacy_rootfs": "a" * 64})
        self.assertIsInstance(got, C.PslError)
        self.assertIn("--relock", str(got))
        self.assertEqual(calls, [])

    def test_rootfs_db_mismatch_fails_first(self):
        got, calls = self.run_build("r" * 64, db_probs=["stageA rootfs 与 stageA 的锁定数据库不一致"])
        self.assertIsInstance(got, C.PslError)
        self.assertEqual(calls, [])

    def test_recipe_change_builds(self):
        got, calls = self.run_build("x" * 64)
        self.assertIsInstance(got, self.Built)
        self.assertEqual(calls, ["ensure_base"])

    def test_relock_needs_the_base_first(self):
        got, calls = self.run_build("r" * 64, relock=True)
        self.assertIsInstance(got, self.Built)
        self.assertEqual(calls, ["ensure_base"])


def img(i, tags, kind="sdk", **labels):
    lab = {"org.psl.kind": kind}
    lab.update({k.replace("_", "."): v for k, v in labels.items()})
    return {"Id": "sha256:%064d" % i, "RepoTags": tags, "Config": {"Labels": lab}, "Created": "2026-12-10T00:00:%02dZ" % i}


class Clean(unittest.TestCase):
    def run_clean(self, sdk_imgs, bases, lock_sha, latest_id, in_use=()):
        removed_refs = []
        ids = {t: m["Id"] for m in sdk_imgs + bases for t in m["RepoTags"]}
        ids.update({m["Id"]: m["Id"] for m in sdk_imgs + bases})

        def image_id(ref):
            if ref in (C.SDK_IMAGE, "psl-sdk:latest"):
                return latest_id
            return ids.get(ref)

        def rmi(ref):
            iid = ids.get(ref)
            if iid in in_use:
                return False, "conflict: image is being used by running container"
            removed_refs.append(ref)
            return True, ""

        with mock.patch.object(sdk, "lock_sha256", return_value=lock_sha), \
                mock.patch.object(sdk, "_images", side_effect=lambda kind, *a: sdk_imgs if kind == "sdk" else bases), \
                mock.patch.object(C, "image_id", side_effect=image_id), \
                mock.patch.object(sdk, "_rmi", side_effect=rmi), \
                mock.patch.object(sdk, "_clean_download_dirs", return_value=0):
            removed, skipped = sdk.clean(dry_run=False)
        return removed_refs, removed, skipped

    def test_selection(self):
        cur = "1" * 64
        base_cur = img(10, ["psl-sdk-base:aaaa"], kind="sdk-base")
        base_old = img(11, ["psl-sdk-base:bbbb"], kind="sdk-base")
        base_tmp = img(12, ["psl-sdk-base:cccc-unverified"], kind="sdk-base")
        latest = img(1, ["psl-sdk:" + cur[:12]], org_psl_sdk_lock=cur, org_psl_sdk_base_id=base_cur["Id"])
        old = img(2, ["psl-sdk:" + "2" * 12], org_psl_sdk_lock="2" * 64, org_psl_sdk_base_id=base_old["Id"])
        dangling = img(3, [], org_psl_sdk_lock=cur)
        user_tagged = img(4, ["mysdk:keep", "psl-sdk:" + "4" * 12], org_psl_sdk_lock="4" * 64)
        refs, removed, skipped = self.run_clean([latest, old, dangling, user_tagged], [base_cur, base_old, base_tmp],
                                                cur, latest["Id"])
        self.assertNotIn("psl-sdk:" + cur[:12], refs)               # 当前镜像保留
        self.assertIn("psl-sdk:" + "2" * 12, refs)                 # 锁不是当前的 → 删
        self.assertIn(dangling["Id"], refs)                        # 没有标签的 → 删
        self.assertIn("psl-sdk:" + "4" * 12, refs)                 # 只去掉我们的标签
        self.assertNotIn("mysdk:keep", refs)                       # 别人的标签不碰
        self.assertTrue(any("mysdk:keep" in s for s in skipped))
        self.assertNotIn("psl-sdk-base:aaaa", refs)                # 当前镜像引用的底座保留
        self.assertIn("psl-sdk-base:bbbb", refs)                   # 只被删掉的旧镜像引用 → 删
        self.assertIn("psl-sdk-base:cccc-unverified", refs)        # 没核对完的导入 → 删

    def test_in_use_is_skipped_and_its_base_kept(self):
        cur = "1" * 64
        base_cur = img(10, ["psl-sdk-base:aaaa"], kind="sdk-base")
        base_old = img(11, ["psl-sdk-base:bbbb"], kind="sdk-base")
        latest = img(1, ["psl-sdk:" + cur[:12]], org_psl_sdk_lock=cur, org_psl_sdk_base_id=base_cur["Id"])
        old = img(2, ["psl-sdk:" + "2" * 12], org_psl_sdk_lock="2" * 64, org_psl_sdk_base="psl-sdk-base:bbbb")
        refs, removed, skipped = self.run_clean([latest, old], [base_cur, base_old], cur, latest["Id"],
                                                in_use={old["Id"]})
        self.assertEqual(refs, [])
        self.assertTrue(any("being used" in s for s in skipped), skipped)

    def test_latest_is_never_removed_even_if_lock_moved(self):
        """锁改了但还没构建：psl-sdk:latest 指向的镜像（别人正在用）不删。"""
        latest = img(1, ["psl-sdk:" + "1" * 12], org_psl_sdk_lock="1" * 64)
        refs, removed, skipped = self.run_clean([latest], [], "9" * 64, latest["Id"])
        self.assertEqual(refs, [])


if __name__ == "__main__":
    print("python", sys.version.split()[0])
    unittest.main(verbosity=2)
