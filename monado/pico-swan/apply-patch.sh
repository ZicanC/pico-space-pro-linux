#!/bin/sh
# 在全新的 Monado 克隆上应用 pico_swan 修改（固定版本 v25.1.0）。
#   ./apply-patch.sh [monado 目录，默认 ./monado]
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="${1:-$HERE/monado}"
if [ ! -d "$DIR/.git" ]; then
  git clone https://gitlab.freedesktop.org/monado/monado.git "$DIR"
fi
cd "$DIR"
git checkout -q 3b450e37b624f5edea366492ee2d267d673a35aa   # v25.1.0
git apply --check "$HERE/patches/0001-pico_swan-driver.patch" && git apply "$HERE/patches/0001-pico_swan-driver.patch"
echo "patched $DIR"
