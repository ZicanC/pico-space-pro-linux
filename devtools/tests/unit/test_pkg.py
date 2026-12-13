"""psl.pkg：包文件名、仓库数据库、清理、发布结果、版本比较与版本决定、输入哈希、容器里的版本决定步骤、
registered.json、状态文件的更新（发布历史）、build() / remove() 的宿主部分（容器换成 FakeSdk）。

不需要 docker：仓库数据库用 tarfile 现造（out/ 之外不放任何二进制或压缩文件）。
"""
import argparse
import contextlib
import fcntl
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import pkg  # noqa: E402

# 命令行的默认后端是 Builder VM（M5.8）；这里的命令行测试换掉的是 docker 容器层，所以固定用 docker 后端
# （Builder VM 后端的分派在 test_builder_sdk.py 里测）。
os.environ["PSL_BUILD_BACKEND"] = "docker"


def _desc(name, version, filename, sha, base=None, depends=("bash", "systemd")):
    return ("%%FILENAME%%\n%s\n\n%%NAME%%\n%s\n\n%%BASE%%\n%s\n\n%%VERSION%%\n%s\n\n%%DESC%%\ntest package\n\n"
            "%%CSIZE%%\n10\n\n%%ISIZE%%\n20\n\n%%SHA256SUM%%\n%s\n\n%%ARCH%%\nany\n\n%%BUILDDATE%%\n1796942970\n\n"
            "%%DEPENDS%%\n%s\n\n" % (filename, name, base or name, version, sha, "\n".join(depends)))


class TempRepo:
    """临时的 out/repo：C.REPO_DIR 指向它，psl-local 里放假的包文件和用 tarfile 造的数据库。"""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="psl-test-pkg-"))
        self.old = C.REPO_DIR
        C.REPO_DIR = self.root / "repo"
        self.dir = pkg.repo_dir()
        self.dir.mkdir(parents=True)

    def add_file(self, filename, data=None):
        data = data if data is not None else ("contents of " + filename).encode()
        (self.dir / filename).write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def write_db(self, registered):
        """registered: [(name, version, filename, sha256[, depends])]"""
        db = self.dir / pkg.DB_NAME
        with tarfile.open(str(db), "w:gz") as tf:
            for row in registered:
                name, ver, fn, sha = row[:4]
                d = tarfile.TarInfo("%s-%s" % (name, ver))
                d.type = tarfile.DIRTYPE
                d.mode = 0o755
                tf.addfile(d)
                body = (_desc(name, ver, fn, sha, depends=row[4]) if len(row) > 4 else _desc(name, ver, fn, sha)).encode()
                ti = tarfile.TarInfo("%s-%s/desc" % (name, ver))
                ti.size = len(body)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(body))
        return db

    def close(self):
        C.REPO_DIR = self.old
        shutil.rmtree(str(self.root), ignore_errors=True)


class VercmpTest(unittest.TestCase):
    # pacman 的 test/util/vercmptest.sh（期望值是 vercmp(a, b)；反过来应当取反）
    CASES = [
        ("1.5.0", "1.5.0", 0), ("1.5.1", "1.5.0", 1), ("1.5.1", "1.5", 1),
        ("1.5.0-1", "1.5.0-1", 0), ("1.5.0-1", "1.5.0-2", -1), ("1.5.0-1", "1.5.1-1", -1),
        ("1.5.0-2", "1.5.1-1", -1), ("1.5-1", "1.5.1-1", -1), ("1.5-2", "1.5.1-1", -1),
        ("1.5-2", "1.5.1-2", -1), ("1.5", "1.5-1", 0), ("1.5-1", "1.5", 0), ("1.1-1", "1.1", 0),
        ("1.0-1", "1.1", -1), ("1.1-1", "1.0", 1), ("1.5b-1", "1.5-1", -1), ("1.5b", "1.5", -1),
        ("1.5b-1", "1.5", -1), ("1.5b", "1.5.1", -1), ("1.0a", "1.0alpha", -1), ("1.0alpha", "1.0b", -1),
        ("1.0b", "1.0beta", -1), ("1.0beta", "1.0rc", -1), ("1.0rc", "1.0", -1), ("1.5.a", "1.5", 1),
        ("1.5.b", "1.5.a", 1), ("1.5.1", "1.5.b", 1), ("1.5.b-1", "1.5.b", 0), ("1.5-1", "1.5.b", -1),
        ("2.0", "2_0", 0), ("2.0_a", "2_0.a", 0), ("2.0a", "2.0.a", -1), ("2___a", "2_a", 1),
        ("0:1.0", "0:1.0", 0), ("0:1.0", "0:1.1", -1), ("1:1.0", "0:1.0", 1), ("1:1.0", "0:1.1", 1),
        ("1:1.0", "2:1.1", -1), ("1:1.0", "0:1.0-1", 1), ("1:1.0-1", "0:1.1-1", 1), ("0:1.0", "1.0", 0),
        ("0:1.0", "1.1", -1), ("0:1.1", "1.0", 1), ("1:1.0", "1.0", 1), ("1:1.0", "1.1", 1),
        ("1:1.1", "1.1", 1),
        # psl 的版本形式：<上游>.r<YYYYMMDD>.<HHMMSS>-<pkgrel>
        ("25.1.0.r20261210.225022-1", "25.1.0.r20261210.224844-1", 1),
        ("25.1.0.r20261210.224844-2", "25.1.0.r20261210.224844-1", 1),
        ("25.1.0.r20261211.000001-1", "25.1.0.r20261210.235959-7", 1),
        ("0.1.0.r20261210.223451-1", "0.1.0-1", 1),
    ]

    def test_table(self):
        for a, b, want in self.CASES:
            self.assertEqual(pkg.vercmp(a, b), want, "vercmp(%s, %s)" % (a, b))
            self.assertEqual(pkg.vercmp(b, a), -want, "vercmp(%s, %s)" % (b, a))

    def test_parse_and_bump(self):
        self.assertEqual(pkg.parse_evr("2:1.0-3"), ("2", "1.0", "3"))
        self.assertEqual(pkg.parse_evr("1.0"), ("0", "1.0", None))
        self.assertEqual(pkg.parse_evr(":1.0-1"), ("0", "1.0", "1"))
        self.assertEqual(pkg.bump_pkgrel("1.0-1"), "1.0-2")
        self.assertEqual(pkg.bump_pkgrel("3:1.0-9"), "3:1.0-10")
        self.assertEqual(pkg.bump_pkgrel("1.0-2.1"), "1.0-3")
        self.assertEqual(pkg.join_version("0", "1.0", "1"), "1.0-1")
        self.assertEqual(pkg.join_version("2", "1.0", "1"), "2:1.0-1")


