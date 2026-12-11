// SPDX-License-Identifier: GPL-2.0
/*
 * Negative test for the KMI check of build-ext-module.sh: imports uio_event_notify(), which the
 * mainline test kernel exports but the stock GKI vmlinux does not (TRIM_UNUSED_KSYMS). Never loaded.
 */
#include <linux/module.h>
#include <linux/uio_driver.h>

static int __init kmi_neg_init(void)
{
	uio_event_notify(NULL);
	return 0;
}
module_init(kmi_neg_init);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("stage B: KMI check negative test (build only)");
