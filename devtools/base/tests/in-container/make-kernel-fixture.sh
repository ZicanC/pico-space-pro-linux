#!/bin/bash
# 容器里（SDK 镜像，没有网络）：生成假的内核产物，布局同 work/kernel 的 build-kernel.sh（out/<变体>/：Image、config、
# System.map、Module.symvers、kernelrelease、build-info.txt、modules/lib/modules/<release>/、SHA256SUMS）。
# 不是真的内核：Image 只有 arm64 的镜像头，模块是两个小的可重定位目标文件。
# 挂载：/t/src = base/tests/fixtures/linux（只读），/t/out = 输出目录。用法：make-kernel-fixture.sh <kernelrelease>
set -euo pipefail
REL=$1
O=/t/out
M=$O/modules/lib/modules/$REL
rm -rf "${O:?}"/*
mkdir -p "$M/kernel/drivers/misc" "$M/kernel/lib"
# arm64 Image 头：64 字节，偏移 56 处是魔数 "ARM\x64"；后面补到 8 KiB
python3 - "$O/Image" <<'PY'
import struct, sys
hdr = struct.pack("<IIQQQQQQ4sI", 0x14000010, 0, 0, 8192, 0xa, 0, 0, 0, b"ARM\x64", 0)
assert len(hdr) == 64
open(sys.argv[1], "wb").write(hdr + bytes(range(256)) * 31 + b"\0" * (8192 - 64 - 256 * 31))
PY
printf '# PSL fixture kernel config\nCONFIG_ARM64=y\nCONFIG_MODULES=y\nCONFIG_PSL_FIXTURE=m\n' > "$O/config"
# 导出符号在 System.map 里有一条 __ksymtab_<名字>：depmod -F 靠它知道哪些符号由内核提供
printf 'ffffffc080000000 T _text\nffffffc080001000 T psl_fixture_vmlinux_sym\nffffffc080001800 r __ksymtab_psl_fixture_vmlinux_sym\nffffffc080002000 T _end\n' > "$O/System.map"
printf '0x00000000\tpsl_fixture_vmlinux_sym\tvmlinux\tEXPORT_SYMBOL\t\n0x00000000\tpsl_fixture_b_func\tlib/psl_fixture_b\tEXPORT_SYMBOL\t\n' > "$O/Module.symvers"
printf '%s\n' "$REL" > "$O/kernelrelease"
printf 'kernelrelease=%s\nmodules=2\nfixture=1\n' "$REL" > "$O/build-info.txt"
gcc -c -O1 -fno-pic -ffreestanding -fno-asynchronous-unwind-tables -ffile-prefix-map=/t/src=. \
  -o "$M/kernel/drivers/misc/psl_fixture_a.ko" /t/src/psl_fixture_a.c
gcc -c -O1 -fno-pic -ffreestanding -fno-asynchronous-unwind-tables -ffile-prefix-map=/t/src=. \
  -o "$M/kernel/lib/psl_fixture_b.ko" /t/src/psl_fixture_b.c
printf 'kernel/drivers/misc/psl_fixture_a.ko\nkernel/lib/psl_fixture_b.ko\n' > "$M/modules.order"
printf 'kernel/fs/psl_fixture_builtin.ko\n' > "$M/modules.builtin"
printf 'psl_fixture_builtin.license=GPL\0' > "$M/modules.builtin.modinfo"
# modules_install 留下的、指向构建机目录的链接：包里不能有
ln -s /kb/src "$M/source"
ln -s /kb/out "$M/build"
# 同 kernel/in-container/build.sh 的最后一步
(cd "$O" && { sha256sum Image config System.map Module.symvers; find modules -name '*.ko' | LC_ALL=C sort | xargs sha256sum; } > SHA256SUMS)
chmod -R a+rX "$O"
echo "假内核产物：${REL}，$(find "$O" -type f | wc -l) 个文件"
