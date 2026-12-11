// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_hdma_test - dmaengine test client for a remote DMA engine that moves
 * data between host memory and a linear memory of the device (dw-edma in a
 * PCIe endpoint, programmed by the host).
 *
 * Result format, parameters and scenario list: docs/b6-driver.md 1.
 *
 * debugfs psl_hdma_test/run takes one command "<op> [key=value ...]" and
 * returns when the run has finished; psl_hdma_test/result holds the lines
 * of the last run (also sent to the kernel log):
 *   hdma-test: RESULT tag= job= iter= dir= len= remote= seed= status= crc= verify=
 *   hdma-test: SUMMARY tag= total= ok= failed=
 *   hdma-test: INFO ...                    (not part of the stable output)
 * op: h2d (host memory -> device, DMA_MEM_TO_DEV), d2h (device -> host
 * memory, DMA_DEV_TO_MEM), loop (h2d, then d2h into a second buffer), mix
 * (even jobs h2d, odd jobs d2h).
 *
 * Every transfer requests a channel of the wanted direction, configures the
 * device address with dmaengine_slave_config(), maps the buffer with the
 * DMA device of the channel, submits one prep_slave_sg descriptor, waits
 * for its callback and releases the channel. When all channels are taken
 * the job waits for one. Buffers hold pat(seed, i) = ((seed + i) *
 * 0x9e3779b1) >> 24; the reported crc is the zlib CRC-32 of the buffer.
 * buf=frag builds the buffer from pairwise non-adjacent pages (one
 * scatterlist entry per page, whatever a mapping layer merges); off=<n>
 * (kmalloc only) puts the data n bytes into the allocation.
 *
 * A transfer that times out is terminated, but its buffer, mapping and
 * callback context are deliberately leaked and the module pins itself: the
 * engine or a late interrupt may still touch them.
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/atomic.h>
#include <linux/completion.h>
#include <linux/crc32.h>
#include <linux/debugfs.h>
#include <linux/dma-mapping.h>
#include <linux/dmaengine.h>
#include <linux/jiffies.h>
#include <linux/kthread.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/scatterlist.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/vmalloc.h>
#include <linux/wait.h>

#define PSL_HT_MAX_LEN		(16U << 20)
#define PSL_HT_MAX_KMALLOC	(4U << 20)
#define PSL_HT_MAX_JOBS		16
#define PSL_HT_MAX_COUNT	1024
#define PSL_HT_CHAN_WAIT_MS	5000
#define PSL_HT_CHAN_POLL_MS	50	/* upper bound of one wait round */
#define PSL_HT_FILL		0xa5	/* receive buffers before the transfer */
#define PSL_HT_TAG_CHARS \
	"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"

static char device[64];
module_param_string(device, device, sizeof(device), 0644);
MODULE_PARM_DESC(device,
		 "dev_name() of the dmaengine device to use (default: any DMA_SLAVE device)");

enum psl_ht_op { PSL_HT_H2D, PSL_HT_D2H, PSL_HT_LOOP, PSL_HT_MIX };

/* status of a transfer: 0 = ok, negative errno, or one of these */
#define PSL_HT_ABORTED	1
#define PSL_HT_TIMEOUT	2

/* verify result: byte offset of the first mismatch, or one of these */
#define PSL_HT_V_SKIP	(-1L)
#define PSL_HT_V_OK	(-2L)

struct psl_ht_req {
	enum psl_ht_op op;
	char tag[32];
	u32 len;
	u32 count;
	u32 jobs;
	int chan;		/* -1 = any, else index within the direction */
	bool vmalloc;
	bool frag;
	u32 seg;
	u32 off;		/* start of the data inside the allocation (kmalloc only) */
	u64 remote;
	u32 seed;
	bool verify;
	u32 timeout_ms;
};

struct psl_ht_res {
	bool valid;
	bool h2d;
	int status;
	u32 crc;
	long verify;
	u64 remote;
	u32 seed;
	unsigned int segs;	/* INFO only */
	unsigned int a64;	/* INFO only: buffer address modulo 64 */
	char chan[32];		/* INFO only */
};

struct psl_ht_job {
	const struct psl_ht_req *req;
	unsigned int idx;
	struct psl_ht_res *res;		/* count * 2 entries */
	struct task_struct *task;
	struct completion done;
};

struct psl_ht_cb {
	struct completion done;
	enum dmaengine_tx_result result;
};

