#!/usr/bin/env bash
# 端到端证明：psl install 装出来的模拟 super 真的能启动 PSL；psl restore 之后 PSL 找不到根、回到 Android。
# 只用模拟设备（psl simdev）和 QEMU：不接触任何真机，不运行真的 fastboot。默认不用 Docker（PSL_PROVISION_RUNNER）。
#
# 用法: provision/tests/qemu-e2e.sh [--keep] [--help]
#   --keep   结束后保留工作目录 out/provision-e2e/<时间戳>/（默认删除；失败时也删除，日志在 logs/provision/）
# 环境变量:
#   PSL_PROVISION_RUNNER  builder（默认）：mkfs.ext4 和 lpdump 在 Builder VM 的 SDK 根里（psl builder sdk-run；e2fsprogs、
#                         android-tools 来自阶段 A 的 rootfs），QEMU 是宿主上原生的 qemu-system-aarch64（TCG，和容器里同样的参数）；
#                         docker：原来的两个镜像（下面两个变量）
#   PSL_E2E_QEMU          builder 时用的 QEMU（默认 PSL_EMU_NATIVE_QEMU，再不然 PATH 里的 qemu-system-aarch64，即 Homebrew 的；
#                         psl emu 的原生运行方式用的也是它）。宿主还要有 timeout（Homebrew coreutils）
#   PSL_STAGEA            stageA 目录（默认 devtools 上一级里的 stageA）；只读，不修改
#   PSL_E2E_SDK_IMAGE     docker 时：带 e2fsprogs、android-tools（lpdump）的 aarch64 镜像，默认 psl-sdk:latest（psl sdk build --backend docker）
#   PSL_E2E_QEMU_IMAGE    docker 时：带 qemu-system-aarch64 的镜像，默认 psl-emu-qemu:1（psl emu 的 docker 运行方式用的那个）
#   PSL_E2E_RETRIES / PSL_E2E_RETRY_SLEEP   stageA 产物缺失或正在重建时重试的次数和间隔（默认 5 次、60 秒）
#   PSL_E2E_BOOT_TIMEOUT  每次 QEMU 启动的超时秒数（默认 900；TCG 下一次完整启动约 1~3 分钟）
#   PSL_E2E_ASSETS        伪 vendor ramdisk 等 QEMU 素材的目录（默认 stageA 的 out/qemu-assets）
#   PSL_PYTHON            运行 psl 的解释器（默认 /usr/bin/python3，没有就用 python3）
#
# 步骤:
#   1. 核对 stageA 产物（rootfs 的 SHA256SUMS、initramfs、测试内核、伪 vendor ramdisk），把小文件复制进工作目录
#   2. psl simdev create：完整的 swan 布局（真实大小，稀疏文件），已解锁
#   3. SDK 根（或容器）里 mkfs.ext4 -b 4096 生成 var / home / meta 镜像
#   4. psl install（演练）→ psl install --execute（真的 stageA rootfs；init_boot 是模拟设备对应的假镜像，
#      QEMU 直接给内核和 initramfs，所以用不到它）
#   5. psl.lp 核对分区表；SDK 根（或容器）里 AOSP lpdump 和 stageA 的 psl-tool lplist 读安装后的 super，输出存进日志目录
#   6. 把 parts/super.img 包成一块 GPT 盘（分区名 super，稀疏副本，用完即删），QEMU 启动：
#      要求 lpx:psl_root0 挂成根、psl_var0/psl_home/psl_meta 按 stageA 默认配置使用、systemd 到 multi-user
#   7. psl restore --execute --yes-delete-psl-data；psl.lp 断言没有任何 psl_*；整机摘要 = 安装前
#   8. 还原后的 super 同样启动：PSL initramfs 报告找不到根，回到（伪）Android
# 日志: logs/provision/qemu-e2e-<时间戳>.log，串口日志 qemu-e2e-<时间戳>-{installed,restored}.serial.log，
#       lpdump 输出 qemu-e2e-<时间戳>-lpdump.txt
# 退出码: 0 全部通过；1 有检查失败；2 环境不满足（没有 Builder VM / QEMU，或 docker / 镜像；没有 stageA 产物），什么都没验证
set -uo pipefail
DEVTOOLS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
KEEP=0
for a in "$@"; do
  case "$a" in
    --keep) KEEP=1;;
    -h|--help) sed -n '2,34p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "错误: 未知参数 $a" >&2; exit 2;;
  esac
done
: "${PSL_STAGEA:=$DEVTOOLS/../stageA}"
: "${PSL_PROVISION_RUNNER:=builder}"
: "${PSL_E2E_QEMU:=${PSL_EMU_NATIVE_QEMU:-qemu-system-aarch64}}"
: "${PSL_E2E_SDK_IMAGE:=psl-sdk:latest}"
: "${PSL_E2E_QEMU_IMAGE:=psl-emu-qemu:1}"
: "${PSL_E2E_RETRIES:=5}"
: "${PSL_E2E_RETRY_SLEEP:=60}"
: "${PSL_E2E_BOOT_TIMEOUT:=900}"
: "${DOCKER_PLATFORM:=linux/arm64}"
if [ -z "${PSL_PYTHON:-}" ]; then
  if [ -x /usr/bin/python3 ]; then PSL_PYTHON=/usr/bin/python3; else PSL_PYTHON=python3; fi
