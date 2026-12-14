"""剩下两条只走 Docker 的路径改到 Builder VM 之后不用真起虚拟机的部分：
psl sdk build --relock（解析结果 → 锁文件、只比较正文、后端分派、底座上的一次性 overlay 的规格）、
sdk_run 的 vol 挂载、psl monado test（步骤选择、SDK 根里的驱动脚本、挂载、命令行、psl test all 的步骤）、
monado-pico/docker 脚本里垫片编译器的回退。"""
import contextlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from psl import builder as BL  # noqa: E402
from psl import cli  # noqa: E402
from psl import common as C  # noqa: E402
from psl import monado as M  # noqa: E402
from psl import regress as R  # noqa: E402
from psl import sdk as S  # noqa: E402

REPO = ROOT.parent
# 源码检出里是 monado/pico-swan，构建副本（tools/workspace.py）里是 monado-pico
SWAN_DOCKER = next((d for d in (REPO / "monado" / "pico-swan" / "docker", REPO / "monado-pico" / "docker") if d.is_dir()),
                   REPO / "monado" / "pico-swan" / "docker")
DBS = {"core": "c" * 64, "extra": "d" * 64}
PKGS = {"acl": "2.4.0-1", "bash": "5.3.20-1", "zlib": "1:1.3.1-2"}
MC = {"mirror": "http://mirror.example/$arch/$repo", "repos": ["core", "extra"]}
RESOLVED = ("extra ninja 1.13.1-1 ninja-1.13.1-1-aarch64.pkg.tar.xz %s\n"
            "core cmake 4.1.2-1 cmake-4.1.2-1-aarch64.pkg.tar.xz %s\n" % ("1" * 64, "2" * 64))


def cp(rc=0, out=""):
    return subprocess.CompletedProcess([], rc, out, "")


