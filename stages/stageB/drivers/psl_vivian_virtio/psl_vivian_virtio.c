// SPDX-License-Identifier: GPL-2.0
/*
 * psl_vivian_virtio - B3: virtio transport (remoteproc_virtio style) over the
 * Vivian A55 resource table (region 15), the IPC channels (4,0) / (2,c) and
 * the AP's coherent DMA memory.
 *
 * Specification (clean room): docs/driver-plan.md 5 (steps 1-9), 1.4, 9;
 * docs/p0-dep-copro_virtio.md (C)1-9, 3.1-3.4, 4.2-4.7, 5, 8;
 * docs/device-spec.md 8, 9. Interfaces: include/psl_vivian.h,
 * include/psl_vivian_mbox.h, psl_compat.h (the only target difference:
 * how the rpmsg buffer size 1024 reaches the rpmsg bus driver).
 *
 * Flow of one link cycle (= one binding of the psl_vivian.virtio aux device):
 *  1. probe binds a mailbox client to (4,0). The controller (B2a) owns MSI 11,
 *     keeps messages that arrive before a client binds and replays them, then
 *     drains the ring once, at bind time: that is the stock "synchronous read
 *     at online" (C)1, so a 0xa55 sent before this driver bound is not lost.
 *  2. Word 0xa55 on (4,0) -> rsc_work: snapshot of the table, every check
 *     before any use (psl_vv_rsc.h). A bad table is reported and the driver
 *     keeps waiting for the next 0xa55 (the remote may fix and resend).
 *     0xa55 after the virtio device exists is ignored and counted; it never
 *     re-runs the bring-up (no stock-like reentrancy window: 0xa55 and the vq
 *     notifications share one channel callback, dispatched by word value).
 *  3. Bring-up: mailbox client on the kick channel (2, peer_ipc_rx_chan),
 *     virtio_device (id 7, parent = PCI device = DMA device, legacy: only
 *     VIRTIO_F_ACCESS_PLATFORM), register_virtio_device().
 *  4. The rpmsg bus driver (psl_virtio_rpmsg_bus on mainline, the signed stock
 *     virtio_rpmsg_bus on stock) probes: find_vqs (2 vrings, PAGE_ALIGN'ed
 *     coherent DMA each, {num, align} then dma written to the table), status
 *     0,1,3, DRIVER_OK (buffer length, buffer DMA address, then status 7).
 *  5. DRIVER_OK queues chan_work: it finds the rpmsg_ctrl device the bus
 *     driver registers below the virtio device and creates every channel of
 *     the table with rpmsg_create_channel(), retrying every 100 ms for up to
 *     30 s (also triggered by BUS_NOTIFY_BOUND_DRIVER for our virtio device:
 *     the bus driver may be loaded after this module). Then vq notifications
 *     (words 1 / 2 on (4,0)) are let through to vring_interrupt() (from a
 *     workqueue, never in the mailbox callback) and both vqs are processed
 *     once to pick up notifications that arrived meanwhile ((C)8).
 *  6. Kick = word (1 << vq index) on the kick channel, non-blocking.
 *  7. remove: channels released, virtio device unregistered (vrings freed by
 *     del_vqs), kick channel drained and freed, (4,0) freed. The next binding
 *     (PCI remove / rescan) starts again at 1.
 * Premapped vrings are not used (PSL_VQ_PREMAPPED = 0, driver-plan 0): the DMA
 * API maps the rpmsg buffers; with dma-direct the descriptor address equals
 * bufs_dma + offset as the remote requires (device-spec 9.1).
 */
#include <linux/atomic.h>
#include <linux/auxiliary_bus.h>
#include <linux/bits.h>
#include <linux/debugfs.h>
#include <linux/device.h>
#include <linux/io.h>
#include <linux/jiffies.h>
#include <linux/mailbox_client.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/rpmsg.h>
#include <linux/seq_file.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/virtio.h>
#include <linux/virtio_config.h>
#include <linux/virtio_ids.h>
#include <linux/virtio_ring.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"
#include "psl_vivian_mbox.h"
#include "psl_vv_rsc.h"

/*
 * Exported by drivers/rpmsg/rpmsg_core.c (EXPORT_SYMBOL, both targets) but
 * declared in the subsystem-private drivers/rpmsg/rpmsg_internal.h.
 */
struct rpmsg_device *rpmsg_create_channel(struct rpmsg_device *rpdev,
					  struct rpmsg_channel_info *chinfo);
int rpmsg_release_channel(struct rpmsg_device *rpdev,
			  struct rpmsg_channel_info *chinfo);
#define psl_to_rpmsg_device(d)	container_of(d, struct rpmsg_device, dev)

#define PSL_VV_A55_WORD		0xa55	/* resource table ready, (4,0) */
#define PSL_VV_NR_VQS		2	/* 0 = "input" (AP rx), 1 = "output" (AP tx) */
#define PSL_VV_CHAN_RETRY_MS	100
#define PSL_VV_CHAN_TIMEOUT_MS	30000
#define PSL_VV_KICK_DRAIN_MS	2000	/* > the controller's 1 s internal send wait */

/*
 * Leading members of struct virtproc_info of the rpmsg bus driver, reached
 * through vdev->priv at DRIVER_OK only (driver-plan 5 step 5). Same layout in
 * mainline 6.12.58 virtio_rpmsg_bus.c (hence in psl_virtio_rpmsg_bus) and in
 * the signed stock module (BTF, p0-dep-copro_virtio.md 4.6);
 * test/abi-check.sh re-checks both. This driver imports nothing from the
 * rpmsg bus module, so the load order of the two is free.
 */