class DecideVersionTest(unittest.TestCase):
    D = staticmethod(pkg.decide_version)

    def test_new_package(self):
        self.assertEqual(self.D("1.0-1", False, None, False, True), ("build", "1.0-1", "new"))

    def test_unchanged_inputs_keep_version_even_if_mtime_moved(self):
        # 只是 touch 过：pkgver() 给出更新的版本，但输入没变 → 不构建，版本不变
        self.assertEqual(self.D("0.1.0.r20261211.000000-1", True, "0.1.0.r20261210.000000-1", True, True),
                         ("skip", "0.1.0.r20261210.000000-1", "unchanged"))
        self.assertEqual(self.D("1.0-1", False, "1.0-3", True, True, rebuild=True),
                         ("verify", "1.0-3", "unchanged-rebuild"))

    def test_repair_broken_file_same_version(self):
        self.assertEqual(self.D("1.0-1", False, "1.0-3", True, False), ("build", "1.0-3", "repair"))

    def test_newer_version_wins(self):
        self.assertEqual(self.D("0.1.0.r20261211.000000-1", True, "0.1.0.r20261210.000000-4", False, True),
                         ("build", "0.1.0.r20261211.000000-1", "newer"))
        self.assertEqual(self.D("1.1-1", False, "1.0-5", False, True), ("build", "1.1-1", "newer"))

    def test_derived_version_went_down_is_bumped(self):
        # 源码从备份恢复（修改时间变旧）但内容变了：沿用登记的 pkgver，pkgrel + 1
        self.assertEqual(self.D("0.1.0.r20261201.000000-1", True, "0.1.0.r20261210.000000-1", False, True),
                         ("build", "0.1.0.r20261210.000000-2", "bumped"))
        # 内容变了而修改时间相同
        self.assertEqual(self.D("0.1.0.r20261210.000000-1", True, "0.1.0.r20261210.000000-2", False, True),
                         ("build", "0.1.0.r20261210.000000-3", "bumped"))

    def test_static_same_pkgver_changed_content_is_bumped(self):
        self.assertEqual(self.D("0.1.0-1", False, "0.1.0-1", False, True), ("build", "0.1.0-2", "bumped"))
        self.assertEqual(self.D("0.1.0-1", False, "0.1.0-4", False, True), ("build", "0.1.0-5", "bumped"))
        self.assertEqual(self.D("1:0.1.0-1", False, "1:0.1.0-2", False, True), ("build", "1:0.1.0-3", "bumped"))

    def test_static_older_pkgver_is_refused_unless_allowed(self):
        with self.assertRaises(pkg.VersionRefused) as cm:
            self.D("0.9-1", False, "1.0-1", False, True)
        msg = str(cm.exception)
        self.assertIn("--allow-older", msg)
        self.assertIn("epoch", msg)
        self.assertEqual(self.D("0.9-1", False, "1.0-1", False, True, allow_older=True),
                         ("build", "0.9-1", "older-allowed"))
        # epoch 更低也是回退
        with self.assertRaises(pkg.VersionRefused):
            self.D("2.0-1", False, "1:1.0-1", False, True)

    def test_allow_older_never_reuses_a_published_version(self):
        # 回退到 0.0.9-1 之后内容又变了、pkgver 还是 0.0.9：不能再发一个内容不同的 0.0.9-1
        self.assertEqual(self.D("0.0.9-1", False, "0.1.0-3", False, True, allow_older=True,
                                current="0.0.9-1", published=["0.0.9-1", "0.1.0-3"]),
                         ("build", "0.0.9-2", "older-allowed"))
        self.assertEqual(self.D("0.0.9-1", False, "0.1.0-3", False, True, allow_older=True,
                                current="0.0.9-1", published=["0.0.9-1", "0.0.9-2", "0.1.0-3"]),
                         ("build", "0.0.9-3", "older-allowed"))
        with self.assertRaises(pkg.VersionRefused) as cm:
            self.D("0.0.9-1", False, "0.1.0-3", False, True, current="0.0.9-1")
        self.assertIn("0.1.0-3", str(cm.exception))
        self.assertIn("现在登记的是 0.0.9-1", str(cm.exception))

    def test_refusal_says_where_the_compared_version_comes_from(self):
        def refused(current):
            with self.assertRaises(pkg.VersionRefused) as cm:
                self.D("0.9-1", False, "1.0-3", False, True, current=current)
            return str(cm.exception)
        self.assertIn("比psl-local 里登记的 1.0-3旧", refused("1.0-3"))
        # psl-local 里没有这个包（例如仓库目录被删、状态文件还在）：1.0-3 只来自发布历史，不能说成 psl-local 里登记的
        msg = refused(None)
        self.assertIn("发布过的最高版本 1.0-3（psl-local 里现在没有这个包）", msg)
        self.assertNotIn("psl-local 里登记的", msg)
        self.assertIn("发布过的最高版本 1.0-3（psl-local 现在登记的是 0.9-2）", refused("0.9-2"))

    def test_unchecked_registered_package_is_verified(self):
        self.assertEqual(self.D("1.0-1", False, "1.0-3", True, True, unchecked=True),
                         ("verify", "1.0-3", "unchecked"))
        self.assertEqual(self.D("1.0-1", False, "1.0-3", True, False, unchecked=True),
                         ("build", "1.0-3", "repair"))


class RepoTest(unittest.TestCase):
    def setUp(self):
        self.r = TempRepo()

    def tearDown(self):
        self.r.close()

    def test_split_pkgfile(self):
        sp = pkg.split_pkgfile
        self.assertEqual(sp("psl-devkit-0.1.0-1-any.pkg.tar.zst"), ("psl-devkit", "0.1.0-1", "any"))
        self.assertEqual(sp("monado-pico-25.1.0.r20261210.224844-1-aarch64.pkg.tar.zst"),
                         ("monado-pico", "25.1.0.r20261210.224844-1", "aarch64"))
        self.assertEqual(sp("foo-bar-2:1.0-3-aarch64.pkg.tar.xz"), ("foo-bar", "2:1.0-3", "aarch64"))
        self.assertEqual(sp("foo-1.0-1-any.pkg.tar"), ("foo", "1.0-1", "any"))
        self.assertIsNone(sp("foo-1.0-1-any.pkg.tar.zst.sig"))
        self.assertIsNone(sp(".foo-1.0-1-any.pkg.tar.zst.part-psl"))
        self.assertIsNone(sp("psl-local.db.tar.gz"))
        self.assertIsNone(sp("README.md"))

    def test_read_repo_and_verify(self):
        sha_a = self.r.add_file("a-1.0-1-any.pkg.tar.zst")
        sha_b = self.r.add_file("b-2:0.5-1-any.pkg.tar.zst")
        self.r.add_file("c-1-1-any.pkg.tar.zst")
        self.r.write_db([("a", "1.0-1", "a-1.0-1-any.pkg.tar.zst", sha_a),
                         ("b", "2:0.5-1", "b-2:0.5-1-any.pkg.tar.zst", "0" * 64),
                         ("c", "1-1", "c-1-1-any.pkg.tar.zst", "1" * 64),
                         ("d", "1-1", "d-1-1-any.pkg.tar.zst", "2" * 64)])
        e = pkg.read_repo()
        self.assertEqual(sorted(e), ["a", "b", "c", "d"])
        self.assertEqual(e["a"]["version"], "1.0-1")
        self.assertEqual(e["a"]["depends"], ["bash", "systemd"])
        self.assertEqual(e["a"]["csize"], 10)
        self.assertTrue(e["a"]["file_exists"])
        self.assertFalse(e["d"]["file_exists"])
        self.assertNotIn("file_status", e["a"])
        v = pkg.read_repo(verify=True)
        self.assertEqual({n: x["file_status"] for n, x in v.items()},
                         {"a": "ok", "b": "mismatch", "c": "mismatch", "d": "missing"})
        self.assertEqual(pkg.verify_repo(), {"a": "ok", "b": "mismatch", "c": "mismatch", "d": "missing"})
        self.assertNotEqual(sha_b, "0" * 64)

    def test_read_repo_empty_and_corrupt(self):
        self.assertEqual(pkg.read_repo(), {})
        (self.r.dir / pkg.DB_NAME).write_bytes(b"not a tarball")
        with self.assertRaises(C.PslError):
            pkg.read_repo()

    def test_cleanup_superseded_and_orphans(self):
        new = "a-1.1-1-any.pkg.tar.zst"
        old = "a-1.0-1-any.pkg.tar.zst"
        sha = self.r.add_file(new)
        self.r.add_file(old)
        self.r.add_file(old + ".sig", b"sig")
        self.r.add_file("x-1-1-any.pkg.tar.zst")          # 没登记的包：不删，只报告
        self.r.add_file(".a-1.2-1-any.pkg.tar.zst.part-psl")
        self.r.write_db([("a", "1.1-1", new, sha)])
        entries = pkg.read_repo()
        self.assertEqual(pkg.orphan_files(entries), [old, "x-1-1-any.pkg.tar.zst"])
        self.assertEqual(pkg.cleanup_superseded(entries), [old])
        self.assertFalse((self.r.dir / old).exists())
        self.assertFalse((self.r.dir / (old + ".sig")).exists())
        self.assertTrue((self.r.dir / new).exists())
        self.assertTrue((self.r.dir / "x-1-1-any.pkg.tar.zst").exists())
        self.assertEqual(pkg.orphan_files(), ["x-1-1-any.pkg.tar.zst"])

    def test_rejected_by_repo_add(self):
        """repo-add --prevent-downgrade 拒绝（数据库里仍是更新的版本）→ rejected，消息里给出正确的提示。"""
        sha = self.r.add_file("a-2.0-1-any.pkg.tar.zst")
        self.r.add_file("a-1.0-1-any.pkg.tar.zst")
        self.r.add_file("b-1-1-any.pkg.tar.zst")
        self.r.write_db([("a", "2.0-1", "a-2.0-1-any.pkg.tar.zst", sha),
                         ("b", "1-1", "b-1-1-any.pkg.tar.zst", "3" * 64)])
        entries = pkg.read_repo()
        added, rejected = pkg.classify_published(["a-1.0-1-any.pkg.tar.zst", "b-1-1-any.pkg.tar.zst"], entries)
        self.assertEqual(added, ["b-1-1-any.pkg.tar.zst"])
        self.assertEqual(rejected, ["a-1.0-1-any.pkg.tar.zst"])
        msg = pkg.rejection_message(rejected, entries)
        self.assertIn("a-1.0-1-any.pkg.tar.zst（psl-local 里是 2.0-1）", msg)
        self.assertIn("--allow-older", msg)
        self.assertIn("pkgrel 只在 pkgver 相同时起作用", msg)
        # 未知文件名、数据库里没有的包
        self.assertEqual(pkg.classify_published(["junk.txt", "z-1-1-any.pkg.tar.zst"], entries),
                         ([], ["junk.txt", "z-1-1-any.pkg.tar.zst"]))

    def test_state_file_only_counts_matching_entries(self):
        sha = self.r.add_file("a-1.0-1-any.pkg.tar.zst")
        self.r.write_db([("a", "1.0-1", "a-1.0-1-any.pkg.tar.zst", sha),
                         ("b", "1-1", "b-1-1-any.pkg.tar.zst", "4" * 64)])
        pkg.save_state({"a": {"filename": "a-1.0-1-any.pkg.tar.zst", "sha256": sha, "inputs": "sha256:aa"},
                        "b": {"filename": "b-1-1-any.pkg.tar.zst", "sha256": "5" * 64, "inputs": "sha256:bb"},
                        "gone": {"filename": "x", "sha256": "y", "inputs": "sha256:cc"}})
        self.assertTrue(pkg.state_path().is_file())
        self.assertEqual(pkg.state_path().parent, C.REPO_DIR)
        rec = pkg.recorded_inputs(pkg.read_repo(), pkg.load_state())
        self.assertEqual(rec, {"a": "sha256:aa", "b": None})

    def test_cmd_list_flags_missing_and_mismatch(self):
        sha = self.r.add_file("a-1.0-1-any.pkg.tar.zst")
        self.r.add_file("b-1-1-any.pkg.tar.zst")
        self.r.write_db([("a", "1.0-1", "a-1.0-1-any.pkg.tar.zst", sha),
                         ("b", "1-1", "b-1-1-any.pkg.tar.zst", "6" * 64),
                         ("c", "1-1", "c-1-1-any.pkg.tar.zst", "7" * 64)])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = pkg.cmd_list(argparse.Namespace(json=False))
        self.assertEqual(rc, 1)
        self.assertRegex(out.getvalue(), r"(?m)^a .* ok$")
        self.assertRegex(out.getvalue(), r"(?m)^b .* MISMATCH$")
        self.assertRegex(out.getvalue(), r"(?m)^c .* MISSING$")
        self.assertIn("MISMATCH b", err.getvalue())
        self.assertIn("MISSING c", err.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = pkg.cmd_list(argparse.Namespace(json=True))
        self.assertEqual(rc, 1)
        data = json.loads(out.getvalue())
        self.assertEqual(data["problems"], ["b", "c"])
        self.assertEqual({p["name"]: p["file_status"] for p in data["packages"]},
                         {"a": "ok", "b": "mismatch", "c": "missing"})
        # 全部完好：退出码 0
        self.r.write_db([("a", "1.0-1", "a-1.0-1-any.pkg.tar.zst", sha)])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pkg.cmd_list(argparse.Namespace(json=False)), 0)


