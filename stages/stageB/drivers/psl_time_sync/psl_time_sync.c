// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_time_sync - AP <-> Vivian time synchronisation: pairing of the sync
 * pulse timestamps of both sides, netlink protocol 31 and /dev/copro_ts.
 *
 * Specification (clean room): docs/b8-timesync-spec.md (wire format 2,
 * algorithm 3, user ABI 4, contract and quirks 6). Design and the list of
 * deliberate differences: docs/b8-timesync-driver.md. In-kernel interface:
 * include/psl_time_sync.h.
 *
 * Overview:
 *  - A sync pulse reaches both sides. Vivian reports its timestamp (vts)
 *    in the one-way lite_ipc message 0x30530705; user space reports the
 *    AP counter value of the same pulse by writing it to /dev/copro_ts.
 *    The arrival time of the message is only used to find the message
 *    that belongs to a written tick (15 ms window, last 3 messages); the
 *    offset is box_qts - vts and does not depend on kernel sampling.
 *  - Every new offset is pushed as a unicast message to the ports
 *    registered on netlink protocol 31 and then announced on the notifier
 *    chain of include/psl_time_sync.h.
 *  - The AP counter is the arch timer; ticks are scaled by 625/12, the
 *    fixed "qtimer ns" unit of the user ABI (nanoseconds at 19.2 MHz).
 *
 * Structure: the user ABI (netlink socket, misc device, measurement state)
 * is a singleton that lives as long as the module, so it survives link
 * cycles of the endpoint. The lite_ipc context is owned by an auxiliary
 * device "psl_vivian.tsync.<n>" which this module adds below every
 * endpoint bound to psl_vivian_pci (PCI bus notifier), so that the usual
 * provider device link unbinds it before psl_liteipc goes away.
 *
 * Locking: pair_lock (mutex) serialises the pairing attempts, i.e. the
 * order of pushes and notifier calls; lock (spinlock, irq safe) protects
 * the samples and offsets so that the exported helpers work in any
 * context; reg_lock (mutex) protects the list of registered ports.
 * Order: psl_liteipc's delivery lock -> pair_lock -> reg_lock; lock is a
 * leaf. Replies to netlink requests are sent outside all of them.
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/auxiliary_bus.h>
#include <linux/device.h>
#include <linux/fs.h>
#include <linux/idr.h>
#include <linux/ioctl.h>
#include <linux/list.h>
#include <linux/math.h>
#include <linux/math64.h>
#include <linux/minmax.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/netlink.h>
#include <linux/notifier.h>
#include <linux/pci.h>
#include <linux/pid.h>
#include <linux/pid_namespace.h>
#include <linux/rcupdate.h>
#include <linux/sched.h>
#include <linux/skbuff.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/unaligned.h>
#include <net/net_namespace.h>
#include <net/netlink.h>
#include <net/sock.h>

#include <clocksource/arm_arch_timer.h>
#include <asm/arch_timer.h>

#include "psl_vivian.h"
#include "psl_liteipc.h"
#include "psl_time_sync.h"

/* ------------------------------------------------------------ constants */

/* lite_ipc: sender (3,0) (never used), received on (4,5); words below */
#define PSL_TS_MSG_ID		0x30530705
#define PSL_TS_W_VTS_LO		2
#define PSL_TS_W_VTS_HI		3
#define PSL_TS_W_MCU_LO		4
#define PSL_TS_W_MCU_HI		5

/* counter ticks -> qtimer ns: floor(tick * 625 / 12), exact at 19.2 MHz */
#define PSL_TS_QNS_MUL		625
#define PSL_TS_QNS_DIV		12
#define PSL_TS_QTIMER_HZ	19200000

#define PSL_TS_NR_SAMPLES	3		/* Vivian samples kept */
#define PSL_TS_WINDOW_QNS	15000000	/* |arrival - box| below this */

/* netlink: private protocol number of the compatibility ABI */
#define PSL_TS_NETLINK		31
#define PSL_TS_REQ_MIN		17		/* request payload bytes */
#define PSL_TS_CMD_REGISTER	"Register callback"
#define PSL_TS_CMD_UNREGISTER	"UNREGISTER"
#define PSL_TS_REPLY_ACK	"REGISTER_ACK"
#define PSL_TS_REPLY_NACK	"REGISTER_NACK"
#define PSL_TS_REPLY_UNKNOWN	"UNKNOWN_MSG"
#define PSL_TS_MAX_PORTS	64		/* registered ports */