struct psl_vrb_info {
	struct virtio_device *vdev;
	struct virtqueue *rvq, *svq;
	void *rbufs, *sbufs;
	unsigned int num_bufs;
	unsigned int buf_size;
	int last_sbuf;
	dma_addr_t bufs_dma;
};
static_assert(offsetof(struct psl_vrb_info, rvq) == 0x08);
static_assert(offsetof(struct psl_vrb_info, svq) == 0x10);
static_assert(offsetof(struct psl_vrb_info, rbufs) == 0x18);
static_assert(offsetof(struct psl_vrb_info, num_bufs) == 0x28);
static_assert(offsetof(struct psl_vrb_info, buf_size) == 0x2c);
static_assert(offsetof(struct psl_vrb_info, bufs_dma) == 0x38);

enum psl_vv_state {
	PSL_VV_WAIT_A55 = 0,	/* listening on (4,0) */
	PSL_VV_READY,		/* virtio device registered for this cycle */
};

struct psl_vv_ring {
	struct virtqueue *vq;	/* protected by psl_vv.lock */
	void *cpu;
	dma_addr_t dma;
	size_t size;
};

/* One kick message per vq: the word never changes, so a queued copy can be shared. */
struct psl_vv_kick {
	struct psl_ipc_msg msg;
	atomic_t queued;	/* in the mailbox queue, not yet handed to the controller */
};

struct psl_vv_stats {
	atomic_t a55;			/* 0xa55 words received */
	atomic_t a55_ignored;		/* ... while the virtio device existed */
	atomic_t rsc_errors;		/* tables rejected */
	atomic_t notify[2];		/* words 1 / 2 received with the vq present */
	atomic_t notify_early;		/* words 1 / 2 before the vqs existed */
	atomic_t notify_bad;		/* any other word */
	atomic_t kicks;			/* kick messages queued */
	atomic_t kicks_coalesced;	/* kicks merged into an unsent queued one */
	atomic_t kick_errors;		/* mbox_send_message() failed */
	atomic_t txdone_errors;		/* controller reported a failed send */
	atomic_t chan_created;		/* rpmsg channels created (all cycles) */
	atomic_t chan_failed;
};

struct psl_vv {
	struct auxiliary_device *adev;
	struct device *dev;		/* &adev->dev (messages, mailbox clients) */
	struct psl_vivian *v;
	void __iomem *tbl;		/* region 15 */
	u32 tbl_size;

	spinlock_t lock;		/* state, dying, notify gating, ring[].vq, link_dead */
	struct mutex mutex;		/* bring-up, channel creation, teardown */
	enum psl_vv_state state;
	bool dying;
	bool notify_enabled;		/* channels handled: notifications reach the vqs */
	bool link_dead;			/* status byte read 0xff */
	unsigned long chan_deadline;

	struct workqueue_struct *wq;
	struct work_struct rsc_work;
	struct work_struct vq_work[PSL_VV_NR_VQS];
	struct delayed_work chan_work;

	struct mbox_client rx_cl;
	struct mbox_chan *rx_chan;	/* (4,0): 0xa55 + vq notifications */
	struct mbox_client kick_cl;
	struct mbox_chan *kick_chan;	/* (2, peer_ipc_rx_chan) */
	struct psl_vv_kick kick[PSL_VV_NR_VQS];
	atomic_t kicks_inflight;
	wait_queue_head_t kick_wq;

	u8 snap[PSL_VV_RSC_SNAP_LEN];	/* table snapshot (rsc_work, under mutex) */
	struct psl_vv_rsc rsc;		/* validated table of this cycle */
	int last_rsc_err;
	struct virtio_device *vdev;
	const struct bus_type *bus;	/* bus of vdev, for the bind notifier */
	struct notifier_block nb;
	bool nb_registered;
	struct psl_vv_ring ring[PSL_VV_NR_VQS];

	struct psl_vv_stats st;
	struct dentry *dbg;
};

struct psl_vv_vdev {
	struct virtio_device vdev;
	struct psl_vv *vv;
};

static struct dentry *psl_vv_dbg_root;

static struct psl_vv *vdev_to_vv(struct virtio_device *vdev)
{
	return container_of(vdev, struct psl_vv_vdev, vdev)->vv;
}

static bool psl_vv_is_dying(struct psl_vv *vv)
{
	unsigned long flags;
	bool d;

	spin_lock_irqsave(&vv->lock, flags);
	d = vv->dying;
	spin_unlock_irqrestore(&vv->lock, flags);
	return d;
}

/* (Re)arms the channel-creation work unless the device is going away. */
static void psl_vv_queue_chan_work(struct psl_vv *vv)
{
	unsigned long flags;

	spin_lock_irqsave(&vv->lock, flags);
	if (!vv->dying) {
		vv->chan_deadline = jiffies + msecs_to_jiffies(PSL_VV_CHAN_TIMEOUT_MS);
		mod_delayed_work(vv->wq, &vv->chan_work, 0);
	}
	spin_unlock_irqrestore(&vv->lock, flags);
}

/* ------------------------------------------------------- virtio config ops */

/* Status access is refused while the link is stalled or dead ((C)3, 4.3). */
static bool psl_vv_status_blocked(struct psl_vv *vv, const char *op, u8 val)
{
	if (psl_vivian_stalled(vv->v)) {
		dev_warn_ratelimited(vv->dev, "PCIe stalled: virtio %s %#x refused\n", op, val);
		return true;
	}
	if (READ_ONCE(vv->link_dead)) {
		dev_warn_ratelimited(vv->dev, "PCIe link dead: virtio %s %#x refused\n", op, val);
		return true;
	}
	return false;
}

static u8 psl_vv_get_status(struct virtio_device *vdev)
{
	struct psl_vv *vv = vdev_to_vv(vdev);
	u8 s;

	if (psl_vivian_stalled(vv->v) || READ_ONCE(vv->link_dead))
		return 0;
	s = readb(vv->tbl + PSL_VV_RSC_STATUS);
	if (s == 0xff) {
		/*
		 * All ones: BAR reads after link down. The stock driver hands 0xff
		 * to the virtio core (which then WARNs in virtio_dev_remove());
		 * here the status reads as 0 and all further status writes of this
		 * link cycle are refused (the stock driver refuses status 0xff).
		 */
		WRITE_ONCE(vv->link_dead, true);
		dev_err(vv->dev, "virtio status reads 0xff: PCIe link down, status writes disabled for this link cycle\n");
		return 0;
	}
	return s;
}

