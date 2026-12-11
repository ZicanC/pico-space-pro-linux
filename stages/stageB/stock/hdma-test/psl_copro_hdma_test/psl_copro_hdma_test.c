// SPDX-License-Identifier: GPL-2.0
/*
 * psl_copro_hdma_test - test client of the STOCK copro_hdma.ko (stage B6,
 * reference configuration a: stock kernel + stock modules on the vivian-ep
 * model). Calls the exported transfer API of the stock module with patterned
 * buffers and reports every result in a stable one-line format (dmesg and
 * debugfs), so that a host script can compare it with the model's transcript
 * and x-hdma-sum hooks (docs/b6-model.md).
 *
 * Interface knowledge: docs/b6-hdma-spec.md section 3.1 only (exported
 * names, direction values 1 = AP -> Vivian, 2 = Vivian -> AP, the field SET
 * of the configuration block). The spec gives no field offsets, so the
 * layout of the block is a set of module parameters; the defaults are the
 * layout that was found to work by calling the API on the model (see
 * docs/b6-model.md, "configuration block"). No vendor header is used.
 *
 * debugfs psl_copro_hdma_test/:
 *   state   read: copro_hdma_state()
 *   cmd     write one command per write():
 *     xfer <dir> <remote> <len> <seed> [k|v]
 *         one copro_hdma_send(). dir 1: the buffer holds pattern(seed) and
 *         goes to Vivian address <remote>; dir 2: the buffer is read from
 *         <remote> and compared with pattern(seed) (the model side is
 *         filled with "x-hdma-fill <remote> <len> <seed>" beforehand).
 *         k = kmalloc buffer (default), v = vmalloc buffer.
 *     seg <dir> <remote> <len> <seed> <n> [k|v]
 *         copro_hdma_prepare(), then n times copro_hdma_remote_addr_update()
 *         to <remote> + i * <len> and copro_hdma_run(), then
 *         copro_hdma_unprepare(). One result line per run (seed + i for
 *         dir 2).
 *     par <n> <dirs> <remote> <len> <seed> [k|v]
 *         n concurrent xfer in kernel threads; thread i uses <remote> +
 *         i * roundup(<len>, 0x10000), seed + i, and dir <dirs> (1 or 2) or
 *         alternating 1, 2, 1, ... for <dirs> = 3. Returns when all are done.
 *     raw send|prepare <size> [<off>:<width>:<value>]...
 *         layout probe: a zeroed block of <size> bytes with the given
 *         fields (value: number, or B = address of a 4 KiB kmalloc buffer
 *         holding pattern(1)); a prepare that succeeds is followed by run
 *         and unprepare.
 *   result  read: every result line so far (after a write to "run": the lines
 *           of that run only)
 *   run     write "<op> [key=value ...]": the COMMON interface of the B6
 *           differential test - same commands and same result lines as
 *           drivers/psl_hdma_test (docs/b6-driver.md 1.2 - 1.3,
 *           docs/b6-integration.md 2), so one payload drives the stock API
 *           here and dmaengine there:
 *             hdma-test: RESULT tag= job= iter= dir= len= remote= seed= status= crc= verify=
 *             hdma-test: SUMMARY tag= total= ok= failed=
 *             hdma-test: INFO ...        (not part of the stable output)
 *           op: h2d | d2h | loop | mix; keys tag len count jobs chan buf
 *           (kmalloc | vmalloc | frag) off remote seed verify; timeout is accepted
 *           and ignored (the stock wait is fixed), seg is not available (the
 *           stock module maps the buffer itself). status is "ok" for a return
 *           value of 0 and "error:<rc>" otherwise: the stock API has no other
 *           result.
 *
 * Result line (pattern byte i = (((i + seed) * 0x9e3779b1) mod 2^32) >> 24;
 * crc = CRC-32 as zlib, of the AP-side buffer after the call):
 *   psl_copro_hdma_test: id=<n> op=xfer|seg|par|raw dir=<d> remote=0x<..>
 *     len=0x<..> seed=<s> buf=k|v rc=<r> crc=0x<8 hex> exp=0x<8 hex> match=0|1
 */
