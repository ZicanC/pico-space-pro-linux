#!/usr/bin/env bash
# Keep qemu/overlay/hw/misc/vivian/vendor/ in step with the simulator session's
# back-end headers. "check" fails when they have drifted, so the qtest suite
# notices before the model's queue bytes quietly stop matching copro-sim's.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
S=$(cd "$HERE/.." && pwd)
V=$S/qemu/overlay/hw/misc/vivian/vendor
FILES="psl_replay.h psl_simclock.h"

# the repo has stages/stageB next to simulator/; the build copy has
# stageb-qemu/ next to simulator/ - look in both, and in PSL_WORK
SIM=${PSL_SIMULATOR_DIR:-}
if [ -z "$SIM" ]; then
  for c in "$(cd "$S/../.." && pwd)/simulator" "$(cd "$S/.." && pwd)/simulator" \
           "${PSL_WORK:-/nonexistent}/simulator"; do
    [ -d "$c/backend" ] && { SIM=$c; break; }
  done
fi

if [ -z "$SIM" ] || [ ! -d "$SIM/backend" ]; then
  # the headers belong to the simulator session; without that module checked
  # out there is nothing to compare, and that is not a failure of this one
  echo "skipped: no simulator back end to compare against (set PSL_SIMULATOR_DIR)"
  exit 0
fi

case "${1:-check}" in
check)
  rc=0
  for f in $FILES; do
    if cmp -s "$SIM/backend/$f" "$V/$f"; then
      echo "ok   $f matches $SIM/backend/$f"
    else
      echo "FAIL $f differs from $SIM/backend/$f - run scripts/replay-vendor.sh refresh" >&2
      rc=1
    fi
  done
  exit $rc
  ;;
refresh)
  for f in $FILES; do cp "$SIM/backend/$f" "$V/$f"; echo "copied $f"; done
  ;;
*) echo "usage: $0 [check|refresh]" >&2; exit 2 ;;
esac
