"""基础层包清单的一致性（base/DESIGN.md §3）：不需要 Docker。

- stageA/rootfs/overlay 的每个文件（和空目录）恰好属于 psl-filesystem / psl-system / psl-update 中的一个
- psl-base 的 ALARM 依赖 = stageA/rootfs/packages.txt
- base/repo.conf 里的每个包都有配方；base/pkgs、local/base-pkgs 下的每个配方都在 repo.conf 里
- 各配方的依赖只指向本仓库的包或锁定的 ALARM 快照里的包
- 配方接口的约定：pkgver() 先看 PSL_FIXED_PKGVER；公开配方的 WORK 输入都是可选的；linux-pico-swan 在内核产物
  不全时算“输入不存在”

要读 WORK 的测试（stageA 的 overlay、packages.txt、锁）在输入不在时跳过并写明原因（公开检出里没有 WORK）。
容器里才能证明的事（包真的装得上、文件权限）在 base/tests/install-check.sh。
"""
import gzip
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import baserepo as B          # noqa: E402
from psl import common as C            # noqa: E402
from psl import pkg as P               # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE_PKGS = ROOT / "base" / "pkgs"
OVERLAY_PKGS = ("psl-filesystem", "psl-system", "psl-update")
ROOTFS = C.WORK / "stageA" / "rootfs"
OVERLAY = ROOTFS / "overlay"
PACKAGES_TXT = ROOTFS / "packages.txt"
PACKAGES_LOCK = ROOTFS / "packages.lock"
LOCK_DB = C.WORK / "stageA" / "cache" / "rootfs-lock-db"
GUARD = 'if [ -n "${PSL_FIXED_PKGVER:-}" ]; then printf \'%s\' "$PSL_FIXED_PKGVER"; return; fi'


def parse_overlay_files(path):
    """overlay.files → [(路径, "f"|"d", 权限或 None, divert)]；规则同 overlay-install.sh 的 psl_overlay_entries。"""
    out = []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        parts = raw.split("#", 1)[0].split()
        if not parts:
            continue
        p, kind, mode, divert = parts[0], "f", None, False
        if p.endswith("/"):
            p, kind = p[:-1], "d"
        segs = p.split("/")
        if p.startswith("/") or "" in segs or "." in segs or ".." in segs:
            raise ValueError("%s 第 %d 行：路径不对：%s" % (path, n, parts[0]))
        for opt in parts[1:]:
            if re.fullmatch(r"mode=[0-7]{4}", opt):
                mode = opt[5:]
            elif opt == "divert":
                divert = True
            else:
                raise ValueError("%s 第 %d 行：选项不认识：%s" % (path, n, opt))
        if kind == "d" and divert:
            raise ValueError("%s 第 %d 行：目录不能 divert" % (path, n))
        out.append((p, kind, mode, divert))
    return out


def overlay_lists():
    return {n: parse_overlay_files(BASE_PKGS / n / "overlay.files") for n in OVERLAY_PKGS}


def overlay_tree():
    """overlay 里算数的条目（规则同引擎的规范化副本：不带点文件和编辑器备份）→ (文件和软链接, 空目录, 全部目录)。"""
    files, empty, dirs = set(), set(), set()
    root = str(OVERLAY)
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        keep = []
        for d in sorted(dirnames):
            if P.is_junk(d):
                continue
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                files.add(os.path.normpath(os.path.join(rel, d)))
            else:
                keep.append(d)
        dirnames[:] = keep
        names = [f for f in filenames if not P.is_junk(f)]
        for f in names:
            files.add(os.path.normpath(os.path.join(rel, f)))
        if rel != ".":
            dirs.add(rel)
            if not names and not keep and not any(os.path.islink(os.path.join(dirpath, d)) for d in dirnames):
                empty.add(rel)
    return files, empty, dirs


def packages_txt():
    """与 stageA/rootfs/in-container/mkrootfs.sh 相同的读法：去掉 # 之后的内容，按空白分词。"""
    out = []
    for line in PACKAGES_TXT.read_text(encoding="utf-8").splitlines():
        out += line.split("#", 1)[0].split()
    return out


