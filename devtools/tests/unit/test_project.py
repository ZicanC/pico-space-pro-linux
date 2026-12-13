"""psl/project.py（psl new / psl build 的清单与构建逻辑），不需要 Docker：

- validate_manifest：好/坏清单，含 run 和 deploy_dir（deploy 会对 deploy_dir 执行 rm -rf，所以规则很严）；
- check_name：保留的 CMake 目标名、结尾换行；find_root / load_project；
- pacman vercmp 的测试向量（pacman test/util/vercmptest.sh，正反两个方向）；
- PKG_FILE_RE / newest_local_packages / resolve_sdk_deps（假仓库），devtools 配方的“先 psl pkg build”提示；
- _container_script：真的用 bash 执行（cmake/meson/make/pacman/sudo 换成记录参数的桩），工作目录带空格，
  检查引用、stdout 为空、安装先进 build-psl/install.new、失败时不碰 build-psl/install；
- build none 的整条宿主路径：run 缺失/是目录时保留上一次的安装目录；
- new_project：临时目录 + 改名，失败时不留半成品；真实模板生成后没有残留占位符。
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import psl  # noqa: E402
from psl import common as C  # noqa: E402
from psl import project as P  # noqa: E402


def _code(ctx):
    return ctx.exception.code


class _Quiet(unittest.TestCase):
    """C.info/C.warn 不往测试输出里打；需要时检查 self.warn 的调用。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve()
        self._p_info = mock.patch.object(C, "info")
        self.warn = mock.patch.object(C, "warn").start()
        self._p_info.start()
        P._warned.clear()

    def tearDown(self):
        mock.patch.stopall()
        self.tmp.cleanup()


# ================================================================ 清单
class ManifestTest(_Quiet):
    def v(self, **kw):
        data = {"name": "demo"}
        data.update(kw)
        return P.validate_manifest(data, "psl.json")

    def bad(self, **kw):
        with self.assertRaises(C.PslError) as cm:
            self.v(**kw)
        self.assertEqual(_code(cm), 2, kw)
        return str(cm.exception)

    def test_defaults(self):
        m = self.v()
        self.assertEqual(m["version"], "0.0.0")
        self.assertEqual(m["build"], "cmake")
        self.assertEqual(m["run"], "bin/demo")
        self.assertEqual((m["args"], m["sdk_deps"], m["target_deps"], m["env"]), ([], [], [], {}))
        self.assertEqual(m["deploy_dir"], "~/apps/demo")
        self.assertIsNone(m["service"])
        # 空字符串也按默认值处理（和以前一样）
        m = self.v(run="", deploy_dir="")
        self.assertEqual((m["run"], m["deploy_dir"]), ("bin/demo", "~/apps/demo"))

    def test_full_manifest_is_kept_and_normalised(self):
        m = self.v(version="1.2.3", build="meson", run="./libexec/demo/tool", args=["--frames", "5", "a b"],
                   sdk_deps=["pico-copro", "libfoo++"], target_deps=["psl-devkit"], deploy_dir="/opt/demo/",
                   env={"XR_RUNTIME_JSON": "/x y.json", "_A1": ""}, service="demo@1.service",
                   package="demo-bin", description="d", **{"x-note": 1})
        self.assertEqual(m["run"], "libexec/demo/tool")
        self.assertEqual(m["deploy_dir"], "/opt/demo")
        self.assertEqual(m["args"], ["--frames", "5", "a b"])
        self.assertEqual(m["package"], "demo-bin")
        self.warn.assert_not_called()                  # x- 前缀和已知键不警告
        self.v(colour="red")
        self.assertIn("colour", self.warn.call_args[0][0])

    def test_bad_names(self):
        for name in ["", "Demo", "9lives", "a--b", "a-", "-a", "a_b", "a b", "demo\n", "de\nmo", "x" * 65, 7, None]:
            with self.assertRaises(C.PslError, msg=repr(name)) as cm:
                P.validate_manifest({"name": name})
            self.assertEqual(_code(cm), 2)
        self.assertEqual(P.validate_manifest({"name": "x" * 64})["name"], "x" * 64)
        # 名字本身就要拒绝换行：不能靠默认 deploy_dir（~/apps/<名字>）里的控制字符检查顺带拦住
        for name in ["demo\n", "de\nmo"]:
            with self.assertRaises(C.PslError, msg=repr(name)) as cm:
                P.validate_manifest({"name": name, "deploy_dir": "~/apps/demo", "run": "bin/demo"})
            self.assertEqual(_code(cm), 2)

    def test_run(self):
        for run, want in [("bin/demo", "bin/demo"), ("./bin/demo", "bin/demo"), ("demo.sh", "demo.sh"),
                          ("bin//demo", "bin/demo"), ("a/./b", "a/b"), ("bin/my tool", "bin/my tool")]:
            self.assertEqual(self.v(run=run)["run"], want, run)
        for run in ["/usr/bin/demo", "../demo", "bin/../../demo", "bin/..", "bin/", "bin//", ".", "./",
                    "bin/demo\n", "bin/\x00", 5, ["bin/demo"]]:
            self.bad(run=run)

    def test_lists_env_service(self):
        self.bad(args="--frames 5")
        self.bad(args=["ok", 5])
        self.bad(args=["nul\x00"])
        self.bad(sdk_deps=["openxr>=1.0"])
        self.bad(sdk_deps=["foo\n"])
        self.bad(target_deps=[" foo"])
        self.bad(env=["A=1"])
        self.bad(env={"A": 1})
        self.bad(env={"A\n": "x"})
        self.bad(env={"1A": "x"})
        self.bad(env={"A-B": "x"})
        self.bad(env={"A": "nul\x00"})
        self.assertEqual(self.v(env={"A": "line1\nline2"})["env"], {"A": "line1\nline2"})
        for svc in ["demo.service", "demo@tty1.service", "demo-x_y.timer"]:
            self.assertEqual(self.v(service=svc)["service"], svc)
        for svc in ["", "a/b.service", "a b.service", "demo.service\n", 3]:
            self.bad(service=svc)
        self.bad(build="scons")
        self.bad(version="")
        self.bad(version=1)

    def test_not_an_object(self):
        with self.assertRaises(C.PslError) as cm:
            P.validate_manifest(["name", "x"])
        self.assertEqual(_code(cm), 2)


