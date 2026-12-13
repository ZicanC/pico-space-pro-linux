"""psl/emu.py 的纯函数与文件逻辑（不需要 Docker、不读 stageA，几百毫秒）。

覆盖 DESIGN §7 “命令行拼装、凭据编码”：模块闭包、newc 归档、tmpfiles 凭据往返、内核命令行长度、QEMU/docker 参数、
后端描述的查找顺序与校验、实例名校验、rootfs 快照与共用文件清理、锁。
"""
import base64
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import emu  # noqa: E402

PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleExampleExampleExampleExampleExampleEx psl-devtools"


def quiet():
    """emu 的 info/warn/debug 写 stderr；测试里静音。"""
    stack = contextlib.ExitStack()
    for fn in ("info", "warn", "debug"):
        stack.enter_context(mock.patch.object(C, fn, lambda *a, **k: None))
    return stack


def parse_newc(data):
    """测试用的 newc 读取器：[(name, mode, uid, gid, mtime, data)]，并检查 4 字节对齐。"""
    out, off = [], 0
    while True:
        assert off % 4 == 0, "头部没有 4 字节对齐：%d" % off
        hdr = data[off:off + 110]
        assert hdr[:6] == b"070701", hdr[:6]
        f = [int(hdr[6 + 8 * i:14 + 8 * i], 16) for i in range(13)]
        namesize, size = f[11], f[6]
        name = data[off + 110:off + 110 + namesize - 1].decode()
        off += 110 + namesize
        off += (-off) % 4
        body = data[off:off + size]
        off += size
        off += (-off) % 4
        if name == "TRAILER!!!":
            return out, off
        out.append((name, f[1], f[2], f[3], f[5], body))


class NameTest(unittest.TestCase):
    def test_valid_and_invalid_names(self):
        for n in ("default", "emu-dev", "a", "a.b_c-1", "x" * 32, "0"):
            self.assertEqual(emu.check_name(n), n)
        self.assertEqual(emu.check_name(None), "default")
        for n in ("_base", "_cache", "_lock", ".hidden", "-x", "A", "a/b", "../x", "x" * 33, "a b", "émulateur"):
            with self.assertRaises(C.PslError, msg=n):
                emu.check_name(n)

    def test_instance_paths_never_collide_with_shared_dirs(self):
        self.assertEqual(emu.instance_dir("emu-dev"), emu.STATE_ROOT / "emu-dev")
        self.assertEqual(emu.serial_log_path("emu-dev"), emu.STATE_ROOT / "emu-dev" / "serial.log")
        self.assertEqual(emu.container_name("emu-dev"), "psl-emu-emu-dev")
        for shared in (emu.BASE_DIR, emu.CACHE_DIR, emu.LOCK_DIR):
            self.assertEqual(shared.parent, emu.STATE_ROOT)
            self.assertIsNone(emu.NAME_RE.match(shared.name), "%s 不应是合法的实例名" % shared.name)


class ModuleTest(unittest.TestCase):
    DEP = ("kernel/drivers/block/zram/zram.ko: kernel/mm/zsmalloc.ko kernel/lib/lz4/lz4_compress.ko\n"
           "kernel/mm/zsmalloc.ko:\n"
           "kernel/lib/lz4/lz4_compress.ko:\n"
           "kernel/drivers/block/virtio_blk.ko:\n"
           "kernel/fs/foo.ko.xz:\n"
           "kernel/a.ko: kernel/b.ko\n"
           "kernel/b.ko: kernel/a.ko\n")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / "modules.dep").write_text(self.DEP)
        (self.d / "modules.builtin").write_text("kernel/drivers/virtio/virtio.ko\n")
        for rel in ("kernel/drivers/block/zram/zram.ko", "kernel/mm/zsmalloc.ko", "kernel/lib/lz4/lz4_compress.ko",
                    "kernel/drivers/block/virtio_blk.ko"):
            p = self.d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(("ELF? %s" % rel).encode())

    def tearDown(self):
        self.tmp.cleanup()

    def test_closure_puts_dependencies_first(self):
        clo = emu.module_closure(self.d, ["virtio_blk", "zram", "zsmalloc"])
        self.assertEqual([r.rsplit("/", 1)[-1] for r, _ in clo],
                         ["virtio_blk.ko", "zsmalloc.ko", "lz4_compress.ko", "zram.ko"])
        self.assertEqual(dict(clo)["kernel/drivers/block/zram/zram.ko"],
                         ["kernel/mm/zsmalloc.ko", "kernel/lib/lz4/lz4_compress.ko"])
        self.assertEqual([r for r, _ in emu.module_closure(self.d, ["lz4-compress"])],
                         ["kernel/lib/lz4/lz4_compress.ko"])

    def test_builtin_missing_compressed_and_cycles(self):
        with quiet():
            self.assertEqual(emu.module_closure(self.d, ["virtio"]), [])
        for names in (["nosuch"], ["foo"], ["a"]):
            with self.assertRaises(C.PslError, msg=names):
                emu.module_closure(self.d, names)
        self.assertEqual(emu.modname("x/y/lz4-compress.ko.zst"), "lz4_compress")

    def test_vendor_ramdisk_entries_android_layout(self):
        clo = emu.module_closure(self.d, ["virtio_blk", "zram"])
        ents = emu.vendor_ramdisk_entries(self.d, clo)
        self.assertEqual(ents[:2], [("lib", 0o040755, None), ("lib/modules", 0o040755, None)])
        files = {n: data for n, _m, data in ents[2:]}
        self.assertEqual(sorted(files), [n for n, _m, _d in ents[2:]], "文件按路径排序")
        self.assertEqual(files["lib/modules/modules.load"].decode().split(),
                         ["virtio_blk.ko", "zsmalloc.ko", "lz4_compress.ko", "zram.ko"])
        self.assertIn("/lib/modules/zram.ko: /lib/modules/zsmalloc.ko /lib/modules/lz4_compress.ko",
                      files["lib/modules/modules.dep"].decode().splitlines())
        self.assertEqual(files["lib/modules/zram.ko"], b"ELF? kernel/drivers/block/zram/zram.ko")

    def test_newc_is_deterministic_and_aligned(self):
        ents = emu.vendor_ramdisk_entries(self.d, emu.module_closure(self.d, ["zram"]))
        a, b = emu.newc_archive(ents), emu.newc_archive(list(ents))
        self.assertEqual(a, b)
        self.assertEqual(len(a) % 512, 0)
        parsed, end = parse_newc(a)
        self.assertTrue(all(x == 0 for x in a[end:]), "TRAILER 之后只有补齐的 0")
        self.assertEqual([p[0] for p in parsed], [e[0] for e in ents])
        for (name, mode, uid, gid, mtime, body), (_n, emode, edata) in zip(parsed, ents):
            self.assertEqual((mode, uid, gid, mtime), (emode, 0, 0, emu.VR_EPOCH), name)
            self.assertEqual(body, edata or b"", name)
        self.assertNotEqual(emu.newc_archive(ents, mtime=1), a)

    def test_vendor_ramdisk_key_covers_module_bytes(self):
        ents = emu.vendor_ramdisk_entries(self.d, emu.module_closure(self.d, ["zram"]))
        cpio = emu.newc_archive(ents)
        key, kh = emu.vendor_ramdisk_key("k" * 64, ["zram"], ents, cpio)
        self.assertEqual(sorted(key["module_sha256"]), ["lz4_compress.ko", "zram.ko", "zsmalloc.ko"])
        self.assertEqual(len(kh), 16)
        (self.d / "kernel/mm/zsmalloc.ko").write_bytes(b"rebuilt with other =m options")
        ents2 = emu.vendor_ramdisk_entries(self.d, emu.module_closure(self.d, ["zram"]))
        _key2, kh2 = emu.vendor_ramdisk_key("k" * 64, ["zram"], ents2, emu.newc_archive(ents2))
        self.assertNotEqual(kh, kh2, "模块内容变了，缓存键必须变")
        _key3, kh3 = emu.vendor_ramdisk_key("k" * 64, ["zram", "virtio_blk"], ents, cpio)
        self.assertNotEqual(kh, kh3, "后端的 vendor_modules 变了，缓存键必须变")