/*
 * /dev/copro_ts. The ioctl numbers encode "write, 1 byte" although 01 and
 * 02 store 8 bytes through the argument: this is the ABI, kept as it is.
 */
#define PSL_TS_DEV_NAME		"copro_ts"
#define PSL_TS_WRITE_MAX	4096
#define PSL_TS_IOC_GET_OFFSET	_IOW('m', 1, char)	/* s64 *: offset */
#define PSL_TS_IOC_GET_QNS	_IOW('m', 2, char)	/* u64 *: now, qns */
#define PSL_TS_IOC_CLEAR_BOX	_IOW('m', 3, char)	/* forget the tick */

#define PSL_TS_AUX_NAME		"tsync"

/* ---------------------------------------------------------------- state */

struct psl_ts_sample {
	u64 vts;		/* Vivian time of the pulse, ns */
	u64 arr;		/* arrival of the message, qns */
	u32 seq;		/* messages received before this one */
	bool valid;
};

struct psl_ts_port {
	struct list_head node;
	u32 id;			/* netlink port and task id (nlmsg_pid) */
};

/**
 * struct psl_ts - the time synchronisation state (one per system)
 * @pair_lock:	 serialises pairing attempts, pushes and notifier calls
 * @lock:	 protects all fields up to @mcu_to_box
 * @viv:	 the last PSL_TS_NR_SAMPLES Vivian samples (ring)
 * @viv_next:	 ring slot of the next sample
 * @viv_seq:	 messages received so far (sequence of the next sample)
 * @box:	 the tick written last, qns
 * @box_seq:	 sequence of @box: writes since load / the last clear
 * @box_pending: @box was not paired yet (a later message may pair it)
 * @used_viv_seq: Vivian sequence of the last pair
 * @used_box_seq: box sequence of the last pair
 * @offset:	 current offset, box - vts of the last pair (0: none yet)
 * @mcu_to_box:	 MCU offset derived at the last message arrival
 * @reg_lock:	 protects @ports and @nr_ports
 * @ports:	 registered ports, in registration order
 * @nr_ports:	 entries of @ports
 * @nlsk:	 kernel socket of protocol PSL_TS_NETLINK (init_net)
 * @misc:	 /dev/copro_ts
 * @chain:	 notifier chain of include/psl_time_sync.h
 */
struct psl_ts {
	struct mutex pair_lock;		/* pairing attempts and their pushes */
	spinlock_t lock;		/* samples and offsets, any context */
	struct psl_ts_sample viv[PSL_TS_NR_SAMPLES];
	unsigned int viv_next;
	u32 viv_seq;
	u64 box;
	u32 box_seq;
	bool box_pending;
	u32 used_viv_seq;
	u32 used_box_seq;
	s64 offset;
	s64 mcu_to_box;
	struct mutex reg_lock;		/* ports, nr_ports */
	struct list_head ports;
	unsigned int nr_ports;
	struct sock *nlsk;
	struct miscdevice misc;
	struct atomic_notifier_head chain;
};

static struct psl_ts psl_ts;

/* --------------------------------------------------------------- clock */

static u64 psl_ts_qns(u64 tick)
{
	/* multiply first; the product wraps at 64 bits like the ABI's */
	return div_u64(tick * PSL_TS_QNS_MUL, PSL_TS_QNS_DIV);
}

static u64 psl_ts_now(void)
{
	return psl_ts_qns(arch_timer_read_counter());
}

/* -------------------------------------------------------------- netlink */