static void psl_vv_set_status(struct virtio_device *vdev, u8 status)
{
	struct psl_vv *vv = vdev_to_vv(vdev);

	if (psl_vv_status_blocked(vv, "set_status", status))
		return;
	if (status == 0xff) {
		dev_err(vv->dev, "virtio status 0xff (PCIe died): not written\n");
		return;
	}
	if ((status & VIRTIO_CONFIG_S_DRIVER_OK) && vdev->priv) {
		const struct psl_vrb_info *vrp = vdev->priv;

		/*
		 * Sanity check of the layout mirror at run time: the bus driver's
		 * private data must point back at this device and describe a
		 * non-empty buffer block inside the 32-bit DMA range.
		 */
		if (vrp->vdev != vdev || !vrp->bufs_dma || !vrp->num_bufs ||
		    !vrp->buf_size || vrp->num_bufs > 4096 || vrp->buf_size > SZ_64K ||
		    vrp->bufs_dma + (u64)vrp->num_bufs * vrp->buf_size > BIT_ULL(32)) {
			dev_err(vv->dev, "rpmsg bus private data not as expected (vdev %s, bufs %pad, %u x %u): buffer block not published\n",
				vrp->vdev == vdev ? "ok" : "mismatch", &vrp->bufs_dma,
				vrp->num_bufs, vrp->buf_size);
		} else {
			/* stock order and widths ((C)4, p0-dep-copro_virtio.md 4.6, 8 #17-19) */
			writel(vrp->num_bufs * vrp->buf_size, vv->tbl + PSL_VV_RSC_BUFS_LEN);
			writeq(vrp->bufs_dma, vv->tbl + PSL_VV_RSC_BUFS_DMA);
		}
	}
	writeb(status, vv->tbl + PSL_VV_RSC_STATUS);
	if (status & VIRTIO_CONFIG_S_DRIVER_OK)
		psl_vv_queue_chan_work(vv);
}

static void psl_vv_reset(struct virtio_device *vdev)
{
	struct psl_vv *vv = vdev_to_vv(vdev);
	unsigned long flags;

	/* the bus driver is (re)starting or going away: its channels are gone */
	spin_lock_irqsave(&vv->lock, flags);
	vv->notify_enabled = false;
	spin_unlock_irqrestore(&vv->lock, flags);
	if (psl_vv_status_blocked(vv, "reset", 0)) {
		/*
		 * The device was not reset, yet the bus driver frees the vrings
		 * and its buffers next: stop Vivian's DMA first (bus mastering
		 * off; a new link cycle brings it back). Not needed when the link
		 * is dead.
		 */
		if (!READ_ONCE(vv->link_dead))
			psl_vivian_dma_quiesce(vv->v);
		return;
	}
	writeb(0, vv->tbl + PSL_VV_RSC_STATUS);
}

/*
 * Config space. Mainline: { __le32 buf_size = 1024 } at offset 0, read by
 * psl_virtio_rpmsg_bus (patch 0001). Stock: no config space (the stock VRB
 * takes vdev->buf_size, psl_compat.h); every byte reads as 0.
 */
static void psl_vv_get(struct virtio_device *vdev, unsigned int offset,
		       void *buf, unsigned int len)
{
	u8 cfg[4] = { 0 };
	u8 *out = buf;
	unsigned int i;

	if (PSL_VDEV_CONFIG_BUF_SIZE) {
		__le32 v = cpu_to_le32(PSL_RPMSG_BUF_SIZE);

		memcpy(cfg, &v, sizeof(cfg));
	}
	for (i = 0; i < len; i++)
		out[i] = (offset < sizeof(cfg) && i < sizeof(cfg) - offset) ?
			 cfg[offset + i] : 0;
}

static void psl_vv_set(struct virtio_device *vdev, unsigned int offset,
		       const void *buf, unsigned int len)
{
	/* read-only config space */
}

static u64 psl_vv_get_features(struct virtio_device *vdev)
{
	/* legacy device: no VERSION_1, no EVENT_IDX / INDIRECT, no F_NS ((C)3) */
	return BIT_ULL(VIRTIO_F_ACCESS_PLATFORM);
}

static int psl_vv_finalize_features(struct virtio_device *vdev)
{
	return 0;
}

static bool psl_vv_notify(struct virtqueue *vq)
{
	struct psl_vv *vv = vdev_to_vv(vq->vdev);
	struct psl_vv_kick *k;
	int ret;

	if (vq->index >= PSL_VV_NR_VQS || !vv->kick_chan)
		return false;
	k = &vv->kick[vq->index];
	/* a kick for this vq that the controller has not taken yet covers this one */
	if (atomic_xchg(&k->queued, 1)) {
		atomic_inc(&vv->st.kicks_coalesced);
		return true;
	}
	atomic_inc(&vv->kicks_inflight);
	ret = mbox_send_message(vv->kick_chan, &k->msg);
	if (ret < 0) {
		atomic_set(&k->queued, 0);
		if (atomic_dec_return(&vv->kicks_inflight) <= 0)
			wake_up(&vv->kick_wq);
		atomic_inc(&vv->st.kick_errors);
		dev_err_ratelimited(vv->dev, "kick vq%u on (2,%u) failed: %d\n",
				    vq->index, vv->rsc.peer_rx_chan, ret);
		return false;
	}
	atomic_inc(&vv->st.kicks);
	return true;
}

