// SPDX-License-Identifier: GPL-2.0
/*
 * psl_liteipc - B2b: lite_ipc routing by msg_id on top of the Vivian
 * mailbox controllers.
 *
 * Specification (clean room): docs/driver-plan.md 4.2; docs/device-spec.md
 * 7 (msg_id layout and table); docs/p0-dep-copro_liteipc.md (C)4, (C)7.
 * Interface: include/psl_liteipc.h.
 *
 * Behaviour:
 *  - Binds psl_vivian.liteipc (created by psl_vivian_mbox); defers until
 *    the mbox provider slot is filled; registers PSL_VIVIAN_PROV_LITEIPC
 *    as the last probe step and unregisters it first in remove.
 *  - Mailbox client of tx (2,1) (2,2) and rx (4,1..8) from probe on, and of
 *    the tx channels of domains 1/3/5 when a context first needs one.
 *    (2,0)/(4,0) are the virtio transport's.
 *  - Routing: msg_id [31:28] send domain, [27:24] send channel, [23:20]
 *    receive channel in domain 4. A received message goes to every open
 *    context with the same receive channel and word 0 == msg_id (32-bit
 *    compare). Unmatched messages are kept (64, oldest dropped) and
 *    replayed to a context opened with PSL_LITEIPC_F_REPLAY.
 *  - Delivery runs on an ordered workqueue (the controller's callback only
 *    queues), so callbacks may sleep; this is looser than the stock driver
 *    (hard irq) and invisible to the device.
 *  - Domain-2 sends wait for the memory-mode handshake (until 120 s after
 *    probe or a handshake failure), then go out in whatever mode the
 *    controller is in. One transfer per channel at a time; the result
 *    comes from the mailbox tx_done callback.
 *  - 0x22131309 (Vivian asks to suspend): logged and passed to the
 *    psl_vivian chain (PSL_VIVIAN_EVT_SUSPEND_REQ); PM is out of P3 scope.
 */
#include <linux/auxiliary_bus.h>
#include <linux/debugfs.h>
#include <linux/jiffies.h>
#include <linux/kernel.h>
#include <linux/mailbox_client.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/wait.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"
#include "psl_liteipc.h"

#define LI_RXQ_MAX		256	/* callback -> work queue */
#define LI_EARLY_MAX		64	/* unmatched messages */
#define LI_CTXQ_MAX		64	/* per context without callback */
#define LI_HS_WAIT_S		120	/* domain-2 gating (driver-plan 4.2) */
#define LI_TX_TOUT_DEFAULT	1000
#define LI_TX_TOUT_MIN		1100	/* > the controller's 1 s limit */
#define LI_TX_CHANS		3	/* channels of domains 1/2/3/5 */
#define LI_TEST_REPLY_MS	1500

struct psl_liteipc;

struct psl_li_chan {
	struct psl_liteipc *li;
	struct mbox_client cl;
	struct mbox_chan *chan;
	unsigned int d, c;
	bool bound;
	struct mutex tx_lock;		/* one transfer in flight */
	int tx_result;
	u32 n_tx, n_tx_err;
};

struct psl_li_rx {
	struct psl_ipc_msg msg;
	u8 chan;			/* receive channel in domain 4 */
};

struct psl_liteipc_ctx {
	struct list_head node;
	struct psl_liteipc *li;
	u32 msg_id;
	unsigned int rx_chan;
	struct psl_li_chan *tx;
	psl_liteipc_rx_fn cb;
	void *priv;
	spinlock_t qlock;
	wait_queue_head_t wq;
	struct psl_ipc_msg q[LI_CTXQ_MAX];
	unsigned int qhead, qn;
	u32 qdrop;
	bool abort;			/* psl_liteipc_abort(): sends end with -ECANCELED */
};

