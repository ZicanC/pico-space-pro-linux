#!/bin/bash
# AP 输出分解（gpu-venus.md 8.6）：在临时目录里编一份带计时的 Venus 版 QEMU，不碰正式的构建。
#   simulator/gpu/venus/apout/build.sh <临时目录> [并行数]
# 把 build-vivian-qemu.py 上次打好补丁的源码树（WORK/gpu/venus/build/qemu-vivian/src/qemu-*）用 APFS 克隆拷到
# <临时目录>/src，跑 instrument.py，按 VIVIAN-QEMU-INFO.txt 里记的同一条 configure 在 <临时目录>/build 编译。
# 产物 <临时目录>/build/qemu-system-aarch64（meson 自带 HVF 授权签名）；用 PSL_VENUS_QEMU 指给 measure.sh。
# instrument.py 全部成功后才写 <临时目录>/src/.psl-instrumented；没有这个标记的 src（上次插桩中途失败）挪到 src.failed-<时间>
# 后重新克隆，不会拿半插桩的树去编。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../../.." && pwd)
if [ -d "$REPO/gpu/venus" ]; then WORK=$REPO; else WORK=${PSL_WORK:-$(cd "$REPO/../pico-space-linux-build.nosync/work" && pwd)}; fi
OUT=${1:?用法: build.sh <临时目录> [并行数]}; J=${2:-6}
V=$WORK/gpu/venus
shopt -s nullglob
TREES=("$V"/build/qemu-vivian/src/qemu-*/)
shopt -u nullglob
[ ${#TREES[@]} -gt 0 ] || { echo "没有 $V/build/qemu-vivian/src/qemu-*（先跑 build-vivian-qemu.py）" >&2; exit 1; }
[ ${#TREES[@]} -eq 1 ] || { echo "$V/build/qemu-vivian/src 里有不止一棵 qemu-* 源码树，不知道用哪棵：${TREES[*]}" >&2; exit 1; }
SRC=${TREES[0]%/}
CONF=$(sed -n 's/^configure: //p' "$V/VIVIAN-QEMU-INFO.txt")
[ -n "$CONF" ] || { echo "$V/VIVIAN-QEMU-INFO.txt 里没有 configure 行" >&2; exit 1; }
mkdir -p "$OUT"
if [ -d "$OUT/src" ] && [ ! -f "$OUT/src/.psl-instrumented" ]; then
  bad=$OUT/src.failed-$(date +%Y%m%d-%H%M%S)
  echo "$OUT/src 没有插桩完成的标记，挪到 $bad 重新克隆" >&2
  mv "$OUT/src" "$bad"
  rm -rf "$OUT/build"                   # 对着那棵树配置过的构建目录也不能再用
fi
if [ ! -d "$OUT/src" ]; then
  cp -c -R "$SRC" "$OUT/src"
  python3 "$HERE/instrument.py" "$OUT/src"
  echo "$SRC" > "$OUT/src/.psl-instrumented"
fi
export PKG_CONFIG_PATH=$V/prefix/lib/pkgconfig:/opt/homebrew/lib/pkgconfig:/opt/homebrew/share/pkgconfig
mkdir -p "$OUT/build"
cd "$OUT/build"
if [ ! -f build.ninja ]; then
  # shellcheck disable=SC2086
  "$OUT/src/configure" --python="${PSL_QEMU_PYTHON:-/opt/homebrew/bin/python3.14}" $CONF > configure.log 2>&1
fi
ninja -j"$J" qemu-system-aarch64 > ninja.log 2>&1
grep -q com.apple.security.hypervisor <<< "$(codesign -d --entitlements - qemu-system-aarch64 2>&1)" || { echo "没有 HVF 授权" >&2; exit 1; }
echo "$OUT/build/qemu-system-aarch64 $(shasum -a 256 qemu-system-aarch64 | cut -c1-16)"
