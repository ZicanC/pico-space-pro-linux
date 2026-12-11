// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_copro_sensor - B8: sensor events of the Vivian coprocessor for user
 * space: misc devices /dev/copro_sensor, /dev/copro_ctrl and
 * /dev/copro_tracker.
 *
 * Specification (clean room): docs/b8-sensor-spec.md 1.5-1.7, 2.8, 2.9 and
 * section 3 (user-visible ABI); design, module split and the deliberate
 * differences to the stock modules: docs/b8-driver.md.
 *
 * The three nodes share one session with the remote sensor service and one
 * reader thread. The first open of any node sets the session up (name
 * lookup, OPEN_CHANNEL, the queue named in its reply), the last close tears
 * it down (CONFIG "all off", CLOSE_CHANNEL). Every open gets a fresh ring
 * that becomes the node's current one; mmap() maps the current ring. The
 * ioctls configure a sensor type (any type through any node) and the poll
 * interval of the reader. The reader starts to drain the queue after the
 * first successful configuration of a routed type and sorts the events
 * into the rings by type:
 *
 *   1, 2, 3, 10, 11, 12 -> copro_sensor     6 -> copro_ctrl
 *   7                   -> copro_tracker    anything else is dropped
 *
 * The devices exist from probe on, whatever the state of the link. The
 * driver binds to a platform device the module creates itself: the path
 * needs no resources, only the LiteRPC and LiteQueue kernel APIs.
 *
 * Locking: hub->lock (session, client count, configuration; held across the
 * RPCs) -> hub->ring_lock (current rings and the reader's sequence
 * tracking) and hub->lock -> session data_lock (queue handle). The reader
 * takes the latter two only, one at a time.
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

#define PSL_SNS_MAX_CLIENTS	5	/* open files, all three nodes together */
#define PSL_SNS_RING_ELEMS	400
#define PSL_SNS_POLL_US		1000	/* default sleep of the reader when idle */
#define PSL_SNS_POLL_SLACK_US	200

/* event fields of the sequence tracking (spec 2.7 A, B) */
#define PSL_SNS_EVT_SEQ_OFF	0x30	/* types 1, 2: u64 sample counter */
#define PSL_SNS_EVT_HAND_OFF	0x18	/* type 6: 1 left, 2 right */
#define PSL_SNS_EVT_FRAME_OFF	0x28	/* type 6: u8 frame counter */

enum psl_sns_node_id {
	PSL_SNS_NODE_SENSOR,
	PSL_SNS_NODE_CTRL,
	PSL_SNS_NODE_TRACKER,
	PSL_SNS_NR_NODES
};

static const char * const psl_sns_node_names[PSL_SNS_NR_NODES] = {
	[PSL_SNS_NODE_SENSOR] = "copro_sensor",
	[PSL_SNS_NODE_CTRL] = "copro_ctrl",
	[PSL_SNS_NODE_TRACKER] = "copro_tracker",
};

struct psl_sns_hub;

/**
 * struct psl_sns_node - one device node
 * @misc:	its misc device
 * @hub:	the hub
 * @ring:	current ring (of the latest open) or NULL (@hub->ring_lock)
 * @has_cfg:	@last_cfg is valid (@hub->lock)
 * @last_cfg:	last accepted configuration of a type that belongs to this
 *		node, sent again after a link cycle
 */
struct psl_sns_node {
	struct miscdevice misc;
	struct psl_sns_hub *hub;
	struct psl_sns_ring *ring;
	bool has_cfg;
	struct psl_sns_config last_cfg;
};

/**
 * struct psl_sns_file - one open file
 * @node:	its node
 * @ring:	the ring allocated for it
 */
struct psl_sns_file {
	struct psl_sns_node *node;
	struct psl_sns_ring *ring;
};

/**
 * struct psl_sns_hub - driver state
 * @dev:	platform device
 * @lock:	session, @clients, configuration state
 * @sess:	session with the sensor service
 * @link:	domain online / offline handling
 * @nodes:	the three device nodes
 * @clients:	open files
 * @configured:	a routed type was configured in this session: the reader runs
 * @poll_us:	reader sleep when the queue is empty
 * @thread:	reader
 * @ring_lock:	@nodes[].ring, @last_seq, @last_frame
 * @last_seq:	last sample counter of types 1 and 2 (0: none yet)
 * @last_frame:	last frame counter of type 6, left and right
 * @lost:	gaps seen in those counters
 * @elem:	the reader's element buffer
 */