def snapshot_names():
    """锁定的 ALARM 快照里的包名和它们的 provides（stageA/cache/rootfs-lock-db/*.db）；读不了时 None。"""
    dbs = sorted(LOCK_DB.glob("*.db")) if LOCK_DB.is_dir() else []
    if not dbs:
        return None
    names = set()
    for db in dbs:
        try:
            raw = gzip.decompress(db.read_bytes())
        except (OSError, EOFError):
            return None
        # desc 的内容在 tar 里是连续的：直接在整个 tar 上找字段，比逐个成员解开快得多
        for m in re.finditer(rb"%NAME%\n([^\n]+)\n", raw):
            names.add(m.group(1).decode())
        for m in re.finditer(rb"%PROVIDES%\n((?:[^\n%][^\n]*\n)+)", raw):
            for prov in m.group(1).decode().split("\n"):
                if prov:
                    names.add(B.dep_name(prov))
    return names


def lock_names():
    """stageA/rootfs/packages.lock 里的包名（基础 rootfs 的依赖闭包）；没有时 None。"""
    if not PACKAGES_LOCK.is_file():
        return None
    out = set()
    for line in PACKAGES_LOCK.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 3 and not line.startswith("#"):
            out.add(parts[1])
    return out


def conf_recipes():
    """base/repo.conf 里存在的配方 → [Recipe]（公开检出里 local/ 的跳过）。"""
    cfg = B.load_config()
    return [B.load_recipe(d) for d in cfg.pkgs if not B.recipe_missing_ok(d)], cfg


def provides_of(recipe):
    head = (recipe.dir / "PKGBUILD").read_text(encoding="utf-8")
    return [B.dep_name(p) for p in (B._pkgbuild_value(head, "provides", recipe.label) or [])]


