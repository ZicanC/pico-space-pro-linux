// SPDX-License-Identifier: GPL-2.0
/*
 * psl_vivian_mbox - B2a: mailbox controllers for the Vivian IPC domains,
 * register / memory mode, the memory-mode handshake and the (4,2)
 * demultiplexing of handshake vs client traffic.
 *
 * Specification (clean room): docs/driver-plan.md 4.1; docs/device-spec.md
 * 5 (PL320 channel registers, directions, tx-ack/rx MSI map), 6 (memory
 * mode rings, handshake), 7 (msg_id layout); docs/p0-dep-copro_liteipc.md
 * (C)1-8. Interface: include/psl_vivian_mbox.h.
 *
 * Model:
 *  - One mbox_controller per IPC domain (channels 3/3/3/9/3). Domains 1-3
 *    txdone_irq (tx-ack MSI 26+c / 20+c / 23+c), domain 5 txdone_poll
 *    (done = SEND != 1, 1 ms), domain 4 receive only (rx MSI 11+c).
 *  - Every vector (rx 11..19, tx-ack 20..28) is requested once at probe,
 *    vector 13 last-but-five after all handshake state exists (the device
 *    starts the handshake when vector 13 is unmasked, device-spec 6.6).
 *    Channel startup/shutdown only change software state.
 *  - Transmit engine per AP->V channel: one client slot (from send_data)
 *    and one internal slot (the handshake's ring info on (2,2)); one
 *    transfer at a time, internal first. send_data never fails for
 *    transient conditions (the mailbox core does not retry after an
 *    error): register mode = read SEND, != 1 -> DR0..DR(n-1), SEND = 1,
 *    wait for the tx-ack MSI; SEND == 1 -> re-read every 1 ms; memory mode
 *    = SEND 0 -> element at w -> dma_wmb -> w+1 -> SEND 1 (that order is
 *    how the device recognises a memory-mode doorbell, device-spec 5.3),
 *    ring full -> re-check every 1 ms and re-ring the doorbell without a
 *    new element every 100 ms (recovers lost doorbells; an addition to
 *    driver-plan 4.1, visible only while a ring is full). A transfer that does not complete
 *    within 1 s of its start ends with -ETIMEDOUT. Completions are passed
 *    to the mailbox core from an irq_work (never from send_data).
 *  - Receive (threaded irq): register mode = SEND must read 1, then DR0..6,
 *    SEND = 2 (always, client or not), then dispatch; memory mode (A55
 *    rings 2/4/6) = read w, w < 254 else the channel is marked broken for
 *    the rest of the binding, dma_rmb, elements r..w-1, dma_mb, write r.
 *    n = 254 and esz = 32 are local constants, never re-read.
 *  - Dispatch: on (4,2) a first word 0x2223130a goes to the handshake;
 *    everything else goes to the bound client or, before a client bound
 *    (startup), to a 64-entry early buffer replayed in order at startup,
 *    followed by one active drain of DR / ring.
 *  - Handshake (AP side, device-spec 6.6, driver-plan 4.1): the first
 *    0x2223130a on (4,2) is Vivian's request -> work: allocate the 0xc000
 *    ring buffer (6 rings, n = 254, esz = 32, r = w = 0), send
 *    {0x2223130a, 0xc000, lo, hi, 254, 32} on (2,2) in register mode
 *    through the internal slot, wait for its tx-ack (1 s); the next
 *    0x2223130a is the response: word 1 == 0 -> switch (2,0..2) and
 *    (4,0..2) to the rings and complete mem_ready; != 0 or no response in
 *    10 s -> failed, register mode stays. Requests seen before the ring
 *    info was taken are logged and ignored; a request after a failure
 *    restarts the handshake; 0x2223130a after success is ignored.
 *    Ring info written but not acknowledged within 1 s (Vivian stalled):
 *    while SEND(2,2) still reads 1 the ring info is still posted and Vivian
 *    takes it when it recovers, so the handshake keeps waiting (up to
 *    120 s) instead of failing; once SEND(2,2) no longer reads 1 (or a late
 *    tx-ack arrives) the ring info counts as taken and the next 0x2223130a
 *    is the response. A ring info still posted when the handshake failed
 *    is remembered: a 0x2223130a that arrives after Vivian took it is that
 *    response, not a new request (no split brain with Vivian in memory mode
 *    and the AP in register mode). The state moves to wait-response in the
 *    tx-ack interrupt itself, so a response that overtakes the irq_work is
 *    not mistaken for a repeated request.
 *    Fully interrupt/work driven, cancellable at remove (no unstoppable
 *    retry loop).
 *  - All ones from SEND = dead link: nothing is acknowledged or delivered,
 *    psl_vivian_report_link_down() is called, transfers end with -EIO.
 */
#include <linux/auxiliary_bus.h>
#include <linux/debugfs.h>
#include <linux/dma-mapping.h>
#include <linux/hrtimer.h>
#include <linux/interrupt.h>
#include <linux/io.h>
#include <linux/irq_work.h>
#include <linux/jiffies.h>
#include <linux/ktime.h>
#include <linux/mailbox_controller.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"
#include "psl_vivian_mbox.h"

/* PL320-style channel block (device-spec 5.2) */
#define MBX_CHAN_STRIDE		0x40
#define MBX_SEND		0x20
#define MBX_DR(i)		(0x24 + 4 * (i))
#define SEND_POSTED		1	/* sender wrote a message */
#define SEND_TAKEN		2	/* receiver took it */

/* memory mode (device-spec 6.1, 6.2) */
#define RINGBUF_SIZE		0xc000
#define RING_SIZE		0x2000
#define RING_N			254
#define RING_ESZ		32
#define RING_HDR		0x40
#define RING_MEM_CHANS		3	/* (2,0..2) and (4,0..2) */
#define RING_TX_IDX(c)		(2 * (c))	/* ring 2c+1 */
#define RING_RX_IDX(c)		(2 * (c) + 1)	/* ring 2c+2 */

#define TX_TIMEOUT_MS		1000
#define TX_POLL_US		1000
#define TX_REKICK_MS		100	/* doorbell re-ring interval while a ring is full */
#define EARLY_MAX		64
#define HS_RESP_TIMEOUT_MS	10000
#define HS_RI_WAIT_MS		120000	/* ring info posted but not taken (stalled Vivian) */
#define HS_RI_POLL_MS		100
#define PSL_MBOX_OWNER		"psl_vivian_mbox"

static_assert(6 * RING_SIZE == RINGBUF_SIZE);
static_assert(RING_HDR + RING_N * RING_ESZ <= RING_SIZE);

struct psl_ring_hdr {
	__le32 rsvd;		/* +0x00, 0 */
	__le32 n;		/* +0x04 element count */
	__le32 esz;		/* +0x08 element size */
	__le32 r;		/* +0x0c read index (consumer) */
	__le32 w;		/* +0x10 write index (producer) */
};