#include <linux/completion.h>
#include <linux/crc32.h>
#include <linux/debugfs.h>
#include <linux/fs.h>
#include <linux/kernel.h>
#include <linux/kthread.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/delay.h>
#include <linux/jiffies.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/vmalloc.h>

#define DRV "psl_copro_hdma_test"

/* exports of the stock copro_hdma.ko (docs/b6-hdma-spec.md 3.1) */
extern int copro_hdma_state(void);
extern int copro_hdma_prepare(void *cfg);
extern int copro_hdma_remote_addr_update(int token, u64 remote_addr);
extern int copro_hdma_run(int token);
extern void copro_hdma_unprepare(int token);
extern int copro_hdma_send(void *cfg);

/* layout of the configuration block (negative offset = field not written) */
static unsigned int cfg_size = 64;
module_param(cfg_size, uint, 0644);
static int off_type;
module_param(off_type, int, 0644);
static int off_dir = 4;
module_param(off_dir, int, 0644);
static int off_buf = 8;
module_param(off_buf, int, 0644);
static int off_remote = 16;
module_param(off_remote, int, 0644);
static int off_len = 24;
module_param(off_len, int, 0644);
static int off_chan = 32;
module_param(off_chan, int, 0644);
static unsigned int w_type = 4, w_dir = 4, w_len = 8, w_chan = 1;
module_param(w_type, uint, 0644);
module_param(w_dir, uint, 0644);
module_param(w_len, uint, 0644);
module_param(w_chan, uint, 0644);
static unsigned int xfer_type;		/* value of the "type" field */
module_param(xfer_type, uint, 0644);
static unsigned int chan_pref = 0xff;	/* 0xff = any channel */
module_param(chan_pref, uint, 0644);

#define CFG_MAX		512
#define RESULT_MAX	(256 * 1024)
#define LEN_MAX		(32u << 20)

static struct dentry *ht_dir;
static DEFINE_MUTEX(ht_cmd_lock);
static DEFINE_MUTEX(ht_res_lock);
static char *ht_res;
static size_t ht_res_len;
static unsigned int ht_id;

static u8 ht_pattern(u32 seed, u32 i)
{
	return (u32)((i + seed) * 0x9e3779b1u) >> 24;
}

static void ht_fill(u8 *p, size_t len, u32 seed)
{
	size_t i;

	for (i = 0; i < len; i++)
		p[i] = ht_pattern(seed, i);
}

static u32 ht_crc(const u8 *p, size_t len)
{
	return crc32_le(~0u, p, len) ^ ~0u;
}

static u32 ht_pattern_crc(size_t len, u32 seed)
{
	u32 crc = ~0u;
	size_t i;

	for (i = 0; i < len; i++) {
		u8 b = ht_pattern(seed, i);

		crc = crc32_le(crc, &b, 1);
	}
	return crc ^ ~0u;
}

static bool ht_is_pattern(const u8 *p, size_t len, u32 seed)
{
	size_t i;

	for (i = 0; i < len; i++)
		if (p[i] != ht_pattern(seed, i))
			return false;
	return true;
}

static void ht_put(u8 *cfg, int off, unsigned int width, u64 val)
{
	if (off < 0 || width > 8 || off + width > CFG_MAX)
		return;
	memcpy(cfg + off, &val, width);		/* little endian (arm64) */
}

static void ht_cfg(u8 *cfg, u32 dir, void *buf, u64 remote, size_t len)
{
	memset(cfg, 0, CFG_MAX);
	ht_put(cfg, off_type, w_type, xfer_type);
	ht_put(cfg, off_dir, w_dir, dir);
	ht_put(cfg, off_buf, sizeof(void *), (unsigned long)buf);
	ht_put(cfg, off_remote, 8, remote);
	ht_put(cfg, off_len, w_len, len);
	ht_put(cfg, off_chan, w_chan, chan_pref);
}

