"""psl.pkg：包文件名、仓库数据库、清理、发布结果、版本比较与版本决定、输入哈希、容器里的版本决定步骤。

不需要 docker：仓库数据库用 tarfile 现造（out/ 之外不放任何二进制或压缩文件）。
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import pkg  # noqa: E402


def _desc(name, version, filename, sha, base=None):
    return ("%%FILENAME%%\n%s\n\n%%NAME%%\n%s\n\n%%BASE%%\n%s\n\n%%VERSION%%\n%s\n\n%%DESC%%\ntest package\n\n"
            "%%CSIZE%%\n10\n\n%%ISIZE%%\n20\n\n%%SHA256SUM%%\n%s\n\n%%ARCH%%\nany\n\n%%BUILDDATE%%\n1796942970\n\n"
            "%%DEPENDS%%\nbash\nsystemd\n\n" % (filename, name, base or name, version, sha))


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
        """registered: [(name, version, filename, sha256)]"""
        db = self.dir / pkg.DB_NAME
        with tarfile.open(str(db), "w:gz") as tf:
            for name, ver, fn, sha in registered:
                d = tarfile.TarInfo("%s-%s" % (name, ver))
                d.type = tarfile.DIRTYPE
                d.mode = 0o755
                tf.addfile(d)
                body = _desc(name, ver, fn, sha).encode()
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
        out = subprocess.run(["bash", "-c", 'source /dev/stdin; printf "%s|%s|%s|%s" "$epoch" "$pkgver" "$pkgrel" "$(pkgver)"'],
                             input=stamped, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, "0|0.1.0.r20261210.000000|3|0.1.0.r20261210.000000")
        out = subprocess.run(["bash", "-c", 'source /dev/stdin; printf "%s|%s|%s" "$epoch" "$pkgver" "$pkgrel"'],
                             input=pkg.stamp_pkgbuild("pkgname=x\npkgver=1\npkgrel=1\nepoch=1\n", "2:1-4"),
                             capture_output=True, text=True, check=True).stdout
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
            # 依赖的本地包换了版本：输入变了
            (b / "local-repo.txt").write_text("psl-local bar 2-2 [installed]\n")
            rc, action, d = run({"foo": dict(reg["foo"], inputs=h)})
            self.assertNotEqual(d["inputs"], h)
        finally:
            shutil.rmtree(str(t), ignore_errors=True)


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
            self.assertIn(host.name, pkg.WORK_SOURCES)
            self.assertEqual(inside, "/psl/work/" + host.name)
            self.assertNotEqual(host.resolve(), C.WORK.resolve(), "绝不能把整个 WORK 挂进容器")


if __name__ == "__main__":
    unittest.main()
