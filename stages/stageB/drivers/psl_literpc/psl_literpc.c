// SPDX-License-Identifier: GPL-2.0
/*
 * psl_literpc - B4: LiteRPC character device ABI on the rpmsg channel
 * "rpmsg_chrdev:A55": class "literpc", control devices /dev/literpc_ctrl<N>,
 * endpoint devices /dev/literpc<M>, and the in-kernel AP name service
 * "svr-FIXED_ADDR_0" at local rpmsg address 0.
 *
 * Derived from mainline Linux 6.12.58 drivers/rpmsg/rpmsg_char.c and
 * drivers/rpmsg/rpmsg_ctrl.c, which carry:
 *
 * Copyright (C) 2022, STMicroelectronics
 * Copyright (c) 2016, Linaro Ltd.
 * Copyright (c) 2012, Michal Simek <monstr@monstr.eu>
 * Copyright (c) 2012, PetaLogix
 * Copyright (c) 2011, Texas Instruments, Inc.
 * Copyright (c) 2011, Google, Inc.
 *
 * Based on rpmsg performance statistics driver by Michal Simek, which in turn
 * was based on TI & Google OMX rpmsg driver.
 *
 * Clean-room behaviour specification (no vendor code, strings or control
 * flow): docs/driver-plan.md section 6.3 and docs/p0-dep-literpc-litequeue.md
 * part I sections 1-4 and "(C) LiteRPC 1-13". Differences to mainline
 * rpmsg_char/rpmsg_ctrl:
 *  - 136-byte create ioctl {name[128], src, dst}; unknown commands -EINVAL;
 *    no duplicate check; endpoint devices are children of the control device
 *    in the same class; one minor ida for both kinds of device.
 *  - per control device address pool 0x400..0x7ff (round robin; after the
 *    first wrap: lowest free address that is not among the 100 most recently
 *    released ones, else round robin); the rpmsg endpoint is always created
 *    with an explicit address.
 *  - read: 8-byte prefix {u32 sender address, u32 local address}; write:
 *    total length 17..1016, u32 destination at offset 4, payload from offset
 *    8, stall check first (-EBUSY), rpmsg errors returned unchanged.
 *  - sysfs attributes ept_name / addr ("%u", 4294967295 while closed) etc.
 *  - name service at local address 0, replies {seqno, 7 x 0, le32 address or
 *    0xffffffff}; robust against malformed queries (never reads past the
 *    query or past 28 name bytes, no fortify trap); frames shorter than the
 *    8-byte LiteRPC header and queries from address 0 are not answered.
 *  - name ids (literpc_ctrl<N>, literpc<M>) are released when the device is
 *    deleted, so every channel (link) cycle gets literpc_ctrl0 / literpc0
 *    again even while old file descriptors are still open.
 * Not implemented (driver-plan 6.3): the stock in-kernel literpc_* client /
 * server API, bd_event, PM callbacks, kernel-API timing statistics.
 * Test knob (debugfs, allowed difference): psl_literpc/force_stall.
 */

#define pr_fmt(fmt)	KBUILD_MODNAME ": " fmt

#include <linux/bitmap.h>
#include <linux/cdev.h>
#include <linux/debugfs.h>
#include <linux/device.h>
#include <linux/fs.h>
#include <linux/idr.h>
#include <linux/kernel.h>
#include <linux/list.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/poll.h>
#include <linux/rpmsg.h>
#include <linux/skbuff.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/uio.h>
#include <linux/unaligned.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"

#define PSL_LRPC_CHANNEL	"rpmsg_chrdev:A55"
#define PSL_LRPC_CLASS		"literpc"
#define PSL_LRPC_DEV_MAX	(MINORMASK + 1)		/* 2^20 minors */

/* ioctl ABI (p0-dep-literpc-litequeue.md section 2) */
#define PSL_LRPC_EPT_NAME_SIZE	128
struct psl_lrpc_endpoint_info {
	char name[PSL_LRPC_EPT_NAME_SIZE];
	__u32 src;			/* 0xffffffff: allocate from the pool */
	__u32 dst;			/* stored and shown only */
};
#define PSL_LRPC_CREATE_EPT_IOCTL	_IOW(0xb5, 1, struct psl_lrpc_endpoint_info)
#define PSL_LRPC_DESTROY_EPT_IOCTL	_IO(0xb5, 2)

/* user buffer: {u32 src, u32 dst, rpmsg payload}; payload = LiteRPC frame */
#define PSL_LRPC_ADDR_HDR	8
#define PSL_LRPC_WRITE_MIN	17
#define PSL_LRPC_WRITE_MAX	1016	/* 8 + MTU (1024 - 16) */
#define PSL_LRPC_STAT_HDR	16	/* address prefix + LiteRPC header */

/* address pool (section 2) */
#define PSL_LRPC_ADDR_BASE	0x400
#define PSL_LRPC_ADDR_NUM	1024
#define PSL_LRPC_RELEASED_MAX	100

/* name service (section 3) */
#define PSL_LRPC_NS_ADDR	0
#define PSL_LRPC_NS_EPT_NAME	"svr-FIXED_ADDR_0"
#define PSL_LRPC_FRAME_HDR	8	/* u8 seqno + 7 reserved */
#define PSL_LRPC_NS_NAME_MAX	28	/* service name including its NUL */
#define PSL_LRPC_NS_PREFIX	"svr-"
#define PSL_LRPC_NS_NOT_FOUND	0xffffffffU
#define PSL_LRPC_NS_MAX_PENDING	32

static dev_t psl_lrpc_major;
static DEFINE_IDA(psl_lrpc_minor_ida);	/* control and endpoint devices */
static DEFINE_IDA(psl_lrpc_ctrl_ida);
static DEFINE_IDA(psl_lrpc_ept_ida);
static struct workqueue_struct *psl_lrpc_wq;
static struct dentry *psl_lrpc_debugfs;
static bool psl_lrpc_force_stall;	/* debugfs test knob */

static const struct class psl_lrpc_class = {
	.name = PSL_LRPC_CLASS,
};

struct psl_lrpc_addrs {
	struct mutex lock;
	DECLARE_BITMAP(used, PSL_LRPC_ADDR_NUM);
	unsigned int next;		/* round-robin position */
	bool wrapped;
	unsigned int nr_used;
	u16 released[PSL_LRPC_RELEASED_MAX];	/* FIFO of pool indices */
	unsigned int rel_head;
	unsigned int rel_count;
};

/**
 * struct psl_lrpc_ctrldev - control device, one per bound rpmsg channel
 * @dev:	literpc_ctrl<N>
 * @cdev:	its character device
 * @ctrl_lock:	serialises endpoint creation against channel removal
 * @rpdev:	the channel; NULL once removed (@ctrl_lock)
 * @vivian_lock: protects @vivian
 * @vivian:	stall source (psl_vivian_pci); NULL without one / once removed
 * @name_id:	literpc_ctrl ida number, -1 once released
 * @minor:	minor ida number, -1 if none
 * @addrs:	address pool of this channel
 * @ns:		name service endpoint device (set before its endpoint opens,
 *		cleared after @ns_work was stopped)
 * @ns_lock:	protects @ns_reqs, @ns_nr_reqs, @ns_stopped
 * @ns_reqs:	queued name queries
 * @ns_nr_reqs:	length of @ns_reqs (bounded)
 * @ns_stopped:	no more queries are queued (channel removal)
 * @ns_work:	answers @ns_reqs in process context
 * @ns_dropped:	queries not answered (no frame, queue full, stalled)
 */
