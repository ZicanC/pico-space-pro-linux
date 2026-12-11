// SPDX-License-Identifier: GPL-2.0
/*
 * psl_lrpc_fakebus - TEST ONLY, mainline target: a minimal rpmsg backend
 * that registers one rpmsg channel "rpmsg_chrdev:A55" (src 0x408, dst 0x407,
 * as the Vivian resource table does) so that psl_literpc can be exercised in
 * a QEMU guest without vivian-ep / virtio.
 *
 * Semantics (kept close to virtio_rpmsg_bus where it matters for psl_literpc):
 *  - endpoints: explicit address -> exactly that address or failure (NULL),
 *    RPMSG_ADDR_ANY -> lowest free address >= 1024 (like the VRB idr);
 *  - send: dst 0xffffffff -> -EINVAL, payload > 1008 -> -EMSGSIZE,
 *    "no tx buffer" (debugfs tx_full=1): try variants -ENOMEM, blocking
 *    variants wait up to 15 s, then (or on a signal) -ERESTARTSYS;
 *  - loopback: a message for an address that has an endpoint on this bus is
 *    delivered to it from an ordered workqueue (process context, cb_lock
 *    held, like the virtio transport's work); everything else is recorded
 *    in the "remote" log (this stands in for the Vivian side);
 *  - no .poll, no get_mtu, no name announcements (as the virtio backend
 *    with VIRTIO_RPMSG_F_NS off).
 *
 * debugfs psl_lrpc_fakebus/:
 *   channel  "1"/"0": register / unregister the channel; read: current state
 *   inject   "<src hex> <dst hex> <payload hex | ->": deliver as if sent by src
 *   remote   read: "<src> <dst> <len> <hex of the first 64 bytes>" per message
 *            for addresses without a local endpoint; write: clear
 *   tx_full  0/1 (see above)
 *   stats    counters
 *
 * Uses the mainline rpmsg_internal.h (verbatim copy, GPL-2.0) for the backend
 * ops structures; not built for or loaded on the stock target.
 */

#define pr_fmt(fmt)	KBUILD_MODNAME ": " fmt

#include <linux/debugfs.h>
#include <linux/device.h>
#include <linux/hex.h>
#include <linux/idr.h>
#include <linux/kernel.h>
#include <linux/kref.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/overflow.h>
#include <linux/rpmsg.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/uaccess.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

#include "rpmsg_internal.h"

#define FB_CHANNEL	"rpmsg_chrdev:A55"
#define FB_SRC		0x408
#define FB_DST		0x407
#define FB_MTU		1008		/* 1024-byte buffers - 16-byte header */
#define FB_DYN_BASE	1024		/* RPMSG_RESERVED_ADDRESSES */
#define FB_REMOTE_MAX	512
#define FB_REMOTE_HEX	64
#define FB_TX_WAIT_MS	15000

static bool channel = true;
module_param(channel, bool, 0444);
MODULE_PARM_DESC(channel, "register the channel at load time (default 1)");

struct fb_msg {
	struct list_head node;
	u32 src;
	u32 dst;
	u32 len;
	u8 data[];
};

static DEFINE_MUTEX(fb_chan_lock);	/* fb_rpdev */
static struct rpmsg_device *fb_rpdev;
static DEFINE_MUTEX(fb_ept_lock);	/* fb_epts */
static DEFINE_IDR(fb_epts);
static struct device *fb_root;
static struct dentry *fb_dir;
static struct workqueue_struct *fb_wq;
static bool fb_tx_full;
static DECLARE_WAIT_QUEUE_HEAD(fb_txq);

static DEFINE_SPINLOCK(fb_qlock);	/* fb_queue, fb_remote, fb_nr_remote */
static LIST_HEAD(fb_queue);
static LIST_HEAD(fb_remote);
static unsigned int fb_nr_remote;
static atomic64_t fb_nr_sent, fb_nr_delivered, fb_nr_to_remote, fb_nr_injected;

/* ------------------------------------------------------------ messages */

static void fb_deliver(struct work_struct *work);
static DECLARE_WORK(fb_work, fb_deliver);

static int fb_queue_msg(u32 src, u32 dst, const void *data, u32 len)
{
	struct fb_msg *msg;
	unsigned long flags;

	msg = kmalloc(struct_size(msg, data, len), GFP_KERNEL);
	if (!msg)
		return -ENOMEM;
	msg->src = src;
	msg->dst = dst;
	msg->len = len;
	if (len)
		memcpy(msg->data, data, len);
	spin_lock_irqsave(&fb_qlock, flags);
	list_add_tail(&msg->node, &fb_queue);
	spin_unlock_irqrestore(&fb_qlock, flags);
	queue_work(fb_wq, &fb_work);
	return 0;
}