class CredentialTest(unittest.TestCase):
    def decode_tmpfiles(self, text):
        files = {}
        for line in text.splitlines():
            typ, path, mode, user, group, age, arg = line.split(" ", 6)
            self.assertEqual((typ, mode, user, group, age), ("f+~", "0644", "root", "root", "-"), line)
            files[path] = base64.b64decode(arg).decode()
        return files

    def test_tmpfiles_round_trip(self):
        text = emu.guest_tmpfiles(PUBKEY + "\n", "copro-sim")
        arg = emu.credential_arg("tmpfiles.extra", text)
        self.assertTrue(arg.startswith("systemd.set_credential_binary=tmpfiles.extra:"))
        self.assertEqual(base64.b64decode(arg.split(":", 1)[1]).decode(), text)
        files = self.decode_tmpfiles(text)
        self.assertEqual(files["/etc/psl/emulator"], "copro-sim\n")
        self.assertEqual(files[emu.EMU_KEYS_DIR + "/psl"], PUBKEY + "\n")
        dropin = files[emu.SSHD_DROPIN_PATH]
        self.assertIn("AuthorizedKeysFile .ssh/authorized_keys /etc/ssh/authorized_keys.d/%u "
                      + emu.EMU_KEYS_DIR + "/%u\n", dropin)

    def test_image_key_location_is_left_alone(self):
        text = emu.guest_tmpfiles(PUBKEY, "none")
        self.assertNotIn("/etc/ssh/authorized_keys.d/", "".join(l.split(" ")[1] for l in text.splitlines()))
        self.assertFalse([l for l in text.splitlines() if not l.startswith("f+~ ")], "不写 d 行")
        # sshd 只认第一个 AuthorizedKeysFile：drop-in 必须排在镜像的 10-psl.conf 前面
        self.assertLess(Path(emu.SSHD_DROPIN_PATH).name, "10-psl.conf")

    def test_bad_inputs_rejected(self):
        for key, marker in (("", "none"), ("ssh-ed25519 A\nssh-rsa B", "none"), ("not a key", "none"),
                            (PUBKEY, "two words"), (PUBKEY, 5), (PUBKEY, "")):
            with self.assertRaises(C.PslError, msg=(key, marker)):
                emu.guest_tmpfiles(key, marker)