static void psl_vv_kick_prepare(struct mbox_client *cl, void *mssg)
{
	struct psl_vv_kick *k = container_of((struct psl_ipc_msg *)mssg,
					     struct psl_vv_kick, msg);

	atomic_set(&k->queued, 0);
}

static void psl_vv_kick_done(struct mbox_client *cl, void *mssg, int r)
{
	struct psl_vv *vv = container_of(cl, struct psl_vv, kick_cl);

	if (r) {
		atomic_inc(&vv->st.txdone_errors);
		dev_warn_ratelimited(vv->dev, "kick on (2,%u) not taken by the remote: %d\n",
				     vv->rsc.peer_rx_chan, r);
	}
	if (atomic_dec_return(&vv->kicks_inflight) <= 0)
		wake_up(&vv->kick_wq);
}

static void psl_vv_free_ring(struct psl_vv *vv, unsigned int i)
{
	struct psl_vv_ring *r = &vv->ring[i];

	if (r->cpu)
		psl_vivian_dma_free(vv->v, r->size, r->cpu, r->dma);
	r->cpu = NULL;
	r->dma = 0;
	r->size = 0;
}

static void psl_vv_del_vqs(struct virtio_device *vdev)
{
	struct psl_vv *vv = vdev_to_vv(vdev);
	struct virtqueue *vq, *n;
	unsigned long flags;
	unsigned int i;

	/* stop dispatching to the vqs and wait for running vring_interrupt()s */
	spin_lock_irqsave(&vv->lock, flags);
	for (i = 0; i < PSL_VV_NR_VQS; i++)
		vv->ring[i].vq = NULL;
	spin_unlock_irqrestore(&vv->lock, flags);
	for (i = 0; i < PSL_VV_NR_VQS; i++)
		cancel_work_sync(&vv->vq_work[i]);

	list_for_each_entry_safe(vq, n, &vdev->vqs, list) {
		unsigned int left = 0;

		/*
		 * Buffers still in the ring are DMA-mapped by virtio_ring (no
		 * premapped vqs, driver-plan 0) and the rpmsg bus driver frees its
		 * buffer block after del_vqs without detaching them (mainline and
		 * stock): unmap them here, the bus driver has reset the device and
		 * ignores the tokens. Without this every link cycle leaks up to 512
		 * streaming mappings (DMA_API_DEBUG: "overlapping mappings").
		 */
		while (virtqueue_detach_unused_buf(vq))
			left++;
		if (left)
			dev_dbg(vv->dev, "vq%u: %u unused buffer(s) unmapped\n", vq->index, left);
		i = vq->index;
		vring_del_virtqueue(vq);
		if (i < PSL_VV_NR_VQS)
			psl_vv_free_ring(vv, i);
	}
	/* the vring fields of the table are not cleared, like the stock driver (4.5) */
}

static struct virtqueue *psl_vv_setup_vq(struct psl_vv *vv, struct virtio_device *vdev,
					 unsigned int i, struct virtqueue_info *info)
{
	struct psl_vv_ring *r = &vv->ring[i];
	struct virtqueue *vq;
	unsigned long flags;
	u32 num, align;
	int e;

	/* num / align are read here, per vq, like the stock driver (3.2), and re-checked */
	num = readl(vv->tbl + PSL_VV_RSC_NUM);
	align = readl(vv->tbl + PSL_VV_RSC_ALIGN);
	e = psl_vv_vring_geom_check(num, align);
	if (e) {
		dev_err(vv->dev, "vq%u: num %#x align %#x: %s\n", i, num, align,
			psl_vv_rsc_strerror(e));
		return ERR_PTR(-EINVAL);
	}
	r->size = PAGE_ALIGN(vring_size(num, align));
	r->cpu = psl_vivian_dma_alloc(vv->v, r->size, &r->dma, GFP_KERNEL);
	if (!r->cpu) {
		r->size = 0;
		return ERR_PTR(-ENOMEM);
	}
	memset(r->cpu, 0, r->size);
	/* {num, align} as one 64-bit store, then the ring DMA address ((C)4, 4.4) */
	writeq(((u64)align << 32) | num, vv->tbl + PSL_VV_RSC_VRING_NUM_ALIGN(i));
	writeq(r->dma, vv->tbl + PSL_VV_RSC_VRING_DMA(i));
	vq = vring_new_virtqueue(i, num, align, vdev, false, info->ctx, r->cpu,
				 psl_vv_notify, info->callback, info->name);
	if (!vq) {
		dev_err(vv->dev, "vq%u (%s): vring_new_virtqueue failed\n", i, info->name);
		psl_vv_free_ring(vv, i);
		return ERR_PTR(-ENOMEM);
	}
	if (PSL_VQ_PREMAPPED)
		virtqueue_set_dma_premapped(vq);
	spin_lock_irqsave(&vv->lock, flags);
	r->vq = vq;
	spin_unlock_irqrestore(&vv->lock, flags);
	dev_dbg(vv->dev, "vq%u %s: num %u align %u ring %pad size %zu\n", i, info->name,
		num, align, &r->dma, r->size);
	return vq;
}

static int psl_vv_find_vqs(struct virtio_device *vdev, unsigned int nvqs,
			   struct virtqueue *vqs[], struct virtqueue_info vqs_info[],
			   struct irq_affinity *desc)
{
	struct psl_vv *vv = vdev_to_vv(vdev);
	unsigned int i, qi = 0;
	int ret;

	for (i = 0; i < nvqs; i++) {
		if (!vqs_info[i].name) {	/* unused entries take no index */
			vqs[i] = NULL;
			continue;
		}
		if (qi >= PSL_VV_NR_VQS) {
			dev_err(vv->dev, "find_vqs: more than %d virtqueues requested\n",
				PSL_VV_NR_VQS);
			ret = -EINVAL;
			goto err;
		}
		vqs[i] = psl_vv_setup_vq(vv, vdev, qi++, &vqs_info[i]);
		if (IS_ERR(vqs[i])) {
			ret = PTR_ERR(vqs[i]);
			goto err;
		}
	}
	return 0;
err:
	psl_vv_del_vqs(vdev);
	return ret;
}