static const struct psl_dom_info {
	enum psl_vivian_region_id rgn;
	u8 nchan;
	u8 txack;		/* first tx-ack vector, 0 = none */
	bool rx;		/* domain 4: V->AP */
	bool poll;		/* domain 5: no tx-ack */
} psl_dom_info[PSL_IPC_NR_DOMS] = {
	[PSL_IPC_DOM_SCP]  = { PSL_VIVIAN_RGN_SCP_PLC, 3, 26 },
	[PSL_IPC_DOM_A55]  = { PSL_VIVIAN_RGN_A55_PLC1, 3, 20 },
	[PSL_IPC_DOM_SH0]  = { PSL_VIVIAN_RGN_SH_PLC0, 3, 23 },
	[PSL_IPC_DOM_PCIE] = { PSL_VIVIAN_RGN_PCIE_MAILBOX, 9, 0, .rx = true },
	[PSL_IPC_DOM_SH1]  = { PSL_VIVIAN_RGN_SH_PLC1, 3, 0, .poll = true },
};

enum psl_tx_state {
	TX_IDLE,
	TX_WAIT_FREE,		/* not written yet: SEND == 1 or ring full */
	TX_WAIT_ACK,		/* register mode, waiting for the tx-ack MSI */
	TX_WAIT_POLL,		/* domain 5, waiting for SEND != 1 */
	TX_STUCK,		/* domain 5 gave up; the core's tx_tout ends it */
};

enum { SLOT_CLIENT, SLOT_INTERNAL, NR_SLOTS };

struct psl_tx_slot {
	struct psl_ipc_msg msg;
	bool used;		/* waiting or in flight */
	bool done;		/* finished, notification pending (irq_work) */
	int result;
};

struct psl_mdom;
struct psl_vivian_mbox;

struct psl_mchan {
	struct psl_vivian_mbox *mb;
	struct psl_mdom *dom;
	struct mbox_chan *chan;
	unsigned int d, c;
	void __iomem *regs;
	int irq;		/* rx (domain 4) or tx-ack irq; 0 = none */
	char irq_name[20];
	/* memory mode (A55 channels 0..2 only) */
	bool mem;
	bool int_posted;	/* internal message written (DRs + SEND = 1) this attempt */
	bool broken;
	u32 lidx;		/* own ring index: tx -> w, rx -> r */
	ktime_t rekick;		/* next allowed doorbell re-ring (ring full) */
	/* transmit engine (protected by lock) */
	spinlock_t lock;
	struct psl_tx_slot slot[NR_SLOTS];
	int active;		/* slot in flight or -1 */
	enum psl_tx_state state;
	ktime_t deadline;
	bool bound;		/* client bound (tx channels) */
	/* receive (protected by rx_lock) */
	struct mutex rx_lock;
	bool rx_active;		/* client bound and early buffer replayed */
	struct psl_ipc_msg early[EARLY_MAX];
	unsigned int early_head, early_n;
	/* statistics */
	u32 n_tx, n_tx_err, n_rx, n_spurious, n_early, n_early_drop, n_rekick;
};

struct psl_mdom {
	struct mbox_controller ctrl;
	struct mbox_chan chans[PSL_IPC_MAX_CHANS];
	struct psl_mchan mc[PSL_IPC_MAX_CHANS];
	const struct psl_dom_info *info;
	unsigned int d;
	bool registered;
};

enum psl_hs_state {
	HS_IDLE,		/* no request yet in this binding */
	HS_REQ,			/* request seen, work queued */
	HS_SENDING,		/* ring info queued, tx-ack pending */
	HS_WAIT_RESP,		/* ring info acknowledged, waiting for response */
	HS_RESP,		/* response received, work switching */
	HS_DONE,		/* memory mode */
	HS_FAILED,
};

static const char * const psl_hs_names[] = {
	"idle", "request", "sending", "wait-response", "response", "done", "failed",
};

struct psl_vivian_mbox {
	struct auxiliary_device *adev;
	struct psl_vivian *v;
	struct device *dev;
	struct psl_mdom dom[PSL_IPC_NR_DOMS];
	struct auxiliary_device *aux_liteipc;
	bool dead;		/* removing or link down */
	struct notifier_block nb;
	struct hrtimer timer;	/* 1 ms tick while a transfer waits */
	spinlock_t timer_lock;
	struct irq_work done_work;
	/* handshake */
	spinlock_t hs_lock;
	enum psl_hs_state hs;
	struct work_struct hs_work;
	wait_queue_head_t hs_wq;
	bool hs_tx_done;
	int hs_tx_result;
	u32 hs_resp;
	bool hs_ri_pending;	/* failed with the ring info still posted */
	bool hs_late_resp;	/* ... and its response came later: hs_work completes */
	unsigned int hs_dup, hs_late, hs_rounds, hs_ri_waits;
	void *ringbuf;
	dma_addr_t ringbuf_dma;
	wait_queue_head_t mem_wq;
	bool mem_ready;
	struct dentry *dbg;
};

static void psl_tx_kick(struct psl_mchan *mc);

/* ------------------------------------------------------------ helpers */

static inline struct psl_ring_hdr *psl_ring(struct psl_vivian_mbox *mb,
					     unsigned int idx)
{
	return mb->ringbuf + idx * RING_SIZE;
}

static inline __le32 *psl_ring_elem(struct psl_vivian_mbox *mb,
				    unsigned int idx, u32 i)
{
	return mb->ringbuf + idx * RING_SIZE + RING_HDR + i * RING_ESZ;
}

static void psl_link_lost(struct psl_vivian_mbox *mb)
{
	if (!READ_ONCE(mb->dead))
		psl_vivian_report_link_down(mb->v);
}

static void psl_timer_arm(struct psl_vivian_mbox *mb)
{
	unsigned long flags;

	spin_lock_irqsave(&mb->timer_lock, flags);
	if (!READ_ONCE(mb->dead) && !hrtimer_is_queued(&mb->timer))
		hrtimer_start(&mb->timer, ns_to_ktime(TX_POLL_US * NSEC_PER_USEC), HRTIMER_MODE_REL);
	spin_unlock_irqrestore(&mb->timer_lock, flags);
}

/* ------------------------------------------------------ transmit engine */

/* mc->lock held: end the active transfer with r */
static void psl_tx_finish(struct psl_mchan *mc, int r)
{
	struct psl_tx_slot *s = &mc->slot[mc->active];

	/*
	 * Ring info acknowledged: wait for the response from here on, before
	 * the irq_work runs (a response may overtake it on another CPU).
	 * Lock order mc->lock -> hs_lock; interrupts are off here.
	 */
	if (mc->active == SLOT_INTERNAL && !r) {
		spin_lock(&mc->mb->hs_lock);
		if (mc->mb->hs == HS_SENDING)
			mc->mb->hs = HS_WAIT_RESP;
		spin_unlock(&mc->mb->hs_lock);
	}

	s->used = false;
	if (r)
		mc->n_tx_err++;
	else
		mc->n_tx++;
	/* domain 5: the core learns completion from last_tx_done */
	if (mc->active == SLOT_INTERNAL || !mc->dom->info->poll) {
		s->done = true;
		s->result = r;
		irq_work_queue(&mc->mb->done_work);
	}
	mc->active = -1;
	mc->state = TX_IDLE;
}

/* mc->lock held; 0 written, -EBUSY not now, <0 error */
static int psl_tx_reg(struct psl_mchan *mc, const struct psl_ipc_msg *m)
{
	u32 send = readl(mc->regs + MBX_SEND);
	unsigned int i;

	if (PCI_POSSIBLE_ERROR(send))
		return -ENODEV;
	if (send == SEND_POSTED)
		return -EBUSY;
	for (i = 0; i < m->n; i++)
		writel(m->w[i], mc->regs + MBX_DR(i));
	writel(SEND_POSTED, mc->regs + MBX_SEND);
	return 0;
}

