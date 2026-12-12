"""脚本卫生：变量后面不能紧跟非 ASCII 字符（`$VAR中文`）。

macOS 自带的 bash 3.2 在 UTF-8 环境下把紧跟在变量名后面的非 ASCII 字节也读进变量名：`"$rc（退出码）"` 展开的是
名字带乱码的另一个变量，带 `set -u` 时脚本以 "unbound variable" 退出，不带时悄悄展开成空串。在宿主上运行的脚本
（测试入口、交叉验证）都会碰到。写成 `${VAR}` 就没有歧义。Linux 上 glibc 的 bash 没有这个问题，所以只在容器或
客体里运行、并且是 SDK 镜像或软件包输入的脚本列在 EXEMPT 里（改它们要重建 SDK 镜像或给包升版本）；
新脚本不要往里加。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]            # devtools/
SKIP_TOP = {"out", "cache", "logs"}
SKIP_DIRS = {"__pycache__", "build-psl", ".git"}
SKIP_EXT = {".log", ".md", ".txt", ".transcript", ".out", ".patch", ".py", ".json", ".c", ".h"}
SHEBANG_RE = re.compile(rb"^#!\s*\S*(?:/|env\s+)(?:ba|da|k)?sh\b")
VAR_THEN_NON_ASCII = re.compile(r"(?<!\\)\$([A-Za-z_][A-Za-z0-9_]*)(?=[^\x00-\x7f])")

# 只在 Linux 容器 / 客体里运行的脚本（glibc，不受影响），而且改动它们代价不小：
EXEMPT = {
    # SDK 镜像的配方（sdk.recipe_sha256）：改了要重建 SDK 镜像，基础仓库所有包的输入哈希跟着变
    "sdk/in-container/build-sdk.sh",
    "sdk/in-container/entry.sh",
    "sdk/in-container/export-rootfs.sh",
    "sdk/toolchain/env.sh",
    # 装进客体的包里的脚本：改了对应的包要升版本
    "pkgs/psl-devkit/psl-app-run",
    "pkgs/psl-devkit/psl-devkit-info",
    "pkgs/psl-emu-guest/psl-emu-backend",
    "local/pkgs/psl-copro-sim/psl-copro-env",
}


def shell_files():
    """devtools 下的 shell 脚本（*.sh、*.bash、带 sh/bash shebang 的文件），不含生成物。相对路径。"""
    out = []
    for p in sorted(ROOT.rglob("*")):
        rel = p.relative_to(ROOT)
        if rel.parts[0] in SKIP_TOP or any(part in SKIP_DIRS for part in rel.parts):
            continue
        if p.is_symlink() or not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in (".sh", ".bash"):
            out.append(rel.as_posix())
            continue
        if ext in SKIP_EXT:
            continue
        with open(p, "rb") as f:
            if SHEBANG_RE.match(f.read(128)):
                out.append(rel.as_posix())
    return out


def hits(text: str):
    """→ [(行号, 变量名)]：注释行不算（不会被展开）。"""
    found = []
    for n, line in enumerate(text.split("\n"), 1):
        if line.lstrip().startswith("#"):
            continue
        for m in VAR_THEN_NON_ASCII.finditer(line):
            found.append((n, m.group(1)))
    return found


class VarThenNonAsciiTest(unittest.TestCase):
    def test_pattern(self):
        self.assertEqual(hits('echo "退出码 $rc（预期 0）"'), [(1, "rc")])
        self.assertEqual(hits('echo "$a：$b"'), [(1, "a")])
        self.assertEqual(hits('echo "退出码 ${rc}（预期 0）"'), [])
        self.assertEqual(hits('echo "$rc (ascii)" "\\$x中"'), [])
        self.assertEqual(hits('  # 注释里的 $PSL_WORK）不算'), [])

    def test_no_variable_is_followed_by_non_ascii(self):
        files = shell_files()
        self.assertGreater(len(files), 20, "没有找到脚本：目录布局变了？")
        bad = []
        for rel in files:
            if rel in EXEMPT:
                continue
            text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
            bad += ["%s:%d $%s" % (rel, n, name) for n, name in hits(text)]
        self.assertEqual(bad, [], "变量后面紧跟非 ASCII 字符：写成 ${VAR}（见本文件开头）")

    def test_exemptions_are_still_needed(self):
        """豁免清单不留死条目：文件还在，而且确实还有这种写法。"""
        for rel in sorted(EXEMPT):
            p = ROOT / rel
            if rel.startswith("local/") and not (ROOT / "local").is_dir():
                continue
            self.assertTrue(p.is_file(), "%s 不存在了：从 EXEMPT 里去掉" % rel)
            self.assertTrue(hits(p.read_text(encoding="utf-8", errors="replace")),
                            "%s 已经没有这种写法：从 EXEMPT 里去掉" % rel)


if __name__ == "__main__":
    unittest.main()