class LockWriteTest(unittest.TestCase):
    """两个后端共用的写锁逻辑：正文只由解析结果和输入决定，正文相同不改写（只有第一行的生成时间会不同）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.lock = self.tmp / "packages.lock"
        for name, val in (("PACKAGES_LOCK", self.lock), ("mirror_conf", lambda: MC)):
            p = mock.patch.object(S, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_entries_sorted_and_body_layout(self):
        entries = S.parse_resolved(RESOLVED, DBS, PKGS, ["cmake", "ninja", "bash"])
        self.assertEqual([e[1] for e in entries], ["cmake", "ninja"])
        body = S.lock_body(entries, DBS, PKGS, ["cmake", "ninja", "bash"])
        self.assertEqual(body[0], "# 镜像站: " + MC["mirror"])
        self.assertEqual(body[1:3], ["#db core " + "c" * 64, "#db extra " + "d" * 64])
        self.assertEqual(body[3], "#rootfs-packages " + S.package_set_hash(PKGS))
        self.assertEqual(body[4], "#toplevel %s cmake ninja bash" % S.toplevel_hash(["cmake", "ninja", "bash"]))
        self.assertEqual(body[-2:], [" ".join(e) for e in entries])
        # 写出来再读回去：解析得到同样的条目和头
        self.assertTrue(S.write_lock(RESOLVED, DBS, PKGS, ["cmake", "ninja", "bash"]))
        parsed = S.parse_lock(self.lock)
        self.assertEqual(parsed["db"], DBS)
        self.assertEqual(parsed["rootfs_packages"], S.package_set_hash(PKGS))
        self.assertEqual(parsed["entries"], entries)
        with mock.patch.object(S, "read_toplevel", return_value=["cmake", "ninja", "bash"]):
            self.assertEqual(S.lock_problems(parsed, DBS, S.package_set_hash(PKGS)), [])

    def test_same_body_is_not_rewritten(self):
        names = ["cmake", "ninja"]
        self.assertTrue(S.write_lock(RESOLVED, DBS, PKGS, names))
        first = self.lock.read_bytes()
        self.assertTrue(first.decode().splitlines()[0].startswith("# 由 psl sdk build --relock 于 "))
        # 同样的解析结果（顺序不同也一样）：不改写，文件逐字节不变
        shuffled = "\n".join(reversed(RESOLVED.splitlines())) + "\n"
        self.assertFalse(S.write_lock(shuffled, DBS, PKGS, names))
        self.assertEqual(self.lock.read_bytes(), first)
        # 正文的比较不看第一行
        self.assertEqual(S.lock_body_of("# 某个时间\nA\nB\n"), ["A", "B"])
        # 解析结果变了：改写
        changed = RESOLVED.replace("4.1.2-1", "4.1.3-1")
        self.assertTrue(S.write_lock(changed, DBS, PKGS, names))
        self.assertIn("4.1.3-1", self.lock.read_text())

    def test_bad_results_are_refused(self):
        for bad in ("core cmake 1 f\n",                                         # 列数不对
                    "multilib cmake 1 f %s\n" % ("1" * 64),                       # 不是锁定的仓库
                    "core cmake 1 f abc\n",                                       # sha256 长度不对
                    "core bash 5.3.20-1 bash.pkg %s\n" % ("1" * 64)):             # rootfs 已有的包
            with self.assertRaises(C.PslError, msg=bad):
                S.parse_resolved(bad, DBS, PKGS, [])
        with self.assertRaises(C.PslError):                                       # 顶层包漏了
            S.parse_resolved(RESOLVED, DBS, PKGS, ["cmake", "gdb"])
        self.assertFalse(self.lock.exists())


class RelockBackendTest(unittest.TestCase):
    """psl sdk build --relock：builder 后端在虚拟机里解析（不再报“只有 Docker 路径能做”），docker 后端不变。"""

    def run_cmd(self, backend, relock=True):
        calls = []
        sess = mock.MagicMock(__enter__=lambda s: "P", __exit__=lambda s, *e: False)
        with mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(S, "_BuildLock", mock.MagicMock()), \
                mock.patch.object(S, "relock_builder", side_effect=lambda: calls.append("relock_builder")), \
                mock.patch.object(BL, "sdkroot_build", side_effect=lambda p, force=False: calls.append(("sdkroot", p))
                                  or {"id": "ID"}), \
                mock.patch.object(S, "build", side_effect=lambda relock_first=False, force=False:
                                  calls.append(("docker", relock_first)) or "psl-sdk:x"):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = S.cmd_build(SimpleNamespace(relock=relock, force=False, backend=backend))
        return rc, calls

    def test_builder_relock_then_sdkroot(self):
        rc, calls = self.run_cmd("builder")
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["relock_builder", ("sdkroot", "P")])

    def test_builder_without_relock(self):
        self.assertEqual(self.run_cmd("builder", relock=False)[1], [("sdkroot", "P")])

    def test_docker_unchanged(self):
        self.assertEqual(self.run_cmd("docker")[1], [("docker", True)])

    def test_relock_builder_checks_inputs_and_writes(self):
        written = []
        sess = mock.MagicMock(__enter__=lambda s: "P", __exit__=lambda s, *e: False)
        with mock.patch.object(S, "check_lock_dbs", return_value=DBS), \
                mock.patch.object(S, "rootfs_snapshot", return_value=("a" * 64, PKGS)), \
                mock.patch.object(S, "rootfs_db_problems", return_value=[]), \
                mock.patch.object(S, "read_toplevel", return_value=["cmake"]), \
                mock.patch.object(S, "_common_env", return_value={"E": 1}), \
                mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(BL, "sdkbase_run", side_effect=lambda p, mode, env, sha, pkgs:
                                  written.append((p, mode, env, sha)) or RESOLVED), \
                mock.patch.object(S, "write_lock", side_effect=lambda r, d, p, n: written.append((r, n)) or True):
            self.assertTrue(S.relock_builder())
        self.assertEqual(written, [("P", "relock", {"E": 1}, "a" * 64), (RESOLVED, ["cmake"])])
        with mock.patch.object(S, "check_lock_dbs", return_value=DBS), \
                mock.patch.object(S, "rootfs_snapshot", return_value=("a" * 64, PKGS)), \
                mock.patch.object(S, "rootfs_db_problems", return_value=["rootfs 不是按锁构建的"]), \
                mock.patch.object(BL, "sdkbase_run", side_effect=AssertionError("不该开始解析")):
            with self.assertRaises(C.PslError):
                S.relock_builder()


class TmpBuilder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.p = BL.Paths(self.work / "builder")
        for d in (self.p.jobs, self.p.out):
            d.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        self.stagea = self.work / "stageA"
        (self.stagea / "cache" / "pkg").mkdir(parents=True)
        (self.stagea / "out" / "rootfs").mkdir(parents=True)
        (self.stagea / "out" / "rootfs" / "psl-rootfs-aarch64.ext4").write_bytes(b"ext4")
        paths = {"pkg_cache": self.stagea / "cache" / "pkg", "rootfs_dir": self.stagea / "out" / "rootfs"}
        for obj, name, val in ((C, "WORK", self.work), (C, "PKG_CACHE", self.work / "devtools" / "cache" / "pkg"),
                               (C, "stagea_paths", lambda: paths),
                               (BL, "vm_session", lambda p=None, *a, **k: mock.MagicMock(__enter__=lambda s: self.p,
                                                                                          __exit__=lambda s, *e: False)),
                               (BL, "run_info", lambda p: {"cpus": 4})):
            pt = mock.patch.object(obj, name, val)
            pt.start()
            self.addCleanup(pt.stop)


class SdkBaseRunTest(TmpBuilder):
    """--relock / fetch 在虚拟机里的底座上运行：ROOT 是底座，root、联网，输入在 /tmp/psl-sdk（rw，结果取回），
    包缓存 bind（只把新下载的写回），stageA 缓存只读，原样运行 build-sdk.sh relock。"""

    def fake_ssh(self, seen, resolved=RESOLVED, base_rc=0, run_rc=0):
        def ssh(p, command, capture=False, check=True, **k):
            seen.append(command)
            m = re.search(r" base (\S+) (\S+) (\S+) /psl/out/jobs/(\S+)$", command)
            if m:
                back = self.p.out / "jobs" / m.group(4)
                back.mkdir(parents=True, exist_ok=True)
                (back / "base-check.txt").write_text("##Q\n")
                (back / "caps-src.txt").write_text("")
                return cp(base_rc)
            m = re.search(r"run /psl/jobs/(\S+)/spec.sh", command)
            job = m.group(1)
            spec = (self.p.jobs / job / "spec.sh").read_text()
            seen.append(spec)
            # 输入挂载（rw）的取回位置：脚本写的 resolved 放到那里
            back = re.search(r"rw\|[^|]*\|/tmp/psl-sdk\|/psl/out/jobs/%s/(rw\d+)" % re.escape(job), spec).group(1)
            d = self.p.out / "jobs" / job / back
            d.mkdir(parents=True, exist_ok=True)
            if resolved is not None:
                (d / "resolved").write_text(resolved)
            return cp(run_rc)
        return ssh

    def run_base(self, mode="relock", **kw):
        seen = []
        verified = []
        with mock.patch.object(BL, "ssh", self.fake_ssh(seen, **kw)), \
                mock.patch.object(S, "_inputs", lambda env, with_lock: _tar({"psl-sdk/env": "X=1\n",
                                                                              "psl-sdk/src/packages.txt": "cmake\n"})), \
                mock.patch.object(S, "verify_tree_listing", lambda out, caps, pkgs, what="": verified.append(out)):
            out = BL.sdkbase_run(self.p, mode, {"X": 1}, "f" * 64, PKGS)
        return out, seen, verified

    def test_relock_spec(self):
        out, seen, verified = self.run_base()
        self.assertEqual(out, RESOLVED)
        self.assertEqual(verified, ["##Q\n"])                 # 底座照 stageA 的 tree.list 核对过
        self.assertIn(" base /var/cache/psl/sdkbase /psl/src/stageA/out/rootfs/psl-rootfs-aarch64.ext4 "
                      + "f" * 64, seen[0])
        self.assertTrue(seen[0].startswith("sudo bash "))
        spec = seen[2]
        self.assertIn("ROOT=/var/cache/psl/sdkbase/%s/root" % ("f" * 16), spec)
        self.assertIn("RUN_USER=root", spec)
        self.assertIn("NETWORK=1", spec)
        self.assertIn("|/tmp/psl-sdk|/psl/out/jobs/", spec)
        self.assertIn("bind|/psl/src/devtools/cache/pkg|/var/cache/pacman/pkg|", spec)
        self.assertIn("ro|/psl/src/stageA/cache/pkg|/psl/cache/stagea|", spec)
        self.assertIn("CMD=(bash /tmp/psl-sdk/src/in-container/build-sdk.sh relock)", spec)
        self.assertNotIn("MAKEFLAGS", spec)
        # 临时目录都清掉了
        self.assertEqual(list(self.p.jobs.iterdir()), [])
        self.assertEqual(list((self.p.out / "jobs").iterdir()), [])

    def test_fetch_returns_nothing(self):
        out, seen, _ = self.run_base("fetch", resolved=None)
        self.assertEqual(out, "")
        self.assertIn("build-sdk.sh fetch)", seen[2])

    def test_failures(self):
        with self.assertRaises(C.PslError):
            self.run_base(run_rc=1)
        with self.assertRaises(C.PslError):
            self.run_base(base_rc=1)
        with self.assertRaises(C.PslError):
            self.run_base(resolved=None)                      # relock 没写出结果
        with self.assertRaises(C.PslError):
            BL.sdkbase_run(self.p, "build", {}, "f" * 64, PKGS)


def _tar(files):
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, text in files.items():
            raw = text.encode()
            ti = tarfile.TarInfo(name)
            ti.size = len(raw)
            tf.addfile(ti, io.BytesIO(raw))
    return buf.getvalue()


class SdkrootFetchTest(TmpBuilder):
    def test_missing_files_are_fetched_in_the_vm(self):
        calls = []
        inp = {"dbshas": DBS, "pkgset": "p" * 64, "rootfs_sha": "f" * 64, "pkgs": PKGS, "lock": {"entries": []},
               "lock_sha": "l" * 64, "recipe": "r" * 64, "id": "ID"}
        results = iter([([], ["a.pkg.tar.xz"]), ([], ["a.pkg.tar.xz"])])
        with mock.patch.object(BL, "sdkroot_inputs", lambda: inp), \
                mock.patch.object(BL, "_guest_json", lambda p, path: None), \
                mock.patch.object(S, "lock_files", lambda lock: next(results)), \
                mock.patch.object(S, "_common_env", lambda d, s: {"E": 1}), \
                mock.patch.object(BL, "sdkbase_run", side_effect=lambda p, mode, env, sha, pkgs: calls.append(mode) or ""):
            with self.assertRaises(C.PslError) as e:
                BL.sdkroot_build(self.p)
        self.assertEqual(calls, ["fetch"])
        self.assertIn("下载后", str(e.exception))
        self.assertNotIn("Docker", str(e.exception))


class VolMountTest(TmpBuilder):
    def test_vol_spec_and_names(self):
        captured = {}

        def fake_ssh(p, command, **k):
            job = re.search(r"/psl/jobs/(\S+)/spec.sh", command).group(1)
            captured["spec"] = (self.p.jobs / job / "spec.sh").read_text()
            return cp()
        with mock.patch.object(BL, "sdkroot_status", lambda p: {"want": "X", "up_to_date": True}), \
                mock.patch.object(BL, "ssh", fake_ssh):
            BL.sdk_run(["true"], mounts=[("monado-pico-build", "/build", "vol")], caches=False)
            self.assertIn("vol|/var/cache/psl/vol/monado-pico-build|/build|", captured["spec"])
            for bad in ("../x", "a/b", "", ".hidden"):
                with self.assertRaises(C.PslError, msg=bad):
                    BL.sdk_run(["true"], mounts=[(bad, "/build", "vol")], caches=False)

    def test_cli_parses_vol(self):
        seen = {}
        sess = mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *e: False)
        with mock.patch.object(BL, "sdk_run", lambda cmd, **k: seen.update(k) or cp()), \
                mock.patch.object(BL, "_paths", lambda: None), mock.patch.object(BL, "vm_session", lambda *a, **k: sess):
            BL.cmd_sdk_run(SimpleNamespace(volume=["cachevol:/build:vol", "/h/a:/a:ro"], env=[], cmd=["--", "true"],
                                           root=False, net=False, name=None, workdir="/work", no_caches=True,
                                           shm="64m", privileged=False, cpus=None, mem=None))
        self.assertEqual(seen["mounts"], [("cachevol", "/build", "vol"), (Path("/h/a"), "/a", "ro")])

    def test_guest_script(self):
        text = BL.sdkroot_script().read_text(encoding="utf-8")
        self.assertEqual(subprocess.run(["bash", "-n", str(BL.sdkroot_script())]).returncode, 0)
        self.assertIn('if [ "$MODE" = base ]; then', text)
        self.assertIn('[ "$mode" = vol ]', text)
        # build 和 base 两种模式共用同一个底座缓存（按 ext4 sha256）
        self.assertEqual(text.count("ensure_base "), 3)


class MonadoTest(unittest.TestCase):
    def test_select_steps(self):
        self.assertEqual(M.select_steps(), ["build", "tests"])
        self.assertEqual(M.select_steps(sim=True), ["build", "tests", "sim"])
        self.assertEqual(M.select_steps(asan=True, copro=True), ["build", "tests", "asan", "copro"])
        self.assertEqual(M.select_steps(all_=True), list(M.STEPS))
        self.assertIn("service", M.select_steps(all_=True))
        self.assertEqual(M.select_steps(service=True), ["build", "tests", "service"])
        self.assertEqual(M.select_steps(no_build=True, sim=True), ["tests", "sim"])

    def test_inner_script_runs_the_docker_scripts(self):
        text = M.inner_script(["build", "tests", "sim", "service", "asan", "copro"], clean=True)
        for s in ("build.sh", "run-tests.sh", "run-sim.sh", "run-asan.sh", "run-copro-sim.sh"):
            self.assertIn("sh /src/monado-pico/docker/" + s, text)
            self.assertTrue((SWAN_DOCKER / s).is_file(), s)
        # SDK 根里有 lavapipe：sim 步骤连 monado-service 一起跑（和 CI 的 monado-ci.sh sim 相同），service 是合成源的冒烟
        self.assertNotIn("SIM_SERVICE=0", text)
        self.assertIn("sh /src/monado-pico/docker/run-service.sh 6", text)
        self.assertTrue((SWAN_DOCKER / "run-service.sh").is_file())
        self.assertIn("rm -rf /build/out", text)
        # build 失败就停；其它步骤失败只记下
        build = text.index("build.sh")
        self.assertIn("exit \"$r\"", text[build:text.index("run-tests.sh")])
        self.assertEqual(subprocess.run(["sh", "-n"], input=text, text=True).returncode, 0)
        self.assertNotIn("rm -rf /build/out", M.inner_script(["tests"]))
        with self.assertRaises(C.PslError):
            M.inner_script(["nope"])

    def test_mounts_match_docker_run(self):
        with mock.patch.object(C, "WORK", Path("/w")):
            m = M.mounts()
            self.assertEqual(m, [(Path("/w/monado-pico"), "/src/monado-pico", "ro"),
                                 (Path("/w/pico-copro"), "/src/pico-copro", "ro"),
                                 ("monado-pico-build", "/build", "vol")])
            self.assertEqual(M.mounts(Path("/d"))[-1], (Path("/d"), "/ddc", "ro"))
        # docker/run.sh 用的是同名的命名卷
        self.assertIn("monado-pico-build:/build", (SWAN_DOCKER / "run.sh").read_text())

    def test_source_problems_and_ddc(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        with mock.patch.object(C, "WORK", tmp):
            self.assertEqual(len(M.source_problems()), 2)
            (tmp / "monado-pico" / "monado" / "src" / "xrt" / "drivers" / "pico_swan").mkdir(parents=True)
            (tmp / "pico-copro" / "src").mkdir(parents=True)
            self.assertEqual(M.source_problems(), [])
        self.assertIsNone(M.check_ddc(None))
        with self.assertRaises(C.PslError):
            M.check_ddc(str(tmp))
        (tmp / "left.yaml").write_text("x")
        self.assertEqual(M.check_ddc(str(tmp)), tmp.resolve())

    def test_cmd_test_uses_sdk_root(self):
        seen = {}
        sess = mock.MagicMock(__enter__=lambda s: "P", __exit__=lambda s, *e: False)
        with mock.patch.object(M, "source_problems", lambda: []), \
                mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(BL, "run_info", lambda p: {"cpus": 4, "mem": 4096}), \
                mock.patch.object(BL, "sdk_run", lambda cmd, **k: seen.update(k, cmd=cmd) or cp(3)):
            rc = M.cmd_test(SimpleNamespace(sim=True, asan=False, copro=False, all=False, no_build=False, clean=False,
                                            ddc=None, cpus=None, mem=None, jobs=None, service=False))
        self.assertEqual(rc, 3)
        self.assertEqual(seen["cmd"][:2], ["sh", "-c"])
        self.assertIn("run-sim.sh", seen["cmd"][2])
        self.assertEqual(seen["user"], "root")
        self.assertFalse(seen["network"])
        self.assertFalse(seen["caches"])
        self.assertEqual(seen["workdir"], "/build")
        self.assertIn(("monado-pico-build", "/build", "vol"), seen["mounts"])
        self.assertEqual(seen["env"], {"NINJA_JOBS": "2"})        # 4096 MB：-j2，不是按 CPU 的 -j4
        self.assertEqual(seen["p"], "P")

    def test_ninja_jobs(self):
        self.assertEqual(M.ninja_jobs(4, 4096), 2)
        self.assertEqual(M.ninja_jobs(4, 8192), 4)
        self.assertEqual(M.ninja_jobs(8, 1024), 1)
        self.assertEqual(M.ninja_jobs(4, 4096, 3), 3)
        for name in ("build.sh", "rebuild.sh", "run-asan.sh"):
            self.assertIn('${NINJA_JOBS:+-j "$NINJA_JOBS"}', (SWAN_DOCKER / name).read_text(), name)

    def test_cmd_test_refuses_without_sources(self):
        with mock.patch.object(M, "source_problems", lambda: ["没有 Monado 工作树"]), \
                mock.patch.object(BL, "sdk_run", side_effect=AssertionError("不该开虚拟机")):
            with self.assertRaises(C.PslError):
                M.cmd_test(SimpleNamespace(sim=False, asan=False, copro=False, all=False, no_build=False, clean=False,
                                           ddc=None, cpus=None, mem=None, jobs=None))

    def test_cli_and_regress_step(self):
        parser = cli.build_parser()
        a, rest = parser.parse_known_args(["monado", "test", "--sim", "--asan", "--service", "--ddc", "/x"])
        self.assertEqual(rest, [])
        self.assertTrue(a.sim and a.asan and a.service)
        self.assertEqual(a.ddc, "/x")
        self.assertIs(a.func, M.cmd_test)
        step = next(s for s in R.TEST_STEPS if s["name"] == "monado-pico")
        self.assertEqual(step["cmd"][-3:], ["monado", "test", "--sim"])
        self.assertNotIn("--ddc", step["cmd"])                # 不用私有数据
        self.assertTrue(callable(step["pre"]))


class SwanScriptsTest(unittest.TestCase):
    """垫片在 Docker 镜像里仍用 clang，SDK 根里没有 clang 时退到 gcc；Docker 路径的行为不变。"""

    def test_shim_compiler_fallback(self):
        for name in ("run-asan.sh", "run-sim.sh", "run-copro-sim.sh"):
            text = (SWAN_DOCKER / name).read_text(encoding="utf-8")
            self.assertIn("SHIM_CC=${SHIM_CC:-$(command -v clang || echo gcc)}", text, name)
            self.assertNotRegex(text, r"(?m)^clang ", name)
            self.assertIn('"$SHIM_CC" -DTARGET_GLIBC', text, name)
            self.assertEqual(subprocess.run(["sh", "-n", str(SWAN_DOCKER / name)]).returncode, 0, name)

    def test_sim_service_is_optional(self):
        text = (SWAN_DOCKER / "run-sim.sh").read_text(encoding="utf-8")
        self.assertIn('if [ "${SIM_SERVICE:-1}" = 1 ]; then', text)


if __name__ == "__main__":
    unittest.main()
