// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_sns_core - B8: ring, session and link helpers of the sensor path
 * (part of psl_copro_sensor.ko, also used by psl_copro_als.ko).
 *
 * Specification (clean room): docs/b8-sensor-spec.md 2.2-2.6 (service
 * protocol, queue), 2.8 and 3.3 (ring), 1.6 (domain events); design and the
 * deliberate differences to the stock modules: docs/b8-driver.md.
 *
 * Ring: plain kernel memory (vmalloc_user) inserted into user mappings page
 * by page, so a mapping keeps its pages alive after the ring is freed. The
 * writer keeps its position in kernel memory and never reads the shared
 * header back; the header carries offsets, not kernel addresses.
 *
 * Session: the three requests of the service, one reply awaited for each.
 * As on the stock stack only the arrival of a reply decides success (its
 * result code is not interpreted) and the queue name in the OPEN reply is
 * what tells a working channel from a refused one; unlike there, a name
 * without terminator is an error and nothing is read beyond a reply.
 */

#include <linux/delay.h>
#include <linux/device.h>
#include <linux/err.h>
#include <linux/export.h>
#include <linux/mm.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/vmalloc.h>
#include <linux/workqueue.h>

#include "psl_literpc.h"
#include "psl_litequeue.h"
#include "psl_sensor.h"

#define PSL_SNS_SERVICE		"sensor_vivian_svr"
#define PSL_SNS_NAME_LEN	32

#define PSL_SNS_MAGIC		0x1234abcdU
#define PSL_SNS_PROTO		0x00100004U
#define PSL_SNS_CMD_OPEN	1
#define PSL_SNS_CMD_CONFIG	2
#define PSL_SNS_CMD_CLOSE	3
#define PSL_SNS_QUEUE_ELEMS	128	/* elem_cnt of the OPEN request */

#define PSL_SNS_RPC_TIMEOUT_MS	10000
#define PSL_SNS_CONNECT_TRIES	5
#define PSL_SNS_LQ_TRIES	5
#define PSL_SNS_UP_DELAY_MS	100
#define PSL_SNS_UP_RETRY_MS	1000
#define PSL_SNS_UP_TRIES	5

/* wire format (little endian), spec 2.2-2.5 */
struct psl_sns_msg_hdr {
	__le32 magic;
	__le32 len;
	__le32 proto;
	__le32 cmd;		/* reply: result code */
};

struct psl_sns_open_req {
	struct psl_sns_msg_hdr hdr;
	__le32 elem_cnt;
	__le32 is_ap;
	char inst_name[PSL_SNS_NAME_LEN];
	char lq_name[PSL_SNS_NAME_LEN];
	__le32 e_sz;
	u8 is_ddr;
	u8 is_flick;
	u8 pad[2];
};

struct psl_sns_open_rsp {
	struct psl_sns_msg_hdr hdr;
	__le32 chl_id;
	__le32 rsv;
	__le32 client_id;
	char lq_name[PSL_SNS_NAME_LEN];
	u8 pad[4];
};

struct psl_sns_config_req {
	struct psl_sns_msg_hdr hdr;
	__le32 chl_id;
	__le32 type;
	__le32 client_id;
	__le32 pad;
	__le64 rate;
	__le32 p[4];
};

struct psl_sns_close_req {
	struct psl_sns_msg_hdr hdr;
	__le32 chl_id;
	__le32 is_flick;
	__le32 client_id;
	__le32 pad;
};

static_assert(sizeof(struct psl_sns_open_req) == 0x60);
static_assert(sizeof(struct psl_sns_open_rsp) == 0x40);
static_assert(sizeof(struct psl_sns_config_req) == 0x38);
static_assert(sizeof(struct psl_sns_close_req) == 0x20);
/* reply buffers of CONFIG and CLOSE (their content is not interpreted) */
#define PSL_SNS_CONFIG_RSP_SIZE	0x20
#define PSL_SNS_CLOSE_RSP_SIZE	0x18

/* ------------------------------------------------------------------ ring */

