// SPDX-License-Identifier: GPL-2.0
/*
 * psl_vvfake - TEST ONLY stand-in for psl_vivian_pci + psl_vivian_mbox plus a
 * minimal Vivian remote, to exercise psl_vivian_virtio (B3) and the rpmsg
 * bus driver on a kernel without the vivian-ep device model
 * (drivers/psl_vivian_virtio/test/run-fake.sh). It exports the subset of the
 * B1/B2a API (include/psl_vivian.h, include/psl_vivian_mbox.h) that
 * psl_vivian_virtio uses, so it is never loaded together with the real
 * psl_vivian_pci / psl_vivian_mbox; psl_vivian_virtio is built once more
 * against this module's Module.symvers for the test.
 *
 * What it provides:
 *  - platform device + driver "psl_vvfake" (32-bit DMA mask, coherent) that
 *    plays the PCI device: parent of the aux device, DMA device;
 *  - region 15 as plain kernel memory (the resource table);
 *  - a mailbox controller with (4,0) rx and (2,0..2) tx, txdone by "irq"
 *    (the remote calls mbox_chan_txdone after taking a kick), messages that
 *    arrive on (4,0) before a client binds are kept and replayed;
 *  - auxiliary device psl_vivian.virtio.0 (debugfs aux-del / aux-add = link
 *    cycle);
 *  - a remote after docs/device-spec.md 8.2 (table template; plus a fifth
 *    channel "rpmsg-raw" 0x420 -> 0x421 that mainline/ACK rpmsg_char binds),
 *    8.3 (activation at DRIVER_OK with vring/buffer checks), 9.3 (vq1:
 *    every descriptor address checked against [bufs_dma, bufs_dma +
 *    bufs_len), 9.1), 9.4 (vq0 delivery, used.len 1024) and 9.5 (notify
 *    words 1 / 2 on (4,0)). Messages to 0x421 are echoed to their sender.
 *    The remote reaches AP memory through phys_to_virt(dma): valid only
 *    for dma-direct without offset and a coherent device (QEMU virt).
 *
 * Control: debugfs psl_vvfake/cmd (publish | set <off> <u32> | setb <off> <u8>
 * | a55 | word <hex> | send <dst> <src> <text> | stall 0|1 | aux-del | aux-add
 * | kick), state: psl_vvfake/state.
 */
#include <linux/auxiliary_bus.h>
#include <linux/debugfs.h>
#include <linux/dma-mapping.h>
#include <linux/io.h>
#include <linux/mailbox_controller.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_device.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/virtio_ring.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"
#include "psl_vivian_mbox.h"

#define FK_RSC_SIZE	0x2000
#define FK_ECHO_SRC	0x420
#define FK_ECHO_ADDR	0x421
#define FK_NCHAN	4		/* 0 = (4,0) rx, 1..3 = (2,0..2) tx */
#define FK_RXQ		64
#define FK_V2AQ		64
#define FK_MAX_PAYLOAD	1008
#define FK_BUF_SIZE	1024
#define FK_POLL_MS	5

struct fk_hdr {				/* struct rpmsg_hdr (device-spec 9.6) */
	__le32 src;
	__le32 dst;
	__le32 reserved;
	__le16 len;
	__le16 flags;
	u8 data[];
} __packed;

struct fk_v2a {
	u32 src;
	u32 dst;
	u16 len;
	u8 data[FK_MAX_PAYLOAD];
};

/* opaque in psl_vivian.h: here it is the state of the fake */
struct psl_vivian {
	struct platform_device *pdev;
	struct mutex adev_lock;
	struct auxiliary_device *adev;
	u8 *tbl;
	bool stalled;

	struct mbox_controller mbox;
	struct mbox_chan chans[FK_NCHAN];

	spinlock_t lock;		/* tx_active/tx_word, rx queue, rx_bound */
	bool tx_active[FK_NCHAN];
	u32 tx_word[FK_NCHAN];
	u32 rxq[FK_RXQ];
	unsigned int rxq_head, rxq_n;
	bool rx_bound;
	u32 rxq_drop;

