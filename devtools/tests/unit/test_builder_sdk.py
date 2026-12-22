"""M5.8 的 Builder VM 后端里不用真起虚拟机的部分：sdk_run 的规格文件和挂载翻译、可写挂载的并回、镜像对照、
后端选择（psl sdk / psl repo / psl pkg 的分派）、vm_session 的开关机、命令行注册、客体脚本 sdkroot.sh 的卫生。"""
import os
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

from psl import baserepo as B  # noqa: E402
from psl import builder as BL  # noqa: E402
from psl import cli  # noqa: E402
from psl import common as C  # noqa: E402
from psl import pkg as P  # noqa: E402
from psl import sdk as S  # noqa: E402


def cp(rc=0, out=""):
    return subprocess.CompletedProcess([], rc, out, "")


class TmpWork(unittest.TestCase):
    """WORK 和 Builder VM 目录都放在临时目录里。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.p = BL.Paths(self.tmp / "builder")
        for d in (self.p.jobs, self.p.out):
            d.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)
        patch = mock.patch.object(C, "WORK", self.work)
        patch.start()
        self.addCleanup(patch.stop)


class GuestPathTest(TmpWork):
    def test_under_work_goes_through_9p(self):
        (self.work / "a" / "b").mkdir(parents=True)
        self.assertEqual(BL.guest_path(self.p, self.work / "a" / "b", "j1", 0), "/psl/src/a/b")
        self.assertFalse((self.p.jobs / "j1").exists())

    def test_elsewhere_is_copied_into_jobs(self):
        other = self.tmp / "other"
        other.mkdir()
        (other / "f.txt").write_text("x")
        g = BL.guest_path(self.p, other, "j1", 3)
        self.assertEqual(g, "/psl/jobs/j1/in3")
        self.assertEqual((self.p.jobs / "j1" / "in3" / "f.txt").read_text(), "x")
        single = self.tmp / "single.txt"
        single.write_text("y")
        self.assertEqual(BL.guest_path(self.p, single, "j1", 4), "/psl/jobs/j1/in4")
        self.assertEqual((self.p.jobs / "j1" / "in4").read_text(), "y")


class MergeBackTest(TmpWork):
    def test_replaces_same_names_and_keeps_others(self):
        src, dst = self.tmp / "src", self.tmp / "dst"
        (src / "sub").mkdir(parents=True)
        (src / "new.txt").write_text("new")
        (src / "same.txt").write_text("updated")
        (src / "sub" / "x").write_text("x2")
        os.symlink("new.txt", str(src / "link"))
        (dst / "sub").mkdir(parents=True)
        (dst / "same.txt").write_text("old")
        (dst / "keep.txt").write_text("keep")
        (dst / "sub" / "y").write_text("y")
        BL._merge_back(src, dst)
        self.assertEqual((dst / "new.txt").read_text(), "new")
        self.assertEqual((dst / "same.txt").read_text(), "updated")
        self.assertEqual((dst / "keep.txt").read_text(), "keep")
        self.assertEqual((dst / "sub" / "x").read_text(), "x2")
        self.assertEqual((dst / "sub" / "y").read_text(), "y")
        self.assertTrue((dst / "link").is_symlink())
        self.assertEqual(os.readlink(str(dst / "link")), "new.txt")

    def test_type_changes(self):
        src, dst = self.tmp / "src", self.tmp / "dst"
        (src / "was_dir").parent.mkdir(parents=True)
        (src / "was_dir").write_text("file now")
        (src / "was_file").mkdir()
        (dst / "was_dir").mkdir(parents=True)
        (dst / "was_file").write_text("f")
        BL._merge_back(src, dst)
        self.assertTrue((dst / "was_dir").is_file())
        self.assertTrue((dst / "was_file").is_dir())


class SdkRunTest(TmpWork):
    """sdk_run 写给客体的规格文件和取回结果（ssh 换成假的）。"""

    def run_fake(self, mounts, guest_writes=None, **kw):
        seen = {}

        def fake_ssh(p, command, capture=False, check=True, **k):
            m = re.search(r"run /psl/jobs/(\S+)/spec.sh", command)
            seen["job"] = m.group(1)
            seen["spec"] = (self.p.jobs / m.group(1) / "spec.sh").read_text()
            seen["capture"] = capture
            for rel, text in (guest_writes or {}).items():
                f = self.p.out / "jobs" / m.group(1) / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
            return cp(0, "out")

        stagea = self.work / "stageA" / "cache" / "pkg"
        stagea.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(BL, "vm_session", lambda p=None, *a, **k: mock.MagicMock(__enter__=lambda s: self.p,
                                                                                         __exit__=lambda s, *e: False)), \
                mock.patch.object(BL, "sdkroot_status", lambda p: {"want": "ID1", "up_to_date": True}), \
                mock.patch.object(BL, "ssh", fake_ssh), \
                mock.patch.object(BL, "run_info", lambda p: {"cpus": 4}), \
                mock.patch.object(C, "PKG_CACHE", self.work / "devtools" / "cache" / "pkg"), \
                mock.patch.object(C, "stagea_paths", lambda: {"pkg_cache": stagea}):
            r = BL.sdk_run(["bash", "-c", "echo hi"], mounts=mounts, **kw)
        return r, seen

    def test_spec_and_mount_translation(self):
        src = self.work / "compositor"
        src.mkdir()
        out = self.work / "compositor" / "out" / "repo-new"
        r, seen = self.run_fake([(src, "/work/compositor", "ro"), (out, "/out", "out")],
                                guest_writes={"rw1/pkg.zst": "PKG"}, env={"JOBS": "3"}, user="root")
        spec = seen["spec"]
        self.assertIn("ROOT=/var/cache/psl/sdk/ID1/root", spec)
        self.assertIn("RUN_USER=root", spec)
        self.assertIn("NETWORK=0", spec)
        self.assertIn("ro|/psl/src/compositor|/work/compositor|", spec)
        self.assertIn("'rw||/out|/psl/out/jobs/%s/rw1'" % seen["job"], spec)
        # 包缓存：只读，和 run_in_sdk 的位置相同
        self.assertIn("ro|/psl/src/devtools/cache/pkg|/var/cache/pacman/pkg|", spec)
        self.assertIn("ro|/psl/src/stageA/cache/pkg|/psl/cache/stagea|", spec)
        self.assertIn("MAKEFLAGS=-j4", spec)
        self.assertIn("JOBS=3", spec)
        self.assertIn("CMD=(bash -c 'echo hi')", spec)
        self.assertEqual(r.returncode, 0)
        self.assertEqual((out / "pkg.zst").read_text(), "PKG")
        # 作业目录用完删掉
        self.assertFalse((self.p.jobs / seen["job"]).exists())
        self.assertFalse((self.p.out / "jobs" / seen["job"]).exists())

    def test_rw_prefills_and_no_caches(self):
        res = self.work / "res"
        res.mkdir()
        (res / "job.json").write_text("{}")
        _, seen = self.run_fake([(res, "/psl/result", "rw")], caches=False, network=True)
        self.assertIn("rw|/psl/src/res|/psl/result|", seen["spec"])
        self.assertNotIn("/var/cache/pacman/pkg", seen["spec"])
        self.assertNotIn("MAKEFLAGS", seen["spec"])
        self.assertIn("NETWORK=1", seen["spec"])

    def test_string_command_is_login_shell(self):
        stagea = self.work / "stageA" / "cache" / "pkg"
        stagea.mkdir(parents=True, exist_ok=True)
        captured = {}

        def fake_ssh(p, command, **k):
            job = re.search(r"/psl/jobs/(\S+)/spec.sh", command).group(1)
            captured["spec"] = (self.p.jobs / job / "spec.sh").read_text()
            return cp()
        with mock.patch.object(BL, "vm_session", lambda p=None, *a, **k: mock.MagicMock(__enter__=lambda s: self.p,
                                                                                         __exit__=lambda s, *e: False)), \
                mock.patch.object(BL, "sdkroot_status", lambda p: {"want": "X", "up_to_date": True}), \
                mock.patch.object(BL, "ssh", fake_ssh), mock.patch.object(BL, "run_info", lambda p: {}), \
                mock.patch.object(C, "PKG_CACHE", self.work / "pc"), \
                mock.patch.object(C, "stagea_paths", lambda: {"pkg_cache": stagea}):
            BL.sdk_run("make -C x && echo ok")
        self.assertIn("CMD=(bash -lc 'make -C x && echo ok')", captured["spec"])
        self.assertIn("RUN_USER=psl", captured["spec"])

    def test_bad_mounts_refused(self):
        with self.assertRaises(C.PslError):
            self.run_fake([(self.work, "relative", "ro")])
        with self.assertRaises(C.PslError):
            self.run_fake([(self.work / "missing", "/x", "ro")])
        with self.assertRaises(C.PslError):
            self.run_fake([(self.work, "/x", "rx")])

    def test_builds_sdkroot_when_missing(self):
        built = []
        stagea = self.work / "stageA" / "cache" / "pkg"
        stagea.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(BL, "vm_session", lambda p=None, *a, **k: mock.MagicMock(__enter__=lambda s: self.p,
                                                                                         __exit__=lambda s, *e: False)), \
                mock.patch.object(BL, "sdkroot_status", lambda p: {"want": "NEW", "up_to_date": False}), \
                mock.patch.object(BL, "sdkroot_build", lambda p: built.append(1)), \
                mock.patch.object(BL, "ssh", lambda *a, **k: cp()), mock.patch.object(BL, "run_info", lambda p: {}), \
                mock.patch.object(C, "PKG_CACHE", self.work / "pc"), \
                mock.patch.object(C, "stagea_paths", lambda: {"pkg_cache": stagea}):
            BL.sdk_run(["true"])
        self.assertEqual(built, [1])


class SpecLineTest(unittest.TestCase):
    def test_quoting(self):
        self.assertEqual(BL._spec_line("A", "x y"), "A='x y'\n")
        self.assertEqual(BL._spec_line("L", ["a b", "c'd"]), "L=('a b' 'c'\"'\"'d')\n")
        out = subprocess.run(["bash", "-c", BL._spec_line("L", ["a b", "$HOME", "c'd"]) + 'printf "%s|" "${L[@]}"'],
                             capture_output=True, text=True).stdout
        self.assertEqual(out, "a b|$HOME|c'd|")


class VmSessionTest(unittest.TestCase):
    def setUp(self):
        self.running = False
        self.calls = []

        def start(p, cpus=None, mem=None):
            self.running = True
            self.calls.append("start")

        def stop(p, if_idle=False):
            self.assertTrue(if_idle)
            self.running = False
            self.calls.append("stop")
        for name, fn in (("start", start), ("stop", stop), ("running_pid", lambda p: 1 if self.running else None)):
            patch = mock.patch.object(BL, name, fn)
            patch.start()
            self.addCleanup(patch.stop)
        self.p = mock.MagicMock()

    def test_ctrl_c_while_it_starts(self):
        def start(p, cpus=None, mem=None):
            self.running = True
            raise KeyboardInterrupt
        with mock.patch.object(BL, "start", start), self.assertRaises(KeyboardInterrupt):
            with BL.vm_session(self.p):
                pass
        self.assertEqual((self.calls, self.running), (["stop"], False))

    def test_starts_and_stops_once(self):
        with BL.vm_session(self.p):
            with BL.vm_session(self.p):
                pass
            self.assertTrue(self.running)
        self.assertEqual(self.calls, ["start", "stop"])

    def test_running_vm_is_left_alone(self):
        self.running = True
        with BL.vm_session(self.p):
            pass
        self.assertEqual(self.calls, [])
        self.assertTrue(self.running)

    def test_lazy_starts_on_first_use_and_stops_at_outer_exit(self):
        with BL.vm_session(self.p, lazy=True):
            self.assertEqual(self.calls, [])
            with BL.vm_session(self.p):
                pass
            with BL.vm_session(self.p):
                pass
            self.assertEqual(self.calls, ["start"])
        self.assertEqual(self.calls, ["start", "stop"])

    def test_lazy_without_use_never_starts(self):
        with BL.vm_session(self.p, lazy=True):
            pass
        self.assertEqual(self.calls, [])

    def test_stops_on_error(self):
        with self.assertRaises(RuntimeError):
            with BL.vm_session(self.p):
                raise RuntimeError("x")
        self.assertEqual(self.calls, ["start", "stop"])


class ImageCompareTest(unittest.TestCase):
    TREE_A = ("d\t755\t0\t0\t4096\t1.0\t\t.\n"
              "f\t644\t0\t0\t3\t100.5\t\t./etc/a\n"
              "f\t644\t0\t0\t3\t100.0\t\t./etc/b\n"
              "l\t777\t0\t0\t5\t100.0\tetc/a\t./link\n"
              "f\t755\t0\t0\t9\t100.0\t\t./usr/bin/x\n"
              "f\t644\t0\t0\t1\t100.0\t\t./only-a\n")
    TREE_B = ("d\t755\t0\t0\t4096\t9.0\t\t.\n"
              "f\t644\t0\t0\t3\t200.0\t\t./etc/a\n"
              "f\t600\t0\t0\t3\t100.0\t\t./etc/b\n"
              "l\t777\t0\t0\t5\t100.0\tetc/a\t./link\n"
              "f\t755\t0\t0\t9\t100.0\t\t./usr/bin/x\n"
              "f\t644\t0\t0\t1\t100.0\t\t./only-b\n")

    def test_compare(self):
        a = BL.parse_image_listing(self.TREE_A, "%s  ./etc/a\n%s  ./etc/b\n%s  ./usr/bin/x\n" % ("1" * 64, "2" * 64, "3" * 64),
                                   "./usr/bin/x cap_net_raw=ep\n")
        b = BL.parse_image_listing(self.TREE_B, "%s  ./etc/a\n%s  ./etc/b\n%s  ./usr/bin/x\n" % ("1" * 64, "2" * 64, "4" * 64))
        r = BL.compare_listings(a, b)
        self.assertEqual(r["only_a"], ["./only-a"])
        self.assertEqual(r["only_b"], ["./only-b"])
        self.assertEqual(r["mtime_only"], ["./etc/a"])
        diffs = {c["path"]: c["fields"] for c in r["content"]}
        self.assertEqual(diffs, {"./etc/b": ["mode"], "./usr/bin/x": ["sha256", "cap"]})
        self.assertEqual(r["same"], 2)        # . （目录的 mtime 不算）和 ./link


class BackendTest(unittest.TestCase):
    def test_backend_default_env_and_arg(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PSL_BUILD_BACKEND", None)
            self.assertEqual(S.backend(), "builder")
            os.environ["PSL_BUILD_BACKEND"] = "docker"
            self.assertEqual(S.backend(), "docker")
            self.assertEqual(S.backend("builder"), "builder")
            os.environ["PSL_BUILD_BACKEND"] = "podman"
            with self.assertRaises(C.PslError):
                S.backend()

    def test_use_backend_restores_and_sessions(self):
        entered = []

        class FakeSession:
            def __init__(self, lazy=False):
                entered.append(("init", lazy))

            def __enter__(self):
                entered.append("enter")

            def __exit__(self, *e):
                entered.append("exit")
        self.assertEqual(S.active_backend(), "docker")
        with mock.patch.object(BL, "vm_session", FakeSession):
            with S.use_backend("builder"):
                self.assertEqual(S.active_backend(), "builder")
            self.assertEqual(S.active_backend(), "docker")
            with S.use_backend("docker"):
                self.assertEqual(S.active_backend(), "docker")
        self.assertEqual(entered, [("init", True), "enter", "exit"])

    def test_failed_session_does_not_leak_backend(self):
        class Boom:
            def __init__(self, lazy=False):
                pass

            def __enter__(self):
                raise C.PslError("no vm")
        with mock.patch.object(BL, "vm_session", Boom):
            with self.assertRaises(C.PslError):
                with S.use_backend("builder"):
                    pass
        self.assertEqual(S.active_backend(), "docker")

    def test_dispatch_to_builder(self):
        calls = []
        fake = lambda cmd, **k: (calls.append((cmd, k)), cp(0, "x"))[1]      # noqa: E731
        with mock.patch.object(S, "_active", "builder"), mock.patch.object(BL, "sdk_run", fake):
            P._run_container("script", name="n", mounts=[("/a", "/b", "ro")], env={"A": "1"}, user="psl", network=False)
            B._plain_container(["true"], mounts=[], env={"X": "1"}, capture=True)
        self.assertEqual(calls[0][0], "script")
        self.assertEqual(calls[0][1]["user"], "psl")
        self.assertEqual(calls[0][1]["network"], False)
        self.assertEqual(calls[1][0], ["true"])
        self.assertEqual(calls[1][1]["user"], "root")
        self.assertEqual(calls[1][1]["caches"], False)
        self.assertTrue(calls[1][1]["capture"])

    def test_check_sdk_builds_missing_sdkroot(self):
        built = []
        sess = mock.MagicMock(__enter__=lambda s: "P", __exit__=lambda s, *e: False)
        with mock.patch.object(S, "_active", "builder"), mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(BL, "sdkroot_status", lambda p: {"up_to_date": False}), \
                mock.patch.object(BL, "sdkroot_build", lambda p: built.append(p)), \
                mock.patch.object(S, "status", side_effect=AssertionError("docker 不该被查")):
            B.check_sdk()
        self.assertEqual(built, ["P"])


class CliTest(unittest.TestCase):
    def test_registered(self):
        parser = cli.build_parser()
        args, rest = parser.parse_known_args(["builder", "sdk-run", "--root", "-v", "a:/b:ro", "-e", "X=1", "--shm", "2g",
                                              "--", "bash", "-c", "x"])
        self.assertEqual(rest, [])
        self.assertTrue(args.root)
        self.assertEqual(args.volume, ["a:/b:ro"])
        self.assertEqual(args.cmd[-3:], ["bash", "-c", "x"])
        for argv in (["builder", "compare-image", "a.ext4", "b.ext4"], ["sdk", "build", "--backend", "builder"],
                     ["sdk", "info", "--backend", "docker"], ["repo", "build", "--backend", "builder"],
                     ["repo", "verify", "--rebuild", "--backend", "docker"]):
            a, r = parser.parse_known_args(argv)
            self.assertEqual(r, [], argv)
            self.assertTrue(callable(a.func), argv)

    def test_sdk_run_volume_parsing(self):
        seen = {}

        def fake(cmd, **k):
            seen.update(k, cmd=cmd)
            return cp(7)
        sess = mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *e: False)
        with mock.patch.object(BL, "sdk_run", fake), mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(BL, "_paths", lambda: None):
            rc = BL.cmd_sdk_run(SimpleNamespace(volume=["/h/a:/in/a:ro", "/h/b:/in/b", "/h/c:/out:out"], env=["A=1", "B"],
                                                cmd=["--", "true"], root=True, net=False, name="n", workdir="/work",
                                                no_caches=True, shm="2g", privileged=True, cpus=None, mem=None))
        self.assertEqual(rc, 7)
        self.assertEqual(seen["mounts"], [(Path("/h/a"), "/in/a", "ro"), (Path("/h/b"), "/in/b", "rw"),
                                          (Path("/h/c"), "/out", "out")])
        self.assertEqual(seen["env"], {"A": "1", "B": None})
        self.assertEqual(seen["cmd"], ["true"])
        self.assertEqual(seen["user"], "root")
        self.assertFalse(seen["caches"])
        self.assertTrue(seen["privileged"])


class GuestScriptTest(unittest.TestCase):
    def test_sdkroot_sh(self):
        path = BL.sdkroot_script()
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/bash"))
        self.assertEqual(subprocess.run(["bash", "-n", str(path)]).returncode, 0)
        # macOS 的 bash 3.2 之外这个脚本只在虚拟机里跑，但还是遵守同一条规则：变量后面不紧跟非 ASCII 字符
        self.assertFalse(re.search(r"(?<!\\)\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7f])", text))
        # 构建 SDK 根原样运行 build-sdk.sh；运行时默认没有网络
        self.assertIn("in-container/build-sdk.sh build", text)
        self.assertIn("--net", text)
        self.assertIn("--exclude=./lost+found", text)

    def test_network_gets_its_own_resolv_conf(self):
        """In the root it is a link to a file of systemd-resolved. Written through it, the chroot has no name server and
        the virtual machine's own file is changed."""
        lines = [x.strip() for x in BL.sdkroot_script().read_text(encoding="utf-8").splitlines()]
        line, = [x for x in lines if x.startswith("[") and "/etc/resolv.conf" in x]
        with tempfile.TemporaryDirectory() as d:
            root, own = Path(d, "root"), Path(d, "own")
            (root / "etc").mkdir(parents=True)
            for network, want in ("0", "link"), ("1", "file"):
                own.write_text("the machine's own\n")
                if not (root / "etc/resolv.conf").is_symlink():
                    (root / "etc/resolv.conf").symlink_to(own)
                script = line.replace("cp /etc/resolv.conf", 'cp "$FROM"')
                self.assertNotEqual(script, line)
                Path(d, "from").write_text("nameserver 192.0.2.1\n")
                subprocess.run(["bash", "-euo", "pipefail", "-c", script + "\ntrue"], check=True,
                               env=dict(os.environ, M=str(root), NETWORK=network, FROM=d + "/from"))
                self.assertEqual("link" if (root / "etc/resolv.conf").is_symlink() else "file", want)
                self.assertEqual(own.read_text(), "the machine's own\n")
            self.assertEqual((root / "etc/resolv.conf").read_text(), "nameserver 192.0.2.1\n")

    def test_sdkroot_id_tracks_script(self):
        a = BL.sdkroot_id("1" * 64, "2" * 64)
        self.assertTrue(a.startswith("111111111111-222222222222-"))
        with mock.patch.object(C, "sha256_file", lambda p: "f" * 64):
            self.assertEqual(BL.sdkroot_id("1" * 64, "2" * 64), "111111111111-222222222222-ffffffff")


