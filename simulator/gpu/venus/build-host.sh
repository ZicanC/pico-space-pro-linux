#!/bin/bash
# M5.10 Venus 宿主后端（macOS / Apple silicon）：virglrenderer（开 Venus）+ 带它的 QEMU 11.1.4 + mtltrace。
# 单独的构建根 WORK/gpu/venus/，不碰 stages/stageB 和现有的 macOS 版 Vivian QEMU。
#
#   simulator/gpu/venus/build-host.sh                 输入和产物都没变时什么也不做（不重写 BUILD-INFO.txt，不重编 mtltrace）
#   simulator/gpu/venus/build-host.sh --check         不构建：退出 0 = 已是最新，1 = 要构建（列出原因）
#   simulator/gpu/venus/build-host.sh --force         输入没变也走一遍构建（各部分仍是增量的）
#   simulator/gpu/venus/build-host.sh --clean         删掉 build/ prefix/ 后重建（源码和下载保留）
#   simulator/gpu/venus/build-host.sh --update-lock   按本机重写 host.lock 的宿主部分（Homebrew 升级、换提交之后，确认过再用；
#                                                     tool 和 brew 行记的是这台机器，结果不要随手提交）
#
# 固定的输入都在 host.lock（不符就拒绝构建，说明是哪一项）：
#   Homebrew 的 keg（版本 + 文件摘要）：meson ninja pkgconf glib pixman libslirp dtc libepoxy molten-vk vulkan-loader
#     vulkan-headers vulkan-tools python-setuptools python@3.14，以及产物链接到的（gettext、pcre2）和 meson 的解释器
#     （python@3.15）。宿主 Vulkan 用 Homebrew 的 MoltenVK + vulkan-loader（virglrenderer 运行时 dlopen libvulkan.dylib）。
#   Xcode 命令行工具：clang 版本、macOS SDK 版本
#   virglrenderer 上游主线的提交（1.3.0 发布版没有 macOS 的 Venus 支持，见 docs/simulator/gpu-venus.md），联网浅取
#   virglrenderer 代码生成用的 venv：python3.14 + host.lock 的 wheel（mako、markupsafe、pyyaml、packaging），按 sha256 下载
#     到 WORK/gpu/venus/src/dl/wheels/，pip 不联网、不解析依赖
# 别的输入：QEMU 压缩包（stages/stageB/qemu/VERSION 的版本和 sha256，构建副本 stageb-qemu/cache/qemu/），
#   patches/qemu-0001…（见各补丁头），patches/virglrenderer-*.patch（M5.10 第二轮：macOS 上跨进程共享的图像改成线性），
#   mtltrace/mtltrace.m 和这个脚本本身。
# 源码树按内容核对：virglrenderer 必须恰好是锁里的提交 + 补丁（git 看到的改动、多出来的文件），QEMU 必须是解包、打补丁时
#   记下的那棵树（src/.psl-src-qemu-<版本>）；不是就重新打补丁 / 重新解包，所以编进去的一定是记录里说的那份源码。
# 构建成功后写 HOST-BUILD-INPUTS.txt：输入（host.lock 的宿主条目、上面各文件的 sha256、两棵源码树和 venv 的内容摘要、
# python 的路径和版本）+ 产物的 sha256。构建开始前删掉，全部成功才写，所以中断的构建下次一定重来；--check 和不带参数的
# 运行先比它，一项不差才算已是最新（venus-inputs.py）。
# --check 的退出码：0 已是最新，1 要构建，4 本机和 host.lock 不符（psl build system 没设 PSL_VENUS=1 时把 4 记为跳过）。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
if [ -n "${PSL_WORK:-}" ]; then WORK=$PSL_WORK
elif [ -d "$REPO/stageb-qemu/out" ]; then WORK=$REPO                    # 从构建副本运行（psl build system）
else WORK=$(cd "$REPO/../pico-space-linux-build.nosync/work" && pwd); fi
export PSL_WORK=$WORK
G=$WORK/gpu/venus
LOCK=$HERE/host.lock
VI=(python3 "$HERE/venus-inputs.py")
# QEMU configure 要 tomllib 和 setuptools：Homebrew 的 python3（3.14，带 python-setuptools）。3.15 下 mkvenv 找不到 wheel。
QEMU_PY=${PSL_QEMU_PYTHON:-/opt/homebrew/bin/python3.14}
export PSL_QEMU_PYTHON=$QEMU_PY
JOBS=${JOBS:-4}
log() { echo "[$(date +%H:%M:%S)] $*"; }
die() { log "错误: $*"; exit 1; }
lockval() { awk -v k="$1" -v n="$2" '$1==k && $2==n {print $3; f=1} END {exit !f}' "$LOCK"; }