struct psl_lrpc_ctrldev {
	struct device dev;
	struct cdev cdev;
	struct mutex ctrl_lock;
	struct rpmsg_device *rpdev;
	spinlock_t vivian_lock;
	struct psl_vivian *vivian;
	int name_id;
	int minor;
	struct psl_lrpc_addrs addrs;
	struct psl_lrpc_eptdev *ns;
	spinlock_t ns_lock;
	struct list_head ns_reqs;
	unsigned int ns_nr_reqs;
	bool ns_stopped;
	struct work_struct ns_work;
	atomic64_t ns_dropped;
};

struct psl_lrpc_stat {
	atomic64_t succ;
	atomic64_t fail;
};

/**
 * struct psl_lrpc_eptdev - endpoint device literpc<M>
 * @dev:	the device
 * @cdev:	its character device
 * @ctrl:	control device (reference held until release)
 * @rpdev:	channel; NULL once destroyed (@ept_lock)
 * @chinfo:	name (31 chars), src (rewritten with the pool address), dst
 * @ept_name:	full 128-byte name (+ NUL)
 * @req_src:	src requested at creation
 * @kernel_ept:	created by this driver (name service)
 * @destroyed:	DESTROY or channel removal happened (@ept_lock)
 * @name_id:	literpc ida number, -1 once released
 * @minor:	minor ida number, -1 if none
 * @ept_lock:	protects @ept, @rpdev, @destroyed, @addr_auto
 * @ept:	rpmsg endpoint while open
 * @addr_auto:	@ept uses a pool address
 * @rx_addr:	local address written into the read prefix
 * @queue_lock: protects @queue (with its own lock), @cur_addr, @depth_max
 * @queue:	received messages (no limit)
 * @readq:	readers
 * @cur_addr:	local address while open, U32_MAX otherwise (sysfs addr)
 * @depth_max:	largest queue length seen
 * @tx_cnt:	writes sent / failed in the rpmsg layer
 * @tx_bytes:	their bytes without the 16-byte headers
 * @rx_cnt:	messages read / lost (allocation) or not copied
 * @rx_bytes:	bytes read without the 16-byte headers
 * @cb_cnt:	rpmsg receive callbacks
 * @cb_bytes:	rpmsg payload bytes received
 * @connected_cnt: name service resolutions to this endpoint
 * @stall_cnt:	writes refused because of a link stall
 * @epipe_cnt:	operations that found the endpoint gone
 */
struct psl_lrpc_eptdev {
	struct device dev;
	struct cdev cdev;
	struct psl_lrpc_ctrldev *ctrl;
	struct rpmsg_device *rpdev;
	struct rpmsg_channel_info chinfo;
	char ept_name[PSL_LRPC_EPT_NAME_SIZE + 1];
	u32 req_src;
	bool kernel_ept;
	bool destroyed;
	int name_id;
	int minor;

	struct mutex ept_lock;
	struct rpmsg_endpoint *ept;
	bool addr_auto;
	u32 rx_addr;

	spinlock_t queue_lock;
	struct sk_buff_head queue;
	wait_queue_head_t readq;
	u32 cur_addr;
	u32 depth_max;

	struct psl_lrpc_stat tx_cnt, tx_bytes, rx_cnt, rx_bytes;
	atomic64_t cb_cnt, cb_bytes, connected_cnt, stall_cnt, epipe_cnt;
};

struct psl_lrpc_ns_req {
	struct list_head node;
	u32 src;
	u32 len;
	u8 data[PSL_LRPC_FRAME_HDR + PSL_LRPC_NS_NAME_MAX + 1];
};

struct psl_lrpc_ns_reply {
	u8 seqno;
	u8 rsv[PSL_LRPC_FRAME_HDR - 1];
	__le32 addr;
} __packed;

#define dev_to_ctrldev(d)	container_of(d, struct psl_lrpc_ctrldev, dev)
#define dev_to_eptdev(d)	container_of(d, struct psl_lrpc_eptdev, dev)
#define cdev_to_ctrldev(c)	container_of(c, struct psl_lrpc_ctrldev, cdev)
#define cdev_to_eptdev(c)	container_of(c, struct psl_lrpc_eptdev, cdev)

static int psl_lrpc_eptdev_destroy(struct device *dev, void *data);

/* ------------------------------------------------------------------ stall */

static bool psl_lrpc_stalled(struct psl_lrpc_ctrldev *ctrl)
{
	unsigned long flags;
	bool stalled = READ_ONCE(psl_lrpc_force_stall);

	spin_lock_irqsave(&ctrl->vivian_lock, flags);
	if (ctrl->vivian && psl_vivian_stalled(ctrl->vivian))
		stalled = true;
	spin_unlock_irqrestore(&ctrl->vivian_lock, flags);
	return stalled;
}

/* ----------------------------------------------------------- address pool */

static void psl_lrpc_addrs_init(struct psl_lrpc_addrs *a)
{
	mutex_init(&a->lock);
	bitmap_zero(a->used, PSL_LRPC_ADDR_NUM);
	a->next = 0;
	a->wrapped = false;
	a->nr_used = 0;
	a->rel_head = 0;
	a->rel_count = 0;
}

static int psl_lrpc_rel_find(struct psl_lrpc_addrs *a, unsigned int idx)
{
	unsigned int i;

	for (i = 0; i < a->rel_count; i++)
		if (a->released[(a->rel_head + i) % PSL_LRPC_RELEASED_MAX] == idx)
			return i;
	return -1;
}

static void psl_lrpc_rel_remove(struct psl_lrpc_addrs *a, unsigned int idx)
{
	int pos = psl_lrpc_rel_find(a, idx);
	unsigned int i;

	if (pos < 0)
		return;
	/* close the gap: shift the younger entries one slot towards the head */
	for (i = pos; i + 1 < a->rel_count; i++)
		a->released[(a->rel_head + i) % PSL_LRPC_RELEASED_MAX] =
			a->released[(a->rel_head + i + 1) % PSL_LRPC_RELEASED_MAX];
	a->rel_count--;
}

static void psl_lrpc_rel_push(struct psl_lrpc_addrs *a, unsigned int idx)
{
	if (a->rel_count == PSL_LRPC_RELEASED_MAX) {
		/* drop the oldest entry */
		a->rel_head = (a->rel_head + 1) % PSL_LRPC_RELEASED_MAX;
		a->rel_count--;
	}
	a->released[(a->rel_head + a->rel_count) % PSL_LRPC_RELEASED_MAX] = idx;
	a->rel_count++;
}

