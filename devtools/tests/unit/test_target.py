"""目标注册表与 SSH 辅助（不需要 docker 或模拟器）：默认目标不悄悄换机器、可达性的原因、主机密钥、开发密钥。

注册表、known_hosts、密钥目录一律换成临时文件；ssh 用 PATH 里的假程序代替。
"""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import emu  # noqa: E402
from psl import target as T  # noqa: E402


class _RegistryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.reg = self.dir / "targets.json"
        self.kh = self.dir / "known_hosts"
        patches = [mock.patch.object(T, "REGISTRY", self.reg), mock.patch.object(T, "KNOWN_HOSTS", self.kh),
                   mock.patch.dict(os.environ), mock.patch.object(C, "ensure_dev_key",
                                                                  lambda: (Path("/k"), Path("/k.pub")))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("PSL_TARGET", None)
        self.addCleanup(self.tmp.cleanup)

    def die_msg(self, fn, *a, **kw):
        with self.assertRaises(C.PslError) as cm:
            fn(*a, **kw)
        return str(cm.exception)

    def quiet(self):
        return contextlib.redirect_stderr(io.StringIO())


class DefaultTargetTest(_RegistryCase):
    def test_fresh_reregistration_keeps_emulator_default(self):
        """--fresh / 启动失败：注销（keep_default）→ 重新登记，默认目标仍是模拟器（原来会落到别的目标上）。"""
        T.register_emu("default", 2242)
        T.put(T.Target(name="dev", kind="ssh", host="172.16.42.1"))
        self.assertEqual(T.default_name(), "emu:default")
        with self.quiet():
            T.remove("emu:default", keep_default=True)
        self.assertEqual(T.default_name(), "emu:default")          # 悬空，但不换成 dev
        msg = self.die_msg(T.get)
        self.assertIn("默认目标 emu:default 已不在登记里", msg)
        self.assertIn("psl emu start", msg)
        self.assertIn("psl target default", msg)
        self.assertEqual(T.get("dev").name, "dev")                 # 明确指定照样可以
        T.register_emu("default", 2242)
        self.assertEqual(T.default_name(), "emu:default")
        self.assertEqual(T.get().kind, "emu")

    def test_second_emulator_does_not_take_default_back(self):
        T.register_emu("default", 2242)
        T.register_emu("second", 2243)
        with self.quiet():
            T.remove("emu:default", keep_default=True)
        T.register_emu("default", 2242)
        self.assertEqual(T.get().name, "emu:default")

    def test_dangling_default_named_instance_hint(self):
        T.register_emu("lab", 2250)
        T.put(T.Target(name="dev", kind="ssh", host="h"))
        with self.quiet():
            T.remove("emu:lab", keep_default=True)
        self.assertIn("psl emu start --name lab", self.die_msg(T.get))

    def test_explicit_remove_clears_default_and_hints(self):
        T.register_emu("default", 2242)
        T.put(T.Target(name="dev", kind="ssh", host="172.16.42.1"), make_default=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            T.remove("dev")
        self.assertIn("psl target default", err.getvalue())
        self.assertIsNone(T.default_name())
        msg = self.die_msg(T.get)                                   # 只剩一个目标也不自动选它
        self.assertIn("没有默认目标", msg)
        self.assertIn("emu:default", msg)
        with mock.patch.dict(os.environ, {"PSL_TARGET": "emu:default"}):
            self.assertEqual(T.get().name, "emu:default")
        # 没有默认目标时，下一次登记的目标成为默认目标
        T.register_emu("default", 2242)
        self.assertEqual(T.get().name, "emu:default")

    def test_put_replaces_dangling_default_of_other_name_with_message(self):
        T.register_emu("default", 2242)
        with self.quiet():
            T.remove("emu:default", keep_default=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            T.put(T.Target(name="dev", kind="ssh", host="h"))
        self.assertEqual(T.default_name(), "dev")
        self.assertIn("emu:default 已不在登记里", err.getvalue())

    def test_put_keeps_valid_default(self):
        T.register_emu("default", 2242)
        T.put(T.Target(name="dev", kind="ssh", host="h"))
        T.register_emu("default", 2242)
        self.assertEqual(T.default_name(), "emu:default")
        T.put(T.Target(name="dev", kind="ssh", host="h"), make_default=True)
        self.assertEqual(T.default_name(), "dev")

    def test_unknown_names(self):
        T.register_emu("default", 2242)
        self.assertIn("没有名为 nope 的目标", self.die_msg(T.get, "nope"))
        with mock.patch.dict(os.environ, {"PSL_TARGET": "nope"}):
            self.assertIn("PSL_TARGET", self.die_msg(T.get))
        self.assertIn("没有名为 nope 的目标", self.die_msg(T.remove, "nope"))
        os.environ.pop("PSL_TARGET", None)
        self.reg.unlink()
        self.assertIn("psl emu start", self.die_msg(T.get))        # 一个目标都没有

    def test_emu_unregister(self):
        """emu._unregister：--fresh/启动失败保留默认目标的指向；reset（permanent）清空。"""
        T.register_emu("default", 2242)
        T.put(T.Target(name="dev", kind="ssh", host="h"))
        with self.quiet():
            emu._unregister("default")
        self.assertEqual(T.default_name(), "emu:default")
        self.assertNotIn("emu:default", T.all_targets())
        T.register_emu("default", 2242)
        with self.quiet():
            emu._unregister("default", permanent=True)
        self.assertIsNone(T.default_name())
        self.assertEqual(set(T.all_targets()), {"dev"})
        with self.quiet():
            emu._unregister("default", permanent=True)             # 没登记时什么也不做

    def test_emu_reset_clears_default(self):
        """psl emu reset 是永久删除：默认目标清空（不悄悄指向 dev，也不悬空等同名实例回来）。"""
        T.register_emu("default", 2242)
        T.put(T.Target(name="dev", kind="ssh", host="h"))
        with mock.patch.object(emu, "_instance_lock", lambda *a, **k: contextlib.nullcontext()), \
                mock.patch.object(emu, "_stop"), mock.patch.object(emu, "_delete_instance_dir"), \
                mock.patch.object(emu, "gc_shared", return_value=[]), self.quiet():
            emu.reset("default")
        self.assertIsNone(T.default_name())
        self.assertEqual(set(T.all_targets()), {"dev"})

    def test_list_marks_and_warns(self):
        T.register_emu("default", 2242)
        T.put(T.Target(name="dev", kind="ssh", host="h"))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            T.cmd_list(SimpleNamespace(check=False))
        self.assertIn("* emu:default", out.getvalue())
        with self.quiet():
            T.remove("emu:default", keep_default=True)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            T.cmd_list(SimpleNamespace(check=False))
        self.assertNotIn("*", out.getvalue())
        self.assertIn("默认目标 emu:default 不在登记里", err.getvalue())

    def test_list_check_shows_reason(self):
        T.register_emu("default", 2242)
        out = io.StringIO()
        with mock.patch.object(T, "probe", return_value=(False, "Connection refused")), \
                contextlib.redirect_stdout(out), self.quiet():
            T.cmd_list(SimpleNamespace(check=True))
        self.assertIn("不可达（Connection refused）", out.getvalue())
        out = io.StringIO()
        with mock.patch.object(T, "probe", return_value=(True, "")), contextlib.redirect_stdout(out), self.quiet():
            T.cmd_list(SimpleNamespace(check=True))
        self.assertIn("可达", out.getvalue())
        self.assertNotIn("不可达", out.getvalue())

    def test_add_prints_public_key_to_install(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            T.cmd_add(SimpleNamespace(name="dev", host="172.16.42.1", port=22, user="psl", note=None, default=False))
        self.assertIn("/k.pub", err.getvalue())
        self.assertIn("authorized_keys.local", err.getvalue())
        self.assertEqual(T.default_name(), "dev")                  # 第一个目标成为默认目标


def _stub(d: Path, name: str, body: str) -> Path:
    p = d / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)
    return p


class ProbeTest(_RegistryCase):
    def setUp(self):
        super().setUp()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        p = mock.patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", "")})
        p.start()
        self.addCleanup(p.stop)
        self.t = T.Target(name="dev", kind="ssh", host="172.16.42.1", port=2222)

    def test_unreachable_reason_is_last_stderr_line(self):
        _stub(self.bin, "ssh", "echo 'some banner' >&2\necho 'ssh: connect to host 172.16.42.1 port 2222: "
                               "Connection refused' >&2\nexit 255\n")
        ok, why = T.probe(self.t, timeout=3)
        self.assertFalse(ok)
        self.assertEqual(why, "ssh: connect to host 172.16.42.1 port 2222: Connection refused")
        self.assertFalse(self.t.reachable(timeout=3))

    def test_reachable(self):
        _stub(self.bin, "ssh", "exit 0\n")
        self.assertEqual(T.probe(self.t, timeout=3), (True, ""))
        self.assertTrue(self.t.reachable(timeout=3))

    def test_no_stderr_and_host_key_changed(self):
        _stub(self.bin, "ssh", "exit 5\n")
        self.assertEqual(T.probe(self.t, timeout=3), (False, "ssh 退出码 5"))
        _stub(self.bin, "ssh", "echo '@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @' >&2\n"
                               "echo 'Host key verification failed.' >&2\nexit 255\n")
        ok, why = T.probe(self.t, timeout=3)
        self.assertFalse(ok)
        self.assertIn("主机密钥变了", why)
        self.assertIn("ssh-keygen -R '[172.16.42.1]:2222'", why)

    def test_timeout_and_missing_ssh(self):
        with mock.patch.object(C, "run", side_effect=C.PslError("命令超时（13s）：ssh …", 124)):
            ok, why = T.probe(self.t, timeout=3)
        self.assertEqual((ok, why), (False, "超时（13 秒）"))
        with mock.patch.object(C, "run", side_effect=C.PslError("找不到命令：ssh", 127)):
            self.assertEqual(T.probe(self.t, timeout=3), (False, "找不到命令：ssh"))


@unittest.skipUnless(shutil.which("ssh-keygen"), "没有 ssh-keygen")
class HostKeyTest(_RegistryCase):
    def _key(self, name):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.dir / name)], check=True)
        return " ".join((self.dir / (name + ".pub")).read_text().split()[:2])

    def test_remove_ssh_target_forgets_host_key(self):
        k1, k2 = self._key("a"), self._key("b")
        self.kh.write_text("# comment\n[172.16.42.1]:2222 %s\n172.16.42.9 %s\n" % (k1, k2))
        T.put(T.Target(name="dev", kind="ssh", host="172.16.42.1", port=2222))
        T.register_emu("default", 2242)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            T.cmd_remove(SimpleNamespace(name="dev"))
        self.assertNotIn("dev", T.all_targets())
        text = self.kh.read_text()
        self.assertNotIn("172.16.42.1", text)
        self.assertIn("172.16.42.9 " + k2, text)                   # 别的主机不动
        self.assertIn("[172.16.42.1]:2222", err.getvalue())
        self.assertEqual(T.known_hosts_text(), "172.16.42.9 " + k2)

    def test_remove_keeps_names_other_targets_use(self):
        """dev（端口 2222）和 dev2（同一主机、端口 22）：删 dev 只删 [host]:2222，dev2 还在用的 host 条目保留。"""
        k1, k2 = self._key("c"), self._key("d")
        self.kh.write_text("[172.16.42.1]:2222 %s\n172.16.42.1 %s\n" % (k1, k2))
        T.put(T.Target(name="dev", kind="ssh", host="172.16.42.1", port=2222))
        T.put(T.Target(name="dev2", kind="ssh", host="172.16.42.1", port=22))
        with self.quiet():
            T.cmd_remove(SimpleNamespace(name="dev"))
        text = self.kh.read_text()
        self.assertNotIn("[172.16.42.1]:2222", text)
        self.assertIn("172.16.42.1 " + k2, text)

    def test_remove_emu_target_leaves_known_hosts(self):
        self.kh.write_text("127.0.0.1 ssh-ed25519 AAAA\n")
        T.register_emu("default", 2242)
        with self.quiet():
            T.cmd_remove(SimpleNamespace(name="emu:default"))
        self.assertEqual(self.kh.read_text(), "127.0.0.1 ssh-ed25519 AAAA\n")

    def test_known_hosts_text_filters(self):
        self.assertEqual(T.known_hosts_text(), "")                 # 没有文件
        self.kh.write_text("# c\n\nPSL_KH_EOF\nh ssh-ed25519 AAAA\n  |1|x= ssh-ed25519 BBBB  \n")
        self.assertEqual(T.known_hosts_text(), "h ssh-ed25519 AAAA\n|1|x= ssh-ed25519 BBBB")

    def test_container_host_key_options(self):
        t = T.Target(name="dev", kind="ssh", host="h")
        opts = t.ssh_opts(key="/k", in_container=True)
        self.assertIn("UserKnownHostsFile=" + T.KNOWN_HOSTS_IN_CONTAINER, opts)
        self.assertIn("UserKnownHostsFile=" + str(self.kh), t.ssh_opts(key="/k"))


