#!/bin/bash
# SPDX-License-Identifier: MIT
#
# b12-tools-job.sh - "b12-build-ap.sh tools" inside the Builder VM (M5.9). Started by
# b12-build-ap.sh through "psl builder job"; not by hand.
#
# Builds the same two static aarch64 programs as the docker path, with the Builder VM's gcc
# (Arch Linux ARM; the docker path used the stage B image's gcc, so the bytes differ):
#   psl-vst-ap     from userspace/vst/psl-vst-ap.c (-Werror, as in the docker path)
#   psl-bddisplay  from the read-only copy of the compositor's source the host put in out/b12/
# straight into $PSL_OUT; the host collects them into out/b12/bin/.
set -euo pipefail
: "${PSL_OUT:?run by psl builder job}"
SRC=/psl/src/stageb-qemu
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}"
gcc -static -O2 -std=gnu11 -Wall -Wextra -Werror -o "$PSL_OUT/psl-vst-ap" "$SRC/userspace/vst/psl-vst-ap.c"
if [ "${1:-no}" = yes ]; then   # $1: the host copied the compositor source (b12-build-ap.sh)
  gcc -static -O2 -std=gnu11 -Wall -Wextra -o "$PSL_OUT/psl-bddisplay" "$SRC/out/b12/psl-bddisplay.readonly.c"
fi
for f in "$PSL_OUT"/*; do echo "sha256 $(sha256sum "$f" | cut -c1-16)  out/b12/bin/${f##*/}"; done