class InputsTest(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="psl-test-inputs-"))
        self.recipe = self.t / "recipe"
        self.src = self.t / "src"
        for d in (self.recipe, self.src / "tree"):
            d.mkdir(parents=True)
        (self.recipe / "PKGBUILD").write_text("pkgname=x\npkgver=1\npkgrel=1\n")
        (self.recipe / "tool.sh").write_text("#!/bin/sh\necho hi\n")
        (self.src / "tree" / "a.c").write_text("int main(void){return 0;}\n")

    def tearDown(self):
        shutil.rmtree(str(self.t), ignore_errors=True)

    def h(self, **kw):
        return pkg.inputs_hash(self.recipe, self.src, **kw)[0]

    def test_junk_does_not_count_but_content_does(self):
        base = self.h()
        self.assertTrue(base.startswith("sha256:"))
        for junk in (".DS_Store", "PKGBUILD~", ".PKGBUILD.swp", "x.orig", "y.rej", "#z#", "w.bak"):
            (self.recipe / junk).write_text("junk")
        for junk in (".git/config", "build-psl/install/bin/app", "x-1-1-any.pkg.tar.zst"):
            p = self.recipe / junk
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("junk")
        (self.src / "tree" / ".clang-format").write_text("junk")
        (self.src / ".psl-src-mtime").write_text("1796942970")
        self.assertEqual(self.h(), base, "点文件、编辑器备份、build-psl/、包文件不算输入")
        # 只改修改时间：不变
        past = time.time() - 86400
        os.utime(str(self.src / "tree" / "a.c"), (past, past))
        self.assertEqual(self.h(), base)
        # 内容变了：变
        (self.src / "tree" / "a.c").write_text("int main(void){return 1;}\n")
        changed = self.h()
        self.assertNotEqual(changed, base)
        # 可执行位也算
        os.chmod(str(self.recipe / "tool.sh"), 0o755)
        self.assertNotEqual(self.h(), changed)

    def test_src_dir_in_recipe_counts(self):
        """项目自己的 src/ 是输入（不是 makepkg 的临时目录：BUILDDIR 另有位置）。"""
        base = self.h()
        (self.recipe / "src").mkdir()
        (self.recipe / "src" / "main.c").write_text("x")
        self.assertNotEqual(self.h(), base)

    def test_env_files_local_deps_and_links(self):
        base = self.h()
        env = self.t / "makepkg.conf"
        env.write_text("CFLAGS=-O2\n")
        with_env = self.h(env_files=[env, self.t / "missing.conf"])
        self.assertNotEqual(with_env, base)
        env.write_text("CFLAGS=-O3\n")
        self.assertNotEqual(self.h(env_files=[env]), with_env)
        self.assertNotEqual(self.h(local_deps={"pico-copro": "0.1.0-1"}),
                            self.h(local_deps={"pico-copro": "0.1.0-2"}))
        # makepkg 把本地源文件以软链接放进 $srcdir：构建根目录换了位置不影响哈希
        os.symlink("/home/psl/psl-build/recipe/tool.sh", str(self.src / "tool.sh"))
        a = self.h(build_root="/home/psl/psl-build")
        os.remove(str(self.src / "tool.sh"))
        os.symlink("/home/other/psl-build/recipe/tool.sh", str(self.src / "tool.sh"))
        self.assertEqual(self.h(build_root="/home/other/psl-build"), a)
        self.assertNotEqual(self.h(build_root="/home/psl/psl-build"), a)

    def test_is_junk(self):
        for n in (".git", ".DS_Store", "a~", "a.swp", "a.swo", "a.orig", "a.rej", "a.bak", "a.tmp", "#a#"):
            self.assertTrue(pkg.is_junk(n), n)
        for n in ("PKGBUILD", "main.c", "src", "build", "#", "a.patch", "README.md"):
            self.assertFalse(pkg.is_junk(n), n)


SRCINFO = """pkgbase = monado-pico
\tpkgdesc = test
\tpkgver = 25.1.0.r20261210.224844
\tpkgrel = 1
\tarch = aarch64
\tlicense = LicenseRef-PSL-local-research
\tcheckdepends = psl-copro-sim
\tmakedepends = cmake
\tmakedepends = pico-copro>=0.1
\tdepends = glibc
\tdepends = libusb
\tdepends_aarch64 = zlib

pkgname = monado-pico
\tdepends = dbus
"""