FORCE=
case "${1:-}" in
  "") ;;
  --check) exec "${VI[@]}" host-check ;;
  --update-lock) exec "${VI[@]}" update-lock host ;;
  --force) FORCE=1 ;;
  --clean) FORCE=1; log "删除 $G/build $G/prefix"; rm -rf "$G/build" "$G/prefix" ;;
  *) die "不认识的参数 $1（--check / --force / --clean / --update-lock）" ;;
esac
if [ -z "$FORCE" ] && out=$("${VI[@]}" host-check 2>&1); then
  log "已是最新，不构建（$(tail -n 1 <<< "$out")）"
  exit 0
fi
for t in meson ninja pkg-config git codesign clang curl; do command -v $t >/dev/null || die "没有 $t"; done
[ -e /opt/homebrew/lib/libvulkan.dylib ] || die "没有 Homebrew vulkan-loader"
[ -e /opt/homebrew/etc/vulkan/icd.d/MoltenVK_icd.json ] || die "没有 Homebrew molten-vk"
if ! why=$("${VI[@]}" lock-verify host); then
  printf '%s\n' "$why"
  die "本机和 host.lock 不符（上面每行一项）。装回锁里的版本，或确认新版本可用后 build-host.sh --update-lock"
fi
mkdir -p "$G/src" "$G/build" "$G/prefix"
rm -f "$G/HOST-BUILD-INPUTS.txt"            # 从这里起失败就没有记录：下次 --check 报要构建
# 按 host.lock 下载 wheel 并建 venv、取 virglrenderer 的提交（sha256 / 提交不符就停）
"${VI[@]}" fetch host
BREW_SUM=$(grep -E '^(brew|tool) ' "$LOCK" | shasum -a 256 | cut -d' ' -f1)

# ---- virglrenderer 源码：恰好是锁里的提交 + patches/virglrenderer-*.patch，不是就重来 ----
VIRGL_COMMIT=$(lockval git virglrenderer) || die "host.lock 里没有 git virglrenderer"
V=$G/src/virglrenderer-main
VPATCHES=$(cd "$HERE/patches" && cat virglrenderer-*.patch 2>/dev/null | shasum -a 256 | cut -d' ' -f1)
if ! why=$("${VI[@]}" src-ok virgl); then
  log "virglrenderer 打补丁（$why）"
  git -C "$V" reset -q --hard "$VIRGL_COMMIT" && git -C "$V" clean -qfd    # .gitignore 的（meson 取的子项目）留着
  for p in "$HERE"/patches/virglrenderer-*.patch; do [ -f "$p" ] && git -C "$V" apply "$p"; done
  why=$("${VI[@]}" src-ok virgl) || die "打完补丁还是不对：$why"
fi
# 重新配置的条件：提交、补丁、venv（python 和 wheel，.psl-venv 里 tree 以外的行）、host.lock 的 Homebrew 条目任一变了
VENV_SUM=$(grep -v '^tree ' "$G/venv/.psl-venv" | shasum -a 256 | cut -d' ' -f1)
VSTAMP="$VIRGL_COMMIT+$VPATCHES+venv:$VENV_SUM+brew:$BREW_SUM"
if [ ! -e "$G/build/virglrenderer/build.ninja" ] || [ "$(cat "$G/build/.virgl-commit" 2>/dev/null)" != "$VSTAMP" ]; then
  log "配置 virglrenderer（venus=true）"
  rm -rf "$G/build/virglrenderer" "$G/build/.virgl-commit"
  PATH=$G/venv/bin:$PATH meson setup "$G/build/virglrenderer" "$V" --prefix="$G/prefix" \
    -Dvenus=true -Dbuildtype=release -Dtests=false
fi

# ---- QEMU 源码：解包、打补丁时记下内容摘要（src/.psl-src-qemu-<版本>），之后对不上就重新解包 ----
VF=$REPO/stages/stageB/qemu/VERSION
[ -f "$VF" ] || VF=$WORK/stageb-qemu/qemu/VERSION
# shellcheck disable=SC1090
. "$VF"
TB=$WORK/stageb-qemu/cache/qemu/qemu-$QEMU_VERSION.tar.xz
[ -f "$TB" ] || die "没有 ${TB}（先跑 stages/stageB/qemu/fetch-qemu.sh）"
Q=$G/src/qemu-$QEMU_VERSION
PATCHES=$(cd "$HERE/patches" && cat qemu-*.patch | shasum -a 256 | cut -d' ' -f1)
if ! why=$("${VI[@]}" src-ok qemu "$PATCHES"); then
  echo "$QEMU_SHA256  $TB" | shasum -a 256 -c - >/dev/null || die "QEMU 压缩包 sha256 不符"
  log "解包 QEMU $QEMU_VERSION 并打补丁（$why）"
  rm -rf "$Q" "$G/build/qemu"
  tar -C "$G/src" -xJf "$TB"
  for p in "$HERE"/patches/qemu-*.patch; do patch -s -p1 -d "$Q" < "$p"; done
  echo "$PATCHES" > "$Q/.psl-patches"
  "${VI[@]}" src-mark qemu "$PATCHES"