struct psl_ht_want {
	enum dma_transfer_direction dir;
	int index;
	struct dma_chan *chan;
};

static DEFINE_MUTEX(psl_ht_run_lock);		/* one run at a time */
static DEFINE_MUTEX(psl_ht_out_lock);		/* psl_ht_out */
static DECLARE_WAIT_QUEUE_HEAD(psl_ht_chan_wq);	/* a channel was released */
static atomic_t psl_ht_chan_gen = ATOMIC_INIT(0);	/* bumped on every release */
static struct dentry *psl_ht_dir;
static char *psl_ht_out;
static size_t psl_ht_out_len, psl_ht_out_size;

static __printf(1, 2) void psl_ht_emit(const char *fmt, ...)
{
	va_list ap;
	int n;

	mutex_lock(&psl_ht_out_lock);
	if (psl_ht_out && psl_ht_out_len < psl_ht_out_size) {
		char *line = psl_ht_out + psl_ht_out_len;

		va_start(ap, fmt);
		n = vscnprintf(line, psl_ht_out_size - psl_ht_out_len, fmt, ap);
		va_end(ap);
		psl_ht_out_len += n;
		/* the line without its newline */
		pr_info("%.*s", n ? n - 1 : 0, line);
	}
	mutex_unlock(&psl_ht_out_lock);
}

static u8 psl_ht_pat(u32 seed, u32 i)
{
	return ((seed + i) * 0x9e3779b1U) >> 24;
}

static void psl_ht_fill(u8 *buf, u32 len, u32 seed)
{
	u32 i;

	for (i = 0; i < len; i++)
		buf[i] = psl_ht_pat(seed, i);
}

static long psl_ht_check(const u8 *buf, u32 len, u32 seed)
{
	u32 i;

	for (i = 0; i < len; i++)
		if (buf[i] != psl_ht_pat(seed, i))
			return i;
	return PSL_HT_V_OK;
}

static bool psl_ht_dir_match(struct dma_chan *chan,
			     enum dma_transfer_direction dir)
{
	struct dma_slave_caps caps;

	return !dma_get_slave_caps(chan, &caps) && (caps.directions & BIT(dir));
}

static bool psl_ht_filter(struct dma_chan *chan, void *param)
{
	struct psl_ht_want *want = param;
	struct dma_chan *c;
	int index = 0;

	if (device[0] && strcmp(dev_name(chan->device->dev), device))
		return false;
	if (!psl_ht_dir_match(chan, want->dir))
		return false;
	if (want->index < 0)
		return true;
	/* position among the channels of this direction */
	list_for_each_entry(c, &chan->device->channels, device_node) {
		if (c == chan)
			break;
		if (psl_ht_dir_match(c, want->dir))
			index++;
	}
	return index == want->index;
}

static bool psl_ht_try_chan(struct psl_ht_want *want)
{
	dma_cap_mask_t mask;

	dma_cap_zero(mask);
	dma_cap_set(DMA_SLAVE, mask);
	want->chan = dma_request_channel(mask, psl_ht_filter, want);
	return want->chan;
}

/*
 * A channel of the direction; waits while all of them are in use.
 *
 * dma_request_channel() takes a mutex, so it must not be the condition of
 * wait_event*(): that evaluates the condition with the task state already
 * set, and a debug kernel then reports "do not call blocking ops when
 * !TASK_RUNNING". Request the channel in TASK_RUNNING and wait for the
 * release counter to move instead.
 */
static struct dma_chan *psl_ht_get_chan(enum dma_transfer_direction dir,
					int index)
{
	struct psl_ht_want want = { .dir = dir, .index = index };
	unsigned long end = jiffies + msecs_to_jiffies(PSL_HT_CHAN_WAIT_MS);

	for (;;) {
		int gen = atomic_read(&psl_ht_chan_gen);

		if (psl_ht_try_chan(&want) || time_after_eq(jiffies, end))
			return want.chan;
		wait_event_timeout(psl_ht_chan_wq,
				   atomic_read(&psl_ht_chan_gen) != gen,
				   msecs_to_jiffies(PSL_HT_CHAN_POLL_MS));
	}
}

static void psl_ht_put_chan(struct dma_chan *chan)
{
	dma_release_channel(chan);
	atomic_inc(&psl_ht_chan_gen);
	wake_up_all(&psl_ht_chan_wq);
}

