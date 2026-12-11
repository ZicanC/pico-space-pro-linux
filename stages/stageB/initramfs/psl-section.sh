#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# psl-section.sh - read the delimited report sections out of a serial log
# produced by the stage-B test initramfs (see ./init).
#
#   psl-section.sh LOG            list the section names found in LOG
#   psl-section.sh LOG NAME       print the body of section NAME
#                                 (e.g. SUMMARY, MODULES, DMESG, "STATE PCI-DEVICES",
#                                  "MODULE-DMESG 003-foo.ko", PAYLOAD)
set -euo pipefail
[ $# -ge 1 ] || { sed -n '3,11p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
log=$1
if [ $# -eq 1 ]; then
  sed -n 's/^-----BEGIN PSL \(.*\)-----$/\1/p' "$log"
else
  awk -v b="-----BEGIN PSL $2-----" -v e="-----END PSL $2-----" '
    $0 == e { on = 0 }
    on { print }
    $0 == b { on = 1 }' "$log"
fi