	struct mutex mutex;		/* remote state below; held while calling into the mailbox core */
	struct workqueue_struct *wq;
	struct work_struct work;
	struct delayed_work poll;	/* status byte poll: this fake cannot trap writes */
	bool active;
	u64 vring_dma[2];
	u32 num, align;
	u64 bufs_dma;
	u32 bufs_len;
	u16 last_avail[2];
	u16 used_idx[2];
	struct fk_v2a *v2a;
	unsigned int v2a_head, v2a_n;
	u32 kicks[2], kick_bad, txdone;
	u32 a2v, echo, v2a_sent, v2a_drop, rx_delivered;
	u32 addr_err, len_err, flag_err, head_err, geom_err, incomplete;
	u32 activations, resets;
	u32 last_src, last_dst, last_len;
	struct dentry *dbg;
};

static struct psl_vivian *fk;

/* ------------------------------------------------ B1 / B2a API subset */

struct psl_vivian *psl_vivian_from_dev(struct device *dev)
{
	for (; dev; dev = dev->parent)
		if (fk && dev == &fk->pdev->dev)
			return fk;
	return NULL;
}
EXPORT_SYMBOL_GPL(psl_vivian_from_dev);

void *psl_vivian_get_provider(struct device *consumer, enum psl_vivian_provider slot)
{
	struct psl_vivian *v = psl_vivian_from_dev(consumer);

	if (!v || slot >= PSL_VIVIAN_NR_PROV)
		return ERR_PTR(-ENODEV);
	return v;
}
EXPORT_SYMBOL_GPL(psl_vivian_get_provider);

int psl_vivian_region(struct psl_vivian *v, enum psl_vivian_region_id id,
		      struct psl_vivian_region *r)
{
	if (id != PSL_VIVIAN_RGN_A55_RSC_TBL)
		return -ENODEV;
	memset(r, 0, sizeof(*r));
	r->virt = (void __iomem __force *)v->tbl;
	r->phys = virt_to_phys(v->tbl);
	r->vaddr = 0x212500000ULL;
	r->size = FK_RSC_SIZE;
	r->bar = 4;
	r->bar_off = 0x6500000;
	return 0;
}
EXPORT_SYMBOL_GPL(psl_vivian_region);

struct device *psl_vivian_dma_dev(struct psl_vivian *v)
{
	return &v->pdev->dev;
}
EXPORT_SYMBOL_GPL(psl_vivian_dma_dev);

void *psl_vivian_dma_alloc(struct psl_vivian *v, size_t size, dma_addr_t *dma, gfp_t gfp)
{
	return dma_alloc_attrs(&v->pdev->dev, size, dma, gfp, 0);
}
EXPORT_SYMBOL_GPL(psl_vivian_dma_alloc);

void psl_vivian_dma_free(struct psl_vivian *v, size_t size, void *cpu, dma_addr_t dma)
{
	dma_free_attrs(&v->pdev->dev, size, cpu, dma, 0);
}
EXPORT_SYMBOL_GPL(psl_vivian_dma_free);

bool psl_vivian_stalled(struct psl_vivian *v)
{
	return READ_ONCE(v->stalled);
}
EXPORT_SYMBOL_GPL(psl_vivian_stalled);

/* B3 calls it when a reset is refused (stall): the fake only counts it */
static unsigned int psl_vvfake_quiesced;
void psl_vivian_dma_quiesce(struct psl_vivian *v)
{
	psl_vvfake_quiesced++;
	pr_info("psl_vvfake: dma_quiesce (%u)\n", psl_vvfake_quiesced);
}
EXPORT_SYMBOL_GPL(psl_vivian_dma_quiesce);

struct mbox_chan *psl_vivian_mbox_chan(struct auxiliary_device *adev,
				       unsigned int domain, unsigned int chan)
{
	struct psl_vivian *v = psl_vivian_from_dev(&adev->dev);

	if (!v)
		return ERR_PTR(-ENODEV);
	if (domain == PSL_IPC_DOM_PCIE && chan == 0)
		return &v->chans[0];
	if (domain == PSL_IPC_DOM_A55 && chan <= 2)
		return &v->chans[1 + chan];
	return ERR_PTR(-EINVAL);
}
EXPORT_SYMBOL_GPL(psl_vivian_mbox_chan);