struct psl_liteipc {
	struct auxiliary_device *adev;
	struct device *dev;
	struct psl_vivian *v;
	struct psl_vivian_mbox *mb;
	struct mutex lock;		/* ctxs, tx binding, early buffer, delivery */
	struct list_head ctxs;
	struct psl_li_chan tx[PSL_IPC_NR_DOMS][LI_TX_CHANS];
	struct psl_li_chan rx[PSL_IPC_MAX_CHANS];
	spinlock_t rxq_lock;
	struct psl_li_rx rxq[LI_RXQ_MAX];
	unsigned int rxq_head, rxq_n;
	u32 rxq_drop;
	struct workqueue_struct *wq;
	struct work_struct rx_work;
	struct psl_li_rx early[LI_EARLY_MAX];
	unsigned int early_head, early_n;
	u32 early_drop, n_rx, n_suspend, n_regmode;
	unsigned long hs_deadline;
	bool dead;
	struct dentry *dbg_state, *dbg_send;
	struct mutex test_lock;
	char test_result[192];
};

/* --------------------------------------------------------- msg_id rules */

static int psl_li_check_id(u32 id, unsigned int *td, unsigned int *tc,
			   unsigned int *rc)
{
	unsigned int d = PSL_MSGID_TX_DOM(id), c = PSL_MSGID_TX_CHAN(id);
	unsigned int r = PSL_MSGID_RX_CHAN(id);

	if (d != PSL_IPC_DOM_SCP && d != PSL_IPC_DOM_A55 &&
	    d != PSL_IPC_DOM_SH0 && d != PSL_IPC_DOM_SH1)
		return -EINVAL;
	if (c >= LI_TX_CHANS || (d == PSL_IPC_DOM_A55 && c == 0))
		return -EINVAL;			/* (2,0) is the virtio kick channel */
	if (r == 0 || r >= PSL_IPC_MAX_CHANS)
		return -EINVAL;			/* (4,0) is the virtio channel */
	*td = d;
	*tc = c;
	*rc = r;
	return 0;
}

/* -------------------------------------------------------------- receive */

static void psl_li_rx_cb(struct mbox_client *cl, void *data)
{
	struct psl_li_chan *ch = container_of(cl, struct psl_li_chan, cl);
	const struct psl_ipc_msg *m = data;
	struct psl_liteipc *li = ch->li;
	unsigned long flags;

	spin_lock_irqsave(&li->rxq_lock, flags);
	if (li->rxq_n == LI_RXQ_MAX) {
		li->rxq_head = (li->rxq_head + 1) % LI_RXQ_MAX;
		li->rxq_n--;
		li->rxq_drop++;
	}
	li->rxq[(li->rxq_head + li->rxq_n) % LI_RXQ_MAX] =
		(struct psl_li_rx){ .msg = *m, .chan = ch->c };
	li->rxq_n++;
	spin_unlock_irqrestore(&li->rxq_lock, flags);
	queue_work(li->wq, &li->rx_work);
}

static bool psl_li_ctx_pop(struct psl_liteipc_ctx *ctx, struct psl_ipc_msg *m)
{
	unsigned long flags;
	bool ok = false;

	spin_lock_irqsave(&ctx->qlock, flags);
	if (ctx->qn) {
		*m = ctx->q[ctx->qhead];
		ctx->qhead = (ctx->qhead + 1) % LI_CTXQ_MAX;
		ctx->qn--;
		ok = true;
	}
	spin_unlock_irqrestore(&ctx->qlock, flags);
	return ok;
}

static bool psl_li_ctx_nonempty(struct psl_liteipc_ctx *ctx)
{
	return READ_ONCE(ctx->qn) != 0;
}

/* li->lock held */
static void psl_li_ctx_deliver(struct psl_liteipc_ctx *ctx,
			       const struct psl_ipc_msg *m)
{
	unsigned long flags;

	if (ctx->cb) {
		ctx->cb(ctx->priv, m);
		return;
	}
	spin_lock_irqsave(&ctx->qlock, flags);
	if (ctx->qn == LI_CTXQ_MAX) {
		ctx->qhead = (ctx->qhead + 1) % LI_CTXQ_MAX;
		ctx->qn--;
		ctx->qdrop++;
	}
	ctx->q[(ctx->qhead + ctx->qn) % LI_CTXQ_MAX] = *m;
	ctx->qn++;
	spin_unlock_irqrestore(&ctx->qlock, flags);
	wake_up(&ctx->wq);
}

