#!/usr/bin/env bash
# psl/avb.py 与 AOSP 工具的交叉验证（不需要 Docker，不碰任何设备，几秒钟）。
#
# 对照物是工作区里只读的 AOSP 脚本：$PSL_WORK/tools/avb/avbtool.py、$PSL_WORK/tools/mkbootimg/{mkbootimg,unpack_bootimg}.py。
# 它们只被 python3 原地执行，不复制、不修改。全程 Algorithm NONE：不签名，不需要 openssl，不用任何密钥
# （chain 描述符里的“公钥”是本脚本生成的固定假字节）。
#
#   (1) AOSP 工具生成的镜像（mkbootimg v4/v3、add_hash_footer、add_hashtree_footer、make_vbmeta_image）
#       → psl/avb.py 解析出的值与 `avbtool info_image` 的输出逐行相同；verify_hash_descriptor 与
#       `avbtool verify_image` 结论一致（原样通过、改 1 字节后都不通过）；vbmeta_digest 等于
#       `avbtool calculate_vbmeta_digest`；parse_boot_header 等于 unpack_bootimg 的输出。
#   (2) psl/avb.py 生成的镜像（make_boot_image、add_hash_footer、make_vbmeta、set_flags）
#       → 与 AOSP 工具用同样输入生成的结果逐字节相同，并被 info_image / verify_image / unpack_bootimg 接受。
#   (3) 仅本地的健全性检查：只读解析工作区里的原厂镜像（如果有），日志里只记一行 PASS/FAIL/SKIP，
#       不记任何哈希、密钥或内容。
#
# 中间文件在 out/tmp/avb-crosscheck/（结束时删除）；日志在 logs/provision/avb-crosscheck.log。
# 环境变量：PSL_WORK（工作区根，默认 devtools 的上一级）、PSL_STOCK_IMAGES（原厂镜像目录，默认自动找）、
# PSL_PYTHON（跑 psl/avb.py 的解释器，默认 /usr/bin/python3）、PSL_AOSP_PYTHON（跑 AOSP 脚本的解释器，默认 python3）。
set -u -o pipefail

DEVTOOLS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="${PSL_WORK:-$(cd "$DEVTOOLS/.." && pwd)}"
PY="${PSL_PYTHON:-/usr/bin/python3}"
[ -x "$PY" ] || PY="$(command -v python3)"
AOSP_PY="${PSL_AOSP_PYTHON:-$(command -v python3)}"
TMP="$DEVTOOLS/out/tmp/avb-crosscheck"
LOG="$DEVTOOLS/logs/provision/avb-crosscheck.log"

