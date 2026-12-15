#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# compare-emu-qemu.sh - show what changed for the devtools emulator image when the model
# changed: two images, the same arguments, no frame-* / display-* property anywhere.
#
#   docker/compare-emu-qemu.sh [--old IMAGE] [--new IMAGE] [--out DIR]
#
# Defaults: --old psl-emu-vivian-qemu:pre-b11  --new psl-emu-vivian-qemu:1
#
# What it compares (each one is evidence devtools can re-run):
#   1. image labels: model build id, overlay tree and binary sha256
#   2. "-device vivian-ep,help": the property list, as a diff. New properties may appear;
#      a property that DISAPPEARED or changed its default is a break for devtools.
#   3. docker/verify-emu-qemu.sh on both images: the VERIFY PASS/FAIL lines must be equal,
#      and the transcript of that run must use the same vocabulary (the set of
#      "<class> <stream> <event>" triples). The transcript is NOT compared byte for byte:
#      that run has no icount and a wall-clock sleep, so line counts and ordering of
#      timer-driven events differ between any two runs of the SAME image.
#
# Exit status: 0 the property list only gained entries and both runs agree, 1 otherwise.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Docker-backend script: its subject is the psl-emu-vivian-qemu Docker image (psl emu --runner docker, CI),
# so running it is the explicit Docker opt-in that stages/stageB/env.sh asks for (M5.8).
export PSL_STAGEB_RUNNER=docker
# shellcheck source=../env.sh
source "$HERE/../env.sh"

OLD=psl-emu-vivian-qemu:pre-b11
NEW=psl-emu-vivian-qemu:1
OUTDIR=$LOG_DIR/b12-devq-compare
while [ $# -gt 0 ]; do
  case "$1" in
    --old) OLD=$2; shift 2 ;;
    --new) NEW=$2; shift 2 ;;
    --out) OUTDIR=$2; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done
rm -rf "$OUTDIR"; mkdir -p "$OUTDIR"
OUTDIR="$(cd "$OUTDIR" && pwd -P)"
QBIN=/opt/vivian-qemu/bin/qemu-system-aarch64
rc=0

for tag in old new; do
  if [ $tag = old ]; then img=$OLD; else img=$NEW; fi
  docker image inspect "$img" >/dev/null 2>&1 || die "no such image: $img"
  log "$tag = $img"
  docker image inspect "$img" --format \
    '{{.Id}} build={{index .Config.Labels "org.psl.model-build-id"}} overlay={{index .Config.Labels "org.psl.overlay-tree-sha256"}} binary={{index .Config.Labels "org.psl.qemu-binary-sha256"}}' \
    > "$OUTDIR/$tag-labels.txt"
  sed "s/^/[$tag] /" "$OUTDIR/$tag-labels.txt"
  docker run --rm --platform "$DOCKER_PLATFORM" "$img" \
    bash -c "$QBIN -M virt -device vivian-ep,help 2>&1" |
    sed -n 's/^  *\([a-z0-9-]*\)=.*/\1/p' | LC_ALL=C sort > "$OUTDIR/$tag-props.txt"
  log "$tag: $(wc -l < "$OUTDIR/$tag-props.txt" | tr -d ' ') properties"
done

echo
log "== property list: $OLD -> $NEW"
gone=$(comm -23 "$OUTDIR/old-props.txt" "$OUTDIR/new-props.txt")
added=$(comm -13 "$OUTDIR/old-props.txt" "$OUTDIR/new-props.txt")
if [ -n "$added" ]; then
  printf 'added:   %s\n' "$(printf '%s ' $added)"
fi
if [ -n "$gone" ]; then
  printf 'REMOVED: %s\n' "$(printf '%s ' $gone)"
  echo "FAIL a property devtools may be using disappeared"
  rc=1
else
  echo "ok   every property of the old image is still there"
fi

echo
log "== verify-emu-qemu.sh on both images (no frame-* / display-* property)"
for tag in old new; do
  if [ $tag = old ]; then img=$OLD; else img=$NEW; fi
  EMU_QEMU_IMAGE="$img" bash "$HERE/verify-emu-qemu.sh" --out "$OUTDIR/$tag-verify" \
    > "$OUTDIR/$tag-verify.log" 2>&1
  grep -a '^VERIFY ' "$OUTDIR/$tag-verify.log" | sed 's/(.*//' > "$OUTDIR/$tag-verify-lines.txt"
  t=$OUTDIR/$tag-verify/vivian.transcript
  if [ -f "$t" ]; then
    awk '{ print $2, $3, $4 }' "$t" | grep -v '^#' | LC_ALL=C sort -u > "$OUTDIR/$tag-vocab.txt"
    log "$tag: $(grep -ac . "$t") transcript lines, $(wc -l < "$OUTDIR/$tag-vocab.txt" | tr -d ' ') distinct class/stream/event triples"
  else
    log "$tag: NO TRANSCRIPT ($t)"; rc=1
  fi
  log "$tag: $(grep -ac '^VERIFY PASS' "$OUTDIR/$tag-verify.log") VERIFY PASS, $(grep -ac '^VERIFY FAIL' "$OUTDIR/$tag-verify.log") FAIL, overall $(sed -n 's/^== verify overall: //p' "$OUTDIR/$tag-verify.log")"