static void fb_ept_release(struct kref *kref)
{
	kfree(container_of(kref, struct rpmsg_endpoint, refcount));
}

static void fb_record_remote(struct fb_msg *msg)
{
	struct fb_msg *old = NULL;
	unsigned long flags;

	atomic64_inc(&fb_nr_to_remote);
	spin_lock_irqsave(&fb_qlock, flags);
	list_add_tail(&msg->node, &fb_remote);
	if (++fb_nr_remote > FB_REMOTE_MAX) {
		old = list_first_entry(&fb_remote, struct fb_msg, node);
		list_del(&old->node);
		fb_nr_remote--;
	}
	spin_unlock_irqrestore(&fb_qlock, flags);
	kfree(old);
}

static void fb_deliver(struct work_struct *work)
{
	struct rpmsg_endpoint *ept;
	struct fb_msg *msg;
	unsigned long flags;

	for (;;) {
		spin_lock_irqsave(&fb_qlock, flags);
		msg = list_first_entry_or_null(&fb_queue, struct fb_msg, node);
		if (msg)
			list_del(&msg->node);
		spin_unlock_irqrestore(&fb_qlock, flags);
		if (!msg)
			return;

		ept = NULL;
		mutex_lock(&fb_ept_lock);
		if (msg->dst <= INT_MAX)
			ept = idr_find(&fb_epts, msg->dst);
		if (ept)
			kref_get(&ept->refcount);
		mutex_unlock(&fb_ept_lock);

		if (!ept) {
			fb_record_remote(msg);
			continue;
		}
		mutex_lock(&ept->cb_lock);
		if (ept->cb) {
			ept->cb(ept->rpdev, msg->data, msg->len, ept->priv, msg->src);
			atomic64_inc(&fb_nr_delivered);
		}
		mutex_unlock(&ept->cb_lock);
		kref_put(&ept->refcount, fb_ept_release);
		kfree(msg);
	}
}

/* ----------------------------------------------------------- endpoints */

static int fb_send(struct rpmsg_endpoint *ept, u32 dst, void *data, int len,
		   bool wait)
{
	long ret;

	if (dst == RPMSG_ADDR_ANY)
		return -EINVAL;
	if (len < 0 || len > FB_MTU)
		return -EMSGSIZE;
	if (READ_ONCE(fb_tx_full)) {
		if (!wait)
			return -ENOMEM;
		ret = wait_event_interruptible_timeout(fb_txq, !READ_ONCE(fb_tx_full),
						       msecs_to_jiffies(FB_TX_WAIT_MS));
		if (ret <= 0)
			return -ERESTARTSYS;
	}
	atomic64_inc(&fb_nr_sent);
	return fb_queue_msg(ept->addr, dst, data, len);
}

static int fb_ept_send(struct rpmsg_endpoint *ept, void *data, int len)
{
	return fb_send(ept, ept->rpdev->dst, data, len, true);
}

static int fb_ept_sendto(struct rpmsg_endpoint *ept, void *data, int len, u32 dst)
{
	return fb_send(ept, dst, data, len, true);
}

static int fb_ept_trysend(struct rpmsg_endpoint *ept, void *data, int len)
{
	return fb_send(ept, ept->rpdev->dst, data, len, false);
}

static int fb_ept_trysendto(struct rpmsg_endpoint *ept, void *data, int len, u32 dst)
{
	return fb_send(ept, dst, data, len, false);
}

static void fb_destroy_ept(struct rpmsg_endpoint *ept)
{
	mutex_lock(&fb_ept_lock);
	idr_remove(&fb_epts, ept->addr);
	mutex_unlock(&fb_ept_lock);

	/* no callback after this returns */
	mutex_lock(&ept->cb_lock);
	ept->cb = NULL;
	mutex_unlock(&ept->cb_lock);
	kref_put(&ept->refcount, fb_ept_release);
}

static const struct rpmsg_endpoint_ops fb_ept_ops = {
	.destroy_ept = fb_destroy_ept,
	.send = fb_ept_send,
	.sendto = fb_ept_sendto,
	.trysend = fb_ept_trysend,
	.trysendto = fb_ept_trysendto,
};

static struct rpmsg_endpoint *fb_create_ept(struct rpmsg_device *rpdev,
					    rpmsg_rx_cb_t cb, void *priv,
					    struct rpmsg_channel_info chinfo)
{
	struct rpmsg_endpoint *ept;
	int id;

	ept = kzalloc(sizeof(*ept), GFP_KERNEL);
	if (!ept)
		return NULL;
	kref_init(&ept->refcount);
	mutex_init(&ept->cb_lock);
	ept->rpdev = rpdev;
	ept->cb = cb;
	ept->priv = priv;
	ept->ops = &fb_ept_ops;