class DeployDirTest(_Quiet):
    GOOD = [
        ("~/apps/demo", "~/apps/demo"),
        ("~/apps/demo/", "~/apps/demo"),
        ("~//apps//demo", "~/apps/demo"),
        ("~/demo", "~/demo"),
        ("~/my apps/demo", "~/my apps/demo"),
        ("~/.local/share/demo", "~/.local/share/demo"),
        ("/opt/demo", "/opt/demo"),
        ("/opt/demo/", "/opt/demo"),
        ("//opt//demo", "/opt/demo"),
        ("/srv/demo/v1", "/srv/demo/v1"),
        ("/tmp/demo", "/tmp/demo"),
        ("/home/psl/apps/demo", "/home/psl/apps/demo"),
        ("/home/psl/demo", "/home/psl/demo"),
        ("/home/psl/.local/share/demo", "/home/psl/.local/share/demo"),
        ("/mnt/host/demo", "/mnt/host/demo"),
        ("/data/demo", "/data/demo"),
    ]
    BAD = [
        "~", "~/", "~//", "~/.", "~/..", "~/../etc", "~/apps/../..", "~/apps/../demo", "~/./demo",
        "/", "//", "/.", "/..", "/opt", "/tmp", "/home", "/home/psl", "/home/psl/", "/home//psl",
        "/home/psl/..", "/home/psl/../other", "/home/psl/apps", "/home/psl/.ssh", "/home/psl/.config/x",
        "/root", "/root/demo", "/usr/bin", "/usr/local/demo", "/usr/lib/demo", "/etc/demo", "/var/lib/demo",
        "/var/home/psl/demo", "/boot/demo", "/run/user/1000", "/proc/x", "/sys/x", "/dev/x", "/lib/x",
        "/mnt/host", "/media/usb", "..", "../demo", ".", "apps", "apps/demo", "demo",
        "~psl/apps/demo", "~root", "~/apps", "~/apps/", "~/.ssh", "~/.config", "~/.config/systemd",
        "~/.local/share", " ", " ~/apps/demo", "~/apps/demo ", "~/apps/demo\n", "~/apps/\x00",
        "~/apps/de\tmo", 5, ["~/apps/demo"], {"dir": "x"},
    ]

    def test_good(self):
        for value, want in self.GOOD:
            self.assertEqual(P.check_deploy_dir(value, "psl.json", "demo"), want, value)
            self.assertEqual(P.validate_manifest({"name": "demo", "deploy_dir": value})["deploy_dir"], want)

    def test_bad(self):
        for value in self.BAD:
            with self.assertRaises(C.PslError, msg=repr(value)) as cm:
                P.validate_manifest({"name": "demo", "deploy_dir": value}, "psl.json")
            self.assertEqual(_code(cm), 2, value)
            self.assertIn("deploy_dir", str(cm.exception))
        # 空字符串：清单里按默认值处理（见 ManifestTest.test_defaults），直接检查时拒绝
        with self.assertRaises(C.PslError):
            P.check_deploy_dir("")

    def test_normalised_value_reaches_deploy(self):
        """deploy 用的是 load_project 的结果：规范化后的 deploy_dir 和 run。"""
        root = self.dir / "proj"
        root.mkdir()
        (root / "psl.json").write_text(json.dumps({"name": "demo", "deploy_dir": "~//apps/demo/",
                                                   "run": "./bin/demo"}))
        proj = P.load_project(str(root))
        self.assertEqual(proj["deploy_dir"], "~/apps/demo")
        self.assertEqual(proj["run"], "bin/demo")
        self.assertEqual(proj["run_path"], str(root / "build-psl" / "install" / "bin" / "demo"))