static void psl_li_dispatch(struct psl_liteipc *li, const struct psl_li_rx *e)
{
	struct psl_liteipc_ctx *ctx;
	bool matched = false;

	if (e->msg.w[0] == PSL_MSGID_SUSPEND) {
		li->n_suspend++;
		dev_info(li->dev, "Vivian requests suspend (0x%08x on (4,%u)); runtime PM not implemented\n",
			 e->msg.w[0], e->chan);
		psl_vivian_notify(li->v, PSL_VIVIAN_EVT_SUSPEND_REQ);
	}
	mutex_lock(&li->lock);
	li->n_rx++;
	list_for_each_entry(ctx, &li->ctxs, node) {
		if (ctx->rx_chan != e->chan || ctx->msg_id != e->msg.w[0])
			continue;
		matched = true;
		psl_li_ctx_deliver(ctx, &e->msg);
	}
	if (!matched) {
		if (li->early_n == LI_EARLY_MAX) {
			li->early_head = (li->early_head + 1) % LI_EARLY_MAX;
			li->early_n--;
			li->early_drop++;
		}
		li->early[(li->early_head + li->early_n) % LI_EARLY_MAX] = *e;
		li->early_n++;
		dev_dbg(li->dev, "unmatched 0x%08x on (4,%u) kept (%u)\n",
			e->msg.w[0], e->chan, li->early_n);
	}
	mutex_unlock(&li->lock);
}

static void psl_li_rx_work(struct work_struct *work)
{
	struct psl_liteipc *li = container_of(work, struct psl_liteipc, rx_work);
	struct psl_li_rx e;
	unsigned long flags;

	for (;;) {
		spin_lock_irqsave(&li->rxq_lock, flags);
		if (!li->rxq_n) {
			spin_unlock_irqrestore(&li->rxq_lock, flags);
			return;
		}
		e = li->rxq[li->rxq_head];
		li->rxq_head = (li->rxq_head + 1) % LI_RXQ_MAX;
		li->rxq_n--;
		spin_unlock_irqrestore(&li->rxq_lock, flags);
		psl_li_dispatch(li, &e);
	}
}

/* ------------------------------------------------------------- channels */

static void psl_li_tx_done(struct mbox_client *cl, void *mssg, int r)
{
	struct psl_li_chan *ch = container_of(cl, struct psl_li_chan, cl);

	WRITE_ONCE(ch->tx_result, r);
}

/* li->lock held (or probe) */
static int psl_li_bind(struct psl_liteipc *li, struct psl_li_chan *ch,
		       unsigned int d, unsigned int c, bool rx)
{
	struct mbox_chan *chan;
	int ret;

	if (ch->bound)
		return 0;
	ch->li = li;
	ch->d = d;
	ch->c = c;
	memset(&ch->cl, 0, sizeof(ch->cl));
	ch->cl.dev = li->dev;
	ch->cl.tx_block = true;
	ch->cl.tx_tout = LI_TX_TOUT_MIN;
	if (rx)
		ch->cl.rx_callback = psl_li_rx_cb;
	else
		ch->cl.tx_done = psl_li_tx_done;
	chan = psl_vivian_mbox_chan(li->adev, d, c);
	if (IS_ERR(chan))
		return PTR_ERR(chan);
	ret = mbox_bind_client(chan, &ch->cl);
	if (ret) {
		dev_err(li->dev, "cannot bind (%u,%u): %d\n", d, c, ret);
		return ret;
	}
	ch->chan = chan;
	ch->bound = true;
	return 0;
}

static void psl_li_unbind(struct psl_li_chan *ch)
{
	if (!ch->bound)
		return;
	mbox_free_channel(ch->chan);
	ch->bound = false;
	ch->chan = NULL;
}