static void psl_ht_callback(void *param, const struct dmaengine_result *result)
{
	struct psl_ht_cb *cb = param;

	cb->result = result ? result->result : DMA_TRANS_NOERROR;
	complete(&cb->done);
}

/* buf=frag: pages that are pairwise non-adjacent, mapped with vmap() */
struct psl_ht_frag {
	struct page **all, **pages;
	unsigned int got, n;
	void *va;
};

static void psl_ht_frag_free(struct psl_ht_frag *f)
{
	unsigned int i;

	if (f->va)
		vunmap(f->va);
	for (i = 0; i < f->got; i++)
		__free_page(f->all[i]);
	kvfree(f->all);
	kvfree(f->pages);
	memset(f, 0, sizeof(*f));
}

static void *psl_ht_frag_alloc(struct psl_ht_frag *f, u32 len)
{
	unsigned int n = DIV_ROUND_UP(len, PAGE_SIZE), max = 4 * n + 16;

	f->all = kvcalloc(max, sizeof(*f->all), GFP_KERNEL);
	f->pages = kvcalloc(n, sizeof(*f->pages), GFP_KERNEL);
	while (f->all && f->pages && f->n < n && f->got < max) {
		struct page *p = alloc_page(GFP_KERNEL);
		long d;

		if (!p)
			break;
		f->all[f->got++] = p;
		d = f->n ? (long)page_to_pfn(p) -
			   (long)page_to_pfn(f->pages[f->n - 1]) : 0;
		if (!f->n || (d != 1 && d != -1))
			f->pages[f->n++] = p;
	}
	if (f->n == n)
		f->va = vmap(f->pages, n, VM_MAP, PAGE_KERNEL);
	if (!f->va)
		psl_ht_frag_free(f);
	return f->va;
}

static void *psl_ht_alloc(const struct psl_ht_req *req, struct psl_ht_frag *f)
{
	if (req->frag)
		return psl_ht_frag_alloc(f, req->len);
	if (req->vmalloc)
		return vmalloc(req->len);
	return kmalloc(req->len + req->off, GFP_KERNEL);
}

static void psl_ht_free(const struct psl_ht_req *req, void *buf,
			struct psl_ht_frag *f)
{
	if (req->frag)
		psl_ht_frag_free(f);
	else if (req->vmalloc)
		vfree(buf);
	else
		kfree(buf);
}

/*
 * kmalloc: one entry, or entries of req->seg bytes; vmalloc, frag: one entry
 * per page (arm64 has no cache aliasing: no flush_kernel_vmap_range() needed).
 */
static int psl_ht_sg(const struct psl_ht_req *req, void *buf,
		     struct sg_table *sgt)
{
	bool paged = req->vmalloc || req->frag;
	u32 step = paged ? PAGE_SIZE : (req->seg ? req->seg : req->len);
	struct scatterlist *sg;
	u32 off = 0;
	int ret, i;

	ret = sg_alloc_table(sgt, DIV_ROUND_UP(req->len, step), GFP_KERNEL);
	if (ret)
		return ret;
	for_each_sgtable_sg(sgt, sg, i) {
		u32 n = min(step, req->len - off);

		if (paged)
			sg_set_page(sg, vmalloc_to_page(buf + off), n, 0);
		else
			sg_set_buf(sg, buf + off, n);
		off += n;
	}
	return 0;
}

/* One transfer of buf; fills res (status, segs, chan). */
static void psl_ht_xfer(const struct psl_ht_req *req, bool h2d, void *buf,
			struct psl_ht_res *res)
{
	enum dma_transfer_direction dir = h2d ? DMA_MEM_TO_DEV : DMA_DEV_TO_MEM;
	enum dma_data_direction map_dir = h2d ? DMA_TO_DEVICE : DMA_FROM_DEVICE;
	struct dma_slave_config cfg = { .direction = dir };
	struct dma_async_tx_descriptor *tx;
	struct psl_ht_cb *cb = NULL;
	struct dma_chan *chan;
	struct sg_table sgt;
	dma_cookie_t cookie;
	int ret;

	chan = psl_ht_get_chan(dir, req->chan);
	if (!chan) {
		res->status = -EBUSY;
		return;
	}
	strscpy(res->chan, dma_chan_name(chan), sizeof(res->chan));

	if (h2d)
		cfg.dst_addr = res->remote;
	else
		cfg.src_addr = res->remote;
	ret = dmaengine_slave_config(chan, &cfg);
	if (ret)
		goto out_chan;

