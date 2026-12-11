#!/usr/bin/env bash
# Install the tools used by the analysis scripts (macOS + Homebrew).
source "$(dirname "$0")/common.sh"

brew install xz lz4 dtc erofs-utils e2fsprogs
CGO_CFLAGS="-I$(brew --prefix)/include" CGO_LDFLAGS="-L$(brew --prefix)/lib" \
  go install github.com/ssut/payload-dumper-go@latest

mkdir -p "$PSL_TOOLS"
[ -d "$PSL_TOOLS/mkbootimg" ] || git clone --depth 1 https://android.googlesource.com/platform/system/tools/mkbootimg "$PSL_TOOLS/mkbootimg"
[ -d "$PSL_TOOLS/avb" ]       || git clone --depth 1 https://android.googlesource.com/platform/external/avb "$PSL_TOOLS/avb"
echo "tools ready in $PSL_TOOLS"
