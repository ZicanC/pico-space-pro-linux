#!/usr/bin/env bash
# Self-test of the overlay/patch mechanism of build-qemu.sh. Temporarily adds an overlay
# file and patches, checks that every step converges and rebuilds only what changed, and
# removes them again (also on failure). Needs a completed build (qemu/build-qemu.sh).
# QEMU_VOLUME=name runs it against another build volume (default psl-stageb-qemu).
# Evidence: logs/qemu-build-mechanism-test.log; the build log of step 7a (one device source
# edited: the typical edit-rebuild cycle) is also kept as logs/qemu-build-incremental.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"

Q="$HERE/.."
OUT="$LOG_DIR/qemu-build-mechanism-test.log"
STEP_LOG="$OUT.step"
TMP_OVERLAY="$Q/overlay/hw/misc/vivian/zz-mechanism-test.h"
TMP_SOURCE="$Q/overlay/hw/misc/vivian/zz-mechanism-test.c"
MODEL_MESON="$Q/overlay/hw/misc/vivian/meson.build"
MESON_BACKUP="$OUT.meson.build.orig"
MODEL_SRC="$Q/overlay/hw/misc/vivian/vivian-ep.c"
SRC_BACKUP="$OUT.vivian-ep.c.orig"
VOLUME="${QEMU_VOLUME:-psl-stageb-qemu}"
TMP_SHADOW="$Q/overlay/hw/misc/edu.c"
TMP_PATCH="$Q/patches/9998-mechanism-test.patch"
TMP_BADPATCH="$Q/patches/9999-mechanism-test-bad.patch"
FAILED=0

cleanup() {
  if [ -f "$MESON_BACKUP" ]; then mv -f "$MESON_BACKUP" "$MODEL_MESON"; fi
  if [ -f "$SRC_BACKUP" ]; then mv -f "$SRC_BACKUP" "$MODEL_SRC"; fi
  rm -f "$TMP_OVERLAY" "$TMP_SOURCE" "$TMP_SHADOW" "$TMP_PATCH" "$TMP_BADPATCH" "$STEP_LOG"
}
trap cleanup EXIT

note() { printf '%s\n' "$*" | tee -a "$OUT"; }

# build EXPECTED_RC: run build-qemu.sh, keep its log in $STEP_LOG and append the gist to $OUT
build() {
  local want_rc="$1" rc=0
  QEMU_BUILD_LOG="$STEP_LOG" "$Q/build-qemu.sh" > /dev/null 2>&1 || rc=$?
  grep -E '^\[[0-9:]+\] (overlay|patches|ERROR|TIMING (build|total))|^\[[0-9]+/[0-9]+\] (Compiling|Linking|Regenerating)' "$STEP_LOG" \
    | sed 's/^/    | /' >> "$OUT" || true
  if [ "$rc" = "$want_rc" ] || { [ "$want_rc" = fail ] && [ "$rc" != 0 ]; }; then
    note "  PASS  build-qemu.sh exit status $rc"
  else
    note "  FAIL  build-qemu.sh exit status $rc, wanted $want_rc"; FAILED=1
  fi
}
has()  { if grep -Eq -- "$1" "$STEP_LOG"; then note "  PASS  $2"; else note "  FAIL  $2 (no /$1/)"; FAILED=1; fi; }
hasnt(){ if grep -Eq -- "$1" "$STEP_LOG"; then note "  FAIL  $2 (found /$1/)"; FAILED=1; else note "  PASS  $2"; fi; }

write_patch() { # comment text
  cat > "$TMP_PATCH" <<EOF
mechanism-test: harmless change to an upstream file that is part of the build

--- a/hw/misc/edu.c
+++ b/hw/misc/edu.c
@@ -25,4 +25,5 @@
 #include "qemu/osdep.h"
+/* $1 */
 #include "qemu/log.h"
 #include "qemu/units.h"
 #include "hw/pci/pci.h"
EOF
}

: > "$OUT"
note "# overlay/patch mechanism test $(date -u +%Y-%m-%dT%H:%M:%SZ), volume $VOLUME"
cleanup

note "== 0. baseline: nothing to do"
build 0
hasnt 'overlay: (updated|removed)|patches: (updated|removed)' "no file touched"
hasnt 'Compiling|Linking' "nothing recompiled or relinked"

note "== 1. add one overlay file and one patch"
echo "/* mechanism test */" > "$TMP_OVERLAY"
write_patch "mechanism test, first version"
build 0
has 'overlay: updated hw/misc/vivian/zz-mechanism-test.h' "new overlay file copied"
has 'patches: updated hw/misc/edu.c' "patched upstream file written"
has 'patches: 3 applied' "three patches applied"
has 'Compiling C object .*hw_misc_edu.c.o' "only the patched file is recompiled"
hasnt 'Compiling C object .*vivian' "the device sources are not recompiled"

