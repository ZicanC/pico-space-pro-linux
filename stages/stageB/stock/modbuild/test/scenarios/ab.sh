# SPDX-License-Identifier: GPL-2.0
# Scenario "ab": out-of-tree test modules A (provider, platform driver + misc device) and
# B (consumer, creates the platform device) on the stock kernel; userspace exercises A.
echo "== load A, then B (B's platform device makes A probe)"
load psl_test_a.ko
load psl_test_b.ko
echo "== /proc/modules"
grep psl_ /proc/modules
for m in psl_test_a psl_test_b; do echo "taint($m)=$(cat /sys/module/$m/taint) refcnt=$(cat /sys/module/$m/refcnt)"; done
echo "== devices"
ls -l /sys/bus/platform/drivers/psl-test/ 2>&1 | grep -v total
mkdevnode psl_test
echo "== userspace test"
/bin/psl_test_user /dev/psl_test
echo "PSL-SCENARIO: user rc=$?"
echo "== debugfs counters"
cat /sys/kernel/debug/psl_test/stats
echo "== unload B (removes the device: A's remove runs), then A"
unload psl_test_b
unload psl_test_a
grep psl_ /proc/modules || echo "no psl_ modules left"