class ContainerStepTest(unittest.TestCase):
    def test_parse_srcinfo(self):
        i = pkg.parse_srcinfo(SRCINFO)
        self.assertEqual(i["pkgbase"], "monado-pico")
        self.assertEqual(i["version"], "25.1.0.r20261210.224844-1")
        self.assertEqual(i["pkgname"], ["monado-pico"])
        self.assertEqual(i["deps"], ["cmake", "pico-copro", "glibc", "libusb", "zlib", "dbus"])
        self.assertNotIn("psl-copro-sim", i["deps"], "checkdepends 不算输入（--no-check 不该改变版本）")
        e = pkg.parse_srcinfo("pkgbase = a\n\tpkgver = 1\n\tpkgrel = 2\n\tepoch = 3\npkgname = a\npkgname = a-doc\n")
        self.assertEqual((e["version"], e["pkgname"]), ("3:1-2", ["a", "a-doc"]))

    def test_has_pkgver_func_and_repo_list(self):
        self.assertTrue(pkg.has_pkgver_func("pkgver=1\npkgver() {\n  echo 2\n}\n"))
        self.assertTrue(pkg.has_pkgver_func("function pkgver () { echo 2; }"))
        self.assertFalse(pkg.has_pkgver_func("pkgver=1\n# pkgver() 不在这里\nbuild() { :; }\n"))
        self.assertEqual(pkg.parse_repo_list("psl-local a 1-1 [installed]\npsl-local b 2-1\n"
                                             "psl-local c 3-2 [installed: 3-1]\n"),
                         {"a": "1-1", "c": "3-1"})

    @unittest.skipUnless(shutil.which("bash"), "没有 bash")
    def test_stamp_pkgbuild_is_what_makepkg_sources(self):
        text = "pkgname=x\npkgver=0.1.0\npkgrel=1\npkgver() {\n  echo 0.1.0.r20261201.000000\n}\nbuild() { :; }\n"
        stamped = pkg.stamp_pkgbuild(text, "0.1.0.r20261210.000000-3", "test")
        self.assertIn("pkgver=0.1.0.r20261210.000000\npkgrel=3\n", stamped)
        # 写进临时文件再 source：macOS 的 bash 3.2 对管道 source /dev/stdin 只读 fstat 报告的字节数，
        # Python 还没写完时会读到空内容（测试偶发失败）
        def sourced(text, fmt):
            with tempfile.NamedTemporaryFile("w", suffix=".PKGBUILD", delete=False) as f:
                f.write(text)
            try:
                return subprocess.run(["bash", "-c", 'source "$1"; printf ' + fmt, "bash", f.name],
                                      capture_output=True, text=True, check=True).stdout
            finally:
                os.unlink(f.name)
        out = sourced(stamped, '"%s|%s|%s|%s" "$epoch" "$pkgver" "$pkgrel" "$(pkgver)"')
        self.assertEqual(out, "0|0.1.0.r20261210.000000|3|0.1.0.r20261210.000000")
        out = sourced(pkg.stamp_pkgbuild("pkgname=x\npkgver=1\npkgrel=1\nepoch=1\n", "2:1-4"),
                      '"%s|%s|%s" "$epoch" "$pkgver" "$pkgrel"')
        self.assertEqual(out, "2|1|4")

    def test_container_stamp_end_to_end(self):
        """宿主上模拟构建容器里的 $B：第一次是新包；输入没变 → skip；源码变了但版本没涨 → pkgrel + 1；静态版本回退 → 3。"""
        t = Path(tempfile.mkdtemp(prefix="psl-test-stamp-"))
        try:
            b, pristine, out = t / "B", t / "pkgbuild", t / "result"
            for d in (b / "recipe", b / "build" / "foo" / "src", pristine, out):
                d.mkdir(parents=True)
            pb = "pkgname=foo\npkgver=1.0\npkgrel=1\narch=(any)\npackage() { :; }\n"
            (pristine / "PKGBUILD").write_text(pb)
            (b / "srcinfo").write_text("pkgbase = foo\n\tpkgver = 1.0\n\tpkgrel = 1\n\tdepends = bar\npkgname = foo\n")
            (b / "local-repo.txt").write_text("psl-local bar 2-1 [installed]\n")
            (b / "build" / "foo" / "src" / "data").write_text("v1")

            def run(entries, **flags):
                (b / "recipe" / "PKGBUILD").write_text(pb)
                (out / "registered.json").write_text(json.dumps(dict(entries=entries, **flags)))
                so = io.StringIO()
                with contextlib.redirect_stdout(so), contextlib.redirect_stderr(io.StringIO()):
                    rc = pkg.container_stamp([str(b), str(pristine), str(out)])
                return rc, so.getvalue().strip(), json.loads((out / "decision.json").read_text())

            rc, action, d = run({})
            self.assertEqual((rc, action, d["version"], d["reason"]), (0, "build", "1.0-1", "new"))
            self.assertEqual(d["local_deps"], {"bar": "2-1"})
            self.assertIn("pkgrel=1", (b / "recipe" / "PKGBUILD").read_text())
            h = d["inputs"]
            reg = {"foo": {"version": "1.0-1", "filename": "foo-1.0-1-any.pkg.tar.zst", "inputs": h, "file_ok": True}}
            rc, action, d = run(reg)
            self.assertEqual((rc, action, d["reason"]), (0, "skip", "unchanged"))
            self.assertEqual((b / "recipe" / "PKGBUILD").read_text(), pb, "skip 时不改写 PKGBUILD")
            rc, action, d = run(dict(reg, foo=dict(reg["foo"], file_ok=False)))
            self.assertEqual((action, d["version"], d["reason"]), ("build", "1.0-1", "repair"))
            (b / "build" / "foo" / "src" / "data").write_text("v2")
            rc, action, d = run(reg)
            self.assertEqual((action, d["version"], d["reason"]), ("build", "1.0-2", "bumped"))
            self.assertIn("\npkgrel=2\n", (b / "recipe" / "PKGBUILD").read_text())
            rc, action, d = run({"foo": dict(reg["foo"], version="1.1-1", inputs="sha256:other")})
            self.assertEqual((rc, action, d["action"]), (3, "", "refused"))
            self.assertIn("--allow-older", d["error"])
            rc, action, d = run({"foo": dict(reg["foo"], version="1.1-1", inputs="sha256:other")}, allow_older=True)
            self.assertEqual((action, d["version"], d["reason"]), ("build", "1.0-1", "older-allowed"))
            # --allow-older 回退过（数据库里是 1.0-1，发布过 1.0-5）：内容再变时不重复使用 1.0-2…1.0-5
            rc, action, d = run({"foo": dict(reg["foo"], inputs="sha256:other", max_version="1.0-5")})
            self.assertEqual((action, d["version"], d["reason"], d["highest"]), ("build", "1.0-6", "bumped", "1.0-5"))
            # 数据库里已经没有这个包、只记得发布过的最高版本
            rc, action, d = run({"foo": {"version": None, "filename": None, "inputs": None, "file_ok": False,
                                         "max_version": "1.0-3"}})
            self.assertEqual((action, d["version"], d["registered"]), ("build", "1.0-4", None))
            # 输入没变：沿用登记的版本，不看历史最高
            rc, action, d = run({"foo": dict(reg["foo"], inputs=d["inputs"], max_version="1.0-5")})
            self.assertEqual((action, d["version"]), ("skip", "1.0-1"))
            # 登记的包是 --no-check 构建的：这次要跑 check() → verify；这次也 --no-check → skip
            reg2 = {"foo": dict(reg["foo"], inputs=d["inputs"], checked=False)}
            rc, action, d2 = run(reg2)
            self.assertEqual((action, d2["version"], d2["reason"]), ("verify", "1.0-1", "unchecked"))
            rc, action, d2 = run(reg2, check=False)
            self.assertEqual((action, d2["reason"]), ("skip", "unchanged"))
            # --allow-older 回退后内容又变：登记 1.0-1、发布过 1.1-3 → 不重复使用 1.0-1
            reg3 = {"foo": dict(reg["foo"], inputs="sha256:other", max_version="1.1-3",
                                published=["1.0-1", "1.1-3"])}
            rc, action, d2 = run(reg3)
            self.assertEqual((rc, d2["action"]), (3, "refused"))
            rc, action, d2 = run(reg3, allow_older=True)
            self.assertEqual((action, d2["version"], d2["reason"]), ("build", "1.0-2", "older-allowed"))
            # 中间的 1.0-2 也发布过（只在 published 里：既不是数据库里的版本，也不是 max_version）→ 1.0-3
            reg4 = {"foo": dict(reg["foo"], inputs="sha256:other", max_version="1.1-3",
                                published=["1.0-1", "1.0-2", "1.1-3"])}
            rc, action, d2 = run(reg4, allow_older=True)
            self.assertEqual((action, d2["version"], d2["reason"]), ("build", "1.0-3", "older-allowed"))
            # 数据库里已经没有这个包，只有发布历史：同样避开
            rc, action, d2 = run({"foo": {"version": None, "filename": None, "inputs": None, "file_ok": False,
                                          "max_version": "1.1-3", "published": ["1.0-1", "1.0-2", "1.1-3"]}},
                                 allow_older=True)
            self.assertEqual((action, d2["version"], d2["registered"]), ("build", "1.0-3", None))
            # 依赖的本地包换了版本：输入变了
            (b / "local-repo.txt").write_text("psl-local bar 2-2 [installed]\n")
            rc, action, d = run({"foo": dict(reg["foo"], inputs=h)})
            self.assertNotEqual(d["inputs"], h)
        finally:
            shutil.rmtree(str(t), ignore_errors=True)


class StampRig:
    """宿主上模拟构建容器里的 $B（srcinfo、prepare() 之后的 src/），跑真正的 container_stamp。"""

    def __init__(self, name="foo"):
        self.name = name
        self.t = Path(tempfile.mkdtemp(prefix="psl-test-rig-"))
        self.b, self.pristine, self.out = self.t / "B", self.t / "pkgbuild", self.t / "result"
        for d in (self.b / "recipe", self.b / "build" / name / "src", self.pristine, self.out):
            d.mkdir(parents=True)

    def run(self, payload, pkgver="1.0", data="v1"):
        """registered.json 的内容、PKGBUILD 的 pkgver、源码内容 → (退出码, 打印的动作, decision.json)。"""
        pb = "pkgname=%s\npkgver=%s\npkgrel=1\narch=(any)\npackage() { :; }\n" % (self.name, pkgver)
        (self.pristine / "PKGBUILD").write_text(pb)
        (self.b / "recipe" / "PKGBUILD").write_text(pb)
        (self.b / "srcinfo").write_text("pkgbase = %s\n\tpkgver = %s\n\tpkgrel = 1\npkgname = %s\n"
                                        % (self.name, pkgver, self.name))
        (self.b / "build" / self.name / "src" / "data").write_text(data)
        (self.out / "registered.json").write_text(json.dumps(payload))
        so = io.StringIO()
        with contextlib.redirect_stdout(so), contextlib.redirect_stderr(io.StringIO()):
            rc = pkg.container_stamp([str(self.b), str(self.pristine), str(self.out)])
        return rc, so.getvalue().strip(), json.loads((self.out / "decision.json").read_text())

    def close(self):
        shutil.rmtree(str(self.t), ignore_errors=True)


