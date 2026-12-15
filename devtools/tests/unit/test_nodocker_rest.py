"""最后一批直接调用 Docker 的本地工具（2026-12-14）：不用真起虚拟机、QEMU 和容器的部分。

- 阶段 B 的旧脚本（按 Docker 卷 / psl-stageb-base 容器做的研究和 QEMU 脚本）：没选 Docker 时只打印原生的对应、退出码 2，
  docker 一次也不调用；PSL_STAGEB_RUNNER=docker 时照旧调用；Builder VM 里 builder-env.sh 的替身不受影响
- base/tests 的 sdkctr.sh（Builder VM 的 SDK 根 / docker 两种运行方式）、image-boot.sh 不再问 docker
- psl builder sdk-run 的 -v …:bind、中断时停掉虚拟机里的作业
- local 的 run-runtime-check.py、pkgs/tests/build-semantics.sh、compositor / desktop 的 relock.sh、
  base/image/build-image.sh、hybris 的 run-qemu-test.sh 默认不用 Docker
"""
import json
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

from psl import builder as BL  # noqa: E402
from psl import common as C  # noqa: E402

REPO = ROOT.parent
# 源码检出里是 stages/stageB、stages/hybris，构建副本（tools/workspace.py）里是 stageb-qemu、hybris
STAGEB = next((d for d in (REPO / "stages" / "stageB", REPO / "stageb-qemu") if d.is_dir()), REPO / "stages" / "stageB")
HYBRIS = next((d for d in (REPO / "stages" / "hybris", REPO / "hybris") if d.is_dir()), REPO / "stages" / "hybris")
CI_STAGEB = REPO / ".github" / "scripts" / "stageb-ci.sh"      # 构建副本里没有 .github
HAVE_BASH = shutil.which("bash") is not None


def cp(rc=0, out=""):
    return subprocess.CompletedProcess([], rc, out, "")


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-test-nodocker-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        d = self.tmp / "no-docker-bin"
        d.mkdir()
        (d / "docker").write_text('#!/bin/sh\necho "docker $*" >> "$PSL_DOCKER_LOG"\nexit 127\n')
        (d / "docker").chmod(0o755)
        self.dlog = self.tmp / "docker.log"
        env = {k: v for k, v in os.environ.items() if k not in ("PSL_STAGEB_RUNNER", "PSL_BUILD_BACKEND")}
        env.update(PATH="%s%s%s" % (d, os.pathsep, os.environ.get("PATH", "")), PSL_DOCKER_LOG=str(self.dlog),
                   DOCKER_HOST="unix:///nonexistent/psl-no-docker.sock",
                   # env.sh 建这三个目录：放到临时目录里，不碰源码树
                   CACHE_DIR=str(self.tmp / "cache"), OUT_DIR=str(self.tmp / "out"), LOG_DIR=str(self.tmp / "logs"),
                   PSL_WORK=str(self.tmp / "work"), DOCKER_CONFIG=str(self.tmp / "dockercfg"))
        self.env = env

    def docker_calls(self):
        return self.dlog.read_text().splitlines() if self.dlog.exists() else []

    def run_sh(self, script, *args, env=None, cwd=None):
        return subprocess.run(["bash", str(script), *args], env=env or self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=120, cwd=str(cwd or STAGEB))


