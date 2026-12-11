// SPDX-License-Identifier: GPL-2.0
/*
 * psl_test_cfi_neg - NEGATIVE control for the kCFI checks.
 *
 * Registers a misc device whose file_operations.open points to a function of the WRONG type
 * (int (struct inode *) instead of int (struct inode *, struct file *)).  Opening the device
 * makes misc_open() in the stock kernel call it indirectly; the kCFI check at that call site
 * compares the type id in front of the target with the expected one and must trap
 * ("CFI failure"; with CONFIG_CFI_PERMISSIVE=n and PANIC_ON_OOPS=y the kernel panics).
 * This shows that the matching ids of the positive tests are actually being checked.
 */
#include <linux/fs.h>
#include <linux/miscdevice.h>
#include <linux/module.h>

static int psl_bad_open(struct inode *inode)
{
	pr_err("psl_bad_open reached: kCFI did NOT trap\n");
	return 0;
}

static const struct file_operations psl_neg_fops = {
	.owner = THIS_MODULE,
	.open = (void *)psl_bad_open,	/* deliberately wrong function type */
};

static struct miscdevice psl_neg_misc = {
	.minor = MISC_DYNAMIC_MINOR,
	.name = "psl_cfi_neg",
	.fops = &psl_neg_fops,
};

static int __init psl_cfi_neg_init(void)
{
	return misc_register(&psl_neg_misc);
}

static void __exit psl_cfi_neg_exit(void)
{
	misc_deregister(&psl_neg_misc);
}

module_init(psl_cfi_neg_init);
module_exit(psl_cfi_neg_exit);
MODULE_DESCRIPTION("Negative kCFI control: misc device with a mistyped open()");
MODULE_LICENSE("GPL");