/* ----------------------------------------------------------- remote */

static void fk_put32(u8 *t, unsigned int off, u32 v)
{
	*(__le32 *)(t + off) = cpu_to_le32(v);
}

static void fk_put64(u8 *t, unsigned int off, u64 v)
{
	*(__le64 *)(t + off) = cpu_to_le64(v);
}

static u32 fk_get32(const u8 *t, unsigned int off)
{
	return le32_to_cpu(READ_ONCE(*(const __le32 *)(t + off)));
}

static u64 fk_get64(const u8 *t, unsigned int off)
{
	return le64_to_cpu(READ_ONCE(*(const __le64 *)(t + off)));
}

static u16 fk_r16(const __virtio16 *p)
{
	return le16_to_cpu((__force __le16)READ_ONCE(*p));
}

static void fk_w16(__virtio16 *p, u16 v)
{
	WRITE_ONCE(*p, (__force __virtio16)cpu_to_le16(v));
}

static void fk_chan(u8 *t, unsigned int i, const char *name, u32 src, u32 dst)
{
	u8 *c = t + 0x30 + 0x28 * i;

	memset(c, 0, 0x28);
	strscpy((char *)c, name, 32);
	fk_put32(c, 32, src);
	fk_put32(c, 36, dst);
}

/* device-spec 8.2 template + "rpmsg-raw" 0x420 -> 0x421 (mutex held) */
static void fk_publish(struct psl_vivian *f)
{
	u8 *t = f->tbl;

	memset(t, 0, FK_RSC_SIZE);
	fk_put32(t, 0x000, 1);
	fk_put32(t, 0x008, 5);
	fk_put64(t, 0x010, 0x212502000ULL);
	fk_put64(t, 0x018, 0xffe000ULL);
	fk_put32(t, 0x020, 4);
	fk_chan(t, 0, "rpmsg-tty-channel", 0x401, 0x402);
	fk_chan(t, 1, "brpc_server", 0x403, 0x404);
	fk_chan(t, 2, "brpc_client", 0x405, 0x406);
	fk_chan(t, 3, "rpmsg_chrdev:A55", 0x407, 0x408);
	fk_chan(t, 4, "rpmsg-raw", FK_ECHO_SRC, FK_ECHO_ADDR);
	fk_put32(t, 0x174, 0x200);
	fk_put32(t, 0x178, 0x10);
	f->active = false;
	f->v2a_n = 0;
}

static void fk_queue_rx(struct psl_vivian *f, u32 word)
{
	unsigned long flags;

	spin_lock_irqsave(&f->lock, flags);
	if (f->rxq_n < FK_RXQ) {
		f->rxq[(f->rxq_head + f->rxq_n) % FK_RXQ] = word;
		f->rxq_n++;
	} else {
		f->rxq_drop++;
	}
	spin_unlock_irqrestore(&f->lock, flags);
	queue_work(f->wq, &f->work);
}

static void *fk_va(u64 dma)
{
	return phys_to_virt((phys_addr_t)dma);
}

static bool fk_in_bufs(struct psl_vivian *f, u64 addr, u32 len)
{
	return addr >= f->bufs_dma && len <= f->bufs_len &&
	       addr - f->bufs_dma <= f->bufs_len - len;
}

/*
 * Activation / reset by the status byte (device-spec 8.3), mutex held. The
 * real model traps every status write; this fake samples the byte at each
 * remote step and every FK_POLL_MS, and also restarts when the AP wrote new
 * ring or buffer addresses while it was active (a reset it did not see).
 */