/* One unicast message of type NLMSG_DONE; flags, seq and pid are 0. */
static void psl_ts_unicast(struct psl_ts *ts, u32 port, const void *data,
			   size_t len)
{
	struct nlmsghdr *nlh;
	struct sk_buff *skb;
	int ret;

	skb = nlmsg_new(len, GFP_KERNEL);
	if (!skb)
		return;
	nlh = nlmsg_put(skb, 0, 0, NLMSG_DONE, len, 0);
	if (!nlh) {
		kfree_skb(skb);
		return;
	}
	memcpy(nlmsg_data(nlh), data, len);
	ret = netlink_unicast(ts->nlsk, skb, port, MSG_DONTWAIT);
	if (ret < 0)
		pr_debug("no message to port %u: %d\n", port, ret);
}

/*
 * The registered id is also a task id of the initial pid namespace (the
 * clients use getpid()): a port whose task is gone is dropped before a
 * push instead of at socket release.
 */
static bool psl_ts_port_alive(u32 id)
{
	struct task_struct *task;
	bool alive;

	rcu_read_lock();
	task = pid_task(find_pid_ns(id, &init_pid_ns), PIDTYPE_PID);
	alive = task && !READ_ONCE(task->exit_state);
	rcu_read_unlock();
	return alive;
}

static void psl_ts_push(struct psl_ts *ts,
			const struct psl_timesync_offset *m)
{
	__le64 wire[4] = {
		cpu_to_le64(m->copro_offset), cpu_to_le64(m->vts),
		cpu_to_le64(m->box_qts), cpu_to_le64(m->mcu_offset),
	};
	struct psl_ts_port *p, *tmp;

	mutex_lock(&ts->reg_lock);
	list_for_each_entry_safe(p, tmp, &ts->ports, node) {
		if (!psl_ts_port_alive(p->id)) {
			pr_debug("port %u: task gone, unregistered\n", p->id);
			list_del(&p->node);
			kfree(p);
			ts->nr_ports--;
			continue;
		}
		psl_ts_unicast(ts, p->id, wire, sizeof(wire));
	}
	mutex_unlock(&ts->reg_lock);
}

static struct psl_ts_port *psl_ts_port_find(struct psl_ts *ts, u32 id)
{
	struct psl_ts_port *p;

	list_for_each_entry(p, &ts->ports, node)
		if (p->id == id)
			return p;
	return NULL;
}

static const char *psl_ts_register(struct psl_ts *ts, u32 id)
{
	const char *reply = PSL_TS_REPLY_ACK;
	struct psl_ts_port *p;

	mutex_lock(&ts->reg_lock);
	if (!psl_ts_port_find(ts, id)) {
		p = ts->nr_ports < PSL_TS_MAX_PORTS ?
			kzalloc(sizeof(*p), GFP_KERNEL) : NULL;
		if (p) {
			p->id = id;
			list_add_tail(&p->node, &ts->ports);
			ts->nr_ports++;
		} else {
			reply = PSL_TS_REPLY_NACK;
		}
	}
	mutex_unlock(&ts->reg_lock);
	return reply;
}

static const char *psl_ts_unregister(struct psl_ts *ts, u32 id)
{
	const char *reply = PSL_TS_REPLY_NACK;
	struct psl_ts_port *p;

	mutex_lock(&ts->reg_lock);
	p = psl_ts_port_find(ts, id);
	if (p) {
		list_del(&p->node);
		kfree(p);
		ts->nr_ports--;
		reply = PSL_TS_REPLY_ACK;
	}
	mutex_unlock(&ts->reg_lock);
	return reply;
}

/*
 * Requests are a struct nlmsghdr and an ASCII command compared by prefix;
 * type, flags and seq are ignored and there is no NLMSG_ERROR / ack. The
 * port to register and to answer is nlmsg_pid of the request (the ABI),
 * not the sender's port. Payloads shorter than PSL_TS_REQ_MIN bytes get no
 * answer, whatever the command. Called in the sender's process context.
 */
