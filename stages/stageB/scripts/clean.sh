#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# clean.sh - remove regenerable stage B files (owner: finalize; README.md §9). Lists by default,
# deletes only with --yes. Never touches docker objects of other sessions (only psl-stageb-*).
#
#   scripts/clean.sh intermediates [--yes]   leftovers of runs and builds that the component scripts
#                                            recreate on demand: initramfs images (*.cpio.gz) and
#                                            virtio-blk scratch images below out/, run work dirs
#                                            (out/p3/a/work, out/p3/{b,c}/**/.work, out/userspace/work,
#                                            out/bionic/work), run-all scratch (out/run-all/{cmp,keep,
#                                            dts-check,payload-modlist,compare-ref-ref}), self-test
#                                            fixtures (out/p3/ab/selftest, out/p3/fix/mut), __pycache__
#   scripts/clean.sh outputs [--yes]         build outputs that run-all.sh rebuilds: out/kernel/{base,debug}
#                                            (10-20 min), out/drivers, out/userspace, out/bionic,
#                                            out/run-all. Kept: the frozen payload out/p3/a/payload,
#                                            the reference / comparison run dirs out/p3/{a,b,c}, the
#                                            reports out/p*-reports, P0/P1 evidence dirs, cache/,
#                                            and out/export (KEEP, see below)
#   scripts/clean.sh docker [--yes]          list the stage B docker volumes and images; with --yes drop
#                                            private QEMU clones psl-stageb-qemu-<name> (never the frozen
#                                            psl-stageb-qemu, psl-stageb-kbuild, psl-stageb-ack); the
#                                            commands to remove everything are printed, not run
#
# KEEP list - never listed and never deleted by any subcommand:
#   out/export   the export the devtools "vivian-qemu" backend references by path (B10-K,
#                docs/b10-emu-kernel.md): out/export/emu/{Image,kernelrelease,modules*.list,
#                SHA256SUMS,lib/modules/<rel>/} plus out/export/src (read-only git restore of
#                the archived kernel/ + drivers/, commit 56c4bbf).  Regenerate with
#                scripts/b10k-build.sh, which is the only thing that writes there.
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
O=$S/out
KEEP=("$O/export")        # see the KEEP list in the header: never listed, never removed
WHAT=${1:-}; YES=0; [ "${2:-}" = --yes ] && YES=1

kept() {   # path -> 0 if it is inside (or is) a KEEP entry
  local p=$1 k
  for k in "${KEEP[@]}"; do case "$p" in "$k"|"$k"/*) return 0 ;; esac; done
  return 1
}

list_or_rm() {   # paths...
  local p tot=0 k
  for p in "$@"; do
    [ -e "$p" ] || continue
    kept "$p" && { printf '%8s --  %s (KEEP)\n' '' "${p#"$S"/}"; continue; }
    k=$(du -sk "$p" | cut -f1); tot=$((tot + k))
    printf '%8s KB  %s\n' "$k" "${p#"$S"/}"
    [ "$YES" = 1 ] && rm -rf "$p"
  done
  echo "total $((tot / 1024)) MB $([ "$YES" = 1 ] && echo removed || echo '(dry run: add --yes to remove)')"
}

case "$WHAT" in
  intermediates)
    paths=()
    while IFS= read -r p; do paths+=("$p"); done < <(
      find "$O" -path "$O/export" -prune -o -type f \( -name '*.cpio.gz' -o -path "$O/stock-boot/*.img" \) -print 2>/dev/null
      find "$O/p3/b" "$O/p3/c" -type d -name .work 2>/dev/null
      for d in "$O/p3/a/work" "$O/userspace/work" "$O/bionic/work" "$O/p3/ab/selftest" "$O/p3/fix/mut" \
               "$O/run-all/cmp" "$O/run-all/keep" "$O/run-all/dts-check" "$O/run-all/payload-modlist" \
               "$O/run-all/compare-ref-ref"; do echo "$d"; done
      find "$S/qemu" "$S/difftest" "$S/drivers" "$S/scripts" -type d -name __pycache__ 2>/dev/null)
    list_or_rm "${paths[@]}" ;;
  outputs)
    list_or_rm "$O/kernel/base" "$O/kernel/debug" "$O/drivers" "$O/userspace" "$O/bionic" "$O/run-all" ;;
  docker)
    export PSL_STAGEB_RUNNER=docker          # this subcommand is about Docker objects: explicit opt-in (env.sh)
    docker system df -v 2>/dev/null | awk '/^psl-stageb/'
    for v in $(docker volume ls --format '{{.Name}}' | grep -E '^psl-stageb-qemu-.+'); do
      echo "private QEMU clone: $v"
      [ "$YES" = 1 ] && bash "$S/qemu/build-qemu.sh" drop "$v"
    done
    echo "to remove stage B completely (run by hand):"
    echo "  docker volume rm psl-stageb-qemu psl-stageb-kbuild psl-stageb-ack; docker image rm psl-stageb-base:1" ;;
  *) sed -n '3,/^set -uo/{/^set -uo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
