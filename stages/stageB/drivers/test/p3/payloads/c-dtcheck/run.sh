#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# P3 (c) check: on the stock GKI Image + virt-copro DTB WITHOUT the stock copro modules, the DT
# copro nodes (bytedance,*, hmd_power_manager, qcom,pci-msm) must stay unbound; only the PCI
# endpoint is driven, by psl_vivian_pci. Prints a UT DTCHECK section and a verdict line.
. /payload/common.sh
ut_env c-dtcheck
ut_wait_devices
{
  echo "# loaded modules"
  cut -d' ' -f1 /proc/modules | sort
  echo "# platform devices with a copro-class DT compatible: device driver"
  bad=0 n=0
  for d in /sys/bus/platform/devices/*; do
    [ -f "$d/of_node/compatible" ] || continue
    c=$(tr '\0' ' ' < "$d/of_node/compatible")
    case "$c" in *bytedance,*|*hmd_power_manager*|*qcom,pci-msm*) ;; *) continue ;; esac
    n=$((n + 1))
    drv=none
    [ -e "$d/driver" ] && { drv=$(basename "$(readlink "$d/driver")"); bad=$((bad + 1)); }
    echo "$(basename "$d") [$c] driver=$drv"
  done
  echo "# PCI devices: bdf vendor:device driver"
  for d in /sys/bus/pci/devices/*; do
    drv=none
    [ -e "$d/driver" ] && drv=$(basename "$(readlink "$d/driver")")
    echo "$(basename "$d") $(cat "$d/vendor"):$(cat "$d/device") driver=$drv"
  done
  echo "copro-class platform devices: $n, bound: $bad"
} > "$UT_TMP/dtcheck.txt" 2>&1
ut_section DTCHECK "$UT_TMP/dtcheck.txt"
grep '^copro-class platform devices' "$UT_TMP/dtcheck.txt" | sed 's/^/c-dtcheck: /'
grep -q 'bound: 0$' "$UT_TMP/dtcheck.txt"