static const struct virtio_config_ops psl_vv_config_ops = {
	.get = psl_vv_get,
	.set = psl_vv_set,
	.get_status = psl_vv_get_status,
	.set_status = psl_vv_set_status,
	.reset = psl_vv_reset,
	.find_vqs = psl_vv_find_vqs,
	.del_vqs = psl_vv_del_vqs,
	.get_features = psl_vv_get_features,
	.finalize_features = psl_vv_finalize_features,
};

/* ------------------------------------------------- (4,0) and vq dispatch */

static void psl_vv_rx(struct mbox_client *cl, void *mssg)
{
	struct psl_vv *vv = container_of(cl, struct psl_vv, rx_cl);
	const struct psl_ipc_msg *m = mssg;
	bool ignored = false, bad = false;
	unsigned long flags;
	unsigned int q;
	u32 w;

	if (!m || m->n < 1)
		return;
	w = m->w[0];
	spin_lock_irqsave(&vv->lock, flags);
	if (vv->dying)
		goto out;
	switch (w) {
	case PSL_VV_A55_WORD:
		atomic_inc(&vv->st.a55);
		if (vv->state == PSL_VV_READY) {
			atomic_inc(&vv->st.a55_ignored);
			ignored = true;
		} else {
			queue_work(vv->wq, &vv->rsc_work);
		}
		break;
	case 1:
	case 2:
		q = w - 1;
		if (!vv->ring[q].vq) {
			atomic_inc(&vv->st.notify_early);
			break;
		}
		atomic_inc(&vv->st.notify[q]);
		/* while gated, chan_work processes both vqs once when it opens the gate */
		if (vv->notify_enabled)
			queue_work(vv->wq, &vv->vq_work[q]);
		break;
	default:
		atomic_inc(&vv->st.notify_bad);
		bad = true;
		break;
	}
out:
	spin_unlock_irqrestore(&vv->lock, flags);
	if (ignored)
		dev_warn_ratelimited(vv->dev, "repeated 0xa55 ignored (virtio device exists)\n");
	if (bad)
		dev_warn_ratelimited(vv->dev, "(4,0): unexpected word %#x ignored\n", w);
}

static void psl_vv_vq_work(struct psl_vv *vv, unsigned int q)
{
	struct virtqueue *vq;
	unsigned long flags;

	spin_lock_irqsave(&vv->lock, flags);
	vq = vv->ring[q].vq;
	spin_unlock_irqrestore(&vv->lock, flags);
	/* del_vqs() clears ring[q].vq first and then waits for this work */
	if (vq)
		vring_interrupt(0, vq);
}

static void psl_vv_vq0_work(struct work_struct *work)
{
	psl_vv_vq_work(container_of(work, struct psl_vv, vq_work[0]), 0);
}

static void psl_vv_vq1_work(struct work_struct *work)
{
	psl_vv_vq_work(container_of(work, struct psl_vv, vq_work[1]), 1);
}

/* --------------------------------------------------------- rpmsg channels */

static int psl_vv_match_ctrl(struct device *dev, void *data)
{
	return dev->bus && dev->bus->name && !strcmp(dev->bus->name, "rpmsg") &&
	       !strcmp(psl_to_rpmsg_device(dev)->id.name, "rpmsg_ctrl");
}

/*
 * Creates the channels of the table below the rpmsg_ctrl device of the bus
 * driver. Runs with the virtio device locked, so it never overlaps a probe
 * or unbind of the bus driver (whose remove deletes every child rpmsg
 * device and frees its state). Lock order everywhere: vv->mutex, then the
 * device lock of the virtio device (rsc_work and teardown take the device
 * lock through register / unregister_virtio_device).
 */
static void psl_vv_chan_work(struct work_struct *work)
{
	struct psl_vv *vv = container_of(to_delayed_work(work), struct psl_vv, chan_work);
	struct virtio_device *vdev;
	struct device *ctrl;
	unsigned long flags;
	unsigned int i, made = 0;
	bool done;

	mutex_lock(&vv->mutex);
	vdev = vv->vdev;
	if (psl_vv_is_dying(vv) || !vdev)
		goto out;
	device_lock(&vdev->dev);
	spin_lock_irqsave(&vv->lock, flags);
	done = vv->notify_enabled;
	spin_unlock_irqrestore(&vv->lock, flags);
	if (done || !vdev->dev.driver)
		goto unlock;	/* done, or no bus driver: DRIVER_OK / bind requeue us */

	ctrl = device_find_child(&vdev->dev, NULL, psl_vv_match_ctrl);
	if (!ctrl) {
		if (time_before(jiffies, vv->chan_deadline)) {
			spin_lock_irqsave(&vv->lock, flags);
			if (!vv->dying)
				queue_delayed_work(vv->wq, &vv->chan_work,
						   msecs_to_jiffies(PSL_VV_CHAN_RETRY_MS));
			spin_unlock_irqrestore(&vv->lock, flags);
			goto unlock;
		}
		dev_err(vv->dev, "no rpmsg_ctrl device below %s after %d s: rpmsg channels not created\n",
			dev_name(&vdev->dev), PSL_VV_CHAN_TIMEOUT_MS / 1000);
	} else {
		/* table order ((C)8); a failure is reported, the others are still created */
		for (i = 0; i < vv->rsc.chan_num; i++) {
			struct rpmsg_channel_info *ci = &vv->rsc.chans[i];

			if (rpmsg_create_channel(psl_to_rpmsg_device(ctrl), ci)) {
				made++;
				atomic_inc(&vv->st.chan_created);
			} else {
				atomic_inc(&vv->st.chan_failed);
				dev_err(vv->dev, "failed to create rpmsg channel %s (%#x -> %#x)\n",
					ci->name, ci->src, ci->dst);
			}
		}
		put_device(ctrl);
		dev_info(vv->dev, "%u/%u rpmsg channels created on %s\n", made,
			 vv->rsc.chan_num, dev_name(&vdev->dev));
	}
	/* open the gate and process both vqs once (notifications that came meanwhile) */
	spin_lock_irqsave(&vv->lock, flags);
	vv->notify_enabled = true;
	for (i = 0; i < PSL_VV_NR_VQS; i++)
		if (vv->ring[i].vq)
			queue_work(vv->wq, &vv->vq_work[i]);
	spin_unlock_irqrestore(&vv->lock, flags);
unlock:
	device_unlock(&vdev->dev);
out:
	mutex_unlock(&vv->mutex);
}

