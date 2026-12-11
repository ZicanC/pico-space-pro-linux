// SPDX-License-Identifier: GPL-2.0
/*
 * psl_test_a - module A of the out-of-tree module build smoke test.
 *
 * The point of this module is not what it does but how it is entered: it makes the kernel
 * call back into module code through as many different function-pointer types as is
 * practical (file_operations, vm_operations_struct, platform_driver, work, timers,
 * hrtimers, tasklets, irq_work, kthreads, RCU, notifiers, sysfs, module parameters,
 * debugfs/seq_file), so that a kCFI type-hash mismatch or a wrong structure layout between
 * the module build environment and the running kernel shows up as a CFI failure or a
 * wrong counter instead of going unnoticed.  It also exports symbols for module B.
 */
#include <linux/atomic.h>
#include <linux/completion.h>
#include <linux/debugfs.h>
#include <linux/device.h>
#include <linux/fs.h>
#include <linux/hrtimer.h>
#include <linux/interrupt.h>
#include <linux/irq_work.h>
#include <linux/kthread.h>
#include <linux/miscdevice.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/mutex.h>
#include <linux/notifier.h>
#include <linux/platform_device.h>
#include <linux/poll.h>
#include <linux/rcupdate.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/timer.h>
#include <linux/uaccess.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

#include "psl_test.h"
#include "psl_test_kapi.h"

#define PSL_NCNT (sizeof(struct psl_test_stats) / sizeof(__u32))
#define PSL_CNT(field) (offsetof(struct psl_test_stats, field) / sizeof(__u32))

static atomic_t psl_cnt[PSL_NCNT];

static inline void psl_count(size_t idx)
{
	atomic_inc(&psl_cnt[idx]);
}

static void psl_snapshot(struct psl_test_stats *st)
{
	__u32 *p = (__u32 *)st;
	size_t i;

	for (i = 0; i < PSL_NCNT; i++)
		p[i] = atomic_read(&psl_cnt[i]);
}

struct psl_rcu_obj {
	struct rcu_head rcu;
	struct psl_test_dev *td;
};

struct psl_test_dev {
	struct device *dev;
	struct miscdevice misc;
	struct mutex lock;		/* serialises KICK and the text buffer */

	struct work_struct work;
	struct delayed_work dwork;
	struct timer_list timer;
	struct hrtimer hrtimer;
	struct tasklet_struct tasklet;
	struct irq_work irq_work;
	struct task_struct *thread;
	wait_queue_head_t thread_wq;
	bool thread_kick;
	struct completion done;

	wait_queue_head_t poll_wq;
	unsigned int events;		/* bumped by every completed KICK */

	struct page *fault_page;
	struct page *remap_page;

	char text[128];
	size_t text_len;

	int level;
	struct dentry *debugfs;
};

static struct psl_test_dev *psl_global;	/* only for the debugfs show callback */
static BLOCKING_NOTIFIER_HEAD(psl_chain);

/* ------------------------------------------------------------------ exports for module B */

const char psl_test_a_banner[] = "psl_test_a exported data";
EXPORT_SYMBOL(psl_test_a_banner);

int psl_test_a_add(int a, int b)
{
	return a + b;
}
EXPORT_SYMBOL_GPL(psl_test_a_add);

static int psl_ops_mul(int a, int b)
{
	return a * b;
}

static const char *psl_ops_name(void)
{
	return KBUILD_MODNAME;
}

static void psl_ops_count_peer_call(void)
{
	psl_count(PSL_CNT(peer_fn_ptr));
}

static const struct psl_test_ops psl_ops = {
	.mul = psl_ops_mul,
	.name = psl_ops_name,
	.count_peer_call = psl_ops_count_peer_call,
};

const struct psl_test_ops *psl_test_a_get_ops(void)
{
	return &psl_ops;
}
EXPORT_SYMBOL_GPL(psl_test_a_get_ops);

int psl_test_a_register_notifier(struct notifier_block *nb)
{
	return blocking_notifier_chain_register(&psl_chain, nb);
}
EXPORT_SYMBOL_GPL(psl_test_a_register_notifier);

int psl_test_a_unregister_notifier(struct notifier_block *nb)
{
	return blocking_notifier_chain_unregister(&psl_chain, nb);
}
EXPORT_SYMBOL_GPL(psl_test_a_unregister_notifier);

