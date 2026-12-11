# shellcheck shell=sh
# SPDX-License-Identifier: MIT
#
# common.sh - helpers shared by the P3 userspace payloads (sourced by /payload/run.sh;
# busybox sh in the stage B test initramfs, docs/p0-stock-boot.md section 2).
#
# Output convention: every result is printed as a section
#   -----BEGIN PSL UT <NAME>-----  ...  -----END PSL UT <NAME>-----
# inside the initramfs PAYLOAD section (initramfs/psl-section.sh LOG "UT <NAME>" extracts it,
# difftest/native/extract.py extracts all of them). Sections are printed with the console
# loglevel lowered to 1 so kernel messages cannot interleave with them; each section is
# followed by a line "ut: sha256 <NAME> <sha256> <bytes>" for an integrity check on the host.
#
# Kernel command line knobs (all optional): psl.ut.wait=S (device wait, default 30),
# psl.ut.timeout=S (per program, default 600), plus the per-payload ones in each run.sh.

UT_TMP=/tmp/ut
mkdir -p "$UT_TMP"
export PATH=/payload/bin:/bin

# ut_arg KEY DEFAULT: value of KEY=... on the kernel command line
ut_arg() {
  for w in $(cat /proc/cmdline); do
    case "$w" in "$1="*) echo "${w#*=}"; return 0 ;; esac
  done
  echo "$2"
}

UT_WAIT=$(ut_arg psl.ut.wait 30)
UT_TIMEOUT=$(ut_arg psl.ut.timeout 600)

_ut_quiet() { UT_PRINTK=$(cut -f1 /proc/sys/kernel/printk 2>/dev/null); echo 1 > /proc/sys/kernel/printk 2>/dev/null; }
_ut_loud() { [ -n "${UT_PRINTK:-}" ] && echo "$UT_PRINTK" > /proc/sys/kernel/printk 2>/dev/null; }

# ut_section NAME FILE
ut_section() {
  _ut_quiet
  echo "-----BEGIN PSL UT $1-----"
  if [ -f "$2" ]; then
    cat "$2"
    # keep the END marker on its own line
    [ -n "$(tail -c 1 "$2")" ] && echo
  fi
  echo "-----END PSL UT $1-----"
  if [ -f "$2" ]; then
    echo "ut: sha256 $1 $(sha256sum "$2" | cut -d' ' -f1) $(wc -c < "$2")"
  else
    echo "ut: sha256 $1 missing 0"
  fi
  _ut_loud
}

# ut_stack: clean-room (psl), stock modules (stock) or none
ut_stack() {
  if [ -d /sys/module/psl_literpc ] || [ -d /sys/module/psl_litequeue ] || [ -d /sys/module/psl_vivian_pci ]; then
    echo psl
  elif [ -d /sys/module/copro_literpc ] || [ -d /sys/module/copro_litequeue ] || [ -d /sys/module/copro_pcie ]; then
    echo stock
  else
    echo none
  fi
}

# ut_env NAME: environment section (kernel, stack, controls, binaries)
ut_env() {
  f=$UT_TMP/env.txt
  {
    echo "payload=$1"
    echo "kernel=$(uname -r)"
    echo "stack=$(ut_stack)"
    echo "cmdline_ut=$(tr ' ' '\n' < /proc/cmdline | grep '^psl\.ut\.' | tr '\n' ' ')"
    echo "randomize_va_space=$(cat /proc/sys/kernel/randomize_va_space 2>/dev/null)"
    for c in /sys/kernel/debug/psl_vivian/stall /sys/kernel/debug/psl_copro_testctl/stall \
             /sys/kernel/debug/psl_litequeue/state /sys/kernel/debug/copro_litequeue/state; do
      [ -e "$c" ] && echo "control=$c"
    done
    for m in psl_vivian_pci psl_vivian_mbox psl_liteipc psl_vivian_virtio psl_virtio_rpmsg_bus psl_literpc \
             psl_litequeue psl_copro_testctl copro_pcie copro_liteipc copro_virtio copro_literpc copro_litequeue; do
      [ -d "/sys/module/$m" ] && echo "module=$m"
    done
    for b in /payload/bin/* /payload/lib/*; do
      [ -f "$b" ] && echo "file=$b $(sha256sum "$b" | cut -c1-16) $(wc -c < "$b")"
    done
    echo "devnodes=$(ls /dev | grep -E '^(literpc|lq$)' | tr '\n' ' ')"
  } > "$f" 2>&1
  ut_section ENV "$f"
}

# ut_wait_devices: report when the LiteRPC control device and /dev/lq appear (informational;
# the programs do their own waits). Prints to the payload log only.
ut_wait_devices() {
  psl-waitfor /dev/literpc_ctrl0 "$UT_WAIT" || true
  psl-waitfor /dev/lq "$UT_WAIT" || true
}