fi
STAGEA="$(cd "$PSL_STAGEA" 2>/dev/null && pwd -P)" || { echo "错误: 没有 stageA 目录 $PSL_STAGEA" >&2; exit 2; }
export PSL_STAGEA="$STAGEA"
if [ "$PSL_PROVISION_RUNNER" = docker ] && [ -z "${DOCKER_CONFIG:-}" ]; then      # 只含 {} 的配置，避免 macOS 钥匙串弹窗
  export DOCKER_CONFIG="$DEVTOOLS/cache/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi

TS="$(date -u +%Y%m%dT%H%M%SZ)"
LOG_DIR="$DEVTOOLS/logs/provision"; mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/qemu-e2e-$TS.log"
WORK="$DEVTOOLS/out/provision-e2e/$TS"
SIM="$WORK/sim"
SUPER="$SIM/parts/super.img"
PASS=0; FAIL=0
scrub() { if command -v perl >/dev/null 2>&1; then perl -pe 'BEGIN { $| = 1 } s/\Q$ENV{HOME}\E/~/g'; else cat; fi; }   # 日志里不留家目录
exec > >(scrub | tee "$LOG") 2>&1

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
ok()   { PASS=$((PASS+1)); printf 'PASS: %s\n' "$*"; }
bad()  { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$*"; }
chk()  { local d=$1; shift; if "$@"; then ok "$d"; else bad "$d"; fi; }
psl()  { "$PSL_PYTHON" "$DEVTOOLS/bin/psl" "$@"; }
py()   { PYTHONPATH="$DEVTOOLS" "$PSL_PYTHON" "$@"; }
sha()  { shasum -a 256 "$1" | cut -d' ' -f1; }
usage_mb() { du -sm "$1" 2>/dev/null | cut -f1; }
cleanup() {
  rm -f "$WORK/boot/disk.img" 2>/dev/null
  if [ "$KEEP" = 1 ]; then say "保留工作目录 ${WORK#$DEVTOOLS/}（$(usage_mb "$WORK") MB）"
  else rm -rf "$WORK"; rmdir "$DEVTOOLS/out/provision-e2e" 2>/dev/null; fi
}
finish() {   # $1=退出码
  cleanup
  say ""
  say "== 结果：$PASS 通过，$FAIL 失败（退出码 $1）；日志 logs/provision/qemu-e2e-$TS.log"
  sleep 0.3   # 让 tee 写完
  exit "$1"
}
env_fail() { say "环境不满足: $*"; say "（什么都没有验证；这不是通过）"; finish 2; }
# 在串口日志里找正则：must 缺了算失败，mustnot 出现算失败
must()    { local f=$1 re; shift; for re in "$@"; do if grep -qE -- "$re" "$f"; then ok "串口有：$re"; else bad "串口缺少：$re"; fi; done; }
mustnot() { local f=$1 re; shift; for re in "$@"; do if grep -qE -- "$re" "$f"; then bad "串口不应出现：$re"; else ok "串口没有：$re"; fi; done; }

say "# qemu-e2e $TS"
if [ "$PSL_PROVISION_RUNNER" = docker ]; then RUNNER_DESC="docker（sdk 镜像: $PSL_E2E_SDK_IMAGE  qemu 镜像: ${PSL_E2E_QEMU_IMAGE}）"
else RUNNER_DESC="builder（Builder VM 的 SDK 根 + 宿主 QEMU ${PSL_E2E_QEMU}）"; fi
say "# python: $("$PSL_PYTHON" -c 'import sys; print(sys.version.split()[0])')  运行方式: $RUNNER_DESC"

# ---------------------------------------------------------------- 0. 环境
# sdkrun [psl builder sdk-run 的选项…] -- 命令…：Builder VM 的 SDK 根上的一次性 chroot（虚拟机没开时自动开、用完关）
sdkrun() { "$PSL_PYTHON" "$DEVTOOLS/bin/psl" builder sdk-run --no-caches "$@"; }
case "$PSL_PROVISION_RUNNER" in
  builder)
    PYTHONPATH="$DEVTOOLS" "$PSL_PYTHON" -c 'import sys; from psl import builder as B; sys.exit(0 if B.Paths().root_img.is_file() else 1)' \
      || env_fail "Builder VM 没有初始化（psl builder init）"
    command -v "$PSL_E2E_QEMU" >/dev/null 2>&1 || env_fail "没有 ${PSL_E2E_QEMU}（brew install qemu，或用 PSL_E2E_QEMU 指定）"
    TIMEOUT_BIN=$(command -v timeout || command -v gtimeout) || env_fail "没有 timeout（brew install coreutils）"
    export TIMEOUT_BIN
    say "# qemu: $("$PSL_E2E_QEMU" --version | head -1)"
    ;;
  docker)
    command -v docker >/dev/null 2>&1 || env_fail "没有 docker"
    docker info >/dev/null 2>&1 || env_fail "docker 没有在运行"
    have_image() {   # 别的会话正在重建镜像时标签会短暂消失（见过持续约 45 秒）：隔 10 秒再看，最多 9 次
      local i
      for i in 1 2 3 4 5 6 7 8 9; do docker image inspect "$1" >/dev/null 2>&1 && return 0; [ "$i" = 9 ] || sleep 10; done
      return 1
    }
    for img in "$PSL_E2E_SDK_IMAGE" "$PSL_E2E_QEMU_IMAGE"; do
      have_image "$img" || env_fail "没有镜像 ${img}（psl sdk build --backend docker / psl emu 的 docker 运行方式会生成；或用环境变量指定）"
    done
    ;;
  *) env_fail "PSL_PROVISION_RUNNER=${PSL_PROVISION_RUNNER}：只能是 builder 或 docker" ;;