/* mc->lock held; memory mode on (2,c), c <= 2 */
static int psl_tx_mem(struct psl_mchan *mc, const struct psl_ipc_msg *m)
{
	struct psl_vivian_mbox *mb = mc->mb;
	unsigned int idx = RING_TX_IDX(mc->c);
	struct psl_ring_hdr *h = psl_ring(mb, idx);
	u32 r = le32_to_cpu(READ_ONCE(h->r));
	u32 w = mc->lidx;
	__le32 *e;
	unsigned int i;

	if (mc->broken)
		return -EIO;
	if (r >= RING_N) {
		mc->broken = true;
		dev_err(mb->dev, "(2,%u) ring read index %u out of range: channel broken\n",
			mc->c, r);
		return -EIO;
	}
	if ((w + 1) % RING_N == r) {
		/*
		 * Full. The device drains a ring only on a doorbell; if it lost
		 * some (e.g. it was stalled), nobody would move. Ring the doorbell
		 * again without a new element (SEND 0 -> 1, device-spec 5.3: it
		 * then processes r..w), at most every TX_REKICK_MS.
		 */
		if (ktime_after(ktime_get(), mc->rekick)) {
			writel(0, mc->regs + MBX_SEND);
			writel(SEND_POSTED, mc->regs + MBX_SEND);
			mc->rekick = ktime_add_ms(ktime_get(), TX_REKICK_MS);
			mc->n_rekick++;
		}
		return -EBUSY;
	}
	writel(0, mc->regs + MBX_SEND);
	e = psl_ring_elem(mb, idx, w);
	for (i = 0; i < RING_ESZ / 4; i++)
		WRITE_ONCE(e[i], cpu_to_le32(i < m->n ? m->w[i] : 0));
	dma_wmb();
	w = (w + 1) % RING_N;
	mc->lidx = w;
	WRITE_ONCE(h->w, cpu_to_le32(w));
	writel(SEND_POSTED, mc->regs + MBX_SEND);	/* writel orders h->w first */
	return 0;
}

/* mc->lock held: start / continue transfers */
static void psl_tx_kick(struct psl_mchan *mc)
{
	struct psl_vivian_mbox *mb = mc->mb;
	struct psl_tx_slot *s;
	int ret;

	for (;;) {
		if (mc->active < 0) {
			if (mc->slot[SLOT_INTERNAL].used)
				mc->active = SLOT_INTERNAL;
			else if (mc->slot[SLOT_CLIENT].used)
				mc->active = SLOT_CLIENT;
			else
				return;
			mc->state = TX_WAIT_FREE;
			mc->deadline = ktime_add_ms(ktime_get(), TX_TIMEOUT_MS);
		}
		if (mc->state != TX_WAIT_FREE)
			return;
		s = &mc->slot[mc->active];
		if (READ_ONCE(mb->dead)) {
			psl_tx_finish(mc, -EIO);
			continue;
		}
		ret = mc->mem ? psl_tx_mem(mc, &s->msg) : psl_tx_reg(mc, &s->msg);
		if (ret == -EBUSY) {
			if (ktime_after(ktime_get(), mc->deadline)) {
				if (mc->dom->info->poll) {
					mc->state = TX_STUCK;
					return;
				}
				dev_dbg(mb->dev, "(%u,%u) busy for %d ms\n", mc->d, mc->c,
					TX_TIMEOUT_MS);
				psl_tx_finish(mc, -ETIMEDOUT);
				continue;
			}
			psl_timer_arm(mb);
			return;
		}
		if (ret == -ENODEV) {
			psl_link_lost(mb);
			psl_tx_finish(mc, -EIO);
			continue;
		}
		if (ret) {
			psl_tx_finish(mc, ret);
			continue;
		}
		if (mc->active == SLOT_INTERNAL)
			mc->int_posted = true;
		if (mc->mem) {
			psl_tx_finish(mc, 0);		/* no acknowledgement */
			continue;
		}
		if (mc->dom->info->poll) {
			mc->state = TX_WAIT_POLL;
			return;
		}
		mc->state = TX_WAIT_ACK;
		psl_timer_arm(mb);			/* for the deadline */
		return;
	}
}

static enum hrtimer_restart psl_timer_fn(struct hrtimer *t)
{
	struct psl_vivian_mbox *mb = container_of(t, struct psl_vivian_mbox, timer);
	bool again = false;
	unsigned int d, c;
	unsigned long flags;

	for (d = 1; d < PSL_IPC_NR_DOMS; d++) {
		struct psl_mdom *dom = &mb->dom[d];

		if (dom->info->rx || !dom->registered)
			continue;
		for (c = 0; c < dom->info->nchan; c++) {
			struct psl_mchan *mc = &dom->mc[c];

			spin_lock_irqsave(&mc->lock, flags);
			if (mc->state == TX_WAIT_ACK &&
			    ktime_after(ktime_get(), mc->deadline)) {
				dev_dbg(mb->dev, "(%u,%u) no tx-ack in %d ms\n", d, c,
					TX_TIMEOUT_MS);
				psl_tx_finish(mc, -ETIMEDOUT);
			}
			if (mc->state == TX_WAIT_FREE || mc->active < 0)
				psl_tx_kick(mc);
			if (mc->state == TX_WAIT_FREE || mc->state == TX_WAIT_ACK)
				again = true;
			spin_unlock_irqrestore(&mc->lock, flags);
		}
	}
	if (!again || READ_ONCE(mb->dead))
		return HRTIMER_NORESTART;
	spin_lock_irqsave(&mb->timer_lock, flags);
	if (!hrtimer_is_queued(t))
		hrtimer_forward_now(t, ns_to_ktime(TX_POLL_US * NSEC_PER_USEC));
	spin_unlock_irqrestore(&mb->timer_lock, flags);
	return HRTIMER_RESTART;
}

/* completions -> mailbox core / handshake, outside every controller lock */
static void psl_done_work(struct irq_work *w)
{
	struct psl_vivian_mbox *mb = container_of(w, struct psl_vivian_mbox, done_work);
	unsigned int d, c;

	for (d = 1; d < PSL_IPC_NR_DOMS; d++) {
		struct psl_mdom *dom = &mb->dom[d];

		if (dom->info->rx || !dom->registered)
			continue;
		for (c = 0; c < dom->info->nchan; c++) {
			struct psl_mchan *mc = &dom->mc[c];
			unsigned long flags;
			bool cdone, idone;
			int cr, ir;

			spin_lock_irqsave(&mc->lock, flags);
			cdone = mc->slot[SLOT_CLIENT].done && mc->bound;
			cr = mc->slot[SLOT_CLIENT].result;
			mc->slot[SLOT_CLIENT].done = false;
			idone = mc->slot[SLOT_INTERNAL].done;
			ir = mc->slot[SLOT_INTERNAL].result;
			mc->slot[SLOT_INTERNAL].done = false;
			spin_unlock_irqrestore(&mc->lock, flags);

			if (cdone)
				mbox_chan_txdone(mc->chan, cr);
			if (idone) {
				spin_lock_irqsave(&mb->hs_lock, flags);
				if (mb->hs == HS_SENDING && !ir)
					mb->hs = HS_WAIT_RESP;
				mb->hs_tx_result = ir;
				mb->hs_tx_done = true;
				spin_unlock_irqrestore(&mb->hs_lock, flags);
				wake_up_all(&mb->hs_wq);
			}
		}
	}
}

