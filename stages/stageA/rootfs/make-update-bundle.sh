#!/usr/bin/env bash
# 从 out/rootfs 的槽镜像（psl-rootfs-aarch64.erofs，erofs + dm-verity）生成 PSL 更新包，给 psl-update install 用。
# 用法: rootfs/make-update-bundle.sh [--key ED25519_PRIVATE.pem] [输出文件]
#   默认输出 out/rootfs/psl-update-<版本>.tar（约和槽镜像一样大，默认不随构建生成）。
#   --key：用这把 Ed25519 私钥给 manifest 签名（openssl genpkey -algorithm ed25519 生成；私钥不要放进仓库）。
# 用镜像自己的 /usr/lib/psl/mkupdate，在 arm64 容器里 chroot 运行。
source "$(dirname "$0")/../env.sh"
KEY=; [ "${1:-}" = --key ] && { KEY=$(cd "$(dirname "$2")" && pwd -P)/$(basename "$2"); shift 2; }
OUT="$OUT_DIR/rootfs"
VER=$(sed -n 's/^image_version=\([^ ]*\).*/\1/p' "$OUT/build-info.txt"); COMPAT=$(sed -n 's/^image_version=.* compat=//p' "$OUT/build-info.txt")
SEQ=$(sed -n 's/^image_seq=//p' "$OUT/build-info.txt"); API=$(sed -n 's/^min_initramfs_api=//p' "$OUT/build-info.txt")
[ -n "$VER" ] || die "out/rootfs/build-info.txt 里没有 image_version：先运行 rootfs/build-rootfs.sh"
DST=${1:-$OUT/psl-update-$VER.tar}; DSTDIR=$(cd "$(dirname "$DST")" && pwd -P)
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" -v "$OUT:/h/rootfs:ro" -v "$DSTDIR:/h/dst" \
  ${KEY:+-v "$KEY:/h/key.pem:ro"} "$HOST_IMG" bash -euc '
    cp --sparse=always /h/rootfs/psl-rootfs-aarch64.ext4 /tmp/tools.ext4
    P=/psl; mkdir -p $P; mount -o loop /tmp/tools.ext4 $P
    for d in rootfs dst; do mkdir -p $P/h/$d; mount --bind /h/$d $P/h/$d; done
    [ -f /h/key.pem ] && { cp /h/key.pem $P/tmp/key.pem; K="--key /tmp/key.pem"; } || K=
    chroot $P /usr/lib/psl/mkupdate /h/rootfs/psl-rootfs-aarch64.erofs /h/dst/.bundle.new --version "'"$VER"'" --compat "'"$COMPAT"'" --seq "'"${SEQ:-0}"'" --min-initramfs "'"${API:-0}"'" $K
    mv -f /h/dst/.bundle.new "/h/dst/'"$(basename "$DST")"'"
  '
log "更新包：$DST"
