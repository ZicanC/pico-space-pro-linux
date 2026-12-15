"""剩下几个直接调用 Docker 的本地工具改成不用 Docker 之后（2026-12-14），不用真起虚拟机和 QEMU 的部分：
psl monado replay（M4 的整链回放，simulator/tests/run.sh 的默认后端）、simulator/tests/in-container.sh 没有 clang 时的
退路、run-qemu.sh 的运行方式、退役的 run-vivian.sh / repeat-vivian.sh / build-monado-pkg.sh 只打印替代命令、
provision 的 lp-crosscheck.sh / qemu-e2e.sh / run-all.sh 默认走 Builder VM 和宿主 QEMU、e2e-qemu.sh 在宿主上运行。"""
import os
import shutil
import stat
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

REPO = ROOT.parent
SIM_TESTS = REPO / "simulator" / "tests"
PROV_TESTS = ROOT / "provision" / "tests"
HAVE_BASH = shutil.which("bash") is not None


def cp(rc=0, out=""):
    return subprocess.CompletedProcess([], rc, out, "")


def docker_stub(tmp: Path) -> Path:
    """和 psl regress --no-docker 相同的替身：记下调用，按“没装 Docker”失败。返回放替身的目录。"""
    d = tmp / "no-docker-bin"
    d.mkdir()
    f = d / "docker"
    f.write_text('#!/bin/sh\necho "docker $*" >> "$PSL_DOCKER_LOG"\nexit 127\n')
    f.chmod(0o755)
    return d