static void ht_result(const char *op, u32 dir, u64 remote, size_t len,
		      u32 seed, char kind, int rc, const u8 *buf)
{
	u32 crc = buf ? ht_crc(buf, len) : 0;
	u32 exp = ht_pattern_crc(len, seed);
	bool match = buf && ht_is_pattern(buf, len, seed);
	unsigned int id;

	mutex_lock(&ht_res_lock);
	id = ++ht_id;
	if (ht_res && ht_res_len < RESULT_MAX - 256)
		ht_res_len += scnprintf(ht_res + ht_res_len,
					RESULT_MAX - ht_res_len,
					DRV ": id=%u op=%s dir=%u remote=0x%llx len=0x%zx seed=%u buf=%c rc=%d crc=0x%08x exp=0x%08x match=%d\n",
					id, op, dir, remote, len, seed, kind,
					rc, crc, exp, match);
	mutex_unlock(&ht_res_lock);
	pr_info(DRV ": id=%u op=%s dir=%u remote=0x%llx len=0x%zx seed=%u buf=%c rc=%d crc=0x%08x exp=0x%08x match=%d\n",
		id, op, dir, remote, len, seed, kind, rc, crc, exp, match);
}

static void *ht_alloc(size_t len, char kind)
{
	return kind == 'v' ? vzalloc(len) : kzalloc(len, GFP_KERNEL);
}

static void ht_free(void *p, char kind)
{
	if (kind == 'v')
		vfree(p);
	else
		kfree(p);
}

static int ht_xfer(const char *op, u32 dir, u64 remote, size_t len, u32 seed,
		   char kind)
{
	u8 *cfg, *buf;
	int rc;

	if (!len || len > LEN_MAX || (dir != 1 && dir != 2))
		return -EINVAL;
	cfg = kzalloc(CFG_MAX, GFP_KERNEL);
	buf = ht_alloc(len, kind);
	if (!cfg || !buf) {
		kfree(cfg);
		ht_free(buf, kind);
		return -ENOMEM;
	}
	if (dir == 1)
		ht_fill(buf, len, seed);
	ht_cfg(cfg, dir, buf, remote, len);
	rc = copro_hdma_send(cfg);
	ht_result(op, dir, remote, len, seed, kind, rc, buf);
	ht_free(buf, kind);
	kfree(cfg);
	return rc;
}

static int ht_seg(u32 dir, u64 remote, size_t len, u32 seed, unsigned int n,
		  char kind)
{
	u8 *cfg, *buf;
	unsigned int i;
	int token, rc = 0;

	if (!len || len > LEN_MAX || (dir != 1 && dir != 2) || !n || n > 4096)
		return -EINVAL;
	cfg = kzalloc(CFG_MAX, GFP_KERNEL);
	buf = ht_alloc(len, kind);
	if (!cfg || !buf) {
		kfree(cfg);
		ht_free(buf, kind);
		return -ENOMEM;
	}
	if (dir == 1)
		ht_fill(buf, len, seed);
	ht_cfg(cfg, dir, buf, remote, len);
	token = copro_hdma_prepare(cfg);
	if (token < 0) {
		ht_result("seg", dir, remote, len, seed, kind, token, NULL);
		rc = token;
		goto out;
	}
	for (i = 0; i < n; i++) {
		u64 r = remote + (u64)i * len;

		rc = copro_hdma_remote_addr_update(token, r);
		if (!rc)
			rc = copro_hdma_run(token);
		ht_result("seg", dir, r, len, dir == 1 ? seed : seed + i, kind,
			  rc, buf);
		if (rc)
			break;
	}
	copro_hdma_unprepare(token);
out:
	ht_free(buf, kind);
	kfree(cfg);
	return rc;
}