class RegisteredPayloadTest(unittest.TestCase):
    """宿主写给构建容器的 registered.json：版本、输入、发布历史、checked 怎么传过去。"""

    def setUp(self):
        self.r = TempRepo()

    def tearDown(self):
        self.r.close()

    def test_payload(self):
        sha_a = self.r.add_file("a-1.0-1-any.pkg.tar.zst")
        sha_b = self.r.add_file("b-2.0-1-any.pkg.tar.zst")
        self.r.write_db([("a", "1.0-1", "a-1.0-1-any.pkg.tar.zst", sha_a),
                         ("b", "2.0-1", "b-2.0-1-any.pkg.tar.zst", sha_b),
                         ("c", "1-1", "c-1-1-any.pkg.tar.zst", "8" * 64)])          # 文件不在
        entries = pkg.read_repo(verify=True)
        state = {
            "a": {"filename": "a-1.0-1-any.pkg.tar.zst", "sha256": sha_a, "inputs": "sha256:aa"},   # 旧格式
            "b": {"filename": "b-2.0-1-any.pkg.tar.zst", "sha256": sha_b, "inputs": "sha256:bb", "checked": False,
                  "max_version": "2.0-3", "published": ["2.0-1", "2.0-2", "2.0-3"]},
            "gone": {"max_version": "0.5-2", "published": ["0.5-1", "0.5-2"], "removed": "2026-12-10T00:00:00Z"},
            "forgotten": {"filename": "x-1-1-any.pkg.tar.zst", "sha256": "y"},       # 没有发布历史的旧记录
        }
        p = pkg._registered_payload(entries, state, rebuild=True, allow_older=False, check=False)
        self.assertEqual((p["rebuild"], p["allow_older"], p["check"]), (True, False, False))
        e = p["entries"]
        self.assertEqual(e["a"], {"version": "1.0-1", "filename": "a-1.0-1-any.pkg.tar.zst", "inputs": "sha256:aa",
                                  "file_ok": True, "max_version": None, "published": [], "checked": True})
        self.assertIs(e["b"]["checked"], False, "登记有效时 checked=False 原样传过去")
        self.assertEqual((e["b"]["max_version"], e["b"]["published"]), ("2.0-3", ["2.0-1", "2.0-2", "2.0-3"]))
        self.assertEqual((e["c"]["file_ok"], e["c"]["inputs"]), (False, None))
        self.assertEqual(e["gone"], {"version": None, "filename": None, "inputs": None, "file_ok": False,
                                     "max_version": "0.5-2", "published": ["0.5-1", "0.5-2"]})
        self.assertNotIn("forgotten", e)
        json.dumps(p).encode("ascii")                                           # 宿主按 ASCII 写这个文件
        # 登记作废（sha256 对不上）：输入不算数，checked 按跑过处理（输入不同反正要重新构建）
        state["b"] = dict(state["b"], sha256="0" * 64)
        e = pkg._registered_payload(entries, state, False, True)["entries"]
        self.assertEqual((e["b"]["inputs"], e["b"]["checked"]), (None, True))
        self.assertEqual(e["b"]["published"], ["2.0-1", "2.0-2", "2.0-3"], "发布历史与登记是否有效无关")


class StateUpdateTest(unittest.TestCase):
    """状态文件的更新（纯函数）：发布、验证构建、删除之后的记录。"""
    NOW = "2026-12-10T00:00:00Z"
    DEC = {"inputs": "sha256:" + "1" * 64, "pkgbase": "foo"}

    @staticmethod
    def entry(name, version):
        return {"name": name, "version": version, "filename": "%s-%s-any.pkg.tar.zst" % (name, version),
                "sha256": "5" * 64}

    def test_version_history(self):
        h = pkg.version_history
        self.assertEqual(h({}), (None, []))
        self.assertEqual(h({}, None, "1.0-1"), ("1.0-1", ["1.0-1"]))
        self.assertEqual(h({"max_version": "1.1-3", "published": ["1.0-1", "1.1-3"]}, "1.0-2", None),
                         ("1.1-3", ["1.0-1", "1.0-2", "1.1-3"]))
        self.assertEqual(h({}, "1.9-1", "1.10-1")[0], "1.10-1", "最高版本按 vercmp，不按字符串")
        self.assertEqual(h({}, "2.0-1", "1:0.1-1")[0], "1:0.1-1")
        self.assertEqual(h({"published": "1.0-1", "max_version": "0.9-1"}), ("0.9-1", ["0.9-1"]),
                         "published 被改坏（不是列表）时忽略")

    def test_published_remembers_the_version_it_replaced(self):
        """pkg-1：状态记录缺失或是旧格式，数据库里的 2.0-1 被 --allow-older 的 1.0-1 顶替 → 2.0-1 仍是发布过的最高版本。"""
        before = {"foo": self.entry("foo", "2.0-1")}
        after = {"foo": self.entry("foo", "1.0-1")}
        added = ["foo-1.0-1-any.pkg.tar.zst"]
        for state in ({}, {"foo": {"filename": "foo-2.0-1-any.pkg.tar.zst", "sha256": "5" * 64, "inputs": "sha256:o"}}):
            new = pkg.record_published(state, added, after, before, self.DEC, "pkgs/foo", self.NOW, True)
            self.assertEqual(new["foo"], {"filename": "foo-1.0-1-any.pkg.tar.zst", "sha256": "5" * 64,
                                          "inputs": self.DEC["inputs"], "pkgbase": "foo", "dir": "pkgs/foo",
                                          "built": self.NOW, "max_version": "2.0-1", "published": ["1.0-1", "2.0-1"],
                                          "checked": True}, state)

    def test_published_carries_the_old_history_forward(self):
        state = {"foo": {"max_version": "3.0-2", "published": ["0.9-1", "3.0-2"]}, "other": {"keep": 1}}
        after = {"foo": self.entry("foo", "1.0-1")}
        new = pkg.record_published(state, ["foo-1.0-1-any.pkg.tar.zst"], after, {}, self.DEC, "d", self.NOW, False)
        self.assertEqual((new["foo"]["max_version"], new["foo"]["published"]), ("3.0-2", ["0.9-1", "1.0-1", "3.0-2"]))
        self.assertIs(new["foo"]["checked"], False)
        self.assertEqual(new["other"], {"keep": 1})
        self.assertEqual(state["foo"], {"max_version": "3.0-2", "published": ["0.9-1", "3.0-2"]}, "不改参数")
        # 拆分包各记各的；不是包文件名的、数据库里没有的跳过
        after = {"a": self.entry("a", "1-2"), "a-doc": self.entry("a-doc", "1-2")}
        new = pkg.record_published({}, ["a-1-2-any.pkg.tar.zst", "a-doc-1-2-any.pkg.tar.zst", "junk.txt",
                                        "z-1-1-any.pkg.tar.zst"], after, {"a": self.entry("a", "1-1")},
                                   self.DEC, "d", self.NOW, True)
        self.assertEqual(sorted(new), ["a", "a-doc"])
        self.assertEqual((new["a"]["published"], new["a-doc"]["published"]), (["1-1", "1-2"], ["1-2"]))

    def test_verified(self):
        state = {"foo": {"filename": "foo-1.0-1-any.pkg.tar.zst", "checked": False},
                 "bar": {"filename": "bar-old-1-any.pkg.tar.zst", "checked": False},
                 "baz": {"filename": "baz-1-1-any.pkg.tar.zst", "checked": False}}
        new = pkg.record_verified(state, ["foo", "bar", "nostate"],
                                  ["foo-1.0-1-any.pkg.tar.zst", "bar-1-1-any.pkg.tar.zst"])
        self.assertIs(new["foo"]["checked"], True)
        self.assertIs(new["bar"]["checked"], False, "状态里记的不是登记的文件")
        self.assertIs(new["baz"]["checked"], False, "不是这次构建的包")
        self.assertNotIn("nostate", new)
        self.assertIs(state["foo"]["checked"], False, "不改参数")

    def test_removing_and_removed(self):
        entries = {"foo": self.entry("foo", "1.0-2"), "old": self.entry("old", "3-1")}
        state = {"foo": {"filename": "foo-1.0-2-any.pkg.tar.zst", "sha256": "5" * 64, "inputs": "sha256:x",
                         "checked": True, "pkgbase": "foo", "dir": "pkgs/foo", "built": "t", "max_version": "1.0-2",
                         "published": ["1.0-1", "1.0-2"]},
                 "old": {"filename": "old-3-1-any.pkg.tar.zst", "sha256": "5" * 64, "inputs": "sha256:y"}}  # 旧格式
        mid = pkg.record_removing(state, entries, ["foo", "old"])
        self.assertEqual(mid["foo"], state["foo"])
        self.assertEqual(mid["old"], dict(state["old"], max_version="3-1", published=["3-1"]))
        self.assertEqual(pkg.recorded_inputs(entries, mid), {"foo": "sha256:x", "old": "sha256:y"},
                         "repo-remove 失败时登记照样有效")
        done = pkg.record_removed(mid, entries, ["foo", "old"], self.NOW)
        self.assertEqual(done["foo"], {"max_version": "1.0-2", "published": ["1.0-1", "1.0-2"], "removed": self.NOW,
                                       "pkgbase": "foo", "dir": "pkgs/foo"})
        self.assertEqual(done["old"], {"max_version": "3-1", "published": ["3-1"], "removed": self.NOW})
        self.assertEqual(pkg.record_removed({}, entries, ["old"], self.NOW)["old"]["published"], ["3-1"])
        self.assertNotIn("removed", state["foo"], "不改参数")

    def test_dependents(self):
        entries = {"a": {"depends": ["glibc"]}, "b": {"depends": ["a>=1.0", "c", "a"]}, "c": {"depends": ["a"]},
                   "d": {"depends": []}}
        self.assertEqual(pkg.dependents(entries, ["a"]), {"a": ["b", "c"]})
        self.assertEqual(pkg.dependents(entries, ["a", "c"]), {"a": ["b"], "c": ["b"]})
        self.assertEqual(pkg.dependents(entries, ["a", "b", "c"]), {})