/* Returns an address 0x400..0x7ff or -ENOMEM. */
static int psl_lrpc_addr_alloc(struct psl_lrpc_addrs *a)
{
	unsigned int i, n;
	int idx = -1;

	mutex_lock(&a->lock);
	if (a->wrapped) {
		/* lowest free index that was not released recently */
		for_each_clear_bit(i, a->used, PSL_LRPC_ADDR_NUM) {
			if (psl_lrpc_rel_find(a, i) < 0) {
				idx = i;
				break;
			}
		}
	}
	if (idx < 0) {
		/* round robin from the last position (first round, or fallback) */
		for (n = 0; n < PSL_LRPC_ADDR_NUM; n++) {
			i = (a->next + n) % PSL_LRPC_ADDR_NUM;
			if (!test_bit(i, a->used)) {
				idx = i;
				break;
			}
		}
		if (idx >= 0) {
			if (a->next + n >= PSL_LRPC_ADDR_NUM)
				a->wrapped = true;	/* the search crossed the end */
			a->next = (idx + 1) % PSL_LRPC_ADDR_NUM;
			if (!a->next)
				a->wrapped = true;
		}
	}
	if (idx >= 0) {
		__set_bit(idx, a->used);
		a->nr_used++;
		psl_lrpc_rel_remove(a, idx);
	}
	mutex_unlock(&a->lock);
	return idx < 0 ? -ENOMEM : PSL_LRPC_ADDR_BASE + idx;
}

static void psl_lrpc_addr_release(struct psl_lrpc_addrs *a, u32 addr)
{
	unsigned int idx;

	if (addr < PSL_LRPC_ADDR_BASE ||
	    addr >= PSL_LRPC_ADDR_BASE + PSL_LRPC_ADDR_NUM)
		return;
	idx = addr - PSL_LRPC_ADDR_BASE;
	mutex_lock(&a->lock);
	if (__test_and_clear_bit(idx, a->used)) {
		a->nr_used--;
		psl_lrpc_rel_push(a, idx);
	}
	mutex_unlock(&a->lock);
}

/* ------------------------------------------------------- endpoint device */

static int psl_lrpc_ept_cb(struct rpmsg_device *rpdev, void *buf, int len,
			   void *priv, u32 src)
{
	struct psl_lrpc_eptdev *eptdev = priv;
	unsigned long flags;
	struct sk_buff *skb;
	u32 depth;

	if (len < 0)
		return -EINVAL;
	atomic64_inc(&eptdev->cb_cnt);
	atomic64_add(len, &eptdev->cb_bytes);

	skb = alloc_skb(PSL_LRPC_ADDR_HDR + len, GFP_ATOMIC);
	if (!skb) {
		atomic64_inc(&eptdev->rx_cnt.fail);
		return -ENOMEM;
	}
	/* rx_addr is set before the endpoint exists: no window without it */
	put_unaligned_le32(src, skb_put(skb, 4));
	put_unaligned_le32(READ_ONCE(eptdev->rx_addr), skb_put(skb, 4));
	skb_put_data(skb, buf, len);

	spin_lock_irqsave(&eptdev->queue_lock, flags);
	skb_queue_tail(&eptdev->queue, skb);
	depth = skb_queue_len(&eptdev->queue);
	if (depth > eptdev->depth_max)
		WRITE_ONCE(eptdev->depth_max, depth);
	spin_unlock_irqrestore(&eptdev->queue_lock, flags);

	/* wake up any blocking processes, waiting for new data */
	wake_up_interruptible(&eptdev->readq);
	return 0;
}

static void psl_lrpc_set_cur_addr(struct psl_lrpc_eptdev *eptdev, u32 addr)
{
	unsigned long flags;

	spin_lock_irqsave(&eptdev->queue_lock, flags);
	eptdev->cur_addr = addr;
	spin_unlock_irqrestore(&eptdev->queue_lock, flags);
}

static u32 psl_lrpc_get_cur_addr(struct psl_lrpc_eptdev *eptdev)
{
	unsigned long flags;
	u32 addr;

	spin_lock_irqsave(&eptdev->queue_lock, flags);
	addr = eptdev->cur_addr;
	spin_unlock_irqrestore(&eptdev->queue_lock, flags);
	return addr;
}

/*
 * Creates the rpmsg endpoint (ept_lock held): pool address when the device
 * was created with src 0xffffffff, else the fixed one.
 */
static int psl_lrpc_ept_open_locked(struct psl_lrpc_eptdev *eptdev,
				    rpmsg_rx_cb_t cb)
{
	struct rpmsg_channel_info chinfo = eptdev->chinfo;
	struct rpmsg_endpoint *ept;
	int addr = -1;

	if (eptdev->ept)
		return -EBUSY;
	if (!eptdev->rpdev)
		return -ENETRESET;

	if (eptdev->req_src == RPMSG_ADDR_ANY) {
		addr = psl_lrpc_addr_alloc(&eptdev->ctrl->addrs);
		if (addr < 0) {
			dev_warn_ratelimited(&eptdev->dev,
					     "address pool 0x%x..0x%x exhausted\n",
					     PSL_LRPC_ADDR_BASE,
					     PSL_LRPC_ADDR_BASE + PSL_LRPC_ADDR_NUM - 1);
			return -ENOMEM;
		}
		chinfo.src = addr;
	}
	WRITE_ONCE(eptdev->rx_addr, chinfo.src);

	ept = rpmsg_create_ept(eptdev->rpdev, cb, eptdev, chinfo);
	if (!ept) {
		dev_dbg(&eptdev->dev, "no rpmsg endpoint at 0x%x\n", chinfo.src);
		if (addr >= 0)
			psl_lrpc_addr_release(&eptdev->ctrl->addrs, addr);
		return -EINVAL;
	}
	WRITE_ONCE(eptdev->ept, ept);
	eptdev->addr_auto = addr >= 0;
	WRITE_ONCE(eptdev->chinfo.src, chinfo.src);	/* kept after close */
	psl_lrpc_set_cur_addr(eptdev, ept->addr);
	return 0;
}

/* Destroys the rpmsg endpoint and returns a pool address (ept_lock held). */
static void psl_lrpc_ept_close_locked(struct psl_lrpc_eptdev *eptdev)
{
	struct rpmsg_endpoint *ept = eptdev->ept;

	if (!ept)
		return;
	psl_lrpc_set_cur_addr(eptdev, U32_MAX);
	rpmsg_destroy_ept(ept);
	WRITE_ONCE(eptdev->ept, NULL);
	if (eptdev->addr_auto)
		psl_lrpc_addr_release(&eptdev->ctrl->addrs, eptdev->rx_addr);
	eptdev->addr_auto = false;
}

static int psl_lrpc_eptdev_open(struct inode *inode, struct file *filp)
{
	struct psl_lrpc_eptdev *eptdev = cdev_to_eptdev(inode->i_cdev);
	int ret;

	get_device(&eptdev->dev);
	mutex_lock(&eptdev->ept_lock);
	/* a second opener gets -EBUSY */
	ret = psl_lrpc_ept_open_locked(eptdev, psl_lrpc_ept_cb);
	if (!ret)
		filp->private_data = eptdev;
	mutex_unlock(&eptdev->ept_lock);
	if (ret) {
		put_device(&eptdev->dev);
		return ret;
	}
	dev_dbg(&eptdev->dev, "opened %s src 0x%x dst %d\n",
		eptdev->chinfo.name, eptdev->chinfo.src, (int)eptdev->chinfo.dst);
	return 0;
}