note "== 2. same inputs again: idempotent"
build 0
hasnt 'overlay: (updated|removed)|patches: (updated|removed)' "no file touched"
hasnt 'Compiling|Linking' "nothing recompiled or relinked"

note "== 3. edit the patch"
write_patch "mechanism test, second version"
build 0
has 'patches: updated hw/misc/edu.c' "re-patched from the pristine copy"
has 'Compiling C object .*hw_misc_edu.c.o' "patched file recompiled"

note "== 4. a patch that does not apply fails without touching the tree"
sed 's|qemu/units.h|qemu/no-such-context-line.h|' "$TMP_PATCH" > "$TMP_BADPATCH"
build fail
has 'ERROR: patches/9999-mechanism-test-bad.patch does not apply' "clear error message"
hasnt 'patches: (updated|removed)' "source tree untouched"
rm -f "$TMP_BADPATCH"

note "== 5. an overlay file may not replace an upstream file"
echo "/* shadow */" > "$TMP_SHADOW"
build fail
has 'ERROR: overlay/hw/misc/edu.c would replace an upstream file' "clear error message"
rm -f "$TMP_SHADOW"

note "== 6. drop the temporary overlay file and patch: back to the baseline"
rm -f "$TMP_OVERLAY" "$TMP_PATCH"
build 0
has 'overlay: removed hw/misc/vivian/zz-mechanism-test.h' "overlay file removed from the source tree"
has 'patches: updated hw/misc/edu.c' "upstream file restored from the pristine copy"
has 'patches: 2 applied' "two patches applied"
if drun -v "$VOLUME:/qemu-build:ro" -e V="$(. "$Q/VERSION"; echo "$QEMU_VERSION")" -- bash -c '
     set -e; S=/qemu-build/src/qemu-$V
     cmp "$S/hw/misc/edu.c" /qemu-build/state/pristine/hw/misc/edu.c
     test ! -e "$S/hw/misc/vivian/zz-mechanism-test.h"
     tar -xJOf /stageb/cache/qemu/qemu-$V.tar.xz qemu-$V/hw/misc/edu.c | cmp - "$S/hw/misc/edu.c"'; then
  note "  PASS  hw/misc/edu.c is byte-identical to the tarball again, temp overlay file is gone"
else
  note "  FAIL  source tree not back to the baseline"; FAILED=1
fi

note "== 7a. edit an existing source file of the model"
cp -p "$MODEL_SRC" "$SRC_BACKUP"
echo "/* mechanism test: edited */" >> "$MODEL_SRC"
build 0
cp "$STEP_LOG" "$LOG_DIR/qemu-build-incremental.log"
has 'overlay: updated hw/misc/vivian/vivian-ep.c' "edited file copied"
has 'Compiling C object .*hw_misc_vivian_vivian-ep.c.o' "edited file recompiled"
hasnt 'Compiling C object .*(vivian-log|hw_misc_edu)' "nothing else recompiled"
has 'Linking target qemu-system-aarch64' "emulator relinked"
mv -f "$SRC_BACKUP" "$MODEL_SRC"
build 0
has 'overlay: updated hw/misc/vivian/vivian-ep.c' "original file restored"

note "== 7. add a source file to the model (overlay meson.build lists it)"
cp "$MODEL_MESON" "$MESON_BACKUP"
printf '%s\n' '#include "qemu/osdep.h"' 'int vivian_mechanism_test(void);' \
              'int vivian_mechanism_test(void) { return 0; }' > "$TMP_SOURCE"
echo "system_ss.add(when: 'CONFIG_VIVIAN_EP', if_true: files('zz-mechanism-test.c'))" >> "$MODEL_MESON"
build 0
has 'overlay: updated hw/misc/vivian/meson.build' "changed meson.build copied"
has 'Regenerating build files' "meson reconfigures by itself"
has 'Compiling C object .*hw_misc_vivian_zz-mechanism-test.c.o' "new file compiled"
has 'Linking target qemu-system-aarch64' "emulator relinked"

note "== 8. remove it again"
mv -f "$MESON_BACKUP" "$MODEL_MESON"
rm -f "$TMP_SOURCE"
build 0
has 'overlay: removed hw/misc/vivian/zz-mechanism-test.c' "source file removed from the source tree"
has 'Linking target qemu-system-aarch64' "emulator relinked without it"

note "== 9. baseline again: nothing to do"
build 0
hasnt 'overlay: (updated|removed)|patches: (updated|removed)' "no file touched"
hasnt 'Compiling|Linking' "nothing recompiled or relinked"

if [ "$FAILED" = 0 ]; then note "MECHANISM RESULT: PASS"; else note "MECHANISM RESULT: FAIL"; fi
exit "$FAILED"
