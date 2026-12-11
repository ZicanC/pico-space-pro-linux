// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_copro_als - B8: processed ambient light / flicker results of the
 * Vivian coprocessor for user space: misc device /dev/copro_als.
 *
 * Specification (clean room): docs/b8-sensor-spec.md 1.5, 1.6, 2.8, 2.9 and
 * section 3 (user-visible ABI); design, module split and the deliberate
 * differences to the stock module: docs/b8-driver.md.
 *
 * One opener at a time. open() sets up a session of its own with the
 * sensor service (the "flick" channel and the queue named in the reply)
 * and starts the reader; close() stops the reader and tears the session
 * down. The ring (50 slots of 4992 bytes) exists for the lifetime of the
 * driver: its write position carries over from one opener to the next, so a
 * reader samples the position right after open(). Only types 13 and 14 can
 * be configured here and only they are put into the ring. The reader takes
 * one element per period of about 6 ms once a configuration was accepted.
 *
 * Ring, session and link helpers come from psl_copro_sensor.ko
 * (include/psl_sensor.h). The driver binds to a platform device the module
 * creates itself.
 *
 * Locking: als->lock (session, state; held across the RPCs) -> session
 * data_lock (queue handle). The reader is the only writer of the ring.
 */

#include <linux/err.h>
#include <linux/fs.h>
#include <linux/hrtimer.h>
#include <linux/kthread.h>
#include <linux/ktime.h>
#include <linux/miscdevice.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_device.h>
#include <linux/sched.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/unaligned.h>

#include "psl_compat.h"
#include "psl_sensor.h"

#define PSL_ALS_RING_ELEMS	50
#define PSL_ALS_PERIOD_US	6200	/* reader: one element per period */

/**
 * struct psl_als - driver state
 * @dev:	platform device
 * @misc:	/dev/copro_als
 * @lock:	@busy, @thread, @has_cfg, @last_cfg, the session
 * @sess:	session with the sensor service
 * @link:	domain online / offline handling
 * @ring:	the ring, from probe to remove
 * @busy:	the device is open
 * @configured:	a configuration was accepted in this session: the reader runs
 * @has_cfg:	@last_cfg is valid
 * @last_cfg:	last accepted configuration, sent again after a link cycle
 * @thread:	reader, while the device is open
 * @elem:	the reader's element buffer (PSL_SNS_ALS_EVT_SIZE bytes)
 */
struct psl_als {
	struct device *dev;
	struct miscdevice misc;
	struct mutex lock;		/* session and state, see above */
	struct psl_sns_session sess;
	struct psl_sns_link link;
	struct psl_sns_ring *ring;
	bool busy;
	bool configured;
	bool has_cfg;
	struct psl_sns_config last_cfg;
	struct task_struct *thread;
	u8 *elem;
};

static const struct psl_sns_chan_cfg psl_als_chan = {
	.flick = true,
	.is_ap = 1,
	.is_ddr = 1,
	.e_sz = PSL_SNS_ALS_EVT_SIZE,
	.strict_client_id = true,
	.lq_e_sz = 0,
	.lq_e_sz_max = PSL_SNS_ALS_EVT_SIZE,
	.lq_retry_min_us = 2000,
	.lq_retry_max_us = 3000,
};

/* open(): errno of a failed session start (spec 3.1) */
static const int psl_als_start_errno[] = {
	[PSL_SNS_START_OK] = 0,
	[PSL_SNS_START_NO_SERVICE] = -EINVAL,
	[PSL_SNS_START_RPC] = -EIO,
	[PSL_SNS_START_NO_QUEUE_NAME] = -EINVAL,
	[PSL_SNS_START_CLIENT_ID] = -EINVAL,
	[PSL_SNS_START_QUEUE] = -EACCES,
	[PSL_SNS_START_ELEM_SIZE] = -EACCES,
};

/* CONFIG parameters of a user configuration sent through this node (spec 3.2) */
static void psl_als_params(const struct psl_sns_config *cfg, u32 p[4])
{
	memset(p, 0, 4 * sizeof(*p));
	if (cfg->type == PSL_SNS_TYPE_ALS) {
		p[0] = cfg->q[0];
		p[1] = cfg->q[1];
		p[2] = cfg->q[2];
	} else {
		p[0] = cfg->q[3];
	}
}

static bool psl_als_running(const struct psl_als *als)
{
	return READ_ONCE(als->configured) && !psl_sns_link_down(&als->link);
}