static int psl_lrpc_eptdev_release(struct inode *inode, struct file *filp)
{
	struct psl_lrpc_eptdev *eptdev = filp->private_data;

	/* close the endpoint, if it was not destroyed already; the device stays */
	mutex_lock(&eptdev->ept_lock);
	psl_lrpc_ept_close_locked(eptdev);
	mutex_unlock(&eptdev->ept_lock);

	/* discard all unread messages */
	skb_queue_purge(&eptdev->queue);

	put_device(&eptdev->dev);
	return 0;
}

static ssize_t psl_lrpc_eptdev_read_iter(struct kiocb *iocb, struct iov_iter *to)
{
	struct file *filp = iocb->ki_filp;
	struct psl_lrpc_eptdev *eptdev = filp->private_data;
	unsigned long flags;
	struct sk_buff *skb;
	ssize_t use;

	if (!READ_ONCE(eptdev->ept))
		return -EPIPE;

	spin_lock_irqsave(&eptdev->queue_lock, flags);

	/* wait for data in the queue */
	if (skb_queue_empty(&eptdev->queue)) {
		spin_unlock_irqrestore(&eptdev->queue_lock, flags);

		if (filp->f_flags & O_NONBLOCK)
			return -EAGAIN;

		/* wait until we get data or the endpoint goes away */
		if (wait_event_interruptible(eptdev->readq,
					     !skb_queue_empty_lockless(&eptdev->queue) ||
					     !READ_ONCE(eptdev->ept)))
			return -ERESTARTSYS;

		/* we lost the endpoint while waiting */
		if (!READ_ONCE(eptdev->ept)) {
			atomic64_inc(&eptdev->epipe_cnt);
			return -EPIPE;
		}

		spin_lock_irqsave(&eptdev->queue_lock, flags);
	}

	skb = skb_dequeue(&eptdev->queue);
	spin_unlock_irqrestore(&eptdev->queue_lock, flags);
	if (!skb)
		return -EFAULT;

	/* one message per read; what does not fit is dropped */
	use = min_t(size_t, iov_iter_count(to), skb->len);
	if (copy_to_iter(skb->data, use, to) != use) {
		use = -EFAULT;
		atomic64_inc(&eptdev->rx_cnt.fail);
	} else {
		atomic64_inc(&eptdev->rx_cnt.succ);
		if (use > PSL_LRPC_STAT_HDR)
			atomic64_add(use - PSL_LRPC_STAT_HDR, &eptdev->rx_bytes.succ);
	}
	kfree_skb(skb);
	return use;
}

static ssize_t psl_lrpc_eptdev_write_iter(struct kiocb *iocb,
					  struct iov_iter *from)
{
	struct file *filp = iocb->ki_filp;
	struct psl_lrpc_eptdev *eptdev = filp->private_data;
	size_t len = iov_iter_count(from);
	void *kbuf;
	u32 dst;
	int ret;

	/* order of the checks is ABI: stall, length, memory, copy, lock, endpoint */
	if (psl_lrpc_stalled(eptdev->ctrl)) {
		atomic64_inc(&eptdev->stall_cnt);
		dev_dbg_ratelimited(&eptdev->dev, "write refused: link stalled\n");
		return -EBUSY;
	}
	if (len < PSL_LRPC_WRITE_MIN || len > PSL_LRPC_WRITE_MAX) {
		dev_dbg_ratelimited(&eptdev->dev, "write of %zu bytes refused\n", len);
		return -EINVAL;
	}

	kbuf = kmalloc(len, GFP_KERNEL);
	if (!kbuf)
		return -ENOMEM;

	if (copy_from_iter(kbuf, len, from) != len) {
		ret = -EFAULT;
		goto free_kbuf;
	}

	if (mutex_lock_interruptible(&eptdev->ept_lock)) {
		ret = -ERESTARTSYS;
		goto free_kbuf;
	}

	if (!eptdev->ept) {
		atomic64_inc(&eptdev->epipe_cnt);
		ret = -EPIPE;
		goto unlock_eptdev;
	}

	/* bytes 0..3 (source) are ignored, the destination is not checked here */
	dst = get_unaligned_le32((u8 *)kbuf + 4);
	if (filp->f_flags & O_NONBLOCK)
		ret = rpmsg_trysendto(eptdev->ept, (u8 *)kbuf + PSL_LRPC_ADDR_HDR,
				      len - PSL_LRPC_ADDR_HDR, dst);
	else
		ret = rpmsg_sendto(eptdev->ept, (u8 *)kbuf + PSL_LRPC_ADDR_HDR,
				   len - PSL_LRPC_ADDR_HDR, dst);
	if (ret < 0) {
		atomic64_inc(&eptdev->tx_cnt.fail);
		atomic64_add(len - PSL_LRPC_STAT_HDR, &eptdev->tx_bytes.fail);
	} else {
		atomic64_inc(&eptdev->tx_cnt.succ);
		atomic64_add(len - PSL_LRPC_STAT_HDR, &eptdev->tx_bytes.succ);
	}

unlock_eptdev:
	mutex_unlock(&eptdev->ept_lock);

free_kbuf:
	kfree(kbuf);
	return ret < 0 ? ret : len;
}

static __poll_t psl_lrpc_eptdev_poll(struct file *filp, poll_table *wait)
{
	struct psl_lrpc_eptdev *eptdev = filp->private_data;
	__poll_t mask = 0;

	if (!READ_ONCE(eptdev->ept))
		return EPOLLERR;

	poll_wait(filp, &eptdev->readq, wait);

	if (!skb_queue_empty_lockless(&eptdev->queue))
		mask |= EPOLLIN | EPOLLRDNORM;

	/* the virtio backend has no .poll: never EPOLLOUT there */
	mutex_lock(&eptdev->ept_lock);
	if (eptdev->ept)
		mask |= rpmsg_poll(eptdev->ept, filp, wait);
	else
		mask |= EPOLLERR;
	mutex_unlock(&eptdev->ept_lock);

	return mask;
}

static long psl_lrpc_eptdev_ioctl(struct file *fp, unsigned int cmd,
				  unsigned long arg)
{
	struct psl_lrpc_eptdev *eptdev = fp->private_data;

	if (cmd != PSL_LRPC_DESTROY_EPT_IOCTL)
		return -EINVAL;
	return psl_lrpc_eptdev_destroy(&eptdev->dev, NULL);
}

static const struct file_operations psl_lrpc_eptdev_fops = {
	.owner = THIS_MODULE,
	.open = psl_lrpc_eptdev_open,
	.release = psl_lrpc_eptdev_release,
	.read_iter = psl_lrpc_eptdev_read_iter,
	.write_iter = psl_lrpc_eptdev_write_iter,
	.poll = psl_lrpc_eptdev_poll,
	.unlocked_ioctl = psl_lrpc_eptdev_ioctl,
	.compat_ioctl = compat_ptr_ioctl,
};

/* --------------------------------------------------- endpoint attributes */

static ssize_t name_show(struct device *dev, struct device_attribute *attr,
			 char *buf)
{
	return sysfs_emit(buf, "%s\n", dev_to_eptdev(dev)->chinfo.name);
}
static DEVICE_ATTR_RO(name);

