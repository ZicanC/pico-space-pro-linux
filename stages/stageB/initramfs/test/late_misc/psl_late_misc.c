// SPDX-License-Identifier: GPL-2.0
/*
 * psl_late_misc - registers the misc device /dev/psl_late from a delayed work,
 * delay_ms (default 3000) after module init returned. Test for the resident
 * "mdev -d" of the stage B initramfs: the node must appear while the payload
 * runs (like /dev/lq of the stock copro_litequeue, ~78 s after insmod), and
 * disappear again on rmmod.
 */
#include <linux/fs.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/workqueue.h>

static unsigned int delay_ms = 3000;
module_param(delay_ms, uint, 0444);
MODULE_PARM_DESC(delay_ms, "delay between module init and misc_register (ms)");

static const struct file_operations psl_late_fops = {
	.owner = THIS_MODULE,
};

static struct miscdevice psl_late_dev = {
	.minor = MISC_DYNAMIC_MINOR,
	.name = "psl_late",
	.fops = &psl_late_fops,
};

static bool registered;

static void psl_late_work_fn(struct work_struct *w)
{
	int ret = misc_register(&psl_late_dev);

	if (ret) {
		pr_err("psl_late_misc: misc_register failed: %d\n", ret);
		return;
	}
	registered = true;
	pr_info("psl_late_misc: /dev/psl_late registered (minor %d) %u ms after init\n",
		psl_late_dev.minor, delay_ms);
}
static DECLARE_DELAYED_WORK(psl_late_work, psl_late_work_fn);

static int __init psl_late_init(void)
{
	schedule_delayed_work(&psl_late_work, msecs_to_jiffies(delay_ms));
	pr_info("psl_late_misc: loaded, registering in %u ms\n", delay_ms);
	return 0;
}
module_init(psl_late_init);

static void __exit psl_late_exit(void)
{
	cancel_delayed_work_sync(&psl_late_work);
	if (registered)
		misc_deregister(&psl_late_dev);
	pr_info("psl_late_misc: unloaded\n");
}
module_exit(psl_late_exit);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("stage B: late misc device registration (initramfs mdev -d test)");