class InModeAndHostTest(SdkRunTest):
    def test_in_mode_copies_without_copy_back(self):
        key = self.work / "devtools" / "out" / "keys" / "psl_ed25519"
        key.parent.mkdir(parents=True)
        key.write_text("k")
        _, seen = self.run_fake([(key, "/psl/keys/psl_ed25519", "in")], caches=False)
        self.assertIn("rw|/psl/src/devtools/out/keys/psl_ed25519|/psl/keys/psl_ed25519|'", seen["spec"])

    def test_vm_host(self):
        self.assertEqual(BL.vm_host("127.0.0.1"), "10.0.2.2")
        self.assertEqual(BL.vm_host("localhost"), "10.0.2.2")
        self.assertEqual(BL.vm_host("192.168.1.9"), "192.168.1.9")


class GdbBuilderTest(unittest.TestCase):
    def test_builder_view(self):
        from psl import deploy as D
        from psl import emu as E
        from psl import target as T
        native = T.Target(name="emu:x", kind="emu", host="127.0.0.1", port=2252, container_host=E.DOCKER_HOST_ALIAS,
                          container_port=2252, emu="x")
        v = D.builder_view(native)
        self.assertEqual((v.container_host, v.container_port), ("10.0.2.2", 2252))
        self.assertEqual(v.dest(in_container=True), "psl@10.0.2.2")
        self.assertIn("2252", v.ssh_opts(key="/tmp/k", in_container=True))
        docker_emu = T.Target(name="emu:d", kind="emu", host="127.0.0.1", port=2222, container_host="psl-emu-d",
                              container_port=22, emu="d")
        with self.assertRaises(C.PslError):
            D.builder_view(docker_emu)
        ssh = T.Target(name="dev", kind="ssh", host="192.168.1.20", port=22)
        self.assertEqual(D.builder_view(ssh).dest(in_container=True), "psl@192.168.1.20")

    def test_gdb_runs_in_sdk_root(self):
        from psl import deploy as D
        from psl import emu as E
        from psl import target as T
        t = T.Target(name="emu:x", kind="emu", host="127.0.0.1", port=2252, container_host=E.DOCKER_HOST_ALIAS,
                     container_port=2252, emu="x")
        seen = {}

        def fake(cmd, **k):
            seen.update(k, cmd=cmd)
            return cp(0)
        sess = mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *e: False)
        proj = {"root": "/tmp/proj", "name": "app", "deploy_dir": "~/apps/app", "run": "bin/app",
                "run_path": "/tmp/proj/build-psl/install/bin/app", "env": {}}
        with mock.patch.object(BL, "sdk_run", fake), mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(BL, "dev_key_mounts", lambda: [(Path("/k/psl_ed25519"), "/psl/keys/psl_ed25519", "in")]), \
                mock.patch.object(D, "gdb_script", lambda tt, *a, **k: "GDB %s %s" % (tt.dest(in_container=True), tt.container_port)):
            rc = D._gdb_in_builder(t, proj, [], 2345, ["bt"], False, {}, "")
        self.assertEqual(rc, 0)
        self.assertEqual(seen["cmd"], "GDB psl@10.0.2.2 2252")
        self.assertTrue(seen["network"])
        self.assertIn((Path("/tmp/proj"), "/work", "ro"), seen["mounts"])
        self.assertIn((Path("/k/psl_ed25519"), "/psl/keys/psl_ed25519", "in"), seen["mounts"])


