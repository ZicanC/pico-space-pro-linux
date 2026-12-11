// SPDX-License-Identifier: GPL-2.0
/*
 * hello_stageb - smoke-test module for the stage B test kernel.
 *
 * Registers a platform driver, the platform device it binds to, and (from probe) a misc
 * device with a debugfs file. Loading, using and unloading it crosses the kernel/module
 * boundary through indirect calls in both directions: file_operations, driver callbacks,
 * work and timer functions, a private ops table. With CONFIG_CFI_CLANG each of those
 * calls is type-checked.
 *
 * "insmod hello_stageb.ko selftest=<name>" makes the module misbehave once on purpose, to
 * prove that the matching checker of the kernel under test is alive (hello_selftests[]).
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/completion.h>
#include <linux/debugfs.h>
#include <linux/delay.h>
#include <linux/dma-mapping.h>
#include <linux/fs.h>
#include <linux/list.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/nospec.h>
#include <linux/platform_device.h>
#include <linux/seq_file.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/timer.h>
#include <linux/uaccess.h>
#include <linux/workqueue.h>

#include "hello_stageb_uapi.h"

#define HELLO_BUF_SIZE	256

struct hello_dev {
	struct device *dev;
	struct miscdevice misc;
	struct dentry *dbg;
	struct mutex lock;		/* protects buf, len and the counters */
	char buf[HELLO_BUF_SIZE];
	size_t len;
	struct hello_stats stats;
	struct delayed_work work;
	struct timer_list timer;
	struct completion work_done;
	struct completion timer_done;
	void *dma_cpu;
	dma_addr_t dma_handle;
};

static char *selftest;
module_param(selftest, charp, 0444);
MODULE_PARM_DESC(selftest, "deliberate bug to trigger at load time (see hello_selftests[])");

static struct platform_device *hello_pdev;
static atomic64_t hello_probes;

/* --- private ops table: an indirect call that stays inside the module ------------------- */

struct hello_op {
	const char *name;
	u32 (*fn)(u32 a, u32 b);
};

static u32 hello_op_add(u32 a, u32 b) { return a + b; }
static u32 hello_op_xor(u32 a, u32 b) { return a ^ b; }
static u32 hello_op_mul(u32 a, u32 b) { return a * b; }

static const struct hello_op hello_ops[] = {
	{ "add", hello_op_add },
	{ "xor", hello_op_xor },
	{ "mul", hello_op_mul },
};

/* --- work and timer: indirect calls from the core kernel into the module ---------------- */

static void hello_work_fn(struct work_struct *work)
{
	struct hello_dev *h = container_of(to_delayed_work(work), struct hello_dev, work);

	mutex_lock(&h->lock);
	h->stats.works++;
	mutex_unlock(&h->lock);
	complete(&h->work_done);
}

static void hello_timer_fn(struct timer_list *t)
{
	struct hello_dev *h = from_timer(h, t, timer);

	/* timer context: no mutex here, ticks is only read after timer_done */
	h->stats.ticks++;
	complete(&h->timer_done);
}

/* --- file operations ---------------------------------------------------------------------- */

static int hello_open(struct inode *inode, struct file *file)
{
	/* misc_open() stored the miscdevice in private_data */
	struct hello_dev *h = container_of(file->private_data, struct hello_dev, misc);

	file->private_data = h;
	mutex_lock(&h->lock);
	h->stats.opens++;
	mutex_unlock(&h->lock);
	return 0;
}

static ssize_t hello_read(struct file *file, char __user *ubuf, size_t count, loff_t *ppos)
{
	struct hello_dev *h = file->private_data;
	ssize_t ret;

	mutex_lock(&h->lock);
	ret = simple_read_from_buffer(ubuf, count, ppos, h->buf, h->len);
	h->stats.reads++;
	mutex_unlock(&h->lock);
	return ret;
}

static ssize_t hello_write(struct file *file, const char __user *ubuf, size_t count, loff_t *ppos)
{
	struct hello_dev *h = file->private_data;
	ssize_t ret = count;

	if (count > HELLO_BUF_SIZE)
		return -EMSGSIZE;

	mutex_lock(&h->lock);
	if (copy_from_user(h->buf, ubuf, count)) {
		ret = -EFAULT;
	} else {
		h->len = count;
		h->stats.writes++;
	}
	mutex_unlock(&h->lock);
	return ret;
}