struct psl_sns_hub {
	struct device *dev;
	struct mutex lock;		/* session, clients, configuration */
	struct psl_sns_session sess;
	struct psl_sns_link link;
	struct psl_sns_node nodes[PSL_SNS_NR_NODES];
	unsigned int clients;
	bool configured;
	u32 poll_us;
	struct task_struct *thread;
	struct mutex ring_lock;		/* current rings, sequence tracking */
	u32 last_seq[2];
	u8 last_frame[2];
	u64 lost;
	u8 elem[PSL_SNS_EVT_SLOT];
};

static const struct psl_sns_chan_cfg psl_sns_hub_chan = {
	.flick = false,
	.is_ap = 0,
	.is_ddr = 0,
	.e_sz = PSL_SNS_EVT_SLOT,
	.strict_client_id = false,
	.lq_e_sz = PSL_SNS_EVT_SLOT,
	.lq_e_sz_max = PSL_SNS_EVT_SLOT,
	.lq_retry_min_us = 5000,
	.lq_retry_max_us = 7000,
};

/* open(): errno of a failed session start (spec 3.1) */
static const int psl_sns_hub_start_errno[] = {
	[PSL_SNS_START_OK] = 0,
	[PSL_SNS_START_NO_SERVICE] = -EPERM,
	[PSL_SNS_START_RPC] = -EINVAL,
	[PSL_SNS_START_NO_QUEUE_NAME] = -EINVAL,
	[PSL_SNS_START_CLIENT_ID] = -EINVAL,
	[PSL_SNS_START_QUEUE] = -EINVAL,
	[PSL_SNS_START_ELEM_SIZE] = -EPROTO,
};

/* Node whose ring gets events of type, or NULL: not routed. */
static struct psl_sns_node *psl_sns_hub_route(struct psl_sns_hub *hub, u32 type)
{
	switch (type) {
	case PSL_SNS_TYPE_ACCEL:
	case PSL_SNS_TYPE_GYRO:
	case PSL_SNS_TYPE_MAG:
	case PSL_SNS_TYPE_KBD_IMU:
	case PSL_SNS_TYPE_ALS_RAW:
	case PSL_SNS_TYPE_FLICKER_RAW:
		return &hub->nodes[PSL_SNS_NODE_SENSOR];
	case PSL_SNS_TYPE_CTRL_IMU:
		return &hub->nodes[PSL_SNS_NODE_CTRL];
	case PSL_SNS_TYPE_TRACKER_IMU:
		return &hub->nodes[PSL_SNS_NODE_TRACKER];
	default:
		return NULL;
	}
}

/*
 * Node that remembers a configuration of type, or NULL. These are also the
 * types whose configuration starts the reader: the tracker node owns 8 and 9
 * here although their events are not routed.
 */
static struct psl_sns_node *psl_sns_hub_cfg_node(struct psl_sns_hub *hub,
						 u32 type)
{
	if (type > PSL_SNS_TYPE_TRACKER_IMU && type <= PSL_SNS_TYPE_TRACKER_LAST)
		return &hub->nodes[PSL_SNS_NODE_TRACKER];
	return psl_sns_hub_route(hub, type);
}

/* CONFIG parameters of a user configuration sent through these nodes (spec 3.2) */
static void psl_sns_hub_params(const struct psl_sns_config *cfg, u32 p[4])
{
	memset(p, 0, 4 * sizeof(*p));
	switch (cfg->type) {
	case PSL_SNS_TYPE_ALS_RAW:
		p[0] = cfg->q[0];
		p[1] = cfg->q[1];
		p[2] = cfg->q[2];
		break;
	case PSL_SNS_TYPE_FLICKER_RAW:
		p[0] = cfg->q[3];
		break;
	default:
		break;
	}
}

/* ---------------------------------------------------------------- reader */

/* Gaps in the producers' counters: diagnostics only. ring_lock held. */
static void psl_sns_hub_track(struct psl_sns_hub *hub, u32 type, const u8 *evt)
{
	unsigned int i;
	u32 seq;
	u8 frame;

	switch (type) {
	case PSL_SNS_TYPE_ACCEL:
	case PSL_SNS_TYPE_GYRO:
		i = type - PSL_SNS_TYPE_ACCEL;
		seq = get_unaligned_le32(evt + PSL_SNS_EVT_SEQ_OFF);
		if (hub->last_seq[i] && (s32)(seq - hub->last_seq[i]) >= 2) {
			hub->lost++;
			dev_warn_ratelimited(hub->dev,
					     "type %u: sample %u follows %u\n",
					     type, seq, hub->last_seq[i]);
		}
		hub->last_seq[i] = seq;
		break;
	case PSL_SNS_TYPE_CTRL_IMU:
		i = evt[PSL_SNS_EVT_HAND_OFF] - 1;
		if (i >= ARRAY_SIZE(hub->last_frame))
			break;
		frame = evt[PSL_SNS_EVT_FRAME_OFF];
		if ((u8)(frame - hub->last_frame[i]) > 1) {
			hub->lost++;
			dev_warn_ratelimited(hub->dev,
					     "controller %u: frame %u follows %u\n",
					     i + 1, frame, hub->last_frame[i]);
		}
		hub->last_frame[i] = frame;
		break;
	default:
		break;
	}
}