	mutex_lock(&fb_ept_lock);
	if (chinfo.src == RPMSG_ADDR_ANY)
		id = idr_alloc(&fb_epts, ept, FB_DYN_BASE, 0, GFP_KERNEL);
	else if (chinfo.src >= INT_MAX)
		id = -EINVAL;
	else
		id = idr_alloc(&fb_epts, ept, chinfo.src, chinfo.src + 1, GFP_KERNEL);
	mutex_unlock(&fb_ept_lock);
	if (id < 0) {
		dev_dbg(&rpdev->dev, "address 0x%x not available: %d\n", chinfo.src, id);
		kfree(ept);
		return NULL;
	}
	ept->addr = id;
	return ept;
}

static const struct rpmsg_device_ops fb_dev_ops = {
	.create_ept = fb_create_ept,
};

/* ------------------------------------------------------------- channel */

static void fb_rpdev_release(struct device *dev)
{
	kfree(container_of(dev, struct rpmsg_device, dev));
}

static int fb_channel_set(bool on)
{
	struct rpmsg_device *rpdev;
	int ret = 0;

	mutex_lock(&fb_chan_lock);
	if (on && !fb_rpdev) {
		rpdev = kzalloc(sizeof(*rpdev), GFP_KERNEL);
		if (!rpdev) {
			ret = -ENOMEM;
			goto out;
		}
		strscpy(rpdev->id.name, FB_CHANNEL, sizeof(rpdev->id.name));
		rpdev->src = FB_SRC;
		rpdev->dst = FB_DST;
		rpdev->ops = &fb_dev_ops;
		rpdev->little_endian = true;
		rpdev->dev.parent = fb_root;
		rpdev->dev.release = fb_rpdev_release;
		ret = rpmsg_register_device(rpdev);	/* puts rpdev on failure */
		if (!ret)
			fb_rpdev = rpdev;
		pr_info("channel %s registered: %d\n", FB_CHANNEL, ret);
	} else if (!on && fb_rpdev) {
		device_unregister(&fb_rpdev->dev);
		fb_rpdev = NULL;
		pr_info("channel %s unregistered\n", FB_CHANNEL);
	}
out:
	mutex_unlock(&fb_chan_lock);
	return ret;
}

/* ------------------------------------------------------------- debugfs */

static ssize_t fb_channel_write(struct file *f, const char __user *ubuf,
				size_t count, loff_t *ppos)
{
	bool on;
	int ret;

	ret = kstrtobool_from_user(ubuf, count, &on);
	if (ret)
		return ret;
	ret = fb_channel_set(on);
	return ret ? ret : count;
}

static ssize_t fb_channel_read(struct file *f, char __user *ubuf, size_t count,
			       loff_t *ppos)
{
	char buf[4];
	int n;

	mutex_lock(&fb_chan_lock);
	n = scnprintf(buf, sizeof(buf), "%d\n", fb_rpdev ? 1 : 0);
	mutex_unlock(&fb_chan_lock);
	return simple_read_from_buffer(ubuf, count, ppos, buf, n);
}

static const struct file_operations fb_channel_fops = {
	.owner = THIS_MODULE,
	.read = fb_channel_read,
	.write = fb_channel_write,
	.llseek = default_llseek,
};

static ssize_t fb_inject_write(struct file *f, const char __user *ubuf,
			       size_t count, loff_t *ppos)
{
	u32 src, dst;
	char *kbuf, *hex, *p;
	u8 *data = NULL;
	size_t hlen = 0;
	int ret;

	if (count > 2 * FB_MTU + 64)
		return -EINVAL;
	kbuf = memdup_user_nul(ubuf, count);
	if (IS_ERR(kbuf))
		return PTR_ERR(kbuf);
	p = strim(kbuf);
	hex = strchr(p, ' ');
	ret = -EINVAL;
	if (!hex)
		goto out;
	*hex++ = '\0';
	if (kstrtou32(p, 16, &src))
		goto out;
	p = skip_spaces(hex);
	hex = strchr(p, ' ');
	if (!hex)
		goto out;
	*hex++ = '\0';
	if (kstrtou32(p, 16, &dst))
		goto out;
	hex = skip_spaces(hex);
	if (strcmp(hex, "-")) {
		hlen = strlen(hex);
		if (hlen % 2 || hlen / 2 > FB_MTU)
			goto out;
		data = kmalloc(hlen / 2 + 1, GFP_KERNEL);
		ret = -ENOMEM;
		if (!data)
			goto out;
		ret = -EINVAL;
		if (hex2bin(data, hex, hlen / 2))
			goto out;
	}
	atomic64_inc(&fb_nr_injected);
	ret = fb_queue_msg(src, dst, data, hlen / 2);
out:
	kfree(data);
	kfree(kbuf);
	return ret ? ret : count;
}