static void psl_ts_nl_input(struct sk_buff *skb)
{
	struct psl_ts *ts = &psl_ts;
	const struct nlmsghdr *nlh;
	const char *cmd, *reply;

	if (skb->len < NLMSG_HDRLEN)
		return;
	nlh = nlmsg_hdr(skb);
	if (nlh->nlmsg_len < NLMSG_HDRLEN || nlh->nlmsg_len > skb->len) {
		pr_debug("request: nlmsg_len %u of %u bytes\n", nlh->nlmsg_len,
			 skb->len);
		return;
	}
	if (nlmsg_len(nlh) < PSL_TS_REQ_MIN) {
		pr_debug("request: payload of %d bytes too short\n",
			 nlmsg_len(nlh));
		return;
	}
	cmd = nlmsg_data(nlh);
	if (!memcmp(cmd, PSL_TS_CMD_REGISTER, strlen(PSL_TS_CMD_REGISTER)))
		reply = psl_ts_register(ts, nlh->nlmsg_pid);
	else if (!memcmp(cmd, PSL_TS_CMD_UNREGISTER,
			 strlen(PSL_TS_CMD_UNREGISTER)))
		reply = psl_ts_unregister(ts, nlh->nlmsg_pid);
	else
		reply = PSL_TS_REPLY_UNKNOWN;
	/* the terminating NUL is part of the reply */
	psl_ts_unicast(ts, nlh->nlmsg_pid, reply, strlen(reply) + 1);
}

/* -------------------------------------------------------------- pairing */

/*
 * One pairing attempt for the tick written last; ts->pair_lock held.
 * Called after every write and after every message arrival, which are the
 * only events that can change the result.
 *
 * The message closest to the tick within the window is the candidate. It
 * is refused while it is the message of the previous pair or the tick is
 * the tick of the previous pair (no pair is reported twice in a row); as
 * both sequences start like the "previous pair" fields, the first message
 * after load never pairs and neither does the first tick after a clear
 * when the previous pair used the first tick. Both are behaviour the user
 * ABI has always had (docs/b8-timesync-spec.md 3.5).
 */
static void psl_ts_try_pair(struct psl_ts *ts)
{
	const struct psl_ts_sample *s, *best = NULL;
	struct psl_timesync_offset m;
	u64 d, best_d = PSL_TS_WINDOW_QNS;
	unsigned long flags;
	unsigned int i;

	lockdep_assert_held(&ts->pair_lock);
	spin_lock_irqsave(&ts->lock, flags);
	if (!ts->box_pending)
		goto none;
	for (i = 0; i < PSL_TS_NR_SAMPLES; i++) {
		s = &ts->viv[i];
		if (!s->valid)
			continue;
		d = abs_diff(s->arr, ts->box);
		if (d < best_d) {
			best = s;
			best_d = d;
		}
	}
	if (!best || best->seq == ts->used_viv_seq ||
	    ts->box_seq == ts->used_box_seq)
		goto none;
	ts->offset = ts->box - best->vts;
	ts->used_viv_seq = best->seq;
	ts->used_box_seq = ts->box_seq;
	ts->box_pending = false;
	m.copro_offset = ts->offset;
	m.vts = best->vts;
	m.box_qts = ts->box;
	m.mcu_offset = ts->mcu_to_box;
	spin_unlock_irqrestore(&ts->lock, flags);

	psl_ts_push(ts, &m);
	atomic_notifier_call_chain(&ts->chain, PSL_TIMESYNC_EVT_OFFSET, &m);
	return;
none:
	spin_unlock_irqrestore(&ts->lock, flags);
}

/*
 * lite_ipc receive callback (psl_liteipc delivery work, process context).
 * The sequence word (1) is not used. The MCU offset follows the offset
 * that is current now, i.e. the one of the previous pair, and is left
 * alone while there is none (offset 0).
 */
static void psl_ts_rx(void *priv, const struct psl_ipc_msg *msg)
{
	u64 arr = psl_ts_now();		/* first: this is the arrival time */
	struct psl_ts *ts = priv;
	struct psl_ts_sample *s;
	unsigned long flags;
	s64 mcu;

	mcu = (s64)((u64)msg->w[PSL_TS_W_MCU_HI] << 32 | msg->w[PSL_TS_W_MCU_LO]);

	mutex_lock(&ts->pair_lock);
	spin_lock_irqsave(&ts->lock, flags);
	s = &ts->viv[ts->viv_next];
	ts->viv_next = (ts->viv_next + 1) % PSL_TS_NR_SAMPLES;
	s->vts = (u64)msg->w[PSL_TS_W_VTS_HI] << 32 | msg->w[PSL_TS_W_VTS_LO];
	s->arr = arr;
	s->seq = ts->viv_seq++;
	s->valid = true;
	if (ts->offset)
		ts->mcu_to_box = mcu + ts->offset;
	spin_unlock_irqrestore(&ts->lock, flags);
	psl_ts_try_pair(ts);
	mutex_unlock(&ts->pair_lock);
}