class HistoryScenarioTest(unittest.TestCase):
    """pkg-1 的两步场景（真正的 _registered_payload、container_stamp、record_published）：数据库里是 foo 2.0-1，
    状态记录缺失或是旧格式。第一步 PKGBUILD 1.0 + --allow-older 发布 1.0-1；第二步 PKGBUILD 2.0（内容不同）
    不能再发布一个 2.0-1，应当是 2.0-2。"""

    def setUp(self):
        self.r = TempRepo()
        self.rig = StampRig()

    def tearDown(self):
        self.rig.close()
        self.r.close()

    def publish(self, state, before, decision):
        fn = "foo-%s-any.pkg.tar.zst" % decision["version"]
        sha = self.r.add_file(fn, ("content of %s" % decision["inputs"]).encode())
        self.r.write_db([("foo", decision["version"], fn, sha)])
        return pkg.record_published(state, [fn], pkg.read_repo(), before, decision, "pkgs/foo", "now", True)

    def scenario(self, make_state):
        fn = "foo-2.0-1-any.pkg.tar.zst"
        sha = self.r.add_file(fn)
        self.r.write_db([("foo", "2.0-1", fn, sha)])
        state = make_state(fn, sha)
        entries = pkg.read_repo(verify=True)
        rc, action, d = self.rig.run(pkg._registered_payload(entries, state, False, True), pkgver="1.0", data="v1")
        self.assertEqual((rc, action, d["version"], d["reason"]), (0, "build", "1.0-1", "older-allowed"))
        state = self.publish(state, entries, d)
        self.assertEqual((state["foo"]["max_version"], state["foo"]["published"]), ("2.0-1", ["1.0-1", "2.0-1"]))
        entries = pkg.read_repo(verify=True)
        rc, action, d = self.rig.run(pkg._registered_payload(entries, state, False, False), pkgver="2.0", data="v2")
        self.assertEqual((rc, action, d["version"], d["reason"]), (0, "build", "2.0-2", "bumped"))

    def test_missing_state_entry(self):
        self.scenario(lambda fn, sha: {})

    def test_old_format_state_entry(self):
        self.scenario(lambda fn, sha: {"foo": {"filename": fn, "sha256": sha, "inputs": "sha256:old"}})

    def test_state_entry_with_history(self):
        self.scenario(lambda fn, sha: {"foo": {"filename": fn, "sha256": sha, "inputs": "sha256:old",
                                               "max_version": "2.0-1", "published": ["2.0-1"]}})


class FakeSdk:
    """pkg 的一次性容器换成宿主上的模拟（不需要 docker）。
    构建容器（BUILD_SH）：按 self.decision 写 decision.json，要构建时再写包文件和 built.txt；
    发布容器（PUBLISH_SH）= repo-add：包文件放进仓库目录，数据库里同名的条目换成新的；
    删除容器（REMOVE_SH）= repo-remove（fail_rc 非 0 时模拟失败，什么都不改）。
    每次调用记下参数、当时仓库锁是否被持有、当时的 SIGTERM 处理函数。"""

    def __init__(self, repo):
        self.repo = repo
        self.decision = {}
        self.calls = []
        self.fail_rc = 0

    @staticmethod
    def lock_held():
        with open(str(C.REPO_DIR / pkg.LOCK_NAME), "a+") as f:       # flock 按打开的文件算：同一进程里也会冲突
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            return False

    def run_container(self, cmd, *, name, mounts, env, user, network, capture=False):
        self.calls.append({"cmd": cmd, "name": name, "mounts": list(mounts), "env": dict(env), "user": user,
                           "network": network, "capture": capture, "locked": self.lock_held(),
                           "sigterm": signal.getsignal(signal.SIGTERM)})
        ok = subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd == pkg.BUILD_SH:
            res = next(Path(h) for h, inside, _m in mounts if inside == pkg.IN_RESULT)
            d = dict(self.decision)
            (res / "decision.json").write_text(json.dumps(d))
            if d.get("action") in ("build", "verify"):
                fns = ["%s-%s-any.pkg.tar.zst" % (n, d["version"]) for n in d["pkgnames"]]
                for fn in fns:
                    (res / fn).write_bytes(("%s built from %s" % (fn, d.get("inputs"))).encode())
                (res / "built.txt").write_text("\n".join(fns) + "\n")
            return ok
        if cmd[:3] == ["bash", "-c", pkg.PUBLISH_SH]:
            res = next(Path(h) for h, inside, _m in mounts if inside == pkg.IN_RESULT)
            db = self.db()
            for fn in cmd[4:]:
                name, ver, _arch = pkg.split_pkgfile(fn)
                db[name] = (ver, fn, self.repo.add_file(fn, (res / fn).read_bytes()))
            self.write(db)
            return ok
        if cmd[:3] == ["bash", "-c", pkg.REMOVE_SH]:
            if self.fail_rc:
                return subprocess.CompletedProcess(cmd, self.fail_rc, "", "==> ERROR: repo-remove 模拟失败")
            db = self.db()
            for n in cmd[4:]:
                del db[n]
            self.write(db)
            return ok
        raise AssertionError("意外的容器命令：%r" % (cmd,))

    def db(self):
        return {n: (e["version"], e["filename"], e["sha256"], e["depends"]) for n, e in pkg.read_repo().items()}

    def write(self, db):
        self.repo.write_db([(n,) + tuple(v) for n, v in sorted(db.items())])