static void psl_li_unbind_all(struct psl_liteipc *li)
{
	unsigned int d, c;

	for (c = 0; c < PSL_IPC_MAX_CHANS; c++)
		psl_li_unbind(&li->rx[c]);
	for (d = 0; d < PSL_IPC_NR_DOMS; d++)
		for (c = 0; c < LI_TX_CHANS; c++)
			psl_li_unbind(&li->tx[d][c]);
}

/* ------------------------------------------------------------------ API */

struct psl_liteipc_ctx *psl_liteipc_open(struct psl_liteipc *li, u32 msg_id,
					 psl_liteipc_rx_fn cb, void *priv,
					 unsigned int flags)
{
	struct psl_liteipc_ctx *ctx;
	unsigned int td, tc, rc, i, n, kept;
	int ret;

	if (IS_ERR_OR_NULL(li))
		return ERR_PTR(-ENODEV);
	ret = psl_li_check_id(msg_id, &td, &tc, &rc);
	if (ret)
		return ERR_PTR(ret);
	ctx = kzalloc(sizeof(*ctx), GFP_KERNEL);
	if (!ctx)
		return ERR_PTR(-ENOMEM);
	ctx->li = li;
	ctx->msg_id = msg_id;
	ctx->rx_chan = rc;
	ctx->cb = cb;
	ctx->priv = priv;
	spin_lock_init(&ctx->qlock);
	init_waitqueue_head(&ctx->wq);

	mutex_lock(&li->lock);
	if (li->dead) {
		ret = -ENODEV;
		goto err;
	}
	ret = psl_li_bind(li, &li->tx[td][tc], td, tc, false);
	if (ret)
		goto err;
	ctx->tx = &li->tx[td][tc];
	list_add_tail(&ctx->node, &li->ctxs);
	if (flags & PSL_LITEIPC_F_REPLAY) {
		n = li->early_n;
		for (i = 0, kept = 0; i < n; i++) {
			struct psl_li_rx e = li->early[(li->early_head + i) % LI_EARLY_MAX];

			if (e.chan == rc && e.msg.w[0] == msg_id)
				psl_li_ctx_deliver(ctx, &e.msg);
			else
				li->early[(li->early_head + kept++) % LI_EARLY_MAX] = e;
		}
		li->early_n = kept;
	}
	mutex_unlock(&li->lock);
	return ctx;
err:
	mutex_unlock(&li->lock);
	kfree(ctx);
	return ERR_PTR(ret);
}
EXPORT_SYMBOL_GPL(psl_liteipc_open);

void psl_liteipc_close(struct psl_liteipc_ctx *ctx)
{
	struct psl_liteipc *li;

	if (IS_ERR_OR_NULL(ctx))
		return;
	li = ctx->li;
	mutex_lock(&li->lock);
	list_del(&ctx->node);
	mutex_unlock(&li->lock);
	kfree(ctx);
}
EXPORT_SYMBOL_GPL(psl_liteipc_close);

bool psl_liteipc_tx_ready(struct psl_liteipc_ctx *ctx)
{
	struct psl_liteipc *li;

	if (IS_ERR_OR_NULL(ctx))
		return false;
	li = ctx->li;
	if (ctx->tx->d != PSL_IPC_DOM_A55)
		return true;
	return psl_vivian_mbox_mem_ready(li->adev) ||
	       (long)(li->hs_deadline - jiffies) <= 0;
}
EXPORT_SYMBOL_GPL(psl_liteipc_tx_ready);

void psl_liteipc_abort(struct psl_liteipc_ctx *ctx)
{
	if (!IS_ERR_OR_NULL(ctx))
		WRITE_ONCE(ctx->abort, true);
}
EXPORT_SYMBOL_GPL(psl_liteipc_abort);