static ssize_t src_show(struct device *dev, struct device_attribute *attr,
			char *buf)
{
	return sysfs_emit(buf, "%d\n", (int)READ_ONCE(dev_to_eptdev(dev)->chinfo.src));
}
static DEVICE_ATTR_RO(src);

static ssize_t dst_show(struct device *dev, struct device_attribute *attr,
			char *buf)
{
	return sysfs_emit(buf, "%d\n", (int)dev_to_eptdev(dev)->chinfo.dst);
}
static DEVICE_ATTR_RO(dst);

/* "%u": 4294967295 while the endpoint is not open (user libraries rely on it) */
static ssize_t addr_show(struct device *dev, struct device_attribute *attr,
			 char *buf)
{
	return sysfs_emit(buf, "%u\n", psl_lrpc_get_cur_addr(dev_to_eptdev(dev)));
}
static DEVICE_ATTR_RO(addr);

static ssize_t ept_name_show(struct device *dev, struct device_attribute *attr,
			     char *buf)
{
	return sysfs_emit(buf, "%s\n", dev_to_eptdev(dev)->ept_name);
}
static DEVICE_ATTR_RO(ept_name);

static ssize_t kernel_ept_show(struct device *dev, struct device_attribute *attr,
			       char *buf)
{
	return sysfs_emit(buf, "%d\n", dev_to_eptdev(dev)->kernel_ept);
}
static DEVICE_ATTR_RO(kernel_ept);

#define PSL_LRPC_STAT_ATTR(field)						\
static ssize_t field##_show(struct device *dev,					\
			    struct device_attribute *attr, char *buf)		\
{										\
	struct psl_lrpc_eptdev *e = dev_to_eptdev(dev);				\
										\
	return sysfs_emit(buf, "succ:%llu, fail:%llu\n",			\
			  (u64)atomic64_read(&e->field.succ),			\
			  (u64)atomic64_read(&e->field.fail));			\
}										\
static DEVICE_ATTR_RO(field)

PSL_LRPC_STAT_ATTR(tx_cnt);
PSL_LRPC_STAT_ATTR(tx_bytes);
PSL_LRPC_STAT_ATTR(rx_cnt);
PSL_LRPC_STAT_ATTR(rx_bytes);

#define PSL_LRPC_COUNTER_ATTR(attrname, field, prefix)				\
static ssize_t attrname##_show(struct device *dev,				\
			       struct device_attribute *attr, char *buf)	\
{										\
	return sysfs_emit(buf, prefix "%llu\n",					\
			  (u64)atomic64_read(&dev_to_eptdev(dev)->field));	\
}										\
static DEVICE_ATTR_RO(attrname)

PSL_LRPC_COUNTER_ATTR(cb_cnt, cb_cnt, "cb_cnt:");
PSL_LRPC_COUNTER_ATTR(cb_bytes, cb_bytes, "cb_bytes:");
PSL_LRPC_COUNTER_ATTR(connected_cnt, connected_cnt, "");
PSL_LRPC_COUNTER_ATTR(pcie_stall_cnt, stall_cnt, "");
PSL_LRPC_COUNTER_ATTR(epipe_cnt, epipe_cnt, "");

static ssize_t queue_depth_show(struct device *dev,
				struct device_attribute *attr, char *buf)
{
	return sysfs_emit(buf, "%u\n", skb_queue_len_lockless(&dev_to_eptdev(dev)->queue));
}
static DEVICE_ATTR_RO(queue_depth);

static ssize_t queue_depth_max_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	return sysfs_emit(buf, "%u\n", READ_ONCE(dev_to_eptdev(dev)->depth_max));
}
static DEVICE_ATTR_RO(queue_depth_max);

static struct attribute *psl_lrpc_eptdev_attrs[] = {
	&dev_attr_name.attr,
	&dev_attr_src.attr,
	&dev_attr_dst.attr,
	&dev_attr_addr.attr,
	&dev_attr_ept_name.attr,
	&dev_attr_kernel_ept.attr,
	&dev_attr_tx_cnt.attr,
	&dev_attr_rx_cnt.attr,
	&dev_attr_tx_bytes.attr,
	&dev_attr_rx_bytes.attr,
	&dev_attr_cb_cnt.attr,
	&dev_attr_cb_bytes.attr,
	&dev_attr_connected_cnt.attr,
	&dev_attr_queue_depth.attr,
	&dev_attr_queue_depth_max.attr,
	&dev_attr_pcie_stall_cnt.attr,
	&dev_attr_epipe_cnt.attr,
	NULL
};
ATTRIBUTE_GROUPS(psl_lrpc_eptdev);

/* ------------------------------------------- endpoint device life cycle */

static void psl_lrpc_eptdev_release_device(struct device *dev)
{
	struct psl_lrpc_eptdev *eptdev = dev_to_eptdev(dev);

	if (eptdev->name_id >= 0)
		ida_free(&psl_lrpc_ept_ida, eptdev->name_id);
	if (eptdev->minor >= 0)
		ida_free(&psl_lrpc_minor_ida, eptdev->minor);
	skb_queue_purge(&eptdev->queue);
	put_device(&eptdev->ctrl->dev);
	kfree(eptdev);
}

/*
 * Creates endpoint device literpc<M> below ctrl (ctrl_lock held). No check
 * for duplicate names or addresses (ABI). Returns the device or an ERR_PTR.
 */
static struct psl_lrpc_eptdev *
psl_lrpc_eptdev_create(struct psl_lrpc_ctrldev *ctrl, const char *name,
		       size_t name_len, u32 src, u32 dst, bool kernel_ept)
{
	struct psl_lrpc_eptdev *eptdev;
	struct device *dev;
	int ret;

	eptdev = kzalloc(sizeof(*eptdev), GFP_KERNEL);
	if (!eptdev)
		return ERR_PTR(-ENOMEM);

	memcpy(eptdev->ept_name, name, min_t(size_t, name_len, PSL_LRPC_EPT_NAME_SIZE));
	eptdev->ept_name[PSL_LRPC_EPT_NAME_SIZE] = '\0';
	/* the rpmsg channel info keeps the first 31 characters */
	memcpy(eptdev->chinfo.name, eptdev->ept_name, RPMSG_NAME_SIZE);
	eptdev->chinfo.name[RPMSG_NAME_SIZE - 1] = '\0';
	eptdev->chinfo.src = src;
	eptdev->chinfo.dst = dst;
	eptdev->req_src = src;
	eptdev->kernel_ept = kernel_ept;
	eptdev->rpdev = ctrl->rpdev;
	eptdev->ctrl = ctrl;
	eptdev->name_id = -1;
	eptdev->minor = -1;
	eptdev->rx_addr = U32_MAX;
	eptdev->cur_addr = U32_MAX;
	get_device(&ctrl->dev);

	mutex_init(&eptdev->ept_lock);
	spin_lock_init(&eptdev->queue_lock);
	skb_queue_head_init(&eptdev->queue);
	init_waitqueue_head(&eptdev->readq);

	dev = &eptdev->dev;
	device_initialize(dev);
	dev->class = &psl_lrpc_class;
	dev->parent = &ctrl->dev;	/* same class: directly below the ctrl dir */
	dev->groups = psl_lrpc_eptdev_groups;
	dev->release = psl_lrpc_eptdev_release_device;	/* frees from here on */
	dev_set_drvdata(dev, eptdev);

	cdev_init(&eptdev->cdev, &psl_lrpc_eptdev_fops);
	eptdev->cdev.owner = THIS_MODULE;

	ret = ida_alloc_range(&psl_lrpc_minor_ida, 0, PSL_LRPC_DEV_MAX - 1, GFP_KERNEL);
	if (ret < 0)
		goto err;
	eptdev->minor = ret;
	dev->devt = MKDEV(MAJOR(psl_lrpc_major), ret);

	ret = ida_alloc(&psl_lrpc_ept_ida, GFP_KERNEL);
	if (ret < 0)
		goto err;
	eptdev->name_id = ret;
	dev->id = ret;
	ret = dev_set_name(dev, PSL_LRPC_CLASS "%d", eptdev->name_id);
	if (ret)
		goto err;

	ret = cdev_device_add(&eptdev->cdev, dev);
	if (ret)
		goto err;

	dev_dbg(dev, "endpoint device %s src %d dst %d%s\n", eptdev->ept_name,
		(int)src, (int)dst, kernel_ept ? " (kernel)" : "");
	return eptdev;

err:
	put_device(dev);
	return ERR_PTR(ret);
}