class BuildOneTest(unittest.TestCase):
    """build() / build_one() 的宿主部分（容器换成 FakeSdk）：发布后的状态（含发布前的版本）、验证构建后的 checked、
    日志，以及 selftest 的 pkgs 步骤按这些日志计数。"""

    def setUp(self):
        self.r = TempRepo()
        self.fake = FakeSdk(self.r)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.object(C, "OUT", self.r.root / "out"))
        self.stack.enter_context(mock.patch.object(pkg, "_run_container", self.fake.run_container))
        self.pkgdir = self.r.root / "recipes" / "foo"
        self.pkgdir.mkdir(parents=True)
        (self.pkgdir / "PKGBUILD").write_text("pkgname=foo\npkgver=1.0\npkgrel=1\narch=(any)\npackage() { :; }\n")
        self.log = io.StringIO()

    def tearDown(self):
        self.stack.close()
        self.r.close()

    def build(self, action, version, reason, check=True, extra=None, **kw):
        self.fake.decision = dict({"pkgbase": "foo", "pkgnames": ["foo"], "action": action, "version": version,
                                   "reason": reason, "inputs": "sha256:" + "1" * 64}, **(extra or {}))
        with contextlib.redirect_stderr(self.log):
            return pkg.build([str(self.pkgdir)], check=check, **kw)[0]

    def test_publish_reason(self):
        r = pkg.publish_reason
        self.assertEqual(r({"reason": "bumped", "registered": "1.0-1", "highest": "1.0-1"}), pkg._REASONS["bumped"])
        self.assertEqual(r({"reason": "bumped", "registered": None, "highest": "1.0-2"}),
                         "psl-local 里没有这个包，发布过的最高版本是 1.0-2：pkgrel 加 1（版本号不重复使用）")
        self.assertIn("：PKGBUILD 的版本更新", r({"reason": "newer", "registered": None, "highest": "1.0-2"}))
        self.assertEqual(r({"reason": "new", "registered": None, "highest": None}), "新包")
        self.assertEqual(r({"reason": "older-allowed", "registered": None, "highest": "2.0-1"}),
                         pkg._REASONS["older-allowed"])
        self.assertEqual(r({"reason": "odd"}), "odd")
        # psl pkg remove 删掉之后重新构建（输入没变）：不说“输入变了”
        self.build("build", "1.0-3", "bumped", extra={"registered": None, "highest": "1.0-2"})
        self.assertIn("已加入 psl-local：foo 1.0-3（10 B，安装后 20 B；psl-local 里没有这个包，发布过的最高版本是 1.0-2：",
                      self.log.getvalue())

    def put(self, version, state=None):
        fn = "foo-%s-any.pkg.tar.zst" % version
        sha = self.r.add_file(fn)
        self.r.write_db([("foo", version, fn, sha)])
        if state is not None:
            pkg.save_state(state)
        return fn, sha

    def test_publish_records_the_version_it_replaced(self):
        old_fn, _ = self.put("2.0-1")                          # 状态文件里没有 foo（被删了或读不了）
        sigterm = signal.getsignal(signal.SIGTERM)
        res = self.build("build", "1.0-1", "older-allowed", allow_older=True)
        new_fn = "foo-1.0-1-any.pkg.tar.zst"
        self.assertEqual((res["action"], res["packages"], res["added"], res["removed"]),
                         ("build", [new_fn], [new_fn], [old_fn]))
        e = pkg.read_repo()["foo"]
        st = pkg.load_state()["foo"]
        self.assertEqual((st["max_version"], st["published"]), ("2.0-1", ["1.0-1", "2.0-1"]))
        self.assertEqual((st["filename"], st["sha256"], st["checked"], st["inputs"], st["pkgbase"]),
                         (new_fn, e["sha256"], True, "sha256:" + "1" * 64, "foo"))
        self.assertEqual(st["dir"], C.rel(pkg.resolve_pkgbuild_dir(str(self.pkgdir))))
        self.assertFalse((self.r.dir / old_fn).exists())
        self.assertIn("已加入 psl-local：foo 1.0-1", self.log.getvalue())
        self.assertIn("删除被顶替的包文件 " + old_fn, self.log.getvalue())
        build_call, pub_call = self.fake.calls
        self.assertEqual((build_call["user"], build_call["network"]), ("psl", True))
        self.assertEqual((pub_call["user"], pub_call["network"]), ("root", False))
        self.assertEqual(pub_call["env"]["PSL_PKG_ALLOW_OLDER"], "1")
        self.assertIn((self.r.dir.resolve(), pkg.IN_REPO, "rw"),
                      [(Path(h).resolve(), i, m) for h, i, m in pub_call["mounts"]])
        self.assertTrue(all(c["locked"] for c in self.fake.calls), "容器运行时持有 psl-local.lock")
        self.assertTrue(all(c["sigterm"] is not sigterm for c in self.fake.calls), "构建期间 SIGTERM 当作中断")
        self.assertIs(signal.getsignal(signal.SIGTERM), sigterm)
        self.assertFalse(self.fake.lock_held())

    def test_verify_marks_the_registered_package_checked(self):
        fn, sha = self.put("1.0-1", {"foo": {"filename": "foo-1.0-1-any.pkg.tar.zst", "inputs": "sha256:" + "1" * 64,
                                             "checked": False}})
        self.fake.calls.clear()
        self.build("verify", "1.0-1", "unchanged-rebuild", check=False, rebuild=True)
        self.assertIs(pkg.load_state()["foo"]["checked"], False, "--no-check 的验证构建不算跑过 check()")
        res = self.build("verify", "1.0-1", "unchecked")
        self.assertEqual((res["action"], res["packages"], res["kept"], res["added"]), ("verify", [fn], [fn], []))
        self.assertIs(pkg.load_state()["foo"]["checked"], True)
        self.assertEqual(pkg.load_state()["foo"]["filename"], fn)
        self.assertEqual(pkg.read_repo()["foo"]["sha256"], sha, "验证构建不改仓库")
        self.assertEqual([c["cmd"] for c in self.fake.calls], [pkg.BUILD_SH, pkg.BUILD_SH], "没有发布")
        self.assertIn("登记的包构建时跳过了 check()，重新构建并通过了 check()", self.log.getvalue())

    def test_skip(self):
        fn, _ = self.put("1.0-1")
        res = self.build("skip", "1.0-1", "unchanged")
        self.assertEqual((res["action"], res["packages"], res["kept"]), ("skip", [fn], [fn]))
        self.assertIn("输入没变（sha256:1111111111111111），沿用 psl-local 里的 " + fn, self.log.getvalue())

    def test_selftest_counts_the_lines_build_logs(self):
        """selftest 的 pkgs 步骤数 psl pkg build 在 stderr 上的日志行（selftest.count_pkg_build）：
        措辞一改，计数会悄悄变成 0。这里用 build_one 真正打出来的日志。"""
        from psl import selftest as S
        self.put("1.0-1", {"foo": {"filename": "foo-1.0-1-any.pkg.tar.zst", "checked": False}})
        self.build("verify", "1.0-1", "unchecked")             # 补跑 check()
        self.build("skip", "1.0-1", "unchanged")                # 输入没变
        self.build("build", "1.0-2", "bumped")                  # 构建并发布
        log = self.log.getvalue()
        self.assertEqual(S.count_pkg_build(log), (1, 1, 1))
        listing = "".join("%s 1-1 any 1 KiB 2 KiB 2026-12-10 00:00 ok\n" % Path(d).name for d in S.package_dirs())

        class Ctx:                                               # 只认 s_pkgs 用到的两条命令
            quick = False

            @staticmethod
            def psl(*args, stderr=False, **kw):
                if args[:2] == ("pkg", "build"):
                    out, err = "", log
                elif args[:2] == ("pkg", "list"):
                    out, err = listing, ""
                else:
                    raise AssertionError(args)
                return (0, out, err) if stderr else (0, out + err)
        self.assertIn("这次构建并跑过 check() 的 1 个，补跑 check() 的 1 个，输入没变沿用的 1 个", S.s_pkgs(Ctx()))