int psl_test_a_ns_magic(void)
{
	return 0x50534c;	/* "PSL" */
}
EXPORT_SYMBOL_NS_GPL(psl_test_a_ns_magic, PSL_TEST);

/* ------------------------------------------------------------------ deferred-execution chain */

static void psl_rcu_cb(struct rcu_head *head)
{
	struct psl_rcu_obj *obj = container_of(head, struct psl_rcu_obj, rcu);
	struct psl_test_dev *td = obj->td;

	psl_count(PSL_CNT(rcu));
	kfree(obj);
	td->events++;
	wake_up_interruptible(&td->poll_wq);
	complete(&td->done);
}

static void psl_dwork_fn(struct work_struct *work)
{
	struct psl_test_dev *td = container_of(to_delayed_work(work), struct psl_test_dev, dwork);
	struct psl_rcu_obj *obj;

	psl_count(PSL_CNT(delayed_work));
	obj = kzalloc(sizeof(*obj), GFP_KERNEL);
	if (!obj) {
		complete(&td->done);
		return;
	}
	obj->td = td;
	call_rcu(&obj->rcu, psl_rcu_cb);
}

static int psl_thread_fn(void *data)
{
	struct psl_test_dev *td = data;

	while (!kthread_should_stop()) {
		if (wait_event_interruptible(td->thread_wq,
					     td->thread_kick || kthread_should_stop()))
			continue;
		if (kthread_should_stop())
			break;
		td->thread_kick = false;
		psl_count(PSL_CNT(kthread));
		schedule_delayed_work(&td->dwork, 1);
	}
	return 0;
}

static void psl_irq_work_fn(struct irq_work *iw)
{
	struct psl_test_dev *td = container_of(iw, struct psl_test_dev, irq_work);

	psl_count(PSL_CNT(irq_work));
	td->thread_kick = true;
	wake_up_interruptible(&td->thread_wq);
}

static void psl_tasklet_fn(struct tasklet_struct *t)
{
	struct psl_test_dev *td = from_tasklet(td, t, tasklet);

	psl_count(PSL_CNT(tasklet));
	irq_work_queue(&td->irq_work);
}

static enum hrtimer_restart psl_hrtimer_fn(struct hrtimer *hr)
{
	struct psl_test_dev *td = container_of(hr, struct psl_test_dev, hrtimer);

	psl_count(PSL_CNT(hrtimer));
	tasklet_schedule(&td->tasklet);
	return HRTIMER_NORESTART;
}

static void psl_timer_fn(struct timer_list *t)
{
	struct psl_test_dev *td = from_timer(td, t, timer);

	psl_count(PSL_CNT(timer));
	hrtimer_start(&td->hrtimer, ms_to_ktime(2), HRTIMER_MODE_REL);
}

static void psl_work_fn(struct work_struct *work)
{
	struct psl_test_dev *td = container_of(work, struct psl_test_dev, work);

	psl_count(PSL_CNT(work));
	mod_timer(&td->timer, jiffies + 1);
}

static long psl_kick(struct psl_test_dev *td)
{
	long ret = 0;

	mutex_lock(&td->lock);
	reinit_completion(&td->done);
	schedule_work(&td->work);
	if (!wait_for_completion_timeout(&td->done, 5 * HZ))
		ret = -ETIMEDOUT;
	mutex_unlock(&td->lock);
	return ret;
}

/* ------------------------------------------------------------------ module -> kernel indirect calls */

static long psl_call_kernel(struct psl_test_dev *td)
{
	/* 1: a kernel_param_ops method (kernel function, called through a pointer) */
	const struct kernel_param_ops *ops = &param_ops_int;
	int value = 1234;
	struct kernel_param kp = { .name = "psl", .arg = &value };
	char *buf;
	int n;

	buf = (char *)get_zeroed_page(GFP_KERNEL);
	if (!buf)
		return -ENOMEM;
	n = ops->get(buf, &kp);
	if (n <= 0 || strncmp(buf, "1234", 4)) {
		free_page((unsigned long)buf);
		return -EIO;
	}
	psl_count(PSL_CNT(kernel_fn_ptr));
	free_page((unsigned long)buf);

	/* 2: the bus match method of the platform bus */
	if (td->dev->bus && td->dev->bus->match && td->dev->driver) {
		if (td->dev->bus->match(td->dev, td->dev->driver) <= 0)
			return -EIO;
		psl_count(PSL_CNT(kernel_fn_ptr));
	}
	return 0;
}