static long hello_kick(struct hello_dev *h)
{
	reinit_completion(&h->work_done);
	reinit_completion(&h->timer_done);
	schedule_delayed_work(&h->work, msecs_to_jiffies(10));
	mod_timer(&h->timer, jiffies + msecs_to_jiffies(10));

	if (!wait_for_completion_timeout(&h->work_done, 5 * HZ) ||
	    !wait_for_completion_timeout(&h->timer_done, 5 * HZ))
		return -ETIMEDOUT;
	return 0;
}

static long hello_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct hello_dev *h = file->private_data;
	void __user *uarg = (void __user *)arg;
	struct hello_xform x;
	struct hello_stats st;

	mutex_lock(&h->lock);
	h->stats.ioctls++;
	mutex_unlock(&h->lock);

	switch (cmd) {
	case HELLO_IOC_XFORM:
		if (copy_from_user(&x, uarg, sizeof(x)))
			return -EFAULT;
		if (x.op >= ARRAY_SIZE(hello_ops))
			return -EINVAL;
		x.op = array_index_nospec(x.op, ARRAY_SIZE(hello_ops));
		x.result = hello_ops[x.op].fn(x.a, x.b);
		if (copy_to_user(uarg, &x, sizeof(x)))
			return -EFAULT;
		return 0;
	case HELLO_IOC_STATS:
		mutex_lock(&h->lock);
		st = h->stats;
		mutex_unlock(&h->lock);
		st.probes = atomic64_read(&hello_probes);
		if (copy_to_user(uarg, &st, sizeof(st)))
			return -EFAULT;
		return 0;
	case HELLO_IOC_KICK:
		return hello_kick(h);
	default:
		return -ENOTTY;
	}
}

static const struct file_operations hello_fops = {
	.owner		= THIS_MODULE,
	.open		= hello_open,
	.read		= hello_read,
	.write		= hello_write,
	.unlocked_ioctl	= hello_ioctl,
	.compat_ioctl	= compat_ptr_ioctl,
	.llseek		= default_llseek,
};