class ProjectBuilderTest(unittest.TestCase):
    def test_build_project_uses_sdk_root(self):
        from psl import project as PR
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        root = tmp / "app"
        root.mkdir()
        (root / "psl.json").write_text('{"name": "app"}')
        stale = root / "build-psl" / PR.INSTALL_NEW / "old"
        stale.parent.mkdir(parents=True)
        stale.write_text("stale")
        seen = {}

        def fake(script, **k):
            seen.update(k, script=script)
            self.assertFalse(stale.exists(), "install.new 要在宿主上先删掉")
            d = root / "build-psl" / PR.INSTALL_NEW / "bin"
            d.mkdir(parents=True)
            (d / "app").write_text("#!/bin/sh\n")
            (d / "app").chmod(0o755)
            return cp(0)
        with mock.patch.object(S, "_active", "builder"), mock.patch.object(BL, "sdk_run", fake), \
                mock.patch.object(PR, "local_repo_dir", return_value=tmp / "empty-repo"), \
                mock.patch.object(S, "sdk_image", side_effect=AssertionError("不该查 docker 镜像")):
            proj = PR.build_project(str(root))
        self.assertEqual(seen["mounts"][0], (root.resolve(), "/work", "bind"))
        self.assertTrue(seen["network"])
        self.assertIn("cmake", seen["script"])
        self.assertTrue((Path(proj["install_dir"]) / "bin" / "app").is_file())


