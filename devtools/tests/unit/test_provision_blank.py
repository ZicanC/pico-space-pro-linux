"""psl install 没给 --var-image / --home-image / --meta-image 时生成的空白 ext4（psl/provision.py 的 make_blank_ext4，
2026-12-14 起默认不用 Docker）：生成方式的选择、超级块的规范化、三种方式的参数，以及宿主有 e2fsprogs 时真的生成一次、
在小号模拟设备上不给镜像走一遍 psl install。不启动 Builder VM，也不调用 docker（都 mock 掉）。"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import builder as BL  # noqa: E402
from psl import common as C  # noqa: E402
from psl import lp, simdev  # noqa: E402
from psl import provision as P  # noqa: E402

HOST_OK = P.host_mkfs_available()[0]
# 2026-12-14：Builder VM 的 SDK 根（阶段 A 锁定的 e2fsprogs 1.47.4-1）和宿主的 Homebrew e2fsprogs 1.47.4 生成、
# 规范化之后逐字节相同的 16 MiB psl_meta 镜像
PSL_META_16M_SHA256 = "d8ec78de6b6a2f84d51d8f0b105c22b59993521c5b0c94e624ec7202fc8185bc"


def fake_ext4(path: Path, groups: int = 4, flags: int = P.EXT2_FLAGS_SIGNED_HASH, kbytes: int = 12345,
              bpg: int = 8) -> Path:
    """只有超级块（主 + sparse_super 的备份）的假镜像：块 1024 字节以外的 4096 字节块，每组 bpg 块。"""
    bs = 4096
    sb = bytearray(1024)
    sb[0x04:0x08] = (groups * bpg).to_bytes(4, "little")      # s_blocks_count_lo
    sb[0x14:0x18] = (0).to_bytes(4, "little")                 # s_first_data_block
    sb[0x18:0x1C] = (2).to_bytes(4, "little")                 # s_log_block_size：1024 << 2
    sb[0x20:0x24] = bpg.to_bytes(4, "little")                 # s_blocks_per_group
    sb[0x38:0x3A] = P.EXT4_MAGIC.to_bytes(2, "little")
    sb[0x64:0x68] = (P.RO_COMPAT_SPARSE_SUPER | P.RO_COMPAT_METADATA_CSUM).to_bytes(4, "little")
    sb[0x160:0x164] = flags.to_bytes(4, "little")
    sb[0x178:0x180] = kbytes.to_bytes(8, "little")
    with open(path, "wb") as f:
        f.truncate(groups * bpg * bs)
        for i, off in enumerate(P.superblock_offsets(bytes(sb))):
            copy = bytearray(sb)
            copy[0x5A:0x5C] = (0 if i == 0 else off // (bpg * bs)).to_bytes(2, "little")   # s_block_group_nr
            copy[0x3FC:0x400] = P.crc32c_raw(bytes(copy[:0x3FC])).to_bytes(4, "little")
            f.seek(off)
            f.write(copy)
    return path


def read_sb(path, off):
    with open(path, "rb") as f:
        f.seek(off)
        return f.read(1024)


class Quiet(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-test-blank-"))
        for target in ((C, "info"), (C, "warn"), (P, "_say")):
            p = mock.patch.object(target[0], target[1], lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, str(self.tmp), True)


class SuperblockTest(Quiet):
    def test_crc32c(self):
        # 标准 CRC-32C 检验值 0xE3069283 是初值 ~0、最后取反的结果；ext4 存的不取反
        self.assertEqual(P.crc32c_raw(b"123456789") ^ 0xFFFFFFFF, 0xE3069283)

    def test_offsets(self):
        f = fake_ext4(self.tmp / "a.img", groups=10)
        offs = P.superblock_offsets(read_sb(f, 1024))
        g = 8 * 4096
        self.assertEqual(offs, [1024, 1 * g, 3 * g, 5 * g, 7 * g, 9 * g])

    def test_normalize(self):
        f = fake_ext4(self.tmp / "a.img", groups=4)
        offs = P.superblock_offsets(read_sb(f, 1024))
        self.assertEqual(P.normalize_blank_superblocks(f), len(offs))
        for off in offs:
            sb = read_sb(f, off)
            self.assertEqual(int.from_bytes(sb[0x160:0x164], "little"), P.EXT2_FLAGS_UNSIGNED_HASH)
            self.assertEqual(sb[0x178:0x180], bytes(8))
            self.assertEqual(int.from_bytes(sb[0x3FC:0x400], "little"), P.crc32c_raw(sb[:0x3FC]))
        self.assertEqual(int.from_bytes(read_sb(f, offs[1])[0x5A:0x5C], "little"), 1)   # 备份的组号不动
        before = hashlib.sha256(f.read_bytes()).hexdigest()
        self.assertEqual(P.normalize_blank_superblocks(f), 0)                          # 已经规范的不再改
        self.assertEqual(hashlib.sha256(f.read_bytes()).hexdigest(), before)

    def test_normalize_dry_run(self):
        f = fake_ext4(self.tmp / "a.img", groups=4)
        before = hashlib.sha256(f.read_bytes()).hexdigest()
        n = len(P.superblock_offsets(read_sb(f, 1024)))
        self.assertEqual(P.normalize_blank_superblocks(f, dry_run=True), n)             # 只数，不写
        self.assertEqual(hashlib.sha256(f.read_bytes()).hexdigest(), before)
        P.normalize_blank_superblocks(f)
        self.assertEqual(P.normalize_blank_superblocks(f, dry_run=True), 0)

    def test_refuses_non_ext4(self):
        f = self.tmp / "zero.img"
        f.write_bytes(bytes(8192))
        with self.assertRaises(P.ProvisionError):
            P.normalize_blank_superblocks(f)
        g = fake_ext4(self.tmp / "b.img", groups=4)
        with open(g, "r+b") as fh:                                                     # 备份坏了：不静默跳过
            fh.seek(8 * 4096 + 0x38)
            fh.write(b"\0\0")
        with self.assertRaises(P.ProvisionError):
            P.normalize_blank_superblocks(g)


class ChooseTest(Quiet):
    def env(self, **kw):
        base = {k: v for k, v in os.environ.items() if k not in ("PSL_PROVISION_MKFS", "PSL_PROVISION_RUNNER")}
        base.update(kw)
        return mock.patch.dict(os.environ, base, clear=True)

    def test_backend_env(self):
        with self.env():
            self.assertEqual(P.mkfs_backend(), "auto")
        with self.env(PSL_PROVISION_RUNNER="builder"):
            self.assertEqual(P.mkfs_backend(), "auto")
        with self.env(PSL_PROVISION_RUNNER="docker"):                 # provision 测试的 docker 运行方式沿用它
            self.assertEqual(P.mkfs_backend(), "docker")
        with self.env(PSL_PROVISION_RUNNER="docker", PSL_PROVISION_MKFS="host"):
            self.assertEqual(P.mkfs_backend(), "host")
        with self.env(PSL_PROVISION_MKFS="podman"):
            with self.assertRaises(P.ProvisionError):
                P.mkfs_backend()

    def probes(self, host, builder):
        docker = mock.Mock(side_effect=AssertionError("auto 不该探测 docker"))
        return mock.patch.dict(P._MKFS_PROBES, {"host": lambda: host, "builder": lambda: builder, "docker": docker})

    def test_auto_order_never_docker(self):
        with self.probes((True, "h"), (True, "b")):
            self.assertEqual(P.choose_mkfs("auto"), ("host", "h"))
        with self.probes((False, "no host"), (True, "b")):
            self.assertEqual(P.choose_mkfs("auto"), ("builder", "b"))
        with self.probes((False, "no host"), (False, "no vm")):
            b, why = P.choose_mkfs("auto")
            self.assertIsNone(b)
            self.assertIn("no host", why)
            self.assertIn("no vm", why)
            self.assertIn("PSL_PROVISION_MKFS=docker", why)

    def test_explicit(self):
        with self.probes((False, "no host"), (True, "b")):
            self.assertEqual(P.choose_mkfs("host"), (None, "host：no host"))
            self.assertEqual(P.choose_mkfs("builder"), ("builder", "b"))

    def test_pinned_version(self):
        lock = self.tmp / "packages.lock"
        lock.write_text("#db x\ncore e2fsprogs 1.47.4-1 e2fsprogs-1.47.4-1-aarch64.pkg.tar.xz ab\n")
        with mock.patch.object(C, "stagea_paths", lambda: {"packages_lock": lock}):
            self.assertEqual(P.pinned_e2fsprogs_version(), "1.47.4")

    def fake_sbin(self, version):
        d = self.tmp / ("sbin-" + version)
        d.mkdir()
        f = d / "mkfs.ext4"
        f.write_text("#!/bin/sh\necho 'mke2fs %s (6-Mar-2025)' >&2\n" % version)
        f.chmod(0o755)
        return d

    def test_host_version_must_match_lock(self):
        with mock.patch.object(P, "pinned_e2fsprogs_version", lambda: "1.47.4"):
            with mock.patch.dict(os.environ, {"PSL_E2FS_SBIN": str(self.fake_sbin("1.47.4"))}):
                self.assertTrue(P.host_mkfs_available()[0])
            with mock.patch.dict(os.environ, {"PSL_E2FS_SBIN": str(self.fake_sbin("1.47.2"))}):
                ok, why = P.host_mkfs_available()
                self.assertFalse(ok)
                self.assertIn("1.47.2", why)
            with mock.patch.dict(os.environ, {"PSL_E2FS_SBIN": str(self.tmp / "none")}):
                self.assertFalse(P.host_mkfs_available()[0])

    def test_builder_probe(self):
        with mock.patch.dict(os.environ, {"PSL_BUILDER_DIR": str(self.tmp / "builder")}), \
                mock.patch.object(BL, "read_info", lambda p: {}):
            self.assertFalse(P.builder_mkfs_available()[0])
        with mock.patch.dict(os.environ, {"PSL_BUILDER_DIR": str(self.tmp / "builder")}), \
                mock.patch.object(BL, "read_info", lambda p: {"initialized": "2026-12-12T00:00:00Z"}):
            self.assertTrue(P.builder_mkfs_available()[0])

    def test_builder_probe_in_source_checkout(self):
        """源码检出里（WORK 有 .git）Paths() 拒绝：只算“不能用”，不抛出。"""
        with mock.patch.object(BL, "builder_dir", mock.Mock(side_effect=C.PslError("x"))):
            self.assertFalse(P.builder_mkfs_available()[0])


class BackendArgsTest(Quiet):
    def test_shared_args(self):
        a = P.blank_mkfs_args("psl_var0")
        u = P.blank_uuid("psl_var0")
        self.assertEqual(u, P.blank_uuid("psl_var0"))
        self.assertNotEqual(u, P.blank_uuid("psl_home"))
        self.assertEqual(a, ["-q", "-F", "-b", "4096", "-L", "psl_var0", "-U", u,
                             "-E", "hash_seed=%s,lazy_itable_init=0,lazy_journal_init=0" % u])
        s = P._blank_script("x.tmp", 16 << 20, "psl_var0")
        self.assertIn("truncate -s %d /w/x.tmp" % (16 << 20), s)
        self.assertIn("mkfs.ext4 " + " ".join(a) + " /w/x.tmp", s)

    def test_bad_args(self):
        for size, label in ((4096 * 1000 + 1, "ok"), (1 << 20, "ok"), (16 << 20, "bad label!")):
            with self.assertRaises(P.ProvisionError):
                P.make_blank_ext4(self.tmp / "x", size, label, backend="host")

    def test_builder_backend(self):
        seen = {}

        def sdk_run(cmd, mounts, env, name, workdir, caches, capture):
            seen.update(cmd=cmd, mounts=mounts, env=env, caches=caches)
            host, inside, mode = mounts[0]
            self.assertEqual((inside, mode), ("/w", "out"))
            tmpname = cmd[2].split("/w/")[1].split(";")[0]
            fake_ext4(Path(host) / tmpname)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(BL, "sdk_run", sdk_run):
            out = P.make_blank_ext4(self.tmp / "img" / "psl_meta.ext4", 16 << 20, "psl_meta", backend="builder")
        self.assertEqual(seen["env"], {"E2FSPROGS_FAKE_TIME": str(P.BLANK_FAKE_TIME)})
        self.assertFalse(seen["caches"])
        self.assertIn(" ".join(P.blank_mkfs_args("psl_meta")), seen["cmd"][2])
        self.assertEqual(int.from_bytes(read_sb(out, 1024)[0x160:0x164], "little"), P.EXT2_FLAGS_UNSIGNED_HASH)
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["psl_meta.ext4"])   # 临时目录收拾干净

    def test_builder_failure_is_reported(self):
        cp = subprocess.CompletedProcess([], 1, "", "mkfs.ext4: boom")
        with mock.patch.object(BL, "sdk_run", lambda *a, **k: cp):
            with self.assertRaisesRegex(P.ProvisionError, "boom"):
                P.make_blank_ext4(self.tmp / "img" / "x.ext4", 16 << 20, "x", backend="builder")
        self.assertEqual(list((self.tmp / "img").iterdir()), [])

    def test_docker_only_when_asked(self):
        calls = []

        def docker(*args, **kw):
            calls.append(args)
            vol = args[args.index("-v") + 1].split(":")[0]
            fake_ext4(Path(vol) / args[-1].split("/w/")[1].split(";")[0])
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(C, "docker", docker):
            P.make_blank_ext4(self.tmp / "d" / "psl_home.ext4", 16 << 20, "psl_home", backend="docker")
        self.assertEqual(len(calls), 1)
        self.assertIn("E2FSPROGS_FAKE_TIME=%d" % P.BLANK_FAKE_TIME, calls[0])
        self.assertIn(C.SDK_IMAGE, calls[0])


@unittest.skipUnless(HOST_OK, "宿主没有和阶段 A 同一版本的 e2fsprogs（%s）" % P.host_mkfs_available()[1])
class HostMkfsTest(Quiet):
    def test_bytes_are_fixed(self):
        a = P.make_blank_ext4(self.tmp / "a" / "psl_meta.ext4", 16 << 20, "psl_meta", backend="host")
        b = P.make_blank_ext4(self.tmp / "b" / "psl_meta.ext4", 16 << 20, "psl_meta", backend="host")
        ha, hb = (hashlib.sha256(x.read_bytes()).hexdigest() for x in (a, b))
        self.assertEqual(ha, hb)
        self.assertEqual(ha, PSL_META_16M_SHA256)
        sbin = P.e2fs_sbin()
        env = dict(os.environ, E2FSPROGS_FAKE_TIME=str(P.BLANK_FAKE_TIME))
        self.assertEqual(subprocess.run([str(sbin / "e2fsck"), "-fn", str(a)], capture_output=True, env=env).returncode, 0)
        head = subprocess.run([str(sbin / "dumpe2fs"), "-h", str(a)], capture_output=True, text=True).stdout
        self.assertIn("unsigned_directory_hash", head)
        self.assertNotIn("Lifetime writes", head)
        self.assertIn("Filesystem volume name:   psl_meta", head)
        self.assertIn("Filesystem UUID:          " + P.blank_uuid("psl_meta"), head)
        self.assertIn("Block size:               4096", head)

    def test_install_without_images(self):
        """小号模拟设备上不给 var / home / meta 镜像：生成空白镜像、执行安装，写进分区的就是这些镜像，不调用 docker。"""
        dev_dir = self.tmp / "dev"
        sim = simdev.create(dev_dir, small=True, unlocked=True)
        root = simdev.make_test_image(self.tmp / "root.ext4", 1 << 20, "psl-root")
        dev = P.open_sim_device(str(dev_dir), wait_timeout=2)
        opts = dict(kit=None, init_boot=None, root_mode="rw", vbmeta="keep", no_reboot=False, reinstall=False,
                    skip_battery_check=False, vbmeta_digest=sim.kit_vbmeta_digest(), init_boot_unverified=False,
                    rootfs=str(root), meta_image=None, home_image=None, var_image=None)
        with mock.patch.dict(os.environ, {"PSL_PROVISION_MKFS": "auto"}), \
                mock.patch.object(C, "docker", mock.Mock(side_effect=AssertionError("不该调用 docker"))), \
                mock.patch.object(BL, "sdk_run", mock.Mock(side_effect=AssertionError("宿主能用时不该开 Builder VM"))):
            plan, _ctx = P.plan_install(dev, opts)
            self.assertTrue(plan.ok, [(r["id"], r["message"]) for r in plan.preflight if not r["ok"]])
            P.execute_install(dev, plan)
        images = dev.work_dir / "images"
        sup = dev_dir / "parts" / "super.img"
        md = lp.read_metadata(sup)
        for name in ("psl_meta", "psl_home", "psl_var0"):
            img = images / (name + ".ext4")
            out = self.tmp / ("rb-" + name)
            lp.read_partition(sup, md, name, out)
            self.assertEqual(out.read_bytes(), img.read_bytes(), name)
        self.assertEqual(hashlib.sha256((images / "psl_meta.ext4").read_bytes()).hexdigest(), PSL_META_16M_SHA256)


class SessionTest(Quiet):
    def ctx(self, **opts):
        from types import SimpleNamespace
        layout = {"psl": {"partitions": [{"name": n, "size": 16 << 20} for n, _ in P.BLANK_IMAGES]}}
        return SimpleNamespace(opts=dict(opts), failed=[], dev=SimpleNamespace(work_dir=self.tmp / "w", layout=layout))

    def test_builder_session_only_when_needed(self):
        vm = mock.MagicMock()
        with mock.patch.object(BL, "vm_session", vm):
            P._blank_session(self.ctx(_mkfs_probe=("builder", "b")))
            self.assertEqual(vm.call_count, 1)                   # 要在虚拟机里生成：三个镜像共用一次开机
            P._blank_session(self.ctx(_mkfs_probe=("host", "h")))
            P._blank_session(self.ctx(_mkfs_probe=(None, "x")))
            P._blank_session(self.ctx(_mkfs_probe=("builder", "b"), meta_image="m", home_image="h", var_image="v"))
            c = self.ctx(_mkfs_probe=("builder", "b"))
            c.failed.append("3")
            P._blank_session(c)
            img = self.tmp / "w" / "images"
            img.mkdir(parents=True)
            for n, _ in P.BLANK_IMAGES:                          # 都已经生成过：不开机
                with open(img / (n + ".ext4"), "wb") as f:
                    f.truncate(16 << 20)
            with mock.patch.object(P, "_image_fs", lambda path: {"type": "ext4"}):
                P._blank_session(self.ctx(_mkfs_probe=("builder", "b")))
            self.assertEqual(vm.call_count, 1)


class CachedImageTest(Quiet):
    def ctx(self):
        from types import SimpleNamespace
        layout = {"psl": {"partitions": [{"name": "psl_meta", "size": 4 * 8 * 4096}]}}
        return SimpleNamespace(opts={}, failed=[], dev=SimpleNamespace(work_dir=self.tmp / "w", layout=layout))

    def test_reused_as_is_with_warning_when_stale(self):
        """状态目录里已有的镜像直接沿用、不改写；超级块和现在生成的不同（旧的 Docker 镜像）时给警告。"""
        img = self.tmp / "w" / "images" / "psl_meta.ext4"
        img.parent.mkdir(parents=True)
        fake_ext4(img, groups=4)                                              # 有符号哈希、写入量不为 0：旧样子
        before = hashlib.sha256(img.read_bytes()).hexdigest()
        warns = []
        with mock.patch.object(P, "_image_fs", lambda path: {"type": "ext4"}), \
                mock.patch.object(C, "warn", warns.append), \
                mock.patch.object(P, "make_blank_ext4", mock.Mock(side_effect=AssertionError("不该重新生成"))):
            self.assertEqual(P._blank_image(self.ctx(), "psl_meta", "meta_image", []), img)
            self.assertEqual(hashlib.sha256(img.read_bytes()).hexdigest(), before)
            self.assertEqual(len(warns), 1)
            self.assertIn("删掉这个文件", warns[0])
            P.normalize_blank_superblocks(img)                                # 现在的样子：不再警告
            P._blank_image(self.ctx(), "psl_meta", "meta_image", [])
            self.assertEqual(len(warns), 1)


class NoBackendTest(Quiet):
    def test_plan_reports_and_never_calls_docker(self):
        dev_dir = self.tmp / "dev"
        sim = simdev.create(dev_dir, small=True, unlocked=True)
        root = simdev.make_test_image(self.tmp / "root.ext4", 1 << 20, "psl-root")
        dev = P.open_sim_device(str(dev_dir), wait_timeout=2)
        opts = dict(kit=None, init_boot=None, root_mode="rw", vbmeta="keep", no_reboot=False, reinstall=False,
                    skip_battery_check=False, vbmeta_digest=sim.kit_vbmeta_digest(), init_boot_unverified=False,
                    rootfs=str(root), meta_image=None, home_image=None, var_image=None)
        with mock.patch.dict(os.environ, {"PSL_PROVISION_MKFS": "auto"}), \
                mock.patch.dict(P._MKFS_PROBES, {"host": lambda: (False, "没有宿主工具"),
                                                 "builder": lambda: (False, "没有虚拟机"),
                                                 "docker": mock.Mock(side_effect=AssertionError("不该探测 docker"))}), \
                mock.patch.object(C, "docker", mock.Mock(side_effect=AssertionError("不该调用 docker"))):
            plan, _ctx = P.plan_install(dev, opts)
        self.assertFalse(plan.ok)
        msgs = " ".join(r["message"] for r in plan.preflight if not r["ok"])
        self.assertIn("--meta-image", msgs)
        self.assertIn("PSL_PROVISION_MKFS=docker", msgs)


if __name__ == "__main__":
    unittest.main()