static void psl_sns_hub_dispatch(struct psl_sns_hub *hub, const u8 *evt)
{
	u32 type = get_unaligned_le32(evt + PSL_SNS_EVT_TYPE_OFF);
	struct psl_sns_node *node = psl_sns_hub_route(hub, type);

	if (!node) {
		dev_dbg_ratelimited(hub->dev, "event of type %u dropped\n", type);
		return;
	}
	mutex_lock(&hub->ring_lock);
	psl_sns_hub_track(hub, type, evt);
	if (node->ring)
		psl_sns_ring_push(node->ring, evt);	/* the first 152 bytes */
	mutex_unlock(&hub->ring_lock);
}

static bool psl_sns_hub_running(const struct psl_sns_hub *hub)
{
	return READ_ONCE(hub->configured) && !psl_sns_link_down(&hub->link);
}

static int psl_sns_hub_thread(void *data)
{
	struct psl_sns_hub *hub = data;
	ktime_t sleep;

	sched_set_fifo(current);
	for (;;) {
		set_current_state(TASK_IDLE);
		if (kthread_should_stop())
			break;
		if (!psl_sns_hub_running(hub)) {
			schedule();
			continue;
		}
		__set_current_state(TASK_RUNNING);

		/* one element at a time until the queue is empty */
		while (!kthread_should_stop() &&
		       psl_sns_session_read(&hub->sess, hub->elem,
					    sizeof(hub->elem)) > 0)
			psl_sns_hub_dispatch(hub, hub->elem);

		sleep = ns_to_ktime(((u64)READ_ONCE(hub->poll_us) +
				     PSL_SNS_POLL_SLACK_US) * NSEC_PER_USEC);
		set_current_state(TASK_IDLE);
		if (!kthread_should_stop())
			schedule_hrtimeout(&sleep, HRTIMER_MODE_REL);
	}
	__set_current_state(TASK_RUNNING);
	return 0;
}

/* ------------------------------------------------------- file operations */

static int psl_sns_hub_open(struct inode *inode, struct file *file)
{
	struct psl_sns_node *node = container_of(file->private_data,
						 struct psl_sns_node, misc);
	struct psl_sns_hub *hub = node->hub;
	enum psl_sns_start_res res;
	struct psl_sns_file *pf;
	unsigned int i;
	int ret;

	pf = kzalloc(sizeof(*pf), GFP_KERNEL);
	if (!pf)
		return -ENOMEM;
	pf->node = node;
	pf->ring = psl_sns_ring_alloc(PSL_SNS_EVT_SIZE, PSL_SNS_RING_ELEMS);
	if (!pf->ring) {
		ret = -ENOMEM;
		goto err_free;
	}

	if (mutex_lock_interruptible(&hub->lock)) {
		ret = -EINTR;
		goto err_free;
	}
	if (hub->clients >= PSL_SNS_MAX_CLIENTS) {
		ret = -EBUSY;
		goto err_unlock;
	}
	if (!hub->clients) {
		/* first client: a new session, nothing configured yet */
		WRITE_ONCE(hub->configured, false);
		for (i = 0; i < PSL_SNS_NR_NODES; i++)
			hub->nodes[i].has_cfg = false;
		res = psl_sns_session_start(&hub->sess);
		ret = psl_sns_hub_start_errno[res];
		if (ret)
			goto err_unlock;
	}
	hub->clients++;

	mutex_lock(&hub->ring_lock);
	node->ring = pf->ring;
	if (node == &hub->nodes[PSL_SNS_NODE_SENSOR])
		memset(hub->last_seq, 0, sizeof(hub->last_seq));
	else if (node == &hub->nodes[PSL_SNS_NODE_CTRL])
		memset(hub->last_frame, 0, sizeof(hub->last_frame));
	mutex_unlock(&hub->ring_lock);
	mutex_unlock(&hub->lock);

	file->private_data = pf;
	return 0;

err_unlock:
	mutex_unlock(&hub->lock);
err_free:
	psl_sns_ring_free(pf->ring);
	kfree(pf);
	return ret;
}