static void fk_check_status(struct psl_vivian *f)
{
	u8 st = READ_ONCE(f->tbl[0x170]);
	u32 num = fk_get32(f->tbl, 0x174), align = fk_get32(f->tbl, 0x178);
	unsigned int q;

	if (f->active && (st & 4) &&
	    (fk_get64(f->tbl, 0x180) != f->vring_dma[0] || fk_get64(f->tbl, 0x1a0) != f->vring_dma[1] ||
	     fk_get64(f->tbl, 0x1c0) != f->bufs_dma)) {
		f->active = false;
		f->resets++;
	}
	if ((st & 4) && st != 0xff && !f->active) {
		f->vring_dma[0] = fk_get64(f->tbl, 0x180);
		f->vring_dma[1] = fk_get64(f->tbl, 0x1a0);
		f->bufs_dma = fk_get64(f->tbl, 0x1c0);
		f->bufs_len = fk_get32(f->tbl, 0x1d8);
		if (!f->vring_dma[0] || !f->vring_dma[1] || !f->bufs_dma || !f->bufs_len) {
			f->incomplete++;
			return;
		}
		for (q = 0; q < 2; q++)
			if (fk_get32(f->tbl, 0x198 + 0x20 * q) != num ||
			    fk_get32(f->tbl, 0x19c + 0x20 * q) != align)
				f->geom_err++;
		if (f->bufs_len != 512 * FK_BUF_SIZE)	/* num 0x200 -> 512 buffers of 1024 */
			f->geom_err++;
		f->num = num;
		f->align = align;
		memset(f->last_avail, 0, sizeof(f->last_avail));
		memset(f->used_idx, 0, sizeof(f->used_idx));
		f->active = true;
		f->activations++;
	} else if (!(st & 4) && f->active) {
		f->active = false;
		f->resets++;
	}
}

static void fk_v2a_push(struct psl_vivian *f, u32 src, u32 dst, const void *data, u16 len)
{
	struct fk_v2a *m;

	if (f->v2a_n >= FK_V2AQ || len > FK_MAX_PAYLOAD) {
		f->v2a_drop++;
		return;
	}
	m = &f->v2a[(f->v2a_head + f->v2a_n) % FK_V2AQ];
	m->src = src;
	m->dst = dst;
	m->len = len;
	memcpy(m->data, data, len);
	f->v2a_n++;
}

/* device-spec 9.3: consume vq1 (AP tx), mutex held */
static void fk_vq1(struct psl_vivian *f)
{
	struct vring vr;
	bool any = false;
	u16 avail_idx;

	if (!f->active)
		return;
	vring_init(&vr, f->num, fk_va(f->vring_dma[1]), f->align);
	avail_idx = fk_r16(&vr.avail->idx);
	virt_rmb();
	while (f->last_avail[1] != avail_idx) {
		u16 head = fk_r16(&vr.avail->ring[f->last_avail[1] % f->num]);
		struct vring_desc *d;
		u64 addr;
		u32 len;
		u16 fl;

		f->last_avail[1]++;
		if (head >= f->num) {
			f->head_err++;
			continue;
		}
		d = &vr.desc[head];
		addr = le64_to_cpu((__force __le64)READ_ONCE(d->addr));
		len = le32_to_cpu((__force __le32)READ_ONCE(d->len));
		fl = fk_r16(&d->flags);
		if (!fk_in_bufs(f, addr, len) || len < sizeof(struct fk_hdr) || len > FK_BUF_SIZE) {
			f->addr_err++;
		} else if (fl & VRING_DESC_F_WRITE) {
			f->flag_err++;
		} else {
			const struct fk_hdr *h = fk_va(addr);
			u16 plen = le16_to_cpu(h->len);

			if (plen > len - sizeof(*h)) {
				f->len_err++;
			} else {
				f->a2v++;
				f->last_src = le32_to_cpu(h->src);
				f->last_dst = le32_to_cpu(h->dst);
				f->last_len = plen;
				if (f->last_dst == FK_ECHO_ADDR) {
					f->echo++;
					fk_v2a_push(f, FK_ECHO_ADDR, f->last_src, h->data, plen);
				}
			}
		}
		vr.used->ring[f->used_idx[1] % f->num].id = (__force __virtio32)cpu_to_le32(head);
		vr.used->ring[f->used_idx[1] % f->num].len = (__force __virtio32)cpu_to_le32(len);
		virt_wmb();
		f->used_idx[1]++;
		fk_w16(&vr.used->idx, f->used_idx[1]);
		any = true;
	}
	if (any && !(fk_r16(&vr.avail->flags) & VRING_AVAIL_F_NO_INTERRUPT))
		fk_queue_rx(f, 2);
}