static irqreturn_t psl_txack_irq(int irq, void *data)
{
	struct psl_mchan *mc = data;
	bool late = false;

	spin_lock(&mc->lock);
	if (mc->active >= 0 && mc->state == TX_WAIT_ACK) {
		psl_tx_finish(mc, 0);
		psl_tx_kick(mc);
	} else {
		mc->n_spurious++;
		/* may be the late ack of a ring info still posted: let hs_work look */
		late = mc->int_posted;
	}
	spin_unlock(&mc->lock);
	if (late)
		wake_up_all(&mc->mb->hs_wq);
	return IRQ_HANDLED;
}

/*
 * The ring info of this attempt was written and Vivian took it: SEND(2,2)
 * no longer reads 1 (Vivian sets 2 when it takes a message, device-spec
 * 5.3). Any context; reads one register.
 */
static bool psl_hs_ri_taken(struct psl_vivian_mbox *mb)
{
	struct psl_mchan *tx = &mb->dom[PSL_IPC_DOM_A55].mc[2];
	u32 send;

	if (!READ_ONCE(tx->int_posted))
		return false;
	send = readl(tx->regs + MBX_SEND);
	return !PCI_POSSIBLE_ERROR(send) && send != SEND_POSTED;
}

/* ------------------------------------------------------------- receive */

static void psl_hs_rx(struct psl_vivian_mbox *mb, const struct psl_ipc_msg *m,
		      bool via_ring)
{
	enum psl_hs_state old, new;
	unsigned long flags;
	bool queue = false;

	spin_lock_irqsave(&mb->hs_lock, flags);
	old = mb->hs;
	switch (mb->hs) {
	case HS_FAILED:
		if (mb->hs_ri_pending && psl_hs_ri_taken(mb)) {
			/* the response to the ring info that was still posted */
			mb->hs_ri_pending = false;
			mb->hs_late_resp = true;
			mb->hs_resp = m->w[1];
			mb->hs = HS_RESP;
			queue = true;
			break;
		}
		fallthrough;
	case HS_IDLE:
		mb->hs_ri_pending = false;
		mb->hs = HS_REQ;
		queue = true;
		break;
	case HS_SENDING:
		if (psl_hs_ri_taken(mb)) {
			/* taken, tx-ack not seen yet: this is the response */
			mb->hs_resp = m->w[1];
			mb->hs = HS_RESP;
			break;
		}
		fallthrough;
	case HS_REQ:
		mb->hs_dup++;
		break;
	case HS_WAIT_RESP:
		mb->hs_resp = m->w[1];
		mb->hs = HS_RESP;
		break;
	default:
		mb->hs_late++;
		break;
	}
	new = mb->hs;
	spin_unlock_irqrestore(&mb->hs_lock, flags);

	switch (old) {
	case HS_IDLE:
	case HS_FAILED:
		if (new == HS_RESP)
			dev_info(mb->dev, "handshake: late response 0x%x to the posted ring info\n",
				 m->w[1]);
		else
			dev_info(mb->dev, "handshake: request from Vivian%s\n",
				 old == HS_FAILED ? " (restart after failure)" : "");
		break;
	case HS_REQ:
	case HS_SENDING:
		if (new == HS_RESP) {
			dev_info(mb->dev, "handshake: response 0x%x\n", m->w[1]);
			wake_up_all(&mb->hs_wq);
		} else {
			dev_info(mb->dev, "handshake: repeated request ignored (ring info pending)\n");
		}
		break;
	case HS_WAIT_RESP:
		dev_info(mb->dev, "handshake: response 0x%x\n", m->w[1]);
		wake_up_all(&mb->hs_wq);
		break;
	default:
		dev_info(mb->dev, "handshake: late 0x%08x/0x%x ignored (%s, %s)\n",
			 m->w[0], m->w[1], psl_hs_names[old], via_ring ? "ring" : "register");
		break;
	}
	if (queue)
		schedule_work(&mb->hs_work);
}

/* rx_lock held */
static void psl_rx_deliver(struct psl_mchan *mc, const struct psl_ipc_msg *m,
			   bool via_ring)
{
	if (mc->c == 2 && m->w[0] == PSL_MSGID_HANDSHAKE) {
		psl_hs_rx(mc->mb, m, via_ring);
		return;
	}
	if (mc->rx_active) {
		mbox_chan_received_data(mc->chan, (void *)m);
		return;
	}
	if (mc->early_n == EARLY_MAX) {
		mc->early_head = (mc->early_head + 1) % EARLY_MAX;
		mc->early_n--;
		mc->n_early_drop++;
		dev_warn_ratelimited(mc->mb->dev,
				     "(4,%u) early buffer full: oldest dropped\n", mc->c);
	}
	mc->early[(mc->early_head + mc->early_n) % EARLY_MAX] = *m;
	mc->early_n++;
	mc->n_early++;
}

/* rx_lock held; ring 2c+2 of (4,c) */
static bool psl_rx_ring(struct psl_mchan *mc)
{
	struct psl_vivian_mbox *mb = mc->mb;
	unsigned int idx = RING_RX_IDX(mc->c);
	struct psl_ring_hdr *h = psl_ring(mb, idx);
	struct psl_ipc_msg m;
	bool any = false;
	u32 w, r = mc->lidx;
	unsigned int i;

	for (;;) {
		w = le32_to_cpu(READ_ONCE(h->w));
		if (w >= RING_N) {
			mc->broken = true;
			dev_err(mb->dev, "(4,%u) ring write index %u out of range: channel broken\n",
				mc->c, w);
			return any;
		}
		if (w == r)
			return any;
		dma_rmb();
		while (r != w) {
			__le32 *e = psl_ring_elem(mb, idx, r);

			for (i = 0; i < PSL_IPC_WORDS; i++)
				m.w[i] = le32_to_cpu(READ_ONCE(e[i]));
			m.n = PSL_IPC_WORDS;
			r = (r + 1) % RING_N;
			mc->n_rx++;
			any = true;
			psl_rx_deliver(mc, &m, true);
		}
		dma_mb();
		mc->lidx = r;
		WRITE_ONCE(h->r, cpu_to_le32(r));
	}
}

/* rx_lock held: take everything the device posted on (4,c); irq: count spurious */
static void psl_rx_drain(struct psl_mchan *mc, bool irq)
{
	struct psl_ipc_msg m;
	bool any = false;
	unsigned int i;
	u32 send;

	if (READ_ONCE(mc->mb->dead))
		return;
	send = readl(mc->regs + MBX_SEND);
	if (PCI_POSSIBLE_ERROR(send)) {
		psl_link_lost(mc->mb);
		return;
	}
	if (send == SEND_POSTED) {
		for (i = 0; i < PSL_IPC_WORDS; i++)
			m.w[i] = readl(mc->regs + MBX_DR(i));
		m.n = PSL_IPC_WORDS;
		writel(SEND_TAKEN, mc->regs + MBX_SEND);	/* before dispatch */
		mc->n_rx++;
		any = true;
		psl_rx_deliver(mc, &m, false);
	}
	if (mc->mem && !mc->broken && psl_rx_ring(mc))
		any = true;
	if (!any && irq)
		mc->n_spurious++;
}