int psl_liteipc_send(struct psl_liteipc_ctx *ctx, const u32 *words,
		     unsigned int n, unsigned int timeout_ms)
{
	struct psl_ipc_msg m = { .n = n };
	struct psl_liteipc *li;
	struct psl_li_chan *ch;
	long left;
	int ret;

	if (IS_ERR_OR_NULL(ctx) || !words || n < 1 || n > PSL_IPC_WORDS ||
	    words[0] != ctx->msg_id)
		return -EINVAL;
	li = ctx->li;
	ch = ctx->tx;
	if (READ_ONCE(ctx->abort))
		return -ECANCELED;
	if (READ_ONCE(li->dead) || psl_vivian_link_down(li->v))
		return -ENODEV;
	if (psl_vivian_stalled(li->v))
		return -EBUSY;
	if (ch->d == PSL_IPC_DOM_A55 && !psl_vivian_mbox_mem_ready(li->adev)) {
		left = (long)(li->hs_deadline - jiffies);
		if (left > 0) {
			/* in 100 ms slices so that removal of psl_liteipc is not held up */
			do {
				ret = psl_vivian_mbox_wait_mem_ready(li->adev,
								     min_t(long, left, HZ / 10));
				left = (long)(li->hs_deadline - jiffies);
			} while (ret == -ETIMEDOUT && left > 0 && !READ_ONCE(li->dead) &&
				 !READ_ONCE(ctx->abort));
			if (READ_ONCE(li->dead))
				return -ENODEV;
			if (READ_ONCE(ctx->abort))
				return -ECANCELED;
			if (ret == -ERESTARTSYS || ret == -ENODEV)
				return ret;
			if (ret) {
				li->n_regmode++;
				dev_info_ratelimited(li->dev,
						     "domain-2 send 0x%08x in register mode (handshake: %d)\n",
						     words[0], ret);
			}
		} else {
			li->n_regmode++;
		}
	}
	memcpy(m.w, words, n * sizeof(u32));

	mutex_lock(&ch->tx_lock);
	ch->cl.tx_tout = max_t(unsigned int, timeout_ms ? timeout_ms : LI_TX_TOUT_DEFAULT,
			       LI_TX_TOUT_MIN);
	WRITE_ONCE(ch->tx_result, -EINPROGRESS);
	ret = mbox_send_message(ch->chan, &m);
	if (ret >= 0)
		ret = READ_ONCE(ch->tx_result);
	if (ret)
		ch->n_tx_err++;
	else
		ch->n_tx++;
	mutex_unlock(&ch->tx_lock);

	switch (ret) {
	case 0:
		return 0;
	case -ETIME:
	case -ETIMEDOUT:
		return -ETIMEDOUT;
	case -ENOBUFS:
		return -EBUSY;
	case -EINVAL:
	case -EIO:
		return ret;
	default:
		return -EIO;
	}
}
EXPORT_SYMBOL_GPL(psl_liteipc_send);

int psl_liteipc_recv(struct psl_liteipc_ctx *ctx, struct psl_ipc_msg *msg,
		     unsigned long timeout)
{
	struct psl_liteipc *li;
	long ret;

	if (IS_ERR_OR_NULL(ctx) || !msg || ctx->cb)
		return -EINVAL;
	li = ctx->li;
	if (!timeout)
		return psl_li_ctx_pop(ctx, msg) ? 0 : -EAGAIN;
	ret = wait_event_interruptible_timeout(ctx->wq,
					       psl_li_ctx_nonempty(ctx) ||
					       READ_ONCE(li->dead), timeout);
	if (ret < 0)
		return ret;
	if (psl_li_ctx_pop(ctx, msg))
		return 0;
	return READ_ONCE(li->dead) ? -ENODEV : -ETIMEDOUT;
}
EXPORT_SYMBOL_GPL(psl_liteipc_recv);

/* -------------------------------------------------------------- debugfs */