esac

# ---------------------------------------------------------------- 1. stageA 产物
step "1. stageA 产物（只读）"
ROOTFS="$STAGEA/out/rootfs/psl-rootfs-aarch64.ext4"
A_KERNEL="$STAGEA/out/test-kernel/Image"
A_INITRAMFS="$STAGEA/out/initramfs/psl-initramfs.cpio.lz4"
A_PSLTOOL="$STAGEA/out/initramfs/psl-tool"
# 伪 vendor ramdisk / 伪 /init.android：stageA 的测试素材（initramfs/test/make-assets.sh 生成）。默认在 stageA 的
# out/qemu-assets/；那里没有时可以用 PSL_E2E_ASSETS 指到别处生成的一份（例如 OUT_DIR=<别处> 运行 make-assets.sh）。
: "${PSL_E2E_ASSETS:=$STAGEA/out/qemu-assets}"
A_VENDOR_RD="$PSL_E2E_ASSETS/vendor_ramdisk.cpio.lz4"
A_FAKE_ANDROID="$PSL_E2E_ASSETS/fake-android.cpio.lz4"
sum_of() { awk -v n="$2" '$2 == n || $2 == "*"n {print $1}' "$1" 2>/dev/null | head -1; }
STAGEA_WHY=""
stagea_ready() {
  local f want
  for f in "$ROOTFS" "$STAGEA/out/rootfs/SHA256SUMS" "$A_KERNEL" "$A_INITRAMFS" "$A_VENDOR_RD"; do
    [ -s "$f" ] || { STAGEA_WHY="缺少 ${f#$STAGEA/}"; return 1; }
  done
  want=$(sum_of "$STAGEA/out/rootfs/SHA256SUMS" psl-rootfs-aarch64.ext4)
  [ -n "$want" ] || { STAGEA_WHY="out/rootfs/SHA256SUMS 里没有 psl-rootfs-aarch64.ext4"; return 1; }
  ROOTFS_SHA=$(sha "$ROOTFS")
  [ "$ROOTFS_SHA" = "$want" ] || { STAGEA_WHY="rootfs 的 SHA-256（${ROOTFS_SHA}）与 SHA256SUMS（${want}）不符：可能正在重建"; return 1; }
  if [ -f "$STAGEA/out/initramfs/SHA256SUMS" ]; then
    want=$(sum_of "$STAGEA/out/initramfs/SHA256SUMS" psl-initramfs.cpio.lz4)
    [ -z "$want" ] || [ "$(sha "$A_INITRAMFS")" = "$want" ] || { STAGEA_WHY="initramfs 的 SHA-256 与 SHA256SUMS 不符：可能正在重建"; return 1; }
  fi
  if [ -f "$STAGEA/out/test-kernel/SHA256SUMS" ]; then
    want=$(sum_of "$STAGEA/out/test-kernel/SHA256SUMS" Image)
    [ -z "$want" ] || [ "$(sha "$A_KERNEL")" = "$want" ] || { STAGEA_WHY="测试内核的 SHA-256 与 SHA256SUMS 不符"; return 1; }
  fi
  return 0
}
n=0
until stagea_ready; do
  n=$((n+1))
  [ "$n" -gt "$PSL_E2E_RETRIES" ] && env_fail "stageA 产物不可用：${STAGEA_WHY}（重试了 $PSL_E2E_RETRIES 次）"
  say "stageA 产物还不可用：${STAGEA_WHY}；${PSL_E2E_RETRY_SLEEP}s 后重试（$n/${PSL_E2E_RETRIES}）"
  sleep "$PSL_E2E_RETRY_SLEEP"
done
ok "rootfs 与 stageA out/rootfs/SHA256SUMS 相符（${ROOTFS_SHA}，$(( $(stat -f %z "$ROOTFS" 2>/dev/null || stat -c %s "$ROOTFS") / 1048576 )) MiB）"
# 小文件复制进工作目录：之后 stageA 再重建也不影响这一次运行
mkdir -p "$WORK/boot" "$WORK/img" "$WORK/tools"
cp "$A_KERNEL" "$WORK/boot/Image"
cp "$A_INITRAMFS" "$WORK/boot/psl-initramfs.cpio.lz4"
cp "$A_VENDOR_RD" "$WORK/boot/vendor_ramdisk.cpio.lz4"
HAVE_FAKE_ANDROID=0; [ -s "$A_FAKE_ANDROID" ] && { cp "$A_FAKE_ANDROID" "$WORK/boot/fake-android.cpio.lz4"; HAVE_FAKE_ANDROID=1; }
HAVE_PSLTOOL=0; [ -x "$A_PSLTOOL" ] && { cp "$A_PSLTOOL" "$WORK/tools/psl-tool"; HAVE_PSLTOOL=1; }
say "initramfs: $(tr '\n' ' ' < "$STAGEA/out/initramfs/build-info.txt" 2>/dev/null)"
say "rootfs: $(sed -n 's/^image_version=/image_version=/p' "$STAGEA/out/rootfs/build-info.txt" 2>/dev/null)"
say "伪 /init.android（回退测试用）: $([ $HAVE_FAKE_ANDROID = 1 ] && echo 有 || echo 没有，还原后的启动只接受调试 shell 的回退信息)"