static int hello_stats_show(struct seq_file *s, void *unused)
{
	struct hello_dev *h = s->private;

	mutex_lock(&h->lock);
	seq_printf(s, "opens %llu reads %llu writes %llu ioctls %llu works %llu ticks %llu probes %lld dma_ok %llu\n",
		   h->stats.opens, h->stats.reads, h->stats.writes, h->stats.ioctls,
		   h->stats.works, h->stats.ticks, (long long)atomic64_read(&hello_probes),
		   h->stats.dma_ok);
	mutex_unlock(&h->lock);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(hello_stats);

/* --- platform driver ------------------------------------------------------------------------ */

/* Coherent allocation plus a streaming mapping, as a PCI function without IOMMU would do. */
static int hello_dma_roundtrip(struct hello_dev *h)
{
	struct device *dev = h->dev;
	dma_addr_t map;
	void *buf;
	int ret;

	ret = dma_set_mask_and_coherent(dev, DMA_BIT_MASK(32));
	if (ret)
		return ret;

	h->dma_cpu = dma_alloc_coherent(dev, SZ_64K, &h->dma_handle, GFP_KERNEL);
	if (!h->dma_cpu)
		return -ENOMEM;
	memset(h->dma_cpu, 0x5a, SZ_64K);
	if (((u8 *)h->dma_cpu)[SZ_64K - 1] != 0x5a)
		return -EIO;

	buf = kmalloc(SZ_4K, GFP_KERNEL);
	if (!buf)
		return -ENOMEM;
	map = dma_map_single(dev, buf, SZ_4K, DMA_TO_DEVICE);
	ret = dma_mapping_error(dev, map);
	if (!ret)
		dma_unmap_single(dev, map, SZ_4K, DMA_TO_DEVICE);
	kfree(buf);
	return ret;
}

static int hello_probe(struct platform_device *pdev)
{
	struct hello_dev *h;
	int ret;

	h = devm_kzalloc(&pdev->dev, sizeof(*h), GFP_KERNEL);
	if (!h)
		return -ENOMEM;

	h->dev = &pdev->dev;
	mutex_init(&h->lock);
	init_completion(&h->work_done);
	init_completion(&h->timer_done);
	INIT_DELAYED_WORK(&h->work, hello_work_fn);
	timer_setup(&h->timer, hello_timer_fn, 0);
	platform_set_drvdata(pdev, h);

	ret = hello_dma_roundtrip(h);
	if (ret)
		dev_warn(&pdev->dev, "DMA round trip failed: %d\n", ret);
	else
		h->stats.dma_ok = 1;

	h->misc.minor = MISC_DYNAMIC_MINOR;
	h->misc.name = "hello_stageb";
	h->misc.fops = &hello_fops;
	h->misc.parent = &pdev->dev;
	ret = misc_register(&h->misc);
	if (ret)
		goto err_dma;

	h->dbg = debugfs_create_dir("hello_stageb", NULL);
	debugfs_create_file("stats", 0444, h->dbg, h, &hello_stats_fops);

	atomic64_inc(&hello_probes);
	dev_info(&pdev->dev, "probed, misc minor %d, dma %s\n", h->misc.minor,
		 h->stats.dma_ok ? "ok" : "failed");
	return 0;

err_dma:
	if (h->dma_cpu)
		dma_free_coherent(&pdev->dev, SZ_64K, h->dma_cpu, h->dma_handle);
	return ret;
}

static void hello_remove(struct platform_device *pdev)
{
	struct hello_dev *h = platform_get_drvdata(pdev);

	debugfs_remove_recursive(h->dbg);
	misc_deregister(&h->misc);
	cancel_delayed_work_sync(&h->work);
	timer_shutdown_sync(&h->timer);
	if (h->dma_cpu)
		dma_free_coherent(&pdev->dev, SZ_64K, h->dma_cpu, h->dma_handle);
	dev_info(&pdev->dev, "removed\n");
}

static struct platform_driver hello_driver = {
	.probe	= hello_probe,
	.remove	= hello_remove,
	.driver	= {
		.name = "hello-stageb",
	},
};

/* --- deliberate bugs ------------------------------------------------------------------------ */

static noinline int hello_cfi_target(int a, int b)
{
	return a + b;
}

/* kCFI: call an int(int, int) function through a void(*)(void) pointer. */
static void hello_selftest_cfi(void)
{
	void (*fn)(void) = (void *)hello_cfi_target;

	OPTIMIZER_HIDE_VAR(fn);		/* keep the call indirect */
	fn();
}

static int hello_table[4] = { 1, 2, 3, 4 };

/* UBSAN bounds: index a fixed-size array with 4. */
static void hello_selftest_ubsan_bounds(void)
{
	unsigned int idx = ARRAY_SIZE(hello_table);

	OPTIMIZER_HIDE_VAR(idx);
	pr_info("out-of-bounds element: %d\n", hello_table[idx]);
}

/* LIST_HARDENED / DEBUG_LIST with BUG_ON_DATA_CORRUPTION: add the same node twice. */
static void hello_selftest_list(void)
{
	static LIST_HEAD(head);
	static struct list_head node;

	list_add(&node, &head);
	list_add(&node, &head);
}

/* FORTIFY_SOURCE: memcpy() of a run-time length past the end of the destination object. */
static noinline void hello_selftest_fortify(void)
{
	char src[32] = "0123456789abcdef0123456789abcde";
	char dst[16];
	size_t n = sizeof(src);

	OPTIMIZER_HIDE_VAR(n);
	memcpy(dst, src, n);
	pr_info("fortify: %c\n", dst[0]);
}

/* Stack protector: run over a local buffer through a pointer the compiler cannot follow. */
static noinline void hello_selftest_stack(void)
{
	char buf[16];
	char *p = buf;
	size_t i, n = sizeof(buf) + 16;

	OPTIMIZER_HIDE_VAR(p);
	OPTIMIZER_HIDE_VAR(n);
	for (i = 0; i < n; i++)
		p[i] = 0x41;
	pr_info("stack: %c\n", buf[0]);
}

/* KASAN: one byte past a 24-byte kmalloc() object. */
static void hello_selftest_kasan_oob(void)
{
	char *p = kmalloc(24, GFP_KERNEL);

	if (!p)
		return;
	OPTIMIZER_HIDE_VAR(p);
	p[24] = 1;
	kfree(p);
}

/* KASAN: read after kfree(). */
static void hello_selftest_kasan_uaf(void)
{
	char *p = kmalloc(64, GFP_KERNEL);
	char c;

	if (!p)
		return;
	p[0] = 2;
	kfree(p);
	OPTIMIZER_HIDE_VAR(p);
	c = p[0];
	pr_info("use-after-free read returned %d\n", c);
}

/* lockdep: take two mutexes in both orders (sequentially, so nothing really deadlocks). */
static void hello_selftest_lockdep(void)
{
	static DEFINE_MUTEX(a);
	static DEFINE_MUTEX(b);

	mutex_lock(&a);
	mutex_lock(&b);
	mutex_unlock(&b);
	mutex_unlock(&a);

	mutex_lock(&b);
	mutex_lock(&a);
	mutex_unlock(&a);
	mutex_unlock(&b);
}

/* DEBUG_ATOMIC_SLEEP: might_sleep() under a spinlock. */
static void hello_selftest_atomic_sleep(void)
{
	static DEFINE_SPINLOCK(lock);

	spin_lock(&lock);
	might_sleep();
	spin_unlock(&lock);
}

/* Leak: 1234 bytes nobody frees (allocation tagging reports it at rmmod, kmemleak on scan). */
static void hello_selftest_leak(void)
{
	void *p = kmalloc(1234, GFP_KERNEL);

	OPTIMIZER_HIDE_VAR(p);
	pr_info("leaking %p\n", p);
}

static const struct {
	const char *name;
	void (*run)(void);
} hello_selftests[] = {
	{ "cfi",		hello_selftest_cfi },
	{ "ubsan-bounds",	hello_selftest_ubsan_bounds },
	{ "list",		hello_selftest_list },
	{ "fortify",		hello_selftest_fortify },
	{ "stack",		hello_selftest_stack },
	{ "kasan-oob",		hello_selftest_kasan_oob },
	{ "kasan-uaf",		hello_selftest_kasan_uaf },
	{ "lockdep",		hello_selftest_lockdep },
	{ "atomic-sleep",	hello_selftest_atomic_sleep },
	{ "leak",		hello_selftest_leak },
};

static int hello_run_selftest(const char *name)
{
	size_t i;

	for (i = 0; i < ARRAY_SIZE(hello_selftests); i++) {
		if (strcmp(name, hello_selftests[i].name))
			continue;
		pr_info("selftest %s: triggering\n", name);
		hello_selftests[i].run();
		pr_info("selftest %s: returned (not fatal)\n", name);
		return 0;
	}
	pr_err("unknown selftest '%s'\n", name);
	return -EINVAL;
}

/* --- module init/exit ------------------------------------------------------------------------ */

static int __init hello_init(void)
{
	struct platform_device_info info = {
		.name		= "hello-stageb",
		.id		= PLATFORM_DEVID_NONE,
		.dma_mask	= DMA_BIT_MASK(32),
	};
	int ret;

	hello_pdev = platform_device_register_full(&info);
	if (IS_ERR(hello_pdev))
		return PTR_ERR(hello_pdev);

	ret = platform_driver_register(&hello_driver);
	if (ret)
		goto err_pdev;

	if (selftest) {
		ret = hello_run_selftest(selftest);
		if (ret)
			goto err_drv;
	}

	pr_info("loaded\n");
	return 0;

err_drv:
	platform_driver_unregister(&hello_driver);
err_pdev:
	platform_device_unregister(hello_pdev);
	return ret;
}
module_init(hello_init);

static void __exit hello_exit(void)
{
	platform_driver_unregister(&hello_driver);
	platform_device_unregister(hello_pdev);
	pr_info("unloaded\n");
}
module_exit(hello_exit);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("stage B test kernel smoke-test module (misc device + platform driver)");