static int psl_li_state_show(struct seq_file *s, void *unused)
{
	struct psl_liteipc *li = s->private;
	struct psl_liteipc_ctx *ctx;
	long left = (long)(li->hs_deadline - jiffies);
	unsigned int d, c;

	mutex_lock(&li->lock);
	seq_printf(s, "rx %u unmatched %u/%u dropped %u rxq_drop %u suspend_req %u regmode_sends %u hs_gate_left_ms %ld\n",
		   li->n_rx, li->early_n, LI_EARLY_MAX, li->early_drop, li->rxq_drop,
		   li->n_suspend, li->n_regmode, left > 0 ? (long)jiffies_to_msecs(left) : 0);
	for (d = 0; d < PSL_IPC_NR_DOMS; d++)
		for (c = 0; c < LI_TX_CHANS; c++)
			if (li->tx[d][c].bound)
				seq_printf(s, "tx (%u,%u) sent %u errors %u\n", d, c,
					   li->tx[d][c].n_tx, li->tx[d][c].n_tx_err);
	for (c = 0; c < PSL_IPC_MAX_CHANS; c++)
		if (li->rx[c].bound)
			seq_printf(s, "rx (4,%u) bound\n", c);
	list_for_each_entry(ctx, &li->ctxs, node)
		seq_printf(s, "ctx 0x%08x tx (%u,%u) rx (4,%u) %s queued %u dropped %u\n",
			   ctx->msg_id, ctx->tx->d, ctx->tx->c, ctx->rx_chan,
			   ctx->cb ? "callback" : "queue", ctx->qn, ctx->qdrop);
	for (c = 0; c < li->early_n; c++) {
		const struct psl_li_rx *e = &li->early[(li->early_head + c) % LI_EARLY_MAX];

		seq_printf(s, "unmatched %u (4,%u) w=[0x%x,0x%x,0x%x]\n", c, e->chan,
			   e->msg.w[0], e->msg.w[1], e->msg.w[2]);
	}
	mutex_unlock(&li->lock);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_li_state);

