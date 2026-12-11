// SPDX-License-Identifier: GPL-2.0
/*
 * psl_copro_testctl - AP-side test controls for the STOCK copro stack
 * (P3 configuration (a): stock kernel + stock modules): debugfs
 * psl_copro_testctl/{stall,remove} driving the unsigned exports of the
 * stock copro_pcie.ko. Built for the stock target only.
 *
 *   stall   write 1 / 0: copro_pci_set_stall() / copro_pci_clear_stall()
 *           (synchronous copro event 4 / 5: copro_litequeue sets / clears
 *           state page +8, LiteRPC write and LiteQueue ioctl / queue mmap
 *           return -EBUSY while stalled); read: copro_pci_get_stall() as
 *           "1" / "0" (the stock call also says 1 when copro_pcie has no
 *           context)
 *   remove  write 1: copro_pci_remove_ep() (stall + disable + D3hot +
 *           msm_pcie_remove_ep). With the P0 msm_pcie stub the endpoint is
 *           NOT removed afterwards; P3 uses sysfs remove / rescan instead.
 *
 * Equivalent knobs (difftest step 15, docs/driver-plan.md 7.2):
 *   action            stock stack (a)                   psl stack (b)(c)
 *   PCIe stall on/off psl_copro_testctl/stall (here)    psl_copro_testctl/stall
 *                                                       (psl_vivian_testctl.ko)
 *   LQ offline/online copro_litequeue/state             copro_litequeue/state
 *                     (stock debugfs)                   (symlink to psl_litequeue/)
 *   PCI remove/rescan /sys/bus/pci/devices/<bdf>/remove, /sys/bus/pci/rescan (both)
 * All paths are below /sys/kernel/debug except the sysfs ones.
 *
 * Specification: docs/driver-plan.md 7.2; export prototypes:
 * docs/p0-dep-copro_pcie.md 5.1 (set/clear/remove_ep int (void), one
 * CRC; get_stall bool (void)). CRCs come from out/modbuild/
 * stock-module-exports.tsv (drivers/build.sh, copro_pcie.symvers).
 */
#include <linux/debugfs.h>
#include <linux/fs.h>
#include <linux/kstrtox.h>
#include <linux/module.h>
#include <linux/string.h>

#include "psl_compat.h"

/* unsigned exports of the stock copro_pcie.ko */
extern int copro_pci_set_stall(void);
extern int copro_pci_clear_stall(void);
extern bool copro_pci_get_stall(void);
extern int copro_pci_remove_ep(void);

static struct dentry *psl_testctl_dir;

static ssize_t stall_write(struct file *file, const char __user *buf,
			   size_t count, loff_t *ppos)
{
	bool on;
	int ret;

	ret = kstrtobool_from_user(buf, count, &on);
	if (ret)
		return ret;
	ret = on ? copro_pci_set_stall() : copro_pci_clear_stall();
	return ret ? ret : count;
}

static ssize_t stall_read(struct file *file, char __user *buf, size_t count,
			  loff_t *ppos)
{
	const char *s = copro_pci_get_stall() ? "1\n" : "0\n";

	return simple_read_from_buffer(buf, count, ppos, s, strlen(s));
}

static ssize_t remove_write(struct file *file, const char __user *buf,
			    size_t count, loff_t *ppos)
{
	bool on;
	int ret;

	ret = kstrtobool_from_user(buf, count, &on);
	if (ret)
		return ret;
	if (!on)
		return count;
	ret = copro_pci_remove_ep();
	return ret ? ret : count;
}

static const struct file_operations stall_fops = {
	.owner = THIS_MODULE,
	.read = stall_read,
	.write = stall_write,
	.llseek = default_llseek,
};

static const struct file_operations remove_fops = {
	.owner = THIS_MODULE,
	.write = remove_write,
};

static int __init psl_testctl_init(void)
{
	psl_testctl_dir = debugfs_create_dir("psl_copro_testctl", NULL);
	debugfs_create_file("stall", 0600, psl_testctl_dir, NULL, &stall_fops);
	debugfs_create_file("remove", 0200, psl_testctl_dir, NULL, &remove_fops);
	pr_info("psl_copro_testctl: ready (stock stack, %s target)\n", PSL_TARGET_NAME);
	return 0;
}

static void __exit psl_testctl_exit(void)
{
	debugfs_remove(psl_testctl_dir);
}

module_init(psl_testctl_init);
module_exit(psl_testctl_exit);
MODULE_DESCRIPTION("Test controls for the stock copro stack (stage B P3)");
MODULE_LICENSE("GPL");