class CheckNameTest(unittest.TestCase):
    def test_reserved_cmake_targets(self):
        for name in ["all", "clean", "help", "install", "test", "package", "preinstall", "depend", "uninstall"]:
            with self.assertRaises(C.PslError, msg=name) as cm:
                P.check_name(name)
            self.assertEqual(_code(cm), 2)
            self.assertIn("保留", str(cm.exception))
            # 清单本身不拦（手写的非 CMake 项目可以叫 test），只有 psl new 拦
            self.assertEqual(P.validate_manifest({"name": name})["name"], name)

    def test_newline_and_shape(self):
        for name in ["foo\n", "foo\nbar", "\nfoo", "Foo", "foo_bar", "", "x" * 65, None, 3]:
            with self.assertRaises(C.PslError, msg=repr(name)) as cm:
                P.check_name(name)
            self.assertEqual(_code(cm), 2)
        for name in ["openxr-hello", "a", "a1-b2", "installer", "tests", "x" * 64]:
            self.assertEqual(P.check_name(name), name)


class FindRootTest(_Quiet):
    def setUp(self):
        super().setUp()
        self.cwd = os.getcwd()
        self.root = self.dir / "proj"
        (self.root / "sub" / "deeper").mkdir(parents=True)
        (self.root / "psl.json").write_text('{"name": "proj"}')

    def tearDown(self):
        os.chdir(self.cwd)
        super().tearDown()

    def test_explicit_paths(self):
        self.assertEqual(P.find_root(str(self.root)), self.root)
        self.assertEqual(P.find_root(str(self.root / "psl.json")), self.root)
        for bad in [self.dir / "nope", self.root / "sub", self.root / "sub" / "deeper"]:
            with self.assertRaises(C.PslError, msg=str(bad)):
                P.find_root(str(bad))
        (self.dir / "file.txt").write_text("x")
        with self.assertRaises(C.PslError):
            P.find_root(str(self.dir / "file.txt"))

    def test_search_upwards(self):
        os.chdir(str(self.root / "sub" / "deeper"))
        self.assertEqual(P.find_root(), self.root)
        os.chdir(str(self.dir))
        with self.assertRaises(C.PslError):
            P.find_root()

    def test_load_project_fields_and_build_type(self):
        proj = P.load_project(str(self.root))
        self.assertEqual(proj["root"], str(self.root))
        self.assertEqual(proj["manifest"], str(self.root / "psl.json"))
        self.assertEqual(proj["install_dir"], str(self.root / "build-psl" / "install"))
        self.assertEqual(proj["build_type"], "Debug")
        self.assertEqual(proj["build_dir"], str(self.root / "build-psl" / "debug"))
        C.save_json(self.root / "build-psl" / "last-build.json", {"build_type": "RelWithDebInfo"})
        proj = P.load_project(str(self.root))
        self.assertEqual((proj["build_type"], proj["build_dir"]),
                         ("RelWithDebInfo", str(self.root / "build-psl" / "relwithdebinfo")))
        (self.root / "psl.json").write_text("{broken")
        with self.assertRaises(C.PslError) as cm:
            P.load_project(str(self.root))
        self.assertEqual(_code(cm), 2)