class OverlayListTest(unittest.TestCase):
    """不读 WORK 的部分：清单本身。"""

    def test_lists_parse_and_are_disjoint(self):
        lists = overlay_lists()
        seen = {}
        for name, entries in lists.items():
            self.assertTrue(entries, "%s 的 overlay.files 是空的" % name)
            for p, kind, mode, divert in entries:
                self.assertNotIn(p, seen, "%s 同时出现在 %s 和 %s 的 overlay.files 里" % (p, seen.get(p), name))
                seen[p] = name

    def test_helper_copies_are_identical(self):
        texts = {(BASE_PKGS / n / "overlay-install.sh").read_text(encoding="utf-8") for n in OVERLAY_PKGS}
        self.assertEqual(len(texts), 1, "三个配方里的 overlay-install.sh 必须相同（改一份就把另外两份也换掉）")

    def test_recipes_declare_overlay_input_and_depend_in_order(self):
        for n in OVERLAY_PKGS:
            r = B.load_recipe("base/pkgs/" + n)
            self.assertEqual([(s.path, s.optional) for s in r.inputs], [("stageA/rootfs/overlay", True)], n)
            self.assertEqual(r.arch, "any", n)
        self.assertIn("psl-filesystem", B.load_recipe("base/pkgs/psl-system").depends)
        self.assertIn("psl-system", B.load_recipe("base/pkgs/psl-update").depends)

    def test_diverted_files_only_in_psl_filesystem(self):
        """divert 要安装脚本配合，只有 psl-filesystem 有；它的安装脚本按目录处理，不写死文件名。"""
        lists = overlay_lists()
        for n in ("psl-system", "psl-update"):
            self.assertEqual([p for p, _, _, d in lists[n] if d], [], n)
        diverted = [p for p, _, _, d in lists["psl-filesystem"] if d]
        self.assertTrue(diverted)
        for p in diverted:
            self.assertTrue(p.startswith("etc/"), p)
        install = (BASE_PKGS / "psl-filesystem" / "psl-filesystem.install").read_text(encoding="utf-8")
        self.assertIn("_div=usr/share/psl-filesystem/divert", install)
        self.assertIn("_divert=usr/share/psl-filesystem/divert",
                      (BASE_PKGS / "psl-filesystem" / "PKGBUILD").read_text(encoding="utf-8"))

    def test_parser_rejects_bad_lines(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "overlay.files"
            for bad in ("/etc/x", "etc/../x", "etc/x mode=440", "etc/x keep", "etc/d/ divert"):
                f.write_text(bad + "\n", encoding="utf-8")
                with self.assertRaises(ValueError, msg=bad):
                    parse_overlay_files(f)
            f.write_text("# 注释\netc/a  # 行尾注释\netc/d/ mode=0750\netc/b mode=0440 divert\n", encoding="utf-8")
            self.assertEqual(parse_overlay_files(f), [("etc/a", "f", None, False), ("etc/d", "d", "0750", False),
                                                       ("etc/b", "f", "0440", True)])


class OverlayAssignmentTest(unittest.TestCase):
    """overlay 文件清单 = 三个包的清单之并（要读 stageA/rootfs/overlay）。"""

    def setUp(self):
        if not OVERLAY.is_dir():
            self.skipTest("没有 %s（公开检出，或 WORK 里没有 stageA）：无法核对 overlay 的文件分配" % "stageA/rootfs/overlay")
        self.lists = overlay_lists()
        self.files, self.empty, self.dirs = overlay_tree()

    def test_every_overlay_file_is_assigned_exactly_once(self):
        assigned = [p for entries in self.lists.values() for p, kind, _, _ in entries if kind == "f"]
        self.assertEqual(len(assigned), len(set(assigned)), "有路径被分配了两次")
        missing = sorted(self.files - set(assigned))
        self.assertEqual(missing, [], "overlay 里有文件还没有分配给任何包（写进 base/pkgs/psl-*/overlay.files）")
        gone = sorted(set(assigned) - self.files)
        self.assertEqual(gone, [], "overlay.files 里有 overlay 已经没有的路径")

    def test_empty_directories_are_assigned(self):
        """规范化的输入副本不带空目录：overlay 里的空目录必须在清单里写成 “目录/”。"""
        listed = {p: mode for entries in self.lists.values() for p, kind, mode, _ in entries if kind == "d"}
        self.assertEqual(sorted(self.empty - set(listed)), [], "overlay 里的空目录没有写进 overlay.files")
        for p, mode in sorted(listed.items()):
            if p not in self.dirs:
                # git 不存空目录：干净检出里没有它，由包按清单建出来（M5.9 在干净检出里发现：只在留着旧空目录的
                # 构建副本里才“存在”）。只有不带 mode= 的空目录条目可以这样；要定权限的目录必须真的在 overlay 里
                self.assertIsNone(mode, "overlay.files 里的目录 %s/（mode=%s）在 overlay 里不存在" % (p, mode))
                continue
            if p not in self.empty:
                self.assertIsNotNone(mode, "%s/ 不是空目录：只有要定权限（mode=）时才需要写出来" % p)

    def test_modes(self):
        """overlay 里只有 0644 / 0755（git 只存可执行位）；别的权限靠清单里的 mode=。sudoers 片段必须是 0440。"""
        for p in sorted(self.files):
            full = OVERLAY / p
            if not full.is_symlink():
                self.assertIn(full.stat().st_mode & 0o7022, (0,), "%s 有组/其他人可写位或特殊位" % p)
        modes = {p: mode for entries in self.lists.values() for p, _, mode, _ in entries}
        for p in self.files:
            if p.startswith("etc/sudoers.d/"):
                self.assertEqual(modes.get(p), "0440", "%s 要 mode=0440（sudo 拒绝别的权限）" % p)
        self.assertEqual(modes.get("etc/sudoers.d"), "0750", "etc/sudoers.d/ 的权限要与 sudo 包相同")
        for p, mode in modes.items():
            if mode is not None and (OVERLAY / p).is_symlink():
                self.fail("%s 是软链接，不能带 mode=" % p)

    def test_scripts_stay_executable(self):
        for p in sorted(self.files):
            if p.startswith(("usr/bin/",)) or (p.startswith("usr/lib/psl/") and
                                               (OVERLAY / p).read_bytes()[:2] == b"#!"):
                self.assertTrue(os.access(str(OVERLAY / p), os.X_OK), "%s 没有可执行位" % p)

    def test_backup_array_matches_etc_config(self):
        """psl-filesystem 的 backup=() = 清单里 /etc 下的普通文件（不含 divert 的、软链接和 *.example）。"""
        head = (BASE_PKGS / "psl-filesystem" / "PKGBUILD").read_text(encoding="utf-8")
        backup = B._pkgbuild_value(head, "backup", "psl-filesystem/PKGBUILD") or []
        want = sorted(p for p, kind, _, divert in self.lists["psl-filesystem"]
                      if kind == "f" and not divert and p.startswith("etc/") and not (OVERLAY / p).is_symlink()
                      and not p.endswith(".example"))
        self.assertEqual(sorted(backup), want)
        for n in ("psl-system", "psl-update"):
            self.assertEqual([p for p, _, _, _ in self.lists[n] if p.startswith("etc/")], [],
                             "%s 不该有 /etc 下的文件（那是 psl-filesystem 的）" % n)

    def test_split_follows_the_design_table(self):
        """分包规则（DESIGN.md §3）：/etc、tmpfiles、preset → psl-filesystem；更新工具 → psl-update；其余 → psl-system。"""
        owner = {p: n for n, entries in self.lists.items() for p, _, _, _ in entries}
        for p in sorted(self.files):
            if p.startswith(("etc/", "usr/lib/tmpfiles.d/", "usr/lib/systemd/system-preset/")):
                self.assertEqual(owner[p], "psl-filesystem", p)
            else:
                self.assertIn(owner[p], ("psl-system", "psl-update"), p)
        self.assertEqual(owner.get("usr/bin/psl-update"), "psl-update")
        # psl-next-boot（psl-system）要用 bootstate：它必须在 psl-system 里，不能在依赖 psl-system 的 psl-update 里
        self.assertEqual(owner.get("usr/lib/psl/bootstate"), "psl-system")
        self.assertEqual(owner.get("usr/lib/psl/gen-unit-overrides"), "psl-system")
        self.assertEqual(owner.get("usr/share/libalpm/hooks/20-psl-unit-overrides.hook"), "psl-system")


# 配方已经写好、但输入（别的会话的导出）还没到位的包：到位后加进 base/repo.conf 并从这里删掉
NOT_YET_LISTED = ("local/pkgs/psl-emu-vivian",)


class RepoManifestTest(unittest.TestCase):
    def test_every_conf_entry_has_a_recipe(self):
        recipes, cfg = conf_recipes()
        self.assertTrue(recipes)
        labels = {r.label for r in recipes}
        for d in cfg.pkgs:
            if B.recipe_missing_ok(d):
                continue
            self.assertTrue((ROOT / d / "PKGBUILD").is_file(), "%s 里没有 PKGBUILD" % d)
            self.assertIn(d, labels)
        names = [n for r in recipes for n in r.names]
        self.assertEqual(len(names), len(set(names)), "包名重复")
        for r in recipes:
            self.assertEqual(Path(r.label).name, r.base, "配方目录名要等于 pkgbase：%s" % r.label)

    def test_every_base_recipe_is_listed(self):
        _, cfg = conf_recipes()
        for top in ("base/pkgs", "local/base-pkgs", "local/pkgs", "pkgs"):
            d = ROOT / top
            if not d.is_dir():
                continue                                   # 公开检出里没有 local/
            for sub in sorted(p for p in d.iterdir() if (p / "PKGBUILD").is_file()):
                if "%s/%s" % (top, sub.name) in NOT_YET_LISTED:
                    continue
                self.assertIn("%s/%s" % (top, sub.name), cfg.pkgs, "配方 %s/%s 不在 base/repo.conf 里" % (top, sub.name))

    def test_base_packages_are_listed_and_ordered(self):
        _, cfg = conf_recipes()
        order = {Path(d).name: i for i, d in enumerate(cfg.pkgs)}
        for n in ("psl-filesystem", "psl-system", "psl-update", "psl-initramfs", "linux-pico-swan", "psl-base"):
            self.assertIn("base/pkgs/" + n, cfg.pkgs)
        for n in ("psl-keyring", "psl-xr"):
            self.assertIn("local/base-pkgs/" + n, cfg.pkgs)
        # 构建时要装的本仓库依赖必须排在前面（引擎也会拒绝；这里早一步发现）
        recipes, _ = conf_recipes()
        provided = {n: r.base for r in recipes for n in r.names}
        for r in recipes:
            for dep in r.install_deps():
                n = B.dep_name(dep)
                if n in provided and provided[n] != r.base:
                    self.assertLess(order[provided[n]], order[r.base], "%s 要排在 %s 前面" % (n, r.base))

    def test_public_recipes_skip_gracefully_without_work(self):
        """base/pkgs 是公开候选：公开检出里没有 WORK，它们的输入都必须是可选的（跳过而不是报错）。"""
        for d in sorted(BASE_PKGS.iterdir()):
            if not (d / "PKGBUILD").is_file():
                continue
            r = B.load_recipe("base/pkgs/" + d.name)
            for s in r.inputs:
                self.assertTrue(s.optional, "%s 的输入 %s 要写成可选（前面加 ?）" % (d.name, s.path))
                self.assertNotEqual(s.path, B.PUBKEY_INPUT, "%s：公开配方不能依赖本机密钥" % d.name)

    def test_pkgver_functions_honour_fixed_pkgver(self):
        recipes, _ = conf_recipes()
        for r in recipes:
            if not r.has_pkgver_func:
                continue
            text = (r.dir / "PKGBUILD").read_text(encoding="utf-8")
            body = text.split("\npkgver() {\n", 1)[1]
            first = [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith("#")][0]
            self.assertEqual(first, GUARD, "%s 的 pkgver() 第一句必须先看 PSL_FIXED_PKGVER" % r.label)

    def test_metapackages_have_no_inputs_beyond_their_check(self):
        base = B.load_recipe("base/pkgs/psl-base")
        self.assertEqual([s.path for s in base.inputs], ["stageA/rootfs/packages.txt"])
        self.assertEqual((base.arch, base.makedepends, base.checkdepends), ("any", [], []))
        for own in ("psl-filesystem", "psl-system", "psl-update", "psl-initramfs"):
            self.assertIn(own, base.depends)
        # 可能不存在的包不能是 psl-base 的依赖（装不上）；只在本地的包不能被公开的元包依赖
        for n in ("linux-pico-swan", "psl-keyring", "psl-xr", "pico-copro", "monado-pico"):
            self.assertNotIn(n, base.depends)
        if (ROOT / "local" / "base-pkgs" / "psl-xr").is_dir():
            xr = B.load_recipe("local/base-pkgs/psl-xr")
            self.assertEqual((xr.arch, sorted(xr.depends), xr.inputs), ("any", ["monado-pico", "pico-copro"], []))

    def test_psl_base_depends_match_packages_txt(self):
        if not PACKAGES_TXT.is_file():
            self.skipTest("没有 stageA/rootfs/packages.txt（公开检出，或 WORK 里没有 stageA）：无法核对 psl-base 的依赖")
        recipes, _ = conf_recipes()
        own = {n for r in recipes for n in r.names}
        base = B.load_recipe("base/pkgs/psl-base")
        alarm = [d for d in base.depends if d not in own]
        want = packages_txt()
        self.assertTrue(want)
        self.assertEqual(sorted(alarm), sorted(want), "psl-base 的 ALARM 依赖要与 stageA/rootfs/packages.txt 是同一个集合")
        # 顺序与 packages.txt 相同，只有“多个包都能提供同一个依赖”时要先出现的那个提到最前面（见配方的说明）
        self.assertEqual([d for d in alarm if d != "iptables-legacy"], [d for d in want if d != "iptables-legacy"])
        if "iptables-legacy" in want:
            self.assertEqual(base.depends[0], "iptables-legacy",
                             "iptables-legacy 要排在最前面：否则 pacman 先为 iproute2 选中 iptables（nft 版），留下 nftables")
        self.assertEqual(len(base.depends), len(set(base.depends)), "psl-base 的 depends 有重复")

    def test_depends_exist_in_repo_or_locked_snapshot(self):
        snap = snapshot_names()
        if snap is None:
            snap = lock_names()
            if snap is None:
                self.skipTest("没有锁定的 ALARM 快照（stageA/cache/rootfs-lock-db/*.db 和 stageA/rootfs/packages.lock "
                              "都读不到；公开检出里没有 WORK）：无法核对依赖是否存在")
            only_base = True                               # packages.lock 只有基础 rootfs 的闭包：只核对基础层的包
        else:
            only_base = False
        recipes, _ = conf_recipes()
        own = {n for r in recipes for n in r.names}
        for r in recipes:
            own.update(provides_of(r))
        bad = []
        for r in recipes:
            if only_base and not r.label.startswith("base/pkgs/"):
                continue
            for dep in r.depends + r.makedepends + r.checkdepends:
                n = B.dep_name(dep)
                if n not in own and n not in snap:
                    bad.append("%s: %s" % (r.label, dep))
        self.assertEqual(bad, [], "这些依赖既不在本仓库里，也不在锁定的 ALARM 快照里")

    def test_base_closure_is_inside_the_locked_rootfs(self):
        """psl-base 拉进来的本仓库包，它们的 ALARM 依赖必须已经在基础 rootfs 的锁（packages.lock）里：
        否则从仓库装出来的镜像会比 stageA 的镜像多出包。"""
        locked = lock_names()
        if locked is None:
            self.skipTest("没有 stageA/rootfs/packages.lock（公开检出，或 WORK 里没有 stageA）：无法核对基础层的依赖闭包")
        recipes, _ = conf_recipes()
        by_name = {n: r for r in recipes for n in r.names}
        todo, seen, bad = ["psl-base"], set(), []
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            for dep in by_name[name].depends:
                n = B.dep_name(dep)
                if n in by_name:
                    todo.append(n)
                elif n not in locked:
                    bad.append("%s: %s" % (name, dep))
        self.assertEqual(sorted(bad), [], "这些依赖不在 stageA/rootfs/packages.lock 里")
        self.assertEqual(sorted(seen), ["psl-base", "psl-filesystem", "psl-initramfs", "psl-system", "psl-update"])


class OptionalInputTest(unittest.TestCase):
    """linux-pico-swan：内核产物不全时算“输入不存在”（psl-inputs 的 require=）；psl-keyring：没有密钥时跳过。"""

    def _cfg(self, work):
        return types.SimpleNamespace(work=Path(work), key_dir=Path(work) / "no-keys")

    def test_linux_pico_swan_requires_complete_output(self):
        r = B.load_recipe("base/pkgs/linux-pico-swan")
        self.assertEqual(len(r.inputs), 1)
        spec = r.inputs[0]
        self.assertEqual((spec.path, spec.optional), ("kernel/out/psl", True))
        for n in ("Image", "config", "System.map", "kernelrelease", "SHA256SUMS", "modules"):
            self.assertIn(n, spec.require)
            self.assertIn(n, spec.only)
        self.assertNotIn("Module.symvers", spec.only)
        with tempfile.TemporaryDirectory() as t:
            cfg = self._cfg(t)
            self.assertIsNone(B.input_root(cfg, spec))                       # 目录不在
            self.assertEqual(B.missing_note(cfg, spec), "kernel/out/psl")
            out = Path(t) / "kernel" / "out" / "psl"
            out.mkdir(parents=True)
            (out / "config-diff.txt").write_text("x\n", encoding="utf-8")   # 现在的状态：只有配置比较
            self.assertIsNone(B.input_root(cfg, spec))
            self.assertIn("还缺 Image", B.missing_note(cfg, spec))
            for n in spec.require:
                if n == "modules":
                    (out / n).mkdir()
                else:
                    (out / n).write_text("x\n", encoding="utf-8")
                if n != spec.require[-1]:
                    self.assertIsNone(B.input_root(cfg, spec), "只差一个也算不存在（%s 之后）" % n)
            self.assertEqual(B.input_root(cfg, spec), out)

    def test_require_option_parsing(self):
        specs = B.parse_inputs("?kernel/out/psl only=Image,modules require=Image,SHA256SUMS\npico-copro\n")
        self.assertEqual(specs[0].require, ("Image", "SHA256SUMS"))
        self.assertEqual(specs[1].require, ())
        # require= 只决定输入在不在，不进输入清单的 N 行（不影响哈希）
        self.assertNotIn("require", specs[0].line())
        for bad in ("pico-copro require=", "pico-copro require=a/b", "pico-copro require=.."):
            with self.assertRaises(C.PslError, msg=bad):
                B.parse_inputs(bad + "\n")

    def test_psl_keyring_is_optional_on_the_public_key(self):
        d = ROOT / "local" / "base-pkgs" / "psl-keyring"
        if not d.is_dir():
            self.skipTest("没有 local/base-pkgs（公开检出）")
        r = B.load_recipe("local/base-pkgs/psl-keyring")
        self.assertEqual([(s.path, s.optional) for s in r.inputs], [(B.PUBKEY_INPUT, True)])
        with tempfile.TemporaryDirectory() as t:
            cfg = self._cfg(t)
            self.assertIsNone(B.input_root(cfg, r.inputs[0]))
            self.assertIn("psl repo key init", B.missing_note(cfg, r.inputs[0]))


if __name__ == "__main__":
    unittest.main()
