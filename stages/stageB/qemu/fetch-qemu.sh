#!/usr/bin/env bash
# Download the pinned QEMU release tarball + detached signature into cache/qemu/,
# check the pinned SHA-256 and verify the OpenPGP signature against the pinned
# release-key fingerprint. Idempotent: nothing is downloaded or re-verified twice.
#
#   QEMU_FORCE_VERIFY=1   redo the GPG verification even if the stamp exists
#   QEMU_SKIP_GPG=1       only check the pinned SHA-256 (e.g. key server unreachable)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
# shellcheck source=VERSION
source "$HERE/VERSION"

DL_DIR="$CACHE_DIR/qemu"
TARBALL="$DL_DIR/qemu-$QEMU_VERSION.tar.xz"
SIG="$TARBALL.sig"
KEY="$DL_DIR/qemu-release-key-$QEMU_SIGNING_FPR.asc"
STAMP="$DL_DIR/qemu-$QEMU_VERSION.verified"
# The key is fetched by its full fingerprint; the fingerprint itself is pinned in VERSION
# and is the one linked from https://www.qemu.org/download/ ("this GPG public key").
KEY_URL="https://keys.openpgp.org/vks/v1/by-fingerprint/$QEMU_SIGNING_FPR"

mkdir -p "$DL_DIR"

fetch() { # url dest
  [ -s "$2" ] && return 0
  log "下载 $1"
  curl -fL --retry 3 --connect-timeout 30 --max-time 1800 -o "$2.part" "$1"
  mv "$2.part" "$2"
}

fetch "$QEMU_URL" "$TARBALL"
fetch "$QEMU_URL.sig" "$SIG"

# 1. pinned SHA-256 (always checked; this is what protects every later build)
if command -v sha256sum >/dev/null 2>&1; then
  actual="$(sha256sum "$TARBALL" | awk '{print $1}')"
else
  actual="$(shasum -a 256 "$TARBALL" | awk '{print $1}')"
fi
[ "$actual" = "$QEMU_SHA256" ] || die "SHA-256 不符: $TARBALL 实际 $actual, VERSION 里是 $QEMU_SHA256"
log "SHA-256 OK: $QEMU_SHA256"

# 2. OpenPGP signature (once per tarball; result recorded in the stamp file)
if [ "${QEMU_SKIP_GPG:-0}" = 1 ]; then
  log "QEMU_SKIP_GPG=1: 跳过 GPG 验签（仅 SHA-256）"
  exit 0
fi
if [ "${QEMU_FORCE_VERIFY:-0}" != 1 ] && [ -f "$STAMP" ] && grep -q "^sha256=$QEMU_SHA256\$" "$STAMP" \
   && grep -q "^fpr=$QEMU_SIGNING_FPR\$" "$STAMP"; then
  log "GPG 验签已做过（${STAMP}）"
  exit 0
fi

# gpg 在工具容器里运行（drun 在 $(...) 里）：没选 Docker 时先拦下
stageb_docker_gate "QEMU_SKIP_GPG=1 bash qemu/fetch-qemu.sh（只核对 VERSION 里固定的 SHA-256）"
fetch "$KEY_URL" "$KEY"

# gpg runs in the tool image (the host may not have gnupg); throw-away keyring.
# Output: line 1 = fingerprint of the imported primary key, then gpg --status-fd lines.
read -r -d '' VERIFY_SCRIPT <<'EOS' || true
set -euo pipefail
export GNUPGHOME="$(mktemp -d)"; chmod 700 "$GNUPGHOME"
cd /stageb/cache/qemu
gpg --batch --quiet --import "qemu-release-key-$FPR.asc"
keys="$(gpg --batch --with-colons --fingerprint)"
printf '%s\n' "$keys" | awk -F: '$1 == "fpr" { print $10 }' | sed -n 1p
gpg --batch --status-fd 1 --verify "qemu-$V.tar.xz.sig" "qemu-$V.tar.xz" 2>/dev/null
EOS
out="$(drun -e FPR="$QEMU_SIGNING_FPR" -e V="$QEMU_VERSION" -- bash -c "$VERIFY_SCRIPT")" \
  || die "gpg 验签失败: $out"

key_fpr="$(sed -n 1p <<<"$out")"
[ "$key_fpr" = "$QEMU_SIGNING_FPR" ] || die "下载到的公钥指纹 $key_fpr 与 VERSION 里固定的 $QEMU_SIGNING_FPR 不符"
# VALIDSIG <sig-fpr> <date> <ts> ... <primary-key-fpr>
grep -q "^\[GNUPG:\] VALIDSIG .* $QEMU_SIGNING_FPR\$" <<<"$out" \
  || die "签名不是由固定指纹 $QEMU_SIGNING_FPR 的密钥签出: $out"
grep -q '^\[GNUPG:\] GOODSIG ' <<<"$out" || die "没有 GOODSIG: $out"

{
  echo "version=$QEMU_VERSION"
  echo "sha256=$QEMU_SHA256"
  echo "fpr=$QEMU_SIGNING_FPR"
  echo "verified_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  grep '^\[GNUPG:\] VALIDSIG ' <<<"$out" | sed 's/^/gpg: /'
} > "$STAMP"
log "GPG 验签 OK: VALIDSIG, 主密钥指纹 $QEMU_SIGNING_FPR"