/**
 * struct psl_sns_ring - a ring and its writer state
 * @hdr:	the mapped memory: header, then the slots
 * @map_size:	its size
 * @elem_size:	bytes per slot
 * @elem_cnt:	number of slots
 * @wr_cnt:	slots written (wraps)
 * @wr_slot:	next slot to write
 */
struct psl_sns_ring {
	struct psl_sns_ring_hdr *hdr;
	size_t map_size;
	u32 elem_size;
	u32 elem_cnt;
	u32 wr_cnt;
	u32 wr_slot;
};

struct psl_sns_ring *psl_sns_ring_alloc(u32 elem_size, u32 elem_cnt)
{
	struct psl_sns_ring *ring;

	ring = kzalloc(sizeof(*ring), GFP_KERNEL);
	if (!ring)
		return NULL;
	ring->elem_size = elem_size;
	ring->elem_cnt = elem_cnt;
	ring->map_size = PAGE_ALIGN((size_t)elem_size * elem_cnt +
				    sizeof(*ring->hdr));
	ring->hdr = vmalloc_user(ring->map_size);	/* zeroed */
	if (!ring->hdr) {
		kfree(ring);
		return NULL;
	}
	ring->hdr->elem_cnt = elem_cnt;
	ring->hdr->elem_size = elem_size;
	ring->hdr->map_size = ring->map_size;
	ring->hdr->base = sizeof(*ring->hdr);
	ring->hdr->wr_pos = sizeof(*ring->hdr);
	return ring;
}
EXPORT_SYMBOL_GPL(psl_sns_ring_alloc);

void psl_sns_ring_free(struct psl_sns_ring *ring)
{
	if (!ring)
		return;
	vfree(ring->hdr);	/* mapped pages live on until they are unmapped */
	kfree(ring);
}
EXPORT_SYMBOL_GPL(psl_sns_ring_free);

void psl_sns_ring_push(struct psl_sns_ring *ring, const void *elem)
{
	struct psl_sns_ring_hdr *hdr = ring->hdr;
	u32 slot = ring->wr_slot;

	WRITE_ONCE(hdr->wr_cnt, ++ring->wr_cnt);
	memcpy((u8 *)(hdr + 1) + (size_t)slot * ring->elem_size, elem,
	       ring->elem_size);
	ring->wr_slot = (slot + 1) % ring->elem_cnt;
	smp_wmb();	/* the slot before the position that publishes it */
	WRITE_ONCE(hdr->wr_pos, sizeof(*hdr) + (u64)ring->wr_slot * ring->elem_size);
}
EXPORT_SYMBOL_GPL(psl_sns_ring_push);

void psl_sns_ring_info(const struct psl_sns_ring *ring,
		       struct psl_sns_ring_info *info)
{
	info->map_size = ring->map_size;
	info->elem_cnt = ring->elem_cnt;
	info->elem_size = ring->elem_size;
}
EXPORT_SYMBOL_GPL(psl_sns_ring_info);

int psl_sns_ring_mmap(struct psl_sns_ring *ring, struct vm_area_struct *vma)
{
	unsigned long len = vma->vm_end - vma->vm_start;
	unsigned long pages = ring->map_size >> PAGE_SHIFT;

	if (vma->vm_pgoff > pages || len >> PAGE_SHIFT > pages - vma->vm_pgoff)
		return -EINVAL;
	/* a private mapping must not be writable */
	if ((vma->vm_flags & VM_WRITE) && !(vma->vm_flags & VM_SHARED))
		return -EINVAL;
	return remap_vmalloc_range(vma, ring->hdr, vma->vm_pgoff);
}
EXPORT_SYMBOL_GPL(psl_sns_ring_mmap);

/* --------------------------------------------------------------- session */

static void psl_sns_hdr_fill(struct psl_sns_msg_hdr *hdr, u32 cmd, size_t len)
{
	hdr->magic = cpu_to_le32(PSL_SNS_MAGIC);
	hdr->len = cpu_to_le32(len);
	hdr->proto = cpu_to_le32(PSL_SNS_PROTO);
	hdr->cmd = cpu_to_le32(cmd);
}