/* ------------------------------------------------------------------ file operations */

static struct psl_test_dev *psl_from_file(struct file *file)
{
	/* misc_open() stores the miscdevice in file->private_data */
	return container_of(file->private_data, struct psl_test_dev, misc);
}

static int psl_open(struct inode *inode, struct file *file)
{
	psl_count(PSL_CNT(open));
	return 0;
}

static int psl_release(struct inode *inode, struct file *file)
{
	psl_count(PSL_CNT(release));
	return 0;
}

static ssize_t psl_read(struct file *file, char __user *ubuf, size_t len, loff_t *ppos)
{
	struct psl_test_dev *td = psl_from_file(file);
	ssize_t ret;

	psl_count(PSL_CNT(read));
	mutex_lock(&td->lock);
	ret = simple_read_from_buffer(ubuf, len, ppos, td->text, td->text_len);
	mutex_unlock(&td->lock);
	return ret;
}

static ssize_t psl_write(struct file *file, const char __user *ubuf, size_t len, loff_t *ppos)
{
	struct psl_test_dev *td = psl_from_file(file);
	loff_t pos = 0;
	ssize_t ret;

	psl_count(PSL_CNT(write));
	mutex_lock(&td->lock);
	ret = simple_write_to_buffer(td->text, sizeof(td->text) - 1, &pos, ubuf, len);
	if (ret >= 0) {
		td->text_len = ret;
		td->text[ret] = '\0';
		ret = len;
	}
	mutex_unlock(&td->lock);
	return ret;
}

static loff_t psl_llseek(struct file *file, loff_t off, int whence)
{
	psl_count(PSL_CNT(llseek));
	return fixed_size_llseek(file, off, whence, sizeof(((struct psl_test_dev *)0)->text));
}

static __poll_t psl_poll(struct file *file, poll_table *wait)
{
	struct psl_test_dev *td = psl_from_file(file);

	psl_count(PSL_CNT(poll));
	/* poll_wait() calls wait->_qproc: an indirect call from module code into the kernel */
	poll_wait(file, &td->poll_wq, wait);
	return td->events ? (EPOLLIN | EPOLLRDNORM) : 0;
}

static long psl_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct psl_test_dev *td = psl_from_file(file);
	void __user *uarg = (void __user *)arg;

	psl_count(PSL_CNT(ioctl));
	switch (cmd) {
	case PSL_TEST_IOC_ADD: {
		struct psl_test_add add;

		if (copy_from_user(&add, uarg, sizeof(add)))
			return -EFAULT;
		add.sum = psl_test_a_add(add.a, add.b);
		if (copy_to_user(uarg, &add, sizeof(add)))
			return -EFAULT;
		return 0;
	}
	case PSL_TEST_IOC_STATS: {
		struct psl_test_stats st;

		psl_snapshot(&st);
		if (copy_to_user(uarg, &st, sizeof(st)))
			return -EFAULT;
		return 0;
	}
	case PSL_TEST_IOC_KICK:
		return psl_kick(td);
	case PSL_TEST_IOC_CALL_KERNEL:
		return psl_call_kernel(td);
	case PSL_TEST_IOC_NOTIFY: {
		__u32 val;
		int ret;

		if (copy_from_user(&val, uarg, sizeof(val)))
			return -EFAULT;
		ret = blocking_notifier_call_chain(&psl_chain, val, td);
		/* NOTIFY_DONE (0) means nobody is subscribed; module B answers NOTIFY_OK */
		if (ret & NOTIFY_OK)
			psl_count(PSL_CNT(notifier));
		return ret == NOTIFY_DONE ? -ENOENT : notifier_to_errno(ret);
	}
	default:
		return -ENOTTY;
	}
}

static void psl_vm_open(struct vm_area_struct *vma)
{
	psl_count(PSL_CNT(vm_open));
}

static void psl_vm_close(struct vm_area_struct *vma)
{
	psl_count(PSL_CNT(vm_close));
}