/* -------------------------------------------------------- /dev/copro_ts */

/*
 * A write reports the counter value of a pulse: the first 8 bytes are a
 * little-endian u64 (missing bytes read as 0), the rest is ignored. The
 * ABI is unusual and user space depends on it: success returns 0, not the
 * length, and an unreadable buffer gives -EINVAL, not -EFAULT.
 */
static ssize_t psl_ts_write(struct file *file, const char __user *ubuf,
			    size_t len, loff_t *ppos)
{
	struct psl_ts *ts = &psl_ts;
	u8 raw[sizeof(u64)] = { };
	unsigned long flags;
	u8 chunk[64];
	size_t off, n;

	if (len > PSL_TS_WRITE_MAX)
		return -EMSGSIZE;
	for (off = 0; off < len; off += n) {
		n = min(len - off, sizeof(chunk));
		if (copy_from_user(chunk, ubuf + off, n))
			return -EINVAL;
		if (!off)
			memcpy(raw, chunk, min(n, sizeof(raw)));
	}

	mutex_lock(&ts->pair_lock);
	spin_lock_irqsave(&ts->lock, flags);
	ts->box = psl_ts_qns(get_unaligned_le64(raw));
	ts->box_seq++;
	ts->box_pending = true;
	spin_unlock_irqrestore(&ts->lock, flags);
	psl_ts_try_pair(ts);
	mutex_unlock(&ts->pair_lock);
	return 0;
}

static s64 psl_ts_offset(struct psl_ts *ts)
{
	unsigned long flags;
	s64 offset;

	spin_lock_irqsave(&ts->lock, flags);
	offset = ts->offset;
	spin_unlock_irqrestore(&ts->lock, flags);
	return offset;
}

static long psl_ts_ioctl(struct file *file, unsigned int cmd,
			 unsigned long arg)
{
	struct psl_ts *ts = &psl_ts;
	unsigned long flags;

	switch (cmd) {
	case PSL_TS_IOC_GET_OFFSET:
		return put_user(psl_ts_offset(ts), (s64 __user *)arg);
	case PSL_TS_IOC_GET_QNS:
		return put_user(psl_ts_now(), (u64 __user *)arg);
	case PSL_TS_IOC_CLEAR_BOX:
		/* the offset, the Vivian samples and the ports stay */
		spin_lock_irqsave(&ts->lock, flags);
		ts->box = 0;
		ts->box_seq = 0;
		spin_unlock_irqrestore(&ts->lock, flags);
		return 0;
	default:
		return -EINVAL;		/* the ABI: not -ENOTTY */
	}
}

/* No read, poll, mmap, llseek and compat_ioctl: the VFS defaults are ABI. */
static const struct file_operations psl_ts_fops = {
	.owner = THIS_MODULE,
	.write = psl_ts_write,
	.unlocked_ioctl = psl_ts_ioctl,
};

/* ----------------------------------------------------- in-kernel interface */

int psl_timesync_register_notifier(struct notifier_block *nb)
{
	return atomic_notifier_chain_register(&psl_ts.chain, nb);
}
EXPORT_SYMBOL_GPL(psl_timesync_register_notifier);

int psl_timesync_unregister_notifier(struct notifier_block *nb)
{
	return atomic_notifier_chain_unregister(&psl_ts.chain, nb);
}
EXPORT_SYMBOL_GPL(psl_timesync_unregister_notifier);

int psl_timesync_copro_to_qtimer_ns(u64 *ts)
{
	if (!ts)
		return -EINVAL;
	*ts += psl_ts_offset(&psl_ts);
	return 0;
}
EXPORT_SYMBOL_GPL(psl_timesync_copro_to_qtimer_ns);

int psl_timesync_get_offset(s64 *offset)
{
	if (!offset)
		return -EINVAL;
	*offset = psl_ts_offset(&psl_ts);
	return 0;
}
EXPORT_SYMBOL_GPL(psl_timesync_get_offset);