# 宿主上的小工具：GPT 包装、分区表摘要、bootconfig（都只用标准库和 psl.lp）
cat > "$WORK/tools/e2e.py" <<'PYEOF'
import json, os, struct, sys, uuid, zlib
from psl import lp
MIB = 1 << 20

def gpt_wrap(src, dst):
    """把 src 放进一块 GPT 盘的唯一分区（名字 super，从 1 MiB 开始），稀疏复制。"""
    size = os.path.getsize(src)
    assert size % 512 == 0
    total = size + 2 * MIB
    lbas = total // 512
    first, last = 2048, 2048 + size // 512 - 1
    ent = (uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le
           + uuid.uuid5(uuid.NAMESPACE_DNS, "psl-e2e-super").bytes_le
           + struct.pack("<QQQ", first, last, 0) + "super".encode("utf-16-le").ljust(72, b"\0"))
    entries = ent + bytes(128 * 127)
    ecrc = zlib.crc32(entries)
    disk_guid = uuid.uuid5(uuid.NAMESPACE_DNS, "psl-e2e-disk").bytes_le
    def header(cur, other, ent_lba):
        h = struct.pack("<8sIIIIQQQQ16sQIII", b"EFI PART", 0x10000, 92, 0, 0, cur, other, 34, lbas - 34,
                        disk_guid, ent_lba, 128, 128, ecrc)
        return (h[:16] + struct.pack("<I", zlib.crc32(h)) + h[20:]).ljust(512, b"\0")
    mbr = bytearray(512)
    mbr[446:462] = struct.pack("<B3sB3sII", 0, b"\x00\x02\x00", 0xEE, b"\xff\xff\xff", 1, min(lbas - 1, 0xFFFFFFFF))
    mbr[510:512] = b"\x55\xaa"
    with open(dst, "wb") as f:
        f.truncate(total)
    sfd = os.open(src, os.O_RDONLY); dfd = os.open(dst, os.O_RDWR)
    copied = 0
    try:
        os.pwrite(dfd, bytes(mbr) + header(1, lbas - 1, 2) + entries, 0)
        os.pwrite(dfd, entries + header(lbas - 1, 1, lbas - 33), (lbas - 33) * 512)
        off = 0
        while off < size:
            try:
                off = os.lseek(sfd, off, os.SEEK_DATA)
            except OSError:          # ENXIO：后面全是洞
                break
            try:
                end = os.lseek(sfd, off, os.SEEK_HOLE)
            except OSError:
                end = size
            while off < end:
                n = min(4 * MIB, end - off)
                chunk = os.pread(sfd, n, off)
                if not chunk:
                    break
                if chunk.count(0) != len(chunk):
                    os.pwrite(dfd, chunk, MIB + off); copied += len(chunk)
                off += len(chunk)
        os.fsync(dfd)
    finally:
        os.close(sfd); os.close(dfd)
    print("GPT 盘 %d MiB（super 从 1 MiB 开始），复制了 %d MiB 的非零数据" % (total // MIB, copied // MIB))

def summary(path):
    md = lp.read_metadata(path)
    rows = md.table()
    psl = [r for r in rows if r[0].startswith("psl_")]
    android = [r for r in rows if not r[0].startswith("psl_")]
    out = {"psl": {r[0]: r[3] for r in psl},
           "psl_groups": sorted(set(r[2] for r in psl)),
           "android_nonzero": sorted(r[0] for r in android if r[3] > 0),
           "android_zero": sorted(r[0] for r in android if r[3] == 0),
           "total": len(rows), "device_size": md.device_size, "free_bytes": md.free_bytes(),
           "slots_equal": len(set(lp.metadata_slot_digests(path))) == 1}
    # fastbootd 只写 slot-count（2）个元数据槽：槽 0、1 相同，第 3 个槽保持安装前的内容
    digests = lp.metadata_slot_digests(path)
    out["boot_slots_equal"] = digests[0] == digests[1]
    out["slot2_psl"] = sum(1 for r in lp.read_metadata(path, 2).table() if r[0].startswith("psl_"))
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))

def bootconfig(rd, text, out):
    """内核 Documentation/admin-guide/bootconfig.rst 的格式（与 stageA qemu-tests.sh 的 mkbootconfig 相同）。"""
    data = open(rd, "rb").read(); bc = text.encode() + b"\0"
    bc += b"\0" * ((-len(bc)) % 4)
    open(out, "wb").write(data + bc + struct.pack("<II", len(bc), sum(bc) & 0xffffffff) + b"#BOOTCONFIG\n")