# ================================================================ vercmp / 本地仓库
# pacman 的 test/util/vercmptest.sh（runtest 正反两个方向都比）
VERCMP_VECTORS = [
    ("1.5.0", "1.5.0", 0), ("1.5.1", "1.5.0", 1),
    ("1.5.1", "1.5", 1),
    ("1.5.0-1", "1.5.0-1", 0), ("1.5.0-1", "1.5.0-2", -1), ("1.5.0-1", "1.5.1-1", -1), ("1.5.0-2", "1.5.1-1", -1),
    ("1.5-1", "1.5.1-1", -1), ("1.5-2", "1.5.1-1", -1), ("1.5-2", "1.5.1-2", -1),
    ("1.5", "1.5-1", 0), ("1.5-1", "1.5", 0), ("1.1-1", "1.1", 0), ("1.0-1", "1.1", -1), ("1.1-1", "1.0", 1),
    ("1.5b-1", "1.5-1", -1), ("1.5b", "1.5", -1), ("1.5b-1", "1.5", -1), ("1.5b", "1.5.1", -1),
    ("1.0a", "1.0alpha", -1), ("1.0alpha", "1.0b", -1), ("1.0b", "1.0beta", -1), ("1.0beta", "1.0rc", -1),
    ("1.0rc", "1.0", -1),
    ("1.5.a", "1.5", 1), ("1.5.b", "1.5.a", 1), ("1.5.1", "1.5.b", 1),
    ("1.5.b-1", "1.5.b", 0), ("1.5-1", "1.5.b", -1),
    ("2.0", "2_0", 0), ("2.0_a", "2_0.a", 0), ("2.0a", "2.0.a", -1), ("2___a", "2_a", 1),
    ("0:1.0", "0:1.0", 0), ("0:1.0", "0:1.1", -1), ("1:1.0", "0:1.0", 1), ("1:1.0", "0:1.1", 1),
    ("1:1.0", "2:1.1", -1),
    ("1:1.0", "0:1.0-1", 1), ("1:1.0-1", "0:1.1-1", 1),
    ("0:1.0", "1.0", 0), ("0:1.0", "1.1", -1), ("0:1.1", "1.0", 1), ("1:1.0", "1.0", 1), ("1:1.0", "1.1", 1),
    ("1:1.1", "1.1", 1),
    # psl-local 里实际出现的版本形状（git 快照）
    ("25.1.0.r20261210.224844-1", "25.1.0.r20261210.223443-1", 1),
    ("0.1.0.r20261210.223451-1", "0.1.0-1", 1),
    ("1:26.3.1-3", "26.3.1-3", 1),
]


class VercmpTest(unittest.TestCase):
    def test_pacman_vectors_both_directions(self):
        n = 0
        for a, b, want in VERCMP_VECTORS:
            self.assertEqual(P.vercmp(a, b), want, "vercmp(%s, %s)" % (a, b))
            self.assertEqual(P.vercmp(b, a), -want, "vercmp(%s, %s)" % (b, a))
            n += 2
        self.assertGreaterEqual(n, 98)


class LocalRepoTest(_Quiet):
    def test_pkg_file_re(self):
        cases = {
            "monado-pico-25.1.0.r20261210.224844-1-aarch64.pkg.tar.zst": ("monado-pico", "25.1.0.r20261210.224844", "1", "aarch64"),
            "psl-devkit-0.1.0-1-any.pkg.tar.zst": ("psl-devkit", "0.1.0", "1", "any"),
            "vulkan-swrast-1:26.3.1-3-aarch64.pkg.tar.xz": ("vulkan-swrast", "1:26.3.1", "3", "aarch64"),
            "libfoo++-2.0-1-any.pkg.tar": ("libfoo++", "2.0", "1", "any"),
        }
        for fname, want in cases.items():
            m = P.PKG_FILE_RE.fullmatch(fname)
            self.assertIsNotNone(m, fname)
            self.assertEqual((m.group("name"), m.group("ver"), m.group("rel"), m.group("arch")), want)
        for fname in ["foo-1.0-any.pkg.tar.zst", "foo-1.0-1-any.pkg.tar.zst.sig", "foo-1.0-1-any.tar.zst",
                      "foo\n-1.0-1-any.pkg.tar.zst", "foo-1.0-1-any.pkg.tar.zst\n", "psl-local.db.tar.gz"]:
            self.assertIsNone(P.PKG_FILE_RE.fullmatch(fname), repr(fname))

    def _repo(self):
        repo = self.dir / "psl-local"
        repo.mkdir()
        for f in ["foo-1.0-1-aarch64.pkg.tar.zst", "foo-1.0-2-aarch64.pkg.tar.zst", "foo-1.0-10-aarch64.pkg.tar.zst",
                  "foo-0.9-30-aarch64.pkg.tar.zst", "foo-bar-2.0-1-any.pkg.tar.zst", "foo-bar-2.0-1-any.pkg.tar.zst.sig",
                  "baz-1:0.1-1-any.pkg.tar.zst", "baz-9.9-1-any.pkg.tar.zst",
                  "psl-local.db.tar.gz", "junk.txt"]:
            (repo / f).write_bytes(b"")
        (repo / "dir-1.0-1-any.pkg.tar.zst").mkdir()            # 目录不算包
        return repo

    def test_newest_local_packages(self):
        repo = self._repo()
        best = P.newest_local_packages(repo)
        self.assertEqual(sorted(best), ["baz", "foo", "foo-bar"])
        self.assertEqual(best["foo"], ("1.0-10", repo / "foo-1.0-10-aarch64.pkg.tar.zst"))
        self.assertEqual(best["foo-bar"][0], "2.0-1")
        self.assertEqual(best["baz"][0], "1:0.1-1")             # epoch 赢
        self.assertEqual(P.newest_local_packages(self.dir / "missing"), {})

    def test_resolve_sdk_deps(self):
        repo = self._repo()
        with mock.patch.object(P, "local_repo_dir", return_value=repo):
            files, sync = P.resolve_sdk_deps(["foo", "tree", "foo-bar"])
        self.assertEqual([f.name for f in files], ["foo-1.0-10-aarch64.pkg.tar.zst", "foo-bar-2.0-1-any.pkg.tar.zst"])
        self.assertEqual(sync, ["tree"])

    def _recipes(self):
        base = self.dir / "recipes"
        (base / "pkgs" / "psl-thing").mkdir(parents=True)
        (base / "pkgs" / "psl-thing" / "PKGBUILD").write_text("pkgname=psl-thing\npkgver=1\n")
        (base / "local" / "pkgs" / "split").mkdir(parents=True)
        (base / "local" / "pkgs" / "split" / "PKGBUILD").write_text("pkgname=('libsplit' \"split-tools\")\n")
        return (base / "pkgs", base / "local" / "pkgs")

    def test_find_recipe(self):
        dirs = self._recipes()
        with mock.patch.object(P, "RECIPE_DIRS", dirs):
            self.assertEqual(P.find_recipe("psl-thing"), dirs[0] / "psl-thing")
            self.assertEqual(P.find_recipe("split-tools"), dirs[1] / "split")
            self.assertEqual(P.find_recipe("split"), dirs[1] / "split")
            self.assertIsNone(P.find_recipe("tree"))

    def test_unbuilt_local_dep_gives_pkg_build_hint_before_docker(self):
        dirs = self._recipes()
        root = self.dir / "app"
        root.mkdir()
        (root / "psl.json").write_text(json.dumps({"name": "app", "sdk_deps": ["split-tools", "tree"]}))
        fake_sdk = types.ModuleType("psl.sdk")

        def _no_docker(*a, **k):
            raise AssertionError("psl build must stop before using the SDK")
        fake_sdk.sdk_image = fake_sdk.run_in_sdk = _no_docker
        with mock.patch.object(P, "RECIPE_DIRS", dirs), \
                mock.patch.object(P, "local_repo_dir", return_value=self.dir / "empty-repo"), \
                mock.patch.dict(sys.modules, {"psl.sdk": fake_sdk}), \
                mock.patch.object(psl, "sdk", fake_sdk, create=True):
            with self.assertRaises(C.PslError) as cm:
                P.build_project(str(root))
        msg = str(cm.exception)
        self.assertIn("split-tools", msg)
        self.assertIn("psl pkg build", msg)
        self.assertIn("split", msg)
        self.assertNotIn("tree", msg.split("：")[0])            # 快照里的普通包不提示
        self.assertFalse((root / "build-psl" / "install").exists())