/* ------------------------------------------- lite_ipc side (auxiliary) */

static int psl_ts_aux_probe(struct auxiliary_device *adev,
			    const struct auxiliary_device_id *id)
{
	struct psl_liteipc_ctx *ctx;
	struct psl_liteipc *li;

	li = psl_vivian_get_liteipc(adev);
	if (IS_ERR(li))
		return PTR_ERR(li);	/* -EPROBE_DEFER until it is there */
	/* no replay: messages from before this point are not ours */
	ctx = psl_liteipc_open(li, PSL_TS_MSG_ID, psl_ts_rx, &psl_ts, 0);
	if (IS_ERR(ctx))
		return dev_err_probe(&adev->dev, PTR_ERR(ctx),
				     "no lite_ipc context for 0x%08x\n",
				     PSL_TS_MSG_ID);
	auxiliary_set_drvdata(adev, ctx);
	dev_info(&adev->dev, "receiving 0x%08x\n", PSL_TS_MSG_ID);
	return 0;
}

static void psl_ts_aux_remove(struct auxiliary_device *adev)
{
	/* no callback runs after this returns */
	psl_liteipc_close(auxiliary_get_drvdata(adev));
}

static const struct auxiliary_device_id psl_ts_aux_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_TS_AUX_NAME) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_ts_aux_ids);

static struct auxiliary_driver psl_ts_aux_driver = {
	.probe = psl_ts_aux_probe,
	.remove = psl_ts_aux_remove,
	.id_table = psl_ts_aux_ids,
};

/*
 * One auxiliary device below every endpoint bound to psl_vivian_pci. It is
 * added when the endpoint has bound (or at module load) and deleted before
 * the endpoint's driver is removed; both run under the endpoint's device
 * lock.
 */
struct psl_ts_link {
	struct list_head node;
	struct device *parent;
	struct auxiliary_device *adev;
	int id;
};

static DEFINE_MUTEX(psl_ts_links_lock);
static LIST_HEAD(psl_ts_links);
static DEFINE_IDA(psl_ts_link_ida);

static struct psl_ts_link *psl_ts_link_find(struct device *parent)
{
	struct psl_ts_link *l;

	list_for_each_entry(l, &psl_ts_links, node)
		if (l->parent == parent)
			return l;
	return NULL;
}

static void psl_ts_link_free(struct psl_ts_link *l)
{
	list_del(&l->node);
	psl_vivian_aux_destroy(l->adev);
	ida_free(&psl_ts_link_ida, l->id);
	kfree(l);
}

static void psl_ts_link_add(struct device *parent)
{
	struct psl_vivian *v = psl_vivian_from_dev(parent);
	struct psl_ts_link *l;

	/* only the endpoint itself, not a device below it */
	if (!v || &psl_vivian_pdev(v)->dev != parent)
		return;
	mutex_lock(&psl_ts_links_lock);
	if (psl_ts_link_find(parent))
		goto unlock;
	l = kzalloc(sizeof(*l), GFP_KERNEL);
	if (!l)
		goto unlock;
	l->parent = parent;
	l->id = ida_alloc(&psl_ts_link_ida, GFP_KERNEL);
	if (l->id < 0)
		goto err_free;
	l->adev = psl_vivian_aux_create(parent, PSL_TS_AUX_NAME, l->id);
	if (IS_ERR(l->adev)) {
		dev_err(parent, "no %s auxiliary device: %pe\n",
			PSL_TS_AUX_NAME, l->adev);
		goto err_ida;
	}
	list_add_tail(&l->node, &psl_ts_links);
	goto unlock;
err_ida:
	ida_free(&psl_ts_link_ida, l->id);
err_free:
	kfree(l);
unlock:
	mutex_unlock(&psl_ts_links_lock);
}

static void psl_ts_link_del(struct device *parent)
{
	struct psl_ts_link *l;

	mutex_lock(&psl_ts_links_lock);
	l = psl_ts_link_find(parent);
	if (l)
		psl_ts_link_free(l);
	mutex_unlock(&psl_ts_links_lock);
}