def scrub_log(path):
    """串口日志里内核会打印邮件列表地址和模块作者（例如 device-mapper、pps_core 的启动信息）：logs/ 里不留邮箱和人名。
    systemd 的实例单元名（serial-getty@ttyAMA0.service）不是邮箱，保持原样。"""
    import re
    email = re.compile(r"<?[A-Za-z0-9._%+-]+@[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}>?")
    unit = re.compile(r"\.(service|socket|mount|automount|target|timer|path|slice|scope|device|swap)>?$")
    out = []
    for line in open(path, encoding="utf-8", errors="replace"):
        if email.search(line) and not all(unit.search(m.group(0)) for m in email.finditer(line)):
            line = re.sub(r"Copyright\b.*", "[版权行已删]", line.rstrip("\n")) + "\n"
            line = email.sub(lambda m: m.group(0) if unit.search(m.group(0)) else "[邮箱已删]", line)
        out.append(line)
    open(path, "w", encoding="utf-8").write("".join(out))

def psl_sizes():
    from psl import simdev
    lay = simdev.load_layout("swan")
    print(" ".join("%s=%d" % (p["name"], p["size"]) for p in lay["psl"]["partitions"]))

if __name__ == "__main__":
    globals()[sys.argv[1].replace("-", "_")](*sys.argv[2:])
PYEOF
jget() { "$PSL_PYTHON" -c 'import json,sys; d=json.loads(sys.argv[1]); v=eval(sys.argv[2], {"d": d}); print(v if not isinstance(v, (list, dict)) else json.dumps(v, ensure_ascii=False, sort_keys=True))' "$1" "$2"; }

# ---------------------------------------------------------------- 2. 模拟设备
step "2. 模拟设备：完整的 swan 布局（真实大小，稀疏），已解锁"
psl simdev create --dir "$SIM" --layout swan --unlocked || { bad "psl simdev create"; finish 1; }
DIGEST0=$(psl simdev digest --dir "$SIM")
INFO=$(psl simdev info --dir "$SIM" --json)
VBD=$(jget "$INFO" 'd["kit-vbmeta-digest"]')
chk "新建的模拟设备和量产真机一样读不回分区（fetch = user-build）；恢复包的 vbmeta digest 可读" \
  test "$(jget "$INFO" 'd["fetch"]'):${#VBD}" = "user-build:64"
SUM0=$(py "$WORK/tools/e2e.py" summary "$SUPER")
say "安装前：整机摘要 $DIGEST0"
say "安装前的分区表：$SUM0"
chk "super 是 20480 MiB，里面是 7 个有内容的 Android 逻辑分区（_a）+ 7 个大小为 0 的 _b，没有 psl_*" \
  test "$(jget "$SUM0" '(d["device_size"], len(d["android_nonzero"]), len(d["android_zero"]), len(d["psl"]))')" = "(21474836480, 7, 7, 0)"
say "磁盘占用：模拟设备 $(usage_mb "$SIM") MB（super.img 名义大小 $(( $(stat -f %z "$SUPER" 2>/dev/null || stat -c %s "$SUPER") / 1048576 )) MiB）"

# ---------------------------------------------------------------- 3. var / home / meta 镜像
step "3. mkfs.ext4 -b 4096（${PSL_PROVISION_RUNNER}）：psl_var0 / psl_home / psl_meta 的镜像"
SIZES=$(py "$WORK/tools/e2e.py" psl-sizes); say "布局档案里的 PSL 分区大小（字节）：$SIZES"
size_of() { echo "$SIZES" | tr ' ' '\n' | sed -n "s/^$1=//p"; }
if [ "$PSL_PROVISION_RUNNER" = docker ]; then
  docker run --rm --platform "$DOCKER_PLATFORM" --entrypoint /bin/bash \
    -v "$DEVTOOLS/provision/tests/in-container:/src:ro" -v "$WORK/img:/w" "$PSL_E2E_SDK_IMAGE" \
    /src/e2e-mkimages.sh "$(size_of psl_var0)" "$(size_of psl_home)" "$(size_of psl_meta)"
else
  # /w 是 out 挂载：开始为空，结束后并回 $WORK/img（镜像是稀疏文件）
  sdkrun --name provision-e2e-mkimages -w /tmp -v "$DEVTOOLS/provision/tests/in-container:/src:ro" -v "$WORK/img:/w:out" \
    -- /bin/bash /src/e2e-mkimages.sh "$(size_of psl_var0)" "$(size_of psl_home)" "$(size_of psl_meta)"
fi || { bad "生成 ext4 镜像"; finish 1; }
ok "var / home / meta 镜像已生成（4 KiB 块，e2fsck 干净）"

# ---------------------------------------------------------------- 4. 安装
step "4. psl install（演练，然后 --execute）"
INSTALL_ARGS=(--device "sim:$SIM" --rootfs "$ROOTFS" --var-image "$WORK/img/var.e2e.img"
              --home-image "$WORK/img/home.e2e.img" --meta-image "$WORK/img/meta.e2e.img" --vbmeta-digest "$VBD")