class RemoveTest(unittest.TestCase):
    """psl pkg remove 的宿主部分（repo-remove 的容器换成 FakeSdk）。"""
    NOW_RE = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"

    def setUp(self):
        self.r = TempRepo()
        self.fake = FakeSdk(self.r)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.object(C, "OUT", self.r.root / "out"))
        self.stack.enter_context(mock.patch.object(pkg, "_run_container", self.fake.run_container))
        r = self.r
        self.foo_sha = r.add_file("foo-1.0-2-any.pkg.tar.zst")
        r.add_file("foo-1.0-1-any.pkg.tar.zst")                 # 被顶替留下的旧版本
        r.add_file("foo-1.0-1-any.pkg.tar.zst.sig", b"sig")
        r.add_file("foo-bar-1-1-any.pkg.tar.zst")               # 名字以 foo- 开头的别的包：不能误删
        bar_sha = r.add_file("bar-2.0-1-any.pkg.tar.zst")
        baz_sha = r.add_file("baz-1-1-aarch64.pkg.tar.zst")
        r.write_db([("foo", "1.0-2", "foo-1.0-2-any.pkg.tar.zst", self.foo_sha, ["glibc"]),
                    ("bar", "2.0-1", "bar-2.0-1-any.pkg.tar.zst", bar_sha, ["foo>=1.0"]),
                    ("baz", "1-1", "baz-1-1-aarch64.pkg.tar.zst", baz_sha, []),
                    ("foo-bar", "1-1", "foo-bar-1-1-any.pkg.tar.zst", "6" * 64, [])])
        self.state = {
            "foo": {"filename": "foo-1.0-2-any.pkg.tar.zst", "sha256": self.foo_sha, "inputs": "sha256:f",
                    "checked": True, "pkgbase": "foo", "dir": "pkgs/foo", "built": "t", "max_version": "1.0-2",
                    "published": ["1.0-1", "1.0-2"]},
            "baz": {"filename": "baz-1-1-aarch64.pkg.tar.zst", "sha256": baz_sha, "inputs": "sha256:z"},   # 旧格式
        }
        pkg.save_state(self.state)

    def tearDown(self):
        self.stack.close()
        self.r.close()

    def remove(self, *names):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            res = pkg.remove(list(names))
        return res, err.getvalue()

    def files(self):
        return sorted(p.name for p in self.r.dir.iterdir() if ".pkg.tar" in p.name)

    def test_remove_is_quiet_and_keeps_the_history(self):
        sigterm = signal.getsignal(signal.SIGTERM)
        res, err = self.remove("baz")
        self.assertEqual(res, [{"name": "baz", "version": "1-1", "files": ["baz-1-1-aarch64.pkg.tar.zst"]}])
        self.assertEqual(len(err.strip().splitlines()), 1, "成功时每个包只打印一行：%r" % err)
        self.assertIn("已从 psl-local 删除 baz 1-1（删掉 baz-1-1-aarch64.pkg.tar.zst）", err)
        self.assertEqual(sorted(pkg.read_repo()), ["bar", "foo", "foo-bar"])
        self.assertNotIn("baz-1-1-aarch64.pkg.tar.zst", self.files())
        st = pkg.load_state()
        self.assertEqual((st["baz"]["max_version"], st["baz"]["published"]), ("1-1", ["1-1"]),
                         "旧格式的记录也记住刚删掉的版本")
        self.assertRegex(st["baz"]["removed"], self.NOW_RE)
        self.assertNotIn("filename", st["baz"])
        self.assertEqual(st["foo"], self.state["foo"], "别的包的记录不动")
        call, = self.fake.calls
        self.assertEqual(call["cmd"][3:], ["psl-remove", "baz"])
        self.assertEqual((call["user"], call["network"], call["capture"]), ("root", False, True))
        self.assertEqual([(Path(h).resolve(), i, m) for h, i, m in call["mounts"]],
                         [(self.r.dir.resolve(), pkg.IN_REPO, "rw")])
        self.assertTrue(call["locked"], "repo-remove 时持有 psl-local.lock（与 psl pkg build 同一把锁）")
        self.assertIsNot(call["sigterm"], sigterm)
        self.assertIs(signal.getsignal(signal.SIGTERM), sigterm)
        self.assertFalse(self.fake.lock_held())

    def test_remove_several_with_old_files_and_dependents(self):
        res, err = self.remove("foo", "baz", "foo")
        self.assertEqual([r["name"] for r in res], ["foo", "baz"], "重复的名字只删一次")
        self.assertEqual(res[0]["files"], ["foo-1.0-1-any.pkg.tar.zst", "foo-1.0-2-any.pkg.tar.zst"])
        self.assertEqual(self.files(), ["bar-2.0-1-any.pkg.tar.zst", "foo-bar-1-1-any.pkg.tar.zst"])
        self.assertEqual(sorted(pkg.read_repo()), ["bar", "foo-bar"])
        self.assertEqual(self.fake.calls[0]["cmd"][4:], ["foo", "baz"])
        self.assertIn("psl-local 里的 bar 依赖 foo", err)
        foo = pkg.load_state()["foo"]
        self.assertEqual({k: v for k, v in foo.items() if k != "removed"},
                         {"max_version": "1.0-2", "published": ["1.0-1", "1.0-2"], "pkgbase": "foo", "dir": "pkgs/foo"})
        self.assertEqual(pkg.orphan_files(), [], "删干净了，没有留下没登记的包文件")

    def test_unknown_name_changes_nothing(self):
        before = (self.files(), pkg.read_repo(), pkg.load_state())
        with self.assertRaises(C.PslError) as cm:
            self.remove("foo", "nope")
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("psl-local 里没有 nope", str(cm.exception))
        self.assertIn("现有的包：bar、baz、foo、foo-bar", str(cm.exception))
        self.assertEqual(self.fake.calls, [], "不起容器")
        self.assertEqual((self.files(), pkg.read_repo(), pkg.load_state()), before)
        self.assertFalse(self.fake.lock_held())
        self.remove("baz")
        with self.assertRaises(C.PslError) as cm:
            self.remove("baz")
        self.assertIn("已经删除过", str(cm.exception))
        with self.assertRaises(C.PslError) as cm:
            self.remove(" ")
        self.assertEqual(cm.exception.code, 2)

    def test_empty_repo(self):
        (self.r.dir / pkg.DB_NAME).unlink()
        with self.assertRaises(C.PslError) as cm:
            self.remove("foo")
        self.assertIn("psl-local 是空的", str(cm.exception))

    def test_container_failure_keeps_files_and_registration(self):
        self.fake.fail_rc = 1
        before = (self.files(), pkg.read_repo())
        with self.assertRaises(C.PslError) as cm:
            self.remove("foo")
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("repo-remove 模拟失败", str(cm.exception))
        self.assertEqual((self.files(), pkg.read_repo()), before)
        entries = pkg.read_repo()
        self.assertEqual(pkg.recorded_inputs(entries, pkg.load_state())["foo"], "sha256:f", "登记照样有效")
        self.assertFalse(self.fake.lock_held())

    def test_interrupted_after_repo_remove_still_remembers_the_version(self):
        """repo-remove 之后、写完状态之前被打断（Ctrl-C、SIGKILL）：数据库里已经没有 baz，发布历史里必须已经有它。"""
        with mock.patch.object(pkg, "_delete_pkg_files", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.remove("baz")
        self.assertNotIn("baz", pkg.read_repo())
        payload = pkg._registered_payload(pkg.read_repo(verify=True), pkg.load_state(), False, False)
        self.assertEqual((payload["entries"]["baz"]["version"], payload["entries"]["baz"]["max_version"]), (None, "1-1"))
        self.assertFalse(self.fake.lock_held())

    def test_removed_versions_are_never_reused(self):
        self.remove("foo", "baz")
        entries = pkg.read_repo(verify=True)
        payload = pkg._registered_payload(entries, pkg.load_state(), False, False)
        rig = StampRig("foo")
        try:
            rc, action, d = rig.run(payload, pkgver="1.0")
            self.assertEqual((action, d["version"], d["reason"], d["registered"]), ("build", "1.0-3", "bumped", None))
            rc, action, d = rig.run(payload, pkgver="0.9")
            self.assertEqual((rc, d["action"]), (3, "refused"))
            self.assertIn("psl-local 里现在没有这个包", d["error"])
        finally:
            rig.close()
        rig = StampRig("baz")
        try:
            rc, action, d = rig.run(payload, pkgver="1")
            self.assertEqual((action, d["version"]), ("build", "1-2"), "旧格式的记录删除时记下的 1-1 也不再用")
        finally:
            rig.close()

    def test_cli(self):
        from psl import cli
        a = cli.build_parser().parse_args(["pkg", "remove", "a", "b"])
        self.assertIs(a.func, pkg.cmd_remove)
        self.assertEqual(a.names, ["a", "b"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["pkg", "--help"])
        self.assertRegex(out.getvalue(), r"remove\s+从 psl-local 删除包")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["pkg", "remove"])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["pkg", "remove", "nope"]), 1)
        self.assertIn("psl-local 里没有 nope", err.getvalue())


class LayoutTest(unittest.TestCase):
    def test_standard_dirs_exist_in_dependency_order(self):
        names = [Path(d).name for d in pkg.STANDARD_DIRS]
        self.assertEqual(names, ["psl-devkit", "pico-copro", "psl-copro-sim", "monado-pico", "psl-emu-guest",
                                 "psl-emu-copro"])
        for d in pkg.STANDARD_DIRS:
            if d.startswith("local/") and not (C.DEVTOOLS / "local").is_dir():
                continue
            self.assertTrue((C.DEVTOOLS / d / "PKGBUILD").is_file(), d)

    def test_work_is_mounted_only_for_local_recipes(self):
        self.assertTrue(pkg.is_local_recipe(C.DEVTOOLS / "local" / "pkgs" / "monado-pico"))
        self.assertFalse(pkg.is_local_recipe(C.DEVTOOLS / "pkgs" / "psl-devkit"))
        self.assertFalse(pkg.is_local_recipe(C.DEVTOOLS / "localx"))
        self.assertEqual(pkg.work_mounts(C.DEVTOOLS / "pkgs" / "psl-emu-guest"), [])
        for host, inside, mode in pkg.work_mounts(C.DEVTOOLS / "local" / "pkgs" / "pico-copro"):
            self.assertEqual(mode, "ro")
            rel = host.relative_to(C.WORK).as_posix()
            self.assertIn(rel, pkg.WORK_SOURCES)
            self.assertEqual(inside, "/psl/work/" + rel)
            self.assertNotEqual(host.resolve(), C.WORK.resolve(), "绝不能把整个 WORK 挂进容器")


if __name__ == "__main__":
    unittest.main()