static int psl_ts_pci_event(struct notifier_block *nb, unsigned long action,
			    void *data)
{
	switch (action) {
	case BUS_NOTIFY_BOUND_DRIVER:
		psl_ts_link_add(data);
		break;
	case BUS_NOTIFY_UNBIND_DRIVER:
		psl_ts_link_del(data);
		break;
	}
	return NOTIFY_DONE;
}

static struct notifier_block psl_ts_pci_nb = {
	.notifier_call = psl_ts_pci_event,
};

static void psl_ts_links_scan(void)
{
	struct pci_dev *pdev = NULL;

	for_each_pci_dev(pdev) {
		device_lock(&pdev->dev);
		psl_ts_link_add(&pdev->dev);
		device_unlock(&pdev->dev);
	}
}

static void psl_ts_links_destroy(void)
{
	struct psl_ts_link *l, *tmp;

	mutex_lock(&psl_ts_links_lock);
	list_for_each_entry_safe(l, tmp, &psl_ts_links, node)
		psl_ts_link_free(l);
	mutex_unlock(&psl_ts_links_lock);
}

/* ------------------------------------------------------------ init/exit */

static int __init psl_ts_init(void)
{
	struct netlink_kernel_cfg cfg = {
		.input = psl_ts_nl_input,
	};
	struct psl_ts *ts = &psl_ts;
	u32 hz = arch_timer_get_cntfrq();
	int ret;

	mutex_init(&ts->pair_lock);
	spin_lock_init(&ts->lock);
	mutex_init(&ts->reg_lock);
	INIT_LIST_HEAD(&ts->ports);
	ATOMIC_INIT_NOTIFIER_HEAD(&ts->chain);

	/*
	 * The ABI fixes the tick unit (625/12 ns); the counter rate is only
	 * reported. Mind that a device tree may override CNTFRQ_EL0.
	 */
	if (hz != PSL_TS_QTIMER_HZ)
		pr_warn("counter at %u Hz, not %u: qtimer ns are not nanoseconds\n",
			hz, PSL_TS_QTIMER_HZ);

	ts->nlsk = netlink_kernel_create(&init_net, PSL_TS_NETLINK, &cfg);
	if (!ts->nlsk) {
		pr_err("netlink protocol %d is not available\n", PSL_TS_NETLINK);
		return -EBUSY;
	}
	ts->misc.minor = MISC_DYNAMIC_MINOR;
	ts->misc.name = PSL_TS_DEV_NAME;
	ts->misc.fops = &psl_ts_fops;
	ret = misc_register(&ts->misc);
	if (ret)
		goto err_nl;
	ret = auxiliary_driver_register(&psl_ts_aux_driver);
	if (ret)
		goto err_misc;
	ret = bus_register_notifier(&pci_bus_type, &psl_ts_pci_nb);
	if (ret)
		goto err_drv;
	psl_ts_links_scan();
	pr_info("netlink protocol %d and /dev/%s ready\n", PSL_TS_NETLINK,
		PSL_TS_DEV_NAME);
	return 0;

err_drv:
	auxiliary_driver_unregister(&psl_ts_aux_driver);
err_misc:
	misc_deregister(&ts->misc);
err_nl:
	netlink_kernel_release(ts->nlsk);
	return ret;
}
module_init(psl_ts_init);

static void __exit psl_ts_exit(void)
{
	struct psl_ts *ts = &psl_ts;
	struct psl_ts_port *p, *tmp;

	bus_unregister_notifier(&pci_bus_type, &psl_ts_pci_nb);
	psl_ts_links_destroy();		/* closes the lite_ipc contexts */
	auxiliary_driver_unregister(&psl_ts_aux_driver);
	misc_deregister(&ts->misc);
	netlink_kernel_release(ts->nlsk);	/* no request runs after it */
	list_for_each_entry_safe(p, tmp, &ts->ports, node) {
		list_del(&p->node);
		kfree(p);
	}
	ida_destroy(&psl_ts_link_ida);
}
module_exit(psl_ts_exit);

MODULE_DESCRIPTION("AP <-> Vivian time synchronisation (clean-room, stage B)");
MODULE_LICENSE("GPL");