class CmdlineTest(unittest.TestCase):
    BE = {"name": "t", "guest_marker": "copro-sim", "cmdline_extra": []}

    def creds(self, s):
        out = {}
        for p in s.split(" "):
            if p.startswith("systemd.set_credential_binary="):
                name, b64 = p.split("=", 1)[1].split(":", 1)
                out[name] = base64.b64decode(b64).decode()
        return out

    def test_length_with_backend_extra(self):
        extra = ["psl.test%02d=%s" % (i, "x" * 20) for i in range(25)]          # 后端追加 800 字节
        self.assertEqual(len(" ".join(extra)) + 1, 800)
        s = emu.kernel_cmdline(PUBKEY, dict(self.BE, cmdline_extra=extra))
        self.assertLess(len(s), 2048)
        self.assertTrue(s.startswith("console=ttyAMA0 panic=-1 psl.root=label:pslroot"))
        self.assertIn(" psl.test24=", s)
        self.assertLess(len(emu.kernel_cmdline(PUBKEY, self.BE, legacy_getty=True)), 2048)
        with self.assertRaises(C.PslError):
            emu.kernel_cmdline(PUBKEY, dict(self.BE, cmdline_extra=["y" * 1000]), legacy_getty=True)

    def test_emulator_only_adjustments(self):
        s = emu.kernel_cmdline(PUBKEY, self.BE)
        self.assertIn("systemd.mask=psl-remoteproc.service", s)
        self.assertNotIn("serial-getty", s, "镜像有自己的 getty 覆盖版本时不加旧补丁")
        creds = self.creds(s)
        dropin = creds["systemd.unit-dropin.psl-zram.service~psl-emu"]
        for line in ("Restart=on-failure", "RestartSec=5", "StartLimitBurst=4"):
            self.assertIn(line + "\n", dropin)
        self.assertIn("$${z##*/}", dropin, "unit 文件里的 $ 要写成 $$")
        self.assertEqual(self.decode_marker(creds), "copro-sim\n")
        legacy = emu.kernel_cmdline(PUBKEY, self.BE, legacy_getty=True)
        self.assertIn("systemd.mask=serial-getty@ttyGS0.service", legacy)
        self.assertIn("systemd.extra-unit.serial-getty@ttyAMA0.service", self.creds(legacy))

    def decode_marker(self, creds):
        for line in creds["tmpfiles.extra"].splitlines():
            if line.split(" ")[1] == emu.MARKER_PATH:
                return base64.b64decode(line.split(" ", 6)[6]).decode()
        return None

    def test_getty_override_detection(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self.assertIsNone(emu.image_has_getty_override(d))
            (d / "tree.list").write_text("-rw-r--r-- 0 0 1725 1.0 ./etc/systemd/system/serial-getty@.service -> \n")
            self.assertTrue(emu.image_has_getty_override(d))
            (d / "tree.list").write_text("-rw-r--r-- 0 0 1502 1.0 ./usr/lib/systemd/system/serial-getty@.service -> \n")
            self.assertFalse(emu.image_has_getty_override(d))
        with mock.patch.dict(os.environ, {"PSL_EMU_GETTY_UNIT": "auto"}):
            self.assertEqual([emu.legacy_getty_wanted(x) for x in (True, False, None)], [False, True, False])
        with mock.patch.dict(os.environ, {"PSL_EMU_GETTY_UNIT": "1"}):
            self.assertTrue(emu.legacy_getty_wanted(True))
        with mock.patch.dict(os.environ, {"PSL_EMU_GETTY_UNIT": "0"}):
            self.assertFalse(emu.legacy_getty_wanted(False))


class ArgvTest(unittest.TestCase):
    CFG = {"name": "emu-dev", "container": "psl-emu-emu-dev", "image": "psl-emu-qemu:1", "backend": "none",
           "cpu": "max,pauth-impdef=on", "qemu_binary": None, "qemu_args": ["-device", "x,state={state},n={name}"],
           "smp": 4, "memory": 2048, "port": 2250, "cmdline": "console=ttyAMA0", "virtfs_model": "none",
           "base_dir": "/h/out/emu/_base", "base_mount": "/base", "state_dir": "/h/out/emu/emu-dev",
           "share": "/h/out/emu/emu-dev/share"}

    def opt(self, argv, flag):
        return [argv[i + 1] for i, a in enumerate(argv) if a == flag]

    def test_machine_and_accel_from_backend(self):
        a = emu.qemu_argv(self.CFG)
        self.assertEqual(self.opt(a, "-M"), ["virt"])
        self.assertEqual(self.opt(a, "-accel"), ["tcg,thread=multi"])
        a = emu.qemu_argv(dict(self.CFG, machine="virt,gic-version=3", accel="tcg,thread=single"))
        self.assertEqual(self.opt(a, "-M"), ["virt,gic-version=3"])
        self.assertEqual(self.opt(a, "-accel"), ["tcg,thread=single"])
        self.assertTrue(emu._QEMU_OPT_RE["qemu_machine"].match("virt,gic-version=3"))
        for bad in ("pc", "virt -device x", "virt,", "virt,a=b c"):
            self.assertFalse(emu._QEMU_OPT_RE["qemu_machine"].match(bad), bad)
        for bad in ("kvm", "hvf", "tcg,thread"):
            self.assertFalse(emu._QEMU_OPT_RE["qemu_accel"].match(bad), bad)

    def test_qemu_argv(self):
        a = emu.qemu_argv(self.CFG)
        self.assertEqual(a[0], "qemu-system-aarch64")
        self.assertEqual(self.opt(a, "-kernel"), ["/emu/kernel"])
        self.assertEqual(self.opt(a, "-initrd"), ["/emu/initrd.img"])
        self.assertEqual(self.opt(a, "-cpu"), ["max,pauth-impdef=on"])
        drive = self.opt(a, "-drive")[0]
        self.assertIn("file=/emu/root.qcow2", drive)
        self.assertIn("discard=unmap", drive)
        self.assertIn("detect-zeroes=unmap", drive)
        self.assertIn("hostfwd=tcp::2250-:22", self.opt(a, "-netdev")[0])
        self.assertIn("security_model=none,", self.opt(a, "-virtfs")[0])
        self.assertNotIn("fmode", self.opt(a, "-virtfs")[0])
        self.assertEqual(a[-2:], ["-device", "x,state=/emu,n=emu-dev"])
        self.assertIn("-no-reboot", a)
        m = emu.qemu_argv(dict(self.CFG, virtfs_model="mapped-xattr"))
        self.assertIn("security_model=mapped-xattr,id=share,fmode=0644,dmode=0755", self.opt(m, "-virtfs")[0])

    def test_docker_run_argv(self):
        a = emu.docker_run_argv(self.CFG)
        self.assertEqual(a[:4], ["run", "-d", "--name", "psl-emu-emu-dev"])
        self.assertNotIn("--platform", a, "QEMU 容器按 Docker 的本机平台运行")
        vols = self.opt(a, "-v")
        self.assertIn("/h/out/emu/_base:/base:ro", vols)
        self.assertIn("/h/out/emu/emu-dev:/emu", vols)
        self.assertIn("/h/out/emu/emu-dev/share:/share", vols)
        self.assertIn("%s:/opt/psl-emu:ro" % emu.SCRIPTS_DIR, vols)
        self.assertFalse([v for v in vols if "stageA" in v], "快照模式下容器不碰 stageA")
        self.assertEqual(self.opt(a, "-p"), ["127.0.0.1:2250:2250"])
        self.assertIn("psl.emu=emu-dev", self.opt(a, "--label"))
        i = a.index("psl-emu-qemu:1")
        self.assertEqual(a[i + 1:i + 3], ["bash", "/opt/psl-emu/run-qemu.sh"])
        self.assertEqual(a[i + 3:], emu.qemu_argv(self.CFG))
        legacy = emu.docker_run_argv(dict(self.CFG, base_dir="/w/stageA/out/rootfs", base_mount="/rootfs"))
        self.assertIn("/w/stageA/out/rootfs:/rootfs:ro", self.opt(legacy, "-v"))

    def test_docker_run_cause(self):
        c = emu.docker_run_cause
        self.assertIn("2250", c("Bind for 127.0.0.1:2250 failed: port is already allocated", 2250, "psl-emu-x"))
        self.assertIn("容器名", c('Conflict. The container name "/psl-emu-x" is already in use by container "ab"',
                                2250, "psl-emu-x"))
        self.assertIn("镜像", c("Unable to find image 'nosuch:1' locally", 2250, "psl-emu-x"))
        self.assertIn("挂载", c("invalid mount config for type bind: bind source path does not exist", 1, "c"))
        self.assertIn("docker 的输出", c("something else", 1, "c"))


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.local = root / "local" / "emu" / "backends"
        self.public = root / "emu" / "backends"
        self.local.mkdir(parents=True)
        self.public.mkdir(parents=True)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.object(emu, "LOCAL_BACKENDS_DIR", self.local))
        self.stack.enter_context(mock.patch.object(emu, "BACKEND_DIRS", (self.local, self.public)))

    def tearDown(self):
        self.stack.close()
        self.tmp.cleanup()

    def put(self, d, name, data):
        (d / (name + ".json")).write_text(json.dumps(data))

    def test_search_order_local_before_public(self):
        self.put(self.public, "none", {"description": "public none", "guest_packages": ["psl-emu-guest"]})
        self.put(self.public, "copro-sim", {"description": "public copy"})
        self.assertEqual(emu.default_backend(), "copro-sim")
        self.put(self.local, "copro-sim", {"description": "local", "selftest": {"mean_y_range": [1, 2]}})
        self.assertEqual(emu.list_backends(), ["copro-sim", "none"])
        be = emu.load_backend("copro-sim")
        self.assertEqual(be["description"], "local")
        self.assertTrue(be["local_only"], "local/ 里读到的描述一律 local_only")
        self.assertTrue(be["source"].endswith("local/emu/backends/copro-sim.json") or "local" in be["source"])
        none = emu.load_backend("none")
        self.assertFalse(none["local_only"])
        self.assertEqual((none["guest_marker"], none["guest_units"], none["guest_user_units"], none["selftest"]),
                         ("none", [], [], {}))

    def test_default_backend_without_copro_sim(self):
        self.put(self.public, "none", {})
        self.assertEqual(emu.default_backend(), "none")

    def test_validation(self):
        bad = {
            "marker-int": {"guest_marker": 5},
            "marker-empty": {"guest_marker": ""},
            "marker-space": {"guest_marker": "a b"},
            "units": {"guest_units": "psl-copro-sim.service"},
            "user-units": {"guest_user_units": [1]},
            "avail": {"available": "yes"},
            "range": {"selftest": {"mean_y_range": [2, 1]}},
            "regex": {"selftest": {"system_name_regex": "("}},
            "logs": {"selftest": {"logs": [{"regex": "x"}]}},
            "probe": {"selftest": {"copro_probe": {"args": "lookup", "regex": "x"}}},
            "sel": {"selftest": []},
            "img": {"qemu_image": 3},
        }
        for name, data in bad.items():
            self.put(self.public, name, data)
            with self.assertRaises(C.PslError, msg=name):
                emu.load_backend(name)
        self.put(self.public, "secret", {"local_only": True})
        with self.assertRaises(C.PslError):
            emu.load_backend("secret")
        self.put(self.local, "secret", {"local_only": True})
        self.assertTrue(emu.load_backend("secret")["local_only"])
        for name in ("nosuch", "", "../none", None):
            with self.assertRaises(C.PslError, msg=name):
                emu.load_backend(name)

    def test_current_backend_fills_new_fields(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(emu, "STATE_ROOT", Path(t)):
            with self.assertRaises(C.PslError):
                emu.current_backend("old")
            (Path(t) / "old").mkdir()
            (Path(t) / "old" / "emu.json").write_text(json.dumps(
                {"backend_descriptor": {"name": "copro-sim", "guest_packages": ["psl-emu-guest"]}}))
            be = emu.current_backend("old")
            self.assertEqual((be["guest_packages"], be["guest_units"], be["selftest"]), (["psl-emu-guest"], [], {}))


def qcow2_header(backing, vsize=4 << 30):
    b = backing.encode()
    hdr = b"QFI\xfb" + (3).to_bytes(4, "big") + (104).to_bytes(8, "big") + len(b).to_bytes(4, "big") \
        + (16).to_bytes(4, "big") + vsize.to_bytes(8, "big")
    return hdr + b"\0" * (104 - len(hdr)) + b


class ImagePinTest(unittest.TestCase):
    """PSL_EMU_QEMU_IMAGE：把带设备模型的后端固定在指定的镜像上（同一个标签被别的构建反复改指时用）。"""

    def test_pin_applies_only_to_model_backends(self):
        from unittest import mock
        model = {"name": "m", "qemu_image": "psl-emu-vivian-qemu:1"}
        plain = {"name": "p", "qemu_image": None}
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(emu.IMAGE_PIN_ENV, None)
            self.assertEqual(emu.backend_image(model), "psl-emu-vivian-qemu:1")
            self.assertEqual(emu.backend_image(plain), C.EMU_IMAGE)
            os.environ[emu.IMAGE_PIN_ENV] = " sha256:abc "
            self.assertEqual(emu.backend_image(model), "sha256:abc")
            self.assertEqual(emu.backend_image(plain), C.EMU_IMAGE)      # 不带设备模型的后端不受影响
            os.environ[emu.IMAGE_PIN_ENV] = "  "
            self.assertEqual(emu.backend_image(model), "psl-emu-vivian-qemu:1")
        self.assertEqual(emu.IMAGE_PIN_ENV, "PSL_EMU_QEMU_IMAGE")


class SharedFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "emu"
        self.root.mkdir()
        self.stack = contextlib.ExitStack()
        for attr, sub in (("STATE_ROOT", ""), ("BASE_DIR", "_base"), ("CACHE_DIR", "_cache"), ("LOCK_DIR", "_lock")):
            self.stack.enter_context(mock.patch.object(emu, attr, self.root / sub if sub else self.root))
        self.stack.enter_context(quiet())

    def tearDown(self):
        self.stack.close()
        self.tmp.cleanup()

    def instance(self, name, backing_host=None, qcow2_backing=None, cache=None):
        d = self.root / name
        d.mkdir()
        st = {}
        if backing_host:
            st["overlay"] = {"backing_host": backing_host, "backing": "/base/" + Path(backing_host).name,
                             "snapshot": True}
        if cache:
            st["vendor_ramdisk"] = {"file": cache}
        (d / "emu.json").write_text(json.dumps(st))
        if qcow2_backing:
            (d / "root.qcow2").write_bytes(qcow2_header(qcow2_backing))
        return d

    def test_qcow2_info(self):
        p = self.root / "x.qcow2"
        p.write_bytes(qcow2_header("/base/rootfs-0123456789abcdef.ext4"))
        self.assertEqual(emu.qcow2_info(p), {"version": 3, "virtual_size": 4 << 30,
                                             "backing": "/base/rootfs-0123456789abcdef.ext4"})
        p.write_bytes(b"not a qcow2 file at all, but long enough......")
        self.assertEqual(emu.qcow2_info(p), {})
        self.assertEqual(emu.qcow2_info(self.root / "missing"), {})

    def test_shared_snapshot_is_removed_with_its_last_user(self):
        base, cache = self.root / "_base", self.root / "_cache"
        base.mkdir()
        cache.mkdir()
        for n in ("rootfs-aaaa.ext4", "rootfs-bbbb.ext4", ".rootfs-cccc.tmp-1"):
            (base / n).write_text(n)
        for k in ("k1", "k2"):
            (cache / ("vendor-ramdisk-%s.cpio.lz4" % k)).write_text(k)
            (cache / ("vendor-ramdisk-%s.json" % k)).write_text("{}")
        i1 = self.instance("i1", backing_host=str(base / "rootfs-aaaa.ext4"), cache="vendor-ramdisk-k1.cpio.lz4")
        i2 = self.instance("i2", qcow2_backing="/base/rootfs-aaaa.ext4")
        removed = emu.gc_shared()
        self.assertEqual(sorted(p.name for p in base.iterdir()), ["rootfs-aaaa.ext4"])
        self.assertEqual(sorted(p.name for p in cache.iterdir()), ["vendor-ramdisk-k1.cpio.lz4", "vendor-ramdisk-k1.json"])
        self.assertEqual(len(removed), 4)
        import shutil
        shutil.rmtree(str(i1))
        emu.gc_shared()
        self.assertTrue((base / "rootfs-aaaa.ext4").exists(), "i2 还在用（qcow2 头里的后备文件）")
        self.assertEqual(list(cache.iterdir()), [])
        shutil.rmtree(str(i2))
        emu.gc_shared()
        self.assertEqual(list(base.iterdir()), [])

    def make_stagea(self, content=b"ext4" * 4096, sha=None, newer_image=False):
        d = Path(self.tmp.name) / "stageA-rootfs"
        d.mkdir(exist_ok=True)
        img = d / "psl-rootfs-aarch64.ext4"
        img.write_bytes(content)
        sums = d / "SHA256SUMS"
        sums.write_text("%s  psl-rootfs-aarch64.ext4\n" % (sha or emu._sha(content)))
        t = time.time() - 100
        os.utime(str(sums), (t, t))
        os.utime(str(img), (t + (10 if newer_image else 0),) * 2)
        return {"rootfs": {"path": str(img), "sums": str(sums), "sha256": sha or emu._sha(content)}}

    def test_base_snapshot(self):
        art = self.make_stagea()
        b1 = emu.ensure_base_snapshot(art)
        want = art["rootfs"]["sha256"]
        if not b1["snapshot"]:
            self.skipTest("临时目录所在的文件系统不支持零拷贝克隆")
        p = Path(b1["path"])
        self.assertEqual(p.name, "rootfs-%s.ext4" % want[:16])
        self.assertEqual(p.read_bytes(), Path(art["rootfs"]["path"]).read_bytes())
        self.assertEqual(p.stat().st_mode & 0o777, 0o444)
        self.assertEqual(emu.ensure_base_snapshot(art)["path"], str(p), "同一个 sha 复用")
        # stageA 改写原文件，快照不变
        Path(art["rootfs"]["path"]).write_bytes(b"rewritten in place")
        self.assertEqual(emu._sha(p.read_bytes()), want)

    def test_base_snapshot_refusals_leave_nothing(self):
        art = self.make_stagea(sha="0" * 64)
        with self.assertRaises(C.PslError):
            emu.ensure_base_snapshot(art)
        art = self.make_stagea(newer_image=True)
        with self.assertRaises(C.PslError):
            emu.ensure_base_snapshot(art)
        base = self.root / "_base"
        self.assertEqual(list(base.iterdir()) if base.exists() else [], [])

    def test_base_snapshot_without_clone_still_checks_sha(self):
        # 不支持零拷贝克隆的文件系统（Linux ext4 等）：退回直接用 stageA 的镜像，但 sha256 照样核对
        with mock.patch.object(emu, "clone_file", return_value=False):
            art = self.make_stagea(sha="0" * 64)
            with self.assertRaises(C.PslError):
                emu.ensure_base_snapshot(art)
            art = self.make_stagea(newer_image=True)
            with self.assertRaises(C.PslError):
                emu.ensure_base_snapshot(art)
            art = self.make_stagea()
            b = emu.ensure_base_snapshot(art)
            self.assertFalse(b["snapshot"])
            self.assertEqual(b["path"], art["rootfs"]["path"])
            self.assertEqual(b["sha256"], art["rootfs"]["sha256"])
            # 记录没变但文件内容变了（重建到一半）：拒绝
            Path(art["rootfs"]["path"]).write_bytes(b"half written")
            t = time.time() - 100
            os.utime(art["rootfs"]["path"], (t, t))
            with self.assertRaises(C.PslError):
                emu.ensure_base_snapshot(art)
        base = self.root / "_base"
        self.assertEqual(list(base.iterdir()) if base.exists() else [], [])

    def test_clone_file_never_copies(self):
        src = self.root / "src"
        src.write_bytes(b"x" * 10000)
        dst = self.root / "dst"
        if emu.clone_file(src, dst):
            self.assertEqual(dst.read_bytes(), src.read_bytes())
            self.assertFalse(emu.clone_file(src, dst), "目标已存在时失败")
        else:
            self.assertFalse(dst.exists(), "不能克隆时不留下文件")
        with mock.patch.object(sys, "platform", "sunos5"):
            self.assertFalse(emu.clone_file(src, self.root / "dst2"))

    def test_rootfs_and_boot_checks(self):
        art = {"rootfs": {"sha256": "n" * 64, "path": "/nonexistent", "sums": "/nonexistent"}}
        snap = self.root / "_base"
        snap.mkdir()
        (snap / "rootfs-old.ext4").write_text("old")
        st = {"base": {"rootfs": {"sha256": "o" * 64}}, "overlay": {"snapshot": True,
                                                                   "backing_host": str(snap / "rootfs-old.ext4")}}
        emu.check_rootfs("i", st, art)                     # 有快照：只提示，不拒绝
        st["overlay"]["snapshot"] = False
        with self.assertRaises(C.PslError):
            emu.check_rootfs("i", st, art)                 # 没有快照：拒绝
        st["overlay"] = {"snapshot": True, "backing_host": str(snap / "gone.ext4")}
        with self.assertRaises(C.PslError):
            emu.check_rootfs("i", st, art)                 # 快照不见了：拒绝
        st["overlay"] = {"snapshot": True, "backing_host": str(snap / "rootfs-old.ext4")}
        emu.check_rootfs("i", st, dict(art, rootfs=dict(art["rootfs"], sha256=None)))   # stageA 重建中：只提示

    def test_existing_snapshot_instance_does_not_need_stagea_rootfs(self):
        sa = Path(self.tmp.name) / "stageA"
        (sa / "kernel").mkdir(parents=True)
        (sa / "initramfs").mkdir()
        (sa / "rootfs").mkdir()
        paths = {"kernel": sa / "kernel" / "Image", "kernel_modules": sa / "kernel" / "modules",
                 "initramfs": sa / "initramfs" / "initramfs.img", "initramfs_sums": sa / "initramfs" / "SHA256SUMS",
                 "rootfs_ext4": sa / "rootfs" / "psl-rootfs-aarch64.ext4", "rootfs_sums": sa / "rootfs" / "SHA256SUMS"}
        paths["kernel"].write_bytes(b"k")
        paths["initramfs"].write_bytes(b"i")
        paths["rootfs_ext4"].write_bytes(b"r")
        paths["rootfs_sums"].write_text("")                    # stageA 重建中：SHA256SUMS 被截断
        be = {"name": "t"}
        with mock.patch.object(C, "stagea_paths", lambda: paths):
            with self.assertRaises(C.PslError):
                emu.locate_artefacts(be)                       # 新实例需要它：拒绝
            art = emu.locate_artefacts(be, need_rootfs=False)  # 已有快照的实例：不需要
            self.assertIsNone(art["rootfs"]["sha256"])
            paths["rootfs_sums"].unlink()
            paths["rootfs_ext4"].unlink()
            self.assertIsNone(emu.locate_artefacts(be, need_rootfs=False)["rootfs"]["sha256"])
        rec = {"base": {"kernel": {"sha256": "a" * 64}, "initramfs": {"sha256": "b" * 64}}}
        cur = {"kernel": {"sha256": "a" * 64}, "initramfs": {"sha256": "c" * 64}}
        with self.assertRaises(C.PslError):
            emu.check_base("i", rec, cur)
        self.assertEqual(emu.check_base("i", rec, cur, allow_boot_update=True), ["initramfs"])
        self.assertEqual(emu.check_base("i", rec, dict(cur, initramfs={"sha256": "b" * 64})), [])


def fake_stagea_paths(root):
    """最小的假 stageA（内核、initramfs、rootfs ext4 和它的 SHA256SUMS），stagea_paths() 的格式。"""
    sa = Path(root) / "stageA"
    for sub in ("kernel", "initramfs", "rootfs"):
        (sa / sub).mkdir(parents=True, exist_ok=True)
    paths = {"kernel": sa / "kernel" / "Image", "kernel_modules": sa / "kernel" / "modules",
             "initramfs": sa / "initramfs" / "initramfs.img", "initramfs_sums": sa / "initramfs" / "SHA256SUMS",
             "rootfs_ext4": sa / "rootfs" / "psl-rootfs-aarch64.ext4", "rootfs_sums": sa / "rootfs" / "SHA256SUMS"}
    paths["kernel"].write_bytes(b"k")
    paths["initramfs"].write_bytes(b"i")
    paths["rootfs_ext4"].write_bytes(b"r")
    return paths


class BaseChangesTest(unittest.TestCase):
    """_base_changes（psl emu status 的“stageA 产物变了没有”）：有 rootfs 快照的实例不需要 stageA 现在的 rootfs
    （stageA 正在重建、SHA256SUMS 暂时没有 rootfs 的记录也不算 missing）；直接用 stageA ext4 的实例需要。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = fake_stagea_paths(self.tmp.name)
        self.paths["rootfs_sums"].write_text("")                   # stageA 重建中：SHA256SUMS 被截断
        self.p = mock.patch.object(C, "stagea_paths", lambda: self.paths)
        self.p.start()
        self.st = {"backend_descriptor": {"name": "t"}, "overlay": {"snapshot": True},
                   "base": {"kernel": {"sha256": emu._sha(b"k")}, "initramfs": {"sha256": emu._sha(b"i")},
                            "rootfs": {"sha256": "o" * 64}}}

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_snapshot_instance_does_not_need_stagea_rootfs(self):
        self.assertEqual(emu._base_changes(self.st), [])
        self.paths["kernel"].write_bytes(b"k2")
        self.assertEqual(emu._base_changes(self.st), ["kernel"])
        # rootfs 也有记录了、而且变了：照样报告（status 只提示，快照实例不受影响）
        self.paths["rootfs_sums"].write_text("%s  psl-rootfs-aarch64.ext4\n" % ("n" * 64))
        self.assertEqual(emu._base_changes(self.st), ["rootfs", "kernel"])

    def test_instance_on_stagea_ext4_needs_its_record(self):
        st = dict(self.st, overlay={"snapshot": False})
        self.assertEqual(emu._base_changes(st), ["missing"])
        self.assertEqual(emu._base_changes(dict(st, overlay=None)), ["missing"])
        self.paths["rootfs_sums"].write_text("%s  psl-rootfs-aarch64.ext4\n" % ("o" * 64))
        self.assertEqual(emu._base_changes(st), [])
        self.assertEqual(emu._base_changes({"base": {}}), [])


class StartNeedRootfsTest(unittest.TestCase):
    """_start 把 need_rootfs 传给 locate_artefacts：已有可用 rootfs 快照的实例不需要 stageA 现在的 rootfs（stageA
    正在重建时也能启动），新实例和没有快照的实例需要。只跑到 locate_artefacts 为止：docker、端口、密钥都换成假的
    （真去调 docker 就报错）。"""

    class Reached(Exception):
        pass

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "emu"
        (self.root / "_base").mkdir(parents=True)
        self.calls = []

        def locate(be, need_rootfs=True):
            self.calls.append(need_rootfs)
            raise self.Reached()
        no_docker = AssertionError("这个测试不应调用 docker / 外部命令")
        self.stack = contextlib.ExitStack()
        for attr, sub in (("STATE_ROOT", ""), ("BASE_DIR", "_base"), ("CACHE_DIR", "_cache"), ("LOCK_DIR", "_lock")):
            self.stack.enter_context(mock.patch.object(emu, attr, self.root / sub if sub else self.root))
        self.stack.enter_context(quiet())
        for obj, attr, kw in ((C, "docker", {"side_effect": no_docker}), (C, "run", {"side_effect": no_docker}),
                              (C, "container_state", {"return_value": None}), (C, "port_open", {"return_value": False}),
                              (C, "disk_free_gib", {"return_value": 100.0}),
                              (C, "ensure_network", {"return_value": "psl-net"}),
                              (C, "ensure_dev_key", {"return_value": (Path("/k"), Path("/k.pub"))}),
                              (emu, "ensure_image", {"return_value": None}),
                              (emu, "default_backend", {"return_value": "t"}),
                              (emu, "load_backend", {"return_value": {"name": "t", "available": True}}),
                              (emu, "locate_artefacts", {"side_effect": locate})):
            self.stack.enter_context(mock.patch.object(obj, attr, **kw))

    def tearDown(self):
        self.stack.close()
        self.tmp.cleanup()

    def need_rootfs(self, overlay=None, qcow2=True):
        d = self.root / "i1"
        if overlay is not None or qcow2:
            d.mkdir(exist_ok=True)
            (d / "emu.json").write_text(json.dumps({"backend": "t", "overlay": overlay} if overlay else {"backend": "t"}))
            if qcow2:
                (d / "root.qcow2").write_bytes(qcow2_header("/base/rootfs-aaaa.ext4"))
        with self.assertRaises(self.Reached):
            emu._start("i1", None, None, None, None, None, 60, False, False)
        self.assertEqual(len(self.calls), 1)
        return self.calls.pop()

    def test_new_instance_needs_stagea_rootfs(self):
        self.assertIs(self.need_rootfs(qcow2=False), True)
        self.assertFalse((self.root / "i1").exists(), "locate_artefacts 之前不建实例目录")

    def test_existing_snapshot_instance_does_not(self):
        snap = self.root / "_base" / "rootfs-aaaa.ext4"
        snap.write_text("snapshot")
        self.assertIs(self.need_rootfs({"snapshot": True, "backing_host": str(snap)}), False)

    def test_unusable_snapshot_or_no_snapshot_needs_it(self):
        gone = str(self.root / "_base" / "rootfs-gone.ext4")
        self.assertIs(self.need_rootfs({"snapshot": True, "backing_host": gone}), True)       # 快照文件不见了
        snap = self.root / "_base" / "rootfs-aaaa.ext4"
        snap.write_text("snapshot")
        self.assertIs(self.need_rootfs({"snapshot": False, "backing_host": str(snap)}), True)  # 后备就是 stageA 的 ext4
        (self.root / "i1" / "root.qcow2").unlink()
        self.assertIs(self.need_rootfs({"snapshot": True, "backing_host": str(snap)}, qcow2=False), True)  # 没有覆盖层


class LockTest(unittest.TestCase):
    def test_lock_timeout_env_is_parsed_lazily(self):
        with quiet():
            for raw, want in (("", 1800.0), ("30", 30.0), ("0.5", 0.5), ("30s", 1800.0), ("-1", 1800.0),
                              ("nan", 1800.0), ("inf", 1800.0)):
                with mock.patch.dict(os.environ, {"PSL_EMU_LOCK_TIMEOUT": raw}):
                    self.assertEqual(emu.lock_timeout(), want, raw)

    def test_reentrant_and_exclusive(self):
        with tempfile.TemporaryDirectory() as t, quiet():
            path = Path(t) / "_lock" / "x.lock"
            probe = ("import fcntl,os,sys; fd=os.open(sys.argv[1], os.O_RDWR)\n"
                     "try:\n fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB); print('free')\n"
                     "except OSError:\n print('busy')\n")
            with emu._flock(path, "test"):
                with emu._flock(path, "nested"):          # 同一进程可重入（start --fresh 内部调用 stop）
                    pass
                out = subprocess.run([sys.executable, "-c", probe, str(path)], stdout=subprocess.PIPE,
                                     text=True).stdout.strip()
                self.assertEqual(out, "busy")
                self.assertIn("pid %d test" % os.getpid(), path.read_text())
                code = ("import sys; sys.path.insert(0, sys.argv[2]); from pathlib import Path\n"
                        "from psl import emu, common as C\n"
                        "try:\n with emu._flock(Path(sys.argv[1]), 'other', timeout=1): print('got')\n"
                        "except C.PslError as e:\n print('timeout')\n")
                out = subprocess.run([sys.executable, "-c", code, str(path), str(C.DEVTOOLS)],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout.strip()
                self.assertEqual(out, "timeout")
            out = subprocess.run([sys.executable, "-c", probe, str(path)], stdout=subprocess.PIPE,
                                 text=True).stdout.strip()
            self.assertEqual(out, "free")


if __name__ == "__main__":
    unittest.main()


class NativeRunnerTest(unittest.TestCase):
    """原生运行方式（runner=native）：参数拼装、路径换算、加速方式、状态判断、套接字管道。不启动 QEMU。"""
    CFG = dict(ArgvTest.CFG, qemu_binary="/opt/homebrew/bin/qemu-system-aarch64", run_dir="/tmp/psl-emu-501/emu-dev",
               machine="virt", accel="hvf", cpu="host",
               qemu_args=["-device", "vivian-ep,transcript={state}/vivian.transcript,frame-dir={state}/frames",
                          "-qmp", "unix:/run/psl-emu/qmp.sock,server=on,wait=off",
                          "-device", "x,sim-replay=/share/replay.bin,cam=dir:/emu/mr-camera,b=/base/x,n={name}"])
    MODEL = {"name": "vivian-qemu", "qemu_image": "psl-emu-vivian-qemu:1", "qemu_machine": None, "qemu_accel": None}
    PLAIN = {"name": "none", "qemu_image": None, "qemu_machine": None, "qemu_accel": None}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "emu"
        self.root.mkdir()
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.object(emu, "STATE_ROOT", self.root))
        self.stack.enter_context(quiet())
        env = {k: v for k, v in os.environ.items() if k not in (emu.RUNNER_ENV, emu.ACCEL_ENV, "PSL_EMU_RUN_DIR")}
        self.stack.enter_context(mock.patch.dict(os.environ, env, clear=True))

    def tearDown(self):
        self.stack.close()
        self.tmp.cleanup()

    def opt(self, argv, flag):
        return [argv[i + 1] for i, a in enumerate(argv) if a == flag]

    def test_native_argv_uses_host_paths(self):
        a = emu.native_qemu_argv(self.CFG)
        self.assertEqual(a[0], "/opt/homebrew/bin/qemu-system-aarch64")
        self.assertEqual(self.opt(a, "-name"), ["psl-emu-emu-dev"])
        self.assertEqual(self.opt(a, "-accel"), ["hvf"])
        self.assertEqual(self.opt(a, "-cpu"), ["host"])
        self.assertEqual(self.opt(a, "-kernel"), ["/h/out/emu/emu-dev/kernel"])
        self.assertEqual(self.opt(a, "-initrd"), ["/h/out/emu/emu-dev/initrd.img"])
        self.assertIn("file=/h/out/emu/emu-dev/root.qcow2,", self.opt(a, "-drive")[0])
        self.assertIn("hostfwd=tcp:127.0.0.1:2250-:22", self.opt(a, "-netdev")[0], "只转发到宿主的回环口")
        self.assertIn("path=/h/out/emu/emu-dev/share,", self.opt(a, "-virtfs")[0])
        self.assertIn("security_model=none", self.opt(a, "-virtfs")[0])
        self.assertIn("path=/tmp/psl-emu-501/emu-dev/serial.sock", self.opt(a, "-chardev")[0])
        self.assertIn("logfile=/h/out/emu/emu-dev/serial.log", self.opt(a, "-chardev")[0])
        self.assertEqual(self.opt(a, "-monitor"), ["unix:/tmp/psl-emu-501/emu-dev/monitor.sock,server=on,wait=off"])
        self.assertEqual(self.opt(a, "-qmp"), ["unix:/tmp/psl-emu-501/emu-dev/qmp.sock,server=on,wait=off"])
        devs = self.opt(a, "-device")
        self.assertIn("vivian-ep,transcript=/h/out/emu/emu-dev/vivian.transcript,frame-dir=/h/out/emu/emu-dev/frames", devs)
        self.assertIn("x,sim-replay=/h/out/emu/emu-dev/share/replay.bin,cam=dir:/h/out/emu/emu-dev/mr-camera,"
                      "b=/h/out/emu/_base/x,n=emu-dev", devs)
        self.assertFalse([x for x in a if "/run/psl-emu" in x or x.startswith("/emu/")], "不留容器内路径")
        # 和容器里的参数一一对应：除了路径，选项的集合相同
        flags = lambda argv: [x for x in argv if x.startswith("-") and not x.startswith("-name")]   # noqa: E731
        self.assertEqual(flags(a), flags(emu.qemu_argv(dict(self.CFG))))
        with self.assertRaises(C.PslError):
            emu.native_qemu_argv(dict(self.CFG, share="/h/a,b"))

    def test_translate_only_whole_prefixes(self):
        m = {emu.CT_RUN: "/R", emu.CT_STATE: "/S", emu.CT_SHARE: "/H", emu.CT_BASE: "/B"}
        t = lambda a: emu.translate_arg(a, m, "n1", "/S")      # noqa: E731
        self.assertEqual(t("/emu/x"), "/S/x")
        self.assertEqual(t("unix:/run/psl-emu/q.sock,server=on"), "unix:/R/q.sock,server=on")
        self.assertEqual(t("a=/share,b=/base/f"), "a=/H,b=/B/f")
        self.assertEqual(t("a=/emulator/x,b=/sharedir,c=x/emu/y"), "a=/emulator/x,b=/sharedir,c=x/emu/y")
        self.assertEqual(t("p={state}/t,n={name}"), "p=/S/t,n=n1")
        # 宿主路径里本来就有 /emu 这一段：不能再换一次
        self.assertEqual(emu.translate_arg("t={state}/v", m, "n", "/h/out/emu/n"), "t=/h/out/emu/n/v")
        self.assertEqual(emu.translate_arg("t=/emu/v", {}, "n", "/S"), "t=/emu/v", "docker：不换路径")

    def test_accel_and_machine(self):
        self.assertEqual(emu.resolve_accel("native", self.PLAIN, None), "hvf")
        self.assertEqual(emu.resolve_accel("native", self.PLAIN, "tcg"), "tcg")
        self.assertEqual(emu.resolve_accel("docker", self.PLAIN, None), "tcg")
        with self.assertRaises(C.PslError):
            emu.resolve_accel("docker", self.PLAIN, "hvf")
        with self.assertRaises(C.PslError):
            emu.resolve_accel("native", self.PLAIN, "kvm")
        det = dict(self.PLAIN, qemu_accel="tcg,thread=single")
        self.assertEqual(emu.resolve_accel("native", det, "hvf"), "tcg", "确定性配方固定 TCG")
        with mock.patch.dict(os.environ, {emu.ACCEL_ENV: "tcg"}):
            self.assertEqual(emu.resolve_accel("native", self.PLAIN, None), "tcg")
        self.assertEqual(emu.qemu_cpu_config("native", self.PLAIN, "hvf"), {"machine": "virt", "accel": "hvf", "cpu": "host"})
        self.assertEqual(emu.qemu_cpu_config("native", self.MODEL, "hvf")["machine"],
                         "virt,kernel-irqchip=off,gic-version=3,msi=its", "Vivian 要 32 个 MSI 向量：HVF 下用 GICv3 + ITS")
        self.assertEqual(emu.qemu_cpu_config("native", self.MODEL, "tcg"),
                         {"machine": "virt", "accel": "tcg,thread=multi", "cpu": emu.QEMU_CPU})
        self.assertEqual(emu.qemu_cpu_config("docker", det, "tcg"),
                         {"machine": "virt", "accel": "tcg,thread=single", "cpu": emu.QEMU_CPU})
        self.assertEqual(emu.qemu_cpu_config("native", dict(self.MODEL, qemu_machine="virt,gic-version=2,x=1"), "hvf")["machine"],
                         "virt,x=1,kernel-irqchip=off,gic-version=3,msi=its")
        self.assertEqual(emu.qemu_cpu_config("native", dict(self.MODEL, native_qemu_machine="virt,y=2"), "hvf")["machine"],
                         "virt,y=2")

    def test_binaries(self):
        with mock.patch.object(C, "WORK", Path("/w")):
            self.assertEqual(emu.native_qemu_binary(self.MODEL), Path("/w") / emu.NATIVE_MODEL_QEMU)
            self.assertEqual(emu.native_qemu_binary(dict(self.MODEL, native_qemu_binary="x/q")), Path("/w/x/q").resolve())
        with mock.patch.dict(os.environ, {emu.NATIVE_QEMU_ENV: "/opt/q/qemu"}):
            self.assertEqual(emu.native_qemu_binary(self.PLAIN), Path("/opt/q/qemu"))

    def test_runner_defaults_and_records(self):
        self.assertEqual(emu.default_runner(), "native" if sys.platform == "darwin" else "docker")
        with mock.patch.dict(os.environ, {emu.RUNNER_ENV: "docker"}):
            self.assertEqual(emu.default_runner(), "docker")
        with mock.patch.dict(os.environ, {emu.RUNNER_ENV: "podman"}):
            with self.assertRaises(C.PslError):
                emu.default_runner()
        self.assertEqual(emu.instance_runner("x", {"backend": "none"}), "docker", "这一版之前建的实例都是 docker")
        self.assertEqual(emu.instance_runner("x", {"runner": "native"}), "native")
        with mock.patch.dict(os.environ, {emu.RUNNER_ENV: "docker"}):
            self.assertEqual(emu.instance_runner("x", {}), "docker")

    def test_state_paths_follow_the_record(self):
        d = self.root / "n1"
        d.mkdir()
        st = {"runner": "native", "run_dir": "/tmp/r/n1", "share": "/s/h",
              "overlay": {"backing_host": "/b/_base/rootfs-x.ext4"}}
        (d / "emu.json").write_text(json.dumps(st))
        self.assertEqual(emu.native_run_dir("n1"), Path("/tmp/r/n1"))
        self.assertEqual(emu.qemu_path("n1", "/run/psl-emu/qmp.sock"), "/tmp/r/n1/qmp.sock")
        self.assertEqual(emu.qemu_path("n1", "/emu/mr-replay.ppm"), str(d / "mr-replay.ppm"))
        argv = emu.qmp_argv("n1", "/run/psl-emu/qmp.sock")
        self.assertEqual(argv[:3], [sys.executable, "-I", "-c"])
        self.assertEqual(argv[-1], "/tmp/r/n1/qmp.sock")
        self.assertEqual(emu.model_identity("n1")["runner"], "native")
        (d / "emu.json").write_text(json.dumps({"backend": "none", "image": "i", "image_id": "sha256:1"}))
        self.assertEqual(emu.qemu_path("n1", "/emu/x"), "/emu/x")
        self.assertEqual(emu.qmp_argv("n1", "/run/psl-emu/qmp.sock")[:3], ["docker", "exec", "-i"])
        self.assertEqual(emu.model_identity("n1"), {"runner": "docker", "image": "i", "image_id": "sha256:1",
                                                    "qemu_version": None})

    def test_runtime_state_checks_the_process(self):
        d = self.root / "n2"
        d.mkdir()
        rd = Path(self.tmp.name) / "run" / "n2"
        rd.mkdir(parents=True)
        (d / "emu.json").write_text(json.dumps({"runner": "native", "run_dir": str(rd)}))
        self.assertIsNone(emu.runtime_state("n2"))
        (rd / "wrapper.pid").write_text("%d\n" % os.getpid())      # 进程在，但不是这个实例的包装脚本
        (rd / "qemu.child").write_text("%d\n" % os.getpid())
        self.assertEqual(emu.runtime_state("n2"), "exited", "核对命令行：进程号被别的进程用了不算运行")
        fake = "/bin/bash %s/run-qemu.sh /d /r qemu -name psl-emu-n2 -M virt" % emu.NATIVE_SCRIPTS_DIR
        with mock.patch.object(emu, "_proc_command", lambda pid: fake):
            self.assertEqual(emu.runtime_state("n2"), "running")
            self.assertEqual(emu._native_pids("n2")[0], os.getpid())
        with mock.patch.object(emu, "_proc_command", lambda pid: fake.replace("psl-emu-n2", "psl-emu-n22")):
            self.assertEqual(emu.runtime_state("n2"), "exited", "实例名要整段相同")

    def test_run_dir_limits(self):
        short = Path(self.tmp.name) / "r"
        emu.prepare_run_dir("n3", short / "n3", ["-qmp", "unix:%s/qmp.sock,server=on" % (short / "n3")])
        self.assertEqual(os.stat(str(short)).st_mode & 0o777, 0o700)
        long_ = Path(self.tmp.name) / ("x" * 90)
        with self.assertRaises(C.PslError):
            emu.prepare_run_dir("n3", long_ / "n3", [])
        self.assertEqual(emu._merge_machine("virt,a=1,b=2", (("b", "3"), ("c", "4"))), "virt,a=1,b=3,c=4")

    def test_socket_relays(self):
        import socket
        import threading
        path = str(Path(tempfile.mkdtemp(prefix="s", dir="/tmp")) / "q.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(2)

        def serve():
            for _ in range(2):
                c, _ = srv.accept()
                with c:
                    c.sendall(b'{"QMP": {}}\n')
                    buf = b""
                    while not buf.endswith(b"\n"):
                        chunk = c.recv(100)
                        if not chunk:
                            break
                        buf += chunk
                    c.sendall(b"echo:" + buf)
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            self.assertEqual(emu._unix_exchange(path, b"info status\n", linger=0.3, timeout=5),
                             b'{"QMP": {}}\necho:info status\n')
            cp = subprocess.run([sys.executable, "-I", "-c", emu._RELAY_PY, path], input=b"hello\n",
                                stdout=subprocess.PIPE, timeout=10)
            self.assertEqual(cp.stdout, b'{"QMP": {}}\necho:hello\n')
        finally:
            srv.close()
            t.join(5)
            os.unlink(path)
            os.rmdir(os.path.dirname(path))

    def test_descriptor_fields(self):
        with tempfile.TemporaryDirectory() as td:
            pub = Path(td) / "pub"
            pub.mkdir()
            (pub / "a.json").write_text(json.dumps({"native_qemu_machine": "virt,gic-version=3",
                                                    "native_qemu_binary": "stageb-qemu/out/macos/q"}))
            (pub / "b.json").write_text(json.dumps({"native_qemu_machine": "pc"}))
            with mock.patch.object(emu, "BACKEND_DIRS", (pub,)), mock.patch.object(emu, "LOCAL_BACKENDS_DIR", Path(td) / "l"):
                self.assertEqual(emu.load_backend("a")["native_qemu_machine"], "virt,gic-version=3")
                with self.assertRaises(C.PslError):
                    emu.load_backend("b")