static ssize_t psl_li_send_write(struct file *f, const char __user *ubuf,
				 size_t len, loff_t *ppos)
{
	struct psl_liteipc *li = f->private_data;
	char buf[128], *p = buf, *tok;
	u32 w[PSL_IPC_WORDS];
	struct psl_ipc_msg reply;
	struct psl_liteipc_ctx *ctx;
	unsigned int n = 0, wait_ms = 0;
	int ret, rr = -ENODATA;
	size_t o;

	if (len == 0 || len >= sizeof(buf))
		return -EINVAL;
	if (copy_from_user(buf, ubuf, len))
		return -EFAULT;
	buf[len] = 0;
	if (!strncmp(buf, "burst ", 6)) {
		/* "burst <count> <msg_id> [w1]": count sends, no reply wait */
		unsigned int cnt, i, okn = 0;
		int first = 0;

		n = sscanf(buf + 6, "%u %x %x", &cnt, &w[0], &w[1]);
		if (n < 2 || !cnt || cnt > 1000)
			return -EINVAL;
		n--;
		mutex_lock(&li->test_lock);
		ctx = psl_liteipc_open(li, w[0], NULL, NULL, 0);
		if (IS_ERR(ctx)) {
			ret = PTR_ERR(ctx);
			snprintf(li->test_result, sizeof(li->test_result),
				 "burst 0x%08x open %d\n", w[0], ret);
			goto out;
		}
		for (i = 0; i < cnt; i++) {
			ret = psl_liteipc_send(ctx, w, n, LI_TX_TOUT_DEFAULT);
			if (ret) {
				first = ret;
				break;
			}
			okn++;
		}
		psl_liteipc_close(ctx);
		snprintf(li->test_result, sizeof(li->test_result),
			 "burst 0x%08x sent %u of %u first_error %d\n", w[0], okn, cnt, first);
		dev_info(li->dev, "test: %s", li->test_result);
		goto out;
	}
	if (!strncmp(buf, "wait ", 5)) {
		/* "wait <msg_id> <ms>": context with PSL_LITEIPC_F_REPLAY, receive only */
		if (sscanf(buf + 5, "%x %u", &w[0], &wait_ms) != 2 || !wait_ms)
			return -EINVAL;
		mutex_lock(&li->test_lock);
		ctx = psl_liteipc_open(li, w[0], NULL, NULL, PSL_LITEIPC_F_REPLAY);
		if (IS_ERR(ctx)) {
			ret = PTR_ERR(ctx);
			snprintf(li->test_result, sizeof(li->test_result),
				 "wait 0x%08x open %d\n", w[0], ret);
			goto out;
		}
		rr = psl_liteipc_recv(ctx, &reply, msecs_to_jiffies(wait_ms));
		psl_liteipc_close(ctx);
		o = scnprintf(li->test_result, sizeof(li->test_result),
			      "wait 0x%08x reply %d", w[0], rr);
		goto fmt;
	}
	while ((tok = strsep(&p, " \t\n")) != NULL) {
		if (!*tok)
			continue;
		if (n == PSL_IPC_WORDS || kstrtou32(tok, 16, &w[n]))
			return -EINVAL;
		n++;
	}
	if (!n)
		return -EINVAL;

	mutex_lock(&li->test_lock);
	ctx = psl_liteipc_open(li, w[0], NULL, NULL, 0);
	if (IS_ERR(ctx)) {
		ret = PTR_ERR(ctx);
		snprintf(li->test_result, sizeof(li->test_result),
			 "msg 0x%08x open %d\n", w[0], ret);
		goto out;
	}
	ret = psl_liteipc_send(ctx, w, n, LI_TX_TOUT_DEFAULT);
	if (!ret)
		rr = psl_liteipc_recv(ctx, &reply, msecs_to_jiffies(LI_TEST_REPLY_MS));
	psl_liteipc_close(ctx);
	o = scnprintf(li->test_result, sizeof(li->test_result),
		      "msg 0x%08x n %u send %d reply %d", w[0], n, ret, rr);
fmt:
	if (!rr)
		o += scnprintf(li->test_result + o, sizeof(li->test_result) - o,
			       " w=[0x%x,0x%x,0x%x,0x%x,0x%x,0x%x,0x%x]",
			       reply.w[0], reply.w[1], reply.w[2], reply.w[3],
			       reply.w[4], reply.w[5], reply.w[6]);
	scnprintf(li->test_result + o, sizeof(li->test_result) - o, "\n");
	dev_info(li->dev, "test: %s", li->test_result);
out:
	mutex_unlock(&li->test_lock);
	return len;
}

static ssize_t psl_li_send_read(struct file *f, char __user *ubuf, size_t len,
				loff_t *ppos)
{
	struct psl_liteipc *li = f->private_data;
	char buf[sizeof(li->test_result)];

	mutex_lock(&li->test_lock);
	memcpy(buf, li->test_result, sizeof(buf));
	mutex_unlock(&li->test_lock);
	return simple_read_from_buffer(ubuf, len, ppos, buf, strnlen(buf, sizeof(buf)));
}

static const struct file_operations psl_li_send_fops = {
	.owner = THIS_MODULE,
	.open = simple_open,
	.read = psl_li_send_read,
	.write = psl_li_send_write,
	.llseek = default_llseek,
};

/* ---------------------------------------------------------- probe/remove */