psl install "${INSTALL_ARGS[@]}" > "$WORK/install-dry.txt" 2>&1; rc=$?
tail -n 6 "$WORK/install-dry.txt"
chk "演练：退出码 0" test "$rc" = 0
chk "演练之后整机摘要不变（没有写任何东西）" test "$(psl simdev digest --dir "$SIM")" = "$DIGEST0"
t0=$(date +%s)
psl install "${INSTALL_ARGS[@]}" --execute > "$WORK/install-exec.txt" 2>&1; rc=$?
grep -vE '^\s*$' "$WORK/install-exec.txt" | tail -n 28
chk "psl install --execute：退出码 0（$(( $(date +%s) - t0 ))s）" test "$rc" = 0
[ "$rc" = 0 ] || { say "安装失败，后面的步骤不做"; cat "$WORK/install-exec.txt"; finish 1; }
VERDICT=$(psl simdev boot --dir "$SIM" --dry-run --json 2>/dev/null)
say "模拟设备的启动判定：$VERDICT"
chk "启动判定 = psl" bash -c 'echo "$1" | grep -qE "\"(verdict|mode|result)\": *\"psl\""' _ "$VERDICT"
say "磁盘占用：模拟设备 $(usage_mb "$SIM") MB，工作目录 $(usage_mb "$WORK") MB"

# ---------------------------------------------------------------- 5. 分区表：psl.lp / lpdump / psl-tool
step "5. 安装后的 super：psl.lp、AOSP lpdump、stageA psl-tool lplist"
SUM1=$(py "$WORK/tools/e2e.py" summary "$SUPER")
say "安装后的分区表：$SUM1"
chk "7 个有内容的 Android 分区 + 6 个 psl_*（default 组）；元数据槽 0、1 一致，第 3 个槽没被写过（里面没有 psl_*）" \
  test "$(jget "$SUM1" '(len(d["android_nonzero"]), sorted(d["psl"]), d["psl_groups"], d["boot_slots_equal"], d["slots_equal"], d["slot2_psl"])')" = \
       "(7, ['psl_home', 'psl_meta', 'psl_root0', 'psl_root1', 'psl_var0', 'psl_var1'], ['default'], True, False, 0)"
chk "Android 分区的名字集合与安装前相同" test "$(jget "$SUM1" 'd["android_nonzero"] + d["android_zero"]')" = "$(jget "$SUM0" 'd["android_nonzero"] + d["android_zero"]')"
py -m psl.lp dump "$SUPER" > "$WORK/lp-dump.txt" 2>&1 || bad "python3 -m psl.lp dump"
LPDUMP_OUT="$LOG_DIR/qemu-e2e-$TS-lpdump.txt"
LPDUMP_SH='set -e; for s in 0 1 2; do echo "## lpdump --slot $s"; lpdump --slot $s /p/super.img; done
     if [ -x /t/psl-tool ]; then echo "## psl-tool lplist _a"; /t/psl-tool lplist /p/super.img _a; fi'
if [ "$PSL_PROVISION_RUNNER" = docker ]; then
  docker run --rm --platform "$DOCKER_PLATFORM" --entrypoint /bin/bash -v "$SIM/parts:/p:ro" -v "$WORK/tools:/t:ro" \
    "$PSL_E2E_SDK_IMAGE" -c "$LPDUMP_SH" > "$LPDUMP_OUT" 2> "$WORK/lpdump.err"; rc=$?
else
  # super.img 是 20 GiB 的稀疏文件：工作目录在 WORK 里时经 9p 只读挂进去，不复制
  sdkrun --name provision-e2e-lpdump -w /tmp -v "$SIM/parts:/p:ro" -v "$WORK/tools:/t:ro" -- /bin/bash -c "$LPDUMP_SH" \
    > "$LPDUMP_OUT" 2> "$WORK/lpdump.err"; rc=$?
fi
chk "AOSP lpdump 读得出安装后的 super（三个槽；输出 logs/provision/qemu-e2e-$TS-lpdump.txt）" test "$rc" = 0
[ "$rc" = 0 ] || cat "$WORK/lpdump.err"
awk '/^## lpdump --slot 0/{f=1; next} /^## /{f=0} f' "$LPDUMP_OUT" > "$WORK/lpdump-slot0.txt"
chk "lpdump --slot 0 的输出与 python3 -m psl.lp dump 逐行相同" diff -q "$WORK/lpdump-slot0.txt" "$WORK/lp-dump.txt"
chk "lpdump 列出了全部 6 个 psl_*" test "$(grep -cE '^ *Name: psl_(meta|home|var0|var1|root0|root1)$' "$WORK/lpdump-slot0.txt")" = 6
if [ "$HAVE_PSLTOOL" = 1 ]; then
  awk '/^## psl-tool lplist/{f=1; next} /^## /{f=0} f' "$LPDUMP_OUT" > "$WORK/psl-tool-lplist.txt"
  sed 's/^/   | /' "$WORK/psl-tool-lplist.txt"
  chk "stageA psl-tool lplist 列出了全部 6 个 psl_*" test "$(grep -cE '^psl_(meta|home|var0|var1|root0|root1) ' "$WORK/psl-tool-lplist.txt")" = 6
else
  say "SKIP: stageA out/initramfs/psl-tool 不存在，不做 psl-tool lplist"
fi