static irqreturn_t psl_rx_hardirq(int irq, void *data)
{
	return IRQ_WAKE_THREAD;
}

static irqreturn_t psl_rx_thread(int irq, void *data)
{
	struct psl_mchan *mc = data;

	mutex_lock(&mc->rx_lock);
	psl_rx_drain(mc, true);
	mutex_unlock(&mc->rx_lock);
	return IRQ_HANDLED;
}

/* ----------------------------------------------------------- handshake */

static void psl_rings_init(struct psl_vivian_mbox *mb)
{
	unsigned int k;

	memset(mb->ringbuf, 0, RINGBUF_SIZE);
	for (k = 0; k < 2 * RING_MEM_CHANS; k++) {
		struct psl_ring_hdr *h = psl_ring(mb, k);

		h->n = cpu_to_le32(RING_N);
		h->esz = cpu_to_le32(RING_ESZ);
	}
	dma_wmb();
}

static void psl_switch_mem(struct psl_vivian_mbox *mb, bool on)
{
	unsigned long flags;
	unsigned int c;

	for (c = 0; c < RING_MEM_CHANS; c++) {
		struct psl_mchan *tx = &mb->dom[PSL_IPC_DOM_A55].mc[c];
		struct psl_mchan *rx = &mb->dom[PSL_IPC_DOM_PCIE].mc[c];

		spin_lock_irqsave(&tx->lock, flags);
		tx->lidx = 0;
		tx->broken = false;
		tx->mem = on;
		spin_unlock_irqrestore(&tx->lock, flags);
		mutex_lock(&rx->rx_lock);
		rx->lidx = 0;
		rx->broken = false;
		rx->mem = on;
		mutex_unlock(&rx->rx_lock);
	}
}

static void psl_tx_internal_cancel(struct psl_mchan *mc)
{
	unsigned long flags;

	spin_lock_irqsave(&mc->lock, flags);
	if (mc->active == SLOT_INTERNAL) {
		mc->active = -1;
		mc->state = TX_IDLE;
	}
	mc->slot[SLOT_INTERNAL].used = false;
	mc->slot[SLOT_INTERNAL].done = false;
	psl_tx_kick(mc);
	spin_unlock_irqrestore(&mc->lock, flags);
}

static void psl_hs_set(struct psl_vivian_mbox *mb, enum psl_hs_state st)
{
	unsigned long flags;

	spin_lock_irqsave(&mb->hs_lock, flags);
	mb->hs = st;
	spin_unlock_irqrestore(&mb->hs_lock, flags);
}

/*
 * The ring info got no tx-ack in time. If it was written and SEND(2,2)
 * still reads 1, Vivian has not taken it (it may be stalled): it stays
 * posted and Vivian takes it when it recovers, so keep waiting (up to
 * HS_RI_WAIT_MS) until it is taken (SEND != 1, or the state moved on
 * because a late tx-ack or the response arrived). 0 = taken; -EIO = never
 * written; -ETIMEDOUT = still posted at the limit (*posted set);
 * -ENODEV = removed / link down.
 */
static int psl_hs_wait_posted(struct psl_vivian_mbox *mb, bool *posted)
{
	struct psl_mchan *tx = &mb->dom[PSL_IPC_DOM_A55].mc[2];
	unsigned long end = jiffies + msecs_to_jiffies(HS_RI_WAIT_MS);
	unsigned long flags;
	bool logged = false;
	u32 send;

	*posted = false;
	for (;;) {
		if (READ_ONCE(mb->dead))
			return -ENODEV;
		if (READ_ONCE(mb->hs) != HS_SENDING)
			return 0;		/* tx-ack (late) or response seen */
		if (!READ_ONCE(tx->int_posted))
			return -EIO;
		send = readl(tx->regs + MBX_SEND);
		if (PCI_POSSIBLE_ERROR(send)) {
			psl_link_lost(mb);
			return -ENODEV;
		}
		if (send != SEND_POSTED) {
			spin_lock_irqsave(&mb->hs_lock, flags);
			if (mb->hs == HS_SENDING)
				mb->hs = HS_WAIT_RESP;
			spin_unlock_irqrestore(&mb->hs_lock, flags);
			dev_info(mb->dev, "handshake: ring info taken late (SEND %u)\n", send);
			return 0;
		}
		if (!logged) {
			mb->hs_ri_waits++;
			dev_info(mb->dev, "handshake: no tx-ack for the ring info in %d ms, still posted: waiting for Vivian\n",
				 TX_TIMEOUT_MS);
			logged = true;
		}
		if (time_after(jiffies, end)) {
			*posted = true;
			return -ETIMEDOUT;
		}
		wait_event_timeout(mb->hs_wq, READ_ONCE(mb->dead) ||
				   READ_ONCE(mb->hs) != HS_SENDING,
				   msecs_to_jiffies(HS_RI_POLL_MS));
	}
}

/* Response received (hs == HS_RESP): switch or fail. */
static void psl_hs_complete(struct psl_vivian_mbox *mb)
{
	unsigned int c;

	if (mb->hs_resp) {
		psl_hs_set(mb, HS_FAILED);
		wake_up_all(&mb->mem_wq);
		dev_err(mb->dev, "handshake failed: rejected by Vivian (%d); register mode stays\n",
			-EPROTO);
		return;
	}
	psl_switch_mem(mb, true);
	psl_hs_set(mb, HS_DONE);
	WRITE_ONCE(mb->mem_ready, true);
	wake_up_all(&mb->mem_wq);
	dev_info(mb->dev, "handshake: memory mode on (2,0..2)/(4,0..2)\n");
	/* anything written to the rings before the switch */
	for (c = 0; c < RING_MEM_CHANS; c++) {
		struct psl_mchan *rx = &mb->dom[PSL_IPC_DOM_PCIE].mc[c];

		mutex_lock(&rx->rx_lock);
		if (rx->mem && !rx->broken)
			psl_rx_ring(rx);
		mutex_unlock(&rx->rx_lock);
	}
}