/* 0 when a reply arrived; what it says is logged, not interpreted (spec 2.2) */
static int psl_sns_rpc(struct psl_sns_session *s, const void *req,
		       size_t req_len, void *rsp, size_t rsp_size)
{
	const struct psl_sns_msg_hdr *rh = rsp;
	const struct psl_sns_msg_hdr *qh = req;
	int ret;

	memset(rsp, 0, rsp_size);
	ret = psl_literpc_call(s->clt, req, req_len, rsp, rsp_size,
			       PSL_SNS_RPC_TIMEOUT_MS);
	if (ret < 0) {
		dev_dbg(s->dev, "request %u: %d\n", le32_to_cpu(qh->cmd), ret);
		return ret;
	}
	if (ret >= (int)sizeof(*rh) && rh->cmd)
		dev_dbg(s->dev, "request %u: service result %d\n",
			le32_to_cpu(qh->cmd), (s32)le32_to_cpu(rh->cmd));
	return 0;
}

void psl_sns_session_init(struct psl_sns_session *s, struct device *dev,
			  const struct psl_sns_chan_cfg *cfg)
{
	s->dev = dev;
	s->cfg = cfg;
	s->clt = NULL;
	s->lq = NULL;
	s->chl_id = 0;
	s->client_id = 0;
	mutex_init(&s->data_lock);
}
EXPORT_SYMBOL_GPL(psl_sns_session_init);

static void psl_sns_set_lq(struct psl_sns_session *s, struct psl_lq_handle *lq)
{
	struct psl_lq_handle *old;

	mutex_lock(&s->data_lock);
	old = s->lq;
	s->lq = lq;
	mutex_unlock(&s->data_lock);
	psl_litequeue_close(old);
}

static void psl_sns_close_channel(struct psl_sns_session *s)
{
	struct psl_sns_close_req req = { };
	u8 rsp[PSL_SNS_CLOSE_RSP_SIZE];

	psl_sns_hdr_fill(&req.hdr, PSL_SNS_CMD_CLOSE, sizeof(req));
	req.chl_id = cpu_to_le32(s->chl_id);
	req.is_flick = cpu_to_le32(s->cfg->flick);
	req.client_id = cpu_to_le32(s->client_id);
	psl_sns_rpc(s, &req, sizeof(req), rsp, sizeof(rsp));
}

static void psl_sns_disconnect(struct psl_sns_session *s)
{
	psl_literpc_disconnect(s->clt);
	s->clt = NULL;
}

static struct psl_lq_handle *psl_sns_open_queue(struct psl_sns_session *s,
						const char *name)
{
	const struct psl_sns_chan_cfg *cfg = s->cfg;
	struct psl_lq_handle *lq = ERR_PTR(-ENOENT);
	unsigned int i;

	for (i = 0; i < PSL_SNS_LQ_TRIES; i++) {
		lq = psl_litequeue_open(name);
		if (!IS_ERR(lq))
			break;
		usleep_range(cfg->lq_retry_min_us, cfg->lq_retry_max_us);
	}
	return lq;
}

enum psl_sns_start_res psl_sns_session_start(struct psl_sns_session *s)
{
	const struct psl_sns_chan_cfg *cfg = s->cfg;
	struct psl_literpc_client *clt = ERR_PTR(-ENODEV);
	struct psl_litequeue_info info;
	struct psl_sns_open_req req = { };
	struct psl_sns_open_rsp rsp;
	struct psl_lq_handle *lq;
	enum psl_sns_start_res res;
	unsigned int i;
	s32 client_id;

	if (s->clt)
		return PSL_SNS_START_OK;