/* device-spec 9.4: deliver queued V->AP messages on vq0, mutex held */
static void fk_vq0(struct psl_vivian *f)
{
	bool any = false;
	struct vring vr;

	if (!f->active || !f->v2a_n)
		return;
	vring_init(&vr, f->num, fk_va(f->vring_dma[0]), f->align);
	while (f->v2a_n) {
		struct fk_v2a *m = &f->v2a[f->v2a_head];
		u16 avail_idx = fk_r16(&vr.avail->idx);
		struct vring_desc *d;
		struct fk_hdr *h;
		u64 addr;
		u32 len;
		u16 head;

		virt_rmb();
		if (f->last_avail[0] == avail_idx)
			break;			/* no AP buffer: wait for kick 1 */
		head = fk_r16(&vr.avail->ring[f->last_avail[0] % f->num]);
		f->last_avail[0]++;
		if (head >= f->num) {
			f->head_err++;
			continue;
		}
		d = &vr.desc[head];
		addr = le64_to_cpu((__force __le64)READ_ONCE(d->addr));
		len = le32_to_cpu((__force __le32)READ_ONCE(d->len));
		if (!(fk_r16(&d->flags) & VRING_DESC_F_WRITE) || !fk_in_bufs(f, addr, len) ||
		    len < sizeof(*h) + m->len) {
			f->addr_err++;
			continue;
		}
		h = fk_va(addr);
		h->src = cpu_to_le32(m->src);
		h->dst = cpu_to_le32(m->dst);
		h->reserved = 0;
		h->len = cpu_to_le16(m->len);
		h->flags = 0;
		memcpy(h->data, m->data, m->len);
		vr.used->ring[f->used_idx[0] % f->num].id = (__force __virtio32)cpu_to_le32(head);
		vr.used->ring[f->used_idx[0] % f->num].len = (__force __virtio32)cpu_to_le32(FK_BUF_SIZE);
		virt_wmb();
		f->used_idx[0]++;
		fk_w16(&vr.used->idx, f->used_idx[0]);
		f->v2a_head = (f->v2a_head + 1) % FK_V2AQ;
		f->v2a_n--;
		f->v2a_sent++;
		any = true;
	}
	if (any && !(fk_r16(&vr.avail->flags) & VRING_AVAIL_F_NO_INTERRUPT))
		fk_queue_rx(f, 1);
}

static void fk_work(struct work_struct *work)
{
	struct psl_vivian *f = container_of(work, struct psl_vivian, work);
	unsigned long flags;
	unsigned int c;

	mutex_lock(&f->mutex);
	fk_check_status(f);
	for (c = 1; c < FK_NCHAN; c++) {
		bool act;
		u32 w;

		spin_lock_irqsave(&f->lock, flags);
		act = f->tx_active[c];
		w = f->tx_word[c];
		f->tx_active[c] = false;
		spin_unlock_irqrestore(&f->lock, flags);
		if (!act)
			continue;
		if (w == 1 || w == 2)
			f->kicks[w - 1]++;
		else
			f->kick_bad++;
		if (w == 2)
			fk_vq1(f);
		f->txdone++;
		mbox_chan_txdone(&f->chans[c], 0);	/* may submit the next kick */
	}
	fk_vq0(f);
	for (;;) {
		struct psl_ipc_msg m = { .n = 1 };

		spin_lock_irqsave(&f->lock, flags);
		if (!f->rx_bound || !f->rxq_n) {
			spin_unlock_irqrestore(&f->lock, flags);
			break;
		}
		m.w[0] = f->rxq[f->rxq_head];
		f->rxq_head = (f->rxq_head + 1) % FK_RXQ;
		f->rxq_n--;
		spin_unlock_irqrestore(&f->lock, flags);
		mbox_chan_received_data(&f->chans[0], &m);
		f->rx_delivered++;
	}
	mutex_unlock(&f->mutex);
}

static void fk_poll(struct work_struct *work)
{
	struct psl_vivian *f = container_of(to_delayed_work(work), struct psl_vivian, poll);

	mutex_lock(&f->mutex);
	fk_check_status(f);
	mutex_unlock(&f->mutex);
	queue_delayed_work(f->wq, &f->poll, msecs_to_jiffies(FK_POLL_MS));
}

/* ----------------------------------------------------- mailbox controller */