@unittest.skipUnless(HAVE_BASH, "没有 bash")
class StageBGateTest(Tmp):
    LEGACY = (("qemu/build-qemu.sh", (), "build-qemu-macos.py"),
              ("qemu/run-qemu.sh", (), "out/macos/qemu-system-aarch64"),
              ("qemu/test/run-all.sh", ("pfx",), "run-native.py pfx"),
              ("stock/dts/test/boot-test.sh", (), "run-native.py"),
              ("stock/dts/test/qemu-version-compare.sh", (), "dumpdtb=pin.dtb"),
              ("stock/modbuild/setup-ack.sh", (), "PSL_STAGEB_RUNNER=docker"),
              ("run-all.sh", (), "psl build system"))

    def test_legacy_scripts_only_point_to_native(self):
        for rel, args, want in self.LEGACY:
            r = self.run_sh(STAGEB / rel, *args)
            self.assertEqual(r.returncode, 2, (rel, r.stderr[-500:]))
            self.assertIn(want, r.stderr, rel)
            self.assertIn("PSL_STAGEB_RUNNER=docker bash %s" % rel, r.stderr, rel)
        self.assertEqual(self.docker_calls(), [], "没选 Docker 却调用了 docker")

    # drun / docker 在 $(...) 或管道里的脚本：那里的 exit 2 只结束子 shell，所以开头就拦，干净地以 2 退出
    SUBSHELL_USERS = (("qemu/test/smoke-test.sh", ("qtest",), {}),
                      ("qemu/test/svc-unit/run.sh", (), {}),
                      ("initramfs/test/run-tests.sh", ("repro",), {}),
                      ("stock/dts/test/qemu-dtb-override-test.sh", (), {}),
                      ("stock/boot/06-modsig.sh", (), {}),
                      ("stock/modbuild/abi-check.sh", (), {}),
                      ("qemu/test/p3/model-version.sh", (), {"QEMU_VOLUME": "psl-stageb-qemu"}))

    def test_subshell_drun_users_gate_up_front(self):
        for rel, args, extra in self.SUBSHELL_USERS:
            r = self.run_sh(STAGEB / rel, *args, env=dict(self.env, **extra))
            self.assertEqual(r.returncode, 2, (rel, r.stderr[-500:]))
            self.assertIn("PSL_STAGEB_RUNNER=docker bash %s" % rel, r.stderr, rel)
            self.assertTrue(r.stderr.startswith("%s：这一步要 Docker" % Path(rel).name), (rel, r.stderr[:300]))  # 之前没有别的报错
        self.assertEqual(self.docker_calls(), [], "没选 Docker 却调用了 docker")

    def test_svc_unit_has_no_native_counterpart(self):
        r = self.run_sh(STAGEB / "qemu/test/run-all.sh", "pfx")
        self.assertIn("tools-selftest/selftest.py", r.stderr)
        self.assertIn("svc-unit（SERVICES，ASan + UBSan）没有不用 Docker 的版本", r.stderr)
        self.assertEqual(self.docker_calls(), [])

    def test_message_survives_redirected_stderr(self):
        """调用处把 docker 的 stderr 扔掉（docker volume inspect … >/dev/null 2>&1）时提示也要看得到：写 fd 19。"""
        script = self.tmp / "probe.sh"
        script.write_text('source "%s/env.sh"\ndocker volume inspect x >/dev/null 2>&1 || echo "not reached"\n' % STAGEB)
        r = self.run_sh(script)
        self.assertEqual(r.returncode, 2)
        self.assertIn("PSL_STAGEB_RUNNER=docker", r.stderr)
        self.assertNotIn("not reached", r.stdout)
        self.assertEqual(self.docker_calls(), [])

    def test_explicit_docker_still_runs(self):
        for extra in ({"PSL_STAGEB_RUNNER": "docker"}, {"PSL_BUILD_BACKEND": "docker"}):
            self.dlog.unlink(missing_ok=True)
            r = self.run_sh(STAGEB / "stock/dts/test/qemu-version-compare.sh", env=dict(self.env, **extra))
            self.assertNotEqual(r.returncode, 0)            # 替身说“没装 Docker”
            self.assertEqual(self.docker_calls()[:1], ["docker volume inspect psl-stageb-qemu"], extra)

    def test_help_and_list_are_not_gated(self):
        r = self.run_sh(STAGEB / "run-all.sh", "--help")
        self.assertEqual(r.returncode, 0, r.stderr[-300:])
        self.assertEqual(self.docker_calls(), [])

    def test_builder_env_keeps_its_stand_ins(self):
        script = self.tmp / "probe.sh"
        script.write_text('source "%s/scripts/builder-env.sh"\ndocker volume inspect x && echo stand-in-ok\n'
                          'ensure_base_image && echo base-ok\n' % STAGEB)
        r = self.run_sh(script)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stand-in-ok", r.stdout)
        self.assertIn("base-ok", r.stdout)
        self.assertEqual(self.docker_calls(), [])

    def test_docker_image_scripts_opt_in_themselves(self):
        # 对象就是 Docker 镜像的脚本（psl-emu-vivian-qemu）：运行它们本身就是选 Docker
        for name in ("build-emu-qemu.sh", "compare-emu-qemu.sh", "verify-emu-qemu.sh"):
            text = (STAGEB / "docker" / name).read_text(encoding="utf-8")
            self.assertLess(text.index("export PSL_STAGEB_RUNNER=docker"), text.index('source "$HERE/../env.sh"'), name)

    def test_ci_selects_docker(self):
        if not CI_STAGEB.is_file():
            self.skipTest("构建副本里没有 .github")
        text = CI_STAGEB.read_text(encoding="utf-8")
        self.assertIn("export PSL_STAGEB_RUNNER=docker", text)

    def test_qtest_points_to_run_native(self):
        if os.path.exists("/qemu-build/install/bin"):
            self.skipTest("这台机器上有 /qemu-build（容器里）")
        r = subprocess.run([sys.executable, str(STAGEB / "qemu/test/qtest-skel.py")], env=self.env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("run-native.py", r.stderr)
        self.assertEqual(self.docker_calls(), [])

    def test_make_virt_dtb_native_pinned(self):
        text = (STAGEB / "stock/dts/make-virt-dtb.sh").read_text(encoding="utf-8")
        self.assertIn("NATIVE_PINNED=$STAGEB_DIR/out/macos/qemu-system-aarch64", text)
        self.assertIn("! stageb_docker_ok", text)
        self.assertIn("CPP=(cc -E)", text)                  # macOS 的 /usr/bin/cpp 不认 -x assembler-with-cpp
        self.assertNotIn("stat -c", text)
        self.assertLess(text.index("stageb_docker_gate"), text.index("drun "))


@unittest.skipUnless(HAVE_BASH, "没有 bash")
class SdkctrTest(Tmp):
    def fake_psl(self):
        f = self.tmp / "fake-psl"
        f.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        return f

    def run_sdkctr(self, backend, *args):
        script = self.tmp / "probe.sh"
        script.write_text('cd "%s"\nSDKCTR_PSL="%s"\n. base/tests/sdkctr.sh\necho "DESC $(sdkctr_desc)"\nsdkctr "$@"\n'
                          % (ROOT, self.fake_psl()))
        env = dict(self.env)
        if backend:
            env["PSL_BUILD_BACKEND"] = backend
        return self.run_sh(script, *args, env=env, cwd=ROOT)

    def test_builder_translates_mounts(self):
        r = self.run_sdkctr(None, "--root", "-v", "/a:/t/a:ro", "-v", "/b:/t/b", "--", "bash", "/t/x.sh", "arg")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Builder VM 的 SDK 根", r.stdout)
        argv = json.loads(r.stdout.splitlines()[-1])
        self.assertEqual(argv, ["builder", "sdk-run", "--no-caches", "-w", "/", "-v", "/a:/t/a:ro", "-v", "/b:/t/b:bind",
                                "--root", "--", "bash", "/t/x.sh", "arg"])
        self.assertEqual(self.docker_calls(), [])

    def test_docker_backend(self):
        r = self.run_sdkctr("docker", "-v", "/a:/t/a:ro", "--", "true")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.docker_calls(), ["docker run --rm --init --pull never --platform linux/arm64 --network none "
                                               "-v /a:/t/a:ro psl-sdk:latest true"])

    def test_bad_backend(self):
        r = self.run_sdkctr("podman", "--", "true")
        self.assertEqual(r.returncode, 2)

    def test_base_tests_use_it(self):
        for name in ("repro-check.sh", "install-check.sh", "linux-fixture-check.sh"):
            text = (ROOT / "base" / "tests" / name).read_text(encoding="utf-8")
            self.assertIn(". base/tests/sdkctr.sh", text, name)
            self.assertNotRegex(text, r"(?m)^\s*(if )?docker run", name)
            self.assertIn("sdkctr_vm_end", text, name)
        boot = (ROOT / "base" / "tests" / "image-boot.sh").read_text(encoding="utf-8")
        self.assertNotIn("docker ps", boot)
        self.assertIn("./bin/psl emu list", boot)