	ret = psl_ht_sg(req, buf, &sgt);
	if (ret)
		goto out_chan;
	ret = dma_map_sgtable(chan->device->dev, &sgt, map_dir, 0);
	if (ret)
		goto out_sg;
	res->segs = sgt.nents;

	cb = kzalloc(sizeof(*cb), GFP_KERNEL);
	if (!cb) {
		ret = -ENOMEM;
		goto out_unmap;
	}
	init_completion(&cb->done);

	tx = dmaengine_prep_slave_sg(chan, sgt.sgl, sgt.nents, dir,
				     DMA_PREP_INTERRUPT | DMA_CTRL_ACK);
	if (!tx) {
		ret = -EIO;
		goto out_unmap;
	}
	tx->callback_result = psl_ht_callback;
	tx->callback_param = cb;
	cookie = dmaengine_submit(tx);
	ret = dma_submit_error(cookie);
	if (ret)
		goto out_unmap;
	dma_async_issue_pending(chan);

	if (!wait_for_completion_timeout(&cb->done,
					 msecs_to_jiffies(req->timeout_ms))) {
		dmaengine_terminate_sync(chan);
		__module_get(THIS_MODULE);
		psl_ht_emit("hdma-test: INFO timeout on %s: buffer, mapping and context leaked, module pinned\n",
			    res->chan);

		res->status = PSL_HT_TIMEOUT;
		psl_ht_put_chan(chan);
		return;
	}
	ret = cb->result == DMA_TRANS_NOERROR ? 0 : PSL_HT_ABORTED;

out_unmap:
	dma_unmap_sgtable(chan->device->dev, &sgt, map_dir, 0);
out_sg:
	sg_free_table(&sgt);
out_chan:
	kfree(cb);
	psl_ht_put_chan(chan);
	res->status = ret;
}

/* One RESULT: allocate, (fill,) transfer, (check,) crc. */
static void psl_ht_one(const struct psl_ht_req *req, bool h2d,
		       struct psl_ht_res *res)
{
	struct psl_ht_frag frag = {};
	u8 *buf, *alloc;

	res->valid = true;
	res->h2d = h2d;
	res->verify = PSL_HT_V_SKIP;
	buf = psl_ht_alloc(req, &frag);
	if (!buf) {
		res->status = -ENOMEM;
		return;
	}
	alloc = buf;
	buf += req->off;	/* off: data that does not start the allocation */
	res->a64 = (unsigned long)buf % 64;
	if (h2d)
		psl_ht_fill(buf, req->len, res->seed);
	else
		memset(buf, PSL_HT_FILL, req->len);
	psl_ht_xfer(req, h2d, buf, res);
	if (res->status == PSL_HT_TIMEOUT)
		return;		/* the engine may still write to buf */
	if (!res->status) {
		res->crc = crc32_le(~0, buf, req->len) ^ ~0;
		if (!h2d && req->verify)
			res->verify = psl_ht_check(buf, req->len, res->seed);
	}
	psl_ht_free(req, alloc, &frag);
}

static int psl_ht_job_fn(void *data)
{
	struct psl_ht_job *job = data;
	const struct psl_ht_req *req = job->req;
	u64 remote = req->remote + (u64)job->idx * round_up(req->len, 0x1000);
	u32 i;

	for (i = 0; i < req->count; i++) {
		struct psl_ht_res *res = &job->res[2 * i];
		bool h2d = req->op == PSL_HT_H2D || req->op == PSL_HT_LOOP ||
			   (req->op == PSL_HT_MIX && !(job->idx & 1));

		res[0].remote = remote;
		res[0].seed = req->seed + (job->idx << 16) + i;
		psl_ht_one(req, h2d, &res[0]);
		if (req->op == PSL_HT_LOOP) {
			res[1].remote = res[0].remote;
			res[1].seed = res[0].seed;
			psl_ht_one(req, false, &res[1]);
		}
	}
	complete(&job->done);
	return 0;
}

