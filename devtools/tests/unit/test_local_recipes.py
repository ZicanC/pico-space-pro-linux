"""local/ 下的配方与别的模块的输入保持一致（只在有 local/、旁边有对应模块的检出里执行）；所有配方的校验值和文件对得上。

monado-pico 有两份配方：compositor/pkgs/monado-pico（图形会话那边的，补丁在那里定稿）和这里的
local/pkgs/monado-pico（基础仓库和 psl-local 用的，多 check()）。补丁和新增的源文件必须逐字节相同、打的顺序相同：
只改了一边，这里失败。
"""
import hashlib
import os
import re
import unittest
from pathlib import Path

from psl import common as C

LOCAL = C.DEVTOOLS / "local" / "pkgs"
COMP = C.WORK / "compositor" / "pkgs" / "monado-pico"


def source_array(text: str):
    m = re.search(r"^source=\((.*?)\)", text, re.S | re.M)
    return re.findall(r"'([^']+)'", m.group(1)) if m else []


def patch_order(text: str):
    """prepare() 里打补丁的顺序：devtools 用 _patches=(…)，compositor 用 for p in … ; do。"""
    m = re.search(r"^_patches=\((.*?)\)", text, re.S | re.M) or re.search(r"for p in (.*?); do", text, re.S)
    return re.findall(r"[\w.-]+\.patch", m.group(1)) if m else []


@unittest.skipUnless((LOCAL / "monado-pico" / "PKGBUILD").is_file() and (COMP / "PKGBUILD").is_file(),
                     "没有 local/ 或旁边没有 compositor")
class MonadoRecipeTest(unittest.TestCase):
    def setUp(self):
        self.ours = (LOCAL / "monado-pico" / "PKGBUILD").read_text(encoding="utf-8")
        self.theirs = (COMP / "PKGBUILD").read_text(encoding="utf-8")

    def test_same_sources_in_the_same_order(self):
        self.assertEqual(source_array(self.ours), source_array(self.theirs))
        self.assertTrue(source_array(self.ours))

    def test_sources_are_byte_identical(self):
        for name in source_array(self.theirs):
            a, b = LOCAL / "monado-pico" / name, COMP / name
            self.assertTrue(a.is_file(), "local/pkgs/monado-pico 里没有 %s" % name)
            self.assertEqual(a.read_bytes(), b.read_bytes(), "%s 与 compositor/pkgs/monado-pico 的不同" % name)

    def test_patches_apply_in_the_same_order(self):
        order = patch_order(self.theirs)
        self.assertGreaterEqual(len(order), 11)
        self.assertEqual(patch_order(self.ours), order)

    def test_pkgrel_stays_clear_of_the_compositor_numbers(self):
        """两个内容不同的包不能同号：合成器顺序编号，这边的 pkgrel 从 30 起（合成器 2026-12-12 用到了 21，原来的起点 20 被越过）。"""
        ours = int(re.search(r"^pkgrel=(\d+)$", self.ours, re.M).group(1))
        theirs = int(re.search(r"^pkgrel=(\d+)$", self.theirs, re.M).group(1))
        self.assertGreaterEqual(ours, 30)
        self.assertLess(theirs, 30, "合成器的 pkgrel 到 30 了：这边的起点要再往上挪")


class SourceSumsTest(unittest.TestCase):
    def test_every_recipe_knows_its_files(self):
        """sha256sums 里的值就是配方目录里那些文件的。改了文件（哪怕只是说明）没有改它，makepkg 才会报错，那可能是很久以后。"""
        seen = 0
        for top in (C.DEVTOOLS, C.WORK / "compositor", C.WORK / "desktop", C.WORK / "hybris", C.WORK / "stages" / "hybris"):
            for d, dirs, files in os.walk(top):
                dirs[:] = [n for n in dirs if n not in ("out", "cache", "logs")]
                if "PKGBUILD" not in files:
                    continue
                p = Path(d) / "PKGBUILD"
                text = p.read_text(encoding="utf-8")
                names, sums = (["".join(w) for w in re.findall(r"'([^']*)'|\"([^\"]*)\"|([^\s'\"]+)", m.group(1))] if m else []
                               for m in (re.search(r"^%s=\((.*?)\)" % a, text, re.S | re.M) for a in ("source", "sha256sums")))
                self.assertEqual(len(names), len(sums), p)
                for name, value in zip(names, sums):
                    if (p.parent / name).is_file() and value != "SKIP":
                        self.assertEqual(hashlib.sha256((p.parent / name).read_bytes()).hexdigest(), value, "%s：%s" % (p, name))
                        seen += 1
        self.assertGreater(seen, 20 if LOCAL.is_dir() else 0)


@unittest.skipUnless((LOCAL / "psl-copro-sim" / "PKGBUILD").is_file(), "没有 local/")
class CoproSimRecipeTest(unittest.TestCase):
    def test_built_with_replay_from_the_simulator_headers(self):
        text = (LOCAL / "psl-copro-sim" / "PKGBUILD").read_text(encoding="utf-8")
        self.assertIn("-DCOPRO_SIM_REPLAY", text)
        inputs = (LOCAL / "psl-copro-sim" / "psl-inputs").read_text(encoding="utf-8")
        self.assertRegex(inputs, r"(?m)^simulator only=backend$")
        if (C.WORK / "simulator" / "backend").is_dir():
            for h in re.search(r"^_replay_files=\((.*?)\)", text, re.M).group(1).split():
                self.assertTrue((C.WORK / "simulator" / "backend" / h).is_file(), h)


@unittest.skipUnless((LOCAL / "psl-simulator" / "PKGBUILD").is_file(), "没有 local/")
class SimulatorRecipeTest(unittest.TestCase):
    def test_listed_everywhere(self):
        from psl import baserepo, pkg
        self.assertIn("simulator", pkg.WORK_SOURCES)
        self.assertIn("simulator", baserepo.ALLOWED_INPUTS)
        self.assertIn("local/pkgs/psl-simulator", [d for d, _ in pkg.OPTIONAL_DIRS])
        self.assertIn("local/pkgs/psl-simulator", baserepo.load_config().pkgs)

    def test_does_not_depend_on_backend_packages(self):
        """后端是设备模型的虚拟设备里没有 copro-sim：psl-simulator 不能硬依赖它。"""
        text = (LOCAL / "psl-simulator" / "PKGBUILD").read_text(encoding="utf-8")
        deps = re.search(r"^depends=\((.*?)\)", text, re.S | re.M).group(1)
        for name in ("psl-copro-sim", "monado-pico", "psl-emu-copro"):
            self.assertNotIn(name, deps)

    def test_dropins_read_the_files_the_helper_writes(self):
        d = LOCAL / "psl-simulator"
        helper = (d / "psl-sim-replay").read_text(encoding="utf-8")
        self.assertIn("ENVD=/run/psl-simulator", helper)
        self.assertIn("EnvironmentFile=-/run/psl-simulator/copro-sim.env", (d / "copro-sim-replay.conf").read_text(encoding="utf-8"))
        self.assertIn("EnvironmentFile=-/run/psl-simulator/monado.env", (d / "monado-replay.conf").read_text(encoding="utf-8"))
        self.assertIn('"$ENVD/copro-sim.env"', helper)
        self.assertIn('"$ENVD/monado.env"', helper)
        self.assertIn("/run/psl-simulator", (d / "psl-simulator.tmpfiles").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