static void psl_hs_work(struct work_struct *work)
{
	struct psl_vivian_mbox *mb = container_of(work, struct psl_vivian_mbox, hs_work);
	struct psl_mchan *tx = &mb->dom[PSL_IPC_DOM_A55].mc[2];
	struct psl_ipc_msg m = { .n = 6 };
	bool posted = false;
	unsigned long flags;
	const char *why;
	int ret;

	spin_lock_irqsave(&mb->hs_lock, flags);
	if (mb->dead) {
		spin_unlock_irqrestore(&mb->hs_lock, flags);
		return;
	}
	if (mb->hs == HS_RESP && mb->hs_late_resp) {
		/* response to a ring info that was still posted at the failure */
		mb->hs_late_resp = false;
		spin_unlock_irqrestore(&mb->hs_lock, flags);
		psl_hs_complete(mb);
		return;
	}
	if (mb->hs != HS_REQ) {
		spin_unlock_irqrestore(&mb->hs_lock, flags);
		return;
	}
	mb->hs_ri_pending = false;
	spin_unlock_irqrestore(&mb->hs_lock, flags);

	if (!mb->ringbuf) {
		mb->ringbuf = psl_vivian_dma_alloc(mb->v, RINGBUF_SIZE,
						   &mb->ringbuf_dma, GFP_KERNEL);
		if (!mb->ringbuf) {
			why = "no ring buffer";
			ret = -ENOMEM;
			goto fail;
		}
	}
	psl_switch_mem(mb, false);
	psl_rings_init(mb);
	mb->hs_rounds++;

	m.w[0] = PSL_MSGID_HANDSHAKE;
	m.w[1] = RINGBUF_SIZE;
	m.w[2] = lower_32_bits(mb->ringbuf_dma);
	m.w[3] = upper_32_bits(mb->ringbuf_dma);
	m.w[4] = RING_N;
	m.w[5] = RING_ESZ;

	spin_lock_irqsave(&mb->hs_lock, flags);
	mb->hs = HS_SENDING;
	mb->hs_tx_done = false;
	spin_unlock_irqrestore(&mb->hs_lock, flags);

	dev_info(mb->dev, "handshake: ring info 0xc000@%pad n %u esz %u on (2,2)\n",
		 &mb->ringbuf_dma, RING_N, RING_ESZ);
	spin_lock_irqsave(&tx->lock, flags);
	tx->int_posted = false;
	tx->slot[SLOT_INTERNAL].msg = m;
	tx->slot[SLOT_INTERNAL].used = true;
	tx->slot[SLOT_INTERNAL].done = false;
	psl_tx_kick(tx);
	spin_unlock_irqrestore(&tx->lock, flags);

	wait_event_timeout(mb->hs_wq, READ_ONCE(mb->hs_tx_done) || READ_ONCE(mb->dead) ||
			   READ_ONCE(mb->hs) == HS_WAIT_RESP || READ_ONCE(mb->hs) == HS_RESP,
			   msecs_to_jiffies(TX_TIMEOUT_MS + 200));
	if (READ_ONCE(mb->dead)) {
		psl_tx_internal_cancel(tx);
		why = "removed";
		ret = -ENODEV;
		goto fail;
	}
	if (READ_ONCE(mb->hs) == HS_SENDING) {
		/* no tx-ack: finished with an error, or still waiting */
		if (!READ_ONCE(mb->hs_tx_done))
			psl_tx_internal_cancel(tx);
		ret = psl_hs_wait_posted(mb, &posted);
		if (ret) {
			why = ret == -EIO ? "ring info not sent" :
			      ret == -ETIMEDOUT ? "ring info never taken" : "removed";
			goto fail;
		}
	}
	wait_event_timeout(mb->hs_wq, READ_ONCE(mb->hs) == HS_RESP || READ_ONCE(mb->dead),
			   msecs_to_jiffies(HS_RESP_TIMEOUT_MS));
	if (READ_ONCE(mb->hs) != HS_RESP) {
		why = READ_ONCE(mb->dead) ? "removed" : "no response in 10 s";
		ret = -ETIMEDOUT;
		goto fail;
	}
	psl_hs_complete(mb);
	return;
fail:
	spin_lock_irqsave(&mb->hs_lock, flags);
	if (mb->hs == HS_RESP && !READ_ONCE(mb->dead)) {
		/* the response arrived while we were giving up: use it */
		spin_unlock_irqrestore(&mb->hs_lock, flags);
		psl_hs_complete(mb);
		return;
	}
	mb->hs = HS_FAILED;
	mb->hs_ri_pending = posted;
	spin_unlock_irqrestore(&mb->hs_lock, flags);
	wake_up_all(&mb->mem_wq);
	dev_err(mb->dev, "handshake failed: %s (%d); register mode stays\n", why, ret);
}

/* ------------------------------------------------------- mailbox ops */

static int psl_send_data(struct mbox_chan *chan, void *data)
{
	struct psl_mchan *mc = chan->con_priv;
	const struct psl_ipc_msg *m = data;
	struct psl_tx_slot *s = &mc->slot[SLOT_CLIENT];
	unsigned long flags;

	if (mc->dom->info->rx)
		return -EINVAL;				/* domain 4 is receive only */
	spin_lock_irqsave(&mc->lock, flags);
	if (mc->active == SLOT_CLIENT) {
		/* the core gave up on the previous one (tx_tout): forget it */
		mc->active = -1;
		mc->state = TX_IDLE;
	}
	s->done = false;
	if (!m || m->n < 1 || m->n > PSL_IPC_WORDS) {
		s->used = false;
		if (!mc->dom->info->poll) {
			s->done = true;
			s->result = -EINVAL;
			irq_work_queue(&mc->mb->done_work);
		}
	} else {
		s->msg = *m;
		s->used = true;
		psl_tx_kick(mc);
	}
	spin_unlock_irqrestore(&mc->lock, flags);
	return 0;
}

static bool psl_last_tx_done(struct mbox_chan *chan)
{
	struct psl_mchan *mc = chan->con_priv;
	unsigned long flags;
	bool done = false;
	u32 send;

	spin_lock_irqsave(&mc->lock, flags);
	if (mc->active != SLOT_CLIENT) {
		done = !mc->slot[SLOT_CLIENT].used;
	} else if (mc->state == TX_WAIT_POLL) {
		send = readl(mc->regs + MBX_SEND);
		if (PCI_POSSIBLE_ERROR(send)) {
			psl_link_lost(mc->mb);
		} else if (send != SEND_POSTED) {
			psl_tx_finish(mc, 0);
			done = true;
		}
	}
	spin_unlock_irqrestore(&mc->lock, flags);
	return done;
}

static int psl_startup(struct mbox_chan *chan)
{
	struct psl_mchan *mc = chan->con_priv;
	unsigned long flags;

	if (mc->dom->info->rx) {
		mutex_lock(&mc->rx_lock);
		while (mc->early_n) {
			struct psl_ipc_msg m = mc->early[mc->early_head];

			mc->early_head = (mc->early_head + 1) % EARLY_MAX;
			mc->early_n--;
			mbox_chan_received_data(chan, &m);
		}
		mc->rx_active = true;
		psl_rx_drain(mc, false);	/* anything posted before the client bound */
		mutex_unlock(&mc->rx_lock);
		return 0;
	}
	spin_lock_irqsave(&mc->lock, flags);
	mc->bound = true;
	if (mc->active == SLOT_CLIENT) {
		mc->active = -1;
		mc->state = TX_IDLE;
	}
	mc->slot[SLOT_CLIENT].used = false;
	mc->slot[SLOT_CLIENT].done = false;
	spin_unlock_irqrestore(&mc->lock, flags);
	return 0;
}

static void psl_shutdown(struct mbox_chan *chan)
{
	struct psl_mchan *mc = chan->con_priv;
	unsigned long flags;

	if (mc->dom->info->rx) {
		mutex_lock(&mc->rx_lock);
		mc->rx_active = false;
		mutex_unlock(&mc->rx_lock);
		return;
	}
	spin_lock_irqsave(&mc->lock, flags);
	mc->bound = false;
	if (mc->active == SLOT_CLIENT) {
		mc->active = -1;
		mc->state = TX_IDLE;
	}
	mc->slot[SLOT_CLIENT].used = false;
	mc->slot[SLOT_CLIENT].done = false;
	psl_tx_kick(mc);
	spin_unlock_irqrestore(&mc->lock, flags);
	/* no mbox_chan_txdone() for this client after we return */
	irq_work_sync(&mc->mb->done_work);
}

static const struct mbox_chan_ops psl_mbox_ops = {
	.send_data = psl_send_data,
	.startup = psl_startup,
	.shutdown = psl_shutdown,
};

