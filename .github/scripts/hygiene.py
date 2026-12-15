#!/usr/bin/env python3
"""仓库卫生检查（只用 Python 标准库，CI 和本地都直接运行）。

  hygiene.py files                    已跟踪文件：二进制 / 固件 / 镜像、超大文件、私钥与常见密钥、署名行
  hygiene.py commits <范围>           提交信息里的署名行（范围如 origin/main..HEAD）
  hygiene.py links                    Markdown 内部链接（相对路径）指向的文件是否存在，按基线只报新问题
  hygiene.py shellcheck [--update]    shellcheck（warning 及以上），按 (文件, 规则) 计数和基线比较，只报新问题

在仓库根目录运行。退出码：0 通过，1 发现问题，2 用法或环境错误。
在 GitHub Actions 里运行时，问题会同时输出为 ::error 注解。
"""
import base64
import json
import os
import re
import subprocess
import sys
from collections import Counter

ROOT = os.getcwd()
HERE = os.path.dirname(os.path.abspath(__file__))
GHA = os.environ.get("GITHUB_ACTIONS") == "true"

# ---------------------------------------------------------------- 可调参数
MAX_FILE_BYTES = 2 * 1024 * 1024          # 单个文件上限（目前最大的已跟踪文件约 0.95 MiB）
# 不允许入库的扩展名（固件、镜像、编译产物、压缩包；与 .gitignore 的意图一致）
BANNED_EXT = {
    ".img", ".bin", ".mbn", ".elf", ".ko", ".so", ".o", ".a", ".apk", ".apex", ".jar", ".dex",
    ".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".xz", ".lz4", ".zst", ".br", ".bz2",
    ".cpio", ".dtb", ".dtbo", ".dat", ".qcow2", ".ext4", ".erofs", ".squashfs", ".iso",
    ".exe", ".dll", ".dylib", ".debug", ".pyc", ".class", ".pem", ".p12", ".pfx", ".jks",
    ".keystore",
}
# 文件头魔数（扩展名没问题、内容却是二进制时也能拦住）
MAGIC = [
    (b"\x7fELF", "ELF 可执行文件 / 内核模块"),
    (b"ANDROID!", "Android boot 镜像"),
    (b"VNDRBOOT", "Android vendor_boot 镜像"),
    (b"\x3a\xff\x26\xed", "Android sparse 镜像"),
    (b"CrAU", "OTA payload.bin"),
    (b"\xd0\x0d\xfe\xed", "设备树二进制（DTB）"),
    (b"PK\x03\x04", "zip / apk / jar"),
    (b"\x1f\x8b", "gzip"),
    (b"\xfd7zXZ\x00", "xz"),
    (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"\x02\x21\x4c\x18", "lz4（legacy）"),
    (b"\x04\x22\x4d\x18", "lz4"),
    (b"070701", "cpio（newc）"),
    (b"dex\n", "Android dex"),
]
# 私钥和常见密钥格式
SECRET_RES = [
    (re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"), "私钥（PEM / OpenSSH / PGP）"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key id"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), "GitHub token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{60,}\b"), "GitHub fine-grained token"),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}\b"), "GitLab token"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"), "Slack token"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{32,}\b"), "API secret key（sk-…）"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "Google API key"),
]
# 署名行。模式用 base64 存放，免得本文件自己命中这些检查。
_ATTR = [
    "Y28tYXV0aG9yZWQtYnk6",              # 合著者尾注
    "Z2VuZXJhdGVkIHdpdGggXFs/Y2xhdWRl",  # 工具生成的署名（含 markdown 链接写法）
    "Y2xhdWRlIGNvZGU=",
    "YW50aHJvcGlj",
    "Y2xhdWRlXC4oPzpjb218YWkp",
]
ATTR_RES = [re.compile(base64.b64decode(p).decode(), re.I) for p in _ATTR]

# 豁免：路径前缀。只给确实需要的条目；每条写原因。
ALLOW_PATHS = {
    # README 的截图：模拟器自己渲染的合成画面（快速模式桌面、完整模式的 MR 和 DPU 眼图），不含固件、设备数据或个人信息
    "docs/images/",
}

errors = []


def err(path, msg, line=None):
    errors.append((path, line, msg))


def flush(title):
    if not errors:
        print(f"{title}：通过")
        return 0
    for path, line, msg in errors:
        loc = f"{path}:{line}" if line else path
        print(f"{loc}: {msg}")
        if GHA:
            ln = f",line={line}" if line else ""
            print(f"::error file={path}{ln}::{msg}")
    print(f"{title}：{len(errors)} 个问题")
    return 1


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def tracked():
    """(路径, 模式) 列表，只含工作区里存在的已跟踪文件。"""
    out = []
    for rec in git("ls-files", "-s", "-z").split(b"\0"):
        if not rec:
            continue
        meta, path = rec.split(b"\t", 1)
        mode = meta.split()[0].decode()
        out.append((path.decode("utf-8", "surrogateescape"), mode))
    return out