/* vv->mutex held; the virtio device is locked like in psl_vv_chan_work() */
static void psl_vv_release_channels(struct psl_vv *vv)
{
	struct device *dev = &vv->vdev->dev;
	struct device *ctrl = NULL;
	unsigned int i;

	device_lock(dev);
	if (dev->driver)	/* else the bus driver already removed every channel */
		ctrl = device_find_child(dev, NULL, psl_vv_match_ctrl);
	if (ctrl) {
		for (i = 0; i < vv->rsc.chan_num; i++)
			rpmsg_release_channel(psl_to_rpmsg_device(ctrl), &vv->rsc.chans[i]);
		put_device(ctrl);
	}
	device_unlock(dev);
}

static int psl_vv_bus_notify(struct notifier_block *nb, unsigned long action, void *data)
{
	struct psl_vv *vv = container_of(nb, struct psl_vv, nb);
	struct device *dev = data;

	if (action != BUS_NOTIFY_BOUND_DRIVER || !vv->vdev || dev != &vv->vdev->dev)
		return NOTIFY_DONE;
	psl_vv_queue_chan_work(vv);
	return NOTIFY_OK;
}

/* ----------------------------------------------------- bring-up / teardown */

static void psl_vv_vdev_release(struct device *dev)
{
	kfree(container_of(dev_to_virtio(dev), struct psl_vv_vdev, vdev));
}

static void psl_vv_kick_unbind(struct psl_vv *vv)
{
	if (!vv->kick_chan)
		return;
	if (!wait_event_timeout(vv->kick_wq, atomic_read(&vv->kicks_inflight) <= 0,
				msecs_to_jiffies(PSL_VV_KICK_DRAIN_MS)))
		dev_warn(vv->dev, "%d kick(s) still queued on (2,%u), releasing the channel\n",
			 atomic_read(&vv->kicks_inflight), vv->rsc.peer_rx_chan);
	mbox_free_channel(vv->kick_chan);
	vv->kick_chan = NULL;
}

/* rsc_work, vv->mutex held, table validated in vv->rsc */
static int psl_vv_bring_up(struct psl_vv *vv)
{
	struct psl_vv_vdev *pvd;
	struct virtio_device *vdev;
	struct mbox_chan *chan;
	unsigned long flags;
	unsigned int i;
	int ret;

	/* peer_domain 4 -> kick domain 2 (stock map [3,1,0,2][peer_domain - 1], 3.4) */
	chan = psl_vivian_mbox_chan(vv->adev, PSL_IPC_DOM_A55, vv->rsc.peer_rx_chan);
	if (IS_ERR(chan))
		return PTR_ERR(chan);
	vv->kick_cl.dev = vv->dev;
	vv->kick_cl.tx_block = false;
	vv->kick_cl.tx_prepare = psl_vv_kick_prepare;
	vv->kick_cl.tx_done = psl_vv_kick_done;
	atomic_set(&vv->kicks_inflight, 0);
	for (i = 0; i < PSL_VV_NR_VQS; i++)
		atomic_set(&vv->kick[i].queued, 0);
	ret = mbox_bind_client(chan, &vv->kick_cl);
	if (ret) {
		dev_err(vv->dev, "cannot bind the kick channel (2,%u): %d\n",
			vv->rsc.peer_rx_chan, ret);
		return ret;
	}
	vv->kick_chan = chan;

	pvd = kzalloc(sizeof(*pvd), GFP_KERNEL);
	if (!pvd) {
		ret = -ENOMEM;
		goto err_kick;
	}
	pvd->vv = vv;
	vdev = &pvd->vdev;
	vdev->id.device = VIRTIO_ID_RPMSG;
	vdev->id.vendor = 0;
	vdev->config = &psl_vv_config_ops;
	vdev->dev.parent = psl_vivian_dma_dev(vv->v);	/* vrings + rpmsg buffers */
	vdev->dev.release = psl_vv_vdev_release;
	psl_vdev_set_buf_size(vdev, PSL_RPMSG_BUF_SIZE);	/* stock target only */

	spin_lock_irqsave(&vv->lock, flags);
	vv->notify_enabled = false;
	vv->link_dead = false;
	spin_unlock_irqrestore(&vv->lock, flags);
	vv->vdev = vdev;
	ret = register_virtio_device(vdev);
	if (ret) {
		dev_err(vv->dev, "register_virtio_device failed: %d\n", ret);
		vv->vdev = NULL;
		put_device(&vdev->dev);
		goto err_kick;
	}
	vv->bus = vdev->dev.bus;
	ret = bus_register_notifier(vv->bus, &vv->nb);
	if (ret)
		dev_warn(vv->dev, "no bind notifier (%d); channel creation relies on DRIVER_OK\n",
			 ret);
	vv->nb_registered = !ret;

	spin_lock_irqsave(&vv->lock, flags);
	vv->state = PSL_VV_READY;
	spin_unlock_irqrestore(&vv->lock, flags);
	if (!READ_ONCE(vdev->dev.driver))
		dev_info(vv->dev, "%s registered, waiting for %s to bind\n",
			 dev_name(&vdev->dev), PSL_RPMSG_BUS_MODULE);
	return 0;

err_kick:
	psl_vv_kick_unbind(vv);
	return ret;
}

