"""psl repo（psl/baserepo.py）的单元测试：不需要 Docker —— 容器层（_build_container / _plain_container）换成假的。

容器里才能证明的事（makepkg 的结果逐字节相同、pacman 接受数据库、验签）在 base/tests/repro-check.sh。
"""
import gzip
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import baserepo as B          # noqa: E402
from psl import cli                    # noqa: E402
from psl import common as C            # noqa: E402
from psl import pkg as P               # noqa: E402

# 命令行的默认后端是 Builder VM（M5.8）；这里的命令行测试换掉的是 docker 容器层，所以固定用 docker 后端。
# Builder VM 后端的分派在 BackendTest 里单独测。
os.environ["PSL_BUILD_BACKEND"] = "docker"

SDE = 1767225600
REAL_EXTRACT = B._extract_meta
REAL_CHECK_SDK = B.check_sdk

CONF = """# 测试
name = psltest
source_date_epoch = %d
packager = Test <test@localhost.invalid>
zstd_level = 19
pkg = pkgs/alpha
pkg = pkgs/beta
""" % SDE

ALPHA = """# alpha：脚本包
pkgname=alpha
pkgver=1.0.0
pkgrel=1
pkgdesc='alpha test package'
arch=('any')
license=('MIT')
depends=('bash')
source=('alpha.sh')

package() {
  install -Dm755 alpha.sh "$pkgdir/usr/bin/alpha"
}
"""

BETA = """pkgname=beta
pkgver=2.0
pkgrel=3
pkgdesc="beta test package"
arch=('aarch64')
license=('MIT')
depends=('glibc'
         'alpha>=1.0')   # 运行依赖
makedepends=('cmake')

build() { :; }
package() { :; }
"""


class Result:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class FakeBuilder:
    """假的构建容器：按 job.json、配方和输入的内容生成确定的“包文件”和元数据。"""

    def __init__(self):
        self.calls = []
        self.nondeterministic = False
        self.wrong_version = False
        self.srcinfo_extra = ""
        self.counter = 0
        self.before = None              # 容器“启动”前调用（模拟别的会话在构建期间改输入）
        self.after = None               # 容器“结束”前调用，参数是结果目录（模拟构建脚本在里面做手脚）
        self.installed_extra = {}       # 容器里多装的本仓库包

    def __call__(self, script, *, mounts, env, name):
        self.calls.append({"mounts": list(mounts), "env": dict(env), "name": name, "script": script})
        if self.before:
            self.before()
        by_target = {m[1]: Path(m[0]) for m in mounts}
        res, recipe = by_target[B.IN_RESULT], by_target[B.IN_PKGBUILD]
        job = json.loads((res / "job.json").read_text())
        info = B.parse_pkgbuild((recipe / "PKGBUILD").read_text())
        h = hashlib.sha256(json.dumps(job, sort_keys=True).encode())
        for line in P.tree_entries(recipe, "R", recipe=True):
            h.update(line.encode())
        for i in job["inputs"]:
            root = by_target["%s/%s" % (B.IN_INPUTS, i["rel"])]
            spec = B.InputSpec(i["path"], only=i["only"], exclude=i["exclude"])
            for line in B.input_entries(root, spec):
                h.update(line.encode())
        if self.nondeterministic:
            self.counter += 1
            h.update(str(self.counter).encode())
        version = "9.9-9" if self.wrong_version else job["version"]
        built = []
        for n in info["names"]:
            fn = "%s-%s-%s%s" % (n, version, info["arch"], B.PKGEXT)
            pkginfo = ("# fake\npkgname = %s\npkgbase = %s\npkgver = %s\npkgdesc = fake  %s\nbuilddate = %d\n"
                       "packager = Test\nsize = 1234\narch = %s\nlicense = MIT\ndepend = bash\n"
                       % (n, info["base"], version, n, job["sde"], info["arch"]))
            # 假的包文件：头一行是摘要，后面是“包里的” .PKGINFO 和文件清单（fake_extract 从这里取）
            (res / fn).write_bytes(b"FAKEPKG " + h.hexdigest().encode() + b" " + n.encode() + b"\n" + json.dumps(
                {"pkginfo": pkginfo, "files": ["usr/", "usr/bin/", "usr/bin/%s" % n]}, sort_keys=True).encode())
            built.append(fn)
        (res / "built.txt").write_text("\n".join(built) + "\n")
        lines = ["pkgbase = %s" % info["base"], "\tarch = %s" % info["arch"]]
        for k in ("depends", "makedepends", "checkdepends", "provides"):
            lines += ["\t%s = %s" % (k, d) for d in info[k]]
        lines += ["pkgname = %s" % n for n in info["names"]]
        (res / "srcinfo").write_text("\n".join(lines) + "\n" + self.srcinfo_extra)
        installed = dict(job["repo_deps"], **self.installed_extra)
        (res / "repo-installed.txt").write_text("".join("%s %s\n" % kv for kv in sorted(installed.items())))
        if self.after:
            self.after(res)
        return Result(0)