static void psl_ht_report(const struct psl_ht_req *req, struct psl_ht_job *jobs)
{
	unsigned int total = 0, ok = 0, j, i;
	char st[24], vf[24];

	for (j = 0; j < req->jobs; j++) {
		for (i = 0; i < 2 * req->count; i++) {
			const struct psl_ht_res *r = &jobs[j].res[i];

			if (!r->valid)
				continue;
			if (!r->status)
				strscpy(st, "ok");
			else if (r->status == PSL_HT_ABORTED)
				strscpy(st, "aborted");
			else if (r->status == PSL_HT_TIMEOUT)
				strscpy(st, "timeout");
			else
				snprintf(st, sizeof(st), "error:%d", r->status);
			if (r->verify == PSL_HT_V_SKIP)
				strscpy(vf, "skip");
			else if (r->verify == PSL_HT_V_OK)
				strscpy(vf, "ok");
			else
				snprintf(vf, sizeof(vf), "fail@%ld", r->verify);
			psl_ht_emit("hdma-test: INFO tag=%s job=%u iter=%u dir=%s chan=%s segs=%u buf=%s a64=%u\n",
				    req->tag, j, i / 2, r->h2d ? "h2d" : "d2h",
				    r->chan[0] ? r->chan : "-", r->segs,
				    req->frag ? "frag" : req->vmalloc ? "vmalloc" : "kmalloc",
				    r->a64);
			psl_ht_emit("hdma-test: RESULT tag=%s job=%u iter=%u dir=%s len=%u remote=0x%llx seed=%u status=%s crc=0x%08x verify=%s\n",
				    req->tag, j, i / 2, r->h2d ? "h2d" : "d2h",
				    req->len, r->remote, r->seed, st, r->crc, vf);
			total++;
			if (!r->status && r->verify < 0)
				ok++;
		}
	}
	psl_ht_emit("hdma-test: SUMMARY tag=%s total=%u ok=%u failed=%u\n",
		    req->tag, total, ok, total - ok);
}

static int psl_ht_run(const struct psl_ht_req *req)
{
	struct psl_ht_job *jobs;
	unsigned int j, started = 0;
	size_t size;
	char *out;
	int ret = 0;

	jobs = kcalloc(req->jobs, sizeof(*jobs), GFP_KERNEL);
	if (!jobs)
		return -ENOMEM;
	/* per transfer: an INFO and a RESULT line of at most 256 bytes each */
	size = (size_t)req->jobs * req->count * 2 * 512 + 1024;
	out = kvmalloc(size, GFP_KERNEL);
	if (!out) {
		ret = -ENOMEM;
		goto out_jobs;
	}
	mutex_lock(&psl_ht_out_lock);
	kvfree(psl_ht_out);
	psl_ht_out = out;
	psl_ht_out_size = size;
	psl_ht_out_len = 0;
	mutex_unlock(&psl_ht_out_lock);

	for (j = 0; j < req->jobs; j++) {
		jobs[j].req = req;
		jobs[j].idx = j;
		init_completion(&jobs[j].done);
		jobs[j].res = kvcalloc(2 * req->count, sizeof(*jobs[j].res),
				       GFP_KERNEL);
		if (!jobs[j].res) {
			ret = -ENOMEM;
			goto out_res;
		}
	}
	for (j = 0; j < req->jobs; j++) {
		jobs[j].task = kthread_run(psl_ht_job_fn, &jobs[j],
					   "psl_hdma_test/%u", j);
		if (IS_ERR(jobs[j].task)) {
			ret = PTR_ERR(jobs[j].task);
			break;
		}
		started++;
	}
	for (j = 0; j < started; j++)
		wait_for_completion(&jobs[j].done);
	if (!ret)
		psl_ht_report(req, jobs);
out_res:
	for (j = 0; j < req->jobs; j++)
		kvfree(jobs[j].res);
out_jobs:
	kfree(jobs);
	return ret;
}

