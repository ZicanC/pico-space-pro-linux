# SPDX-License-Identifier: GPL-2.0
# NEGATIVE control "negative-cfi": open() of a misc device whose fops->open has the wrong type.
# Expected: kCFI trap in misc_open -> "CFI failure" -> panic (PANIC_ON_OOPS); the guest never
# reaches "PSL-INIT: end".
load psl_test_cfi_neg.ko
mkdevnode psl_cfi_neg
echo "PSL-SCENARIO: opening /dev/psl_cfi_neg (expect a CFI trap)"
cat /dev/psl_cfi_neg
echo "PSL-SCENARIO: open returned: kCFI did NOT trap"