static int psl_sns_hub_release(struct inode *inode, struct file *file)
{
	struct psl_sns_file *pf = file->private_data;
	struct psl_sns_node *node = pf->node;
	struct psl_sns_hub *hub = node->hub;

	mutex_lock(&hub->lock);
	if (!--hub->clients) {
		/* last client: all sensors off, channel closed */
		WRITE_ONCE(hub->configured, false);
		psl_sns_session_stop(&hub->sess);
	}
	mutex_lock(&hub->ring_lock);
	if (node->ring == pf->ring)
		node->ring = NULL;
	mutex_unlock(&hub->ring_lock);
	mutex_unlock(&hub->lock);

	psl_sns_ring_free(pf->ring);
	kfree(pf);
	return 0;
}

static long psl_sns_hub_config(struct psl_sns_hub *hub, void __user *uarg)
{
	struct psl_sns_config cfg;
	struct psl_sns_node *node;
	u32 p[4];
	long ret = 0;

	if (copy_from_user(&cfg, uarg, sizeof(cfg)))
		return -EFAULT;
	if (mutex_lock_interruptible(&hub->lock))
		return -EINTR;
	if (!psl_sns_session_active(&hub->sess)) {
		ret = -EINVAL;
		goto unlock;
	}
	psl_sns_hub_params(&cfg, p);
	if (psl_sns_session_config(&hub->sess, cfg.type, cfg.rate, p)) {
		ret = -EPERM;
		goto unlock;
	}
	/* any type through any node; a routed one opens the gate of the reader */
	node = psl_sns_hub_cfg_node(hub, cfg.type);
	if (node) {
		node->last_cfg = cfg;
		node->has_cfg = true;
		WRITE_ONCE(hub->configured, true);
		wake_up_process(hub->thread);
	}
unlock:
	mutex_unlock(&hub->lock);
	return ret;
}

static long psl_sns_hub_ioctl(struct file *file, unsigned int cmd,
			      unsigned long arg)
{
	struct psl_sns_file *pf = file->private_data;
	struct psl_sns_hub *hub = pf->node->hub;
	void __user *uarg = (void __user *)arg;
	u32 us;

	switch (cmd) {
	case PSL_SNS_IOC_CONFIG:
		return psl_sns_hub_config(hub, uarg);
	case PSL_SNS_IOC_SET_POLL_US:
		if (get_user(us, (u32 __user *)uarg))
			return -EFAULT;
		WRITE_ONCE(hub->poll_us, us);	/* one value for all nodes */
		return 0;
	default:
		return -EINVAL;
	}
}

static int psl_sns_hub_mmap(struct file *file, struct vm_area_struct *vma)
{
	struct psl_sns_file *pf = file->private_data;
	struct psl_sns_node *node = pf->node;
	int ret = -EINVAL;

	mutex_lock(&node->hub->ring_lock);
	if (node->ring)
		ret = psl_sns_ring_mmap(node->ring, vma);
	mutex_unlock(&node->hub->ring_lock);
	return ret;
}

/* no read, write, poll, llseek or compat_ioctl: part of the ABI (spec 3.1) */
static const struct file_operations psl_sns_hub_fops = {
	.owner = THIS_MODULE,
	.open = psl_sns_hub_open,
	.release = psl_sns_hub_release,
	.unlocked_ioctl = psl_sns_hub_ioctl,
	.mmap = psl_sns_hub_mmap,
};

/* ----------------------------------------------------------- link events */

static void psl_sns_hub_link_down(void *priv)
{
	struct psl_sns_hub *hub = priv;

	/* files and rings stay; configuration fails until the session is back */
	mutex_lock(&hub->lock);
	psl_sns_session_drop(&hub->sess);
	mutex_unlock(&hub->lock);
}

/*
 * The domain is back: with clients and at least one remembered
 * configuration, set the session up again and send each node's last
 * configuration. Without, nothing happens (the session then stays away
 * until the last client is gone).
 */