struct ht_job {
	u32 dir, seed;
	u64 remote;
	size_t len;
	char kind;
	int rc;
	struct completion done;
};

static int ht_par_fn(void *data)
{
	struct ht_job *j = data;

	j->rc = ht_xfer("par", j->dir, j->remote, j->len, j->seed, j->kind);
	complete(&j->done);
	return 0;
}

static int ht_par(unsigned int n, u32 dirs, u64 remote, size_t len, u32 seed,
		  char kind)
{
	struct ht_job *jobs;
	unsigned int i, started = 0;
	int rc = 0;

	if (!n || n > 16 || dirs < 1 || dirs > 3)
		return -EINVAL;
	jobs = kcalloc(n, sizeof(*jobs), GFP_KERNEL);
	if (!jobs)
		return -ENOMEM;
	for (i = 0; i < n; i++) {
		struct task_struct *t;

		jobs[i].dir = dirs == 3 ? 1 + (i & 1) : dirs;
		jobs[i].remote = remote + (u64)i * roundup(len, 0x10000);
		jobs[i].len = len;
		jobs[i].seed = seed + i;
		jobs[i].kind = kind;
		init_completion(&jobs[i].done);
		t = kthread_run(ht_par_fn, &jobs[i], DRV "/%u", i);
		if (IS_ERR(t)) {
			rc = PTR_ERR(t);
			break;
		}
		started++;
	}
	for (i = 0; i < started; i++) {
		wait_for_completion(&jobs[i].done);
		if (jobs[i].rc && !rc)
			rc = jobs[i].rc;
	}
	kfree(jobs);
	return rc;
}

/* ---- common interface: the commands and result lines of drivers/psl_hdma_test ---- */

#define HT_FILL		0xa5	/* receive buffers before the transfer */
#define HT_V_SKIP	(-1L)
#define HT_V_OK		(-2L)
#define HT_WAIT_MS	5000	/* channel wait, as in drivers/psl_hdma_test */

enum ht_op { HT_H2D, HT_D2H, HT_LOOP, HT_MIX };

struct ht_req {
	enum ht_op op;
	char tag[32];
	u32 len, count, jobs, seed, off;
	int chan;		/* -1 = any */
	char kind;		/* k, v or f (frag) */
	u64 remote;
	bool verify;
};

struct ht_res {
	bool valid, h2d;
	int status;
	unsigned int retries;
	unsigned int a64;		/* INFO only: buffer address modulo 64 */
	u32 crc, seed;
	long verify;
	u64 remote;
};

struct ht_cjob {
	const struct ht_req *req;
	unsigned int idx;
	struct ht_res *res;	/* count * 2 entries */
	struct completion done;
};

/*
 * buf=frag: pages that are pairwise non-adjacent, mapped with vmap(), so
 * that every page stays a scatterlist entry of its own whatever the mapping
 * code merges (1400 pages > 1364 elements of a list region = two chunks).
 */
struct ht_frag {
	struct page **all, **pages;
	unsigned int got, n;
	void *va;
};

static void ht_frag_free(struct ht_frag *f)
{
	unsigned int i;

	if (f->va)
		vunmap(f->va);
	for (i = 0; i < f->got; i++)
		__free_page(f->all[i]);
	kvfree(f->all);
	kvfree(f->pages);
}

static void *ht_frag_alloc(struct ht_frag *f, size_t len)
{
	unsigned int n = DIV_ROUND_UP(len, PAGE_SIZE), max = 4 * n + 16;

	memset(f, 0, sizeof(*f));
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
		ht_frag_free(f);
	return f->va;
}