static int fk_send_data(struct mbox_chan *chan, void *data)
{
	struct psl_vivian *f = chan->con_priv;
	unsigned int c = chan - f->chans;
	const struct psl_ipc_msg *m = data;
	unsigned long flags;

	if (c == 0 || c >= FK_NCHAN || !m || m->n < 1)
		return -EINVAL;
	spin_lock_irqsave(&f->lock, flags);
	f->tx_active[c] = true;
	f->tx_word[c] = m->w[0];
	spin_unlock_irqrestore(&f->lock, flags);
	queue_work(f->wq, &f->work);
	return 0;
}

static int fk_startup(struct mbox_chan *chan)
{
	struct psl_vivian *f = chan->con_priv;
	unsigned long flags;

	if (chan == &f->chans[0]) {
		mutex_lock(&f->mutex);
		spin_lock_irqsave(&f->lock, flags);
		f->rx_bound = true;		/* queued (4,0) words are replayed by the work */
		spin_unlock_irqrestore(&f->lock, flags);
		mutex_unlock(&f->mutex);
		queue_work(f->wq, &f->work);
	}
	return 0;
}

static void fk_shutdown(struct mbox_chan *chan)
{
	struct psl_vivian *f = chan->con_priv;
	unsigned int c = chan - f->chans;
	unsigned long flags;

	/* the work holds the mutex while calling back: none runs after this */
	mutex_lock(&f->mutex);
	spin_lock_irqsave(&f->lock, flags);
	if (c == 0)
		f->rx_bound = false;
	else
		f->tx_active[c] = false;
	spin_unlock_irqrestore(&f->lock, flags);
	mutex_unlock(&f->mutex);
}

static const struct mbox_chan_ops fk_mbox_ops = {
	.send_data = fk_send_data,
	.startup = fk_startup,
	.shutdown = fk_shutdown,
};

/* ---------------------------------------------------------- aux device */

static void fk_adev_release(struct device *dev)
{
	kfree(to_auxiliary_dev(dev));
}

static int fk_aux_add(struct psl_vivian *f)
{
	struct auxiliary_device *adev;
	int ret;

	mutex_lock(&f->adev_lock);
	if (f->adev) {
		ret = -EBUSY;
		goto out;
	}
	adev = kzalloc(sizeof(*adev), GFP_KERNEL);
	if (!adev) {
		ret = -ENOMEM;
		goto out;
	}
	adev->name = PSL_VIVIAN_AUX_VIRTIO;
	adev->id = 0;
	adev->dev.parent = &f->pdev->dev;
	adev->dev.release = fk_adev_release;
	ret = auxiliary_device_init(adev);
	if (ret) {
		kfree(adev);
		goto out;
	}
	ret = __auxiliary_device_add(adev, PSL_VIVIAN_AUX_MODNAME);
	if (ret) {
		auxiliary_device_uninit(adev);
		goto out;
	}
	f->adev = adev;
out:
	mutex_unlock(&f->adev_lock);
	return ret;
}

static void fk_aux_del(struct psl_vivian *f)
{
	mutex_lock(&f->adev_lock);
	if (f->adev) {
		auxiliary_device_delete(f->adev);
		auxiliary_device_uninit(f->adev);
		f->adev = NULL;
	}
	mutex_unlock(&f->adev_lock);
}

/* ------------------------------------------------------------- debugfs */