class ContainerFailureTest(_Quiet):
    """SDK 容器里构建失败：宿主这一侧必须保留上一次的 build-psl/install 和 last-build.json，删掉半成品，
    并用容器的退出码失败。"""

    def test_failed_container_build_keeps_previous_install(self):
        root = self.dir / "app"
        root.mkdir()
        (root / "psl.json").write_text(json.dumps({"name": "app"}))
        inst = root / "build-psl" / "install"
        (inst / "bin").mkdir(parents=True)
        (inst / "bin" / "app").write_text("old")
        state = {"build": "cmake", "build_type": "Debug", "time": "t0", "build_dir": "build-psl/debug"}
        C.save_json(root / "build-psl" / "last-build.json", state)
        fake_sdk = types.ModuleType("psl.sdk")
        fake_sdk.sdk_image = lambda: "psl-sdk:test"
        fake_sdk.active_backend = lambda: "docker"

        def fake_run(script, **kw):
            # 容器写了一半就失败：install.new 和 install.stage 里留下半成品
            for sub in (P.INSTALL_NEW, P.INSTALL_STAGE):
                d = root / "build-psl" / sub / "bin"
                d.mkdir(parents=True)
                (d / "app").write_text("partial")
            return subprocess.CompletedProcess(["docker"], 7)
        fake_sdk.run_in_sdk = fake_run
        with mock.patch.object(P, "local_repo_dir", return_value=self.dir / "empty-repo"), \
                mock.patch.dict(sys.modules, {"psl.sdk": fake_sdk}), \
                mock.patch.object(psl, "sdk", fake_sdk, create=True):
            with self.assertRaises(C.PslError) as cm:
                P.build_project(str(root))
        self.assertEqual(_code(cm), 7)
        self.assertEqual((inst / "bin" / "app").read_text(), "old")
        self.assertEqual(C.load_json(root / "build-psl" / "last-build.json"), state)
        self.assertFalse((root / "build-psl" / P.INSTALL_NEW).exists())
        self.assertFalse((root / "build-psl" / P.INSTALL_STAGE).exists())


