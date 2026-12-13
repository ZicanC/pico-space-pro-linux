#!/usr/bin/env bash
# 在工具容器里运行：按固定标签稀疏克隆生成 android-headers 所需的 AOSP 子目录，
# 核对提交号（aosp.lock），再打成确定性的 tar（排序、固定 mtime/属主）。
#   fetch-aosp.sh <cache 目录> <输出 tar>
# 第一次运行（没有 aosp.lock）会写出 aosp.lock；之后提交号不一致就失败。
set -euo pipefail
CACHE=$1; OUT=$2
HERE="$(cd "$(dirname "$0")" && pwd)"
: "${AOSP_TAG:?}"; : "${SOURCE_DATE_EPOCH:?}"
BASE=https://android.googlesource.com/platform
LOCK=$HERE/aosp.lock
# 项目 → 需要的子目录（libhybris utils/extract-headers.sh 读的路径）
PROJECTS="
hardware/libhardware:include include_all include_vendor
hardware/libhardware_legacy:include
system/core:include libcutils/include libsystem/include libsync/include libutils/include libvendorsupport/include
system/logging:liblog/include
system/media:audio/include radio/include
bionic:libc/private libc/platform libc/kernel/uapi/linux libc/include/android
frameworks/native:libs/nativewindow/include libs/arect/include libs/nativebase/include
"
mkdir -p "$CACHE/aosp-$AOSP_TAG"
cd "$CACHE/aosp-$AOSP_TAG"
newlock=""
while IFS=: read -r proj paths; do
  [ -n "$proj" ] || continue
  if [ ! -d "$proj/.git" ]; then
    rm -rf "$proj"; mkdir -p "$(dirname "$proj")"
    for try in 1 2 3; do
      git clone -q --depth 1 --filter=blob:none --sparse -b "$AOSP_TAG" "$BASE/$proj" "$proj" && break
      rm -rf "$proj"; sleep 5
    done
    [ -d "$proj/.git" ] || { echo "克隆失败: $proj" >&2; exit 1; }
  fi
  # shellcheck disable=SC2086
  git -C "$proj" sparse-checkout set --no-cone $(for p in $paths; do printf '/%s/ ' "$p"; done) >/dev/null
  sha=$(git -C "$proj" rev-parse HEAD)
  newlock+="$proj $sha"$'\n'
done <<<"$PROJECTS"
if [ -f "$LOCK" ]; then
  diff <(grep -v '^#' "$LOCK") <(printf '%s' "$newlock") >&2 || { echo "提交号与 aosp.lock 不一致" >&2; exit 1; }
else
  { echo "# ${AOSP_TAG}：项目 提交号"; printf '%s' "$newlock"; } > "$LOCK"
fi
tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 --numeric-owner \
    --exclude=.git -cf "$OUT.tmp" -C "$CACHE" "aosp-$AOSP_TAG"
mv "$OUT.tmp" "$OUT"
sha256sum "$OUT"
