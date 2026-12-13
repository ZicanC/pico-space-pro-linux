"""约束审计（不需要 Docker，几秒钟）。

对应任务约束：
- No vendor binaries, firmware, keys, device identifiers or modinfo author names/emails in any file.
- 依赖逆向代码的部分（pico-copro、monado-pico/pico_swan、copro-sim、协处理器协议）只能在 local/ 下；
  其余（“公开候选”）文件里不能出现协议标识符，也不能依赖 local 包。

目录约定（DESIGN.md §9）：顶层的 out/、cache/ 是生成物；logs/ 是本地运行记录（.gitignore，不发布）；
local/ 只在本地用。“公开候选”= 除这四个顶层目录以外的一切（按路径的第一段判断：子目录碰巧叫 local
或 logs 的仍算公开）。

协议标识符清单本身就是逆向知识，所以不写在这里：放在 local/audit/protocol-identifiers.txt（每行一个正则）。
公开检出没有这个文件，那项检查记为 skip。
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GENERATED_TOP = {"out", "cache"}                       # 顶层生成物
GENERATED_ANY = {"__pycache__", "build-psl", ".git"}  # 任何层级的生成物
LOCAL_TOP = {"logs", "local"}                          # 只在本地（不发布）
IDENTIFIERS_FILE = ROOT / "local" / "audit" / "protocol-identifiers.txt"
BAD_SUFFIXES = {".ko", ".so", ".a", ".o", ".bin", ".img", ".mbn", ".elf", ".apk", ".apex", ".zst", ".xz",
                ".gz", ".tar", ".cpio", ".lz4", ".qcow2", ".ext4", ".erofs", ".dtb", ".pem", ".key", ".p12",
                ".der", ".pk8", ".jks", ".zip", ".7z", ".bz2", ".tgz", ".mdt", ".b00", ".fw"}
# 域名部分必须以字母或数字开头：模板占位符 @PSL_NAME@.service.in 之类不是邮箱
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}")
# 像邮箱、但不是邮箱的东西（只看匹配到的字符串本身，不看上下文）：systemd 实例单元名
# （serial-getty@ttyAMA0.service、user@1000.service），RFC 2606/6761 保留域名（example.com、*.invalid、
# *.localhost、*.test），以及 ICANN 留作私用的 .internal（Docker 的 host.docker.internal）。
UNIT_SUFFIX = re.compile(r"@[\w.:-]*\.(service|socket|mount|automount|target|timer|path|slice|scope|device|swap)$")
RESERVED_DOMAIN = re.compile(r"@([\w-]+\.)*(example\.(com|org|net)|invalid|localhost|test|localdomain|internal)$")
PRIVKEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----")
AUTHOR = re.compile(r"^\s*author\s*[:=]|MODULE_AUTHOR\s*\(", re.I | re.M)
# 家目录：/Users/<名字>（macOS）和 /home/<名字>；客体用户 psl、测试里的假用户 other 和文档里的 <占位> 不算
HOME_PATH = re.compile(r"/Users/(?!<)[A-Za-z0-9._-]+|/home/(?!psl\b|other\b|<)[A-Za-z0-9._-]+")
LOCAL_PACKAGES = ("pico-copro", "psl-copro-sim", "monado-pico", "psl-emu-copro", "psl-emu-vivian", "psl-simulator")
DEP_ARRAY = re.compile(r"^\s*((?:make|check)?depends(?:_[A-Za-z0-9_]+)?)\+?=\(([^)]*)\)", re.M | re.S)


def files(public_only=False):
    for p in ROOT.rglob("*"):
        parts = p.relative_to(ROOT).parts
        if parts[0] in GENERATED_TOP or any(part in GENERATED_ANY for part in parts):
            continue
        if public_only and parts[0] in LOCAL_TOP:
            continue
        if p.is_file():
            yield p


def text(p):
    return p.read_text(errors="replace")


def email_ok(s):
    return bool(UNIT_SUFFIX.search(s) or RESERVED_DOMAIN.search(s))


def protocol_identifiers():
    """local/audit/protocol-identifiers.txt → 一个不区分大小写的正则；没有这个文件时 None。"""
    if not IDENTIFIERS_FILE.is_file():
        return None
    pats = [l.strip() for l in text(IDENTIFIERS_FILE).splitlines() if l.strip() and not l.lstrip().startswith("#")]
    return re.compile("|".join("(?:%s)" % p for p in pats), re.I) if pats else None


class AuditTest(unittest.TestCase):
    def test_no_binaries_or_vendor_types(self):
        bad = []
        for p in files():
            if p.suffix.lower() in BAD_SUFFIXES:
                bad.append(str(p.relative_to(ROOT)))
                continue
            data = p.read_bytes()
            if b"\0" in data or data.startswith(b"\x7fELF"):
                bad.append(str(p.relative_to(ROOT)) + "（二进制）")
        self.assertEqual(bad, [], "源码树（含 logs/、local/）里不应有二进制/镜像/固件类文件")

    def test_no_private_keys(self):
        bad = [str(p.relative_to(ROOT)) for p in files() if PRIVKEY.search(text(p))]
        self.assertEqual(bad, [])

    def test_no_emails(self):
        """任何文件（含 logs/、local/ 和这个测试自己）都不能有邮箱，包括内核模块的作者信息。"""
        bad = []
        for p in files():
            for m in EMAIL.finditer(text(p)):
                if not email_ok(m.group(0)):
                    bad.append("%s: %s" % (p.relative_to(ROOT), m.group(0)))
        self.assertEqual(bad, [], "不应写入邮箱（含内核模块作者信息）")

    def test_email_filter_itself(self):
        at = "@"                                   # 拼出来：这个文件自己也要通过邮箱扫描
        def ok(s):
            m = EMAIL.search(s)
            return m is None or email_ok(m.group(0))
        self.assertTrue(ok("systemd.mask=serial-getty" + at + "ttyGS0.service"))
        self.assertTrue(ok("user" + at + "1000.service"))
        self.assertTrue(ok("PACKAGER=<psl-sdk" + at + "localhost.invalid>"))
        self.assertTrue(ok("dev" + at + "example.com"))
        self.assertFalse(ok("MODULE_AUTHOR(Jane Doe <jane" + at + "kernel.org>)"))
        self.assertFalse(ok("contact: someone" + at + "gmail.com"))
        self.assertFalse(ok("ssh psl" + at + "127.0.0.1 jane" + at + "kernel.org"))     # 不靠上下文放行
        self.assertFalse(ok("bob" + at + "localhost.corp.com"))
        begin = "-----BEGIN "                       # 同样拼出来：这个文件自己也要通过私钥扫描
        self.assertTrue(PRIVKEY.search(begin + "PGP PRIVATE KEY BLOCK-----"))
        self.assertTrue(PRIVKEY.search(begin + "OPENSSH PRIVATE KEY-----"))
        self.assertTrue(ok("PSL_NAME" + at + ".service.in") and ok("@PSL_NAME" + at + ".service.in"))
        self.assertTrue(AUTHOR.search("Author: Jane Doe"))
        self.assertTrue(AUTHOR.search('MODULE_AUTHOR("Jane Doe");'))
        self.assertTrue(HOME_PATH.search("/home/jane/x"))
        self.assertFalse(HOME_PATH.search("/home/psl/apps/x and /Users/<name>/y"))

    def test_no_module_authors(self):
        """任何文件里都不能有模块作者信息（modinfo 的 author: 行、MODULE_AUTHOR(...)）。"""
        bad = []
        for p in files():
            if p.resolve() == Path(__file__).resolve():
                continue                            # 上面的过滤器自测里有样例字符串
            for m in AUTHOR.finditer(text(p)):
                line = text(p)[m.start():].splitlines()[0]
                bad.append("%s: %s" % (p.relative_to(ROOT), line[:120]))
        self.assertEqual(bad, [])

    def test_public_files_have_no_protocol_identifiers(self):
        """逆向得来的协议标识符（服务名、队列名、原厂属性、设备节点）只能出现在 local/（以及本地日志）里。"""
        rx = protocol_identifiers()
        if rx is None:
            self.skipTest("没有 local/audit/protocol-identifiers.txt（公开检出）：没有可对照的标识符清单")
        bad = []
        for p in files(public_only=True):
            for n, line in enumerate(text(p).splitlines(), 1):
                m = rx.search(line)
                if m:
                    bad.append("%s:%d: %s" % (p.relative_to(ROOT), n, m.group(0)))
        self.assertEqual(bad, [], "公开候选文件里出现了逆向协议标识符，移到 local/ 或改成通用写法")

    def test_public_files_have_no_home_paths(self):
        bad = []
        for p in files(public_only=True):
            if p.resolve() == Path(__file__).resolve():
                continue                            # 过滤器自测里的样例
            for n, line in enumerate(text(p).splitlines(), 1):
                if HOME_PATH.search(line):
                    bad.append("%s:%d" % (p.relative_to(ROOT), n))
        self.assertEqual(bad, [], "公开候选文件里不要写死 /Users/<名字>/…、/home/<名字>/… 路径")

    def test_public_pkgbuilds_do_not_need_local_packages(self):
        """local/ 之外的 PKGBUILD 不能（构建或运行时）依赖 local 包（optdepends 可以），也不能引用逆向代码的源码树；
        公开的 psl.json 也不能把 local 包写进 sdk_deps / target_deps。"""
        for p in files(public_only=True):
            rel = p.relative_to(ROOT).as_posix()
            if p.name == "PKGBUILD":
                src = text(p)
                for arr, body in DEP_ARRAY.findall(src):
                    for name in LOCAL_PACKAGES:
                        self.assertIsNone(re.search(r"(^|[\s'\"])%s([\s'\"<>=]|$)" % re.escape(name), body),
                                          "%s 的 %s 依赖 local 包 %s（可以放进 optdepends）" % (rel, arr, name))
                for ref in ("PSL_WORK/pico-copro", "PSL_WORK}/pico-copro", "monado-pico/monado", "monado-pico/sim"):
                    self.assertNotIn(ref, src, "%s 引用了逆向代码的源码树（%s）" % (rel, ref))
            elif p.name == "psl.json":
                data = json.loads(text(p))
                for key in ("sdk_deps", "target_deps"):
                    for name in data.get(key) or []:
                        self.assertNotIn(name, LOCAL_PACKAGES, "%s 的 %s 含 local 包 %s" % (rel, key, name))

    def test_public_backends_are_public(self):
        """emu/backends/ 里的后端描述必须能在没有 local/ 的检出里工作。"""
        d = ROOT / "emu" / "backends"
        for p in sorted(d.glob("*.json")) if d.is_dir() else []:
            data = json.loads(text(p))
            self.assertFalse(data.get("local_only", False), "%s 标了 local_only，应放到 local/emu/backends/" % p.name)
            for name in data.get("guest_packages", []):
                self.assertNotIn(name, LOCAL_PACKAGES, "%s 的 guest_packages 含 local 包 %s" % (p.name, name))

    def test_gitignore_keeps_local_records_out(self):
        ign = [l.strip() for l in text(ROOT / ".gitignore").splitlines()]
        for entry in ("out/", "cache/", "logs/"):
            self.assertIn(entry, ign, ".gitignore 应包含 %s" % entry)


if __name__ == "__main__":
    unittest.main()