/*
 * DESTROY ioctl and channel removal: destroy the rpmsg endpoint (returning
 * its address), wake readers, delete the node. Later read/write give -EPIPE,
 * poll EPOLLERR. Idempotent.
 */
static int psl_lrpc_eptdev_destroy(struct device *dev, void *data)
{
	struct psl_lrpc_eptdev *eptdev = dev_to_eptdev(dev);
	bool first;

	mutex_lock(&eptdev->ept_lock);
	first = !eptdev->destroyed;
	eptdev->destroyed = true;
	eptdev->rpdev = NULL;
	psl_lrpc_ept_close_locked(eptdev);
	mutex_unlock(&eptdev->ept_lock);

	/* wake up any blocked readers */
	wake_up_interruptible(&eptdev->readq);

	if (!first)
		return 0;

	cdev_device_del(&eptdev->cdev, &eptdev->dev);
	/*
	 * Release the name now (not at the last put): the next channel cycle
	 * must get literpc0.. again even if an old fd is still open. The minor
	 * is kept until the last reference (an open fd may still use the cdev).
	 */
	ida_free(&psl_lrpc_ept_ida, eptdev->name_id);
	eptdev->name_id = -1;
	put_device(&eptdev->dev);
	return 0;
}

/* -------------------------------------------------------- name service */

static int psl_lrpc_ns_match(struct device *dev, void *data)
{
	if (dev->class != &psl_lrpc_class)
		return 0;
	return !strcmp(dev_to_eptdev(dev)->ept_name, data);
}

static void psl_lrpc_ns_answer(struct psl_lrpc_ctrldev *ctrl,
			       struct psl_lrpc_eptdev *ns,
			       const struct psl_lrpc_ns_req *req)
{
	char want[sizeof(PSL_LRPC_NS_PREFIX) + PSL_LRPC_NS_NAME_MAX];
	const char *name = (const char *)req->data + PSL_LRPC_FRAME_HDR;
	struct psl_lrpc_ns_reply reply = { };
	u32 addr = PSL_LRPC_NS_NOT_FOUND;
	struct device *dev;
	size_t region;
	int ret;

	if (req->src == PSL_LRPC_NS_ADDR) {
		/* a name service never queries another one: no NS <-> NS ping-pong */
		atomic64_inc(&ctrl->ns_dropped);
		return;
	}
	if (req->len < PSL_LRPC_FRAME_HDR) {
		/* not a LiteRPC frame: no seqno to answer with */
		atomic64_inc(&ctrl->ns_dropped);
		dev_dbg_ratelimited(&ctrl->dev, "name query of %u bytes from 0x%x dropped\n",
				    req->len, req->src);
		return;
	}
	reply.seqno = req->data[0];

	/* valid name: a NUL within the first min(data length, 28) bytes */
	region = min_t(size_t, req->len - PSL_LRPC_FRAME_HDR, PSL_LRPC_NS_NAME_MAX);
	if (region && memchr(name, '\0', region)) {
		snprintf(want, sizeof(want), PSL_LRPC_NS_PREFIX "%s", name);
		/* first endpoint device with that name (creation order) */
		dev = device_find_child(&ctrl->dev, want, psl_lrpc_ns_match);
		if (dev) {
			struct psl_lrpc_eptdev *e = dev_to_eptdev(dev);
			u32 a = psl_lrpc_get_cur_addr(e);

			if (a != U32_MAX) {
				addr = a;
				atomic64_inc(&e->connected_cnt);
			}
			put_device(dev);
		}
		dev_dbg(&ctrl->dev, "name query '%s' from 0x%x: 0x%x\n",
			want, req->src, addr);
	} else {
		dev_dbg_ratelimited(&ctrl->dev, "malformed name query from 0x%x\n",
				    req->src);
	}
	put_unaligned_le32(addr, &reply.addr);

	if (psl_lrpc_stalled(ctrl)) {
		atomic64_inc(&ns->stall_cnt);
		atomic64_inc(&ctrl->ns_dropped);
		return;
	}

	mutex_lock(&ns->ept_lock);
	if (ns->ept) {
		ret = rpmsg_sendto(ns->ept, &reply, sizeof(reply), req->src);
		if (ret < 0) {
			atomic64_inc(&ns->tx_cnt.fail);
			dev_warn_ratelimited(&ctrl->dev, "name reply to 0x%x failed: %d\n",
					     req->src, ret);
		} else {
			atomic64_inc(&ns->tx_cnt.succ);
		}
	}
	mutex_unlock(&ns->ept_lock);
}

static void psl_lrpc_ns_work(struct work_struct *work)
{
	struct psl_lrpc_ctrldev *ctrl = container_of(work, struct psl_lrpc_ctrldev, ns_work);
	struct psl_lrpc_ns_req *req;
	unsigned long flags;

	for (;;) {
		spin_lock_irqsave(&ctrl->ns_lock, flags);
		req = list_first_entry_or_null(&ctrl->ns_reqs, struct psl_lrpc_ns_req, node);
		if (req) {
			list_del(&req->node);
			ctrl->ns_nr_reqs--;
		}
		spin_unlock_irqrestore(&ctrl->ns_lock, flags);
		if (!req)
			break;
		/* ctrl->ns is stable here: removal stops this work first */
		if (ctrl->ns)
			psl_lrpc_ns_answer(ctrl, ctrl->ns, req);
		kfree(req);
	}
}