static void ht_cone(const struct ht_req *req, bool h2d, struct ht_res *res)
{
	struct ht_frag frag;
	u8 *cfg, *buf, *alloc;

	res->valid = true;
	res->h2d = h2d;
	res->verify = HT_V_SKIP;
	cfg = kzalloc(CFG_MAX, GFP_KERNEL);
	alloc = req->kind == 'f' ? ht_frag_alloc(&frag, req->len) :
				   ht_alloc(req->len + req->off, req->kind);
	if (!cfg || !alloc) {
		res->status = -ENOMEM;
		goto out;
	}
	buf = alloc + req->off;	/* off: data that does not start the allocation */
	res->a64 = (unsigned long)buf % 64;
	if (h2d)
		ht_fill(buf, req->len, res->seed);
	else
		memset(buf, HT_FILL, req->len);
	ht_cfg(cfg, h2d ? 1 : 2, buf, res->remote, req->len);
	if (req->chan >= 0)
		ht_put(cfg, off_chan, w_chan, req->chan);
	/*
	 * The stock API has no queueing: when every channel of the direction
	 * is busy it fails right away with -EIO ("failed to get [n] channel"),
	 * while a dmaengine client is put on a wait queue. Wait here as the
	 * dmaengine client does (same budget, same guest time) so that a
	 * comparison of the two clients is about the engine, not about who
	 * waits; the number of retries is reported in the INFO line only.
	 * Only -EIO is retried: every other error (a stalled link, a channel
	 * that a lost completion left behind) is reported as it is.
	 */
	res->status = copro_hdma_send(cfg);
	if (res->status == -EIO) {	/* every channel of the direction is busy */
		unsigned long end = jiffies + msecs_to_jiffies(HT_WAIT_MS);

		while (res->status == -EIO && time_before(jiffies, end)) {
			usleep_range(1000, 2000);
			res->retries++;
			res->status = copro_hdma_send(cfg);
		}
	}
	if (!res->status) {
		res->crc = ht_crc(buf, req->len);
		if (!h2d && req->verify) {
			size_t i;

			res->verify = HT_V_OK;
			for (i = 0; i < req->len; i++)
				if (buf[i] != ht_pattern(res->seed, i)) {
					res->verify = i;
					break;
				}
		}
	}
out:
	if (alloc && req->kind == 'f')
		ht_frag_free(&frag);
	else
		ht_free(alloc, req->kind);
	kfree(cfg);
}

static int ht_cjob_fn(void *data)
{
	struct ht_cjob *job = data;
	const struct ht_req *req = job->req;
	u64 remote = req->remote + (u64)job->idx * round_up(req->len, 0x1000);
	u32 i;

	for (i = 0; i < req->count; i++) {
		struct ht_res *res = &job->res[2 * i];
		bool h2d = req->op == HT_H2D || req->op == HT_LOOP ||
			   (req->op == HT_MIX && !(job->idx & 1));

		res[0].remote = remote;
		res[0].seed = req->seed + (job->idx << 16) + i;
		ht_cone(req, h2d, &res[0]);
		if (req->op == HT_LOOP) {
			res[1].remote = res[0].remote;
			res[1].seed = res[0].seed;
			ht_cone(req, false, &res[1]);
		}
	}
	complete(&job->done);
	return 0;
}

static __printf(1, 2) void ht_emit(const char *fmt, ...)
{
	va_list ap;
	int n;

	mutex_lock(&ht_res_lock);
	if (ht_res && ht_res_len < RESULT_MAX - 512) {
		char *line = ht_res + ht_res_len;

		va_start(ap, fmt);
		n = vscnprintf(line, RESULT_MAX - ht_res_len, fmt, ap);
		va_end(ap);
		ht_res_len += n;
		pr_info(DRV ": %.*s", n ? n - 1 : 0, line);
	}
	mutex_unlock(&ht_res_lock);
}