def allowed(path):
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in ALLOW_PATHS)


# ---------------------------------------------------------------- files
def cmd_files(_args):
    me = os.path.relpath(os.path.abspath(__file__), ROOT)
    n = 0
    for path, mode in tracked():
        if mode == "160000" or mode == "120000" or allowed(path):
            continue                       # 子模块、软链接（目标只是一段文本）
        if not os.path.isfile(path):
            continue
        n += 1
        ext = os.path.splitext(path)[1].lower()
        if ext in BANNED_EXT:
            err(path, f"不允许入库的文件类型 {ext}（固件、镜像、编译产物或压缩包）")
        size = os.path.getsize(path)
        if size > MAX_FILE_BYTES:
            err(path, f"文件过大：{size} 字节，上限 {MAX_FILE_BYTES}")
        with open(path, "rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
        for magic, what in MAGIC:
            if data.startswith(magic):
                err(path, f"内容是二进制：{what}")
                break
        nul = data.count(b"\0")
        # 串口日志里偶尔会混进个别 NUL（控制台噪声），.log 允许极少量；其他文件一个都不行
        if nul and not (ext == ".log" and nul * 1000 <= len(data)):
            err(path, f"包含 NUL 字节（{nul} 个，二进制文件）")
            continue
        text = data.decode("utf-8", "replace")
        for i, line in enumerate(text.splitlines(), 1):
            for rx, what in SECRET_RES:
                if rx.search(line):
                    err(path, f"疑似密钥：{what}", i)
            if path != me:
                if any(rx.search(line) for rx in ATTR_RES):
                    err(path, "署名行（仓库不允许署名）", i)
    print(f"检查了 {n} 个已跟踪文件")
    return flush("文件检查")


# ---------------------------------------------------------------- commits
def cmd_commits(args):
    if len(args) != 1:
        print("用法: hygiene.py commits <范围>", file=sys.stderr)
        return 2
    shas = git("rev-list", "--no-merges", args[0]).decode().split()
    for sha in shas:
        msg = git("show", "-s", "--format=%B", sha).decode("utf-8", "replace")
        for i, line in enumerate(msg.splitlines(), 1):
            if any(rx.search(line) for rx in ATTR_RES):
                err(f"commit {sha[:12]}", f"提交信息第 {i} 行是署名行：{line.strip()[:80]}")
    print(f"检查了 {len(shas)} 个提交（{args[0]}）")
    return flush("提交信息检查")


# ---------------------------------------------------------------- links
LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
REF_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s|$)", re.M)
FENCE_RE = re.compile(r"^(\s*)(```|~~~)")


def md_links(path):
    """返回 (行号, 链接) 列表；跳过代码块和行内代码。"""
    out = []
    in_fence = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f, 1):
            m = FENCE_RE.match(line)
            if m:
                if in_fence is None:
                    in_fence = m.group(2)
                elif m.group(2) == in_fence:
                    in_fence = None
                continue
            if in_fence:
                continue
            line = re.sub(r"`[^`]*`", "", line)
            for rx in (LINK_RE, REF_RE):
                for m in rx.finditer(line):
                    out.append((i, m.group(1)))
    return out


def broken_links():
    files = {p for p, mode in tracked() if mode not in ("160000",)}
    dirs = {os.path.dirname(p) for p in files}
    alld = set()
    for d in dirs:
        while d:
            alld.add(d)
            d = os.path.dirname(d)
    found = []
    for path in sorted(p for p in files if p.lower().endswith(".md")):
        if not os.path.isfile(path):
            continue
        for line, target in md_links(path):
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:", target) or target.startswith(("#", "//")):
                continue                     # 外部链接、邮件、页内锚点
            t = target.split("#", 1)[0].split("?", 1)[0]
            if not t:
                continue
            t = re.sub(r"%20", " ", t)
            if t.startswith("/"):
                rel = os.path.normpath(t.lstrip("/"))
            else:
                rel = os.path.normpath(os.path.join(os.path.dirname(path), t))
            if rel in files or rel in alld or rel == ".":
                continue
            found.append((path, line, target))
    return found