static const struct file_operations fb_inject_fops = {
	.owner = THIS_MODULE,
	.write = fb_inject_write,
	.llseek = noop_llseek,
};

static int fb_remote_show(struct seq_file *s, void *unused)
{
	struct fb_msg *msg;
	unsigned long flags;

	spin_lock_irqsave(&fb_qlock, flags);
	list_for_each_entry(msg, &fb_remote, node)
		seq_printf(s, "%x %x %u %*phN\n", msg->src, msg->dst, msg->len,
			   (int)min_t(u32, msg->len, FB_REMOTE_HEX), msg->data);
	spin_unlock_irqrestore(&fb_qlock, flags);
	return 0;
}

static int fb_remote_open(struct inode *inode, struct file *f)
{
	return single_open(f, fb_remote_show, NULL);
}

static ssize_t fb_remote_write(struct file *f, const char __user *ubuf,
			       size_t count, loff_t *ppos)
{
	struct fb_msg *msg, *tmp;
	unsigned long flags;
	LIST_HEAD(drop);

	spin_lock_irqsave(&fb_qlock, flags);
	list_splice_init(&fb_remote, &drop);
	fb_nr_remote = 0;
	spin_unlock_irqrestore(&fb_qlock, flags);
	list_for_each_entry_safe(msg, tmp, &drop, node)
		kfree(msg);
	return count;
}

static const struct file_operations fb_remote_fops = {
	.owner = THIS_MODULE,
	.open = fb_remote_open,
	.read = seq_read,
	.write = fb_remote_write,
	.llseek = seq_lseek,
	.release = single_release,
};

static int fb_tx_full_get(void *data, u64 *val)
{
	*val = READ_ONCE(fb_tx_full);
	return 0;
}

static int fb_tx_full_set(void *data, u64 val)
{
	WRITE_ONCE(fb_tx_full, !!val);
	wake_up_all(&fb_txq);
	return 0;
}
DEFINE_DEBUGFS_ATTRIBUTE(fb_tx_full_fops, fb_tx_full_get, fb_tx_full_set, "%llu\n");

static int fb_stats_show(struct seq_file *s, void *unused)
{
	seq_printf(s, "sent %llu delivered %llu remote %llu injected %llu\n",
		   (u64)atomic64_read(&fb_nr_sent), (u64)atomic64_read(&fb_nr_delivered),
		   (u64)atomic64_read(&fb_nr_to_remote), (u64)atomic64_read(&fb_nr_injected));
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(fb_stats);

/* -------------------------------------------------------------- module */

static void fb_free_list(struct list_head *head)
{
	struct fb_msg *msg, *tmp;

	list_for_each_entry_safe(msg, tmp, head, node)
		kfree(msg);
	INIT_LIST_HEAD(head);
}

static int __init fb_init(void)
{
	int ret;

	fb_root = root_device_register(KBUILD_MODNAME);
	if (IS_ERR(fb_root))
		return PTR_ERR(fb_root);
	fb_wq = alloc_ordered_workqueue(KBUILD_MODNAME, 0);
	if (!fb_wq) {
		root_device_unregister(fb_root);
		return -ENOMEM;
	}
	fb_dir = debugfs_create_dir(KBUILD_MODNAME, NULL);
	debugfs_create_file("channel", 0600, fb_dir, NULL, &fb_channel_fops);
	debugfs_create_file("inject", 0200, fb_dir, NULL, &fb_inject_fops);
	debugfs_create_file("remote", 0600, fb_dir, NULL, &fb_remote_fops);
	debugfs_create_file_unsafe("tx_full", 0600, fb_dir, NULL, &fb_tx_full_fops);
	debugfs_create_file("stats", 0400, fb_dir, NULL, &fb_stats_fops);

	if (channel) {
		ret = fb_channel_set(true);
		if (ret) {
			debugfs_remove_recursive(fb_dir);
			destroy_workqueue(fb_wq);
			root_device_unregister(fb_root);
			return ret;
		}
	}
	pr_info("loaded (TEST ONLY loopback rpmsg backend)\n");
	return 0;
}
module_init(fb_init);

static void __exit fb_exit(void)
{
	debugfs_remove_recursive(fb_dir);
	fb_channel_set(false);
	WRITE_ONCE(fb_tx_full, false);
	wake_up_all(&fb_txq);
	destroy_workqueue(fb_wq);	/* drains fb_work */
	fb_free_list(&fb_queue);
	fb_free_list(&fb_remote);
	idr_destroy(&fb_epts);
	root_device_unregister(fb_root);
}
module_exit(fb_exit);

MODULE_DESCRIPTION("TEST ONLY: loopback rpmsg backend for psl_literpc");
MODULE_LICENSE("GPL");