static int fk_state_show(struct seq_file *s, void *unused)
{
	struct psl_vivian *f = s->private;

	mutex_lock(&f->mutex);
	seq_printf(s, "status: %u\nactive: %d\nactivations: %u\nresets: %u\nincomplete: %u\n",
		   READ_ONCE(f->tbl[0x170]), f->active, f->activations, f->resets, f->incomplete);
	seq_printf(s, "vring0: %#llx\nvring1: %#llx\nvring0_num_align: %#x %#x\nvring1_num_align: %#x %#x\n",
		   fk_get64(f->tbl, 0x180), fk_get64(f->tbl, 0x1a0),
		   fk_get32(f->tbl, 0x198), fk_get32(f->tbl, 0x19c),
		   fk_get32(f->tbl, 0x1b8), fk_get32(f->tbl, 0x1bc));
	seq_printf(s, "bufs_dma: %#llx\nbufs_len: %#x\n", fk_get64(f->tbl, 0x1c0),
		   fk_get32(f->tbl, 0x1d8));
	seq_printf(s, "kicks_vq0: %u\nkicks_vq1: %u\nkick_bad: %u\ntxdone: %u\n",
		   f->kicks[0], f->kicks[1], f->kick_bad, f->txdone);
	seq_printf(s, "a2v: %u\necho: %u\nv2a_sent: %u\nv2a_pending: %u\nv2a_drop: %u\nrx_delivered: %u\nrxq_drop: %u\n",
		   f->a2v, f->echo, f->v2a_sent, f->v2a_n, f->v2a_drop, f->rx_delivered,
		   f->rxq_drop);
	seq_printf(s, "addr_err: %u\nlen_err: %u\nflag_err: %u\nhead_err: %u\ngeom_err: %u\n",
		   f->addr_err, f->len_err, f->flag_err, f->head_err, f->geom_err);
	seq_printf(s, "last_a2v: %#x %#x %u\nstalled: %d\naux: %s\n", f->last_src, f->last_dst,
		   f->last_len, f->stalled, f->adev ? dev_name(&f->adev->dev) : "-");
	mutex_unlock(&f->mutex);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(fk_state);

static ssize_t fk_cmd_write(struct file *file, const char __user *ubuf, size_t len,
			    loff_t *ppos)
{
	struct psl_vivian *f = file->private_data;
	unsigned int off, val, dst, src;
	char *buf, *p;
	int n = 0, ret = len;

	if (len > 1200)
		return -EINVAL;
	buf = kzalloc(len + 1, GFP_KERNEL);
	if (!buf)
		return -ENOMEM;
	if (copy_from_user(buf, ubuf, len)) {
		kfree(buf);
		return -EFAULT;
	}
	p = strim(buf);
	if (!strcmp(p, "aux-del")) {
		fk_aux_del(f);			/* not under f->mutex: the driver's remove calls shutdown */
	} else if (!strcmp(p, "aux-add")) {
		if (fk_aux_add(f))
			ret = -EIO;
	} else {
		mutex_lock(&f->mutex);
		if (!strcmp(p, "publish")) {
			fk_publish(f);
		} else if (sscanf(p, "set %x %x", &off, &val) == 2 && off <= FK_RSC_SIZE - 4) {
			fk_put32(f->tbl, off & ~3u, val);
		} else if (sscanf(p, "setb %x %x", &off, &val) == 2 && off < FK_RSC_SIZE) {
			f->tbl[off] = val;
		} else if (!strcmp(p, "a55")) {
			fk_queue_rx(f, 0xa55);
		} else if (sscanf(p, "word %x", &val) == 1) {
			fk_queue_rx(f, val);
		} else if (sscanf(p, "send %x %x %n", &dst, &src, &n) == 2 && n > 0) {
			fk_v2a_push(f, src, dst, p + n, min_t(size_t, strlen(p + n), FK_MAX_PAYLOAD));
		} else if (!strcmp(p, "stall 1")) {
			WRITE_ONCE(f->stalled, true);
		} else if (!strcmp(p, "stall 0")) {
			WRITE_ONCE(f->stalled, false);
		} else if (strcmp(p, "kick")) {
			ret = -EINVAL;
		}
		mutex_unlock(&f->mutex);
		queue_work(f->wq, &f->work);
	}
	kfree(buf);
	return ret;
}

static const struct file_operations fk_cmd_fops = {
	.owner = THIS_MODULE,
	.open = simple_open,
	.write = fk_cmd_write,
	.llseek = noop_llseek,
};

/* ------------------------------------------------------------ platform */

static int fk_probe(struct platform_device *pdev)
{
	struct psl_vivian *f = fk;
	unsigned int i;
	int ret;

	f->pdev = pdev;
	pdev->dev.dma_coherent = true;		/* QEMU virt PCIe is coherent too */
	ret = dma_set_mask_and_coherent(&pdev->dev, DMA_BIT_MASK(PSL_VIVIAN_DMA_BITS));
	if (ret)
		return ret;
	for (i = 0; i < FK_NCHAN; i++)
		f->chans[i].con_priv = f;
	f->mbox.dev = &pdev->dev;
	f->mbox.chans = f->chans;
	f->mbox.num_chans = FK_NCHAN;
	f->mbox.ops = &fk_mbox_ops;
	f->mbox.txdone_irq = true;
	ret = mbox_controller_register(&f->mbox);
	if (ret)
		return ret;
	mutex_lock(&f->mutex);
	fk_publish(f);				/* "QEMU reset" content (device-spec 8.4) */
	mutex_unlock(&f->mutex);
	ret = fk_aux_add(f);
	if (ret) {
		mbox_controller_unregister(&f->mbox);
		return ret;
	}
	dev_info(&pdev->dev, "psl_vvfake ready (TEST ONLY): %s/%s, table %px\n",
		 PSL_VIVIAN_AUX_MODNAME, PSL_VIVIAN_AUX_VIRTIO, f->tbl);
	return 0;
}

static void fk_remove(struct platform_device *pdev)
{
	struct psl_vivian *f = fk;

	fk_aux_del(f);
	mbox_controller_unregister(&f->mbox);
	cancel_work_sync(&f->work);
}

static struct platform_driver fk_driver = {
	.probe = fk_probe,
	.remove = fk_remove,
	.driver = { .name = "psl_vvfake" },
};

static struct platform_device *fk_pdev;

static int __init fk_init(void)
{
	struct platform_device_info pi = {
		.name = "psl_vvfake",
		.id = PLATFORM_DEVID_NONE,
		.dma_mask = DMA_BIT_MASK(PSL_VIVIAN_DMA_BITS),
	};
	struct psl_vivian *f;
	int ret;

	f = kzalloc(sizeof(*f), GFP_KERNEL);
	if (!f)
		return -ENOMEM;
	mutex_init(&f->mutex);
	mutex_init(&f->adev_lock);
	spin_lock_init(&f->lock);
	INIT_WORK(&f->work, fk_work);
	INIT_DELAYED_WORK(&f->poll, fk_poll);
	f->tbl = kzalloc(FK_RSC_SIZE, GFP_KERNEL);
	f->v2a = kcalloc(FK_V2AQ, sizeof(*f->v2a), GFP_KERNEL);
	f->wq = alloc_ordered_workqueue("psl_vvfake", 0);
	if (!f->tbl || !f->v2a || !f->wq) {
		ret = -ENOMEM;
		goto err;
	}
	fk = f;
	ret = platform_driver_register(&fk_driver);
	if (ret)
		goto err;
	fk_pdev = platform_device_register_full(&pi);
	if (IS_ERR(fk_pdev)) {
		ret = PTR_ERR(fk_pdev);
		goto err_drv;
	}
	if (!f->pdev) {			/* probe failed */
		ret = -ENODEV;
		goto err_pdev;
	}
	queue_delayed_work(f->wq, &f->poll, msecs_to_jiffies(FK_POLL_MS));
	f->dbg = debugfs_create_dir("psl_vvfake", NULL);
	debugfs_create_file("cmd", 0200, f->dbg, f, &fk_cmd_fops);
	debugfs_create_file("state", 0444, f->dbg, f, &fk_state_fops);
	return 0;

err_pdev:
	platform_device_unregister(fk_pdev);
err_drv:
	platform_driver_unregister(&fk_driver);
err:
	fk = NULL;
	if (f->wq)
		destroy_workqueue(f->wq);
	kfree(f->v2a);
	kfree(f->tbl);
	kfree(f);
	return ret;
}
module_init(fk_init);

static void __exit fk_exit(void)
{
	struct psl_vivian *f = fk;

	debugfs_remove(f->dbg);
	cancel_delayed_work_sync(&f->poll);
	platform_device_unregister(fk_pdev);
	platform_driver_unregister(&fk_driver);
	destroy_workqueue(f->wq);
	fk = NULL;
	kfree(f->v2a);
	kfree(f->tbl);
	kfree(f);
}
module_exit(fk_exit);

MODULE_DESCRIPTION("TEST ONLY: fake Vivian provider for psl_vivian_virtio tests");
MODULE_LICENSE("GPL");
