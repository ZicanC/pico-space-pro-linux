"""没有 local/ 的公开检出（把 C.DEVTOOLS 指向一份只有公开部分的副本）：selftest/doctor/pkg 只认公开包，默认后端是
none，none 后端不需要任何 local 包，selftest 里与运行时、协处理器有关的步骤记为 SKIP。

另有 psl doctor 的检查（它是 selftest 的第 2 步）：local 配方要的 WORK 源码、docker 查询超时不中断报告、
DOCKER_CONFIG 的说明、目标不可达的原因。不需要 docker。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import psl  # noqa: E402
from psl import common as C  # noqa: E402
from psl import devkit  # noqa: E402
from psl import doctor  # noqa: E402
from psl import emu  # noqa: E402
from psl import pkg  # noqa: E402
from psl import selftest as S  # noqa: E402
from psl import target as T  # noqa: E402


def local_package_names():
    """local 包的名字：标准包里 local/ 下的那些，加上这份检出 local/pkgs 里真有的配方（公开检出里没有）。"""
    names = {Path(d).name for d in pkg.STANDARD_DIRS if d.startswith("local/")}
    d = ROOT / "local" / "pkgs"
    if d.is_dir():
        names |= {p.name for p in d.iterdir() if (p / "PKGBUILD").is_file()}
    return names


class PublicCheckout:
    """临时的“公开检出”：pkgs/ 和 emu/backends/ 的副本，没有 local/。C.DEVTOOLS 和 emu 的后端目录指向它。"""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="psl-test-public-"))
        shutil.copytree(str(ROOT / "pkgs"), str(self.root / "pkgs"), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(str(ROOT / "emu" / "backends"), str(self.root / "emu" / "backends"))
        public, local = self.root / "emu" / "backends", self.root / "local" / "emu" / "backends"
        self.patches = [mock.patch.object(C, "DEVTOOLS", self.root),
                        mock.patch.object(emu, "BACKENDS_DIR", public),
                        mock.patch.object(emu, "LOCAL_BACKENDS_DIR", local),
                        mock.patch.object(emu, "BACKEND_DIRS", (local, public)),
                        mock.patch.object(C, "info")]
        for p in self.patches:
            p.start()

    def close(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(str(self.root), ignore_errors=True)


class PublicCheckoutTest(unittest.TestCase):
    def setUp(self):
        self.co = PublicCheckout()
        self.assertFalse((C.DEVTOOLS / "local").exists())

    def tearDown(self):
        self.co.close()

    def test_package_lists_have_no_local_entries(self):
        dirs = S.package_dirs()
        self.assertTrue(dirs)
        self.assertEqual([d for d in dirs if d.startswith("local/")], [])
        self.assertEqual(sorted(doctor.required_packages()), sorted(Path(d).name for d in dirs))
        self.assertFalse(set(doctor.required_packages()) & local_package_names())
        std = pkg.standard_dirs()
        self.assertEqual([d for d in std if Path(d).relative_to(self.co.root).parts[0] == "local"], [])
        self.assertEqual([Path(d).relative_to(self.co.root).as_posix() for d in std], dirs)

    def test_fallback_lists_are_filtered_too(self):
        saved = psl.__dict__.pop("pkg", None)               # 让 `from psl import pkg` 失败
        try:
            with mock.patch.dict(sys.modules, {"psl.pkg": None}):
                self.assertEqual([d for d in S.package_dirs() if d.startswith("local/")], [])
                self.assertFalse(set(doctor.required_packages()) & local_package_names())
                self.assertTrue(doctor.required_packages())
        finally:
            if saved is not None:
                psl.pkg = saved

    def test_default_backend_is_none(self):
        self.assertEqual(emu.default_backend(), "none")
        for name in emu.list_backends():
            self.assertFalse(emu.load_backend(name)["local_only"], name)

    def test_none_backend_needs_no_local_package(self):
        be = emu.load_backend("none")
        self.assertFalse(be["local_only"])
        self.assertFalse(set(be["guest_packages"]) & local_package_names())
        # devkit install 在 none 后端上要装的包，selftest 的 pkgs 步骤在公开检出里都会构建
        t = SimpleNamespace(name="emu:selftest", kind="emu", emu="selftest")
        with mock.patch.object(devkit, "backend_of", return_value=be):
            want = devkit.packages_for(t, "emu")
        self.assertLessEqual(set(want), {Path(d).name for d in S.package_dirs()})
        self.assertLessEqual(set(want), set(devkit.recipe_names()))

    def test_runtime_steps_skip_on_none_backend(self):
        c = S.Ctx.__new__(S.Ctx)                          # 不起子进程：这些步骤在调用 psl 之前就 SKIP
        c._backend = emu.load_backend("none")
        c.notes = []
        c.psl = mock.Mock(side_effect=AssertionError("不应调用 psl"))
        for step in (S.s_run, S.s_gdb, S.s_copro):
            with self.assertRaises(S.Skip, msg=step.__name__):
                step(c)

    def test_doctor_has_no_local_source_row(self):
        r = doctor.Report()
        doctor.check_local_sources(r)
        self.assertEqual(r.items, [])
        self.assertEqual(doctor.local_work_refs(), {})


class LocalSourcesTest(unittest.TestCase):
    """有 local/pkgs 时 doctor 检查 local 配方从 WORK 复制的源码（缺了是 WARN，不是 FAIL）。"""
    RECIPE_A = ('# 源码：构建时从 $PSL_WORK/srcA 复制\n'
                'prepare() {\n  [ -n "${PSL_WORK:-}" ] && [ -d "$PSL_WORK/srcA/sub" ] || exit 1\n'
                '  cp "$PSL_WORK/srcA/sub/$f" .\n}\n')
    RECIPE_B = 'pkgver() { newest "${files[@]/#/${PSL_WORK}/srcB/}"; }\n'

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="psl-test-localsrc-"))
        for name, body in (("pkg-a", self.RECIPE_A), ("pkg-b", self.RECIPE_B)):
            (self.root / "dev" / "local" / "pkgs" / name).mkdir(parents=True)
            (self.root / "dev" / "local" / "pkgs" / name / "PKGBUILD").write_text(body)
        (self.root / "dev" / "local" / "pkgs" / "no-recipe").mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self.patches = [mock.patch.object(C, "DEVTOOLS", self.root / "dev"), mock.patch.object(C, "WORK", self.work)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(str(self.root), ignore_errors=True)

    def check(self):
        r = doctor.Report()
        doctor.check_local_sources(r)
        self.assertEqual(len(r.items), 1, r.items)
        return r.items[0]

    def test_refs_come_from_recipes(self):
        self.assertEqual(doctor.local_work_refs(), {"srcA": ["pkg-a"], "srcA/sub": ["pkg-a"], "srcB": ["pkg-b"]})

    def test_all_present(self):
        (self.work / "srcA" / "sub").mkdir(parents=True)
        (self.work / "srcB").mkdir()
        st, name, detail = self.check()
        self.assertEqual(st, "PASS")
        self.assertIn("srcA/sub/", detail)

    def test_missing_subdir_is_warn(self):
        (self.work / "srcA").mkdir()
        (self.work / "srcB").mkdir()
        st, _, detail = self.check()
        self.assertEqual(st, "WARN")
        self.assertIn("srcA/sub/（pkg-a 要用）", detail)
        self.assertIn("会失败", detail)
        self.assertNotIn("srcB", detail)

    def test_missing_tree_reported_once(self):
        st, _, detail = self.check()
        self.assertEqual(st, "WARN")
        self.assertIn("srcA/（pkg-a 要用）", detail)
        self.assertNotIn("srcA/sub", detail)
        self.assertIn("srcB/（pkg-b 要用）", detail)

    def test_real_checkout_recipes_parse(self):
        # 这份检出真有 local/pkgs 时：每个引用都是 WORK 下的相对路径（公开检出里没有，跳过）
        with mock.patch.object(C, "DEVTOOLS", ROOT):
            refs = doctor.local_work_refs()
        if not (ROOT / "local" / "pkgs").is_dir():
            self.skipTest("没有 local/pkgs（公开检出）")
        self.assertTrue(refs)
        for rel in refs:
            self.assertFalse(rel.startswith("/") or ".." in rel.split("/") or "$" in rel, rel)


def _cp(rc=0, out="", err=""):
    return SimpleNamespace(returncode=rc, stdout=out, stderr=err)


class DoctorDockerTest(unittest.TestCase):
    """docker 查询超时（PslError 124）时报告 FAIL，不中断；每个查询都带超时。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-test-doctor-"))
        (self.tmp / "config.json").write_text("{}\n")
        self.patches = [mock.patch.object(C, "have", return_value=True),
                        mock.patch.object(C, "docker_config_dir", return_value=self.tmp),
                        mock.patch.dict(os.environ, {"PSL_BUILD_BACKEND": "docker"})]   # 不用 Docker 时 doctor 不查它
        for p in self.patches:
            p.start()
        self.seen = []

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def fake_docker(self, hang=()):
        def docker(*args, **kw):
            self.seen.append((args, kw.get("timeout")))
            if args[0] in hang or " ".join(args[:2]) in hang:
                raise C.PslError("命令超时（30s）：docker %s" % " ".join(args), 124)
            if args[0] == "version":
                return _cp(0, "29.5.3 linux/arm64\n")
            if args[0] == "info":
                return _cp(0, "8 8589934592 aarch64\n")
            return _cp(0)
        return docker

    def rows(self, r):
        return {n: (s, d) for s, n, d in r.items}

    def test_daemon_timeout_is_a_fail_row(self):
        r = doctor.Report()
        with mock.patch.object(C, "docker", side_effect=self.fake_docker(hang=("version",))):
            self.assertFalse(doctor.check_docker(r))
        st, detail = self.rows(r)["docker 守护进程"]
        self.assertEqual(st, "FAIL")
        self.assertIn("超时", detail)
        self.assertTrue(r.failed)

    def test_every_query_has_a_timeout(self):
        r = doctor.Report()
        # sdk.status() 自己的 docker 查询不归 doctor 管（sdk.py），这里换掉
        with mock.patch.object(C, "docker", side_effect=self.fake_docker()), \
                mock.patch("psl.sdk.status", return_value={"up_to_date": True}):
            self.assertTrue(doctor.check_docker(r))
            doctor.check_images(r)
        self.assertTrue(self.seen)
        self.assertEqual([a for a, t in self.seen if t != doctor.DOCKER_TIMEOUT], [])
        self.assertIn(("network", "inspect", C.NETWORK), [a for a, _ in self.seen])

    def test_later_timeouts(self):
        for hang, row in ((("info",), "docker 资源"), (("network inspect",), "docker 网络 " + C.NETWORK)):
            r = doctor.Report()
            with mock.patch.object(C, "docker", side_effect=self.fake_docker(hang=hang)):
                self.assertFalse(doctor.check_docker(r), hang)
            self.assertEqual(self.rows(r)[row][0], "FAIL", hang)

    def test_image_inspect_timeout(self):
        r = doctor.Report()
        with mock.patch.object(C, "docker", side_effect=self.fake_docker(hang=("image inspect",))):
            doctor.check_images(r)
        self.assertEqual(self.rows(r)["SDK 镜像"][0], "FAIL")
        self.assertNotIn("模拟器镜像", self.rows(r))          # 卡住了就不再一个个等超时

    def test_run_checks_reports_instead_of_aborting(self):
        quiet = {n: mock.patch.object(doctor, n) for n in ("check_host", "check_stagea", "check_repo",
                                                            "check_local_sources", "check_backends",
                                                            "check_targets", "check_usage")}
        for p in quiet.values():
            p.start()
        try:
            with mock.patch.object(C, "docker", side_effect=self.fake_docker(hang=("version",))), \
                    mock.patch.object(doctor, "check_images") as images:
                r = doctor.run_checks()
            images.assert_not_called()
            self.assertEqual(self.rows(r)["docker 守护进程"][0], "FAIL")
            for n in ("check_stagea", "check_repo", "check_local_sources", "check_targets"):   # 其余检查照常进行
                self.assertTrue(getattr(doctor, n).called, n)
        finally:
            for p in quiet.values():
                p.stop()

    def test_docker_config_note(self):
        self.assertIn("只含 {}", doctor.docker_config_note(self.tmp))
        (self.tmp / "config.json").write_text("")
        self.assertIn("只含 {}", doctor.docker_config_note(self.tmp))
        (self.tmp / "config.json").write_text(json.dumps({"auths": {}, "currentContext": "x"}))
        note = doctor.docker_config_note(self.tmp)
        self.assertNotIn("只含 {}", note)
        self.assertIn("没有 credsStore/credHelpers", note)