class MonadoReplayTest(unittest.TestCase):
    def test_mounts_match_docker_run(self):
        with mock.patch.object(C, "WORK", Path("/w")):
            self.assertEqual(M.replay_mounts(), [(Path("/w"), "/src", "ro"), ("monado-pico-build", "/build", "vol"),
                                                 (Path("/w/simulator/out"), "/out", "bind")])

    def test_script(self):
        plain = M.replay_script()
        self.assertIn("exec sh /src/simulator/tests/in-container.sh", plain)
        self.assertNotIn("rebuild.sh", plain)
        self.assertIn("exit 3", plain)                       # 没有编好的 Monado：不跑，说明先 psl monado test
        built = M.replay_script(build=True)
        self.assertIn("docker/rebuild.sh all", built)
        self.assertIn("docker/build.sh", built)              # 还没配置过就完整构建
        self.assertLess(built.index("rebuild.sh"), built.index("in-container.sh"))
        for text in (plain, built):
            self.assertEqual(subprocess.run(["sh", "-n"], input=text, text=True).returncode, 0)

    def test_env_passthrough(self):
        env = M.replay_env(2, {"SCENARIO": "/src/simulator/scenarios/quick-grab.json", "FRAMES": "", "HOME": "/x",
                               "REALTIME_LOOP": "3"})
        self.assertEqual(env, {"NINJA_JOBS": "2", "SCENARIO": "/src/simulator/scenarios/quick-grab.json",
                               "REALTIME_LOOP": "3"})

    def test_cmd_replay_uses_sdk_root(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        (tmp / "simulator" / "tests").mkdir(parents=True)
        (tmp / "simulator" / "tests" / "in-container.sh").write_text("#!/bin/sh\n")
        seen = {}
        sess = mock.MagicMock(__enter__=lambda s: "P", __exit__=lambda s, *e: False)
        with mock.patch.object(C, "WORK", tmp), mock.patch.object(M, "source_problems", lambda: []), \
                mock.patch.object(BL, "vm_session", lambda *a, **k: sess), \
                mock.patch.object(BL, "run_info", lambda p: {"cpus": 4, "mem": 4096}), \
                mock.patch.object(BL, "sdk_run", lambda cmd, **k: seen.update(k, cmd=cmd) or cp(0)):
            rc = M.cmd_replay(SimpleNamespace(build=True, jobs=None, cpus=None, mem=None))
        self.assertEqual(rc, 0)
        self.assertTrue((tmp / "simulator" / "out").is_dir())
        self.assertEqual(seen["cmd"][:2], ["sh", "-c"])
        self.assertIn("rebuild.sh all", seen["cmd"][2])
        self.assertEqual(seen["user"], "root")
        self.assertFalse(seen["network"])
        self.assertIn((tmp / "simulator" / "out", "/out", "bind"), seen["mounts"])
        self.assertEqual(seen["env"]["NINJA_JOBS"], "2")

    def test_cmd_replay_refuses_without_sources(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        with mock.patch.object(C, "WORK", tmp), mock.patch.object(M, "source_problems", lambda: []), \
                mock.patch.object(BL, "sdk_run", side_effect=AssertionError("不该开虚拟机")):
            with self.assertRaises(C.PslError):
                M.cmd_replay(SimpleNamespace(build=False, jobs=None, cpus=None, mem=None))

    def test_cli(self):
        a, rest = cli.build_parser().parse_known_args(["monado", "replay", "--build"])
        self.assertEqual(rest, [])
        self.assertTrue(a.build)
        self.assertIs(a.func, M.cmd_replay)

    def test_bind_mode_is_accepted_by_sdk_run(self):
        # replay 的 /out 用 bind：sdk_run 认这个模式（删除的东西也改回宿主目录）
        self.assertIn('"bind"', Path(BL.__file__).read_text(encoding="utf-8"))

    def test_sdk_root_has_lavapipe_from_stagea(self):
        # psl monado test --sim / --service 和 psl test all 的 monado-pico 一步在 SDK 根里运行 monado-service，要
        # Vulkan 驱动。SDK 自己的 packages.txt 不装 vulkan-swrast（lavapipe），它来自 SDK 根底下的阶段 A rootfs。
        # 阶段 A 去掉 vulkan-swrast 时这里会失败：那时要把它加进 devtools/sdk/packages.txt（重新 relock）。
        # 源码检出里是 stages/stageA，构建副本里是 stageA
        rootfs = next((d for d in (REPO / "stages" / "stageA" / "rootfs", REPO / "stageA" / "rootfs") if d.is_dir()),
                      REPO / "stages" / "stageA" / "rootfs")
        names = [ln.split("#", 1)[0].strip() for ln in (rootfs / "packages.txt").read_text(encoding="utf-8").splitlines()]
        sdk = [ln.split("#", 1)[0].strip()
               for ln in (REPO / "devtools" / "sdk" / "packages.txt").read_text(encoding="utf-8").splitlines()]
        if "vulkan-swrast" not in sdk:
            self.assertIn("vulkan-swrast", names, "SDK 根的 monado-service 冒烟靠阶段 A rootfs 里的 lavapipe")
            lock = (rootfs / "packages.lock").read_text(encoding="utf-8").splitlines()
            self.assertTrue(any(ln.split()[1:2] == ["vulkan-swrast"] for ln in lock if ln.strip()),
                            "阶段 A 的 packages.lock 里没有 vulkan-swrast")
        self.assertIn("run-service.sh 6", Path(M.__file__).read_text(encoding="utf-8"))


class SimulatorScriptsTest(unittest.TestCase):
    def test_in_container_without_clang(self):
        text = (SIM_TESTS / "in-container.sh").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^\s*clang ")             # 每处 clang 都可以换成别的编译器
        self.assertIn("SHIM_CC=${SHIM_CC:-$(command -v clang || echo gcc)}", text)
        self.assertIn("ALT_CC=gcc; ALT_OPT=-O0", text)
        self.assertIn('replay "$OUT/rec" "$OUT/run-$ALT"', text)
        self.assertIn('$PSL compare "$OUT/run1" "$OUT/run-$ALT"', text)
        self.assertEqual(subprocess.run(["sh", "-n", str(SIM_TESTS / "in-container.sh")]).returncode, 0)

    def test_prepare_without_clang(self):
        text = (SIM_TESTS / "qemu" / "prepare-in-container.sh").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^clang ")
        self.assertIn('"$SHIM_CC" -DTARGET_GLIBC', text)

    def test_run_sh_runners(self):
        text = (SIM_TESTS / "run.sh").read_text(encoding="utf-8")
        self.assertIn('RUNNER="${PSL_SIM_RUNNER:-builder}"', text)
        self.assertIn('monado replay "$@"', text)
        self.assertEqual(subprocess.run(["sh", "-n", str(SIM_TESTS / "run.sh")]).returncode, 0)

    def test_run_qemu_runners(self):
        text = (SIM_TESTS / "qemu" / "run-qemu.sh").read_text(encoding="utf-8")
        self.assertIn('RUNNER="${PSL_SIM_RUNNER:-builder}"', text)
        builder = text[text.index('if [ "$RUNNER" = builder ]; then\n  # 挂载点'):text.index("else\n  docker run")]
        self.assertNotIn("docker", builder)
        self.assertIn("sdkrun --name psl-sim-prepare", builder)
        self.assertIn("--privileged", builder)                # native-ref.sh 要挂 loop
        # tee 写的 prepare.log / native.log 在 $OUT 里：$OUT 不能整个 rw 挂进去（结束时旧副本会盖掉日志）
        self.assertNotIn('"$OUT:/out:rw"', builder)
        self.assertIn('-v "$OUT:/out:out"', builder)
        self.assertIn('-v "$OUT/share:/out/share:ro"', builder)
        self.assertIn('-v "$OUT/native:/out/native:out"', builder)
        self.assertIn('--qmp "/tmp/psl-sim-$$.sock"', text)
        orch = (SIM_TESTS / "qemu" / "orchestrate.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("PSL_QEMU")', orch)
        self.assertIn('choices=("tcg", "hvf")', orch)

    @unittest.skipUnless(HAVE_BASH, "没有 bash")
    def test_retired_scripts_only_point_to_psl(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        log = tmp / "docker.log"
        env = dict(os.environ, PATH="%s:%s" % (docker_stub(tmp), os.environ.get("PATH", "")), PSL_DOCKER_LOG=str(log))
        env.pop("PSL_SIM_RUNNER", None)
        for name, want in (("run-vivian.sh", "psl simtest --backend vivian-qemu"),
                           ("repeat-vivian.sh", "psl simtest --backend vivian-qemu"),
                           ("build-monado-pkg.sh", "psl build system --only compositor-pkgs")):
            r = subprocess.run(["bash", str(SIM_TESTS / "qemu" / name)], env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, name)
            self.assertIn(want, r.stderr, name)
            self.assertIn("PSL_SIM_RUNNER=docker", r.stderr, name)
        self.assertFalse(log.exists() and log.read_text().strip(), "退役的脚本调用了 docker")

    @unittest.skipUnless(HAVE_BASH, "没有 bash")
    def test_bad_runner_is_refused(self):
        env = dict(os.environ, PSL_SIM_RUNNER="podman")
        for script in (SIM_TESTS / "run.sh",):
            r = subprocess.run(["sh", str(script)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               timeout=60)
            self.assertEqual(r.returncode, 2, script)


class ProvisionScriptsTest(unittest.TestCase):
    def test_lp_crosscheck_default_is_builder(self):
        text = (PROV_TESTS / "lp-crosscheck.sh").read_text(encoding="utf-8")
        self.assertIn(': "${PSL_PROVISION_RUNNER:=builder}"', text)
        builder = text[text.index("  builder)"):text.index("  docker)")]
        self.assertIn("builder sdk-run", builder)
        self.assertNotIn("docker ", builder)
        self.assertEqual(subprocess.run(["bash", "-n", str(PROV_TESTS / "lp-crosscheck.sh")]).returncode, 0)

    def test_qemu_e2e_docker_only_when_asked(self):
        text = (PROV_TESTS / "qemu-e2e.sh").read_text(encoding="utf-8")
        self.assertIn(': "${PSL_PROVISION_RUNNER:=builder}"', text)
        # 每个 docker run 都在 PSL_PROVISION_RUNNER = docker 的分支里
        for line_no, line in enumerate(text.splitlines()):
            if line.strip().startswith("docker run"):
                before = "\n".join(text.splitlines()[max(0, line_no - 3):line_no])
                self.assertIn('"$PSL_PROVISION_RUNNER" = docker', before, line)
        self.assertIn("sdkrun --name provision-e2e-mkimages", text)
        self.assertIn('E2E_W="$WORK/boot"', text)
        self.assertEqual(subprocess.run(["bash", "-n", str(PROV_TESTS / "qemu-e2e.sh")]).returncode, 0)

    def test_run_all_no_docker_flag(self):
        text = (PROV_TESTS / "run-all.sh").read_text(encoding="utf-8")
        self.assertIn('[ "$NO_DOCKER" = 1 ] && [ "$PSL_PROVISION_RUNNER" = docker ] && SKIP_DOCKER=1', text)
        self.assertEqual(subprocess.run(["bash", "-n", str(PROV_TESTS / "run-all.sh")]).returncode, 0)

    @unittest.skipUnless(HAVE_BASH and shutil.which("perl"), "没有 bash 或 perl")
    def test_e2e_qemu_runs_on_the_host(self):
        """e2e-qemu.sh 在宿主上：路径、QEMU、timeout 由环境变量给；串口日志去掉控制字符；喂输入的进程跟着结束。"""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), ignore_errors=True)
        w, logs = tmp / "w", tmp / "logs"
        w.mkdir()
        logs.mkdir()
        (w / "input").write_text("echo hi\n")
        qemu = tmp / "fake-qemu"
        qemu.write_text("#!/bin/sh\n"
                        "if [ \"$1\" = --version ]; then echo 'QEMU emulator version 0.0'; exit 0; fi\n"
                        "echo \"$*\" > \"$ARGS_OUT\"\n"
                        "printf 'boot\\r\\n\\033]0;title\\007[root@psl ~]# \\n'\n"
                        "read line; echo \"got: $line\"; exit 0\n")
        qemu.chmod(qemu.stat().st_mode | stat.S_IEXEC)
        tmo = shutil.which("timeout") or shutil.which("gtimeout")
        if not tmo:
            tmo = str(tmp / "timeout")
            Path(tmo).write_text("#!/bin/sh\nshift\nexec \"$@\"\n")
            Path(tmo).chmod(0o755)
        env = dict(os.environ, E2E_W=str(w), E2E_LOGS=str(logs), E2E_QEMU=str(qemu), E2E_TIMEOUT=tmo,
                   ARGS_OUT=str(tmp / "args"))
        r = subprocess.run(["bash", str(PROV_TESTS / "in-container" / "e2e-qemu.sh"), "t.serial.log", "60",
                            "console=ttyAMA0", r"\[root@[^]]*\]# "], env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = (logs / "t.serial.log").read_text()
        self.assertIn("got: echo hi", log)
        self.assertNotIn("\033", log)
        self.assertNotIn("\r", log)
        args = (tmp / "args").read_text()
        self.assertIn("-kernel %s/Image" % w, args)
        self.assertIn("file=%s/disk.img" % w, args)
        self.assertIn("tcg,thread=multi", args)


if __name__ == "__main__":
    unittest.main()