static int psl_als_thread(void *data)
{
	struct psl_als *als = data;
	ktime_t sleep;
	u32 type;

	sched_set_fifo(current);
	for (;;) {
		set_current_state(TASK_IDLE);
		if (kthread_should_stop())
			break;
		if (!psl_als_running(als)) {
			schedule();
			continue;
		}
		__set_current_state(TASK_RUNNING);

		/* a shorter queue slot leaves the rest of the element zero */
		memset(als->elem, 0, PSL_SNS_ALS_EVT_SIZE);
		if (psl_sns_session_read(&als->sess, als->elem,
					 PSL_SNS_ALS_EVT_SIZE) > 0) {
			type = get_unaligned_le32(als->elem + PSL_SNS_EVT_TYPE_OFF);
			if (type == PSL_SNS_TYPE_ALS || type == PSL_SNS_TYPE_FLICKER)
				psl_sns_ring_push(als->ring, als->elem);
			else
				dev_dbg_ratelimited(als->dev,
						    "event of type %u dropped\n",
						    type);
		}

		/* one element per period, whether or not there was one */
		sleep = ns_to_ktime((u64)PSL_ALS_PERIOD_US * NSEC_PER_USEC);
		set_current_state(TASK_IDLE);
		if (!kthread_should_stop())
			schedule_hrtimeout(&sleep, HRTIMER_MODE_REL);
	}
	__set_current_state(TASK_RUNNING);
	return 0;
}

/* ------------------------------------------------------- file operations */

static int psl_als_open(struct inode *inode, struct file *file)
{
	struct psl_als *als = container_of(file->private_data, struct psl_als,
					   misc);
	enum psl_sns_start_res res;
	struct task_struct *thread;
	int ret;

	if (mutex_lock_interruptible(&als->lock))
		return -EINTR;
	if (als->busy) {
		ret = -EBUSY;
		goto unlock;
	}
	WRITE_ONCE(als->configured, false);
	als->has_cfg = false;
	res = psl_sns_session_start(&als->sess);
	ret = psl_als_start_errno[res];
	if (ret)
		goto unlock;

	thread = kthread_run(psl_als_thread, als, "psl_als_reader");
	if (IS_ERR(thread)) {
		psl_sns_session_stop(&als->sess);
		ret = PTR_ERR(thread);
		goto unlock;
	}
	als->thread = thread;
	als->busy = true;
	file->private_data = als;
unlock:
	mutex_unlock(&als->lock);
	return ret;
}

static int psl_als_release(struct inode *inode, struct file *file)
{
	struct psl_als *als = file->private_data;

	mutex_lock(&als->lock);
	WRITE_ONCE(als->configured, false);
	kthread_stop(als->thread);
	als->thread = NULL;
	psl_sns_session_stop(&als->sess);
	als->busy = false;
	mutex_unlock(&als->lock);
	return 0;
}

static long psl_als_config(struct psl_als *als, void __user *uarg)
{
	struct psl_sns_config cfg;
	u32 p[4];
	long ret;

	if (copy_from_user(&cfg, uarg, sizeof(cfg)))
		return -EFAULT;
	if (cfg.type != PSL_SNS_TYPE_ALS && cfg.type != PSL_SNS_TYPE_FLICKER)
		return -EINVAL;
	if (mutex_lock_interruptible(&als->lock))
		return -EINTR;
	if (!psl_sns_session_active(&als->sess)) {
		ret = -EINVAL;
		goto unlock;
	}
	psl_als_params(&cfg, p);
	/* a missing reply is reported with the error of the RPC layer */
	ret = psl_sns_session_config(&als->sess, cfg.type, cfg.rate, p);
	if (ret)
		goto unlock;
	als->last_cfg = cfg;
	als->has_cfg = true;
	WRITE_ONCE(als->configured, true);
	wake_up_process(als->thread);
unlock:
	mutex_unlock(&als->lock);
	return ret;
}

static long psl_als_ioctl(struct file *file, unsigned int cmd,
			  unsigned long arg)
{
	struct psl_als *als = file->private_data;
	void __user *uarg = (void __user *)arg;
	struct psl_sns_ring_info info;

	switch (cmd) {
	case PSL_SNS_IOC_GET_RING:
		psl_sns_ring_info(als->ring, &info);
		if (copy_to_user(uarg, &info, sizeof(info)))
			return -EFAULT;
		return 0;
	case PSL_SNS_IOC_CONFIG:
		return psl_als_config(als, uarg);
	default:
		return -EINVAL;
	}
}

static int psl_als_mmap(struct file *file, struct vm_area_struct *vma)
{
	struct psl_als *als = file->private_data;

	return psl_sns_ring_mmap(als->ring, vma);
}

