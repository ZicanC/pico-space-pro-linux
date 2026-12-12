#!/bin/bash
# 容器里（SDK 镜像，没有网络）：检查用假内核产物构建出来的 linux-pico-swan 包的内容。
# 挂载（只读）：/t/repo = 仓库目录，/t/in = 假的 kernel/out/psl。用法：linux-pkg-check.sh <kernelrelease>
set -uo pipefail
REL=$1
fail=0
pass() { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fail=1; }
pkg=$(ls /t/repo/linux-pico-swan-*-aarch64.pkg.tar.zst 2>/dev/null | head -1)
[ -n "$pkg" ] || { bad "仓库里没有 linux-pico-swan 的包"; exit 1; }
X=/tmp/x
mkdir -p "$X"
bsdtar -xpf "$pkg" -C "$X"
bsdtar -tvf "$pkg" | awk '$NF !~ /^\./ { print $1, $3 "/" $4, $NF }' | LC_ALL=C sort -k3 > /tmp/list
cat /tmp/list
ML=usr/lib/modules/$REL
for f in usr/lib/psl/boot/Image "$ML/config" "$ML/System.map" "$ML/pkgbase" "$ML/modules.order" "$ML/modules.builtin" \
         "$ML/modules.builtin.modinfo" "$ML/modules.dep" "$ML/modules.dep.bin" "$ML/modules.alias" "$ML/modules.symbols" \
         "$ML/kernel/drivers/misc/psl_fixture_a.ko" "$ML/kernel/lib/psl_fixture_b.ko" usr/share/doc/linux-pico-swan/build-info.txt; do
  [ -f "$X/$f" ] || bad "包里没有 $f"
done
[ $fail = 0 ] && pass "Image、config、System.map、pkgbase、模块、depmod 的索引、build-info 都在"
cmp -s "$X/usr/lib/psl/boot/Image" /t/in/Image && cmp -s "$X/$ML/config" /t/in/config && cmp -s "$X/$ML/System.map" /t/in/System.map \
  && cmp -s "$X/$ML/kernel/lib/psl_fixture_b.ko" "/t/in/modules/lib/modules/$REL/kernel/lib/psl_fixture_b.ko" \
  && pass "Image、config、System.map、模块与输入逐字节相同（没有被 strip 或改写）" || bad "包里的文件与输入不同"
if [ -e "$X/$ML/build" ] || [ -L "$X/$ML/build" ] || [ -e "$X/$ML/source" ] || [ -L "$X/$ML/source" ]; then bad "包里有 build / source 链接"; else pass "没有指向构建机目录的 build / source 链接"; fi
if grep -qx 'kernel/drivers/misc/psl_fixture_a.ko: kernel/lib/psl_fixture_b.ko' "$X/$ML/modules.dep" && grep -qx 'kernel/lib/psl_fixture_b.ko:' "$X/$ML/modules.dep"; then
  pass "modules.dep：A 依赖 B（depmod 在打包时跑过）"
else
  bad "modules.dep 不对"; cat "$X/$ML/modules.dep"
fi
badperm=$(awk '$2 != "root/root" || ($1 ~ /^-/ && $1 != "-rw-r--r--") || ($1 ~ /^d/ && $1 != "drwxr-xr-x")' /tmp/list)
if [ -z "$badperm" ]; then pass "所有文件 0644、目录 0755、root:root"; else bad "有条目的权限或属主不对"; echo "$badperm"; fi
[ "$(cat "$X/$ML/pkgbase")" = linux-pico-swan ] && pass "pkgbase = linux-pico-swan" || bad "pkgbase 不对"
info=$(bsdtar -xOqf "$pkg" .PKGINFO)
grep -qx 'depend = kmod' <<<"$info" && grep -qx 'arch = aarch64' <<<"$info" && grep -q '^pkgver = 6\.12\.58-' <<<"$info" \
  && pass ".PKGINFO：$(grep '^pkgver' <<<"$info")，depend = kmod，arch = aarch64" || bad ".PKGINFO 不对"
# 用包里的索引解析依赖：modprobe --show-depends 应该先列 B 再列 A
if out=$(modprobe -d "$X/usr" -S "$REL" --show-depends psl_fixture_a 2>&1) && [ "$(echo "$out" | wc -l)" = 2 ] && [[ $(head -n 1 <<<"$out") == *psl_fixture_b* ]]; then
  pass "modprobe --show-depends psl_fixture_a：先 B 后 A"
else
  bad "modprobe --show-depends 的结果不对：$out"
fi
if [ $fail = 0 ]; then echo "RESULT: PASS"; else echo "RESULT: FAIL"; fi
exit $fail