class SdkRunTest(unittest.TestCase):
    def test_cli_accepts_bind(self):
        seen = {}
        sess = mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *e: False)
        with mock.patch.object(BL, "sdk_run", lambda cmd, **k: seen.update(k) or cp()), \
                mock.patch.object(BL, "_paths", lambda: None), mock.patch.object(BL, "vm_session", lambda *a, **k: sess):
            BL.cmd_sdk_run(SimpleNamespace(volume=["/h/c:/cache:bind", "/h/o:/out:out", "/h/r:/r"], env=[],
                                           cmd=["--", "true"], root=True, net=True, name=None, workdir="/",
                                           no_caches=True, shm="64m", privileged=True, cpus=None, mem=None))
        self.assertEqual(seen["mounts"], [(Path("/h/c"), "/cache", "bind"), (Path("/h/o"), "/out", "out"),
                                          (Path("/h/r"), "/r", "rw")])
        self.assertTrue(seen["network"])

    def test_kill_job_script(self):
        s = BL.kill_job_script("20261214-x-psl-pkg-slow-1-1")
        self.assertIn("pgrep -f /psl/jobs/20261214-x-psl-pkg-slow-1-1/spec.sh", s)
        self.assertIn("= unshare ]", s)                     # 只杀 unshare（带 --kill-child），PID 命名空间跟着结束
        self.assertIn("kill -KILL", s)
        self.assertEqual(subprocess.run(["bash", "-n"], input=s, text=True).returncode, 0)

    def test_interrupt_kills_the_vm_job(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), True)
        p = BL.Paths(tmp / "builder")
        for d in (p.jobs, p.out):
            d.mkdir(parents=True)
        calls = []

        def fake_ssh(paths, command, **k):
            calls.append(command)
            if len(calls) == 1:
                raise KeyboardInterrupt
            return cp(0, "4242\n")
        with mock.patch.object(BL, "ssh", fake_ssh), mock.patch.object(C, "WORK", tmp), \
                mock.patch.object(C, "warn", lambda *a, **k: None):
            with self.assertRaises(KeyboardInterrupt):
                BL._run_in_root(p, "/root", ["sleep", "300"], name="psl-pkg-slow-1", mounts=[], env={}, user="psl",
                                network=False, capture=False, workdir="/", caches=False, shm="64m", check=False,
                                privileged=False)
        self.assertEqual(len(calls), 2)
        job = re.search(r"/psl/jobs/(\S+)/spec.sh", calls[0]).group(1)
        self.assertIn("pgrep -f /psl/jobs/%s/spec.sh" % job, calls[1])
        self.assertEqual(list(p.jobs.iterdir()), [])        # 作业目录照样收拾