# ---------------------------------------------------------------- 6. QEMU：安装后的 super
# run_qemu 名称 "cmdline" "bootconfig|-" "额外 cpio|-" [串口输入文件] → 串口日志 logs/provision/qemu-e2e-<ts>-<名称>.serial.log
run_qemu() {
  local name=$1 cmd=$2 bcfg=$3 extra=$4 input=${5:-} t0 rc
  SERIAL="$LOG_DIR/qemu-e2e-$TS-$name.serial.log"
  py "$WORK/tools/e2e.py" gpt-wrap "$SUPER" "$WORK/boot/disk.img" || { bad "${name}：生成 GPT 盘"; return 1; }
  say "磁盘占用：GPT 盘副本 $(usage_mb "$WORK/boot/disk.img") MB，工作目录合计 $(usage_mb "$WORK") MB"
  # 和真机一样：vendor_boot ramdisk 在前，init_boot（PSL）ramdisk 在后，直接拼接
  cat "$WORK/boot/vendor_ramdisk.cpio.lz4" "$WORK/boot/psl-initramfs.cpio.lz4" > "$WORK/boot/rd"
  [ "$extra" != - ] && cat "$WORK/boot/$extra" >> "$WORK/boot/rd"
  if [ "$bcfg" != - ]; then py "$WORK/tools/e2e.py" bootconfig "$WORK/boot/rd" "$bcfg" "$WORK/boot/rd.bc" && mv "$WORK/boot/rd.bc" "$WORK/boot/rd"; cmd="$cmd bootconfig"; fi
  rm -f "$WORK/boot/input"; [ -n "$input" ] && cp "$input" "$WORK/boot/input"
  say "QEMU（${name}）：cmdline: $cmd${bcfg:+ ；bootconfig: $bcfg}"
  t0=$(date +%s)
  local prompt='(\[root@[^]]*\]|root@[A-Za-z0-9_.-]+:[^ ]*)# '
  if [ "$PSL_PROVISION_RUNNER" = docker ]; then
    docker run --rm --platform "$DOCKER_PLATFORM" --entrypoint /bin/bash \
      -v "$DEVTOOLS/provision/tests/in-container:/src:ro" -v "$WORK/boot:/w:ro" -v "$LOG_DIR:/logs" "$PSL_E2E_QEMU_IMAGE" \
      /src/e2e-qemu.sh "qemu-e2e-$TS-$name.serial.log" "$PSL_E2E_BOOT_TIMEOUT" "$cmd" "$prompt"
  else
    # 同一个脚本直接在宿主上跑：/w、/logs 换成宿主目录，QEMU 换成原生的（参数相同，TCG）
    E2E_W="$WORK/boot" E2E_LOGS="$LOG_DIR" E2E_QEMU="$PSL_E2E_QEMU" E2E_TIMEOUT="$TIMEOUT_BIN" \
      bash "$DEVTOOLS/provision/tests/in-container/e2e-qemu.sh" "qemu-e2e-$TS-$name.serial.log" "$PSL_E2E_BOOT_TIMEOUT" "$cmd" "$prompt"
  fi
  rc=$?
  rm -f "$WORK/boot/disk.img"
  py "$WORK/tools/e2e.py" scrub-log "$SERIAL" || bad "${name}：清理串口日志"
  say "QEMU（${name}）结束：$(( $(date +%s) - t0 ))s，qemu 退出码 ${rc}，串口日志 logs/provision/qemu-e2e-$TS-$name.serial.log（$(wc -l < "$SERIAL" | tr -d ' ') 行）"
  grep -E "^psl-init:|PSL-E2E|FAKE-ANDROID" "$SERIAL" | awk '!seen[$0]++' | sed 's/^/   | /' | head -80
  if [ "$rc" = 124 ]; then bad "${name}：QEMU 超时（${PSL_E2E_BOOT_TIMEOUT}s）"; else ok "${name}：QEMU 在超时之内自己退出（退出码 ${rc}）"; fi
}

step "6. QEMU 启动安装后的 super（stageA 测试内核 + 伪 vendor ramdisk + PSL initramfs，默认配置）"
# 模拟 super 里 Android 的逻辑分区（vendor_a、vendor_dlkm_a、system_dlkm_a）只有标记，不是文件系统：
# stageA 的 psl_partsets 钩子映射得上、挂载不上，只记一条警告然后继续（mount_dlkm_from_super || return 0），
# 所以这里不往这些分区里放任何东西；启动所需的 virtio_blk 等模块来自 stageA 的伪 vendor ramdisk。
# 串口上 root 自动登录（stageA 开发镜像 dev_autologin=1）之后喂下面的命令；标记拼成 PSL-E2E，回显的命令行里没有这个串。
cat > "$WORK/input.installed" <<'EOF'
M=PSL-E2""E
echo "$M state=$(timeout 420 systemctl is-system-running --wait)"
echo "$M target=$(systemctl is-active multi-user.target) bootok=$(systemctl is-active psl-boot-success.service) pid1=$(cat /proc/1/comm)"
systemctl --failed --no-legend --plain | sed "s/^/$M failed: /"
echo "$M root=$(findmnt -rn -o SOURCE,FSTYPE,OPTIONS -M / | cut -d, -f1)"
echo "$M var=$(findmnt -rn -o SOURCE,FSTYPE -M /var) home=$(findmnt -rn -o SOURCE,FSTYPE -M /home)"
echo "$M mapper=$(ls /dev/mapper | tr '\n' ' ')"
echo "$M marker var=$(cat /var/psl-e2e-marker 2>&1) home=$(cat /home/psl-e2e-marker 2>&1)"
sed "s/^/$M state: /" /run/psl/state
echo "$M meta=$(tr '\n' ' ' < /run/psl/meta/bootstate)"
echo "$M os=$(sed -n 's/^IMAGE_VERSION=//p' /usr/lib/psl/image-info) kernel=$(uname -r)"
echo "$M done"
systemctl poweroff
EOF
run_qemu installed "console=ttyAMA0 panic=-1" 'androidboot.slot_suffix = "_a"' - "$WORK/input.installed"
S="$SERIAL"
must "$S" \
  '根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0（rw,noatime）' \
  '/var：lpx:psl_var0 → /dev/mapper/psl_var0' \
  '/home：lpx:psl_home → /dev/mapper/psl_home' \
  'psl_meta：第 1 次启动，Linux 尝试 1/3' \
  'PSL-E2E target=active bootok=active pid1=systemd' \
  'PSL-E2E root=/dev/mapper/psl_root0 ext4 rw' \
  'PSL-E2E var=/dev/mapper/psl_var0 ext4 home=/dev/mapper/psl_home ext4' \
  'PSL-E2E mapper=.*psl_home .*psl_meta .*psl_root0 .*psl_var0 ' \
  'PSL-E2E marker var=psl-e2e var image home=psl-e2e home image' \
  'PSL-E2E state: META=mounted' \
  'PSL-E2E meta=.*SLOT0_STATE=good' \
  'PSL-E2E done'