	/* every attempt asks the remote name service again */
	for (i = 0; i < PSL_SNS_CONNECT_TRIES; i++) {
		clt = psl_literpc_connect(PSL_LITERPC_DOMAIN_A55, PSL_SNS_SERVICE);
		if (!IS_ERR(clt))
			break;
		usleep_range(5000, 7200);
	}
	if (IS_ERR(clt)) {
		dev_dbg(s->dev, "no connection to %s: %ld\n", PSL_SNS_SERVICE,
			PTR_ERR(clt));
		return PSL_SNS_START_NO_SERVICE;
	}
	s->clt = clt;

	psl_sns_hdr_fill(&req.hdr, PSL_SNS_CMD_OPEN, sizeof(req));
	req.elem_cnt = cpu_to_le32(PSL_SNS_QUEUE_ELEMS);
	req.is_ap = cpu_to_le32(cfg->is_ap);
	strscpy(req.inst_name, PSL_SNS_SERVICE);
	strscpy(req.lq_name, PSL_SNS_SERVICE);
	req.e_sz = cpu_to_le32(cfg->e_sz);
	req.is_ddr = cfg->is_ddr;
	req.is_flick = cfg->flick;
	if (psl_sns_rpc(s, &req, sizeof(req), &rsp, sizeof(rsp))) {
		res = PSL_SNS_START_RPC;
		goto disconnect;
	}

	/* an empty queue name is how the service refuses a channel */
	if (!rsp.lq_name[0]) {
		res = PSL_SNS_START_NO_QUEUE_NAME;
		goto disconnect;
	}
	s->chl_id = le32_to_cpu(rsp.chl_id);
	client_id = le32_to_cpu(rsp.client_id);
	if (client_id >= 0) {
		s->client_id = client_id;
	} else if (cfg->strict_client_id) {
		res = PSL_SNS_START_CLIENT_ID;
		goto disconnect;
	} else {
		dev_warn(s->dev, "service returned client id %d\n", client_id);
	}
	if (!memchr(rsp.lq_name, '\0', sizeof(rsp.lq_name))) {
		dev_warn(s->dev, "queue name of the service is not terminated\n");
		res = PSL_SNS_START_NO_QUEUE_NAME;
		goto close_channel;
	}

	/* the service registered the queue before it replied */
	usleep_range(1000, 1200);
	lq = psl_sns_open_queue(s, rsp.lq_name);
	if (IS_ERR(lq)) {
		dev_dbg(s->dev, "queue %s: %ld\n", rsp.lq_name, PTR_ERR(lq));
		res = PSL_SNS_START_QUEUE;
		goto close_channel;
	}
	psl_litequeue_info(lq, &info);
	if (cfg->lq_e_sz && info.e_sz != cfg->lq_e_sz) {
		dev_warn(s->dev, "queue %s has %u-byte slots, expected %u\n",
			 rsp.lq_name, info.e_sz, cfg->lq_e_sz);
		psl_litequeue_close(lq);
		res = PSL_SNS_START_ELEM_SIZE;
		goto close_channel;
	}
	if (info.e_sz > cfg->lq_e_sz_max) {
		dev_warn(s->dev, "queue %s has %u-byte slots, at most %u fit\n",
			 rsp.lq_name, info.e_sz, cfg->lq_e_sz_max);
		psl_litequeue_close(lq);
		res = PSL_SNS_START_QUEUE;
		goto close_channel;
	}
	psl_sns_set_lq(s, lq);
	return PSL_SNS_START_OK;

close_channel:
	psl_sns_close_channel(s);
disconnect:
	psl_sns_disconnect(s);
	return res;
}
EXPORT_SYMBOL_GPL(psl_sns_session_start);

int psl_sns_session_config(struct psl_sns_session *s, u32 type, u64 rate,
			   const u32 p[4])
{
	struct psl_sns_config_req req = { };
	u8 rsp[PSL_SNS_CONFIG_RSP_SIZE];
	unsigned int i;

	if (!s->clt)
		return -ENOTCONN;
	psl_sns_hdr_fill(&req.hdr, PSL_SNS_CMD_CONFIG, sizeof(req));
	req.chl_id = cpu_to_le32(s->chl_id);
	req.type = cpu_to_le32(type);
	req.client_id = cpu_to_le32(s->client_id);
	req.rate = cpu_to_le64(rate);
	for (i = 0; i < ARRAY_SIZE(req.p); i++)
		req.p[i] = cpu_to_le32(p[i]);
	return psl_sns_rpc(s, &req, sizeof(req), rsp, sizeof(rsp));
}
EXPORT_SYMBOL_GPL(psl_sns_session_config);