done

echo
if diff -u "$OUTDIR/old-verify-lines.txt" "$OUTDIR/new-verify-lines.txt" > "$OUTDIR/verify.diff"; then
  echo "ok   both images pass exactly the same feature checks"
else
  echo "FAIL the feature checks differ:"; cat "$OUTDIR/verify.diff"; rc=1
fi
if [ -f "$OUTDIR/old-vocab.txt" ] && [ -f "$OUTDIR/new-vocab.txt" ]; then
  if diff -u "$OUTDIR/old-vocab.txt" "$OUTDIR/new-vocab.txt" > "$OUTDIR/vocab.diff"; then
    echo "ok   the transcript vocabulary of that run is unchanged"
  else
    echo "NOTE the transcript vocabulary differs (new lines are expected only if a"
    echo "     frame-* / display-* property was set, which this run does not do):"
    cat "$OUTDIR/vocab.diff"
    rc=1
  fi
fi
# ---------------------------------------------------------------- 4. can the new image tap?
# The old image has no frame-* property at all, so this one runs on the new image only:
# attach the tap to virtio-gpu-pci, replay one marked frame through QMP, read the table.
echo
log "== can the new image record a frame? (QMP hook, offline replay)"
cp "$STAGEB_DIR/out/b12/qtest/in-f1.ppm" "$OUTDIR/in-f1.ppm" 2>/dev/null ||
  log "NOTE no out/b12/qtest/in-f1.ppm (qtest-vivian-display.py makes it): skipping"
if [ -f "$OUTDIR/in-f1.ppm" ]; then
  docker run --rm --platform "$DOCKER_PLATFORM" -v "$OUTDIR:/out" "$NEW" bash -c '
    set -u
    Q=/opt/vivian-qemu/bin/qemu-system-aarch64
    mkdir -p /out/tap
    $Q -M virt -cpu max -m 512 -display none -no-reboot \
      -device vivian-ep,id=vivian0,frame-tap=console,frame-mode=bypass,frame-dir=/out/tap \
      -device virtio-gpu-pci -serial none \
      -qmp unix:/out/qmp.sock,server=on,wait=off > /out/tap-qemu.stderr 2>&1 &
    for i in $(seq 1 40); do [ -S /out/qmp.sock ] && break; sleep 0.25; done
    {
      echo "{\"execute\":\"qmp_capabilities\"}"
      echo "{\"execute\":\"qom-set\",\"arguments\":{\"path\":\"/machine/peripheral/vivian0\",\"property\":\"hook\",\"value\":\"frame replay /out/in-f1.ppm\"}}"
      echo "{\"execute\":\"qom-get\",\"arguments\":{\"path\":\"/machine/peripheral/vivian0\",\"property\":\"hook\"}}"
      echo "{\"execute\":\"qom-set\",\"arguments\":{\"path\":\"/machine/peripheral/vivian0\",\"property\":\"hook\",\"value\":\"frame status\"}}"
      echo "{\"execute\":\"qom-get\",\"arguments\":{\"path\":\"/machine/peripheral/vivian0\",\"property\":\"hook\"}}"
      sleep 1
      echo "{\"execute\":\"quit\"}"
    } | socat -T 20 - unix-connect:/out/qmp.sock 2>&1 |
      grep -o "\"return\": \"[^\"]*\"" | sed "s/^/  /"
    rm -f /out/qmp.sock
  ' > "$OUTDIR/tap.log" 2>&1
  cat "$OUTDIR/tap.log"
  if grep -q 'in=1' "$OUTDIR/tap.log" && [ -s "$OUTDIR/tap/frames.csv" ] &&
     [ -n "$(ls "$OUTDIR/tap/in" 2>/dev/null)" ]; then
    echo "ok   the new image attaches the tap to virtio-gpu-pci and records the frame"
    tail -n +2 "$OUTDIR/tap/frames.csv" | cut -c1-120 | sed 's/^/  /'
  else
    echo "FAIL the new image did not record the replayed frame"; rc=1
  fi
fi

echo
log "artefacts: ${OUTDIR/#$STAGEB_DIR\//}"
exit $rc
