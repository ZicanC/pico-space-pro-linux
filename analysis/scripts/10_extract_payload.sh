#!/usr/bin/env bash
# Usage: 10_extract_payload.sh <ota.zip> <version>
# Extract every partition image from an A/B OTA package into $PSL_WORK/<version>/images.
source "$(dirname "$0")/common.sh"
ota="$1"; ver="$2"
psl_version_dirs "$ver"
mkdir -p "$IMG_DIR"
"$HOME/go/bin/payload-dumper-go" -q -c 8 -o "$IMG_DIR" "$ota"
ls "$IMG_DIR" | wc -l
