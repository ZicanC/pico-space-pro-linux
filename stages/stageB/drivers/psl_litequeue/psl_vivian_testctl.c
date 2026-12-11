// SPDX-License-Identifier: GPL-2.0
/*
 * psl_vivian_testctl - AP-side test controls for OUR stack (P3
 * configurations (b) stageb kernel + psl drivers and (c) stock kernel +
 * psl drivers): debugfs psl_copro_testctl/stall.
 *
 * The directory and file names are those of psl_copro_testctl.ko, the
 * helper for the stock stack (configuration (a)), so the difftest runner
 * writes the same path on all three configurations:
 *
 *   stall  write 1 / 0: psl_vivian_set_stall() on every Vivian endpoint
 *          bound to psl_vivian_pci (B1 stall API: LiteRPC write and
 *          LiteQueue ioctl / queue mmap return -EBUSY, state page +8);
 *          read: "1" / "0" ("-" without a bound endpoint)
 *
 * LiteQueue offline / online on our stack: debugfs psl_litequeue/state,
 * also reachable as copro_litequeue/state (a debugfs symlink created by
 * psl_litequeue.ko), i.e. the path of the stock driver.
 *
 * Specification: docs/driver-plan.md 7.2 (difftest step 15 mapping).
 * Built from drivers/psl_litequeue/ because drivers/build.sh builds
 * drivers/psl_copro_testctl/ for the stock target only.
 */
#include <linux/debugfs.h>
#include <linux/device.h>
#include <linux/fs.h>
#include <linux/kstrtox.h>
#include <linux/module.h>
#include <linux/pci.h>
#include <linux/string.h>

#include "psl_compat.h"
#include "psl_vivian.h"

static struct dentry *psl_testctl_dir;

/*
 * Runs fn on every endpoint bound to psl_vivian_pci (the device lock keeps
 * it bound meanwhile). Returns the number of endpoints.
 */
static int psl_testctl_for_each(void (*fn)(struct psl_vivian *v, void *arg),
				void *arg)
{
	struct pci_dev *pdev = NULL;
	struct psl_vivian *v;
	int n = 0;

	while ((pdev = pci_get_device(PSL_VIVIAN_VENDOR_ID, PSL_VIVIAN_DEVICE_ID,
				      pdev))) {
		device_lock(&pdev->dev);
		v = psl_vivian_from_dev(&pdev->dev);
		if (v) {
			fn(v, arg);
			n++;
		}
		device_unlock(&pdev->dev);
	}
	return n;
}

static void psl_testctl_set_stall(struct psl_vivian *v, void *arg)
{
	psl_vivian_set_stall(v, *(bool *)arg);
}

static void psl_testctl_get_stall(struct psl_vivian *v, void *arg)
{
	*(bool *)arg |= psl_vivian_stalled(v);
}

static ssize_t stall_write(struct file *file, const char __user *buf,
			   size_t count, loff_t *ppos)
{
	bool on;
	int ret;

	ret = kstrtobool_from_user(buf, count, &on);
	if (ret)
		return ret;
	if (!psl_testctl_for_each(psl_testctl_set_stall, &on))
		return -ENODEV;
	return count;
}

static ssize_t stall_read(struct file *file, char __user *buf, size_t count,
			  loff_t *ppos)
{
	bool stalled = false;
	const char *s;

	if (!psl_testctl_for_each(psl_testctl_get_stall, &stalled))
		s = "-\n";
	else
		s = stalled ? "1\n" : "0\n";
	return simple_read_from_buffer(buf, count, ppos, s, strlen(s));
}

static const struct file_operations stall_fops = {
	.owner = THIS_MODULE,
	.read = stall_read,
	.write = stall_write,
	.llseek = default_llseek,
};

static int __init psl_testctl_init(void)
{
	psl_testctl_dir = debugfs_create_dir("psl_copro_testctl", NULL);
	debugfs_create_file("stall", 0600, psl_testctl_dir, NULL, &stall_fops);
	pr_info("psl_vivian_testctl: ready (psl stack, %s target)\n", PSL_TARGET_NAME);
	return 0;
}

static void __exit psl_testctl_exit(void)
{
	debugfs_remove(psl_testctl_dir);
}

module_init(psl_testctl_init);
module_exit(psl_testctl_exit);
MODULE_DESCRIPTION("Test controls for the psl (clean-room) copro stack (stage B P3)");
MODULE_LICENSE("GPL");