# ================================================================ 容器脚本（bash + 桩）
STUB = r"""#!/bin/sh
name=$(basename "$0")
{ printf '%s\tDESTDIR=%s' "$name" "${DESTDIR-}"; for a in "$@"; do printf '\t%s' "$a"; done; printf '\n'; } >> "$STUB_LOG"
mk() { mkdir -p "$1/bin" && : > "$1/bin/$STUB_NAME" && chmod +x "$1/bin/$STUB_NAME"; }
case "$name" in
sudo) exec "$@" ;;
cmake)
  case " $* " in
    *" --install "*) mk "$DESTDIR$STUB_PREFIX"
                     if [ -n "${STUB_STRAY-}" ]; then mkdir -p "$DESTDIR/etc" && : > "$DESTDIR/etc/stray.conf"; fi ;;
    *" --build "*) [ -z "${STUB_FAIL_BUILD-}" ] || exit 1 ;;
    *) while [ $# -gt 0 ]; do [ "$1" = "-B" ] && mkdir -p "$2" && : > "$2/CMakeCache.txt"; shift; done ;;
  esac ;;
meson)
  case "$1" in
    setup) mkdir -p "$2/meson-private" && : > "$2/meson-private/coredata.dat" ;;
    install) mk "$DESTDIR$STUB_PREFIX" ;;
  esac ;;
make)
  if [ "${1-}" = install ]; then
    for a in "$@"; do case "$a" in DESTDIR=*) d=${a#DESTDIR=} ;; esac; done
    mk "$d"
  fi ;;
esac
exit 0
"""


