#!/usr/bin/env bash
# 下载并校验 Arch Linux ARM aarch64 官方 tarball（GPG 签名 + md5 + 锁定的 sha256），
# 然后 docker import 成宿主镜像 psl-alarm-host:<sha12>（PSL_BUILD_BACKEND=builder 时在宿主上用 gpgv 核对，不 import）。
# 用法: rootfs/fetch-bootstrap.sh [--relock]
#   --relock  接受新的 tarball（官方只提供 "latest"），更新 bootstrap.lock
source "$(dirname "$0")/../env.sh"
source "$STAGEA_DIR/rootfs/bootstrap.conf"
RELOCK=0; [ "${1:-}" = "--relock" ] && RELOCK=1

D="$CACHE_DIR/bootstrap"; mkdir -p "$D"
T=ArchLinuxARM-aarch64-latest.tar.gz
LOCK="$STAGEA_DIR/rootfs/bootstrap.lock"

if [ ! -f "$D/$T" ] || [ $RELOCK = 1 ]; then
  log "下载 $ALARM_TARBALL_URL"
  curl -fL --retry 5 -o "$D/$T.part" "$ALARM_TARBALL_URL"; mv "$D/$T.part" "$D/$T"
  curl -fL -o "$D/$T.sig" "$ALARM_TARBALL_URL.sig"
  curl -fL -o "$D/$T.md5" "$ALARM_TARBALL_URL.md5"
fi

if [ "$PSL_BUILD_BACKEND" = builder ]; then
  # 不用 Docker：在宿主上用 gpgv 核对（Homebrew gnupg）。公钥用 Builder VM 固定的那份 Arch Linux ARM 构建密钥
  # （devtools/builder/archlinuxarm-build-key.asc，同一把钥匙），只信指纹等于 bootstrap.conf 里 ALARM_SIGNING_KEY_FPR 的签名
  log "在宿主上用 gpgv 校验 GPG 签名和 md5"
  KEY=$PSL_WORK/devtools/builder/archlinuxarm-build-key.asc
  [ -f "$KEY" ] || die "没有 $KEY"
  command -v gpgv >/dev/null || die "没有 gpgv（brew install gnupg）"
  G=$(mktemp -d)
  GNUPGHOME=$G gpg --batch --yes -q --dearmor -o "$G/key.gpg" "$KEY"
  GNUPGHOME=$G gpgv --keyring "$G/key.gpg" --status-fd 1 "$D/$T.sig" "$D/$T" 2>/dev/null > "$G/st" || true
  grep -E 'GOODSIG|VALIDSIG' "$G/st" >&2 || true
  awk '$2=="VALIDSIG" {print $NF}' "$G/st" | grep -qx "$ALARM_SIGNING_KEY_FPR" || { rm -rf "$G"; die "GPG 签名不是由锁定的 ALARM 密钥签的"; }
  rm -rf "$G"
  M=$(if command -v md5sum >/dev/null; then md5sum "$D/$T" | cut -d' ' -f1; else md5 -q "$D/$T"; fi)
  [ "$M" = "$(cut -d' ' -f1 "$D/$T.md5")" ] || die "md5 不符"
  log "$T: OK（md5）"
else
  log "在 $DEBIAN_IMAGE 容器里校验 GPG 签名和 md5"
  "${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$D:/b:ro" "$DEBIAN_IMAGE" bash -euc "
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq >/dev/null && apt-get install -y -qq gnupg dirmngr ca-certificates >/dev/null
    export GNUPGHOME=\$(mktemp -d)
    gpg -q --keyserver '$ALARM_KEYSERVER' --recv-keys '$ALARM_SIGNING_KEY_FPR'
    gpg --status-fd 1 --verify /b/$T.sig /b/$T 2>/dev/null | tee /tmp/st | grep -E 'GOODSIG|VALIDSIG'
    grep -q 'VALIDSIG $ALARM_SIGNING_KEY_FPR' /tmp/st || { echo 'GPG 签名不是由锁定的 ALARM 密钥签的'; exit 1; }
    cd /b && md5sum -c $T.md5
  "
fi
SHA=$(sha256_of "$D/$T")
log "tarball sha256 = $SHA"
if [ -f "$LOCK" ] && [ $RELOCK = 0 ]; then
  grep -q "^ALARM_TARBALL_SHA256=$SHA\$" "$LOCK" || die "tarball 与 bootstrap.lock 不一致（官方 latest 已更新？用 --relock 接受新版本）"
else
  { echo "# 由 fetch-bootstrap.sh 生成；锁定已校验过的引导 tarball"
    echo "ALARM_TARBALL_SHA256=$SHA"
    echo "ALARM_TARBALL_MD5=$(cut -d' ' -f1 "$D/$T.md5")"
    echo "ALARM_TARBALL_SIZE=$(wc -c < "$D/$T" | tr -d ' ')"
    echo "ALARM_TARBALL_VERIFIED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; } > "$LOCK"
  log "写入 $LOCK"
fi

IMG="psl-alarm-host:${SHA:0:12}"
# Builder VM 不需要 docker 镜像：builder/job.sh 在虚拟机里把同一个 tarball 解成目录用（按 sha256 命名）
[ "$PSL_BUILD_BACKEND" = builder ] && { echo "$IMG"; exit 0; }
if ! "${DOCKER[@]}" image inspect "$IMG" >/dev/null 2>&1; then
  log "docker import -> $IMG"
  "${DOCKER[@]}" import --platform "$DOCKER_PLATFORM" "$D/$T" "$IMG" >/dev/null
fi
echo "$IMG"