def cmd_links(args):
    base_file = os.path.join(HERE, "md-links-baseline.txt")
    found = broken_links()
    if args == ["--update"]:
        with open(base_file, "w", encoding="utf-8") as f:
            f.write("# Markdown 内部链接基线：已知失效的链接（文件<TAB>链接）。\n"
                    "# 由 .github/scripts/hygiene.py links --update 生成；修好一条就删一条。\n")
            for path, target in sorted({(p, t) for p, _, t in found}):
                f.write(f"{path}\t{target}\n")
        print(f"写入 {base_file}：{len(found)} 条")
        return 0
    base = set()
    if os.path.exists(base_file):
        with open(base_file, encoding="utf-8") as f:
            for line in f:
                if line.strip() and not line.startswith("#"):
                    p, t = line.rstrip("\n").split("\t", 1)
                    base.add((p, t))
    seen = set()
    for path, line, target in found:
        seen.add((path, target))
        if (path, target) not in base:
            err(path, f"链接目标不存在：{target}", line)
    stale = sorted(base - seen)
    print(f"失效链接 {len(found)} 处，其中基线里已有 {len(found) - len(errors)} 处")
    for p, t in stale:
        print(f"提示：基线条目已不再失效，可以删掉：{p}\t{t}")
    return flush("Markdown 链接检查")


# ---------------------------------------------------------------- shellcheck
SHEBANG_RE = re.compile(rb"^#!\s*\S*(?:/|env\s+)(?:ba|da|k)?sh\b")
SKIP_EXT = {".log", ".md", ".txt", ".transcript", ".out", ".patch"}


def shell_files():
    out = []
    for path, mode in tracked():
        if mode in ("120000", "160000") or not os.path.isfile(path):
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext in (".sh", ".bash"):
            out.append(path)
            continue
        if ext in SKIP_EXT:
            continue
        with open(path, "rb") as f:
            head = f.read(128)
        if SHEBANG_RE.match(head):
            out.append(path)
    return sorted(out)


def run_shellcheck(files):
    cmd = os.environ.get("SHELLCHECK", "shellcheck").split()
    found = []
    for i in range(0, len(files), 50):
        chunk = files[i:i + 50]
        r = subprocess.run(cmd + ["-S", "warning", "-f", "json1", "--", *chunk],
                           capture_output=True, text=True)
        if r.returncode not in (0, 1):
            print(r.stderr, file=sys.stderr)
            raise SystemExit(2)
        for c in json.loads(r.stdout or '{"comments": []}')["comments"]:
            found.append((c["file"], c["line"], f"SC{c['code']}", c["level"], c["message"]))
    return found


def cmd_shellcheck(args):
    base_file = os.path.join(HERE, "shellcheck-baseline.txt")
    files = shell_files()
    ver = subprocess.run(os.environ.get("SHELLCHECK", "shellcheck").split() + ["--version"],
                         capture_output=True, text=True).stdout
    m = re.search(r"version:\s*(\S+)", ver)
    ver = m.group(1) if m else "?"
    found = run_shellcheck(files)
    counts = Counter((f, code) for f, _, code, _, _ in found)
    if args == ["--update"]:
        with open(base_file, "w", encoding="utf-8") as f:
            f.write(f"# shellcheck {ver} 基线（-S warning）：每个文件每条规则的已知问题数（文件<TAB>规则<TAB>个数）。\n"
                    "# 由 .github/scripts/hygiene.py shellcheck --update 生成。只允许变少；新文件不应出现在这里。\n")
            for (p, code), n in sorted(counts.items()):
                f.write(f"{p}\t{code}\t{n}\n")
        print(f"写入 {base_file}：{len(counts)} 条，共 {sum(counts.values())} 个问题（{len(files)} 个脚本）")
        return 0
    base = Counter()
    with open(base_file, encoding="utf-8") as f:
        for line in f:
            if line.strip() and not line.startswith("#"):
                p, code, n = line.rstrip("\n").split("\t")
                base[(p, code)] = int(n)
    for (p, code), n in sorted(counts.items()):
        if n > base[(p, code)]:
            extra = n - base[(p, code)]
            for f, line, c, level, msg in found:
                if f == p and c == code:
                    err(p, f"{code}（{level}）：{msg}" + (f"（此规则在本文件新增 {extra} 处，基线 {base[(p, code)]}）"), line)
    fewer = sorted(k for k in base if counts[k] < base[k])
    print(f"shellcheck {ver}：{len(files)} 个脚本，{sum(counts.values())} 个 warning/error，基线 {sum(base.values())}")
    if fewer:
        print(f"提示：{len(fewer)} 条基线可以收紧（问题变少了），可运行 hygiene.py shellcheck --update")
    return flush("shellcheck")


def main():
    cmds = {"files": cmd_files, "commits": cmd_commits, "links": cmd_links, "shellcheck": cmd_shellcheck}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        print(__doc__, file=sys.stderr)
        return 2
    return cmds[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    sys.exit(main())