mustnot "$S" 'Kernel panic' 'FAKE-ANDROID' '回到 Android' '调试 shell：' 'Timed out waiting for device' \
  '(/init|/init_functions|/hooks/[a-z_]+): line [0-9]+:'
say "系统状态（只记录，不作为通过条件；模拟 super 里没有真的 system_dlkm/vendor_dlkm，依赖它们的单元可能失败）："
grep -E 'PSL-E2E (state=|failed:|os=)' "$S" | sed 's/^/   | /'
say "psl_partsets 对假的 Android 分区的处理（只记录）："
grep -E '^psl-init:.*(映射逻辑分区|挂载 (system_dlkm|vendor_dlkm|vendor) 失败|槽位)' "$S" | sed 's/^/   | /' | head -8

# ---------------------------------------------------------------- 7. 还原
step "7. psl restore --execute --yes-delete-psl-data"
psl simdev reconnect --dir "$SIM" --mode bootloader >/dev/null || bad "simdev reconnect --mode bootloader（相当于按键进 bootloader）"
psl restore --device "sim:$SIM" --execute --yes-delete-psl-data > "$WORK/restore-exec.txt" 2>&1; rc=$?
grep -vE '^\s*$' "$WORK/restore-exec.txt" | tail -n 16
chk "psl restore --execute：退出码 0" test "$rc" = 0
SUM2=$(py "$WORK/tools/e2e.py" summary "$SUPER")
say "还原后的分区表：$SUM2"
chk "psl.lp：super 里没有任何 psl_*" test "$(jget "$SUM2" 'len(d["psl"])')" = 0
chk "psl.lp：还原后的分区表摘要与安装前完全相同" test "$SUM2" = "$SUM0"
DIGEST2=$(psl simdev digest --dir "$SIM")
chk "整机摘要 = 安装前（${DIGEST0}）" test "$DIGEST2" = "$DIGEST0"
VERDICT=$(psl simdev boot --dir "$SIM" --dry-run --json 2>/dev/null)
chk "启动判定 = android" bash -c 'echo "$1" | grep -qE "\"(verdict|mode|result)\": *\"android\""' _ "$VERDICT"

# ---------------------------------------------------------------- 8. QEMU：还原后的 super
step "8. QEMU 启动还原后的 super：PSL initramfs 应该找不到根并回退"
if [ "$HAVE_FAKE_ANDROID" = 1 ]; then
  # 与 stageA 的 T4 相同：ramdisk 里带伪 /init.android，倒计时没人接手就交给它
  run_qemu restored "console=ttyAMA0 panic=-1 psl.fallback-timeout=3" 'androidboot.slot_suffix = "_a"' fake-android.cpio.lz4
  S="$SERIAL"
  must "$S" '早期检查：根文件系统候选（[^）]*）一个都不存在' '回到 Android' 'FAKE-ANDROID-INIT pid=1 self=/init argv=\[\]$' \
    'FAKE-ANDROID-INIT leftover=\[\]$' 'FAKE-ANDROID-INIT newroot_mounted=0 dm=0 loops_bound=0'
  mustnot "$S" 'Kernel panic' 'switch_root →' '根文件系统：' 'PSL-E2E' 'blockdev_ro：'
else
  # 没有伪 /init.android：纯 PSL ramdisk 找不到根时进调试 shell（stageA 的 T7），在 shell 里关机
  printf 'echo SHELL-$((40+2)) fallback\npoweroff -f\n' > "$WORK/input.restored"
  run_qemu restored "console=ttyAMA0 panic=-1" 'androidboot.slot_suffix = "_a"' - "$WORK/input.restored"
  S="$SERIAL"
  must "$S" '早期检查：根文件系统候选（[^）]*）一个都不存在|调试 shell：所有根文件系统候选都不可用'
  mustnot "$S" 'Kernel panic' 'switch_root →' '根文件系统：' 'PSL-E2E'
fi

say ""
say "磁盘占用（清理前）：工作目录 $(usage_mb "$WORK") MB"
[ "$FAIL" = 0 ] && finish 0
finish 1