static int psl_liteipc_probe(struct auxiliary_device *adev,
			     const struct auxiliary_device_id *id)
{
	struct psl_vivian *v = psl_vivian_from_adev(adev);
	struct psl_vivian_mbox *mb;
	struct psl_liteipc *li;
	struct dentry *root;
	unsigned int d, c;
	int ret;

	if (!v)
		return -ENODEV;
	mb = psl_vivian_get_mbox(adev);
	if (IS_ERR(mb))
		return PTR_ERR(mb);		/* -EPROBE_DEFER until B2a is there */
	li = kzalloc(sizeof(*li), GFP_KERNEL);
	if (!li)
		return -ENOMEM;
	li->adev = adev;
	li->dev = &adev->dev;
	li->v = v;
	li->mb = mb;
	mutex_init(&li->lock);
	mutex_init(&li->test_lock);
	INIT_LIST_HEAD(&li->ctxs);
	spin_lock_init(&li->rxq_lock);
	INIT_WORK(&li->rx_work, psl_li_rx_work);
	for (d = 0; d < PSL_IPC_NR_DOMS; d++)
		for (c = 0; c < LI_TX_CHANS; c++)
			mutex_init(&li->tx[d][c].tx_lock);
	for (c = 0; c < PSL_IPC_MAX_CHANS; c++)
		mutex_init(&li->rx[c].tx_lock);
	li->hs_deadline = jiffies + LI_HS_WAIT_S * HZ;
	li->wq = alloc_ordered_workqueue("psl_liteipc", 0);
	if (!li->wq) {
		ret = -ENOMEM;
		goto err_free;
	}
	auxiliary_set_drvdata(adev, li);

	for (c = 1; c < PSL_IPC_MAX_CHANS; c++) {
		ret = psl_li_bind(li, &li->rx[c], PSL_IPC_DOM_PCIE, c, true);
		if (ret)
			goto err_unbind;
	}
	for (c = 1; c < LI_TX_CHANS; c++) {
		ret = psl_li_bind(li, &li->tx[PSL_IPC_DOM_A55][c], PSL_IPC_DOM_A55, c, false);
		if (ret)
			goto err_unbind;
	}
	root = psl_vivian_debugfs(v);
	if (root) {
		li->dbg_state = debugfs_create_file("liteipc", 0444, root, li,
						    &psl_li_state_fops);
		li->dbg_send = debugfs_create_file("liteipc_send", 0600, root, li,
						   &psl_li_send_fops);
	}
	ret = psl_vivian_register_provider(v, PSL_VIVIAN_PROV_LITEIPC, &adev->dev, li);
	if (ret)
		goto err_dbg;
	dev_info(li->dev, "psl_liteipc bound: rx (4,1..8), tx (2,1) (2,2)\n");
	return 0;

err_dbg:
	debugfs_remove(li->dbg_send);
	debugfs_remove(li->dbg_state);
err_unbind:
	WRITE_ONCE(li->dead, true);
	psl_li_unbind_all(li);
	destroy_workqueue(li->wq);
err_free:
	kfree(li);
	return ret;
}

static void psl_liteipc_remove(struct auxiliary_device *adev)
{
	struct psl_liteipc *li = auxiliary_get_drvdata(adev);
	struct psl_liteipc_ctx *ctx, *tmp;

	psl_vivian_unregister_provider(li->v, PSL_VIVIAN_PROV_LITEIPC, li);
	WRITE_ONCE(li->dead, true);	/* ends handshake-gate and receive waits */
	mutex_lock(&li->lock);
	list_for_each_entry(ctx, &li->ctxs, node)
		wake_up_all(&ctx->wq);
	mutex_unlock(&li->lock);
	debugfs_remove(li->dbg_send);	/* waits for a running test send */
	debugfs_remove(li->dbg_state);
	psl_li_unbind_all(li);		/* rx first: no new callbacks */
	destroy_workqueue(li->wq);	/* drains the delivery work */
	list_for_each_entry_safe(ctx, tmp, &li->ctxs, node) {
		WARN(1, "psl_liteipc: context 0x%08x still open at remove\n", ctx->msg_id);
		list_del(&ctx->node);
		kfree(ctx);
	}
	dev_info(li->dev, "psl_liteipc unbound (rx %u, unmatched %u)\n",
		 li->n_rx, li->early_n);
	kfree(li);
}

static const struct auxiliary_device_id psl_liteipc_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_VIVIAN_AUX_LITEIPC) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_liteipc_ids);

static struct auxiliary_driver psl_liteipc_driver = {
	.probe = psl_liteipc_probe,
	.remove = psl_liteipc_remove,
	.id_table = psl_liteipc_ids,
};
module_auxiliary_driver(psl_liteipc_driver);

MODULE_DESCRIPTION("Vivian lite_ipc msg_id routing (clean-room, stage B)");
MODULE_LICENSE("GPL");