@unittest.skipUnless(shutil.which("bash"), "需要 bash")
class ContainerScriptTest(_Quiet):
    def setUp(self):
        super().setUp()
        self.work = self.dir / "work dir with spaces" / "proj"
        self.work.mkdir(parents=True)
        self.stubs = self.dir / "stubs"
        self.stubs.mkdir()
        for n in ["cmake", "meson", "make", "sudo", "pacman"]:
            p = self.stubs / n
            p.write_text(STUB)
            p.chmod(0o755)
        self.log = self.dir / "stub.log"
        self.p_work = mock.patch.object(P, "WORK_IN", str(self.work))
        self.p_work.start()
        # 上一次构建的安装目录：脚本绝不能碰它
        self.install = self.work / "build-psl" / "install"
        (self.install / "bin").mkdir(parents=True)
        (self.install / "bin" / "previous").write_text("old")

    def run_script(self, build="cmake", release=False, clean=False, local_files=(), sync=(), **env):
        proj = {"name": "demo", "build": build}
        script = P._container_script(proj, release, clean, list(local_files), list(sync))
        sp = self.dir / "script.sh"
        sp.write_text(script)
        e = {"PATH": "%s:/usr/bin:/bin" % self.stubs, "HOME": str(self.dir), "STUB_LOG": str(self.log),
             "STUB_NAME": "demo", "STUB_PREFIX": str(self.install), "LC_ALL": "C"}
        e.update(env)
        if self.log.exists():
            self.log.unlink()
        cp = subprocess.run(["bash", str(sp)], env=e, capture_output=True, text=True)
        calls = [l.split("\t") for l in self.log.read_text().splitlines()] if self.log.exists() else []
        return cp, calls, script

    def call(self, calls, name, *words):
        for c in calls:
            if c[0] == name and all(w in c for w in words):
                return c
        self.fail("没有 %s %s 的调用：%r" % (name, words, calls))

    def test_cmake_debug_quoting_and_install_new(self):
        local = [Path("/somewhere/odd name-1.0-1-any.pkg.tar.zst")]
        cp, calls, script = self.run_script(local_files=local, sync=["tree", "libfoo++"])
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stdout, "", "stdout 必须为空：psl build 的 stdout 只给安装目录")
        self.assertTrue(script.startswith("exec 1>&2\n"))
        self.call(calls, "pacman", "-U", "%s/odd name-1.0-1-any.pkg.tar.zst" % P.REPO_IN)
        self.call(calls, "pacman", "-S", "tree", "libfoo++")
        idir = str(self.install)
        conf = self.call(calls, "cmake", "-S", "-G")             # 第一次配置：带生成器和工具链
        for arg in ["-DCMAKE_C_FLAGS_DEBUG=-g -O0", "-DCMAKE_INSTALL_PREFIX=" + idir,
                    "-DCMAKE_INSTALL_RPATH=$ORIGIN/../lib", "-DCMAKE_BUILD_TYPE=Debug", "build-psl/debug",
                    "-DCMAKE_TOOLCHAIN_FILE=" + P.SDK_TOOLCHAIN]:
            self.assertIn(arg, conf)
        inst = self.call(calls, "cmake", "--install")
        self.assertEqual(inst[1], "DESTDIR=%s/build-psl/install.stage" % self.work)
        new = self.work / "build-psl" / "install.new"
        self.assertTrue((new / "bin" / "demo").is_file())
        self.assertFalse((self.work / "build-psl" / "install.stage").exists())
        self.assertEqual((self.install / "bin" / "previous").read_text(), "old")
        self.assertFalse((self.install / "bin" / "demo").exists())
        # 第二次：CMakeCache.txt 已有，不再给 -G
        shutil.rmtree(str(new))
        cp, calls, _ = self.run_script()
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertNotIn("-G", self.call(calls, "cmake", "-S"))

    def test_cmake_release_clean_and_stray_files(self):
        bdir = self.work / "build-psl" / "relwithdebinfo"
        bdir.mkdir(parents=True)
        (bdir / "stale").write_text("x")
        cp, calls, _ = self.run_script(release=True, clean=True, STUB_STRAY="1")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stdout, "")
        self.assertFalse((bdir / "stale").exists())            # --clean 删掉了构建目录
        conf = self.call(calls, "cmake", "-S")
        self.assertIn("-DCMAKE_BUILD_TYPE=RelWithDebInfo", conf)
        self.assertFalse(any(a.startswith("-DCMAKE_C_FLAGS_DEBUG") for a in conf))
        self.assertIn("/etc/stray.conf", cp.stderr)            # 前缀以外的文件：警告，不进安装结果
        self.assertIn("不会部署", cp.stderr)
        self.assertTrue((self.work / "build-psl" / "install.new" / "bin" / "demo").is_file())
        self.assertFalse((self.work / "build-psl" / "install.stage").exists())

    def test_failed_build_leaves_install_alone(self):
        stale_new = self.work / "build-psl" / "install.new"
        stale_new.mkdir()
        (stale_new / "junk").write_text("from an interrupted run")
        cp, calls, _ = self.run_script(STUB_FAIL_BUILD="1")
        self.assertNotEqual(cp.returncode, 0)
        self.assertEqual(cp.stdout, "")
        self.assertFalse(any(c[0] == "cmake" and "--install" in c for c in calls))
        self.assertFalse(stale_new.exists())                   # 开头清掉了上次留下的 install.new
        self.assertEqual(sorted(p.name for p in (self.install / "bin").iterdir()), ["previous"])

    def test_meson_and_make(self):
        cp, calls, _ = self.run_script(build="meson", release=True)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stdout, "")
        setup = self.call(calls, "meson", "setup")
        self.assertIn("--prefix=%s" % self.install, setup)
        self.assertIn("-Dbuildtype=debugoptimized", setup)
        self.assertEqual(self.call(calls, "meson", "install")[1], "DESTDIR=%s/build-psl/install.stage" % self.work)
        self.assertTrue((self.work / "build-psl" / "install.new" / "bin" / "demo").is_file())

        shutil.rmtree(str(self.work / "build-psl" / "install.new"))
        cp, calls, _ = self.run_script(build="make", clean=True)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(cp.stdout, "")
        self.call(calls, "make", "clean")
        self.call(calls, "make", "install", "DESTDIR=%s/build-psl/install.new" % self.work, "PREFIX=/")
        self.assertTrue((self.work / "build-psl" / "install.new" / "bin" / "demo").is_file())
        self.assertEqual(sorted(p.name for p in (self.install / "bin").iterdir()), ["previous"])


# ================================================================ build none：宿主上的检查和替换
class BuildNoneTest(_Quiet):
    def setUp(self):
        super().setUp()
        self.root = self.dir / "proj"
        (self.root / "data").mkdir(parents=True)
        (self.root / "data" / "x.txt").write_text("x")
        tool = self.root / "tool.sh"
        tool.write_text("#!/bin/sh\necho hi\n")
        tool.chmod(0o755)
        self.manifest({"run": "tool.sh"})

    def manifest(self, extra):
        data = {"name": "proj", "build": "none"}
        data.update(extra)
        (self.root / "psl.json").write_text(json.dumps(data))

    def test_success_then_failures_keep_previous_install(self):
        proj = P.build_project(str(self.root))
        inst = Path(proj["install_dir"])
        self.assertTrue((inst / "tool.sh").is_file())
        self.assertTrue((inst / "data" / "x.txt").is_file())
        self.assertFalse((inst / "build-psl").exists())
        self.assertEqual(C.load_json(self.root / "build-psl" / "last-build.json")["build_type"], "Debug")
        self.warn.assert_not_called()

        for run, words in [("missing.sh", "没有"), ("data", "不是普通文件")]:
            self.manifest({"run": run})
            with self.assertRaises(C.PslError) as cm:
                P.build_project(str(self.root), release=True)
            self.assertIn(words, str(cm.exception))
            self.assertTrue((inst / "tool.sh").is_file(), "上一次的安装目录必须保留")
            self.assertFalse((self.root / "build-psl" / "install.new").exists())
            self.assertEqual(C.load_json(self.root / "build-psl" / "last-build.json")["build_type"], "Debug")

    def test_not_executable_warns(self):
        (self.root / "tool.sh").chmod(0o644)
        P.build_project(str(self.root))
        self.assertTrue(any("不可执行" in c[0][0] for c in self.warn.call_args_list))