static int psl_ht_parse(char *cmd, struct psl_ht_req *req)
{
	static const char * const ops[] = { "h2d", "d2h", "loop", "mix" };
	char *tok, *val;
	u32 u = 0;
	int ret;

	*req = (struct psl_ht_req) {
		.tag = "-", .len = 4096, .count = 1, .jobs = 1, .chan = -1,
		.remote = 0x210b00000ULL, .seed = 1, .verify = true,
		.timeout_ms = 5000,
	};
	cmd = strim(cmd);
	tok = strsep(&cmd, " \t\n");
	ret = match_string(ops, ARRAY_SIZE(ops), tok);
	if (ret < 0)
		return -EINVAL;
	req->op = ret;

	while ((tok = strsep(&cmd, " \t\n"))) {
		if (!*tok)
			continue;
		val = strchr(tok, '=');
		if (!val)
			return -EINVAL;
		*val++ = '\0';
		ret = 0;
		if (!strcmp(tok, "tag")) {
			if (!*val || strlen(val) >= sizeof(req->tag) ||
			    strspn(val, PSL_HT_TAG_CHARS) != strlen(val))
				return -EINVAL;
			strscpy(req->tag, val);
		} else if (!strcmp(tok, "len")) {
			ret = kstrtou32(val, 0, &req->len);
		} else if (!strcmp(tok, "count")) {
			ret = kstrtou32(val, 0, &req->count);
		} else if (!strcmp(tok, "jobs")) {
			ret = kstrtou32(val, 0, &req->jobs);
		} else if (!strcmp(tok, "chan")) {
			if (!strcmp(val, "any"))
				req->chan = -1;
			else
				ret = kstrtoint(val, 0, &req->chan);
		} else if (!strcmp(tok, "buf")) {
			req->vmalloc = !strcmp(val, "vmalloc");
			req->frag = !strcmp(val, "frag");
			if (!req->vmalloc && !req->frag && strcmp(val, "kmalloc"))
				return -EINVAL;
		} else if (!strcmp(tok, "off")) {
			ret = kstrtou32(val, 0, &req->off);
		} else if (!strcmp(tok, "seg")) {
			ret = kstrtou32(val, 0, &req->seg);
		} else if (!strcmp(tok, "remote")) {
			ret = kstrtou64(val, 0, &req->remote);
		} else if (!strcmp(tok, "seed")) {
			ret = kstrtou32(val, 0, &req->seed);
		} else if (!strcmp(tok, "verify")) {
			ret = kstrtou32(val, 0, &u);
			req->verify = u;
		} else if (!strcmp(tok, "timeout")) {
			ret = kstrtou32(val, 0, &req->timeout_ms);
		} else {
			return -EINVAL;
		}
		if (ret)
			return ret;
	}
	if (!req->len || req->len > PSL_HT_MAX_LEN ||
	    (!req->vmalloc && !req->frag && req->len > PSL_HT_MAX_KMALLOC) ||
	    !req->count || req->count > PSL_HT_MAX_COUNT ||
	    !req->jobs || req->jobs > PSL_HT_MAX_JOBS ||
	    req->chan < -1 || (req->seg && (req->vmalloc || req->frag)) ||
	    (req->off && (req->vmalloc || req->frag)) || req->off > PAGE_SIZE ||
	    !req->timeout_ms)
		return -EINVAL;
	return 0;
}

static ssize_t psl_ht_run_write(struct file *file, const char __user *ubuf,
				size_t count, loff_t *ppos)
{
	struct psl_ht_req req;
	char *cmd;
	int ret;

	if (!count || count > 512)
		return -EINVAL;
	cmd = memdup_user_nul(ubuf, count);
	if (IS_ERR(cmd))
		return PTR_ERR(cmd);
	ret = psl_ht_parse(cmd, &req);
	kfree(cmd);
	if (ret)
		return ret;
	ret = mutex_lock_interruptible(&psl_ht_run_lock);
	if (ret)
		return ret;
	ret = psl_ht_run(&req);
	mutex_unlock(&psl_ht_run_lock);
	return ret ? ret : count;
}

static const struct file_operations psl_ht_run_fops = {
	.owner = THIS_MODULE,
	.open = simple_open,
	.write = psl_ht_run_write,
	.llseek = noop_llseek,
};

static int psl_ht_result_show(struct seq_file *m, void *unused)
{
	mutex_lock(&psl_ht_out_lock);
	if (psl_ht_out)
		seq_write(m, psl_ht_out, psl_ht_out_len);
	mutex_unlock(&psl_ht_out_lock);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_ht_result);

static int __init psl_ht_init(void)
{
	psl_ht_dir = debugfs_create_dir(KBUILD_MODNAME, NULL);
	debugfs_create_file("run", 0200, psl_ht_dir, NULL, &psl_ht_run_fops);
	debugfs_create_file("result", 0400, psl_ht_dir, NULL,
			    &psl_ht_result_fops);
	return 0;
}
module_init(psl_ht_init);

static void __exit psl_ht_exit(void)
{
	debugfs_remove_recursive(psl_ht_dir);
	kvfree(psl_ht_out);
}
module_exit(psl_ht_exit);

MODULE_DESCRIPTION("dmaengine test client for a remote (endpoint) DMA engine");
MODULE_LICENSE("GPL");