void psl_sns_session_stop(struct psl_sns_session *s)
{
	static const u32 no_params[4];

	if (!s->clt)
		return;
	psl_sns_session_config(s, PSL_SNS_TYPE_ALL, 0, no_params);
	psl_sns_set_lq(s, NULL);
	psl_sns_close_channel(s);
	psl_sns_disconnect(s);
}
EXPORT_SYMBOL_GPL(psl_sns_session_stop);

void psl_sns_session_drop(struct psl_sns_session *s)
{
	psl_sns_set_lq(s, NULL);
	psl_sns_disconnect(s);
	s->chl_id = 0;
}
EXPORT_SYMBOL_GPL(psl_sns_session_drop);

int psl_sns_session_read(struct psl_sns_session *s, void *buf, size_t size)
{
	int ret = -ENOTCONN;

	mutex_lock(&s->data_lock);
	if (s->lq)
		ret = psl_litequeue_read(s->lq, buf, size);
	mutex_unlock(&s->data_lock);
	return ret;
}
EXPORT_SYMBOL_GPL(psl_sns_session_read);

/* ------------------------------------------------------------------ link */

static void psl_sns_link_down_work(struct work_struct *work)
{
	struct psl_sns_link *link = container_of(work, struct psl_sns_link,
						 down_work);

	link->ops->down(link->priv);
}

static void psl_sns_link_up_work(struct work_struct *work)
{
	struct psl_sns_link *link = container_of(to_delayed_work(work),
						 struct psl_sns_link, up_work);

	flush_work(&link->down_work);
	if (psl_sns_link_down(link))
		return;
	if (link->ops->up(link->priv) && ++link->tries < PSL_SNS_UP_TRIES)
		schedule_delayed_work(&link->up_work,
				      msecs_to_jiffies(PSL_SNS_UP_RETRY_MS));
}

/* LiteRPC notifier: only flags and work items, the callbacks run later */
static int psl_sns_link_event(struct notifier_block *nb, unsigned long ev,
			      void *data)
{
	struct psl_sns_link *link = container_of(nb, struct psl_sns_link, nb);

	if (strcmp(data, PSL_LITERPC_DOMAIN_A55))
		return NOTIFY_DONE;

	switch (ev) {
	case PSL_LITERPC_EVT_OFFLINE:
		WRITE_ONCE(link->down, true);
		cancel_delayed_work(&link->up_work);
		schedule_work(&link->down_work);
		break;
	case PSL_LITERPC_EVT_ONLINE:
		WRITE_ONCE(link->down, false);
		link->tries = 0;
		mod_delayed_work(system_wq, &link->up_work,
				 msecs_to_jiffies(PSL_SNS_UP_DELAY_MS));
		break;
	default:
		break;
	}
	return NOTIFY_OK;
}

int psl_sns_link_init(struct psl_sns_link *link,
		      const struct psl_sns_link_ops *ops, void *priv)
{
	link->ops = ops;
	link->priv = priv;
	link->tries = 0;
	link->down = false;
	INIT_WORK(&link->down_work, psl_sns_link_down_work);
	INIT_DELAYED_WORK(&link->up_work, psl_sns_link_up_work);
	link->nb.notifier_call = psl_sns_link_event;
	return psl_literpc_register_notifier(&link->nb);
}
EXPORT_SYMBOL_GPL(psl_sns_link_init);

void psl_sns_link_exit(struct psl_sns_link *link)
{
	psl_literpc_unregister_notifier(&link->nb);
	cancel_delayed_work_sync(&link->up_work);
	cancel_work_sync(&link->down_work);
}
EXPORT_SYMBOL_GPL(psl_sns_link_exit);
