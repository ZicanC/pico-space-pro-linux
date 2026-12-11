"""约束审计（不需要 Docker，几秒钟）。

对应任务约束：
- No vendor binaries, firmware, keys, device identifiers or modinfo author names/emails in any file.
- 依赖逆向代码的部分（pico-copro、monado-pico/pico_swan、copro-sim、协处理器协议）只能在 local/ 下；
  其余（“公开候选”）文件里不能出现协议标识符，也不能依赖 local 包。

目录约定（DESIGN.md §9）：out/、cache/ 是生成物；logs/ 是本地运行记录（.gitignore，不发布）；
local/ 只在本地用。“公开候选”= 除这四个目录以外的一切。
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GENERATED = {"out", "cache", "__pycache__", "build-psl", ".git"}
NOT_PUBLIC = GENERATED | {"logs", "local"}
BAD_SUFFIXES = {".ko", ".so", ".a", ".o", ".bin", ".img", ".mbn", ".elf", ".apk", ".apex", ".zst", ".xz",
                ".gz", ".tar", ".cpio", ".lz4", ".qcow2", ".ext4", ".erofs", ".dtb", ".pem", ".key", ".p12"}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 像邮箱、但不是邮箱的东西：systemd 实例单元名（serial-getty@ttyAMA0.service、user@1000.service），
# RFC 2606/6761 保留域名（example.com、*.invalid、localhost），以及 psl 自己的主机名/用户名写法。
UNIT_SUFFIX = re.compile(r"@[\w.:-]*\.(service|socket|mount|automount|target|timer|path|slice|scope|device|swap)$")
RESERVED_DOMAIN = re.compile(r"@([\w.-]+\.)?(example\.(com|org|net)|invalid|localhost|test|localdomain)$|@localhost\b")
CONTEXT_ALLOW = re.compile(r"(@\.service|@psl-emu-|psl@127\.0\.0\.1|psl@psl-emu-)")
PRIVKEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
# 从 pico-copro（逆向得来）里出现的协议标识符：公开候选文件里一个都不能有
RE_IDENTIFIERS = re.compile(r"brpc_[a-z_]+|[A-Z][A-Za-z]+DataQueue|SlamPointCloudQueue|TrackerBonesQueue|"
                            r"ro\.pxr\.|svr-FIXED_ADDR")
HOME_PATH = re.compile(r"/Users/(?!<)[A-Za-z0-9._-]+")
LOCAL_PACKAGES = ("pico-copro", "psl-copro-sim", "monado-pico", "psl-emu-copro")
SELF = Path(__file__).resolve()


def files(skip):
    for p in ROOT.rglob("*"):
        if any(part in skip for part in p.relative_to(ROOT).parts):
            continue
        if p.is_file():
            yield p


def text(p):
    return p.read_text(errors="replace")


def email_ok(m, ctx):
    s = m.group(0)
    return bool(UNIT_SUFFIX.search(s) or RESERVED_DOMAIN.search(s) or CONTEXT_ALLOW.search(ctx))


def bash_array(src, name):
    """PKGBUILD 里 name=(...) 数组的内容（粗略：够审计用）。"""
    m = re.search(r"^\s*%s=\(([^)]*)\)" % re.escape(name), src, re.M | re.S)
    return m.group(1) if m else ""


class AuditTest(unittest.TestCase):
    def test_no_binaries_or_vendor_types(self):
        bad = []
        for p in files(GENERATED):
            if p.suffix.lower() in BAD_SUFFIXES:
                bad.append(str(p.relative_to(ROOT)))
                continue
            head = p.read_bytes()[:8192]
            if b"\0" in head or head.startswith(b"\x7fELF"):
                bad.append(str(p.relative_to(ROOT)) + "（二进制）")
        self.assertEqual(bad, [], "源码树（含 logs/、local/）里不应有二进制/镜像/固件类文件")

    def test_no_private_keys(self):
        bad = [str(p.relative_to(ROOT)) for p in files(GENERATED) if PRIVKEY.search(text(p))]
        self.assertEqual(bad, [])

    def test_no_emails(self):
        """任何文件（含 logs/ 和 local/）都不能有邮箱，包括内核模块的作者信息。"""
        bad = []
        for p in files(GENERATED):
            if p.resolve() == SELF:
                continue
            t = text(p)
            for m in EMAIL.finditer(t):
                ctx = t[max(0, m.start() - 20):m.end() + 20]
                if not email_ok(m, ctx):
                    bad.append("%s: %s" % (p.relative_to(ROOT), m.group(0)))
        self.assertEqual(bad, [], "不应写入邮箱（含内核模块作者信息）")

    def test_email_filter_itself(self):
        def ok(s):
            m = EMAIL.search(s)
            return m is None or email_ok(m, s)
        self.assertTrue(ok("systemd.mask=serial-getty@ttyGS0.service"))
        self.assertTrue(ok("user@1000.service"))
        self.assertTrue(ok("PACKAGER=<psl-sdk@localhost.invalid>"))
        self.assertFalse(ok("MODULE_AUTHOR(Jane Doe <jane@kernel.org>)"))
        self.assertFalse(ok("contact: someone@gmail.com"))

    def test_logs_have_no_module_authors(self):
        bad = []
        for d in (ROOT / "logs", ROOT / "local" / "logs"):
            for p in d.glob("**/*.log") if d.is_dir() else []:
                for line in text(p).splitlines():
                    if re.search(r"^\s*author:", line) or ("modinfo" in line and EMAIL.search(line)):
                        bad.append("%s: %s" % (p.name, line[:120]))
        self.assertEqual(bad, [])

    def test_public_files_have_no_protocol_identifiers(self):
        """逆向得来的协议标识符（服务名、队列名、原厂属性）只能出现在 local/（以及本地日志）里。"""
        bad = []
        for p in files(NOT_PUBLIC):
            if p.resolve() == SELF:
                continue
            for n, line in enumerate(text(p).splitlines(), 1):
                m = RE_IDENTIFIERS.search(line)
                if m:
                    bad.append("%s:%d: %s" % (p.relative_to(ROOT), n, m.group(0)))
        self.assertEqual(bad, [], "公开候选文件里出现了逆向协议标识符，移到 local/ 或改成通用写法")

    def test_public_files_have_no_home_paths(self):
        bad = []
        for p in files(NOT_PUBLIC):
            if p.resolve() == SELF:
                continue
            for n, line in enumerate(text(p).splitlines(), 1):
                if HOME_PATH.search(line):
                    bad.append("%s:%d" % (p.relative_to(ROOT), n))
        self.assertEqual(bad, [], "公开候选文件里不要写死 /Users/<名字>/… 路径")

    def test_public_pkgbuilds_do_not_need_local_packages(self):
        """local/ 之外的 PKGBUILD 不能（构建或运行时）依赖 local 包，也不能引用逆向代码的源码树。"""
        for p in files(NOT_PUBLIC):
            if p.name != "PKGBUILD":
                continue
            rel = p.relative_to(ROOT).as_posix()
            src = text(p)
            hard = " ".join(bash_array(src, a) for a in ("depends", "makedepends", "checkdepends"))
            for name in LOCAL_PACKAGES:
                self.assertIsNone(re.search(r"(^|[\s'\"])%s([\s'\"<>=]|$)" % re.escape(name), hard),
                                  "%s 依赖 local 包 %s（可以放进 optdepends）" % (rel, name))
            self.assertNotIn("$PSL_WORK/pico-copro", src, rel)
            self.assertNotIn("monado-pico/monado", src, rel)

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