/* vv->mutex held; dying is set and no work that takes the mutex can run */
static void psl_vv_vdev_teardown(struct psl_vv *vv)
{
	unsigned long flags;

	if (vv->vdev) {
		psl_vv_release_channels(vv);
		unregister_virtio_device(vv->vdev);	/* bus driver: reset, del_vqs */
		vv->vdev = NULL;
	}
	psl_vv_kick_unbind(vv);
	spin_lock_irqsave(&vv->lock, flags);
	vv->state = PSL_VV_WAIT_A55;
	vv->notify_enabled = false;
	spin_unlock_irqrestore(&vv->lock, flags);
}

static void psl_vv_rsc_work(struct work_struct *work)
{
	struct psl_vv *vv = container_of(work, struct psl_vv, rsc_work);
	struct psl_vv_rsc *r = &vv->rsc;
	int e, ret;

	mutex_lock(&vv->mutex);
	if (psl_vv_is_dying(vv) || vv->state == PSL_VV_READY)
		goto out;	/* repeated 0xa55: counted in psl_vv_rx() */

	memcpy_fromio(vv->snap, vv->tbl, sizeof(vv->snap));
	e = psl_vv_rsc_parse(vv->snap, sizeof(vv->snap), r);
	vv->last_rsc_err = e;
	if (e) {
		atomic_inc(&vv->st.rsc_errors);
		dev_err(vv->dev, "resource table rejected: %s (cvdev_cnt %d, chan_num %d, peer_domain %u, tx_chan %u, rx_chan %u, num %#x, align %#x); waiting for a new 0xa55\n",
			psl_vv_rsc_strerror(e), r->cvdev_cnt,
			(int)psl_vv_ld32(vv->snap + PSL_VV_RSC_CHAN_NUM), r->peer_domain,
			r->peer_tx_chan, r->peer_rx_chan, r->num, r->align);
		goto out;
	}
	if (r->cvdev_cnt > 1)
		dev_warn(vv->dev, "cvdev_cnt %d: only entry 0 is used\n", r->cvdev_cnt);
	dev_info(vv->dev, "resource table: %u channel(s), peer_domain %u, notify (4,%u), kick (2,%u), vring num %#x align %#x, shm %#llx+%#llx\n",
		 r->chan_num, r->peer_domain, r->peer_tx_chan, r->peer_rx_chan,
		 r->num, r->align, r->shm_phys, r->shm_size);
	ret = psl_vv_bring_up(vv);
	if (ret)
		dev_err(vv->dev, "virtio bring-up failed: %d; waiting for a new 0xa55\n", ret);
out:
	mutex_unlock(&vv->mutex);
}

/* ----------------------------------------------------------------- debugfs */

static int psl_vv_stats_show(struct seq_file *s, void *unused)
{
	struct psl_vv *vv = s->private;
	struct psl_vv_stats *st = &vv->st;
	dma_addr_t dma[PSL_VV_NR_VQS];
	bool notify_enabled, link_dead;
	enum psl_vv_state state;
	unsigned long flags;
	unsigned int i;

	spin_lock_irqsave(&vv->lock, flags);
	state = vv->state;
	notify_enabled = vv->notify_enabled;
	link_dead = vv->link_dead;
	for (i = 0; i < PSL_VV_NR_VQS; i++)
		dma[i] = vv->ring[i].vq ? vv->ring[i].dma : 0;
	spin_unlock_irqrestore(&vv->lock, flags);

	seq_printf(s, "state: %s\n", state == PSL_VV_READY ? "ready" : "wait-a55");
	seq_printf(s, "target: %s\nbus_module: %s\nbuf_size: %d\n", PSL_TARGET_NAME,
		   PSL_RPMSG_BUS_MODULE, PSL_RPMSG_BUF_SIZE);
	seq_printf(s, "a55: %d\na55_ignored: %d\nrsc_errors: %d\nlast_rsc_error: %s\n",
		   atomic_read(&st->a55), atomic_read(&st->a55_ignored),
		   atomic_read(&st->rsc_errors), psl_vv_rsc_strerror(vv->last_rsc_err));
	seq_printf(s, "notify_enabled: %d\nlink_dead: %d\n", notify_enabled, link_dead);
	seq_printf(s, "notify_vq0: %d\nnotify_vq1: %d\nnotify_early: %d\nnotify_bad: %d\n",
		   atomic_read(&st->notify[0]), atomic_read(&st->notify[1]),
		   atomic_read(&st->notify_early), atomic_read(&st->notify_bad));
	seq_printf(s, "kicks: %d\nkicks_coalesced: %d\nkick_errors: %d\ntxdone_errors: %d\nkicks_inflight: %d\n",
		   atomic_read(&st->kicks), atomic_read(&st->kicks_coalesced),
		   atomic_read(&st->kick_errors), atomic_read(&st->txdone_errors),
		   atomic_read(&vv->kicks_inflight));
	seq_printf(s, "chan_created: %d\nchan_failed: %d\n", atomic_read(&st->chan_created),
		   atomic_read(&st->chan_failed));
	for (i = 0; i < PSL_VV_NR_VQS; i++)
		seq_printf(s, "vring%u: %pad\n", i, &dma[i]);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_vv_stats);

/* ------------------------------------------------------------ aux driver */