/* rx callback of the name service endpoint: queue, answer from ns_work */
static int psl_lrpc_ns_cb(struct rpmsg_device *rpdev, void *buf, int len,
			  void *priv, u32 src)
{
	struct psl_lrpc_eptdev *ns = priv;
	struct psl_lrpc_ctrldev *ctrl = ns->ctrl;
	struct psl_lrpc_ns_req *req;
	unsigned long flags;
	bool queued = false;

	if (len < 0)
		return -EINVAL;
	atomic64_inc(&ns->cb_cnt);
	atomic64_add(len, &ns->cb_bytes);

	req = kzalloc(sizeof(*req), GFP_ATOMIC);
	if (!req) {
		atomic64_inc(&ns->rx_cnt.fail);
		return -ENOMEM;
	}
	req->src = src;
	req->len = len;
	/* keep header + 28 name bytes at most; data[] stays NUL terminated */
	memcpy(req->data, buf, min_t(size_t, len, sizeof(req->data) - 1));

	spin_lock_irqsave(&ctrl->ns_lock, flags);
	if (!ctrl->ns_stopped && ctrl->ns_nr_reqs < PSL_LRPC_NS_MAX_PENDING) {
		list_add_tail(&req->node, &ctrl->ns_reqs);
		ctrl->ns_nr_reqs++;
		queue_work(psl_lrpc_wq, &ctrl->ns_work);
		queued = true;
	}
	spin_unlock_irqrestore(&ctrl->ns_lock, flags);

	if (!queued) {
		atomic64_inc(&ctrl->ns_dropped);
		atomic64_inc(&ns->rx_cnt.fail);
		kfree(req);
		return -EBUSY;
	}
	atomic64_inc(&ns->rx_cnt.succ);
	return 0;
}

/* literpc<M> "svr-FIXED_ADDR_0", kernel endpoint at local address 0 (ctrl_lock held) */
static void psl_lrpc_ns_create(struct psl_lrpc_ctrldev *ctrl)
{
	struct psl_lrpc_eptdev *ns;
	int ret;

	ns = psl_lrpc_eptdev_create(ctrl, PSL_LRPC_NS_EPT_NAME,
				    sizeof(PSL_LRPC_NS_EPT_NAME), PSL_LRPC_NS_ADDR,
				    RPMSG_ADDR_ANY, true);
	if (IS_ERR(ns)) {
		dev_err(&ctrl->dev, "name service device: %ld\n", PTR_ERR(ns));
		return;
	}
	ctrl->ns = ns;
	mutex_lock(&ns->ept_lock);
	ret = psl_lrpc_ept_open_locked(ns, psl_lrpc_ns_cb);
	mutex_unlock(&ns->ept_lock);
	if (ret) {
		dev_err(&ctrl->dev, "name service at address %d: %d\n",
			PSL_LRPC_NS_ADDR, ret);
		ctrl->ns = NULL;
		psl_lrpc_eptdev_destroy(&ns->dev, NULL);
	}
}

static void psl_lrpc_ns_stop(struct psl_lrpc_ctrldev *ctrl)
{
	struct psl_lrpc_ns_req *req, *tmp;
	unsigned long flags;
	LIST_HEAD(drop);

	spin_lock_irqsave(&ctrl->ns_lock, flags);
	ctrl->ns_stopped = true;
	spin_unlock_irqrestore(&ctrl->ns_lock, flags);

	cancel_work_sync(&ctrl->ns_work);

	spin_lock_irqsave(&ctrl->ns_lock, flags);
	list_splice_init(&ctrl->ns_reqs, &drop);
	ctrl->ns_nr_reqs = 0;
	spin_unlock_irqrestore(&ctrl->ns_lock, flags);
	list_for_each_entry_safe(req, tmp, &drop, node)
		kfree(req);
}

/* ------------------------------------------------------- control device */

static int psl_lrpc_ctrldev_open(struct inode *inode, struct file *filp)
{
	struct psl_lrpc_ctrldev *ctrl = cdev_to_ctrldev(inode->i_cdev);

	get_device(&ctrl->dev);
	filp->private_data = ctrl;
	return 0;
}

static int psl_lrpc_ctrldev_release(struct inode *inode, struct file *filp)
{
	struct psl_lrpc_ctrldev *ctrl = filp->private_data;

	put_device(&ctrl->dev);
	return 0;
}

static long psl_lrpc_ctrldev_ioctl(struct file *fp, unsigned int cmd,
				   unsigned long arg)
{
	struct psl_lrpc_ctrldev *ctrl = fp->private_data;
	struct psl_lrpc_endpoint_info info;
	struct psl_lrpc_eptdev *eptdev;
	int ret = 0;

	/* the command is checked before the argument is copied */
	if (cmd != PSL_LRPC_CREATE_EPT_IOCTL)
		return -EINVAL;
	if (copy_from_user(&info, (void __user *)arg, sizeof(info)))
		return -EFAULT;

	mutex_lock(&ctrl->ctrl_lock);
	if (!ctrl->rpdev) {
		ret = -ENODEV;
	} else {
		eptdev = psl_lrpc_eptdev_create(ctrl, info.name, sizeof(info.name),
						info.src, info.dst, false);
		if (IS_ERR(eptdev))
			ret = PTR_ERR(eptdev);
	}
	mutex_unlock(&ctrl->ctrl_lock);
	return ret;
}

static const struct file_operations psl_lrpc_ctrldev_fops = {
	.owner = THIS_MODULE,
	.open = psl_lrpc_ctrldev_open,
	.release = psl_lrpc_ctrldev_release,
	.unlocked_ioctl = psl_lrpc_ctrldev_ioctl,
	.compat_ioctl = compat_ptr_ioctl,
};

static ssize_t addr_used_count_show(struct device *dev,
				    struct device_attribute *attr, char *buf)
{
	struct psl_lrpc_addrs *a = &dev_to_ctrldev(dev)->addrs;
	unsigned int n;

	mutex_lock(&a->lock);
	n = a->nr_used;
	mutex_unlock(&a->lock);
	return sysfs_emit(buf, "%u\n", n);
}
static DEVICE_ATTR_RO(addr_used_count);

static ssize_t addr_released_list_count_show(struct device *dev,
					     struct device_attribute *attr,
					     char *buf)
{
	struct psl_lrpc_addrs *a = &dev_to_ctrldev(dev)->addrs;
	unsigned int n;

	mutex_lock(&a->lock);
	n = a->rel_count;
	mutex_unlock(&a->lock);
	return sysfs_emit(buf, "%u\n", n);
}
static DEVICE_ATTR_RO(addr_released_list_count);

static struct attribute *psl_lrpc_ctrldev_attrs[] = {
	&dev_attr_addr_used_count.attr,
	&dev_attr_addr_released_list_count.attr,
	NULL
};
ATTRIBUTE_GROUPS(psl_lrpc_ctrldev);

static void psl_lrpc_ctrldev_release_device(struct device *dev)
{
	struct psl_lrpc_ctrldev *ctrl = dev_to_ctrldev(dev);

	if (ctrl->name_id >= 0)
		ida_free(&psl_lrpc_ctrl_ida, ctrl->name_id);
	if (ctrl->minor >= 0)
		ida_free(&psl_lrpc_minor_ida, ctrl->minor);
	mutex_destroy(&ctrl->addrs.lock);
	kfree(ctrl);
}

