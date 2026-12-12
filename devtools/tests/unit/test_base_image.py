"""base/image/compare-tree.py：仓库镜像与 stageA 镜像的文件树比较（base/DESIGN.md §6）。用假的 tree.list，不需要 Docker。"""
import contextlib
import hashlib
import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location("psl_base_compare_tree", str(ROOT / "base" / "image" / "compare-tree.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


CT = _load()
T = "100.0000000000"


def sha(data):
    return hashlib.sha256(data.encode()).hexdigest()


class CompareTreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-test-cmp-"))
        self.stage, self.image, self.overlay = self.tmp / "stage", self.tmp / "image", self.tmp / "overlay"
        for d in (self.stage, self.image, self.overlay):
            d.mkdir()

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def write(self, d, entries, pkgs, info="", extra=""):
        """entries：{路径: (mode, uid, gid, 内容或 None（目录）, 链接目标)}"""
        tree, sums = [], []
        for p in sorted(entries):
            mode, uid, gid, content, link = entries[p]
            size = 4096 if content is None else len(content)
            tree.append("%s %s %s %d %s %s -> %s" % (mode, uid, gid, size, T, p, link))
            if content is not None and not mode.startswith("l"):
                sums.append("%s  %s" % (sha(content), p))
        (d / "tree.list").write_text("\n".join(tree) + "\n")
        (d / "tree.sha256").write_text("\n".join(sums) + "\n")
        (d / "packages.manifest").write_text("# name version\n" + "".join("%s %s\n" % kv for kv in sorted(pkgs.items())))
        (d / "build-info.txt").write_text(info)
        if extra:
            (d / "packages.extra-files").write_text(extra)

    BASE = {
        ".": ("drwxr-xr-x", "0", "0", None, ""),
        "./etc": ("drwxr-xr-x", "0", "0", None, ""),
        "./etc/pacman.conf": ("-rw-r--r--", "0", "0", "[options]\n[core]\n", ""),
        "./etc/passwd": ("-rw-r--r--", "0", "0", "root:x:0:0\ntss:x:972\n", ""),
        "./usr/bin/psl-update": ("-rwxr-xr-x", "0", "0", "old script\n", ""),
        "./usr/lib/psl/image-info": ("-rw-r--r--", "0", "0", "IMAGE_VERSION=1\n", ""),
        "./var/lib/libuuid": ("drwxrwsr-x", "971", "971", None, ""),
    }

    CONF = "[options]\n# >>> psl\n# 说明\n#[psl]\n#SigLevel = Required DatabaseOptional\n#Server = <仓库地址>\n# <<< psl\n\n[core]\n"

    def image_entries(self, conf=None):
        e = dict(self.BASE)
        conf = self.CONF if conf is None else conf
        e["./etc/pacman.conf"] = ("-rw-r--r--", "0", "0", conf, "")
        (self.image / "etc-pacman.conf").write_text(conf)
        e["./usr/bin/psl-tool"] = ("-rwxr-xr-x", "0", "0", "tool", "")
        e["./usr/lib/psl/pacman/local/psl-initramfs-0.3.0-1"] = ("drwxr-xr-x", "0", "0", None, "")
        e["./usr/lib/psl/pacman/local/psl-initramfs-0.3.0-1/desc"] = ("-rw-r--r--", "0", "0", "desc", "")
        e["./var/lib/psl/cores"] = ("drwxrwxrwt", "0", "0", None, "")
        return e

    def run_compare(self, overlay=True):
        return CT.compare(self.stage, self.image, self.overlay if overlay else None)

    def kinds(self, res):
        return {kind: res.count(kind) for kind in (CT.EXPECTED, CT.STALE, CT.OPEN, CT.UNEXPLAINED)}

    def test_expected_differences_only(self):
        self.write(self.stage, self.BASE, {"bash": "5-1"}, "image_seq=1\n")
        self.write(self.image, self.image_entries(), {"bash": "5-1", "psl-initramfs": "0.3.0-1"},
                   "image_seq=1\ninstall_order=packages.txt\n", "psl-initramfs /usr/bin/psl-tool\n")
        res, summary = self.run_compare()
        self.assertEqual(self.kinds(res), {CT.EXPECTED: 6, CT.STALE: 0, CT.OPEN: 0, CT.UNEXPLAINED: 0})
        self.assertEqual(summary["only_image"], 4)
        titles = [t for (_, t) in res.classes]
        self.assertIn("psl-initramfs 的文件", titles)

    def conf_case(self, conf, emitted=None, stage_conf=None):
        base = dict(self.BASE)
        if stage_conf is not None:
            base["./etc/pacman.conf"] = ("-rw-r--r--", "0", "0", stage_conf, "")
        self.write(self.stage, base, {"bash": "5-1"}, "image_seq=1\n")
        e = dict(self.BASE)
        e["./etc/pacman.conf"] = ("-rw-r--r--", "0", "0", conf, "")
        self.write(self.image, e, {"bash": "5-1"}, "image_seq=1\n")
        f = self.image / "etc-pacman.conf"
        if emitted is None:
            if f.exists():
                f.unlink()
        else:
            f.write_text(emitted)
        res, _ = self.run_compare()
        return self.kinds(res), [t for (_, t) in res.classes]

    def test_img3_pacman_conf_difference_is_checked_not_assumed(self):
        """IMG-3：/etc/pacman.conf 的差别必须正好是注释掉的 [psl] 那一段。"""
        good = self.CONF
        kinds, titles = self.conf_case(good, good)
        self.assertEqual((kinds[CT.EXPECTED], kinds[CT.UNEXPLAINED]), (1, 0), titles)
        # 没有 etc-pacman.conf；它不是镜像里的那份；DBPath 不对；少了一个仓库；[psl] 是生效的；段不完整
        for conf, emitted in ((good, None), (good, good + "x"),
                              (good.replace("[options]\n", "[options]\nDBPath = /wrong\n"), "="),
                              (good.replace("[core]\n", ""), "="),
                              (good.replace("#[psl]", "[psl]").replace("#Server = <仓库地址>", "Server = file:///x"), "="),
                              (good.replace("# <<< psl\n", ""), "="), ("[options]\n[psl]\n[core]\n", "=")):
            kinds, titles = self.conf_case(conf, conf if emitted == "=" else emitted)
            self.assertEqual((kinds[CT.EXPECTED], kinds[CT.UNEXPLAINED]), (0, 1), (conf, titles))
        # 正式镜像：另外多一行 NoExtract，也认；别的 NoExtract 不认
        ne = "NoExtract   = etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf\n"
        prod = good.replace("[options]\n", "[options]\n" + ne)
        kinds, titles = self.conf_case(prod, prod)
        self.assertEqual((kinds[CT.EXPECTED], kinds[CT.UNEXPLAINED]), (1, 0), titles)
        self.assertTrue(any("NoExtract" in t for t in titles))
        other = good.replace("[options]\n", "[options]\nNoExtract = usr/bin/sudo\n")
        self.assertEqual(self.conf_case(other, other)[0][CT.UNEXPLAINED], 1)

    def test_img3_strip_block_is_exact(self):
        base, removed = CT.strip_psl_block(self.CONF)
        self.assertEqual(base, "[options]\n[core]\n")
        self.assertEqual(len(removed), 1)
        self.assertEqual(CT.strip_psl_block("[options]\n[core]\n")[0], None)
        twice = self.CONF + "# >>> psl\n# <<< psl\n"
        self.assertEqual(CT.strip_psl_block(twice)[0], None)

    def test_img3_ld_so_cache_needs_a_shared_library(self):
        base = dict(self.BASE)
        base["./etc/ld.so.cache"] = ("-rw-r--r--", "0", "0", "cache-a", "")
        self.write(self.stage, base, {"bash": "5-1"}, "image_seq=1\n")
        e = dict(base)
        e["./etc/ld.so.cache"] = ("-rw-r--r--", "0", "0", "cache-b", "")
        e["./usr/lib/libfoo.so.1"] = ("-rwxr-xr-x", "0", "0", "lib", "")
        self.write(self.image, e, {"bash": "5-1", "foo": "1-1"}, "image_seq=1\n", "foo /usr/lib/libfoo.so.1\n")
        res, _ = self.run_compare()
        self.assertEqual(self.kinds(res)[CT.UNEXPLAINED], 0)
        self.assertTrue(any("共享库" in t and k == CT.EXPECTED for (k, t) in res.classes))
        del e["./usr/lib/libfoo.so.1"]                              # 多出的包没有共享库：ld.so.cache 不该变
        e["./usr/bin/foo"] = ("-rwxr-xr-x", "0", "0", "bin", "")
        self.write(self.image, e, {"bash": "5-1", "foo": "1-1"}, "image_seq=1\n", "foo /usr/bin/foo\n")
        res, _ = self.run_compare()
        self.assertEqual(self.kinds(res)[CT.UNEXPLAINED], 1)
        for p, want in (("./usr/lib/libx.so", True), ("./usr/lib/libx.so.1.2", True), ("./usr/lib/a/b/libx.so.0", True),
                        ("./usr/lib/libx.solo", False), ("./usr/share/x.so", False), ("./usr/lib/x.sock", False)):
            self.assertEqual(bool(CT.SHLIB_RE.match(p)), want, p)

    def test_img3_desc_difference_must_be_reason_only(self):
        d = "./usr/lib/psl/pacman/local/bash-5-1"
        explicit = "%NAME%\nbash\n\n%SIZE%\n1\n\n%LICENSE%\nGPL\n\n"
        dep = "%NAME%\nbash\n\n%SIZE%\n1\n\n%REASON%\n1\n\n%LICENSE%\nGPL\n\n"
        base = dict(self.BASE)
        base[d] = ("drwxr-xr-x", "0", "0", None, "")
        base[d + "/desc"] = ("-rw-r--r--", "0", "0", explicit, "")
        for image_desc, alt, unexplained in (
                (dep, "bash-5-1 %s %s\n" % (sha(explicit), sha(dep)), 0),
                (dep, "", 1),                                                   # 没有 packages.desc-alt
                (dep.replace("GPL", "MIT"), "bash-5-1 %s %s\n" % (sha(explicit.replace("GPL", "MIT")), sha(dep.replace("GPL", "MIT"))), 1),
                (dep + "%VALIDATION%\nnone\n\n", "bash-5-1 %s %s\n" % (sha(explicit), sha(dep)), 1)):
            self.write(self.stage, base, {"bash": "5-1"}, "image_seq=1\n")
            e = dict(base)
            e[d + "/desc"] = ("-rw-r--r--", "0", "0", image_desc, "")
            self.write(self.image, e, {"bash": "5-1"}, "image_seq=1\n")
            (self.image / "packages.desc-alt").write_text(alt)
            res, _ = self.run_compare()
            self.assertEqual(self.kinds(res)[CT.UNEXPLAINED], unexplained, (image_desc, alt))

    def test_stale_stage_image(self):
        self.write(self.stage, self.BASE, {"bash": "5-1"}, "built_at=x\n")           # 旧 mkrootfs：没有 image_seq
        e = self.image_entries()
        e["./usr/bin/psl-update"] = ("-rwxr-xr-x", "0", "0", "new script\n", "")
        e["./usr/lib/psl/image-info"] = ("-rw-r--r--", "0", "0", "IMAGE_VERSION=1\nIMAGE_SEQ=1\n", "")
        self.write(self.image, e, {"bash": "5-1", "psl-initramfs": "0.3.0-1"}, "image_seq=1\n",
                   "psl-initramfs /usr/bin/psl-tool\n")
        (self.overlay / "usr" / "bin").mkdir(parents=True)
        (self.overlay / "usr" / "bin" / "psl-update").write_text("new script\n")
        res, _ = self.run_compare()
        self.assertEqual(self.kinds(res)[CT.STALE], 2)
        self.assertEqual(self.kinds(res)[CT.UNEXPLAINED], 0)
        # 没有 overlay 可对照时，同样的差别就是“没有解释的”
        res, _ = self.run_compare(overlay=False)
        self.assertEqual(self.kinds(res)[CT.UNEXPLAINED], 1)

    def test_overlay_file_that_matches_neither_is_unexplained(self):
        self.write(self.stage, self.BASE, {"bash": "5-1"}, "image_seq=1\n")
        e = dict(self.BASE)
        e["./usr/bin/psl-update"] = ("-rwxr-xr-x", "0", "0", "something else\n", "")
        self.write(self.image, e, {"bash": "5-1"}, "image_seq=1\n")
        (self.overlay / "usr" / "bin").mkdir(parents=True)
        (self.overlay / "usr" / "bin" / "psl-update").write_text("new script\n")
        res, _ = self.run_compare()
        self.assertEqual(self.kinds(res)[CT.UNEXPLAINED], 1)

    def test_uid_and_account_differences_are_open(self):
        self.write(self.stage, self.BASE, {"bash": "5-1"}, "image_seq=1\n")
        e = dict(self.BASE)
        e["./etc/passwd"] = ("-rw-r--r--", "0", "0", "root:x:0:0\ntss:x:969\n", "")
        e["./var/lib/libuuid"] = ("drwxrwsr-x", "972", "972", None, "")
        self.write(self.image, e, {"bash": "5-1"}, "image_seq=1\ninstall_order=meta\n")
        res, summary = self.run_compare()
        self.assertEqual(self.kinds(res), {CT.EXPECTED: 0, CT.STALE: 0, CT.OPEN: 2, CT.UNEXPLAINED: 0})
        self.assertEqual(summary["install_order"], "meta")

    def test_unexplained(self):
        self.write(self.stage, self.BASE, {"bash": "5-1", "less": "1-1"}, "image_seq=1\n")
        e = dict(self.BASE)
        del e["./var/lib/libuuid"]                                                 # 少了一个路径
        e["./usr/bin/mystery"] = ("-rwxr-xr-x", "0", "0", "x", "")                # 多了一个没有主的文件
        e["./etc"] = ("drwx------", "0", "0", None, "")                           # 权限变了
        self.write(self.image, e, {"bash": "5-2"}, "image_seq=1\n")               # 版本不同，少一个包
        res, _ = self.run_compare()
        self.assertEqual(self.kinds(res)[CT.UNEXPLAINED], 5)

    def test_cli_exit_codes(self):
        self.write(self.stage, self.BASE, {"bash": "5-1"}, "image_seq=1\n")
        self.write(self.image, self.BASE, {"bash": "5-1"}, "image_seq=1\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(CT.main([str(self.stage), str(self.image)]), 0)
        self.assertIn("没有解释 0", out.getvalue())
        e = dict(self.BASE)
        e["./usr/bin/mystery"] = ("-rwxr-xr-x", "0", "0", "x", "")
        self.write(self.image, e, {"bash": "5-1"}, "image_seq=1\n")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(CT.main([str(self.stage), str(self.image), "--json"]), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(CT.main([str(self.tmp / "none"), str(self.image)]), 2)

    def test_directory_sizes_and_same_epoch_ignored(self):
        self.write(self.stage, self.BASE, {"bash": "5-1"}, "image_seq=1\n")
        self.write(self.image, self.BASE, {"bash": "5-1"}, "image_seq=1\n")
        text = (self.image / "tree.list").read_text().replace(" 4096 ", " 12288 ")
        (self.image / "tree.list").write_text(text)
        res, _ = self.run_compare()
        self.assertEqual(sum(self.kinds(res).values()), 0)


class ImageScriptsTest(unittest.TestCase):
    """镜像构建脚本里评审之后改的几处（脚本本身在容器里才能跑：这里只钉住关键的写法，行为由
    base/tests/image-check.sh、install-check.sh 验证）。"""

    BUILD = (ROOT / "base" / "image" / "build-image.sh").read_text(encoding="utf-8")
    MK = (ROOT / "base" / "image" / "in-container" / "mkimage.sh").read_text(encoding="utf-8")

    def test_img1_no_unreachable_repo_in_the_image(self):
        self.assertNotIn("file:///var/lib/psl/repo", self.MK)            # 取不到数据库的仓库会让 pacman -Sy 整个失败
        self.assertIn('printf "#[%s]\\n#SigLevel = %s\\n#Server = <仓库地址>\\n# <<< psl\\n\\n"', self.MK)
        self.assertIn('= "$ALARM_REPOS" ] || die "pacman.conf 里生效的仓库不是 ALARM_REPOS"', self.MK)
        self.assertRegex(self.MK, r"chroot \$R pacman --config /\.psl-sync/pacman\.conf .* -Sy ")
        self.assertIn("pacman_sync_check=ok", self.MK)
        # 镜像里的标记与 compare-tree.py 认的是同一对
        self.assertIn(CT.PSL_BLOCK_BEGIN + "\\n", self.MK)
        self.assertIn(CT.PSL_BLOCK_END + "\\n", self.MK)

    def test_img2_symlink_targets_are_verified_after_presets(self):
        self.assertIn('[ "$(readlink "$R/$path")" != "$target" ]', self.MK)
        self.assertIn('应指向 ${target}', self.MK)

    def test_img3_outputs_for_content_checks(self):
        for name in ("etc-pacman.conf", "packages.desc-alt"):
            self.assertIn(name, self.MK)
        self.assertIn('cmp -s $S/etc-pacman.conf $R/etc/pacman.conf', self.MK)

    def test_t4_unsigned_needs_explicit_flag_when_a_key_exists(self):
        self.assertIn("--allow-unsigned) ALLOW_UNSIGNED=1", self.BUILD)
        self.assertIn('[ $ALLOW_UNSIGNED = 1 ] || die', self.BUILD)
        self.assertIn("locked psl-keyring", self.BUILD)
        self.assertIn("repo_signed=0", self.MK)
        from psl import image
        import argparse
        ns = argparse.Namespace(ext4=False, base_only=False, meta_order=False, allow_unsigned=True, out=None)
        self.assertEqual(image.from_repo_argv(ns)[2:], ["--allow-unsigned"])
        self.assertIn("allow_unsigned", image.FROM_REPO_ONLY)

    def test_eng1_targets_come_from_the_lock_not_from_a_glob(self):
        self.assertIn("./bin/psl repo verify --strict", self.BUILD)
        self.assertIn("./bin/psl repo list --json", self.BUILD)
        self.assertNotIn("has_pkg", self.BUILD)
        self.assertIn('die "锁里有 $1 但它的状态是', self.BUILD)

    def test_scripts_parse(self):
        import subprocess
        for f in ("base/image/build-image.sh", "base/image/in-container/mkimage.sh", "base/tests/image-check.sh",
                  "base/tests/in-container/install-check.sh", "base/tests/install-check.sh", "base/tests/run-all.sh"):
            self.assertEqual(subprocess.run(["bash", "-n", str(ROOT / f)]).returncode, 0, f)


class InstallScriptTest(unittest.TestCase):
    """PKG-1：psl-filesystem 的安装脚本不能用目标根里没有的命令。"""

    def test_scriptlet_does_not_need_diffutils(self):
        text = (ROOT / "base" / "pkgs" / "psl-filesystem" / "psl-filesystem.install").read_text(encoding="utf-8")
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.assertIn("busybox cmp -s", code)
        # 除了 _same 里“有就用”的那一处，脚本里没有别的 cmp 调用
        self.assertEqual([l.strip() for l in code.splitlines() if "cmp " in l and "_same()" not in l],
                         ['if command -v cmp >/dev/null 2>&1; then cmp -s "$1" "$2"; rc=$?',
                          'else busybox cmp -s "$1" "$2"; rc=$?'])
        self.assertIn("busybox", (ROOT / "base" / "pkgs" / "psl-filesystem" / "PKGBUILD").read_text(encoding="utf-8"))
        check = (ROOT / "base" / "tests" / "in-container" / "install-check.sh").read_text(encoding="utf-8")
        self.assertIn('"${PM[@]}" -S psl-filesystem', check)         # 在目标根里真的重装一遍
        self.assertIn("command not found", check)


if __name__ == "__main__":
    unittest.main()