/* no read, write, poll, llseek or compat_ioctl: part of the ABI (spec 3.1) */
static const struct file_operations psl_als_fops = {
	.owner = THIS_MODULE,
	.open = psl_als_open,
	.release = psl_als_release,
	.unlocked_ioctl = psl_als_ioctl,
	.mmap = psl_als_mmap,
};

/* ----------------------------------------------------------- link events */

static void psl_als_link_down(void *priv)
{
	struct psl_als *als = priv;

	mutex_lock(&als->lock);
	psl_sns_session_drop(&als->sess);
	mutex_unlock(&als->lock);
}

/* The domain is back: set the session up again and repeat the last configuration. */
static int psl_als_link_up(void *priv)
{
	struct psl_als *als = priv;
	int ret = 0;
	u32 p[4];

	mutex_lock(&als->lock);
	if (!als->busy || !als->has_cfg || psl_sns_session_active(&als->sess))
		goto unlock;

	if (psl_sns_session_start(&als->sess) != PSL_SNS_START_OK) {
		ret = -EAGAIN;
		goto unlock;
	}
	psl_als_params(&als->last_cfg, p);
	if (psl_sns_session_config(&als->sess, als->last_cfg.type,
				   als->last_cfg.rate, p)) {
		psl_sns_session_stop(&als->sess);
		ret = -EAGAIN;
		goto unlock;
	}
	wake_up_process(als->thread);
unlock:
	mutex_unlock(&als->lock);
	return ret;
}

static const struct psl_sns_link_ops psl_als_link_ops = {
	.down = psl_als_link_down,
	.up = psl_als_link_up,
};

/* ------------------------------------------------------- platform driver */

static int psl_als_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct psl_als *als;
	int ret;

	als = devm_kzalloc(dev, sizeof(*als), GFP_KERNEL);
	if (!als)
		return -ENOMEM;
	als->elem = devm_kzalloc(dev, PSL_SNS_ALS_EVT_SIZE, GFP_KERNEL);
	if (!als->elem)
		return -ENOMEM;
	als->dev = dev;
	mutex_init(&als->lock);
	psl_sns_session_init(&als->sess, dev, &psl_als_chan);
	platform_set_drvdata(pdev, als);

	als->ring = psl_sns_ring_alloc(PSL_SNS_ALS_EVT_SIZE, PSL_ALS_RING_ELEMS);
	if (!als->ring)
		return -ENOMEM;

	ret = psl_sns_link_init(&als->link, &psl_als_link_ops, als);
	if (ret)
		goto err_ring;

	als->misc.minor = MISC_DYNAMIC_MINOR;
	als->misc.name = "copro_als";
	als->misc.fops = &psl_als_fops;
	als->misc.parent = dev;
	ret = misc_register(&als->misc);
	if (ret) {
		dev_err(dev, "cannot register /dev/%s: %d\n", als->misc.name, ret);
		goto err_link;
	}
	dev_dbg(dev, "ALS node ready (%s target)\n", PSL_TARGET_NAME);
	return 0;

err_link:
	psl_sns_link_exit(&als->link);
err_ring:
	psl_sns_ring_free(als->ring);
	return ret;
}

static void psl_als_remove(struct platform_device *pdev)
{
	struct psl_als *als = platform_get_drvdata(pdev);

	/* the device is not open: the module is going (no manual unbind) */
	misc_deregister(&als->misc);
	psl_sns_link_exit(&als->link);
	psl_sns_session_drop(&als->sess);
	psl_sns_ring_free(als->ring);
}

static struct platform_driver psl_als_driver = {
	.probe = psl_als_probe,
	.remove = psl_als_remove,
	.driver = {
		.name = KBUILD_MODNAME,
		/* an open file references the driver data */
		.suppress_bind_attrs = true,
	},
};

static struct platform_device *psl_als_pdev;

static int __init psl_als_init(void)
{
	int ret;

	ret = platform_driver_register(&psl_als_driver);
	if (ret)
		return ret;
	psl_als_pdev = platform_device_register_simple(KBUILD_MODNAME,
						       PLATFORM_DEVID_NONE,
						       NULL, 0);
	if (IS_ERR(psl_als_pdev)) {
		platform_driver_unregister(&psl_als_driver);
		return PTR_ERR(psl_als_pdev);
	}
	return 0;
}
module_init(psl_als_init);

static void __exit psl_als_exit(void)
{
	platform_device_unregister(psl_als_pdev);
	platform_driver_unregister(&psl_als_driver);
}
module_exit(psl_als_exit);

MODULE_DESCRIPTION("Vivian ALS / flicker result device (clean-room, stage B)");
MODULE_LICENSE("GPL");