STOCK="${PSL_STOCK_IMAGES:-}"
if [ -z "$STOCK" ]; then
    for candidate in "$WORK"/*/images; do
        if [ -f "$candidate/vbmeta.img" ] && [ -f "$candidate/init_boot.img" ]; then
            STOCK="$candidate"
            break
        fi
    done
fi

for tool in avb/avbtool.py mkbootimg/mkbootimg.py mkbootimg/unpack_bootimg.py; do
    if [ ! -f "$WORK/tools/$tool" ]; then
        echo "找不到 AOSP 工具 tools/${tool}（在 PSL_WORK 下）：这个交叉验证需要它" >&2
        exit 2
    fi
done

rm -rf "$TMP"
mkdir -p "$TMP" "$(dirname "$LOG")"
cd "$TMP" || exit 2

export AVBX_DEVTOOLS="$DEVTOOLS" AVBX_TOOLS="$WORK/tools" AVBX_AOSP_PY="$AOSP_PY" AVBX_STOCK="$STOCK"
export PYTHONDONTWRITEBYTECODE=1

{
    echo "# avb-crosscheck $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "# psl 解释器: $("$PY" -c 'import sys; print("python %d.%d.%d" % sys.version_info[:3])')" \
         " AOSP 脚本解释器: $("$AOSP_PY" -c 'import sys; print("python %d.%d.%d" % sys.version_info[:3])')"
    "$PY" - <<'PYEOF'
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.environ["AVBX_DEVTOOLS"])
from psl import avb  # noqa: E402

TOOLS = Path(os.environ["AVBX_TOOLS"])
AOSP_PY = os.environ["AVBX_AOSP_PY"]
AVBTOOL = [AOSP_PY, str(TOOLS / "avb" / "avbtool.py")]
MKBOOTIMG = [AOSP_PY, str(TOOLS / "mkbootimg" / "mkbootimg.py")]
UNPACK = [AOSP_PY, str(TOOLS / "mkbootimg" / "unpack_bootimg.py")]
RELEASE = avb.DEFAULT_RELEASE_STRING
MIB = 1024 * 1024
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  （%s）" % detail) if detail and not ok else ""))
    sys.stdout.flush()


def run(cmd, expect_ok=True):
    """跑 AOSP 工具；返回 (退出码, stdout, stderr)。expect_ok 时非零退出算检查失败。"""
    p = subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    if expect_ok and p.returncode != 0:
        check("运行 %s %s" % (Path(cmd[1]).name, " ".join(str(c) for c in cmd[2:4])), False,
              p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "exit %d" % p.returncode)
    return p.returncode, p.stdout, p.stderr


def pattern(n, seed):
    """固定的假内容（不是随机数）：sha256 计数器流。"""
    out = bytearray()
    i = 0
    while len(out) < n:
        out += hashlib.sha256(("%s:%d" % (seed, i)).encode()).digest()
        i += 1
    return bytes(out[:n])


def info_text(path):
    """用 psl/avb.py 解析出的值，按 `avbtool info_image` 的格式排出来（逐行对照用）。"""
    footer = avb.find_footer(path)
    vb, _ = avb.read_image_vbmeta(path)
    o = []
    if footer:
        o.append("Footer version:           %d.%d" % footer.version)
        o.append("Image size:               %d bytes" % os.path.getsize(str(path)))
        o.append("Original image size:      %d bytes" % footer.original_image_size)
        o.append("VBMeta offset:            %d" % footer.vbmeta_offset)
        o.append("VBMeta size:              %d bytes" % footer.vbmeta_size)
        o.append("--")
    o.append("Minimum libavb version:   %d.%d" % vb.libavb_version)
    o.append("Header Block:             256 bytes")
    o.append("Authentication Block:     %d bytes" % vb.auth_size)
    o.append("Auxiliary Block:          %d bytes" % vb.aux_size)
    if vb.public_key:
        o.append("Public key (sha1):        %s" % hashlib.sha1(vb.public_key).hexdigest())
    o.append("Algorithm:                %s" % vb.algorithm)
    o.append("Rollback Index:           %d" % vb.rollback_index)
    o.append("Flags:                    %d" % vb.flags)
    o.append("Rollback Index Location:  %d" % vb.rollback_index_location)
    o.append("Release String:           '%s'" % vb.release_string)
    o.append("Descriptors:")
    for d in vb.descriptors:
        if isinstance(d, avb.HashDescriptor):
            o += ["    Hash descriptor:",
                  "      Image Size:            %d bytes" % d.image_size,
                  "      Hash Algorithm:        %s" % d.hash_algorithm,
                  "      Partition Name:        %s" % d.partition_name,
                  "      Salt:                  %s" % d.salt.hex(),
                  "      Digest:                %s" % d.digest.hex(),
                  "      Flags:                 %d" % d.flags]
        elif isinstance(d, avb.ChainDescriptor):
            o += ["    Chain Partition descriptor:",
                  "      Partition Name:          %s" % d.partition_name,
                  "      Rollback Index Location: %d" % d.rollback_index_location,
                  "      Public key (sha1):       %s" % hashlib.sha1(d.public_key).hexdigest(),
                  "      Flags:                   %d" % d.flags]
        elif isinstance(d, avb.HashtreeDescriptor):
            o += ["    Hashtree descriptor:",
                  "      Version of dm-verity:  %d" % d.dm_verity_version,
                  "      Image Size:            %d bytes" % d.image_size,
                  "      Tree Offset:           %d" % d.tree_offset,
                  "      Tree Size:             %d bytes" % d.tree_size,
                  "      Data Block Size:       %d bytes" % d.data_block_size,
                  "      Hash Block Size:       %d bytes" % d.hash_block_size,
                  "      FEC num roots:         %d" % d.fec_num_roots,
                  "      FEC offset:            %d" % d.fec_offset,
                  "      FEC size:              %d bytes" % d.fec_size,
                  "      Hash Algorithm:        %s" % d.hash_algorithm,
                  "      Partition Name:        %s" % d.partition_name,
                  "      Salt:                  %s" % d.salt.hex(),
                  "      Root Digest:           %s" % d.root_digest.hex(),
                  "      Flags:                 %d" % d.flags]
        elif isinstance(d, avb.PropertyDescriptor):
            o.append("    Prop: %s -> %s" % (d.key, repr(d.value)[1:]))
        elif isinstance(d, avb.KernelCmdlineDescriptor):
            o += ["    Kernel Cmdline descriptor:",
                  "      Flags:                 %d" % d.flags,
                  "      Kernel Cmdline:        '%s'" % d.kernel_cmdline]
        else:
            o.append("    Unknown descriptor:")
    if not vb.descriptors:
        o.append("    (none)")
    return "\n".join(o) + "\n"


def same_info(name, path):
    rc, out, _ = run(AVBTOOL + ["info_image", "--image", path])
    if rc != 0:
        return
    try:
        mine = info_text(path)
    except avb.AvbError as e:
        check(name, False, "psl 解析失败：%s" % e)
        return
    diff = [(a, b) for a, b in zip(out.splitlines(), mine.splitlines()) if a != b]
    ok = out == mine
    check("%s（%d 行）" % (name, len(out.splitlines())), ok,
          "第一处不同：avbtool=%r psl=%r" % diff[0] if diff else "行数不同")


def avbtool_digest(path, alg="sha256"):
    rc, out, _ = run(AVBTOOL + ["calculate_vbmeta_digest", "--image", path, "--hash_algorithm", alg])
    return out.strip() if rc == 0 else None


def psl_digest(path, alg="sha256"):
    """顶层 vbmeta + 按描述符顺序的各 chained 分区（同目录下 <分区名>.img）。"""
    vb, blob = avb.read_image_vbmeta(path)
    blobs = [blob]
    for c in avb.find_chain_descriptors(vb):
        blobs.append(avb.read_image_vbmeta(Path(path).parent / (c.partition_name + ".img"))[1])
    return avb.vbmeta_digest(blobs, alg)


def psl_verify(vbmeta_path):
    """psl 版的 verify_image：vbmeta 里每个 hash 描述符对同目录的 <分区名>.img。返回 {分区: bool}。"""
    vb, _ = avb.read_image_vbmeta(vbmeta_path)
    return {d.partition_name: avb.verify_hash_descriptor(d, Path(vbmeta_path).parent / (d.partition_name + ".img"))
            for d in vb.descriptors if isinstance(d, avb.HashDescriptor)}


def flip(path, offset):
    data = bytearray(Path(path).read_bytes())
    data[offset] ^= 0x01
    Path(path).write_bytes(bytes(data))


def unpack_info(path, out_dir):
    rc, out, _ = run(UNPACK + ["--boot_img", path, "--out", out_dir])
    return dict(line.split(": ", 1) for line in out.splitlines() if ": " in line) if rc == 0 else None


# 固定输入
RAMDISK = pattern(300000, "ramdisk")
KERNEL = pattern(70001, "kernel")
DTBO = pattern(50000, "dtbo")
SALT_A = bytes(range(32))
SALT_B = bytes(range(64, 96))
FAKE_KEY = pattern(1032, "not-a-key")          # chain 描述符的占位“公钥”：固定的假字节，不是密钥
CMDLINE = "console=ttyS0 androidboot.x=1"
for name, data in (("ramdisk.bin", RAMDISK), ("kernel.bin", KERNEL), ("fake_key.bin", FAKE_KEY)):
    Path(name).write_bytes(data)

# ================================================================ (1) AOSP 生成 → psl 解析
print("== (1) AOSP 工具生成的镜像，由 psl/avb.py 解析 ==")
A = Path("aosp")
A.mkdir()
run(MKBOOTIMG + ["--header_version", "4", "--ramdisk", "ramdisk.bin", "--os_version", "13.0.0",
                 "--os_patch_level", "2024-06", "-o", A / "init_boot.img"])
run(MKBOOTIMG + ["--header_version", "4", "--kernel", "kernel.bin", "--ramdisk", "ramdisk.bin",
                 "--cmdline", CMDLINE, "--os_version", "14.1.2", "--os_patch_level", "2025-01",
                 "-o", A / "boot.img"])
run(MKBOOTIMG + ["--header_version", "3", "--kernel", "kernel.bin", "--ramdisk", "ramdisk.bin",
                 "--cmdline", CMDLINE, "-o", A / "boot_v3.img"])
(A / "dtbo.img").write_bytes(DTBO)
(A / "system.img").write_bytes(pattern(2 * MIB, "system"))
for name in ("init_boot.img", "boot.img", "boot_v3.img"):
    shutil.copy(str(A / name), str(A / (name[:-4] + ".raw")))       # 加 footer 之前的副本

# boot 头：psl 解析 == unpack_bootimg
for name, version in (("init_boot.img", 4), ("boot.img", 4), ("boot_v3.img", 3)):
    info = unpack_info(A / name, Path("unpack") / name)
    if info is None:
        continue
    h = avb.parse_boot_header(A / name)
    mine = {"boot image header version": str(h.version), "kernel_size": str(h.kernel_size),
            "ramdisk size": str(h.ramdisk_size), "os version": h.os_version or "None",
            "os patch level": h.os_patch_level or "None", "command line args": h.cmdline}
    theirs = {k: info.get(k) for k in mine}
    ramdisk_same = (Path("unpack") / name / "ramdisk").read_bytes() == avb.boot_ramdisk(A / name) == RAMDISK
    check("parse_boot_header(%s) == unpack_bootimg（v%d）" % (name, version),
          mine == theirs and h.version == version, "psl=%r unpack=%r" % (mine, theirs))
    check("boot_ramdisk(%s) == unpack_bootimg 解出的 ramdisk" % name, ramdisk_same)

run(AVBTOOL + ["add_hash_footer", "--image", A / "init_boot.img", "--partition_size", 8 * MIB,
               "--partition_name", "init_boot", "--algorithm", "NONE", "--salt", SALT_A.hex()])
run(AVBTOOL + ["add_hash_footer", "--image", A / "boot.img", "--partition_size", 4 * MIB,
               "--partition_name", "boot", "--algorithm", "NONE", "--salt", SALT_B.hex(),
               "--rollback_index", "1793491200", "--prop", "com.android.build.boot.os_version:14"])
run(AVBTOOL + ["add_hash_footer", "--image", A / "dtbo.img", "--partition_size", 1 * MIB,
               "--partition_name", "dtbo", "--algorithm", "NONE", "--salt", "", "--hash_algorithm", "sha512"])
run(AVBTOOL + ["add_hashtree_footer", "--image", A / "system.img", "--partition_size", 4 * MIB,
               "--partition_name", "system", "--algorithm", "NONE", "--salt", SALT_B.hex(),
               "--do_not_generate_fec"])
run(AVBTOOL + ["make_vbmeta_image", "--output", A / "vbmeta.img", "--algorithm", "NONE",
               "--include_descriptors_from_image", A / "init_boot.img",
               "--include_descriptors_from_image", A / "dtbo.img",
               "--padding_size", "4096"])
run(AVBTOOL + ["make_vbmeta_image", "--output", A / "vbmeta_full.img", "--algorithm", "NONE",
               "--chain_partition", "boot:3:fake_key.bin",
               "--include_descriptors_from_image", A / "init_boot.img",
               "--include_descriptors_from_image", A / "dtbo.img",
               "--include_descriptors_from_image", A / "system.img",
               "--prop", "psl.test:value", "--kernel_cmdline", "androidboot.test=1",
               "--rollback_index", "7", "--flags", "1", "--rollback_index_location", "0",
               "--padding_size", "65536"])

for name in ("init_boot.img", "boot.img", "dtbo.img", "system.img", "vbmeta.img", "vbmeta_full.img"):
    same_info("info_image(aosp/%s) == psl 解析" % name, A / name)

vb_full, _ = avb.read_image_vbmeta(A / "vbmeta_full.img")
kinds = sorted(set(type(d).__name__ for d in vb_full.descriptors))
check("vbmeta_full 里五种描述符都解析到了", kinds == ["ChainDescriptor", "HashDescriptor", "HashtreeDescriptor",
                                                    "KernelCmdlineDescriptor", "PropertyDescriptor"], str(kinds))
check("chain 描述符的公钥 blob 原样取回",
      [c.public_key for c in avb.find_chain_descriptors(vb_full)] == [FAKE_KEY])

# verify：原样
rc, out, err = run(AVBTOOL + ["verify_image", "--image", A / "vbmeta.img"])
mine = psl_verify(A / "vbmeta.img")
check("verify_image(aosp/vbmeta.img) 通过，psl verify_hash_descriptor 也都 True",
      rc == 0 and mine == {"init_boot": True, "dtbo": True}, "avbtool rc=%d psl=%r" % (rc, mine))
for name, part in (("init_boot.img", "init_boot"), ("boot.img", "boot"), ("dtbo.img", "dtbo")):
    rc, _, _ = run(AVBTOOL + ["verify_image", "--image", A / name])
    vb, _ = avb.read_image_vbmeta(A / name)
    ok = avb.verify_hash_descriptor(avb.find_hash_descriptor(vb, part), A / name)
    check("verify_image(aosp/%s 自带 footer) 通过，psl 也 True" % name, rc == 0 and ok)

# verify：改 1 字节（各一处：头、ramdisk 中间、image_size 的最后一个字节）
B = Path("aosp-changed")
vb_init, _ = avb.read_image_vbmeta(A / "init_boot.img")
init_size = avb.find_hash_descriptor(vb_init, "init_boot").image_size
for label, offset in (("头", 9), ("ramdisk 中间", 4096 + 123457), ("最后一个字节", init_size - 1)):
    if B.exists():
        shutil.rmtree(str(B))
    shutil.copytree(str(A), str(B))
    flip(B / "init_boot.img", offset)
    rc, _, _ = run(AVBTOOL + ["verify_image", "--image", B / "vbmeta.img"], expect_ok=False)
    mine = psl_verify(B / "vbmeta.img")
    check("改 init_boot 的%s 1 字节：verify_image 失败，psl 也判 init_boot 不符（dtbo 仍符）" % label,
          rc != 0 and mine == {"init_boot": False, "dtbo": True}, "avbtool rc=%d psl=%r" % (rc, mine))
# image_size 之外的 1 字节（footer 前的空洞）：两边都仍然通过
shutil.rmtree(str(B))
shutil.copytree(str(A), str(B))
flip(B / "init_boot.img", 6 * MIB)
rc, _, _ = run(AVBTOOL + ["verify_image", "--image", B / "vbmeta.img"])
check("改 image_size 之外的 1 字节：两边都仍然通过", rc == 0 and psl_verify(B / "vbmeta.img")["init_boot"])
shutil.rmtree(str(B))

# digest
for name in ("vbmeta.img", "vbmeta_full.img", "init_boot.img", "boot.img"):
    for alg in ("sha256", "sha512"):
        theirs = avbtool_digest(A / name, alg)
        if theirs is not None:
            check("vbmeta_digest(aosp/%s, %s) == calculate_vbmeta_digest%s"
                  % (name, alg, "（含 chained boot）" if name == "vbmeta_full.img" else ""),
                  psl_digest(A / name, alg) == theirs)

# set_flags == avbtool 用 --flags 重新生成
for flags in (2, 3):
    run(AVBTOOL + ["make_vbmeta_image", "--output", A / "vbmeta_flags.img", "--algorithm", "NONE",
                   "--include_descriptors_from_image", A / "init_boot.img",
                   "--include_descriptors_from_image", A / "dtbo.img",
                   "--padding_size", "4096", "--flags", str(flags)])
    patched = avb.set_flags((A / "vbmeta.img").read_bytes(), flags)
    check("set_flags(aosp/vbmeta.img, %d) 与 avbtool --flags %d 生成的逐字节相同" % (flags, flags),
          patched == (A / "vbmeta_flags.img").read_bytes())
    Path("patched").mkdir(exist_ok=True)
    (Path("patched") / "vbmeta.img").write_bytes(patched)
    rc, out, _ = run(AVBTOOL + ["info_image", "--image", Path("patched") / "vbmeta.img"])
    check("info_image 认 set_flags 的结果：Flags = %d" % flags,
          rc == 0 and ("Flags:                    %d\n" % flags) in out)

# ================================================================ (2) psl 生成 → AOSP 工具接受
print("== (2) psl/avb.py 生成的镜像，由 AOSP 工具检查 ==")
P = Path("psl")
P.mkdir()
# boot 镜像：与 mkbootimg 逐字节相同 + unpack_bootimg 接受
cases = (("init_boot.img", "init_boot.raw", dict(os_version="13.0.0", os_patch_level="2024-06")),
         ("boot.img", "boot.raw", dict(kernel=KERNEL, cmdline=CMDLINE, os_version="14.1.2",
                                       os_patch_level="2025-01")),
         ("boot_v3.img", "boot_v3.raw", dict(kernel=KERNEL, cmdline=CMDLINE, header_version=3)))
for name, raw, kwargs in cases:
    image = avb.make_boot_image(RAMDISK, **kwargs)
    (P / name).write_bytes(image)
    check("make_boot_image(%s) 与 mkbootimg 逐字节相同（%d 字节）" % (name, len(image)),
          image == (A / raw).read_bytes())
    info = unpack_info(P / name, Path("unpack-psl") / name)
    if info is not None:
        check("unpack_bootimg 接受 psl 的 %s，ramdisk 原样解出" % name,
              info.get("boot image header version") == str(kwargs.get("header_version", 4))
              and (Path("unpack-psl") / name / "ramdisk").read_bytes() == RAMDISK)
(P / "dtbo.img").write_bytes(DTBO)

# add_hash_footer：与 avbtool（同样的 salt 和 release string）逐字节相同
R = Path("aosp-ref")
R.mkdir()
footers = (("init_boot.img", "init_boot.raw", "init_boot", 8 * MIB, SALT_A, "sha256"),
           ("boot.img", "boot.raw", "boot", 4 * MIB, SALT_B, "sha256"),
           ("dtbo.img", None, "dtbo", 1 * MIB, b"", "sha512"))
for name, raw, part, size, salt, alg in footers:
    (R / name).write_bytes((A / raw).read_bytes() if raw else DTBO)
    run(AVBTOOL + ["add_hash_footer", "--image", R / name, "--partition_size", size, "--partition_name", part,
                   "--algorithm", "NONE", "--salt", salt.hex(), "--hash_algorithm", alg,
                   "--internal_release_string", RELEASE])
    avb.add_hash_footer(P / name, size, part, salt, hash_algorithm=alg)
    check("add_hash_footer(%s) 与 avbtool 逐字节相同（%d 字节）" % (name, size),
          (P / name).read_bytes() == (R / name).read_bytes())
    same_info("info_image 接受 psl/%s" % name, P / name)
    rc, _, _ = run(AVBTOOL + ["verify_image", "--image", P / name])
    check("verify_image 接受 psl/%s" % name, rc == 0)
# 幂等：对已有 footer 的镜像再加一次
before = (P / "init_boot.img").read_bytes()
avb.add_hash_footer(P / "init_boot.img", 8 * MIB, "init_boot", SALT_A)
check("add_hash_footer 幂等", (P / "init_boot.img").read_bytes() == before)

# make_vbmeta：与 avbtool make_vbmeta_image 逐字节相同
def descs(*names):
    return [avb.read_image_vbmeta(P / n)[0].descriptors[0] for n in names]

top = avb.make_vbmeta(descs("dtbo.img", "init_boot.img"))           # avbtool 按“类型名_分区名”排序
(P / "vbmeta.img").write_bytes(top)
run(AVBTOOL + ["make_vbmeta_image", "--output", R / "vbmeta.img", "--algorithm", "NONE",
               "--include_descriptors_from_image", R / "init_boot.img",
               "--include_descriptors_from_image", R / "dtbo.img",
               "--padding_size", "65536", "--internal_release_string", RELEASE])
check("make_vbmeta(hash×2) 与 avbtool make_vbmeta_image 逐字节相同（%d 字节）" % len(top),
      top == (R / "vbmeta.img").read_bytes())
chain = avb.make_vbmeta([avb.ChainDescriptor("boot", 3, FAKE_KEY)] + descs("dtbo.img", "init_boot.img"),
                        flags=2, rollback_index=1793491200, pad_to=None)
(P / "vbmeta_chain.img").write_bytes(chain)
run(AVBTOOL + ["make_vbmeta_image", "--output", R / "vbmeta_chain.img", "--algorithm", "NONE",
               "--chain_partition", "boot:3:fake_key.bin",
               "--include_descriptors_from_image", R / "init_boot.img",
               "--include_descriptors_from_image", R / "dtbo.img",
               "--flags", "2", "--rollback_index", "1793491200", "--internal_release_string", RELEASE])
check("make_vbmeta(chain + hash×2, flags=2, rollback) 与 avbtool 逐字节相同（%d 字节）" % len(chain),
      chain == (R / "vbmeta_chain.img").read_bytes())
for name in ("vbmeta.img", "vbmeta_chain.img"):
    same_info("info_image 接受 psl/%s" % name, P / name)

rc, _, _ = run(AVBTOOL + ["verify_image", "--image", P / "vbmeta.img"])
check("verify_image 接受 psl/vbmeta.img（init_boot、dtbo 的 hash 都对）",
      rc == 0 and psl_verify(P / "vbmeta.img") == {"init_boot": True, "dtbo": True})
for name in ("vbmeta.img", "vbmeta_chain.img", "init_boot.img"):
    theirs = avbtool_digest(P / name)
    if theirs is not None:
        check("calculate_vbmeta_digest(psl/%s) == vbmeta_digest" % name, psl_digest(P / name) == theirs)
flip(P / "init_boot.img", 4096 + 99)
rc, _, _ = run(AVBTOOL + ["verify_image", "--image", P / "vbmeta.img"], expect_ok=False)
mine = psl_verify(P / "vbmeta.img")
check("改 psl/init_boot.img 1 字节后 verify_image 失败，psl 也判不符",
      rc != 0 and mine == {"init_boot": False, "dtbo": True}, "avbtool rc=%d psl=%r" % (rc, mine))

# ================================================================ (3) 原厂镜像健全性（只在本地，只记一行）
print("== (3) 本地原厂镜像健全性（只读；只记结论） ==")
stock = os.environ.get("AVBX_STOCK") or ""
if not stock:
    print("stock sanity: SKIP")
else:
    try:
        vb, blob = avb.read_image_vbmeta(Path(stock) / "vbmeta.img")
        found = [avb.find_hash_descriptor(vb, n) for n in ("init_boot", "vendor_boot", "dtbo")]
        ok = (all(found) and vb.signed and avb.auth_hash_ok(blob) is True
              and avb.verify_hash_descriptor(found[0], Path(stock) / "init_boot.img")
              and avb.parse_boot_header(Path(stock) / "init_boot.img").version == 4
              and len(avb.boot_ramdisk(Path(stock) / "init_boot.img")) > 0)
    except Exception:                   # 不把异常文本（可能带内容）写进日志
        ok = False
    results.append(bool(ok))
    print("stock sanity: %s" % ("PASS" if ok else "FAIL"))

failed = results.count(False)
print("== 结果：%d 项检查，%d 通过，%d 失败 ==" % (len(results), len(results) - failed, failed))
sys.exit(1 if failed else 0)
PYEOF
} 2>&1 | tee "$LOG"
rc=${PIPESTATUS[0]}

cd "$DEVTOOLS" || exit 2
rm -rf "$TMP"
exit "$rc"