class DoctorTargetsTest(unittest.TestCase):
    def run_check(self, target):
        r = doctor.Report()
        with mock.patch.object(T, "all_targets", return_value={"dev": target}), \
                mock.patch.object(T, "default_name", return_value="dev"):
            doctor.check_targets(r, probe=True)
        return r.items[0]

    def test_unreachable_reason_from_probe(self):
        t = SimpleNamespace(kind="ssh", endpoint=lambda: "psl@172.16.42.1:22",
                            reachable=mock.Mock(side_effect=AssertionError("有 probe 时不用 reachable")))
        with mock.patch.object(T, "probe", create=True, return_value=(False, "Connection refused")):
            st, name, detail = self.run_check(t)
        self.assertEqual(st, "WARN")
        self.assertIn("SSH 不可达：Connection refused", detail)
        with mock.patch.object(T, "probe", create=True, return_value=(True, "")):
            self.assertEqual(self.run_check(t)[0], "PASS")

    def test_without_probe_falls_back_to_reachable(self):
        t = SimpleNamespace(kind="emu", endpoint=lambda: "psl@127.0.0.1:2242", reachable=lambda timeout=8: False)
        with mock.patch.object(T, "probe", None, create=True):
            st, _, detail = self.run_check(t)
        self.assertEqual(st, "WARN")
        self.assertIn("SSH 不可达（模拟器没在运行？", detail)


if __name__ == "__main__":
    unittest.main()