def fake_extract(directory, filenames):
    """假的 _extract_meta：从 FakeBuilder 生成的“包文件”里取 .PKGINFO 和文件清单。"""
    out = {}
    for fn in filenames:
        m = json.loads((Path(directory) / fn).read_bytes().split(b"\n", 1)[1].decode())
        out[fn] = (m["pkginfo"], list(m["files"]))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-baserepo-test-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.dev = self.tmp / "devtools"
        self.work = self.tmp / "work"
        (self.dev / "pkgs" / "alpha").mkdir(parents=True)
        (self.dev / "pkgs" / "beta").mkdir(parents=True)
        (self.dev / "base").mkdir()
        (self.dev / "pkgs" / "alpha" / "PKGBUILD").write_text(ALPHA)
        (self.dev / "pkgs" / "alpha" / "alpha.sh").write_text("#!/bin/sh\necho alpha\n")
        (self.dev / "pkgs" / "beta" / "PKGBUILD").write_text(BETA)
        (self.dev / "base" / "repo.conf").write_text(CONF)
        (self.work / "stageA" / "rootfs" / "overlay" / "etc").mkdir(parents=True)
        (self.work / "stageA" / "rootfs" / "overlay" / "etc" / "fstab").write_text("# fstab\n")
        (self.work / "stageA" / "rootfs" / "packages.txt").write_text("base\n")
        self.keys = self.tmp / "out" / "keys" / "repo"
        self.fake = FakeBuilder()
        self.plain = mock.Mock(return_value=Result(0))
        for target, attr, value in (
                (C, "DEVTOOLS", self.dev), (C, "OUT", self.tmp / "out"), (B, "KEY_DIR", self.keys),
                (B, "_build_container", self.fake), (B, "_plain_container", self.plain),
                (B, "_extract_meta", mock.Mock(side_effect=fake_extract)),
                (B, "check_sdk", lambda *a, **k: None),
                (B, "sdk_identity", lambda: ["K sdk-lock aaa", "K sdk-recipe bbb"])):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        for fn in ("info", "warn"):
            p = mock.patch.object(C, fn, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def cfg(self, **kw):
        return B.load_config(self.dev / "base" / "repo.conf", kw.get("repo_dir", self.tmp / "repo" / "psltest"),
                             kw.get("lock", self.tmp / "versions.lock"), self.work, kw.get("key_dir"))

    def inputs(self, name, text):
        (self.dev / "pkgs" / name / B.INPUTS_FILE).write_text(text)

    def lock(self):
        return json.loads((self.tmp / "versions.lock").read_text())


class ConfigTest(Base):
    def test_load(self):
        cfg = self.cfg()
        self.assertEqual((cfg.name, cfg.sde, cfg.zstd_level), ("psltest", SDE, 19))
        self.assertEqual(cfg.pkgs, ["pkgs/alpha", "pkgs/beta"])
        self.assertEqual(cfg.db_names, ("psltest.db", "psltest.files"))
        self.assertEqual(cfg.state_dir.name, "psltest.state")
        self.assertIn("source_date_epoch=%d" % SDE, cfg.build_items())

    def test_default_paths(self):
        cfg = B.load_config(self.dev / "base" / "repo.conf")
        self.assertEqual(cfg.lock, self.dev / "base" / "versions.lock")
        self.assertEqual(cfg.repo_dir, C.REPO_DIR / "psltest")
        self.assertEqual(cfg.key_dir, self.keys)

    def test_bad_conf(self):
        for bad in ("name psl\n", "bogus = 1\n", "pkg = /abs\n", "pkg = ../x\n", "pkg = a\npkg = a\n",
                    "name = a\nname = b\n"):
            with self.assertRaises(C.PslError, msg=bad):
                B.parse_conf(bad)
        for text in ("name = psl\n", CONF.replace("%d" % SDE, "tomorrow"), CONF.replace("= 19", "= 22"),
                     CONF.replace("psltest", C.LOCAL_REPO)):
            (self.dev / "base" / "repo.conf").write_text(text)
            with self.assertRaises(C.PslError, msg=text):
                self.cfg()

    def test_key_dir_must_be_inside(self):
        self.assertEqual(self.cfg(key_dir=self.keys / ".test-1").key_dir, self.keys / ".test-1")
        with self.assertRaises(C.PslError):
            self.cfg(key_dir=self.tmp / "elsewhere")
        with self.assertRaises(C.PslError):
            self.cfg(key_dir=self.keys.parent)

    def test_real_conf_parses(self):
        real = Path(__file__).resolve().parents[2] / "base" / "repo.conf"
        d = B.parse_conf(real.read_text(encoding="utf-8"))
        self.assertEqual(d["name"], "psl")
        self.assertTrue(str(d["source_date_epoch"]).isdigit())
        for fixture in ("base/tests/fixtures/repo.conf", "base/tests/fixtures/nondet/repo.conf"):
            B.parse_conf((real.parents[1] / fixture).read_text(encoding="utf-8"))


class RecipeTest(Base):
    def test_parse_pkgbuild(self):
        a = B.parse_pkgbuild(ALPHA)
        self.assertEqual((a["names"], a["arch"], a["version"], a["depends"]), (["alpha"], "any", "1.0.0-1", ["bash"]))
        self.assertFalse(a["has_pkgver_func"])
        b = B.parse_pkgbuild(BETA)
        self.assertEqual(b["version"], "2.0-3")
        self.assertEqual(b["depends"], ["glibc", "alpha>=1.0"])
        self.assertEqual(b["makedepends"], ["cmake"])
        e = B.parse_pkgbuild(ALPHA.replace("pkgrel=1", "pkgrel=1\nepoch=2") + "\npkgver() { echo x; }\n")
        self.assertEqual(e["version"], "2:1.0.0-1")
        self.assertTrue(e["has_pkgver_func"])
        # 函数体里的赋值不算
        f = B.parse_pkgbuild(ALPHA.replace("package() {", "package() {\ndepends=('zzz')"))
        self.assertEqual(f["depends"], ["bash"])
        s = B.parse_pkgbuild(ALPHA.replace("pkgname=alpha", "pkgbase=ab\npkgname=('a1' 'a2')"))
        self.assertEqual((s["base"], s["names"]), ("ab", ["a1", "a2"]))

    def test_parse_pkgbuild_rejects(self):
        for bad in (ALPHA.replace("pkgver=1.0.0", "pkgver=$(date +%s)"), ALPHA.replace("('any')", "('x86_64')"),
                    ALPHA.replace("('any')", "('any' 'aarch64')"), ALPHA.replace("depends=('bash')", "depends=(\"$x\")"),
                    ALPHA.replace("pkgrel=1\n", ""), ALPHA.replace("pkgname=alpha\n", ""),
                    # T5：包名会成为文件名的一部分
                    ALPHA.replace("pkgname=alpha", "pkgname=../../evil"), ALPHA.replace("pkgname=alpha", "pkgname=-x"),
                    ALPHA.replace("pkgname=alpha", "pkgname=.hidden"), ALPHA.replace("pkgname=alpha", "pkgname=Alpha"),
                    ALPHA.replace("pkgname=alpha", "pkgname='a b'"), ALPHA.replace("pkgname=alpha", "pkgbase=a/b\npkgname=alpha"),
                    ALPHA.replace("depends=('bash')", "depends=('bash')\nprovides=(\"x=$pkgver\")")):
            with self.assertRaises(C.PslError):
                B.parse_pkgbuild(bad)
        self.assertEqual(B.parse_pkgbuild(ALPHA.replace("depends=('bash')", "provides=('al=1.0' 'pha')"))["provides"],
                         ["al=1.0", "pha"])

    def test_parse_inputs(self):
        specs = B.parse_inputs("# 注释\nstageA/rootfs/overlay only=etc,usr exclude=*.orig,README\n"
                               "?kernel/out/psl   # 可选\n@repo-pubkey\npico-copro/\n")
        self.assertEqual([s.path for s in specs], ["stageA/rootfs/overlay", "kernel/out/psl", "@repo-pubkey", "pico-copro"])
        self.assertEqual((specs[0].only, specs[0].exclude, specs[0].optional), (("etc", "usr"), ("*.orig", "README"), False))
        self.assertTrue(specs[1].optional)
        self.assertEqual(specs[2].rel, "repo-pubkey")
        self.assertEqual(B.parse_inputs(specs[0].line())[0].as_dict(), specs[0].as_dict())

    def test_parse_inputs_rejects(self):
        for bad in ("vendor/firmware\n", "devtools/out/keys\n", "stageA\n", "../x\n", "/etc\n", "pico-copro\npico-copro\n",
                    "pico-copro only=a/b\n", "pico-copro only=..\n", "pico-copro mode=rw\n", "pico-copro only=\n", "?\n"):
            with self.assertRaises(C.PslError, msg=bad):
                B.parse_inputs(bad)

    def test_install_deps(self):
        cfg = self.cfg()
        recipes, skipped = B.load_recipes(cfg)
        self.assertEqual(skipped, [])
        alpha, beta = recipes
        self.assertEqual(alpha.install_deps(), [])                               # arch=any：不装运行依赖
        self.assertEqual(beta.install_deps(), ["cmake", "glibc", "alpha>=1.0"])  # 编译的包：makedepends + depends
        self.assertEqual(B.pkg_filenames(beta, "2.0-3"), ["beta-2.0-3-aarch64.pkg.tar.zst"])
        self.assertEqual(B.dep_name("alpha>=1.0"), "alpha")

    def test_missing_recipes(self):
        conf = self.dev / "base" / "repo.conf"
        conf.write_text(CONF + "pkg = local/pkgs/secret\n")
        recipes, skipped = B.load_recipes(self.cfg())
        self.assertEqual(([r.base for r in recipes], skipped), (["alpha", "beta"], ["local/pkgs/secret"]))
        conf.write_text(CONF + "pkg = pkgs/nothere\n")
        with self.assertRaises(C.PslError):
            B.load_recipes(self.cfg())

    def test_duplicate_names(self):
        (self.dev / "pkgs" / "beta" / "PKGBUILD").write_text(BETA.replace("pkgname=beta", "pkgname=alpha"))
        with self.assertRaises(C.PslError):
            B.load_recipes(self.cfg())

    def test_stamp(self):
        s = B.stamp_pkgbuild(ALPHA, "1.0.0-4")
        self.assertIn("\npkgrel=4\n", s)
        self.assertNotIn("epoch=", s)
        s = B.stamp_pkgbuild(ALPHA, "3:1.2-5")
        self.assertIn("pkgver=1.2\npkgrel=5\nepoch=3\n", s)
        self.assertEqual(B.parse_pkgbuild(s)["version"], "3:1.2-5")
        s = B.stamp_pkgbuild(ALPHA.replace("pkgrel=1", "pkgrel=1\nepoch=7"), "1.0.0-2")
        self.assertEqual(B.parse_pkgbuild(s)["version"], "1.0.0-2")
        self.assertIn("package() {", s)


class InputsTest(Base):
    def tree(self):
        o = self.work / "stageA" / "rootfs" / "overlay"
        (o / "usr" / "bin").mkdir(parents=True)
        (o / "usr" / "bin" / "tool").write_text("#!/bin/sh\n")
        os.chmod(str(o / "usr" / "bin" / "tool"), 0o755)
        (o / "etc" / ".hidden").write_text("x")
        (o / "etc" / "fstab~").write_text("x")
        (o / "etc" / "fstab.orig").write_text("x")
        (o / ".git").mkdir()
        (o / ".git" / "config").write_text("x")
        (o / "empty").mkdir()
        os.symlink("fstab", str(o / "etc" / "mtab"))
        return o

    def test_input_files_and_entries(self):
        o = self.tree()
        got = [(r, k) for r, k, _ in B.input_files(o, B.InputSpec("stageA/rootfs/overlay"))]
        self.assertEqual(got, [("etc/fstab", "F"), ("etc/mtab", "L"), ("usr/bin/tool", "F")])
        only = B.input_files(o, B.InputSpec("stageA/rootfs/overlay", only=("usr",)))
        self.assertEqual([r for r, _, _ in only], ["usr/bin/tool"])
        ex = B.input_files(o, B.InputSpec("stageA/rootfs/overlay", exclude=("to*", "mtab")))
        self.assertEqual([r for r, _, _ in ex], ["etc/fstab"])
        lines = B.input_entries(o, B.InputSpec("stageA/rootfs/overlay"))
        self.assertEqual(lines[1], "I stageA/rootfs/overlay/etc/mtab -> fstab")
        self.assertRegex(lines[2], r"^I stageA/rootfs/overlay/usr/bin/tool x [0-9a-f]{64}$")
        f = self.work / "stageA" / "rootfs" / "packages.txt"
        self.assertEqual(B.input_entries(f, B.InputSpec("stageA/rootfs/packages.txt")),
                         ["I stageA/rootfs/packages.txt - " + C.sha256_file(f)])

    def test_copy_normalised(self):
        o = self.tree()
        os.chmod(str(o / "etc" / "fstab"), 0o600)
        dest = self.tmp / "copy" / "overlay"
        n = B.copy_normalised(o, B.InputSpec("stageA/rootfs/overlay"), dest, SDE)
        self.assertEqual(n, 3)
        self.assertEqual(sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")),
                         ["etc", "etc/fstab", "etc/mtab", "usr", "usr/bin", "usr/bin/tool"])
        self.assertEqual(os.stat(str(dest / "etc" / "fstab")).st_mode & 0o777, 0o644)
        self.assertEqual(os.stat(str(dest / "usr" / "bin" / "tool")).st_mode & 0o777, 0o755)
        self.assertEqual(os.readlink(str(dest / "etc" / "mtab")), "fstab")
        for p in [dest] + list(dest.rglob("*")):
            self.assertEqual(int(os.lstat(str(p)).st_mtime), SDE, p)
        f = self.tmp / "copy" / "one" / "packages.txt"
        B.copy_normalised(self.work / "stageA" / "rootfs" / "packages.txt", B.InputSpec("stageA/rootfs/packages.txt"), f, SDE)
        self.assertEqual((f.read_text(), int(f.stat().st_mtime)), ("base\n", SDE))

    def test_container_prepare(self):
        self.inputs("alpha", "stageA/rootfs/overlay\nstageA/rootfs/packages.txt\n")
        recipe = self.dev / "pkgs" / "alpha"
        (recipe / ".DS_Store").write_text("x")
        (recipe / "build-psl").mkdir()
        (recipe / "build-psl" / "junk").write_text("x")
        (recipe / "alpha-1-1-any.pkg.tar.zst").write_text("x")
        inside = self.tmp / "inside"
        build = inside / "build"
        build.mkdir(parents=True)
        (inside / "in" / "stageA" / "rootfs").mkdir(parents=True)
        shutil.copytree(str(self.work / "stageA" / "rootfs" / "overlay"), str(inside / "in" / "stageA" / "rootfs" / "overlay"))
        shutil.copy(str(self.work / "stageA" / "rootfs" / "packages.txt"), str(inside / "in" / "stageA" / "rootfs"))
        r = B.load_recipe("pkgs/alpha")
        job = {"version": "1.0.0-5", "sde": SDE, "install": ["cmake", "alpha>=1"], "inputs": [s.as_dict() for s in r.inputs]}
        (inside / "job.json").write_text(json.dumps(job))
        with mock.patch.object(B, "IN_PKGBUILD", str(recipe)), mock.patch.object(B, "IN_INPUTS", str(inside / "in")), \
                mock.patch.object(B, "IN_WORK", str(inside / "work")), mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(B.container_prepare([str(inside / "job.json"), str(build)]), 0)
            self.assertEqual(sorted(p.name for p in (build / "recipe").iterdir()), ["PKGBUILD", "alpha.sh", "psl-inputs"])
            self.assertIn("pkgrel=5", (build / "recipe" / "PKGBUILD").read_text())
            self.assertEqual(int((build / "recipe" / "PKGBUILD").stat().st_mtime), SDE)
            self.assertEqual((build / "install.txt").read_text(), "cmake\nalpha>=1\n")
            self.assertEqual((inside / "work" / "stageA" / "rootfs" / "overlay" / "etc" / "fstab").read_text(), "# fstab\n")
            self.assertTrue((inside / "work" / "stageA" / "rootfs" / "packages.txt").is_file())
            shutil.rmtree(str(inside / "in" / "stageA" / "rootfs" / "overlay"))
            shutil.rmtree(str(build / "recipe"))
            self.assertEqual(B.container_prepare([str(inside / "job.json"), str(build)]), 1)    # 输入没挂进来

    def manifest(self, name="alpha", deps=None):
        cfg = self.cfg()
        return B.manifest_hash(B.manifest(cfg, B.load_recipe("pkgs/" + name), deps or {}))

    def test_manifest_hash_sensitivity(self):
        self.inputs("alpha", "stageA/rootfs/overlay\n")
        h0 = self.manifest()
        self.assertRegex(h0, r"^sha256:[0-9a-f]{64}$")
        o = self.work / "stageA" / "rootfs" / "overlay"
        # 不算输入的东西
        (o / ".DS_Store").write_text("x")
        (o / "etc" / "fstab~").write_text("x")
        (self.dev / "pkgs" / "alpha" / ".alpha.sh.swp").write_text("x")
        os.utime(str(o / "etc" / "fstab"), (1, 1))
        (self.work / "stageA" / "rootfs" / "packages.txt").write_text("没声明的输入\n")
        self.assertEqual(self.manifest(), h0)
        seen = {h0}

        def changed(what):
            h = self.manifest()
            self.assertNotIn(h, seen, what)
            seen.add(h)

        (o / "etc" / "fstab").write_text("# changed\n")
        changed("输入的内容")
        os.chmod(str(o / "etc" / "fstab"), 0o755)
        changed("输入的可执行位")
        (o / "etc" / "new").write_text("")
        changed("输入里新增文件")
        (self.dev / "pkgs" / "alpha" / "alpha.sh").write_text("#!/bin/sh\necho changed\n")
        changed("配方的源文件")
        self.inputs("alpha", "stageA/rootfs/overlay exclude=new\n")
        changed("psl-inputs")
        self.assertNotIn(self.manifest(deps={"dep": "1-1"}), seen)
        self.assertNotEqual(self.manifest(deps={"dep": "1-1"}), self.manifest(deps={"dep": "1-2"}))
        conf = self.dev / "base" / "repo.conf"
        before_conf = self.manifest()
        for old, new in (("%d" % SDE, "%d" % (SDE + 1)), ("Test <", "Other <"), ("= 19", "= 3")):
            conf.write_text(CONF.replace(old, new))
            changed("repo.conf：" + old)
        conf.write_text(CONF.replace("psltest", "othername"))      # 仓库名不影响包
        self.assertEqual(self.manifest(), before_conf)
        with mock.patch.object(B, "sdk_identity", lambda: ["K sdk-lock zzz", "K sdk-recipe bbb"]):
            changed("SDK 的锁")

    def test_manifest_diff(self):
        old = ["V 1", "C packager=a", "I x/a - 111", "I x/b - 222", "D dep 1-1"]
        new = ["V 1", "C packager=b", "I x/a - 999", "I x/c - 333", "D dep 1-2"]
        d = B.manifest_diff(old, new)
        self.assertEqual(len(d), 5)
        self.assertTrue(any(l.startswith("改了 I x/a - 999") for l in d))
        self.assertIn("去掉 I x/b - 222", d)
        self.assertIn("新增 I x/c - 333", d)
        self.assertTrue(any("C packager=b" in l for l in d))
        self.assertEqual(B.manifest_diff(old, old), [])
        self.assertIn("共 30 处", B.manifest_diff([], ["I f%d - x" % i for i in range(30)])[-1])

    def test_pubkey_input_reads_only_public_files(self):
        self.inputs("alpha", "?@repo-pubkey\n")
        cfg = self.cfg()
        r = B.load_recipe("pkgs/alpha")
        self.assertIsNone(B.input_root(cfg, r.inputs[0]))
        (self.keys / "private-keys-v1.d").mkdir(parents=True)
        (self.keys / "private-keys-v1.d" / "secret.key").write_text("SECRET")
        (self.keys / B.PUBKEY_NAME).write_text("PUBLIC\n")
        (self.keys / B.FPR_NAME).write_text("A" * 40 + "\n")
        lines = B.manifest(cfg, r, {})
        ilines = [l for l in lines if l.startswith("I ")]
        self.assertEqual([l.split()[1] for l in ilines], ["repo-pubkey/fingerprint", "repo-pubkey/pubkey.asc"])
        recipe, roots = B.stage_inputs(cfg, r, self.tmp / "stage")
        self.assertEqual(sorted(p.name for p in roots[B.PUBKEY_INPUT].iterdir()), ["fingerprint", "pubkey.asc"])
        self.assertEqual(B.manifest(cfg, r, {}, recipe, roots), lines)      # 按副本算 = 按原处算
        self.assertFalse(any("secret" in p.name or "private" in p.name for p in (self.tmp / "stage").rglob("*")))


class DecideTest(unittest.TestCase):
    def test_floor(self):
        """R2：定下的版本一定比这个包写进过锁的最高版本新。"""
        e = {"version": "1.0-2", "inputs": "sha256:a", "files": {}}
        self.assertEqual(B.decide(None, "sha256:a", "1.0-1", False, True, "1.0-2"), ("new", "1.0-3"))
        self.assertEqual(B.decide(None, "sha256:a", "1.0-1", False, True, "1.0-1"), ("new", "1.0-2"))
        self.assertEqual(B.decide(None, "sha256:a", "1.1-1", False, True, "1.0-7"), ("new", "1.1-1"))
        self.assertEqual(B.decide(None, "sha256:a", "1.0-1", False, True, "2:0.1-1"), ("new", "2:0.1-2"))
        self.assertEqual(B.decide(None, "sha256:a", "1.0-1", False, False, "1.0-2"), ("refuse-new", "1.0-3"))
        self.assertEqual(B.decide(e, "sha256:b", "1.0-1", True, True, "1.0-2"), ("bump", "1.0-3"))
        self.assertEqual(B.decide(e, "sha256:b", "1.0-1", True, True, "1.0-5"), ("bump", "1.0-6"))   # 锁被手工改低过
        self.assertEqual(B.decide(e, "sha256:b", "1.1-1", True, True, "1.1-1"), ("bump", "1.1-2"))
        self.assertEqual(B.decide(e, "sha256:a", "1.0-1", True, False, "1.0-9"), ("skip", "1.0-2"))

    def test_table(self):
        e = {"version": "1.0-2", "inputs": "sha256:a", "files": {}}
        self.assertEqual(B.decide(None, "sha256:a", "1.0-1", False, False), ("refuse-new", "1.0-1"))
        self.assertEqual(B.decide(None, "sha256:a", "1.0-1", False, True), ("new", "1.0-1"))
        self.assertEqual(B.decide(e, "sha256:a", "1.0-1", True, False), ("skip", "1.0-2"))
        self.assertEqual(B.decide(e, "sha256:a", "9.0-1", True, True), ("skip", "1.0-2"))
        self.assertEqual(B.decide(e, "sha256:a", "1.0-1", False, False), ("rebuild", "1.0-2"))
        self.assertEqual(B.decide(e, "sha256:b", "1.0-1", True, False), ("refuse-drift", "1.0-2"))
        self.assertEqual(B.decide(e, "sha256:b", "1.0-1", True, True), ("bump", "1.0-3"))
        self.assertEqual(B.decide(e, "sha256:b", "1.0-2", True, True), ("bump", "1.0-3"))
        self.assertEqual(B.decide(e, "sha256:b", "1.1-1", True, True), ("bump", "1.1-1"))
        self.assertEqual(B.decide(e, "sha256:b", "1:0.1-1", True, True), ("bump", "1:0.1-1"))


PKGINFO = """# Generated by makepkg 7.1.0
# using fakeroot version 1.37.2
pkgname = demo
pkgbase = demo-base
xdata = pkgtype=pkg
pkgver = 1:2.0-3
pkgdesc = Demo  package   with = sign
url = https://example.org/demo
builddate = 1767225600
packager = Test <test@localhost.invalid>
size = 4096
arch = aarch64
license = MIT
license = Apache-2.0
group = psl
replaces = old-demo
conflict = other-demo
provides = demo-api=2
depend = glibc
depend = bash>=5
optdepend = vim: 编辑
makedepend = cmake
checkdepend = python
"""

DESC = """%FILENAME%
demo-1:2.0-3-aarch64.pkg.tar.zst

%NAME%
demo

%BASE%
demo-base

%VERSION%
1:2.0-3

%DESC%
Demo package with = sign

%GROUPS%
psl

%CSIZE%
777

%ISIZE%
4096

%SHA256SUM%
abc

%URL%
https://example.org/demo

%LICENSE%
MIT
Apache-2.0

%ARCH%
aarch64

%BUILDDATE%
1767225600

%PACKAGER%
Test <test@localhost.invalid>

%REPLACES%
old-demo

%CONFLICTS%
other-demo

%PROVIDES%
demo-api=2

%DEPENDS%
glibc
bash>=5

%OPTDEPENDS%
vim: 编辑

%MAKEDEPENDS%
cmake

%CHECKDEPENDS%
python

"""


class DbTest(unittest.TestCase):
    def test_desc_matches_repo_add_layout(self):
        info = B.parse_pkginfo(PKGINFO)
        self.assertEqual(B.desc_text(info, "demo-1:2.0-3-aarch64.pkg.tar.zst", 777, "abc"), DESC)
        minimal = B.parse_pkginfo("pkgname = m\npkgver = 1-1\narch = any\nsize = 0\n")
        d = B.desc_text(minimal, "m-1-1-any.pkg.tar.zst", 5, "ff")
        self.assertEqual(d, "%FILENAME%\nm-1-1-any.pkg.tar.zst\n\n%NAME%\nm\n\n%VERSION%\n1-1\n\n%CSIZE%\n5\n\n"
                            "%ISIZE%\n0\n\n%SHA256SUM%\nff\n\n%ARCH%\nany\n\n")
        self.assertEqual(B.files_text(["usr/", "usr/bin/x"]), "%FILES%\nusr/\nusr/bin/x\n")

    def test_gzip_stored(self):
        for data in (b"", b"x", os.urandom(0xFFFF), os.urandom(0xFFFF + 1), b"ab" * 100000):
            z = B.gzip_stored(data)
            self.assertEqual(gzip.decompress(z), data)
            self.assertEqual(z[:10], b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03")     # 没有时间、没有文件名
            self.assertEqual(B.gzip_stored(data), z)

    def test_db_bytes(self):
        entries = [{"name": "zeta", "version": "1-1", "desc": "%NAME%\nzeta\n\n", "files": ["usr/"]},
                   {"name": "alpha", "version": "2-1", "desc": "%NAME%\nalpha\n\n", "files": ["etc/", "etc/a"]}]
        db = B.db_bytes(entries, False, SDE)
        self.assertEqual(db, B.db_bytes(list(reversed(entries)), False, SDE))       # 与给出的顺序无关
        self.assertEqual(hashlib.sha256(db).hexdigest(), hashlib.sha256(B.db_bytes(entries, False, SDE)).hexdigest())
        tf = tarfile.open(fileobj=io.BytesIO(gzip.decompress(db)))
        ms = tf.getmembers()
        self.assertEqual([m.name for m in ms], ["alpha-2-1", "alpha-2-1/desc", "zeta-1-1", "zeta-1-1/desc"])
        for m in ms:
            self.assertEqual((m.mtime, m.uid, m.gid, m.uname, m.gname), (SDE, 0, 0, "", ""))
        self.assertTrue(ms[0].isdir())
        self.assertEqual((ms[0].mode, ms[1].mode), (0o755, 0o644))
        self.assertEqual(tf.extractfile("zeta-1-1/desc").read(), b"%NAME%\nzeta\n\n")
        fdb = tarfile.open(fileobj=io.BytesIO(gzip.decompress(B.db_bytes(entries, True, SDE))))
        self.assertEqual(fdb.getnames(), ["alpha-2-1", "alpha-2-1/desc", "alpha-2-1/files", "zeta-1-1", "zeta-1-1/desc",
                                          "zeta-1-1/files"])
        self.assertEqual(fdb.extractfile("alpha-2-1/files").read(), b"%FILES%\netc/\netc/a\n")
        self.assertNotEqual(B.db_bytes(entries, False, SDE + 1), db)
        empty = tarfile.open(fileobj=io.BytesIO(gzip.decompress(B.db_bytes([], False, SDE))))
        self.assertEqual(empty.getnames(), [])
        with self.assertRaises(C.PslError):
            B.db_bytes(entries + [entries[0]], False, SDE)

    def test_known_db_digest(self):
        """数据库的字节在不同的 Python / zlib 上都一样（两个 Python 跑同一个测试，摘要写死）。"""
        entries = [{"name": "a", "version": "1-1", "desc": "%NAME%\na\n\n", "files": ["usr/"]}]
        self.assertEqual(hashlib.sha256(B.db_bytes(entries, True, SDE)).hexdigest(), KNOWN_DB_DIGEST)

    def test_parsers(self):
        d = B.diff_members("a f 644:111 usr/x\na f 644:222 usr/same\na l t usr/l\nb f 644:999 usr/x\n"
                           "b f 644:222 usr/same\nb d 755 usr/new dir\nb l t usr/l\n")
        self.assertEqual(len(d), 2)
        self.assertIn("usr/x：参考 f 644:111 / 这次 f 644:999", d)
        self.assertIn("usr/new dir：参考 （没有） / 这次 d 755", d)
        si = B.parse_srcinfo("pkgbase = x\n\tarch = any\n\tdepends = a\n\tdepends_aarch64 = b\n\npkgname = x\n")
        self.assertEqual(si["depends"], ["a", "b"])


KNOWN_DB_DIGEST = "f2b73a7285db14c183ae0e26c75959bd9c0f4ee0a80d8b17e19366bef8654bc6"


class BuildTest(Base):
    def build(self, *names, **kw):
        return B.build(self.cfg(), names, **kw)

    def files(self):
        d = self.tmp / "repo" / "psltest"
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []

    def test_new_package_needs_update_lock(self):
        with self.assertRaises(C.PslError) as cm:
            self.build()
        self.assertIn("--update-lock", str(cm.exception))
        self.assertEqual(self.fake.calls, [])
        self.assertFalse((self.tmp / "versions.lock").exists())
        self.assertEqual(self.files(), ["psltest.db", "psltest.files"])      # 空数据库

    def test_build_lock_skip(self):
        res = self.build(update_lock=True)
        self.assertEqual([(r["name"], r["action"], r["version"]) for r in res],
                         [("alpha", "new", "1.0.0-1"), ("beta", "new", "2.0-3")])
        lock = self.lock()
        self.assertEqual(sorted(lock), ["alpha", "beta"])
        fn = "alpha-1.0.0-1-any.pkg.tar.zst"
        self.assertEqual(lock["alpha"]["files"], {fn: C.sha256_file(self.tmp / "repo" / "psltest" / fn)})
        self.assertRegex(lock["alpha"]["inputs"], "^sha256:")
        self.assertEqual(self.files(), [fn, "beta-2.0-3-aarch64.pkg.tar.zst", "psltest.db", "psltest.files"])
        # 构建容器：只挂配方、仓库（只读）、结果目录、引擎代码；环境固定
        call = self.fake.calls[0]
        self.assertEqual(sorted((m[1], m[2]) for m in call["mounts"]),
                         [("/psl/lib/psl", "ro"), ("/psl/pkgbuild", "ro"), ("/psl/repo", "ro"), ("/psl/result", "rw")])
        self.assertEqual(call["env"]["SOURCE_DATE_EPOCH"], str(SDE))
        self.assertEqual((call["env"]["PSL_FIXED_PKGVER"], call["env"]["TZ"], call["env"]["LANG"]), ("1.0.0", "UTC", "C"))
        self.assertEqual(self.fake.calls[1]["env"]["PSL_FIXED_PKGVER"], "2.0")
        # beta 的输入里有 alpha 的版本
        state = (self.tmp / "repo" / "psltest.state" / "inputs" / "beta.txt").read_text()
        self.assertIn("D alpha 1.0.0-1\n", state)
        # 数据库
        tf = tarfile.open(fileobj=io.BytesIO(gzip.decompress((self.tmp / "repo" / "psltest" / "psltest.db").read_bytes())))
        self.assertEqual(tf.getnames(), ["alpha-1.0.0-1", "alpha-1.0.0-1/desc", "beta-2.0-3", "beta-2.0-3/desc"])
        desc = tf.extractfile("alpha-1.0.0-1/desc").read().decode()
        self.assertIn("%FILENAME%\n" + fn + "\n", desc)
        self.assertIn("%SHA256SUM%\n" + lock["alpha"]["files"][fn] + "\n", desc)
        self.assertIn("%DESC%\nfake alpha\n", desc)
        self.assertEqual(B.verify(self.cfg()), [])
        # 再来一次：什么都不构建
        n = len(self.fake.calls)
        res = self.build()
        self.assertEqual([r["action"] for r in res], ["skip", "skip"])
        self.assertEqual(len(self.fake.calls), n)
        self.assertEqual(self.lock(), lock)

    def test_reproducible_in_fresh_dir(self):
        self.build(update_lock=True)
        first = {p.name: C.sha256_file(p) for p in (self.tmp / "repo" / "psltest").iterdir()}
        cfg2 = self.cfg(repo_dir=self.tmp / "repo2" / "psltest")
        res = B.build(cfg2)                                     # 同一把锁，全新的目录，不加 --update-lock
        self.assertEqual([r["action"] for r in res], ["rebuild", "rebuild"])
        self.assertEqual({p.name: C.sha256_file(p) for p in cfg2.repo_dir.iterdir()}, first)

    def test_drift_refused_then_accepted(self):
        self.inputs("alpha", "stageA/rootfs/packages.txt\n")
        self.build(update_lock=True)
        lock = self.lock()
        before = self.files()
        (self.work / "stageA" / "rootfs" / "packages.txt").write_text("base\nsudo\n")
        n = len(self.fake.calls)
        with self.assertRaises(C.PslError) as cm:
            self.build()
        msg = str(cm.exception)
        self.assertIn("alpha 的输入变了", msg)
        self.assertIn("stageA/rootfs/packages.txt", msg)
        self.assertIn("--update-lock", msg)
        self.assertEqual((len(self.fake.calls), self.lock(), self.files()), (n, lock, before))
        self.assertTrue(any("alpha" in p and "输入与锁不同" in p for p in B.verify(self.cfg())))
        res = self.build(update_lock=True)
        self.assertEqual([(r["action"], r["version"]) for r in res], [("bump", "1.0.0-2"), ("bump", "2.0-4")])
        self.assertEqual(self.files(), ["alpha-1.0.0-2-any.pkg.tar.zst", "beta-2.0-4-aarch64.pkg.tar.zst",
                                        "psltest.db", "psltest.files"])
        self.assertEqual(self.lock()["alpha"]["version"], "1.0.0-2")
        self.assertEqual(B.verify(self.cfg()), [])
        # 配方里写了更新的版本：用它
        pb = self.dev / "pkgs" / "alpha" / "PKGBUILD"
        pb.write_text(ALPHA.replace("pkgver=1.0.0", "pkgver=1.1.0"))
        res = self.build("alpha", update_lock=True)
        self.assertEqual((res[0]["action"], res[0]["version"]), ("bump", "1.1.0-1"))

    def test_input_mounts_and_optional_skip(self):
        self.inputs("alpha", "stageA/rootfs/overlay only=etc\n?kernel/out/psl\n")
        res = self.build("alpha", update_lock=True)
        self.assertEqual((res[0]["action"], res[0]["packages"]), ("skipped", []))
        self.assertFalse((self.tmp / "versions.lock").exists())
        rows = {r["name"]: r for r in B.status(self.cfg())}
        self.assertEqual(rows["alpha"]["state"], "skipped")
        self.assertEqual([p for p in B.verify(self.cfg()) if p.startswith("alpha")], [])     # 跳过不算问题
        (self.work / "kernel" / "out" / "psl").mkdir(parents=True)
        (self.work / "kernel" / "out" / "psl" / "Image").write_bytes(b"\x00kernel")
        self.build(update_lock=True)
        call = [c for c in self.fake.calls if c["env"]["PSL_BASE_LABEL"] == "pkgs/alpha"][-1]
        mounts = {m[1]: (Path(m[0]), m[2]) for m in call["mounts"]}
        self.assertEqual(len(mounts), 6)
        tmp_root = self.tmp / "out" / "tmp"
        for target in ("/psl/pkgbuild", "/psl/in/stageA/rootfs/overlay", "/psl/in/kernel/out/psl"):
            host, mode = mounts[target]
            self.assertEqual(mode, "ro")
            self.assertIn(tmp_root, host.parents, "挂的是宿主上的规范化副本，不是原处：%s" % target)
        for host, _ in mounts.values():                        # WORK、配方原目录、密钥目录都不挂
            self.assertNotIn(self.work, [host] + list(host.parents))
            self.assertNotIn(host, (self.dev / "pkgs" / "alpha", self.keys, self.keys.parent))
        self.assertEqual([m for m in mounts.values() if m[1] == "rw"], [(mounts["/psl/result"][0], "rw")])

    def test_dependency_on_unbuilt_package(self):
        self.inputs("alpha", "?kernel/out/psl\n")
        with self.assertRaises(C.PslError) as cm:
            self.build(update_lock=True)
        self.assertIn("还没有构建好", str(cm.exception))

    def test_required_input_missing(self):
        self.inputs("alpha", "monado-pico\n")
        with self.assertRaises(C.PslError) as cm:
            self.build(update_lock=True)
        self.assertIn("monado-pico", str(cm.exception))

    def test_repair_and_unreproducible(self):
        self.build(update_lock=True)
        lock = self.lock()
        d = self.tmp / "repo" / "psltest"
        fn = "alpha-1.0.0-1-any.pkg.tar.zst"
        good = (d / fn).read_bytes()
        (d / fn).write_bytes(good + b"x")
        (d / "beta-2.0-3-aarch64.pkg.tar.zst").unlink()
        probs = B.verify(self.cfg())
        self.assertTrue(any("sha256 与锁不符" in p for p in probs))
        self.assertTrue(any("不存在" in p for p in probs))
        res = self.build()
        self.assertEqual([r["action"] for r in res], ["rebuild", "rebuild"])
        self.assertEqual(((d / fn).read_bytes(), self.lock()), (good, lock))
        self.assertEqual(B.verify(self.cfg()), [])
        # 结果与锁不符 = 不可复现：失败，锁和现有的包都不动（--update-lock 也一样）
        (d / fn).unlink()
        self.fake.nondeterministic = True
        self.plain.return_value = Result(0, "a f 644:1 usr/bin/alpha\nb f 644:2 usr/bin/alpha\n")
        for update in (False, True):
            with self.assertRaises(C.PslError) as cm:
                self.build(update_lock=update)
            self.assertIn("不可复现", str(cm.exception))
            self.assertEqual(self.lock(), lock)
            self.assertFalse((d / fn).exists())
        self.assertTrue((self.tmp / "repo" / "psltest.state" / "unreproducible" / fn).is_file())

    def test_unreproducible_lists_members_against_reference(self):
        self.build(update_lock=True)
        cfg2 = self.cfg(repo_dir=self.tmp / "repo2" / "psltest")
        self.fake.nondeterministic = True
        self.plain.return_value = Result(0, "a f 644:1 usr/bin/alpha\nb f 644:2 usr/bin/alpha\na f 644:3 same\nb f 644:3 same\n")
        with self.assertRaises(C.PslError) as cm:
            B.build(cfg2, reference_dir=self.cfg().repo_dir)
        msg = str(cm.exception)
        self.assertIn("usr/bin/alpha：参考 f 644:1 / 这次 f 644:2", msg)
        self.assertNotIn("same", msg)
        mounts = self.plain.call_args[1]["mounts"]
        self.assertEqual([(m[1], m[2]) for m in mounts], [("/psl/a.pkg", "ro"), ("/psl/b.pkg", "ro")])

    def test_pkgver_function_must_honour_fixed_version(self):
        pb = self.dev / "pkgs" / "alpha" / "PKGBUILD"
        pb.write_text(ALPHA + "\npkgver() { date +%s; }\n")
        self.fake.wrong_version = True
        with self.assertRaises(C.PslError) as cm:
            self.build(update_lock=True)
        self.assertIn("PSL_FIXED_PKGVER", str(cm.exception))
        self.assertFalse((self.tmp / "versions.lock").exists())

    def test_srcinfo_cross_check(self):
        self.fake.srcinfo_extra = "\tdepends = sneaky\n"
        with self.assertRaises(C.PslError) as cm:
            self.build(update_lock=True)
        self.assertIn("静态解析", str(cm.exception))

    def test_build_failure(self):
        with mock.patch.object(B, "_build_container", lambda *a, **k: Result(3)):
            with self.assertRaises(C.PslError) as cm:
                self.build(update_lock=True)
        self.assertEqual(cm.exception.code, 3)
        self.assertEqual(list((self.tmp / "out" / "tmp").iterdir()), [])     # 临时目录清掉了

    def test_named_build_and_unknown(self):
        self.build(update_lock=True)
        (self.dev / "pkgs" / "beta" / "PKGBUILD").write_text(BETA + "# 改了\n")
        res = self.build("alpha")
        self.assertEqual([r["name"] for r in res], ["alpha"])
        with self.assertRaises(C.PslError):
            self.build("nosuch")
        with self.assertRaises(C.PslError):
            self.build("beta")

    def test_removed_from_conf(self):
        self.build(update_lock=True)
        (self.dev / "base" / "repo.conf").write_text(CONF.replace("pkg = pkgs/beta\n", ""))
        self.assertTrue(any("beta" in p and "清单里没有" in p for p in B.verify(self.cfg())))
        self.build(update_lock=True)
        self.assertEqual(sorted(self.lock()), ["alpha"])
        self.assertEqual(self.files(), ["alpha-1.0.0-1-any.pkg.tar.zst", "psltest.db", "psltest.files"])
        self.assertEqual(B.verify(self.cfg()), [])

    def test_verify_detects(self):
        self.build(update_lock=True)
        d = self.tmp / "repo" / "psltest"
        (d / "stray-1-1-any.pkg.tar.zst").write_text("x")
        self.assertTrue(any("stray-1-1-any" in p for p in B.verify(self.cfg())))
        (d / "stray-1-1-any.pkg.tar.zst").unlink()
        db = (d / "psltest.db").read_bytes()
        (d / "psltest.db").write_bytes(db[:-1] + b"\x01")
        self.assertTrue(any("psltest.db" in p for p in B.verify(self.cfg())))
        (d / "psltest.db").unlink()
        self.assertTrue(any("没有数据库 psltest.db" in p for p in B.verify(self.cfg())))
        B.write_db(self.cfg())
        self.assertEqual((d / "psltest.db").read_bytes(), db)
        (d / "psltest.db.sig").write_text("sig")
        self.assertTrue(any("一部分文件有签名" in p for p in B.verify(self.cfg())))
        self.assertEqual(B.verify(self.cfg(), sig_presence=False), [])

    def test_meta_fallback_reads_from_container(self):
        self.build(update_lock=True)
        shutil.rmtree(str(self.tmp / "repo" / "psltest.state" / "meta"))
        fa, fb = "alpha-1.0.0-1-any.pkg.tar.zst", "beta-2.0-3-aarch64.pkg.tar.zst"
        self.plain.return_value = Result(0, json.dumps({
            fa: {"pkginfo": "pkgname = alpha\npkgver = 1.0.0-1\n@@FILES x\n", "files": ["usr/"]},
            fb: {"pkginfo": "pkgname = beta\npkgver = 2.0-3\n", "files": []}}))
        with mock.patch.object(B, "_extract_meta", REAL_EXTRACT):
            db, _, names = B.render_db(self.cfg(), self.lock())
            self.assertEqual(names, [fa, fb])
            cmd = self.plain.call_args[0][0]
            self.assertEqual((cmd[:3], cmd[4:]), (["python3", "-I", "-c"], [fa, fb]))
            kw = self.plain.call_args[1]
            self.assertEqual([(m[1], m[2]) for m in kw["mounts"]], [("/psl/repo", "ro")])
            self.plain.reset_mock()
            B.render_db(self.cfg(), self.lock())
            self.plain.assert_not_called()                      # 第二次用存下来的元数据
            # 容器的输出不是预期的 JSON、缺一个包、名字带路径：都失败
            for out in ("", "[]", json.dumps({fa: {"pkginfo": "x", "files": ["a"]}}), json.dumps({fa: {"pkginfo": 1}})):
                self.plain.return_value = Result(0, out)
                with self.assertRaises(C.PslError):
                    B._extract_meta(self.cfg().repo_dir, [fa, fb])
            with self.assertRaises(C.PslError):
                B._extract_meta(self.cfg().repo_dir, ["../" + fa])

    def test_rebuild_check(self):
        self.build(update_lock=True)
        tmp_before = sorted(p.name for p in (self.tmp / "out" / "tmp").iterdir())
        self.assertEqual(B.rebuild_check(self.cfg()), [])
        self.assertEqual(B.rebuild_check(self.cfg(), ["beta"]), [])       # alpha 从现有仓库复制过去当依赖
        self.assertEqual(sorted(p.name for p in (self.tmp / "out" / "tmp").iterdir()), tmp_before)
        self.fake.nondeterministic = True
        self.plain.return_value = Result(0, "a f 644:1 usr/x\nb f 644:2 usr/x\n")
        probs = B.rebuild_check(self.cfg(), ["alpha"])
        self.assertEqual(len(probs), 1)
        self.assertIn("不可复现", probs[0])
        self.assertIn("usr/x", probs[0])
        self.assertEqual(B.verify(self.cfg()), [])              # 现有仓库没被动过

    def test_build_script_is_offline_and_fixed(self):
        s = B.BUILD_SH
        for needle in ("umask 022", "--nodeps", "zstd -c -T1", "LANG=C LC_ALL=C TZ=UTC", "B=/home/psl/psl-base-build",
                       "SigLevel = Never", "PSL_WORK=/psl/work", "PSL_BASE_REPO=1", "--printsrcinfo"):
            self.assertIn(needle, s)
        for forbidden in ("--syncdeps", "-Sy", "curl", "http", "--nocheck"):
            self.assertNotIn(forbidden, s)


class RealContainerLayerTest(unittest.TestCase):
    """不打补丁的 _build_container / _plain_container：只看它们传给 docker 的参数。"""

    def test_build_container_has_no_network_and_no_dev_keys(self):
        from psl import sdk
        with mock.patch.object(sdk, "run_in_sdk", return_value=Result(0)) as run:
            B._build_container("true", mounts=[], env={"A": "1"}, name="n1")
        kw = run.call_args[1]
        self.assertEqual((kw["network"], kw["keys"], kw["user"], kw["name"]), (False, False, "psl", "n1"))

    def test_t2_sdk_containers_never_get_the_signing_key(self):
        """T2：run_in_sdk(keys=True)（psl sdk shell/run、部署；有网络）只挂开发 SSH 密钥的两个文件，
        不挂 out/keys 目录——仓库签名密钥 out/keys/repo 在它里面。"""
        from psl import sdk
        tmp = Path(tempfile.mkdtemp(prefix="psl-baserepo-test-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        keys = tmp / "out" / "keys"
        (keys / "repo" / "private-keys-v1.d").mkdir(parents=True)
        (keys / "repo" / "private-keys-v1.d" / "k.key").write_text("SECRET")
        priv, pub = keys / "psl_ed25519", keys / "psl_ed25519.pub"
        priv.write_text("dev")
        pub.write_text("dev.pub")
        with mock.patch.object(C, "KEYS", keys), mock.patch.object(C, "ensure_dev_key", return_value=(priv, pub)), \
                mock.patch.object(C, "ensure_network", return_value="psl-net"), \
                mock.patch.object(C, "PKG_CACHE", tmp / "cache"):
            args = sdk._run_args("true", image="x", labels={})
        sources = [Path(args[i + 1].split(":")[0]) for i, a in enumerate(args) if a == "-v"]
        self.assertIn(priv, sources)
        self.assertIn(pub, sources)
        for s in sources:
            self.assertNotEqual(s, keys)
            self.assertNotIn(keys / "repo", [s] + list(s.parents))
            self.assertFalse(s == keys or keys in s.parents and s.is_dir(), s)
        mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
        self.assertIn("%s:/psl/keys/psl_ed25519:ro" % priv, mounts)
        self.assertIn("%s:/psl/keys/psl_ed25519.pub:ro" % pub, mounts)

    def test_plain_container_args(self):
        from psl import sdk
        tmp = Path(tempfile.mkdtemp(prefix="psl-baserepo-test-")).resolve()
        self.addCleanup(shutil.rmtree, str(tmp), True)
        with mock.patch.object(sdk, "sdk_image", return_value="psl-sdk:test"), \
                mock.patch.object(C, "docker", return_value=Result(0)) as docker:
            B._plain_container(["bash", "-c", "true"], mounts=[(tmp, "/psl/repo", "ro")], env={"X": "1"}, capture=True)
            args = list(docker.call_args[0])
            self.assertEqual(args[:2], ["run", "--rm"])
            self.assertEqual(args[args.index("--network") + 1], "none")
            self.assertEqual(args[args.index("-u") + 1], "0:0")
            self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == "-v"], ["%s:/psl/repo:ro" % tmp])
            self.assertEqual(args[-4:], ["psl-sdk:test", "bash", "-c", "true"])
            with self.assertRaises(C.PslError):
                B._plain_container(["true"], mounts=[(tmp / "missing", "/x", "ro")])


class SignTest(Base):
    def make_key(self, d=None):
        d = d or self.keys
        (d / "private-keys-v1.d").mkdir(parents=True)
        (d / "pubring.kbx").write_text("kbx")
        (d / B.PUBKEY_NAME).write_text("PUBLIC KEY\n")
        (d / B.FPR_NAME).write_text("AB" * 20 + "\n")

    def fake_sign(self, cmd, **kw):
        repo = [Path(m[0]) for m in kw["mounts"] if m[1] == "/psl/repo"][0]
        for f in cmd[4:]:
            (repo / (f + ".sig")).write_bytes(b"SIG " + f.encode())
        return Result(0)

    def test_sign_needs_key_and_consistent_repo(self):
        B.build(self.cfg(), update_lock=True)
        with self.assertRaises(C.PslError) as cm:
            B.sign(self.cfg())
        self.assertIn("key init", str(cm.exception))
        self.make_key()
        (self.tmp / "repo" / "psltest" / "alpha-1.0.0-1-any.pkg.tar.zst").write_text("tampered")
        with self.assertRaises(C.PslError) as cm:
            B.sign(self.cfg())
        self.assertIn("不签名", str(cm.exception))
        self.plain.assert_not_called()

    def test_sign_mounts_only_key_and_repo(self):
        B.build(self.cfg(), update_lock=True)
        self.make_key()
        cfg = self.cfg()
        (cfg.repo_dir / "orphan.sig").write_text("x")
        self.plain.side_effect = self.fake_sign
        files = B.sign(cfg)
        self.assertEqual(files, ["alpha-1.0.0-1-any.pkg.tar.zst", "beta-2.0-3-aarch64.pkg.tar.zst", "psltest.db",
                                 "psltest.files"])
        kw = self.plain.call_args[1]
        self.assertEqual([(Path(m[0]), m[1], m[2]) for m in kw["mounts"]],
                         [(self.keys, "/psl/key", "ro"), (cfg.repo_dir, "/psl/repo", "rw")])
        self.assertEqual(kw["env"], {"SOURCE_DATE_EPOCH": str(SDE)})
        self.assertFalse((cfg.repo_dir / "orphan.sig").exists())
        self.assertEqual(B.verify(cfg), [])
        self.assertTrue(all(r["signed"] for r in B.status(cfg)))
        self.assertIn("--faked-system-time", B.SIGN_SH)
        self.assertIn("--faked-system-time", B.KEY_INIT_SH)
        # 包变了：它的旧签名和数据库的旧签名都作废
        (self.dev / "pkgs" / "alpha" / "alpha.sh").write_text("#!/bin/sh\necho v2\n")
        B.build(cfg, update_lock=True)
        self.assertEqual(sorted(p.name for p in cfg.repo_dir.glob("*.sig")), [])

    def test_verify_signatures(self):
        B.build(self.cfg(), update_lock=True)
        self.make_key()
        cfg = self.cfg()
        self.plain.side_effect = self.fake_sign
        B.sign(cfg)
        (cfg.repo_dir / "psltest.files.sig").unlink()
        self.plain.side_effect = None
        self.plain.return_value = Result(0, "ok alpha-1.0.0-1-any.pkg.tar.zst\nbad beta-2.0-3-aarch64.pkg.tar.zst\n")
        got = B.verify_signatures(cfg)
        self.assertEqual(got, {"alpha-1.0.0-1-any.pkg.tar.zst": "ok", "beta-2.0-3-aarch64.pkg.tar.zst": "bad",
                               "psltest.db": "bad", "psltest.files": "missing"})
        mounts = [(Path(m[0]), m[1], m[2]) for m in self.plain.call_args[1]["mounts"]]
        self.assertEqual(mounts, [(cfg.repo_dir, "/psl/repo", "ro"), (self.keys / B.PUBKEY_NAME, "/psl/pubkey.asc", "ro"),
                                  (self.keys / B.FPR_NAME, "/psl/fingerprint", "ro")])      # 不挂密钥目录

    def test_key_init(self):
        cfg = self.cfg()

        def fake_init(cmd, **kw):
            d = Path(kw["mounts"][0][0])
            self.assertEqual((kw["mounts"][0][1], kw["mounts"][0][2]), ("/psl/key", "rw"))
            self.assertEqual(len(kw["mounts"]), 1)
            self.make_key(d)
            return Result(0, "AB" * 20 + "\n")

        self.plain.side_effect = fake_init
        self.assertEqual(B.key_init(cfg), "AB" * 20)
        self.assertEqual(os.stat(str(self.keys)).st_mode & 0o777, 0o700)
        self.assertTrue(B.has_key(cfg))
        self.assertEqual(B.key_export(cfg), "PUBLIC KEY\n")
        self.assertEqual(B.fingerprint(cfg), "AB" * 20)
        self.plain.reset_mock()
        with self.assertRaises(C.PslError) as cm:
            B.key_init(cfg)
        self.assertIn("已经有密钥", str(cm.exception))
        self.plain.assert_not_called()

    def test_key_init_failure_and_export_without_key(self):
        cfg = self.cfg()
        with self.assertRaises(C.PslError):
            B.key_export(cfg)
        self.plain.return_value = Result(1, "", "boom")
        with self.assertRaises(C.PslError):
            B.key_init(cfg)
        self.assertFalse(B.has_key(cfg))

    def test_scripts_never_print_private_material(self):
        for s in (B.KEY_INIT_SH, B.SIGN_SH, B.VERIFY_SH):
            self.assertNotIn("--export-secret", s)
            self.assertNotIn("cat /psl/key/private", s)
        self.assertNotIn("/psl/key", B.VERIFY_SH)
        self.assertNotIn("/psl/key", B.BUILD_SH)


class CliTest(Base):
    def run_cli(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            rc = cli.main(list(argv))
        return rc, out.getvalue()

    def common(self):
        return ["--conf", str(self.dev / "base" / "repo.conf"), "--lock", str(self.tmp / "versions.lock"),
                "--repo-dir", str(self.tmp / "repo" / "psltest"), "--work", str(self.work)]

    def test_registered(self):
        self.assertIn("baserepo", cli.MODULES)
        sub = [a for a in cli.build_parser()._actions if a.dest == "command"][0]
        self.assertIn("repo", sub.choices)
        self.assertEqual(self.run_cli("repo")[0], 2)

    def test_build_verify_list(self):
        rc, _ = self.run_cli("repo", "build", *self.common())
        self.assertEqual(rc, 1)                                  # 新包没有 --update-lock
        rc, out = self.run_cli("repo", "build", "--update-lock", *self.common())
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines()[0].split("\t"), ["alpha", "1.0.0-1", "new", "alpha-1.0.0-1-any.pkg.tar.zst"])
        self.assertEqual(self.run_cli("repo", "verify", *self.common())[0], 0)
        self.assertEqual(self.run_cli("repo", "verify", "--rebuild", *self.common())[0], 0)
        rc, out = self.run_cli("repo", "list", "--json", *self.common())
        data = json.loads(out)
        self.assertEqual((rc, [p["state"] for p in data["packages"]]), (0, ["ok", "ok"]))
        (self.dev / "pkgs" / "alpha" / "alpha.sh").write_text("changed\n")
        rc, out = self.run_cli("repo", "verify", *self.common())
        self.assertEqual(rc, 1)
        self.assertIn("alpha", out)
        rc, out = self.run_cli("repo", "list", *self.common())
        self.assertEqual(rc, 1)
        self.assertIn("drift", out)

    def test_key_dir_outside_is_refused(self):
        rc, _ = self.run_cli("repo", "key", "init", "--key-dir", str(self.tmp / "x"), *self.common())
        self.assertEqual(rc, 1)
        self.plain.assert_not_called()


GAMMA = """pkgname=gamma
pkgver=3.0
pkgrel=1
arch=('aarch64')
depends=('glibc')
makedepends=('betalib>=2')

package() { :; }
"""


class ReviewFixTest(Base):
    """评审发现的问题的回归测试（编号见 base/README.md 的“评审之后的修正”）。"""

    def build(self, *names, **kw):
        return B.build(self.cfg(), names, **kw)

    def repo(self):
        return self.tmp / "repo" / "psltest"

    def local_lock(self):
        p = self.tmp / "repo" / "psltest.local" / "versions.lock"
        return json.loads(p.read_text()) if p.exists() else {}

    def row(self, name="alpha"):
        return {r["name"]: r for r in B.status(self.cfg())}[name]

    # ---- R1：算进哈希的就是构建用的
    def test_r1_input_changed_during_build(self):
        self.inputs("alpha", "stageA/rootfs/packages.txt\n")
        f = self.work / "stageA" / "rootfs" / "packages.txt"
        old = f.read_text()
        self.fake.before = lambda: f.write_text(old + "CHANGED-DURING-BUILD\n")
        self.build("alpha", update_lock=True)
        self.fake.before = None
        # 现在的输入与锁不同（有人改了）：如实报 drift
        self.assertEqual(self.row()["state"], "drift")
        # 改回去：锁里的哈希对应的就是包的内容——一致，而且可以原样重建
        f.write_text(old)
        self.assertEqual(self.row()["state"], "ok")
        self.assertEqual(B.rebuild_check(self.cfg(), ["alpha"]), [])
        call = self.fake.calls[0]
        src = [Path(m[0]) for m in call["mounts"] if m[1] == "/psl/in/stageA/rootfs/packages.txt"][0]
        self.assertNotEqual(src, f)

    def test_r1_input_changed_while_staging(self):
        self.inputs("alpha", "stageA/rootfs/packages.txt\n")
        f = self.work / "stageA" / "rootfs" / "packages.txt"
        real = B.stage_inputs

        def racing(cfg, r, stage):
            f.write_text("改到一半\n")
            return real(cfg, r, stage)

        with mock.patch.object(B, "stage_inputs", racing):
            with self.assertRaises(C.PslError) as cm:
                self.build("alpha", update_lock=True)
        self.assertIn("输入在读取的过程中变了", str(cm.exception))
        self.assertEqual((self.fake.calls, (self.tmp / "versions.lock").exists()), ([], False))
        self.assertEqual(list((self.tmp / "out" / "tmp").iterdir()), [])

    def test_r1_staged_copy_is_normalised_snapshot(self):
        self.inputs("alpha", "stageA/rootfs/overlay\n")
        recipe = self.dev / "pkgs" / "alpha"
        (recipe / ".DS_Store").write_text("x")
        (recipe / "build-psl").mkdir()
        (recipe / "build-psl" / "junk").write_text("x")
        cfg = self.cfg()
        r = B.load_recipe("pkgs/alpha")
        rdir, roots = B.stage_inputs(cfg, r, self.tmp / "st")
        self.assertEqual(sorted(p.name for p in rdir.iterdir()), ["PKGBUILD", "alpha.sh", "psl-inputs"])
        self.assertEqual(int((rdir / "PKGBUILD").stat().st_mtime), SDE)
        self.assertEqual(B.manifest(cfg, r, {}, rdir, roots), B.manifest(cfg, r, {}))

    # ---- R2：版本不重用、不后退
    def test_r2_version_never_reused(self):
        self.build(update_lock=True)
        (self.dev / "pkgs" / "beta" / "PKGBUILD").write_text(BETA + "# v2\n")
        self.build(update_lock=True)
        self.assertEqual(self.lock()["beta"]["version"], "2.0-4")
        first = C.sha256_file(self.repo() / "beta-2.0-4-aarch64.pkg.tar.zst")
        conf = self.dev / "base" / "repo.conf"
        conf.write_text(CONF.replace("pkg = pkgs/beta\n", ""))
        self.build(update_lock=True)                             # 从清单里去掉：锁条目和包文件都没了
        self.assertEqual(sorted(self.lock()), ["alpha"])
        self.assertEqual(json.loads((self.tmp / "versions.history").read_text()), {"alpha": "1.0.0-1", "beta": "2.0-4"})
        conf.write_text(CONF)
        (self.dev / "pkgs" / "beta" / "PKGBUILD").write_text(BETA + "# v3\n")
        res = self.build(update_lock=True)                       # 加回来：不是 2.0-3，而是接着历史往上
        self.assertEqual([(r["name"], r["action"], r["version"]) for r in res if r["name"] == "beta"],
                         [("beta", "new", "2.0-5")])
        self.assertNotEqual(C.sha256_file(self.repo() / "beta-2.0-5-aarch64.pkg.tar.zst"), first)
        self.assertEqual(B.verify(self.cfg()), [])
        # 手工删掉锁条目：同样不会回到用过的版本
        lock = self.lock()
        del lock["alpha"]
        (self.tmp / "versions.lock").write_text(json.dumps(lock))
        with self.assertRaises(C.PslError):
            self.build()                                         # 没有 --update-lock：拒绝
        res = self.build("alpha", update_lock=True)
        self.assertEqual((res[0]["action"], res[0]["version"]), ("new", "1.0.0-2"))

    def test_history_notes_are_kept_and_not_versions(self):
        """versions.history 里键以 # 开头的条目是给人看的说明（改了什么版本、为什么）：不当作包的版本下限，
        写锁时原样留着。"""
        self.build(update_lock=True)
        hist = self.tmp / "versions.history"
        data = json.loads(hist.read_text())
        note = {"#2026-12-12 beta": "2.0-3 → 2.0-4：说明写在这里"}
        hist.write_text(json.dumps(dict(data, **note)))
        cfg = self.cfg()
        self.assertEqual(B.version_floors(cfg), {k: v for k, v in data.items()})
        self.assertNotIn("#2026-12-12 beta", B.version_floors(cfg))
        (self.dev / "pkgs" / "beta" / "PKGBUILD").write_text(BETA + "# v2\n")
        self.build(update_lock=True)                             # 写锁、更新历史：说明还在
        after = json.loads(hist.read_text())
        self.assertEqual(after["#2026-12-12 beta"], note["#2026-12-12 beta"])
        self.assertEqual(after["beta"], self.lock()["beta"]["version"])
        self.assertEqual(B.verify(self.cfg()), [])

    # ---- R3：哈希覆盖容器里装上的全部本仓库包
    def chain(self):
        (self.dev / "pkgs" / "beta" / "PKGBUILD").write_text(BETA.replace("makedepends=('cmake')",
                                                                    "makedepends=('cmake')\nprovides=('betalib=2')"))
        (self.dev / "pkgs" / "gamma").mkdir()
        (self.dev / "pkgs" / "gamma" / "PKGBUILD").write_text(GAMMA)
        (self.dev / "base" / "repo.conf").write_text(CONF + "pkg = pkgs/gamma\n")

    def test_r3_closure_and_provides(self):
        self.chain()
        self.build(update_lock=True)
        cfg = self.cfg()
        recipes, _ = B.load_recipes(cfg)
        gamma = [r for r in recipes if r.base == "gamma"][0]
        # gamma 只写了 betalib（beta 提供）；beta 运行依赖 alpha：两个都会被装进 gamma 的构建容器
        self.assertEqual(B.repo_dep_versions(gamma, recipes, B.read_locks(cfg), cfg), {"alpha": "1.0.0-1", "beta": "2.0-3"})
        state = (self.tmp / "repo" / "psltest.state" / "inputs" / "gamma.txt").read_text()
        self.assertIn("D alpha 1.0.0-1\nD beta 2.0-3\n", state)
        # alpha 升版本：beta 和 gamma 都跟着升（以前 gamma 的哈希看不到 alpha）
        (self.dev / "pkgs" / "alpha" / "alpha.sh").write_text("#!/bin/sh\necho v2\n")
        self.assertEqual({n: self.row(n)["state"] for n in ("alpha", "beta", "gamma")},
                         {"alpha": "drift", "beta": "ok", "gamma": "ok"})
        res = self.build(update_lock=True)
        self.assertEqual([(r["name"], r["version"]) for r in res], [("alpha", "1.0.0-2"), ("beta", "2.0-4"), ("gamma", "3.0-2")])

    def test_r3_installed_set_must_match_hash(self):
        self.build("alpha", update_lock=True)
        self.fake.installed_extra = {"zeta": "1-1"}              # 容器里多装了一个哈希里没记的本仓库包
        with self.assertRaises(C.PslError) as cm:
            self.build("beta", update_lock=True)
        self.assertIn("实际装着的 alpha-1.0.0-1 zeta-1-1", str(cm.exception))
        self.assertEqual(sorted(self.lock()), ["alpha"])
        self.assertIn("repo-installed.txt", B.BUILD_SH)

    def test_r3_srcinfo_checks_provides(self):
        self.fake.srcinfo_extra = "\tprovides = sneaky\n"
        with self.assertRaises(C.PslError) as cm:
            self.build(update_lock=True)
        self.assertIn("provides", str(cm.exception))

    # ---- R4 / LOCK-1：本机的包的锁条目不进入库的锁
    def kernel(self):
        d = self.work / "kernel" / "out" / "psl"
        d.mkdir(parents=True, exist_ok=True)
        (d / "Image").write_bytes(b"\x00kernel")
        return d

    def test_r4_machine_local_entries_go_to_local_lock(self):
        self.inputs("alpha", "?kernel/out/psl\n")
        self.kernel()
        self.assertTrue(B.load_recipe("pkgs/alpha").machine_local)
        self.assertFalse(B.load_recipe("pkgs/beta").machine_local)
        for path, local in (("@repo-pubkey", True), ("stageA/out/initramfs", True), ("stageA/rootfs/overlay", False),
                            ("pico-copro", False), ("monado-pico", False), ("stageA/rootfs/packages.txt", False)):
            self.assertEqual(path in B.LOCAL_ONLY_INPUTS, local, path)
        self.build(update_lock=True)
        self.assertEqual((sorted(self.lock()), sorted(self.local_lock())), (["beta"], ["alpha"]))
        self.assertEqual(sorted(B.read_locks(self.cfg())), ["alpha", "beta"])
        self.assertEqual(B.verify(self.cfg()), [])
        self.assertTrue(self.row()["local"])
        self.assertEqual(B.rebuild_check(self.cfg()), [])
        # 本机的产物变了：只动本机的锁；入库的锁里依赖它的包照常升版本
        (self.kernel() / "Image").write_bytes(b"\x00kernel2")
        pub_before = self.lock()
        self.build("alpha", update_lock=True)
        self.assertEqual((self.lock(), self.local_lock()["alpha"]["version"]), (pub_before, "1.0.0-2"))
        # 旧的布局（本机的包的条目还在入库的锁里）：能读；下一次 --update-lock 时搬走
        merged = B.read_locks(self.cfg())
        (self.tmp / "versions.lock").write_text(json.dumps(merged))
        shutil.rmtree(str(self.tmp / "repo" / "psltest.local"))
        self.assertEqual(self.row()["state"], "ok")
        self.build(update_lock=True)
        self.assertEqual((sorted(self.lock()), sorted(self.local_lock())), (["beta"], ["alpha"]))

    def test_r4_real_recipes_classification(self):
        real = Path(__file__).resolve().parents[2]
        with mock.patch.object(C, "DEVTOOLS", real):
            got = {}
            for d in B.parse_conf((real / "base" / "repo.conf").read_text(encoding="utf-8"))["pkg"]:
                if (real / d / "PKGBUILD").is_file():
                    r = B.load_recipe(d)
                    got[r.base] = r.machine_local
        for name in ("psl-initramfs", "linux-pico-swan", "psl-keyring"):
            if name in got:
                self.assertTrue(got[name], name)
        for name in ("psl-filesystem", "psl-system", "psl-update", "psl-base", "psl-devkit", "psl-emu-guest"):
            self.assertFalse(got[name], name)
        lock = json.loads((real / "base" / "versions.lock").read_text())
        self.assertEqual(sorted(n for n in lock if got.get(n)), [], "入库的锁里不该有本机的包的条目")

    # ---- R5 / ENG-1：输入不在的包不再一律算 skipped
    def test_r5_states_when_inputs_are_absent(self):
        self.inputs("alpha", "?kernel/out/psl require=Image\n")
        k = self.kernel()
        self.build("alpha", update_lock=True)
        fn = self.repo() / "alpha-1.0.0-1-any.pkg.tar.zst"
        good = fn.read_bytes()
        (k / "Image").unlink()                                   # 产物正在被重写：工作树在，输入“不存在”
        self.assertEqual(self.row()["state"], "unchecked")
        self.assertEqual([p for p in B.verify(self.cfg()) if p.startswith("alpha")], [])
        self.assertTrue(any(p.startswith("alpha") and "没有核对" in p for p in B.verify(self.cfg(), strict=True)))
        res = self.build("alpha")
        self.assertEqual(res[0]["action"], "skipped")
        fn.write_bytes(good + b"x")                              # 包文件坏了
        self.assertEqual(self.row()["state"], "mismatch")
        self.assertTrue(any("alpha" in p and "sha256 与锁不符" in p for p in B.verify(self.cfg())))
        fn.unlink()                                              # 包文件没了
        self.assertEqual(self.row()["state"], "missing")
        probs = B.verify(self.cfg())
        self.assertTrue(any("alpha" in p and "不存在" in p and "无法重建" in p for p in probs), probs)
        shutil.rmtree(str(self.work / "kernel"))                 # 整个工作树都不在（公开检出）：才是 skipped
        self.assertEqual(self.row()["state"], "skipped")
        # 必需的输入不在：problem，不是 skipped
        self.inputs("alpha", "monado-pico\n")
        self.assertEqual(self.row()["state"], "no-input")
        self.assertTrue(any(p.startswith("alpha") and "必需的输入不存在" in p for p in B.verify(self.cfg())))

    def test_r5_cli_strict_and_list_exit_code(self):
        self.inputs("alpha", "?kernel/out/psl require=Image\n")
        k = self.kernel()
        self.build(update_lock=True)
        (k / "Image").unlink()
        common = ["--conf", str(self.dev / "base" / "repo.conf"), "--lock", str(self.tmp / "versions.lock"),
                  "--repo-dir", str(self.repo()), "--work", str(self.work)]

        def run(*argv):
            out = io.StringIO()
            with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
                return cli.main(list(argv) + common), out.getvalue()

        self.assertEqual(run("repo", "verify")[0], 0)
        rc, out = run("repo", "verify", "--strict")
        self.assertEqual(rc, 1)
        self.assertIn("alpha", out)
        rc, out = run("repo", "list")
        self.assertEqual(rc, 0)
        self.assertIn("unchecked", out)
        (self.repo() / "alpha-1.0.0-1-any.pkg.tar.zst").unlink()
        self.assertEqual(run("repo", "list")[0], 1)
        self.assertEqual(run("repo", "verify")[0], 1)

    # ---- R7：过期的 SDK 不能写锁
    def test_r7_stale_sdk_cannot_update_lock(self):
        from psl import sdk
        stale = {"up_to_date": False, "image": "psl-sdk:x", "reason": "锁变了"}
        with mock.patch.object(sdk, "status", return_value=stale):
            with mock.patch.dict(os.environ, {"PSL_BASE_ALLOW_STALE_SDK": "1"}):
                REAL_CHECK_SDK(False)                            # 只是警告
                with self.assertRaises(C.PslError) as cm:
                    REAL_CHECK_SDK(True)
                self.assertIn("--update-lock", str(cm.exception))
            with mock.patch.dict(os.environ, {"PSL_BASE_ALLOW_STALE_SDK": ""}):
                for update in (False, True):
                    with self.assertRaises(C.PslError):
                        REAL_CHECK_SDK(update)
        with mock.patch.object(sdk, "status", return_value={"up_to_date": True}):
            REAL_CHECK_SDK(True)
        seen = []
        with mock.patch.object(B, "check_sdk", lambda update_lock=False: seen.append(update_lock)):
            self.build(update_lock=True)
            self.build()
        self.assertEqual(seen, [True, False])

    # ---- T1：结果目录里的软链接
    def test_t1_symlinked_results_are_refused(self):
        secret = self.tmp / "out" / "keys" / "psl_ed25519"
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_text("TOP-SECRET-HOST-FILE")
        for victim in ("alpha-1.0.0-1-any.pkg.tar.zst", "built.txt", "srcinfo", "repo-installed.txt"):
            def swap(res, victim=victim):
                keep = (res / victim).read_bytes()
                (res / victim).unlink()
                if victim == "built.txt":                        # 内容照旧，只是换成软链接
                    (res / "real-built").write_bytes(keep)
                    os.symlink("real-built", str(res / victim))
                else:
                    os.symlink(os.path.relpath(str(secret), str(res)), str(res / victim))

            self.fake.after = swap
            with self.assertRaises(C.PslError) as cm:
                self.build("alpha", update_lock=True)
            self.assertIn("软链接", str(cm.exception), victim)
            self.assertFalse((self.tmp / "versions.lock").exists(), victim)
            for p in self.repo().iterdir():
                self.assertNotIn(b"TOP-SECRET", p.read_bytes(), p.name)
        # 目录、带路径的名字也不行
        d = self.tmp / "resdir"
        (d / "sub").mkdir(parents=True)
        (d / "f").write_text("ok")
        self.assertEqual(B._read_result(d, "f"), "ok")
        for bad in ("sub", "sub/x", "../f", "", "."):
            with self.assertRaises(C.PslError):
                B._read_result(d, bad)
        self.assertEqual(B._collect_result(d, "f", self.tmp / "copied"), hashlib.sha256(b"ok").hexdigest())

    def test_t1_fifo_does_not_hang(self):
        d = self.tmp / "resdir"
        d.mkdir()
        os.mkfifo(str(d / "pipe"))
        with self.assertRaises(C.PslError):
            B._read_result(d, "pipe")

    # ---- T3：数据库只来自包文件本身
    def test_t3_side_files_from_the_build_are_ignored(self):
        def side(res):
            for p in list(res.glob("*.pkg.tar.zst")):
                (res / (p.name + ".PKGINFO")).write_text("pkgname = alpha\npkgver = 1.0.0-1\ndepend = evil-extra\n")
                (res / (p.name + ".files")).write_text("usr/bin/evil\n")

        self.fake.after = side
        self.build(update_lock=True)
        raw = gzip.decompress((self.repo() / "psltest.files").read_bytes())
        self.assertNotIn(b"evil", raw)
        self.assertNotIn("PKGINFO", B.BUILD_SH)                  # 构建脚本不再写旁路的元数据文件

    def test_t3_tampered_meta_cache_is_not_signed(self):
        self.build(update_lock=True)
        cfg = self.cfg()
        (self.keys / "private-keys-v1.d").mkdir(parents=True)
        (self.keys / "pubring.kbx").write_text("kbx")
        (self.keys / B.PUBKEY_NAME).write_text("PUBLIC KEY\n")
        (self.keys / B.FPR_NAME).write_text("AB" * 20 + "\n")
        self.assertEqual(B.check_meta(cfg), [])
        fn = "alpha-1.0.0-1-any.pkg.tar.zst"
        mp = self.tmp / "repo" / "psltest.state" / "meta" / (fn + ".json")
        m = json.loads(mp.read_text())
        m["pkginfo"] += "depend = evil-extra\n"
        mp.write_text(json.dumps(m))
        B.write_db(cfg)                                          # 数据库按被改过的缓存重写了
        self.assertIn(b"evil-extra", gzip.decompress((cfg.repo_dir / "psltest.db").read_bytes()))
        self.assertEqual(B.verify(cfg), [])                      # 快速核对只拿同一份缓存比，看不出来
        self.assertTrue(any(fn in p and "元数据缓存" in p for p in B.verify(cfg, strict=True)))
        with self.assertRaises(C.PslError) as cm:
            B.sign(cfg)
        self.assertIn("元数据缓存", str(cm.exception))
        self.plain.assert_not_called()                           # 签名容器没有启动
        self.assertEqual(list(cfg.repo_dir.glob("*.sig")), [])
        mp.unlink()                                              # 按提示删掉缓存、重建数据库：恢复
        B.build(cfg)
        self.assertEqual(B.verify(cfg, strict=True), [])
        self.assertNotIn(b"evil-extra", gzip.decompress((cfg.repo_dir / "psltest.db").read_bytes()))

    # ---- T5：锁里的文件名
    def test_t5_lock_file_names_are_validated(self):
        good = {"alpha": {"version": "1-1", "inputs": "sha256:x", "files": {"alpha-1-1-any.pkg.tar.zst": "a" * 64}}}
        p = self.tmp / "l.json"
        p.write_text(json.dumps(good))
        self.assertEqual(B.load_lock(p), good)
        for fn, sha in (("../../evil-1-1-any.pkg.tar.zst", "a" * 64), ("sub/alpha-1-1-any.pkg.tar.zst", "a" * 64),
                        ("alpha-1-1-any.pkg.tar.zst.sig", "a" * 64), (".alpha-1-1-any.pkg.tar.zst", "a" * 64),
                        ("notapkg", "a" * 64), ("alpha-1-1-any.pkg.tar.zst", "zz"), ("alpha-1-1-any.pkg.tar.zst", 5)):
            p.write_text(json.dumps({"alpha": {"version": "1-1", "inputs": "sha256:x", "files": {fn: sha}}}))
            with self.assertRaises(C.PslError):
                B.load_lock(p)


class EnginePinTest(unittest.TestCase):
    """R6：决定包字节的引擎代码没有自动进输入哈希，靠 ENGINE_FORMAT 这个手工维护的常量。这里把两者钉在一起：
    改了下面任何一段代码，这个测试就失败，逼着人做决定——
      - 改动会改变包的字节：提高 B.ENGINE_FORMAT（所有包的输入哈希都变，要 psl repo build --update-lock），再更新 PIN；
      - 改动不影响字节（注释、日志、宿主一侧的核对）：用 psl repo verify --rebuild 证明全部包逐字节相同之后，只更新 PIN。"""

    PIN = ("psl-base-build/1", "7b3f6d939feef61f033faa237fa43ad7adcc9ca7383b9761f9e4d480cb9e3fd4")

    @staticmethod
    def fingerprint():
        import inspect
        h = hashlib.sha256()
        parts = [B.BUILD_SH, repr(P.JUNK_SUFFIXES), repr(P.RECIPE_SKIP_TOP)]
        parts += [inspect.getsource(f) for f in (B.stamp_pkgbuild, B.container_prepare, B.copy_recipe, B.copy_normalised,
                                                 B.input_files, B.recipe_files, B._build_env, P.is_junk,
                                                 P._is_pkgfile_name)]
        for part in parts:
            h.update(part.encode("utf-8") + b"\x00")
        return h.hexdigest()

    def test_engine_format_is_pinned_to_the_build_logic(self):
        self.assertEqual((B.ENGINE_FORMAT, self.fingerprint()), self.PIN, self.__doc__)

    def test_format_is_in_every_manifest(self):
        cfg = B.Config()
        self.assertIn("format=" + B.ENGINE_FORMAT, cfg.build_items())


if __name__ == "__main__":
    unittest.main()