class RuntimeCheckTest(unittest.TestCase):
    def load(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("rrc", ROOT / "local" / "pkgs" / "tests" / "run-runtime-check.py")
        if not spec.loader or not (ROOT / "local" / "pkgs" / "tests" / "run-runtime-check.py").exists():
            self.skipTest("没有 local/")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_builder_by_default(self):
        m = self.load()
        seen = {}
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(m.pkg, "repo_db", lambda: Path("/x/psl-local.db")), \
                mock.patch.object(m.pkg, "repo_dir", lambda: Path("/x")), \
                mock.patch.object(BL, "sdk_run", lambda cmd, **k: seen.update(k, cmd=cmd) or cp()), \
                mock.patch.object(m.sdk, "run_in_sdk", mock.Mock(side_effect=AssertionError("不该用 docker"))):
            os.environ.pop("PSL_BUILD_BACKEND", None)
            self.assertEqual(m.main(), 0)
        self.assertTrue(seen["network"])
        self.assertEqual(seen["user"], "psl")
        self.assertIn("/run/systemd/container", seen["cmd"][2])     # 在 Builder VM 里装成容器：安装脚本不当它是模拟器
        self.assertIn(("/x", "/psl/repo", "ro"), [(str(a), b, c) for a, b, c in seen["mounts"]])

    def test_docker_when_asked(self):
        m = self.load()
        with mock.patch.dict(os.environ, {"PSL_BUILD_BACKEND": "docker"}), \
                mock.patch.object(m.pkg, "repo_db", lambda: Path("/x/psl-local.db")), \
                mock.patch.object(m.pkg, "repo_dir", lambda: Path("/x")), \
                mock.patch.object(BL, "sdk_run", mock.Mock(side_effect=AssertionError("选了 docker"))), \
                mock.patch.object(m.sdk, "run_in_sdk", lambda cmd, **k: cp(3)):
            self.assertEqual(m.main(), 3)


class ScriptTextTest(unittest.TestCase):
    """只在 Docker 分支里调用 docker 的脚本：每个 docker run 前面几行里有 PSL_BUILD_BACKEND / RUNNER = docker 的判断。"""

    def docker_only_in_branch(self, path, guard):
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if re.match(r"\s*(docker run|docker image inspect|toolsrun|ensure_tools_image)\b", line):
                before = "\n".join(lines[max(0, i - 12):i + 1])
                self.assertIn(guard, before, "%s:%d %s" % (path.name, i + 1, line))
        self.assertEqual(subprocess.run(["bash", "-n", str(path)]).returncode, 0, path)

    def test_relock(self):
        for d in ("compositor", "desktop"):
            p = REPO / d / "rootfs" / "relock.sh"
            self.docker_only_in_branch(p, '"$PSL_BUILD_BACKEND" = docker')
            text = p.read_text(encoding="utf-8")
            self.assertIn("builder_run --root --privileged --net", text)
            self.assertIn('-v "$CACHE_DIR:/cache:bind"', text)

    def test_build_image(self):
        p = ROOT / "base" / "image" / "build-image.sh"
        text = p.read_text(encoding="utf-8")
        self.assertIn("BACKEND=${PSL_BUILD_BACKEND:-builder}", text)
        self.assertIn("stageA/builder/job.sh alarm", text)
        self.assertIn("--out-local /out", text)
        self.assertEqual(subprocess.run(["bash", "-n", str(p)]).returncode, 0)

    def test_build_semantics(self):
        p = ROOT / "pkgs" / "tests" / "build-semantics.sh"
        text = p.read_text(encoding="utf-8")
        self.assertIn("BACKEND=${PSL_BUILD_BACKEND:-builder}", text)
        self.assertIn("running_slow", text)
        body = text[text.index("running_slow() {"):text.index("echo \"python:")]
        self.assertIn('[ "$BACKEND" = docker ]', body)
        self.assertNotIn("docker ps --format", text.replace(body, ""))
        self.assertEqual(subprocess.run(["bash", "-n", str(p)]).returncode, 0)

    def test_hybris_qemu(self):
        p = HYBRIS / "qemu" / "run-qemu-test.sh"
        self.docker_only_in_branch(p, '"$RUNNER" = docker')
        text = p.read_text(encoding="utf-8")
        self.assertIn("RUNNER=${PSL_HYBRIS_RUNNER:-builder}", text)
        self.assertIn("builder sdk-run --root --no-caches --name psl-hybris-initrd", text)
        self.assertIn('"$TIMEOUT_BIN" -k 10 "$TIMEOUT" "$QEMU_BIN" "${ARGS[@]}"', text)
        guest = (HYBRIS / "tests" / "guest-run.sh").read_text(encoding="utf-8")
        self.assertIn("rootfs 里已有同版本", guest)

    def test_sdk_docker_backend_tests_are_labelled(self):
        for name in ("api-test.py", "hygiene-test.py", "uidmap-test.py", "base-export-test.py"):
            self.assertIn("【Docker 后端测试】", (ROOT / "sdk" / "tests" / name).read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