static void ht_report(const struct ht_req *req, struct ht_cjob *jobs)
{
	static const char * const kinds[] = { "kmalloc", "vmalloc", "frag" };
	const char *kind = kinds[req->kind == 'v' ? 1 : req->kind == 'f' ? 2 : 0];
	unsigned int total = 0, ok = 0, j, i;
	char st[24], vf[24];

	for (j = 0; j < req->jobs; j++) {
		for (i = 0; i < 2 * req->count; i++) {
			const struct ht_res *r = &jobs[j].res[i];

			if (!r->valid)
				continue;
			if (!r->status)
				strscpy(st, "ok", sizeof(st));
			else
				snprintf(st, sizeof(st), "error:%d", r->status);
			if (r->verify == HT_V_SKIP)
				strscpy(vf, "skip", sizeof(vf));
			else if (r->verify == HT_V_OK)
				strscpy(vf, "ok", sizeof(vf));
			else
				snprintf(vf, sizeof(vf), "fail@%ld", r->verify);
			ht_emit("hdma-test: INFO tag=%s job=%u iter=%u dir=%s chan=- segs=0 buf=%s a64=%u retries=%u\n",
				req->tag, j, i / 2, r->h2d ? "h2d" : "d2h", kind,
				r->a64, r->retries);
			ht_emit("hdma-test: RESULT tag=%s job=%u iter=%u dir=%s len=%u remote=0x%llx seed=%u status=%s crc=0x%08x verify=%s\n",
				req->tag, j, i / 2, r->h2d ? "h2d" : "d2h",
				req->len, r->remote, r->seed, st, r->crc, vf);
			total++;
			if (!r->status && r->verify < 0)
				ok++;
		}
	}
	ht_emit("hdma-test: SUMMARY tag=%s total=%u ok=%u failed=%u\n",
		req->tag, total, ok, total - ok);
}

static int ht_crun(const struct ht_req *req)
{
	struct ht_cjob *jobs;
	unsigned int j, started = 0;
	int ret = 0;

	jobs = kcalloc(req->jobs, sizeof(*jobs), GFP_KERNEL);
	if (!jobs)
		return -ENOMEM;
	mutex_lock(&ht_res_lock);
	ht_res_len = 0;
	mutex_unlock(&ht_res_lock);
	for (j = 0; j < req->jobs; j++) {
		jobs[j].req = req;
		jobs[j].idx = j;
		init_completion(&jobs[j].done);
		jobs[j].res = kvcalloc(2 * req->count, sizeof(*jobs[j].res),
				       GFP_KERNEL);
		if (!jobs[j].res) {
			ret = -ENOMEM;
			goto out;
		}
	}
	for (j = 0; j < req->jobs; j++) {
		struct task_struct *t = kthread_run(ht_cjob_fn, &jobs[j],
						    DRV "/%u", j);

		if (IS_ERR(t)) {
			ret = PTR_ERR(t);
			break;
		}
		started++;
	}
	for (j = 0; j < started; j++)
		wait_for_completion(&jobs[j].done);
	if (!ret)
		ht_report(req, jobs);
out:
	for (j = 0; j < req->jobs; j++)
		kvfree(jobs[j].res);
	kfree(jobs);
	return ret;
}