@unittest.skipUnless(shutil.which("ssh-keygen"), "没有 ssh-keygen")
class DevKeyTest(unittest.TestCase):
    """开发密钥：已有的私钥绝不删除；只缺公钥时从私钥导出。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.keys = Path(self.tmp.name) / "keys"
        p = mock.patch.object(C, "KEYS", self.keys)
        p.start()
        self.addCleanup(p.stop)

    def test_missing_pub_is_rebuilt_from_private_key(self):
        with contextlib.redirect_stderr(io.StringIO()):
            priv, pub = C.ensure_dev_key()
        secret = priv.read_bytes()
        want = pub.read_text().split()[:2]
        pub.unlink()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            priv2, pub2 = C.ensure_dev_key()
        self.assertEqual((priv2, pub2), (priv, pub))
        self.assertEqual(priv.read_bytes(), secret)                # 私钥没换
        self.assertEqual(pub.read_text().split()[:2], want)
        self.assertEqual(pub.stat().st_mode & 0o777, 0o644)
        self.assertIn("重新导出", err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            C.ensure_dev_key()                                     # 都在：什么也不做
        self.assertEqual(priv.read_bytes(), secret)

    def test_broken_private_key_is_kept(self):
        self.keys.mkdir(parents=True)
        priv = self.keys / "psl_ed25519"
        priv.write_text("not a key\n")
        priv.chmod(0o600)
        with self.assertRaises(C.PslError) as cm:
            C.ensure_dev_key()
        self.assertIn("不会删除或替换", str(cm.exception))
        self.assertEqual(priv.read_text(), "not a key\n")
        self.assertFalse((self.keys / "psl_ed25519.pub").exists())

    def test_missing_private_key_generates_new_pair(self):
        self.keys.mkdir(parents=True)
        (self.keys / "psl_ed25519.pub").write_text("ssh-ed25519 AAAAold psl-devtools\n")
        with contextlib.redirect_stderr(io.StringIO()):
            priv, pub = C.ensure_dev_key()
        self.assertTrue(priv.exists())
        self.assertNotIn("AAAAold", pub.read_text())


if __name__ == "__main__":
    unittest.main()