static int psl_lrpc_probe(struct rpmsg_device *rpdev)
{
	struct psl_lrpc_ctrldev *ctrl;
	struct device *dev;
	int ret;

	ctrl = kzalloc(sizeof(*ctrl), GFP_KERNEL);
	if (!ctrl)
		return -ENOMEM;

	ctrl->rpdev = rpdev;
	ctrl->vivian = psl_vivian_from_dev(&rpdev->dev);
	ctrl->name_id = -1;
	ctrl->minor = -1;
	mutex_init(&ctrl->ctrl_lock);
	spin_lock_init(&ctrl->vivian_lock);
	psl_lrpc_addrs_init(&ctrl->addrs);
	spin_lock_init(&ctrl->ns_lock);
	INIT_LIST_HEAD(&ctrl->ns_reqs);
	INIT_WORK(&ctrl->ns_work, psl_lrpc_ns_work);

	dev = &ctrl->dev;
	device_initialize(dev);
	dev->parent = &rpdev->dev;	/* device/name = the rpmsg core "name" attribute */
	dev->class = &psl_lrpc_class;
	dev->groups = psl_lrpc_ctrldev_groups;
	dev->release = psl_lrpc_ctrldev_release_device;	/* frees from here on */

	cdev_init(&ctrl->cdev, &psl_lrpc_ctrldev_fops);
	ctrl->cdev.owner = THIS_MODULE;

	ret = ida_alloc_range(&psl_lrpc_minor_ida, 0, PSL_LRPC_DEV_MAX - 1, GFP_KERNEL);
	if (ret < 0)
		goto err;
	ctrl->minor = ret;
	dev->devt = MKDEV(MAJOR(psl_lrpc_major), ret);

	ret = ida_alloc(&psl_lrpc_ctrl_ida, GFP_KERNEL);
	if (ret < 0)
		goto err;
	ctrl->name_id = ret;
	dev->id = ret;
	ret = dev_set_name(dev, PSL_LRPC_CLASS "_ctrl%d", ctrl->name_id);
	if (ret)
		goto err;

	/*
	 * ctrl_lock across both: a CREATE through the new node waits until
	 * the name-service endpoint exists, so it is always literpc<first>.
	 */
	mutex_lock(&ctrl->ctrl_lock);
	ret = cdev_device_add(&ctrl->cdev, dev);
	if (ret) {
		mutex_unlock(&ctrl->ctrl_lock);
		goto err;
	}

	dev_set_drvdata(&rpdev->dev, ctrl);

	psl_lrpc_ns_create(ctrl);	/* failure is reported, not fatal */
	mutex_unlock(&ctrl->ctrl_lock);

	dev_info(&rpdev->dev, "%s ready (%s target, name service %s, stall source %s)\n",
		 dev_name(dev), PSL_TARGET_NAME,
		 ctrl->ns ? dev_name(&ctrl->ns->dev) : "none",
		 ctrl->vivian ? "psl_vivian" : "none");
	return 0;

err:
	put_device(dev);
	return ret;
}

static void psl_lrpc_remove(struct rpmsg_device *rpdev)
{
	struct psl_lrpc_ctrldev *ctrl = dev_get_drvdata(&rpdev->dev);
	unsigned long flags;
	int ret;

	psl_lrpc_ns_stop(ctrl);

	mutex_lock(&ctrl->ctrl_lock);
	ctrl->rpdev = NULL;
	/* destroy all endpoint devices, the name service included */
	ret = device_for_each_child(&ctrl->dev, NULL, psl_lrpc_eptdev_destroy);
	if (ret)
		dev_warn(&rpdev->dev, "failed to destroy endpoints: %d\n", ret);
	ctrl->ns = NULL;
	mutex_unlock(&ctrl->ctrl_lock);

	spin_lock_irqsave(&ctrl->vivian_lock, flags);
	ctrl->vivian = NULL;
	spin_unlock_irqrestore(&ctrl->vivian_lock, flags);

	dev_info(&rpdev->dev, "%s removed\n", dev_name(&ctrl->dev));
	cdev_device_del(&ctrl->cdev, &ctrl->dev);
	ida_free(&psl_lrpc_ctrl_ida, ctrl->name_id);	/* next cycle: ctrl0 again */
	ctrl->name_id = -1;
	put_device(&ctrl->dev);
}

static const struct rpmsg_device_id psl_lrpc_id_table[] = {
	{ .name = PSL_LRPC_CHANNEL },
	{ },
};
MODULE_DEVICE_TABLE(rpmsg, psl_lrpc_id_table);

/* no .callback: the rpmsg core creates no default endpoint for the channel */
static struct rpmsg_driver psl_lrpc_driver = {
	.drv.name = KBUILD_MODNAME,
	.id_table = psl_lrpc_id_table,
	.probe = psl_lrpc_probe,
	.remove = psl_lrpc_remove,
};

static int __init psl_lrpc_init(void)
{
	int ret;

	BUILD_BUG_ON(sizeof(struct psl_lrpc_endpoint_info) != 136);
	BUILD_BUG_ON(PSL_LRPC_CREATE_EPT_IOCTL != 0x4088b501);
	BUILD_BUG_ON(PSL_LRPC_DESTROY_EPT_IOCTL != 0xb502);
	BUILD_BUG_ON(sizeof(struct psl_lrpc_ns_reply) != 12);
	BUILD_BUG_ON(PSL_LRPC_WRITE_MAX != PSL_LRPC_ADDR_HDR + PSL_RPMSG_BUF_SIZE - 16);

	ret = alloc_chrdev_region(&psl_lrpc_major, 0, PSL_LRPC_DEV_MAX, PSL_LRPC_CLASS);
	if (ret < 0) {
		pr_err("failed to allocate char dev region: %d\n", ret);
		return ret;
	}

	ret = class_register(&psl_lrpc_class);
	if (ret) {
		pr_err("failed to register class %s: %d\n", PSL_LRPC_CLASS, ret);
		goto free_region;
	}

	psl_lrpc_wq = alloc_ordered_workqueue("psl_literpc_ns", 0);
	if (!psl_lrpc_wq) {
		ret = -ENOMEM;
		goto free_class;
	}

	psl_lrpc_debugfs = debugfs_create_dir(KBUILD_MODNAME, NULL);
	debugfs_create_bool("force_stall", 0644, psl_lrpc_debugfs, &psl_lrpc_force_stall);

	ret = register_rpmsg_driver(&psl_lrpc_driver);
	if (ret < 0) {
		pr_err("failed to register rpmsg driver: %d\n", ret);
		goto free_wq;
	}
	pr_info("registered (%s target, channel %s)\n", PSL_TARGET_NAME, PSL_LRPC_CHANNEL);
	return 0;

free_wq:
	debugfs_remove(psl_lrpc_debugfs);
	destroy_workqueue(psl_lrpc_wq);
free_class:
	class_unregister(&psl_lrpc_class);
free_region:
	unregister_chrdev_region(psl_lrpc_major, PSL_LRPC_DEV_MAX);
	return ret;
}
module_init(psl_lrpc_init);

static void __exit psl_lrpc_exit(void)
{
	unregister_rpmsg_driver(&psl_lrpc_driver);
	debugfs_remove(psl_lrpc_debugfs);
	destroy_workqueue(psl_lrpc_wq);
	class_unregister(&psl_lrpc_class);
	unregister_chrdev_region(psl_lrpc_major, PSL_LRPC_DEV_MAX);
}
module_exit(psl_lrpc_exit);

MODULE_DESCRIPTION("LiteRPC character device ABI and AP name service (clean-room, stage B)");
MODULE_LICENSE("GPL");