static vm_fault_t psl_vm_fault(struct vm_fault *vmf)
{
	struct psl_test_dev *td = vmf->vma->vm_private_data;

	psl_count(PSL_CNT(vm_fault));
	if (vmf->pgoff != PSL_TEST_MMAP_FAULT)
		return VM_FAULT_SIGBUS;
	get_page(td->fault_page);
	vmf->page = td->fault_page;
	return 0;
}

static const struct vm_operations_struct psl_vm_ops = {
	.open = psl_vm_open,
	.close = psl_vm_close,
	.fault = psl_vm_fault,
};

static int psl_mmap(struct file *file, struct vm_area_struct *vma)
{
	struct psl_test_dev *td = psl_from_file(file);

	psl_count(PSL_CNT(mmap));
	if (vma->vm_end - vma->vm_start != PAGE_SIZE)
		return -EINVAL;

	switch (vma->vm_pgoff) {
	case PSL_TEST_MMAP_FAULT:
		vm_flags_set(vma, VM_DONTEXPAND | VM_DONTDUMP);
		vma->vm_private_data = td;
		vma->vm_ops = &psl_vm_ops;
		psl_vm_open(vma);
		return 0;
	case PSL_TEST_MMAP_REMAP:
		return remap_pfn_range(vma, vma->vm_start, page_to_pfn(td->remap_page),
				       PAGE_SIZE, vma->vm_page_prot);
	default:
		return -EINVAL;
	}
}

static const struct file_operations psl_fops = {
	.owner = THIS_MODULE,
	.open = psl_open,
	.release = psl_release,
	.read = psl_read,
	.write = psl_write,
	.llseek = psl_llseek,
	.poll = psl_poll,
	.unlocked_ioctl = psl_ioctl,
	.compat_ioctl = compat_ptr_ioctl,
	.mmap = psl_mmap,
};

/* ------------------------------------------------------------------ sysfs, parameters, debugfs */

static ssize_t level_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct psl_test_dev *td = dev_get_drvdata(dev);

	psl_count(PSL_CNT(sysfs_show));
	return sysfs_emit(buf, "%d\n", td->level);
}

static ssize_t level_store(struct device *dev, struct device_attribute *attr,
			   const char *buf, size_t len)
{
	struct psl_test_dev *td = dev_get_drvdata(dev);
	int ret;

	psl_count(PSL_CNT(sysfs_store));
	ret = kstrtoint(buf, 0, &td->level);
	return ret ? ret : len;
}
static DEVICE_ATTR_RW(level);

static struct attribute *psl_attrs[] = {
	&dev_attr_level.attr,
	NULL
};
ATTRIBUTE_GROUPS(psl);

static int psl_verbose;

static int psl_param_set(const char *val, const struct kernel_param *kp)
{
	psl_count(PSL_CNT(param_set));
	return param_set_int(val, kp);
}

static int psl_param_get(char *buf, const struct kernel_param *kp)
{
	psl_count(PSL_CNT(param_get));
	return param_get_int(buf, kp);
}

static const struct kernel_param_ops psl_param_ops = {
	.set = psl_param_set,
	.get = psl_param_get,
};
module_param_cb(verbose, &psl_param_ops, &psl_verbose, 0644);
MODULE_PARM_DESC(verbose, "test parameter with custom set/get callbacks");

static int psl_stats_show(struct seq_file *s, void *unused)
{
	static const char * const names[] = {
		"open", "release", "read", "write", "ioctl", "mmap", "poll", "llseek",
		"vm_open", "vm_close", "vm_fault", "probe", "remove", "work", "delayed_work",
		"timer", "hrtimer", "kthread", "tasklet", "irq_work", "rcu", "notifier",
		"sysfs_show", "sysfs_store", "param_set", "param_get", "debugfs_show",
		"kernel_fn_ptr", "peer_fn_ptr",
	};
	struct psl_test_stats st;
	const __u32 *p = (const __u32 *)&st;
	size_t i;

	psl_count(PSL_CNT(debugfs_show));
	psl_snapshot(&st);
	for (i = 0; i < ARRAY_SIZE(names); i++)
		seq_printf(s, "%s %u\n", names[i], p[i]);
	if (psl_global)
		seq_printf(s, "level %d events %u\n", psl_global->level, psl_global->events);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_stats);