static int psl_vv_probe(struct auxiliary_device *adev, const struct auxiliary_device_id *id)
{
	struct psl_vivian *v = psl_vivian_from_adev(adev);
	struct psl_vivian_region rgn;
	struct psl_vivian_mbox *mb;
	struct mbox_chan *chan;
	struct psl_vv *vv;
	unsigned int i;
	int ret;

	if (!v)
		return -ENODEV;
	mb = psl_vivian_get_mbox(adev);
	if (IS_ERR(mb))
		return PTR_ERR(mb);		/* -EPROBE_DEFER until B2a is bound */
	ret = psl_vivian_region(v, PSL_VIVIAN_RGN_A55_RSC_TBL, &rgn);
	if (ret)
		return dev_err_probe(&adev->dev, ret, "no resource table region\n");
	if (!rgn.virt || rgn.size < PSL_VV_RSC_MIN_SIZE)
		return dev_err_probe(&adev->dev, -ENODEV,
				     "resource table region too small (%u)\n", rgn.size);
	chan = psl_vivian_mbox_chan(adev, PSL_IPC_DOM_PCIE, 0);
	if (IS_ERR(chan))
		return dev_err_probe(&adev->dev, PTR_ERR(chan), "no (4,0) mailbox channel\n");

	vv = kzalloc(sizeof(*vv), GFP_KERNEL);
	if (!vv)
		return -ENOMEM;
	vv->adev = adev;
	vv->dev = &adev->dev;
	vv->v = v;
	vv->tbl = rgn.virt;
	vv->tbl_size = rgn.size;
	spin_lock_init(&vv->lock);
	mutex_init(&vv->mutex);
	init_waitqueue_head(&vv->kick_wq);
	INIT_WORK(&vv->rsc_work, psl_vv_rsc_work);
	INIT_WORK(&vv->vq_work[0], psl_vv_vq0_work);
	INIT_WORK(&vv->vq_work[1], psl_vv_vq1_work);
	INIT_DELAYED_WORK(&vv->chan_work, psl_vv_chan_work);
	for (i = 0; i < PSL_VV_NR_VQS; i++) {
		vv->kick[i].msg.n = 1;
		vv->kick[i].msg.w[0] = BIT(i);
	}
	vv->nb.notifier_call = psl_vv_bus_notify;
	vv->wq = alloc_workqueue("psl_vivian_virtio", WQ_UNBOUND | WQ_HIGHPRI, 0);
	if (!vv->wq) {
		ret = -ENOMEM;
		goto err_free;
	}
	auxiliary_set_drvdata(adev, vv);
	vv->dbg = debugfs_create_dir(dev_name(&adev->dev), psl_vv_dbg_root);
	debugfs_create_file("stats", 0444, vv->dbg, vv, &psl_vv_stats_fops);

	vv->rx_cl.dev = &adev->dev;
	vv->rx_cl.tx_block = false;
	vv->rx_cl.rx_callback = psl_vv_rx;
	/* replays (4,0) messages that came before this bind, e.g. an early 0xa55 */
	ret = mbox_bind_client(chan, &vv->rx_cl);
	if (ret) {
		dev_err(&adev->dev, "cannot bind (4,0): %d\n", ret);
		goto err_wq;
	}
	vv->rx_chan = chan;
	dev_info(&adev->dev, "waiting for 0xa55 on (4,0) (%s target, rpmsg bus %s, buffer %d)\n",
		 PSL_TARGET_NAME, PSL_RPMSG_BUS_MODULE, PSL_RPMSG_BUF_SIZE);
	return 0;

err_wq:
	/* a replayed 0xa55 may have queued rsc_work: it only reads the table */
	cancel_work_sync(&vv->rsc_work);
	debugfs_remove(vv->dbg);
	destroy_workqueue(vv->wq);
err_free:
	kfree(vv);
	return ret;
}

static void psl_vv_remove(struct auxiliary_device *adev)
{
	struct psl_vv *vv = auxiliary_get_drvdata(adev);
	unsigned long flags;

	spin_lock_irqsave(&vv->lock, flags);
	vv->dying = true;	/* the callbacks queue no new work from here on */
	spin_unlock_irqrestore(&vv->lock, flags);
	cancel_work_sync(&vv->rsc_work);
	if (vv->nb_registered) {
		bus_unregister_notifier(vv->bus, &vv->nb);
		vv->nb_registered = false;
	}
	cancel_delayed_work_sync(&vv->chan_work);

	mutex_lock(&vv->mutex);
	psl_vv_vdev_teardown(vv);
	mutex_unlock(&vv->mutex);

	mbox_free_channel(vv->rx_chan);
	cancel_work_sync(&vv->vq_work[0]);
	cancel_work_sync(&vv->vq_work[1]);
	debugfs_remove(vv->dbg);
	destroy_workqueue(vv->wq);
	dev_info(&adev->dev, "removed (0xa55 %d, ignored %d, rejected tables %d, kicks %d, kick errors %d)\n",
		 atomic_read(&vv->st.a55), atomic_read(&vv->st.a55_ignored),
		 atomic_read(&vv->st.rsc_errors), atomic_read(&vv->st.kicks),
		 atomic_read(&vv->st.kick_errors) + atomic_read(&vv->st.txdone_errors));
	kfree(vv);
}

static const struct auxiliary_device_id psl_vivian_virtio_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_VIVIAN_AUX_VIRTIO) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_vivian_virtio_ids);

static struct auxiliary_driver psl_vivian_virtio_driver = {
	.probe = psl_vv_probe,
	.remove = psl_vv_remove,
	.id_table = psl_vivian_virtio_ids,
};

static int __init psl_vv_init(void)
{
	int ret;

	psl_vv_dbg_root = debugfs_create_dir(KBUILD_MODNAME, NULL);
	ret = auxiliary_driver_register(&psl_vivian_virtio_driver);
	if (ret)
		debugfs_remove(psl_vv_dbg_root);
	return ret;
}
module_init(psl_vv_init);

static void __exit psl_vv_exit(void)
{
	auxiliary_driver_unregister(&psl_vivian_virtio_driver);
	debugfs_remove(psl_vv_dbg_root);
}
module_exit(psl_vv_exit);

MODULE_DESCRIPTION("Vivian virtio transport (clean-room, stage B)");
MODULE_LICENSE("GPL");