fi
# 重新配置的条件：python（路径和版本）、host.lock 的 Homebrew / 工具条目、configure 参数任一变了（Cellar 路径、检测到的版本
# 都在配置结果里，只跑 ninja 不会更新）
QARGS=(--python="$QEMU_PY" --target-list=aarch64-softmmu --without-default-features --disable-download
  --enable-tcg --enable-hvf --enable-cocoa --enable-pixman --enable-slirp --enable-virtfs --enable-virglrenderer --disable-opengl
  --enable-fdt=system --disable-docs --disable-tools --disable-guest-agent --disable-plugins --disable-rust
  --disable-debug-info --audio-drv-list= --extra-cflags=-I/opt/homebrew/include --extra-ldflags=-L/opt/homebrew/lib)
QCONF="$("$QEMU_PY" --version 2>&1)+brew:$BREW_SUM+args:$(printf '%s\n' "${QARGS[@]}" | shasum -a 256 | cut -d' ' -f1)"
if [ ! -e "$G/build/qemu/build.ninja" ] || [ "$(cat "$G/build/.qemu-config" 2>/dev/null)" != "$QCONF" ]; then
  log "配置 QEMU"
  rm -rf "$G/build/qemu" "$G/build/.qemu-config"
  mkdir -p "$G/build/qemu"
  (cd "$G/build/qemu" && PKG_CONFIG_PATH=$G/prefix/lib/pkgconfig:/opt/homebrew/lib/pkgconfig "$Q/configure" "${QARGS[@]}")
  echo "$QCONF" > "$G/build/.qemu-config"
fi

# 编进去的输入（源码树已就位、已配置）：构建后再比一次，变了就不写记录
"${VI[@]}" host-inputs > "$G/.host-inputs.pending"

log "构建 virglrenderer"
PATH=$G/venv/bin:$PATH ninja -C "$G/build/virglrenderer" -j"$JOBS" install
echo "$VSTAMP" > "$G/build/.virgl-commit"

log "构建 QEMU"
ninja -C "$G/build/qemu" -j"$JOBS" qemu-system-aarch64     # 构建时已带 HVF 授权签名（ad hoc）
BIN=$G/build/qemu/qemu-system-aarch64
grep -q com.apple.security.hypervisor <<< "$(codesign -d --entitlements - "$BIN" 2>&1)" || die "QEMU 没有 HVF 授权"
grep -q virtio-gpu-gl-pci <<< "$("$BIN" -device help 2>&1)" || die "QEMU 里没有 virtio-gpu-gl-pci"

# ---- mtltrace（第 3 步：Metal 命令缓冲记录器，替代没有 Xcode 时用不了的 Metal System Trace）----
mkdir -p "$G/mtltrace"
clang -dynamiclib -fobjc-arc -O2 -Wall -Werror -framework Foundation -framework Metal \
  -o "$G/mtltrace/libpslmtltrace.dylib" "$HERE/mtltrace/mtltrace.m"

{
  echo "date: $(date -u +%FT%TZ)"
  echo "host: $(sw_vers -productName) $(sw_vers -productVersion) $(uname -m) $(sysctl -n machdep.cpu.brand_string)"
  echo "host.lock sha256: $(shasum -a 256 "$LOCK" | cut -d' ' -f1)"
  echo "virglrenderer: $(awk '$1=="git" && $2=="virglrenderer" {print $4}' "$LOCK") @ $VIRGL_COMMIT + patches $VPATCHES"
  echo "libvirglrenderer sha256: $(shasum -a 256 "$G/prefix/lib/libvirglrenderer.1.dylib" | cut -d' ' -f1)"
  echo "virgl_render_server sha256: $(shasum -a 256 "$G/prefix/libexec/virgl_render_server" | cut -d' ' -f1)"
  echo "qemu: $QEMU_VERSION ($QEMU_SHA256) + patches $PATCHES"
  echo "qemu-system-aarch64 sha256: $(shasum -a 256 "$BIN" | cut -d' ' -f1)"
  echo "moltenvk: $(awk '$1=="brew" && $2=="molten-vk" {print $3}' "$LOCK")"
  echo "vulkan-loader: $(awk '$1=="brew" && $2=="vulkan-loader" {print $3}' "$LOCK")"
  echo "device: $("$BIN" -device virtio-gpu-gl-pci,help 2>&1 | grep -E 'venus|blob|hostmem' | tr -s ' ' | tr '\n' ';')"
} > "$G/BUILD-INFO.txt"
cat "$G/BUILD-INFO.txt"
"${VI[@]}" host-stamp "$G/.host-inputs.pending"
rm -f "$G/.host-inputs.pending"
