"""psl builder（Builder VM，M5.7）里不用真起虚拟机的部分：固定文件的格式、锁的解析、引导 initramfs 的 cpio、
QEMU 命令行、签名状态的解析、导出清单的核对、包的比较、命令行注册、客体脚本的卫生。"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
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

SHA = "a" * 64


def parse_cpio(data: bytes):
    """newc → [(name, mode, uid, gid, nlink, ino, rdevmajor, rdevminor, body)]"""
    out, off = [], 0
    while True:
        hdr = data[off:off + 110]
        assert hdr[:6] == b"070701", hdr[:6]
        f = [int(hdr[6 + 8 * i:14 + 8 * i], 16) for i in range(13)]
        ino, mode, uid, gid, nlink, _mt, size, _a, _b, rmaj, rmin, nsize, _c = f
        name = data[off + 110:off + 110 + nsize - 1].decode()
        off += 110 + nsize
        off += (4 - off % 4) % 4
        body = data[off:off + size]
        off += size
        off += (4 - off % 4) % 4
        if name == "TRAILER!!!":
            return out
        out.append((name, mode, uid, gid, nlink, ino, rmaj, rmin, body))


def make_tar(path: Path, members):
    """members: (name, kind, extra) kind: dir/file/sym/hard; extra: data / link target"""
    with tarfile.open(str(path), "w:gz") as t:
        for name, kind, extra, uid in members:
            ti = tarfile.TarInfo(name)
            ti.uid = ti.gid = uid
            ti.mtime = 1700000000
            if kind == "dir":
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                t.addfile(ti)
            elif kind == "file":
                ti.mode, ti.size = 0o4755 if "setuid" in name else 0o644, len(extra)
                t.addfile(ti, io.BytesIO(extra))
            elif kind == "sym":
                ti.type, ti.linkname, ti.mode = tarfile.SYMTYPE, extra, 0o777
                t.addfile(ti)
            elif kind == "hard":
                ti.type, ti.linkname, ti.mode = tarfile.LNKTYPE, extra, 0o755
                t.addfile(ti)


class FixedInputsTest(unittest.TestCase):
    def test_base_pin(self):
        pin = BL.load_pin()
        self.assertEqual(len(str(pin["sha256"])), 64)
        self.assertEqual(pin["key_fingerprint"], "68B3537F39A313B3E574D06777193F152BDBE6A6")
        self.assertTrue((BL.SPEC / str(pin["key_file"])).is_file())
        self.assertTrue(str(pin["url"]).endswith(str(pin["file"])))

    def test_requested_packages(self):
        req = BL.requested_packages(BL.PACKAGES_TXT.read_text(encoding="utf-8"))
        for need in ("base-devel", "gcc", "llvm", "clang", "e2fsprogs", "erofs-utils", "python"):
            self.assertIn(need, req)
        self.assertEqual(BL.requested_hash("b\n# x\na\n"), BL.requested_hash("a\nb  # y\n"))
        with self.assertRaises(C.PslError):
            BL.requested_packages("gcc; rm -rf /\n")

    @unittest.skipUnless(BL.PACKAGES_LOCK.is_file(), "还没有 packages.lock")
    def test_committed_lock_matches_pins(self):
        lock = BL.load_lock(BL.load_pin())
        self.assertTrue(lock.files())
        names = lock.installed()
        for need in ("gcc", "llvm", "clang", "e2fsprogs", "erofs-utils", "pacman", "linux-aarch64"):
            self.assertIn(need, names)


class LockTest(unittest.TestCase):
    def lock_text(self, extra=""):
        return ("# c\nV %s\nB %s\nW %s\nP core gcc 16.1-1 gcc-16.1-1-aarch64.pkg.tar.xz %s\n"
                "T - acl 2.4.0-1 - -\n%s" % (BL.LOCK_FORMAT, "b" * 64, "c" * 64, SHA, extra))

    def test_roundtrip(self):
        lock = BL.parse_lock(self.lock_text())
        self.assertEqual([e.name for e in lock.files()], ["gcc"])
        self.assertEqual(lock.installed(), {"gcc": "16.1-1", "acl": "2.4.0-1"})
        again = BL.parse_lock(lock.text())
        self.assertEqual(again.text(), lock.text())
        self.assertEqual(again.digest(), lock.digest())

    def test_rejects_bad_lines(self):
        bad = [
            self.lock_text("P core gcc 1-1 gcc-1-1-aarch64.pkg.tar.xz %s\n" % SHA),             # 重复
            self.lock_text("P core x 1-1 ../x-1-1-aarch64.pkg.tar.xz %s\n" % SHA),              # 路径
            self.lock_text("P core y 1-1 y-1-1-aarch64.pkg.tar.xz nothex\n"),                    # sha256
            self.lock_text("P core z 1-1 other-1-1-aarch64.pkg.tar.xz %s\n" % SHA),             # 文件名与包名不符
            self.lock_text("P - w 1-1 w-1-1-aarch64.pkg.tar.xz %s\n" % SHA),                    # 没有仓库
            self.lock_text("Q what\n"),
            self.lock_text().replace(BL.LOCK_FORMAT, "psl-builder-lock/0"),
        ]
        for text in bad:
            with self.assertRaises(C.PslError, msg=text.splitlines()[-1]):
                BL.parse_lock(text)

    def test_lock_lines_from_guest(self):
        lock = BL.parse_lock_lines("P core gcc 16.1-1 gcc-16.1-1-aarch64.pkg.tar.xz %s\nT - acl 2.4.0-1 - -\n" % SHA,
                                   "b" * 64, "c" * 64)
        self.assertEqual(lock.base_sha, "b" * 64)
        self.assertEqual(len(lock.entries), 2)

    def test_load_lock_checks_base_and_request(self):
        with tempfile.TemporaryDirectory() as d:
            lp = Path(d) / "packages.lock"
            req = BL.requested_hash(BL.PACKAGES_TXT.read_text(encoding="utf-8"))
            lp.write_text(BL.parse_lock_lines("T - acl 2.4.0-1 - -\n", "b" * 64, req).text())
            with self.assertRaises(C.PslError):
                BL.load_lock({"sha256": "d" * 64}, lp)        # 另一个基础镜像
            self.assertEqual(len(BL.load_lock({"sha256": "b" * 64}, lp).entries), 1)
            lp.write_text(BL.parse_lock_lines("T - acl 2.4.0-1 - -\n", "b" * 64, "e" * 64).text())
            with self.assertRaises(C.PslError):
                BL.load_lock({"sha256": "b" * 64}, lp)        # packages.txt 改过

    def test_ensure_pkgs_verifies_and_downloads(self):
        with tempfile.TemporaryDirectory() as d:
            p = BL.Paths(Path(d))
            data = b"pkg-bytes"
            sha = hashlib.sha256(data).hexdigest()
            lock = BL.parse_lock_lines("P core foo 1-1 foo-1-1-aarch64.pkg.tar.xz %s\n" % sha, "b" * 64, "c" * 64)
            calls = []

            def fake_download(url, dest, sha256=None, size=None):
                calls.append(url)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                return sha256
            with mock.patch.object(BL, "download", fake_download):
                self.assertEqual(BL.ensure_pkgs(p, {"mirror": "http://m.example/"}, lock), (0, 1))
                self.assertEqual(calls, ["http://m.example/aarch64/core/foo-1-1-aarch64.pkg.tar.xz"])
                self.assertEqual(BL.ensure_pkgs(p, {"mirror": "http://m.example"}, lock), (1, 0))
                (p.pkgs / "foo-1-1-aarch64.pkg.tar.xz").write_bytes(b"tampered")
                self.assertEqual(BL.ensure_pkgs(p, {"mirror": "http://m.example"}, lock), (0, 1))


class CpioTest(unittest.TestCase):
    def test_bootstrap_from_tar(self):
        with tempfile.TemporaryDirectory() as d:
            tar = Path(d) / "alarm.tar.gz"
            make_tar(tar, [
                ("./", "dir", None, 0),
                ("./bin", "sym", "usr/bin", 0),
                ("./usr/bin/", "dir", None, 0),
                ("./usr/bin/bash", "file", b"ELF-bash", 0),
                ("./usr/bin/sh", "sym", "bash", 0),
                ("./usr/bin/sudo-setuid", "file", b"ELF-sudo", 0),
                ("./usr/bin/bashlink", "hard", "./usr/bin/bash", 0),
                ("./usr/lib/libc.so.6", "file", b"libc", 0),
                ("./usr/lib/libc.a", "file", b"static", 0),
                ("./usr/lib/firmware/big.bin", "file", b"fw", 0),
                ("./usr/lib/modules/7.1/kernel/x.ko", "file", b"ko", 0),
                ("./usr/share/doc/README", "file", b"doc", 0),
                ("./etc/passwd", "file", b"root:x:0:0", 0),
                ("./var/lib/polkit/x", "file", b"p", 102),
                ("./etc/owned-by-102", "file", b"o", 102),
            ])
            out = Path(d) / "boot.cpio"
            st = BL.bootstrap_cpio(tar, b"#!/usr/bin/bash\necho init\n", out)
            ents = {e[0]: e for e in parse_cpio(out.read_bytes())}
        self.assertIn("init", ents)
        self.assertEqual(ents["init"][8], b"#!/usr/bin/bash\necho init\n")
        self.assertTrue(stat.S_ISCHR(ents["dev/console"][1]))
        self.assertEqual((ents["dev/console"][6], ents["dev/console"][7]), (5, 1))
        self.assertTrue(stat.S_ISLNK(ents["bin"][1]))
        self.assertEqual(ents["bin"][8], b"usr/bin")
        self.assertEqual(ents["usr/bin/sudo-setuid"][1] & 0o7777, 0o4755)
        self.assertEqual(ents["etc/owned-by-102"][2], 102)
        # 硬链接：同一个 inode，nlink>=2，后出现的那份没有数据
        self.assertEqual(ents["usr/bin/bashlink"][5], ents["usr/bin/bash"][5])
        self.assertGreaterEqual(ents["usr/bin/bashlink"][4], 2)
        self.assertEqual(ents["usr/bin/bashlink"][8], b"")
        for gone in ("usr/lib/libc.a", "usr/lib/firmware/big.bin", "usr/lib/modules/7.1/kernel/x.ko",
                     "usr/share/doc/README", "var/lib/polkit/x"):
            self.assertNotIn(gone, ents)
        # 父目录先于其中的条目
        names = list(ents)
        self.assertLess(names.index("usr/lib"), names.index("usr/lib/libc.so.6"))
        self.assertEqual(st["skipped_links"], 0)

    def test_member_filter(self):
        self.assertTrue(BL.boot_member_wanted("usr/bin/bsdtar"))
        self.assertTrue(BL.boot_member_wanted("lib"))
        self.assertFalse(BL.boot_member_wanted("boot/Image"))
        self.assertFalse(BL.boot_member_wanted("usr/lib/python3.14/os.py"))
        self.assertEqual(BL.norm_name("././usr/bin/"), "usr/bin")


class QemuTest(unittest.TestCase):
    def test_argv(self):
        p = BL.Paths(Path("/w/builder"))
        argv = BL.qemu_argv(p, kernel=Path("/k/Image"), append=BL.kernel_append("normal"), cpus=4, mem=4096,
                            ssh_port=2222, shares=[("pslsrc", Path("/w"), True), ("pslout", Path("/w/builder/out"), False)],
                            daemon=True)
        s = " ".join(argv)
        self.assertIn("-accel hvf -cpu host", s)
        self.assertIn("-smp 4 -m 4096", s)
        self.assertIn("hostfwd=tcp:127.0.0.1:2222-:22", s)
        self.assertIn("virtio-blk-pci,drive=root,addr=0x4", s)
        self.assertIn("virtio-blk-pci,drive=cache,addr=0x5", s)
        self.assertNotIn("seed", s)
        self.assertIn("path=/w,security_model=none,readonly=on", s)
        self.assertIn("path=/w/builder/out,security_model=none -device", s)
        self.assertIn("mount_tag=pslout", s)
        self.assertIn("-daemonize", argv)
        self.assertIn("root=/dev/vda", s)
        boot = BL.qemu_argv(p, kernel=Path("/k/Image"), initrd=Path("/k/b.cpio"), append=BL.kernel_append("bootstrap"),
                            cpus=2, mem=2048, ssh_port=1, seed=True)
        self.assertIn("readonly=on", " ".join(boot[boot.index("-drive", boot.index("-drive", boot.index("-drive") + 1) + 1):]))
        self.assertIn("-initrd", boot)
        self.assertIn("rdinit=/init", " ".join(boot))
        with self.assertRaises(C.PslError):
            BL.qemu_argv(p, kernel=Path("/k"), append="", cpus=1, mem=1, ssh_port=1, shares=[("x", Path("/a,b"), True)])

    def test_qmp_path_is_short(self):
        p = BL.Paths(Path("/" + "x" * 120))
        self.assertLess(len(str(p.qmp())), 104)

    def test_device_argv(self):
        art = {"kernel": Path("/w/Image"), "initrd": Path("/w/i.lz4"), "rootfs": Path("/w/r.ext4")}
        s = " ".join(BL.device_argv(art, Path("/w/share"), Path("/w/serial.log")))
        self.assertIn("snapshot=on", s)
        self.assertIn("psl.comptest=builder-install", s)
        self.assertIn("mount_tag=pslshare", s)

    def test_builder_dir_refuses_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".git").mkdir()
            with mock.patch.object(C, "WORK", Path(d)), mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PSL_BUILDER_DIR", None)
                with self.assertRaises(C.PslError):
                    BL.builder_dir()


class GpgTest(unittest.TestCase):
    def test_validsig(self):
        status = ("[GNUPG:] NEWSIG\n[GNUPG:] GOODSIG 77193F152BDBE6A6 Arch\n"
                  "[GNUPG:] VALIDSIG 68B3537F39A313B3E574D06777193F152BDBE6A6 2026-08-05 1785933702 0 4 0 1 10 00 "
                  "68B3537F39A313B3E574D06777193F152BDBE6A6\n")
        self.assertEqual(BL.parse_validsig(status), ["68B3537F39A313B3E574D06777193F152BDBE6A6"])
        self.assertEqual(BL.parse_validsig("[GNUPG:] BADSIG 77193F152BDBE6A6 x\n"), [])


def zstd_available():
    return shutil.which("zstd") or os.access("/opt/homebrew/bin/zstd", os.X_OK)


def make_pkg(path: Path, files, pkginfo: str):
    raw = path.with_suffix("")
    with tarfile.open(str(raw), "w") as t:
        for name, data in [(".PKGINFO", pkginfo.encode())] + list(files):
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode, ti.mtime = len(data), 0o755 if name.startswith("usr/bin") else 0o644, 1767225600
            t.addfile(ti, io.BytesIO(data))
    z = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
    subprocess.run([z, "-q", "-f", "-o", str(path), str(raw)], check=True)
    raw.unlink()


@unittest.skipUnless(zstd_available(), "没有 zstd")
class PackageTest(unittest.TestCase):
    def test_verify_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            a = Path(d) / "foo-1.0-1-aarch64.pkg.tar.zst"
            b = Path(d) / "b" / "foo-1.0-1-aarch64.pkg.tar.zst"
            b.parent.mkdir()
            info = "pkgname = foo\npkgver = 1.0-1\nbuilddate = 1767225600\n"
            make_pkg(a, [("usr/bin/foo", b"elf-A"), ("usr/share/doc/foo/README", b"same")], info)
            make_pkg(b, [("usr/bin/foo", b"elf-B"), ("usr/share/doc/foo/README", b"same"), ("usr/lib/extra", b"x")],
                     info.replace("1767225600", "1767225601"))
            man = {"name": "foo", "version": "1.0-1", "sha256": C.sha256_file(a), "size": a.stat().st_size}
            self.assertEqual(BL.verify_pkg(a, man), [])
            self.assertTrue(BL.verify_pkg(a, dict(man, sha256=SHA)))
            self.assertTrue(BL.verify_pkg(a, dict(man, version="1.0-2")))
            self.assertTrue(BL.verify_pkg(a, dict(man, name="bar")))
            self.assertTrue(BL.verify_pkg(a, None))
            r = BL.compare_members(BL.pkg_members(a), BL.pkg_members(b))
            self.assertEqual(r["only_b"], ["usr/lib/extra"])
            self.assertIn("usr/share/doc/foo/README", r["same"])
            differ = dict(r["differ"])
            self.assertEqual(differ["usr/bin/foo"], ["sha256"])
            self.assertIn(".PKGINFO", differ)

    def test_resolve_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            p = BL.Paths(Path(d))
            p.export.mkdir(parents=True)
            (p.export / "foo-1-1-any.pkg.tar.zst").write_bytes(b"x")
            (p.export / "foo-1-1-any.pkg.tar.zst.json").write_text(json.dumps({"file": "foo-1-1-any.pkg.tar.zst"}))
            path, man = BL.resolve_pkg("foo-1-1-any.pkg.tar.zst", p)
            self.assertEqual(path, p.export / "foo-1-1-any.pkg.tar.zst")
            path2, man2 = BL.resolve_pkg(str(p.export / "foo-1-1-any.pkg.tar.zst.json"), p)
            self.assertEqual((path2, man2), (path, man))


class BuildScriptTest(unittest.TestCase):
    def test_reuses_baserepo_build_script(self):
        from psl import baserepo as B
        s = BL.build_script("J1", {"SOURCE_DATE_EPOCH": "1767225600", "PSL_BASE_PACKAGER": "A <a@b>"}, ccache=False)
        self.assertIn(B.BUILD_SH, s)
        self.assertIn("export PSL_BASE_PACKAGER='A <a@b>'", s)
        self.assertIn("/psl/jobs/J1/stage", s)
        self.assertIn("/psl/out/jobs/J1/result", s)
        c = BL.build_script("J1", {}, ccache=True)
        self.assertIn("BUILDENV=(!distcc !color ccache check !sign)", c)
        self.assertNotIn(BL.BUILD_ENV_LINE, c)

    def test_export_manifest(self):
        m = BL.export_manifest(name="psl-copro-sim", version="0.1.0-5", file="f.pkg.tar.zst", sha256=SHA, size=3,
                               recipe="local/pkgs/psl-copro-sim", inputs="sha256:x",
                               lock_entry={"version": "0.1.0-5", "inputs": "sha256:x", "files": {"f.pkg.tar.zst": "b" * 64}},
                               info={"base_sha256": "c", "packages_lock_sha256": "d", "kernel": "7.1"}, job="j",
                               seconds=1.23, ccache=False)
        self.assertEqual(m["docker_lock"]["sha256"], "b" * 64)
        self.assertEqual(m["builder"]["kernel"], "7.1")
        self.assertEqual(BL.pkg_name_from_file("psl-copro-sim-0.1.0-5-aarch64.pkg.tar.zst", "0.1.0-5"), "psl-copro-sim")
        with self.assertRaises(C.PslError):
            BL.pkg_name_from_file("psl-copro-sim-0.1.0-6-aarch64.pkg.tar.zst", "0.1.0-5")

    def test_build_refuses_lock_drift(self):
        from psl import baserepo as B
        r = SimpleNamespace(base="foo", label="pkgs/foo", inputs=[])
        cfg = SimpleNamespace(lock=Path("/x/versions.lock"))
        with mock.patch.object(B, "load_config", return_value=cfg), \
                mock.patch.object(B, "load_recipe", return_value=r), \
                mock.patch.object(B, "load_recipes", return_value=([r], [])), \
                mock.patch.object(B, "read_locks", return_value={"foo": {"inputs": "sha256:old", "version": "1-1"}}), \
                mock.patch.object(B, "repo_dep_versions", return_value={}), \
                mock.patch.object(B, "manifest", return_value=["x"]), \
                mock.patch.object(B, "manifest_hash", return_value="sha256:new"):
            with self.assertRaises(C.PslError) as cm:
                BL.build(BL.Paths(Path("/nonexistent")), "pkgs/foo")
            self.assertIn("输入与锁不一致", str(cm.exception))
        with mock.patch.object(B, "load_config", return_value=cfg), \
                mock.patch.object(B, "load_recipe", return_value=r), \
                mock.patch.object(B, "load_recipes", return_value=([r], [])), \
                mock.patch.object(B, "read_locks", return_value={}), \
                mock.patch.object(B, "repo_dep_versions", return_value={"psl-base": "1-1"}):
            with self.assertRaises(C.PslError) as cm:
                BL.build(BL.Paths(Path("/nonexistent")), "pkgs/foo")
            self.assertIn("M5.8", str(cm.exception))


class CliTest(unittest.TestCase):
    def test_registered(self):
        self.assertIn("builder", cli.MODULES)
        self.assertIn("builder  psl builder init|start|stop|status|rebuild|shell", cli.__doc__)
        parser = cli.build_parser()
        for argv in (["builder", "init"], ["builder", "start"], ["builder", "stop"], ["builder", "stop", "--if-idle"], ["builder", "status"],
                     ["builder", "rebuild", "--refetch"], ["builder", "shell", "uname", "-a"],
                     ["builder", "build", "local/pkgs/psl-copro-sim", "--ccache"], ["builder", "lock"],
                     ["builder", "verify", "x.json"], ["builder", "handoff", "x.json"], ["builder", "compare", "a", "b"]):
            args, rest = parser.parse_known_args(argv)
            self.assertEqual(rest, [], argv)
            self.assertTrue(callable(args.func), argv)
        args, _ = parser.parse_known_args(["builder", "shell", "uname", "-a"])
        self.assertEqual(args.cmd, ["uname", "-a"])


class SdkRootStatusTest(unittest.TestCase):
    def test_a_lost_connection_is_no_answer(self):
        """没有连上不等于「没有 SDK 根」：不然就会重做一个，最后把正在用的那个删掉。"""
        p = SimpleNamespace(ssh_key=Path("/k"), known_hosts=Path("/h"))
        for answers, there in (([(0, "ID\n"), (0, "{}")], True), ([(0, "")], False), ([(255, "")], None), ([(0, "ID\n"), (255, "")], None)):
            left = list(answers)

            def run(argv, **kw):
                code, text = left.pop(0)
                return subprocess.CompletedProcess(argv, code, text, "")
            with mock.patch.object(BL, "sdkroot_inputs", lambda: {"id": "ID"}), mock.patch.object(C.subprocess, "run", run), \
                    mock.patch.object(BL, "run_info", lambda q: {"ssh_port": 5}), mock.patch.object(BL, "running_pid", lambda q: 1):
                if there is None:
                    with self.assertRaises(C.PslError):
                        BL.sdkroot_status(p)
                else:
                    self.assertIs(BL.sdkroot_status(p)["up_to_date"], there)
            self.assertFalse(left)


class StopTest(unittest.TestCase):
    def test_not_while_somebody_uses_it(self):
        """stop --if-idle：别人的作业还在里面时不关。不加它的 stop 照旧。"""
        p = SimpleNamespace(ssh_key=Path("/w/builder/state/ssh/id_ed25519"), qmp=lambda: Path("/q"), pidfile=Path("/none"),
                            runinfo=Path("/none"))
        ssh = "ssh -p 5 -i %s -o BatchMode=yes psl@127.0.0.1 sudo bash x"
        others = ["/usr/sbin/sshd", ssh % "/other/builder/state/ssh/id_ed25519", "grep ssh -i %s " % p.ssh_key]
        mine = others + [ssh % p.ssh_key]
        # 第三种：第一次看时那个作业正好在两次 ssh 之间
        for looks, args, stops in (([others, others], {"if_idle": True}, True), ([mine], {"if_idle": True}, False),
                                   ([others, mine], {"if_idle": True}, False), ([], {}, True)):
            on, did = [True], []

            def power(sock, name):
                did.append(name)
                on.clear()
            with mock.patch.object(BL.subprocess, "run", side_effect=[SimpleNamespace(stdout="\n".join(x) + "\n") for x in looks]), \
                    mock.patch.object(BL, "running_pid", lambda q: 1 if on else None), mock.patch.object(BL, "trim"), \
                    mock.patch.object(BL, "qmp_command", power), mock.patch.object(BL, "write_info"), \
                    mock.patch.object(BL.C, "info", lambda m: None):
                self.assertIs(BL.stop(p, **args), stops, (looks, args))
            self.assertEqual(did, ["system_powerdown"] if stops else [])

    def test_a_guest_that_is_still_starting(self):
        """启动到一半就关机（Ctrl+C）：头几秒按电源键没有人接，要再按，不能等满 90 秒再杀掉。"""
        p = SimpleNamespace(qmp=lambda: Path("/q"), pidfile=Path("/none"), runinfo=Path("/none"))
        now, asked = [0.0], []
        clock = SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
        with mock.patch.object(BL, "time", clock), mock.patch.object(BL, "trim"), mock.patch.object(BL, "write_info"), \
                mock.patch.object(BL, "running_pid", lambda q: None if any(t > 5.6 for t in asked) else 1), \
                mock.patch.object(BL, "qmp_command", lambda sock, name: asked.append(now[0])), \
                mock.patch.object(BL.os, "kill", side_effect=AssertionError("killed")), mock.patch.object(BL.C, "info", lambda m: None):
            self.assertTrue(BL.stop(p))
        self.assertLess(now[0], 10)


class GuestScriptTest(unittest.TestCase):
    def test_scripts_present_and_ascii_variables(self):
        import re
        for rel in ("guest/stage1-init", "guest/provision.sh", "device/install.sh"):
            text = (BL.SPEC / rel).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("#!"), rel)
            self.assertFalse(re.search(r"(?<!\\)\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7f])", text), rel)
        unit = (BL.SPEC / "guest" / "psl-builder-provision.service").read_text()
        self.assertIn("ExecStart=/usr/local/lib/psl-builder/provision.sh", unit)
        prov = (BL.SPEC / "guest" / "provision.sh").read_text()
        for tag in ("pslsrc", "pslout", "psljobs", "pslbcache"):
            self.assertIn(tag, prov)
        self.assertIn("pslbroot", (BL.SPEC / "guest" / "stage1-init").read_text())


if __name__ == "__main__":
    unittest.main()


class JobCollectTest(unittest.TestCase):
    """psl builder job --collect：同一卷上把结果移走（只留一份），目标里同名的旧项先删掉。"""

    def test_collect_moves_results(self):
        with tempfile.TemporaryDirectory() as t:
            work = Path(t) / "work"
            (work / "s").mkdir(parents=True)
            (work / "s" / "job.sh").write_text("true\n")
            out = work / "builder" / "out"
            p = SimpleNamespace(out=out)
            dst = work / "res"
            (dst / "old").mkdir(parents=True)
            (dst / "old" / "stale").write_text("x")

            def fake_ssh(_p, _cmd, check=True):
                job = out / "jobs" / "job"
                (job / "old").mkdir()
                (job / "old" / "new").write_text("n")
                with open(job / "disk.img", "wb") as f:
                    f.truncate(1 << 20)
                return SimpleNamespace(returncode=0)

            args = SimpleNamespace(script="s/job.sh", name=None, start=False, cpus=None, mem=None,
                                   collect="res", args=[])
            with mock.patch.object(C, "WORK", work), mock.patch.object(BL, "_paths", return_value=p), \
                    mock.patch.object(BL, "running_pid", return_value=1), mock.patch.object(BL, "ssh", fake_ssh), \
                    mock.patch.object(BL, "trim"), mock.patch.object(C, "info"):
                self.assertEqual(BL.cmd_job(args), 0)
            self.assertEqual(sorted(x.name for x in dst.iterdir()), ["disk.img", "old"])
            self.assertEqual(os.listdir(dst / "old"), ["new"])
            self.assertEqual((dst / "disk.img").stat().st_size, 1 << 20)
            self.assertEqual(os.listdir(out / "jobs" / "job"), [])   # 原件移走了，不再多占一份