# ================================================================ new_project
class NewProjectTest(_Quiet):
    def fake_template(self, name, manifest_text):
        base = self.dir / "templates"
        t = base / name
        t.mkdir(parents=True)
        (t / "psl.json").write_text(manifest_text)
        (t / "psl-template.json").write_text('{"description": "fake"}')
        (t / "@PSL_NAME@.c").write_text("/* @PSL_NAME@ @PSL_NAME_C@ @PSL_TEMPLATE@ */\n")
        return base

    def leftovers(self, parent, name):
        return [p.name for p in parent.iterdir() if p.name.startswith(".%s.psl-new-" % name)]

    def test_success_and_permissions(self):
        base = self.fake_template("t1", '{"name": "@PSL_NAME@", "build": "none", "run": "@PSL_NAME@.c"}')
        out = self.dir / "out"
        with mock.patch.object(P, "TEMPLATE_DIRS", ((base, False),)):
            dest = P.new_project("t1", "my-app", str(out))
        self.assertEqual(dest, (out / "my-app").resolve())
        self.assertEqual((dest / "my-app.c").read_text(), "/* my-app my_app t1 */\n")
        self.assertFalse((dest / "psl-template.json").exists())
        self.assertEqual(json.loads((dest / "psl.json").read_text())["name"], "my-app")
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o777 & ~P._umask())
        self.assertEqual(self.leftovers(out, "my-app"), [])
        # 已存在且非空：报错，原样保留
        with mock.patch.object(P, "TEMPLATE_DIRS", ((base, False),)):
            with self.assertRaises(C.PslError):
                P.new_project("t1", "my-app", str(out))
        self.assertTrue((dest / "my-app.c").exists())
        # 已存在的空目录：可以用
        (out / "empty-one").mkdir()
        with mock.patch.object(P, "TEMPLATE_DIRS", ((base, False),)):
            P.new_project("t1", "empty-one", str(out))
        self.assertTrue((out / "empty-one" / "empty-one.c").is_file())

    def test_failures_leave_nothing_behind(self):
        cases = {"broken-json": "{not json",
                 "bad-deploy": '{"name": "@PSL_NAME@", "deploy_dir": "~"}',
                 "not-object": "[1, 2]"}
        out = self.dir / "out"
        out.mkdir()
        for tname, text in cases.items():
            base = self.fake_template(tname, text)
            with mock.patch.object(P, "TEMPLATE_DIRS", ((base, False),)):
                with self.assertRaises(C.PslError, msg=tname):
                    P.new_project(tname, "victim", str(out))
            self.assertFalse((out / "victim").exists(), tname)
            self.assertEqual(self.leftovers(out, "victim"), [], tname)
            shutil.rmtree(str(base))
        # 空目标目录在失败后保持原样
        (out / "victim").mkdir()
        base = self.fake_template("broken-json", "{not json")
        with mock.patch.object(P, "TEMPLATE_DIRS", ((base, False),)):
            with self.assertRaises(C.PslError):
                P.new_project("broken-json", "victim", str(out))
        self.assertTrue((out / "victim").is_dir())
        self.assertEqual(list((out / "victim").iterdir()), [])

    def test_bad_names_and_unknown_template(self):
        for name in ["install", "foo\n", "Foo"]:
            with self.assertRaises(C.PslError) as cm:
                P.new_project("openxr-app", name, str(self.dir))
            self.assertEqual(_code(cm), 2)
        with self.assertRaises(C.PslError) as cm:
            P.new_project("no-such-template", "x", str(self.dir))
        self.assertEqual(_code(cm), 2)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_real_templates_render_cleanly(self):
        templates = P.list_templates()
        self.assertIn("openxr-app", [t["name"] for t in templates])
        for t in templates:
            dest = P.new_project(str(t["name"]), "gen-" + str(t["name"]), str(self.dir))
            for f in dest.rglob("*"):
                if f.is_file():
                    self.assertNotIn("@PSL_", f.read_text(errors="replace"), str(f))
            m = P.load_project(str(dest))
            self.assertEqual(m["name"], "gen-" + str(t["name"]))
            self.assertEqual(m["deploy_dir"], "~/apps/gen-" + str(t["name"]))
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".")], [])


if __name__ == "__main__":
    unittest.main()