/* ------------------------------------------------------------------ platform driver */

static int psl_probe(struct platform_device *pdev)
{
	struct psl_test_dev *td;
	int ret;

	psl_count(PSL_CNT(probe));
	td = devm_kzalloc(&pdev->dev, sizeof(*td), GFP_KERNEL);
	if (!td)
		return -ENOMEM;
	td->dev = &pdev->dev;
	mutex_init(&td->lock);
	init_completion(&td->done);
	init_waitqueue_head(&td->thread_wq);
	init_waitqueue_head(&td->poll_wq);
	INIT_WORK(&td->work, psl_work_fn);
	INIT_DELAYED_WORK(&td->dwork, psl_dwork_fn);
	timer_setup(&td->timer, psl_timer_fn, 0);
	hrtimer_init(&td->hrtimer, CLOCK_MONOTONIC, HRTIMER_MODE_REL);
	td->hrtimer.function = psl_hrtimer_fn;
	tasklet_setup(&td->tasklet, psl_tasklet_fn);
	init_irq_work(&td->irq_work, psl_irq_work_fn);
	td->text_len = scnprintf(td->text, sizeof(td->text), "hello from %s\n", KBUILD_MODNAME);

	td->fault_page = alloc_page(GFP_KERNEL | __GFP_ZERO);
	td->remap_page = alloc_page(GFP_KERNEL | __GFP_ZERO);
	if (!td->fault_page || !td->remap_page) {
		ret = -ENOMEM;
		goto err_pages;
	}
	strscpy(page_address(td->fault_page), PSL_TEST_PAGE_MAGIC "-fault", PAGE_SIZE);
	strscpy(page_address(td->remap_page), PSL_TEST_PAGE_MAGIC "-remap", PAGE_SIZE);

	td->thread = kthread_run(psl_thread_fn, td, "psl_test");
	if (IS_ERR(td->thread)) {
		ret = PTR_ERR(td->thread);
		goto err_pages;
	}

	platform_set_drvdata(pdev, td);
	td->misc.minor = MISC_DYNAMIC_MINOR;
	td->misc.name = PSL_TEST_DEVNAME;
	td->misc.fops = &psl_fops;
	td->misc.parent = &pdev->dev;
	ret = misc_register(&td->misc);
	if (ret)
		goto err_thread;

	td->debugfs = debugfs_create_dir("psl_test", NULL);
	debugfs_create_file("stats", 0444, td->debugfs, td, &psl_stats_fops);
	psl_global = td;
	dev_info(&pdev->dev, "probed, misc minor %d\n", td->misc.minor);
	return 0;

err_thread:
	kthread_stop(td->thread);
err_pages:
	if (td->fault_page)
		__free_page(td->fault_page);
	if (td->remap_page)
		__free_page(td->remap_page);
	return ret;
}

static void psl_remove(struct platform_device *pdev)
{
	struct psl_test_dev *td = platform_get_drvdata(pdev);

	psl_count(PSL_CNT(remove));
	psl_global = NULL;
	debugfs_remove_recursive(td->debugfs);
	misc_deregister(&td->misc);
	cancel_work_sync(&td->work);
	del_timer_sync(&td->timer);
	hrtimer_cancel(&td->hrtimer);
	tasklet_kill(&td->tasklet);
	irq_work_sync(&td->irq_work);
	kthread_stop(td->thread);
	cancel_delayed_work_sync(&td->dwork);
	rcu_barrier();
	__free_page(td->fault_page);
	__free_page(td->remap_page);
	dev_info(&pdev->dev, "removed\n");
}

static struct platform_driver psl_driver = {
	.probe = psl_probe,
	.remove = psl_remove,
	.driver = {
		.name = "psl-test",
		.dev_groups = psl_groups,
	},
};

static int __init psl_test_a_init(void)
{
	pr_info("init (struct module is %zu bytes here)\n", sizeof(struct module));
	return platform_driver_register(&psl_driver);
}

static void __exit psl_test_a_exit(void)
{
	platform_driver_unregister(&psl_driver);
	pr_info("exit\n");
}

module_init(psl_test_a_init);
module_exit(psl_test_a_exit);

MODULE_DESCRIPTION("Out-of-tree module build smoke test, module A (provider)");
MODULE_LICENSE("GPL");