static int psl_sns_hub_link_up(void *priv)
{
	struct psl_sns_hub *hub = priv;
	struct psl_sns_node *node;
	bool has_cfg = false;
	unsigned int i;
	int ret = 0;
	u32 p[4];

	mutex_lock(&hub->lock);
	for (i = 0; i < PSL_SNS_NR_NODES; i++)
		has_cfg |= hub->nodes[i].has_cfg;
	if (!hub->clients || !has_cfg || psl_sns_session_active(&hub->sess))
		goto unlock;

	if (psl_sns_session_start(&hub->sess) != PSL_SNS_START_OK) {
		ret = -EAGAIN;
		goto unlock;
	}
	for (i = 0; i < PSL_SNS_NR_NODES; i++) {
		node = &hub->nodes[i];
		if (!node->has_cfg)
			continue;
		psl_sns_hub_params(&node->last_cfg, p);
		if (psl_sns_session_config(&hub->sess, node->last_cfg.type,
					   node->last_cfg.rate, p)) {
			psl_sns_session_stop(&hub->sess);
			ret = -EAGAIN;
			goto unlock;
		}
	}
unlock:
	mutex_unlock(&hub->lock);
	wake_up_process(hub->thread);	/* re-evaluate the gate */
	return ret;
}

static const struct psl_sns_link_ops psl_sns_hub_link_ops = {
	.down = psl_sns_hub_link_down,
	.up = psl_sns_hub_link_up,
};

/* ------------------------------------------------------- platform driver */

static void psl_sns_hub_unregister(struct psl_sns_hub *hub, unsigned int n)
{
	while (n--)
		misc_deregister(&hub->nodes[n].misc);
}

static int psl_sns_hub_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct psl_sns_hub *hub;
	unsigned int i;
	int ret;

	hub = devm_kzalloc(dev, sizeof(*hub), GFP_KERNEL);
	if (!hub)
		return -ENOMEM;
	hub->dev = dev;
	hub->poll_us = PSL_SNS_POLL_US;
	mutex_init(&hub->lock);
	mutex_init(&hub->ring_lock);
	psl_sns_session_init(&hub->sess, dev, &psl_sns_hub_chan);
	platform_set_drvdata(pdev, hub);

	hub->thread = kthread_run(psl_sns_hub_thread, hub, "psl_sns_reader");
	if (IS_ERR(hub->thread))
		return PTR_ERR(hub->thread);

	ret = psl_sns_link_init(&hub->link, &psl_sns_hub_link_ops, hub);
	if (ret)
		goto err_thread;

	for (i = 0; i < PSL_SNS_NR_NODES; i++) {
		struct psl_sns_node *node = &hub->nodes[i];

		node->hub = hub;
		node->misc.minor = MISC_DYNAMIC_MINOR;
		node->misc.name = psl_sns_node_names[i];
		node->misc.fops = &psl_sns_hub_fops;
		node->misc.parent = dev;
		ret = misc_register(&node->misc);
		if (ret) {
			dev_err(dev, "cannot register /dev/%s: %d\n",
				node->misc.name, ret);
			goto err_misc;
		}
	}
	dev_dbg(dev, "sensor nodes ready (%s target)\n", PSL_TARGET_NAME);
	return 0;

err_misc:
	psl_sns_hub_unregister(hub, i);
	psl_sns_link_exit(&hub->link);
err_thread:
	kthread_stop(hub->thread);
	return ret;
}

static void psl_sns_hub_remove(struct platform_device *pdev)
{
	struct psl_sns_hub *hub = platform_get_drvdata(pdev);

	/* no file is open: the module is going (no manual unbind) */
	psl_sns_hub_unregister(hub, PSL_SNS_NR_NODES);
	psl_sns_link_exit(&hub->link);
	kthread_stop(hub->thread);
	psl_sns_session_drop(&hub->sess);
}

static struct platform_driver psl_sns_hub_driver = {
	.probe = psl_sns_hub_probe,
	.remove = psl_sns_hub_remove,
	.driver = {
		.name = KBUILD_MODNAME,
		/* open files reference the driver data */
		.suppress_bind_attrs = true,
	},
};

static struct platform_device *psl_sns_hub_pdev;

static int __init psl_sns_hub_init(void)
{
	int ret;

	ret = platform_driver_register(&psl_sns_hub_driver);
	if (ret)
		return ret;
	psl_sns_hub_pdev = platform_device_register_simple(KBUILD_MODNAME,
							   PLATFORM_DEVID_NONE,
							   NULL, 0);
	if (IS_ERR(psl_sns_hub_pdev)) {
		platform_driver_unregister(&psl_sns_hub_driver);
		return PTR_ERR(psl_sns_hub_pdev);
	}
	return 0;
}
module_init(psl_sns_hub_init);

static void __exit psl_sns_hub_exit(void)
{
	platform_device_unregister(psl_sns_hub_pdev);
	platform_driver_unregister(&psl_sns_hub_driver);
}
module_exit(psl_sns_hub_exit);

MODULE_DESCRIPTION("Vivian sensor event devices (clean-room, stage B)");
MODULE_LICENSE("GPL");