class SdkRunCliTest(unittest.TestCase):
    def test_sdk_run_builder(self):
        seen = {}

        def fake(cmd, **k):
            seen.update(k, cmd=cmd)
            return cp(3)
        sess = mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *e: False)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        with mock.patch.object(BL, "sdk_run", fake), mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(BL, "dev_key_mounts", lambda: []):
            rc = S.cmd_run(SimpleNamespace(cmd=["--", "true"], shell=None, env=["A=1"], workdir=str(tmp), root=True,
                                           no_stdin=True, backend="builder"))
        self.assertEqual(rc, 3)
        self.assertEqual(seen["cmd"], ["true"])
        self.assertEqual(seen["mounts"], [(tmp.resolve(), "/work", "bind")])
        self.assertEqual(seen["user"], "root")
        self.assertTrue(seen["network"])
        self.assertTrue(seen["stdin_null"])
        self.assertEqual(seen["env"], {"A": "1"})


class BindTest(SdkRunTest):
    def test_bind_spec(self):
        proj = self.work / "proj"
        proj.mkdir()
        _, seen = self.run_fake([(proj, "/work", "bind")], caches=False)
        self.assertIn("'bind|/psl/src/proj|/work|/psl/out/jobs/%s/rw0'" % seen["job"], seen["spec"])
        self.assertIn("MAP_UID=%d" % os.getuid(), seen["spec"])

    def test_apply_changes(self):
        src, dst = self.tmp / "chg", self.tmp / "dst"
        (dst / "gone_dir" / "x").mkdir(parents=True)
        (dst / "gone.txt").write_text("g")
        (dst / "build" / "old").mkdir(parents=True)
        (dst / "keep.txt").write_text("k")
        (src / "build" / "new").mkdir(parents=True)
        (src / "build" / "new" / "f").write_text("n")
        (src / "changed.txt").write_text("c")
        (src / BL.CHANGES_FILE).write_text('{"deleted": ["gone.txt", "gone_dir"], "opaque": ["build"]}')
        BL.apply_changes(src, dst)
        self.assertFalse((dst / "gone.txt").exists())
        self.assertFalse((dst / "gone_dir").exists())
        self.assertFalse((dst / "build" / "old").exists())
        self.assertEqual((dst / "build" / "new" / "f").read_text(), "n")
        self.assertEqual((dst / "changed.txt").read_text(), "c")
        self.assertEqual((dst / "keep.txt").read_text(), "k")
        self.assertFalse((dst / BL.CHANGES_FILE).exists())

    def test_apply_changes_refuses_escaping_paths(self):
        src, dst = self.tmp / "chg", self.tmp / "dst"
        src.mkdir()
        dst.mkdir()
        (src / BL.CHANGES_FILE).write_text('{"deleted": ["../outside"], "opaque": []}')
        with self.assertRaises(C.PslError):
            BL.apply_changes(src, dst)


if __name__ == "__main__":
    unittest.main()