static int ht_cparse(char *cmd, struct ht_req *req)
{
	static const char * const ops[] = { "h2d", "d2h", "loop", "mix" };
	char *tok, *val;
	u32 u;
	int ret;

	*req = (struct ht_req) {
		.tag = "-", .len = 4096, .count = 1, .jobs = 1, .chan = -1,
		.kind = 'k', .remote = 0x210b00000ULL, .seed = 1, .verify = true,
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
			if (!*val || strlen(val) >= sizeof(req->tag))
				return -EINVAL;
			strscpy(req->tag, val, sizeof(req->tag));
		} else if (!strcmp(tok, "len")) {
			ret = kstrtou32(val, 0, &req->len);
		} else if (!strcmp(tok, "count")) {
			ret = kstrtou32(val, 0, &req->count);
		} else if (!strcmp(tok, "jobs")) {
			ret = kstrtou32(val, 0, &req->jobs);
		} else if (!strcmp(tok, "chan")) {
			if (strcmp(val, "any"))
				ret = kstrtoint(val, 0, &req->chan);
		} else if (!strcmp(tok, "buf")) {
			if (strcmp(val, "kmalloc") && strcmp(val, "vmalloc") &&
			    strcmp(val, "frag"))
				return -EINVAL;
			req->kind = val[0];
		} else if (!strcmp(tok, "off")) {
			ret = kstrtou32(val, 0, &req->off);
		} else if (!strcmp(tok, "remote")) {
			ret = kstrtou64(val, 0, &req->remote);
		} else if (!strcmp(tok, "seed")) {
			ret = kstrtou32(val, 0, &req->seed);
		} else if (!strcmp(tok, "verify")) {
			ret = kstrtou32(val, 0, &u);
			req->verify = u;
		} else if (!strcmp(tok, "timeout")) {
			ret = kstrtou32(val, 0, &u);	/* fixed in the stock module */
		} else {
			return -EINVAL;
		}
		if (ret)
			return ret;
	}
	if (!req->len || req->len > LEN_MAX ||
	    (req->kind == 'k' && req->len > (4u << 20)) ||
	    !req->count || req->count > 1024 || !req->jobs || req->jobs > 16 ||
	    req->chan < -1 || req->chan > 0xfe ||
	    (req->off && req->kind != 'k') || req->off > PAGE_SIZE)
		return -EINVAL;
	return 0;
}

static ssize_t run_write(struct file *file, const char __user *ubuf,
			 size_t count, loff_t *ppos)
{
	struct ht_req req;
	char line[512];
	int ret;

	if (!count || count >= sizeof(line))
		return -EINVAL;
	if (copy_from_user(line, ubuf, count))
		return -EFAULT;
	line[count] = 0;
	ret = ht_cparse(line, &req);
	if (ret)
		return ret;
	mutex_lock(&ht_cmd_lock);
	ret = ht_crun(&req);
	mutex_unlock(&ht_cmd_lock);
	return ret ? ret : count;
}

/* raw send|prepare <size> [<off>:<width>:<value>]... */
static int ht_raw(char *args)
{
	u8 *cfg, *buf;
	char *tok, *api;
	unsigned int size;
	int rc;

	api = strsep(&args, " ");
	tok = strsep(&args, " ");
	if (!api || !tok || kstrtouint(tok, 0, &size) || !size || size > CFG_MAX)
		return -EINVAL;
	cfg = kzalloc(CFG_MAX, GFP_KERNEL);
	buf = kzalloc(PAGE_SIZE, GFP_KERNEL);
	if (!cfg || !buf) {
		rc = -ENOMEM;
		goto out;
	}
	ht_fill(buf, PAGE_SIZE, 1);
	while ((tok = strsep(&args, " ")) != NULL) {
		unsigned int off, width;
		char val[32];
		u64 v;

		if (!*tok)
			continue;
		if (sscanf(tok, "%i:%u:%31s", &off, &width, val) != 3 ||
		    width > 8 || off + width > size) {
			rc = -EINVAL;
			goto out;
		}
		if (!strcmp(val, "B")) {
			v = (unsigned long)buf;
		} else if (kstrtoull(val, 0, &v)) {
			rc = -EINVAL;
			goto out;
		}
		memcpy(cfg + off, &v, width);
	}
	if (!strcmp(api, "send")) {
		rc = copro_hdma_send(cfg);
	} else if (!strcmp(api, "prepare")) {
		rc = copro_hdma_prepare(cfg);
		if (rc >= 0) {
			int token = rc;

			rc = copro_hdma_run(token);
			copro_hdma_unprepare(token);
		}
	} else {
		rc = -EINVAL;
		goto out;
	}
	ht_result("raw", 0, 0, PAGE_SIZE, 1, 'k', rc, buf);
out:
	kfree(buf);
	kfree(cfg);
	return rc;
}

