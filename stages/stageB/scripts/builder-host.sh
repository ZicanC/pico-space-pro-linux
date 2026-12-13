# shellcheck shell=bash
# SPDX-License-Identifier: MIT
#
# builder-host.sh - host side of the Builder VM backend (M5.8) for b10k-build.sh and
# b11-hmd-build.sh; sourced by them after env.sh. PSL_BUILD_BACKEND=builder (the default) runs the
# steps that need a Linux toolchain in the Builder VM (builder-job.sh); =docker keeps the docker path.
#
#   builder_job b10k|b11 <step>...   run the steps in the VM; the results come back to
#                                    out/builder/<variant>/ and are then installed (below) unless INSTALL=0
#   builder_install b10k|b11         copy out/builder/<variant>/ to where the docker path writes:
#                                    out/<b10k|b11>/kernel/<variant>/, out/<b10k|b11>/drivers/mainline-<variant>/
#                                    and drivers/mainline/<variant>/, out/export/<variant>/, logs/
#
# PSL_BUILDER_DIR picks the VM instance (default WORK/builder); psl builder job --start boots it
# when it is not running and shuts it down afterwards.

builder_variant() { case "$1" in b10k) echo emu ;; b11) echo emu-hmd ;; *) die "unknown build $1" ;; esac; }

builder_job() {
  local which=$1 variant stage rel rc; shift
  variant=$(builder_variant "$which")
  stage=$S/out/builder/$variant
  case "$stage" in "$PSL_WORK"/*) rel=${stage#"$PSL_WORK"/} ;; *) die "$stage is not below PSL_WORK=$PSL_WORK" ;; esac
  rm -rf "$stage"
  log "Builder VM: $which $* (PSL_BUILDER_DIR=${PSL_BUILDER_DIR:-WORK/builder}) -> $stage"
  (cd "$PSL_WORK/devtools" && PSL_WORK="$PSL_WORK" python3 bin/psl builder job --start --name "stageb-$which" \
     --collect "$rel" stageb-qemu/scripts/builder-job.sh "$which" "$@")
  rc=$?
  [ "$rc" -eq 0 ] || die "Builder VM job failed (exit $rc); logs of the steps that ran are in the VM tree /var/cache/psl/build/stageb/tree/logs"
  if [ "${INSTALL:-1}" = 1 ]; then builder_install "$which"; else log "INSTALL=0: results left in $stage (install with: $(basename "$0") install)"; fi
}

builder_install() {
  local which=$1 variant stage d
  variant=$(builder_variant "$which")
  stage=$S/out/builder/$variant
  [ -d "$stage" ] || die "nothing to install: no $stage"
  for d in "$which/kernel/$variant" "$which/drivers/mainline-$variant" "$which/drivers/mainline/$variant" "export/$variant"; do
    [ -d "$stage/$d" ] || continue
    mkdir -p "$S/out/$d"
    rsync -a --delete "$stage/$d/" "$S/out/$d/"
  done
  [ ! -d "$stage/logs" ] || cp -p "$stage"/logs/* "$LOG_DIR/" 2>/dev/null || true
  cp -p "$stage/toolchain.txt" "$S/out/$which/kernel/$variant/builder-toolchain.txt" 2>/dev/null || true
  log "installed $stage -> out/$which/{kernel,drivers}, out/export/$variant"
}