static const struct mbox_chan_ops psl_mbox_poll_ops = {
	.send_data = psl_send_data,
	.startup = psl_startup,
	.shutdown = psl_shutdown,
	.last_tx_done = psl_last_tx_done,
};

/* ---------------------------------------------------------- client API */

struct mbox_chan *psl_vivian_mbox_chan(struct auxiliary_device *adev,
				       unsigned int domain, unsigned int chan)
{
	struct psl_vivian_mbox *mb = psl_vivian_get_mbox(adev);

	if (IS_ERR(mb))
		return ERR_CAST(mb);
	if (domain == 0 || domain >= PSL_IPC_NR_DOMS ||
	    chan >= psl_dom_info[domain].nchan)
		return ERR_PTR(-EINVAL);
	if (!mb->dom[domain].registered)
		return ERR_PTR(-ENODEV);
	return &mb->dom[domain].chans[chan];
}
EXPORT_SYMBOL_GPL(psl_vivian_mbox_chan);

bool psl_vivian_mbox_mem_ready(struct auxiliary_device *adev)
{
	/* send path of a consumer that linked to the mbox in its probe */
	struct psl_vivian_mbox *mb = psl_vivian_peek_provider(&adev->dev,
							      PSL_VIVIAN_PROV_MBOX);

	if (IS_ERR(mb))
		return false;
	return READ_ONCE(mb->mem_ready);
}
EXPORT_SYMBOL_GPL(psl_vivian_mbox_mem_ready);

int psl_vivian_mbox_wait_mem_ready(struct auxiliary_device *adev,
				   unsigned long timeout)
{
	struct psl_vivian_mbox *mb = psl_vivian_peek_provider(&adev->dev,
							      PSL_VIVIAN_PROV_MBOX);
	long ret;

	if (IS_ERR(mb))
		return PTR_ERR(mb);
	ret = wait_event_interruptible_timeout(mb->mem_wq,
					       READ_ONCE(mb->mem_ready) ||
					       READ_ONCE(mb->hs) == HS_FAILED ||
					       READ_ONCE(mb->dead),
					       timeout);
	if (ret < 0)
		return ret;
	if (READ_ONCE(mb->mem_ready))
		return 0;
	if (READ_ONCE(mb->dead))
		return -ENODEV;
	if (READ_ONCE(mb->hs) == HS_FAILED)
		return -EIO;
	return -ETIMEDOUT;
}
EXPORT_SYMBOL_GPL(psl_vivian_mbox_wait_mem_ready);

/* ------------------------------------------------------------ debugfs */

static const char * const psl_tx_state_names[] = {
	"idle", "wait-free", "wait-ack", "wait-poll", "stuck",
};

static int psl_mbox_state_show(struct seq_file *s, void *unused)
{
	struct psl_vivian_mbox *mb = s->private;
	unsigned int d, c;

	seq_printf(s, "handshake %s rounds %u dup %u late %u ri_waits %u ri_pending %d mem_ready %d ringbuf %pad dead %d\n",
		   psl_hs_names[READ_ONCE(mb->hs)], mb->hs_rounds, mb->hs_dup,
		   mb->hs_late, mb->hs_ri_waits, READ_ONCE(mb->hs_ri_pending),
		   READ_ONCE(mb->mem_ready), &mb->ringbuf_dma, READ_ONCE(mb->dead));
	for (d = 1; d < PSL_IPC_NR_DOMS; d++) {
		struct psl_mdom *dom = &mb->dom[d];

		for (c = 0; c < dom->info->nchan; c++) {
			struct psl_mchan *mc = &dom->mc[c];

			seq_printf(s, "(%u,%u) irq %d %s%s client %d state %s tx %u err %u rx %u spurious %u early %u/%u drop %u rekick %u\n",
				   d, c, mc->irq, mc->mem ? "mem" : "reg",
				   mc->broken ? " broken" : "",
				   dom->info->rx ? mc->rx_active : mc->bound,
				   psl_tx_state_names[mc->state], mc->n_tx, mc->n_tx_err,
				   mc->n_rx, mc->n_spurious, mc->early_n, mc->n_early,
				   mc->n_early_drop, mc->n_rekick);
		}
	}
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_mbox_state);

/* ------------------------------------------------------- probe/remove */

static int psl_mbox_event(struct notifier_block *nb, unsigned long ev, void *data)
{
	struct psl_vivian_mbox *mb = container_of(nb, struct psl_vivian_mbox, nb);

	if (ev == PSL_VIVIAN_EVT_LINK_DOWN) {
		WRITE_ONCE(mb->dead, true);
		wake_up_all(&mb->mem_wq);
		wake_up_all(&mb->hs_wq);
	}
	return NOTIFY_DONE;
}

static int psl_mbox_init_dom(struct psl_vivian_mbox *mb, unsigned int d)
{
	struct psl_mdom *dom = &mb->dom[d];
	struct psl_vivian_region rg;
	unsigned int c;
	int ret;

	dom->d = d;
	dom->info = &psl_dom_info[d];
	ret = psl_vivian_region(mb->v, dom->info->rgn, &rg);
	if (ret)
		return ret;
	for (c = 0; c < dom->info->nchan; c++) {
		struct psl_mchan *mc = &dom->mc[c];

		mc->mb = mb;
		mc->dom = dom;
		mc->chan = &dom->chans[c];
		mc->d = d;
		mc->c = c;
		mc->regs = rg.virt + c * MBX_CHAN_STRIDE;
		mc->active = -1;
		mc->state = TX_IDLE;
		spin_lock_init(&mc->lock);
		mutex_init(&mc->rx_lock);
		dom->chans[c].con_priv = mc;
	}
	dom->ctrl.dev = mb->dev;
	dom->ctrl.chans = dom->chans;
	dom->ctrl.num_chans = dom->info->nchan;
	if (dom->info->poll) {
		dom->ctrl.ops = &psl_mbox_poll_ops;
		dom->ctrl.txdone_poll = true;
		dom->ctrl.txpoll_period = 1;
	} else {
		dom->ctrl.ops = &psl_mbox_ops;
		dom->ctrl.txdone_irq = true;
	}
	ret = mbox_controller_register(&dom->ctrl);
	if (ret)
		return ret;
	dom->registered = true;
	return 0;
}

static int psl_mbox_request_irq(struct psl_vivian_mbox *mb, struct psl_mchan *mc,
				unsigned int vec, bool rx)
{
	int irq, ret;

	irq = psl_vivian_irq_claim(mb->v, vec, PSL_MBOX_OWNER);
	if (irq < 0)
		return irq;
	if (rx) {
		snprintf(mc->irq_name, sizeof(mc->irq_name), "psl-ipc-rx4.%u", mc->c);
		ret = request_threaded_irq(irq, psl_rx_hardirq, psl_rx_thread, 0,
					   mc->irq_name, mc);
	} else {
		snprintf(mc->irq_name, sizeof(mc->irq_name), "psl-ipc-ack%u.%u",
			 mc->d, mc->c);
		ret = request_irq(irq, psl_txack_irq, 0, mc->irq_name, mc);
	}
	if (ret) {
		psl_vivian_irq_release(mb->v, vec);
		return ret;
	}
	mc->irq = irq;
	return 0;
}