static ssize_t cmd_write(struct file *file, const char __user *ubuf,
			 size_t count, loff_t *ppos)
{
	unsigned long long remote;
	unsigned int dir, seed, n;
	unsigned long len;
	char line[512], kind = 'k';
	char *s;
	int rc;

	if (!count || count >= sizeof(line))
		return -EINVAL;
	if (copy_from_user(line, ubuf, count))
		return -EFAULT;
	line[count] = 0;
	s = strim(line);

	mutex_lock(&ht_cmd_lock);
	if (!strncmp(s, "raw ", 4)) {
		rc = ht_raw(s + 4);
	} else if (sscanf(s, "xfer %u %lli %li %u %c", &dir, &remote, &len,
			  &seed, &kind) >= 4) {
		rc = ht_xfer("xfer", dir, remote, len, seed,
			     kind == 'v' ? 'v' : 'k');
	} else if (sscanf(s, "seg %u %lli %li %u %u %c", &dir, &remote, &len,
			  &seed, &n, &kind) >= 5) {
		rc = ht_seg(dir, remote, len, seed, n, kind == 'v' ? 'v' : 'k');
	} else if (sscanf(s, "par %u %u %lli %li %u %c", &n, &dir, &remote,
			  &len, &seed, &kind) >= 5) {
		rc = ht_par(n, dir, remote, len, seed, kind == 'v' ? 'v' : 'k');
	} else {
		rc = -EINVAL;
	}
	mutex_unlock(&ht_cmd_lock);
	/* the transfer result is in the result line; only usage errors fail */
	return rc == -EINVAL || rc == -ENOMEM ? rc : count;
}

static ssize_t result_read(struct file *file, char __user *ubuf, size_t count,
			   loff_t *ppos)
{
	ssize_t r;

	mutex_lock(&ht_res_lock);
	r = simple_read_from_buffer(ubuf, count, ppos, ht_res, ht_res_len);
	mutex_unlock(&ht_res_lock);
	return r;
}

static ssize_t state_read(struct file *file, char __user *ubuf, size_t count,
			  loff_t *ppos)
{
	char s[16];
	int n = scnprintf(s, sizeof(s), "%d\n", copro_hdma_state());

	return simple_read_from_buffer(ubuf, count, ppos, s, n);
}

static const struct file_operations cmd_fops = {
	.owner = THIS_MODULE,
	.write = cmd_write,
};

static const struct file_operations run_fops = {
	.owner = THIS_MODULE,
	.write = run_write,
};

static const struct file_operations result_fops = {
	.owner = THIS_MODULE,
	.read = result_read,
	.llseek = default_llseek,
};

static const struct file_operations state_fops = {
	.owner = THIS_MODULE,
	.read = state_read,
	.llseek = default_llseek,
};

static int __init ht_init(void)
{
	ht_res = vzalloc(RESULT_MAX);
	if (!ht_res)
		return -ENOMEM;
	ht_dir = debugfs_create_dir(DRV, NULL);
	debugfs_create_file("cmd", 0200, ht_dir, NULL, &cmd_fops);
	debugfs_create_file("run", 0200, ht_dir, NULL, &run_fops);
	debugfs_create_file("result", 0400, ht_dir, NULL, &result_fops);
	debugfs_create_file("state", 0400, ht_dir, NULL, &state_fops);
	pr_info(DRV ": ready, copro_hdma_state=%d, block %u bytes: type@%d dir@%d buf@%d remote@%d len@%d/%u chan@%d\n",
		copro_hdma_state(), cfg_size, off_type, off_dir, off_buf,
		off_remote, off_len, w_len, off_chan);
	return 0;
}

static void __exit ht_exit(void)
{
	debugfs_remove(ht_dir);
	vfree(ht_res);
}

module_init(ht_init);
module_exit(ht_exit);
MODULE_DESCRIPTION("Test client of the stock copro_hdma transfer API (stage B6)");
MODULE_LICENSE("GPL");