static unsigned int psl_mc_vector(struct psl_mchan *mc)
{
	if (mc->dom->info->rx)
		return PSL_VIVIAN_VEC_RX(mc->c);
	return mc->dom->info->txack + mc->c;
}

static void psl_mbox_free_irqs(struct psl_vivian_mbox *mb)
{
	unsigned int d, c;

	for (d = 1; d < PSL_IPC_NR_DOMS; d++) {
		struct psl_mdom *dom = &mb->dom[d];

		if (!dom->info)
			continue;
		for (c = 0; c < dom->info->nchan; c++) {
			struct psl_mchan *mc = &dom->mc[c];

			if (!mc->irq)
				continue;
			free_irq(mc->irq, mc);
			psl_vivian_irq_release(mb->v, psl_mc_vector(mc));
			mc->irq = 0;
		}
	}
}

static void psl_mbox_teardown(struct psl_vivian_mbox *mb)
{
	unsigned int d;
	unsigned long flags;

	/* dead is checked under timer_lock by psl_timer_arm: no re-arm after this */
	spin_lock_irqsave(&mb->timer_lock, flags);
	WRITE_ONCE(mb->dead, true);
	spin_unlock_irqrestore(&mb->timer_lock, flags);
	wake_up_all(&mb->mem_wq);
	wake_up_all(&mb->hs_wq);
	psl_mbox_free_irqs(mb);
	cancel_work_sync(&mb->hs_work);
	hrtimer_cancel(&mb->timer);
	irq_work_sync(&mb->done_work);
	for (d = PSL_IPC_NR_DOMS - 1; d >= 1; d--) {
		if (mb->dom[d].registered) {
			mbox_controller_unregister(&mb->dom[d].ctrl);
			mb->dom[d].registered = false;
		}
	}
	psl_vivian_unregister_notifier(mb->v, &mb->nb);
	if (mb->ringbuf) {
		/*
		 * Vivian may still hold the ring address (memory mode, or ring
		 * info sent). PCI remove: psl_vivian_pci frees the buffer after it
		 * switched MSI and bus mastering off (psl_vivian_dma_free queues
		 * it). This driver alone going away: stop the DMA here; the next
		 * probe switches bus mastering on again (new link cycle).
		 */
		if (!psl_vivian_removing(mb->v))
			psl_vivian_dma_quiesce(mb->v);
		psl_vivian_dma_free(mb->v, RINGBUF_SIZE, mb->ringbuf, mb->ringbuf_dma);
	}
	mb->ringbuf = NULL;
}

static int psl_vivian_mbox_probe(struct auxiliary_device *adev,
				 const struct auxiliary_device_id *id)
{
	struct psl_vivian *v = psl_vivian_from_adev(adev);
	struct psl_vivian_mbox *mb;
	struct dentry *root;
	unsigned int d, c;
	int ret;

	if (!v)
		return -ENODEV;
	mb = kzalloc(sizeof(*mb), GFP_KERNEL);
	if (!mb)
		return -ENOMEM;
	mb->adev = adev;
	mb->v = v;
	mb->dev = &adev->dev;
	spin_lock_init(&mb->hs_lock);
	spin_lock_init(&mb->timer_lock);
	init_waitqueue_head(&mb->hs_wq);
	init_waitqueue_head(&mb->mem_wq);
	INIT_WORK(&mb->hs_work, psl_hs_work);
	init_irq_work(&mb->done_work, psl_done_work);
	hrtimer_init(&mb->timer, CLOCK_MONOTONIC, HRTIMER_MODE_REL);
	mb->timer.function = psl_timer_fn;
	mb->nb.notifier_call = psl_mbox_event;
	auxiliary_set_drvdata(adev, mb);
	/* after an earlier unbind of this driver: bus mastering back on */
	psl_vivian_dma_resume(v);

	ret = psl_vivian_register_notifier(v, &mb->nb);
	if (ret)
		goto err_free;
	for (d = 1; d < PSL_IPC_NR_DOMS; d++) {
		ret = psl_mbox_init_dom(mb, d);
		if (ret) {
			dev_err(mb->dev, "domain %u controller: %d\n", d, ret);
			goto err_teardown;
		}
	}
	/* tx-ack vectors first, then rx 11..19 (13 = handshake trigger) */
	for (d = 1; d < PSL_IPC_NR_DOMS; d++) {
		struct psl_mdom *dom = &mb->dom[d];

		if (dom->info->rx || dom->info->poll)
			continue;
		for (c = 0; c < dom->info->nchan; c++) {
			ret = psl_mbox_request_irq(mb, &dom->mc[c],
						   psl_mc_vector(&dom->mc[c]), false);
			if (ret)
				goto err_irq;
		}
	}
	for (c = 0; c < psl_dom_info[PSL_IPC_DOM_PCIE].nchan; c++) {
		struct psl_mchan *mc = &mb->dom[PSL_IPC_DOM_PCIE].mc[c];

		ret = psl_mbox_request_irq(mb, mc, psl_mc_vector(mc), true);
		if (ret)
			goto err_irq;
	}

	root = psl_vivian_debugfs(v);
	if (root)
		mb->dbg = debugfs_create_file("mbox", 0444, root, mb, &psl_mbox_state_fops);

	ret = psl_vivian_register_provider(v, PSL_VIVIAN_PROV_MBOX, &adev->dev, mb);
	if (ret)
		goto err_dbg;
	mb->aux_liteipc = psl_vivian_aux_create(&adev->dev, PSL_VIVIAN_AUX_LITEIPC,
						adev->id);
	if (IS_ERR(mb->aux_liteipc)) {
		ret = PTR_ERR(mb->aux_liteipc);
		mb->aux_liteipc = NULL;
		goto err_prov;
	}
	dev_info(mb->dev, "psl_vivian_mbox bound: 5 controllers, 18 vectors (11..28)\n");
	return 0;

err_prov:
	psl_vivian_unregister_provider(v, PSL_VIVIAN_PROV_MBOX, mb);
err_dbg:
	debugfs_remove(mb->dbg);
err_irq:
	dev_err(mb->dev, "vector setup failed: %d\n", ret);
err_teardown:
	psl_mbox_teardown(mb);
	kfree(mb);
	return ret;
err_free:
	kfree(mb);
	return ret;
}

static void psl_vivian_mbox_remove(struct auxiliary_device *adev)
{
	struct psl_vivian_mbox *mb = auxiliary_get_drvdata(adev);

	psl_vivian_unregister_provider(mb->v, PSL_VIVIAN_PROV_MBOX, mb);
	psl_vivian_aux_destroy(mb->aux_liteipc);
	debugfs_remove(mb->dbg);
	psl_mbox_teardown(mb);
	dev_info(mb->dev, "psl_vivian_mbox unbound (handshake %s)\n",
		 psl_hs_names[mb->hs]);
	kfree(mb);
}

static const struct auxiliary_device_id psl_vivian_mbox_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_VIVIAN_AUX_IPC) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_vivian_mbox_ids);

static struct auxiliary_driver psl_vivian_mbox_driver = {
	.probe = psl_vivian_mbox_probe,
	.remove = psl_vivian_mbox_remove,
	.id_table = psl_vivian_mbox_ids,
};
module_auxiliary_driver(psl_vivian_mbox_driver);

MODULE_DESCRIPTION("Vivian IPC mailbox controllers (clean-room, stage B)");
MODULE_LICENSE("GPL");
