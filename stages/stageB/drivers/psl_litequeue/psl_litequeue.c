// SPDX-License-Identifier: GPL-2.0
/*
 * psl_litequeue - B5: LiteQueue character device /dev/lq, compatible with
 * the user-space ABI of the stock driver (lite_queue.so, pico-copro).
 *
 * Specification (clean room): docs/driver-plan.md 7.1 and 7.2;
 * docs/p0-dep-literpc-litequeue.md part II sections 5-9 and (C) LiteQueue
 * 1-10; docs/device-spec.md 3.3 (reference iATU windows) and 13.
 * Interfaces: include/psl_vivian.h (B1), include/psl_liteipc.h (B2b).
 *
 * Object model
 *  - One module-level core (struct psl_lq_core lq): state page, current
 *    COPRO / AP instance, misc device, debugfs. It exists from module init
 *    to module exit, so the state page is one physical page for the whole
 *    module lifetime and old mappings of it stay valid across auxiliary
 *    unbind / bind and link cycles.
 *  - One instance per bound psl_vivian.lq auxiliary device (struct
 *    psl_lq_inst): B1 and lite_ipc handles, stall notifier, online work.
 *    One instance at a time (the stock driver is a singleton as well).
 *  - The file operations reach per-instance data only through the core,
 *    under lq.lock; after offline they find empty tables (OPEN -1,
 *    CLOSE / DESTROY -EINVAL, queue mmap -EINVAL).
 *
 * Online (a work item): COPRO table (B1 region 19) -> misc_register("lq")
 * -> state page {0,1,0,0}, then the AP instance (16 MiB DMA buffer +
 * lite_ipc command 0x22231308, 51 attempts of 1.5 s, driver-plan 7.1),
 * whose table is published when Vivian accepted it. /dev/lq therefore
 * exists before the memory-mode handshake (the domain-2 command waits for
 * it, driver-plan 4.2), as in configuration (a), where it exists well
 * before /dev/literpc_ctrl0. Without a reply the driver stays online with
 * the COPRO table only.
 * Offline (debugfs "offline", auxiliary remove): online = 0,
 * misc_deregister, wait <= 10 s for the user count, hide the tables, close
 * the lite_ipc context (a pending command is aborted first).
 * AP buffer: reference counted by the core and by every user mapping of an
 * AP queue, so a mapping never points at freed memory. It is kept across
 * offline/online and auxiliary unbind/bind of the same PCI device and
 * reused (cleared) for the next AP instance: Vivian is never left with the
 * address of freed memory while the link is up. It is released when the
 * PCI device goes (B1 frees it after MSI and bus mastering are off), when
 * the next instance belongs to another PCI device, or at module exit; a
 * buffer still mapped then is freed at the last munmap through B1's DMA
 * context (same device, same reserved pool).
 *
 * In-kernel reader API for other psl modules (stage B8,
 * include/psl_litequeue.h, docs/b8-driver.md section 3): psl_litequeue_open()
 * / _info() / _read() / _close(). A handle is only a cursor: every read
 * checks under lq.lock that the instance it was opened on is still the
 * published one, so it never touches a BAR mapping or an AP buffer that is
 * gone. These functions only ever try lq.lock (their callers hold locks
 * that nest the other way round, see psl_lq_klock()). None of it runs
 * unless another module calls it.
 *
 * Not reproduced: the stock lq_* kernel symbols (their users are stock
 * modules), runtime PM beyond a get/put around every ioctl and queue mmap
 * (P3 scope), the "suspended" word (+0) is only cleared at online.
 */
#include <linux/auxiliary_bus.h>
#include <linux/bitmap.h>
#include <linux/completion.h>
#include <linux/debugfs.h>
#include <linux/delay.h>
#include <linux/dma-mapping.h>
#include <linux/fs.h>
#include <linux/gfp.h>
#include <linux/io.h>
#include <linux/kstrtox.h>
#include <linux/kref.h>
#include <linux/miscdevice.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/notifier.h>
#include <linux/pci.h>
#include <linux/pm_runtime.h>
#include <linux/seq_file.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"
#include "psl_liteipc.h"
#include "psl_litequeue.h"

#define PSL_LQ_NAME_LEN		32
#define PSL_LQ_ENTRIES		128		/* per table, COPRO and AP */
#define PSL_LQ_MAX_MAP		(2 * PSL_LQ_ENTRIES)
#define PSL_LQ_AP_BUF_SIZE	SZ_16M
#define PSL_LQ_AP_TYPE		0
#define PSL_LQ_STATE_PGOFF	0x12345UL	/* mmap byte offset 0x12345000 */
#define PSL_LQ_MAP_SHIFT	12		/* OPEN returns map << 12 */

/* ioctl commands, compared as plain numbers like the stock driver */
#define PSL_LQ_IOC_CREATE	_IO('l', 1)
#define PSL_LQ_IOC_OPEN		_IO('l', 2)
#define PSL_LQ_IOC_DESTROY	_IO('l', 3)
#define PSL_LQ_IOC_CLOSE	_IO('l', 4)
#define PSL_LQ_IOC_WAKEUP	_IO('l', 5)
static_assert(PSL_LQ_IOC_CREATE == 0x6c01 && PSL_LQ_IOC_WAKEUP == 0x6c05);

/* AP instance command (driver-plan 7.1) */
#define PSL_LQ_CMD_TRIES	51
#define PSL_LQ_CMD_WAIT_MS	1500
#define PSL_LQ_CMD_RESEND_MS	500
#define PSL_LQ_CMD_SEND_TOUT_MS	1000
#define PSL_LQ_REQ_WORDS	5
#define PSL_LQ_MSG_TYPE_REPLY	1
#define PSL_LQ_RESULT_OK	1

/* offline: wait for the user count, about 10 s in 20 ms steps (driver-plan 7.2) */
#define PSL_LQ_DRAIN_TRIES	499
#define PSL_LQ_DRAIN_STEP_MS	20

/* test_hooks: RAM window standing in for region 19 (V:0x2_13c0_0000) */
#define PSL_LQ_FAKE_VA		0x213c00000ULL
#define PSL_LQ_FAKE_SIZE	SZ_256K

/* State page words (u32). Kernel writes are followed by smp_wmb(). */
enum {
	PSL_LQ_ST_SUSPENDED,	/* +0x0 */
	PSL_LQ_ST_ONLINE,	/* +0x4 */
	PSL_LQ_ST_STALL,	/* +0x8 */
	PSL_LQ_ST_USERS,	/* +0xc, maintained by user space */
};

/* ioctl argument (host byte order) */
struct psl_lq_info {
	char name[PSL_LQ_NAME_LEN];
	u32 e_sz;
	u32 e_cnt;
	u64 addr;
};

/* Table entry in shared memory, written by Vivian (little endian). */
struct psl_lq_entry {
	char name[PSL_LQ_NAME_LEN];
	__le32 e_sz;
	__le32 e_cnt;
	__le64 addr;
};
static_assert(sizeof(struct psl_lq_info) == 48);
static_assert(sizeof(struct psl_lq_entry) == 48);
#define PSL_LQ_TBL_BYTES	(PSL_LQ_ENTRIES * sizeof(struct psl_lq_entry))

/* AP instance buffer; references: the core (lq.ap) + one per user mapping. */
struct psl_lq_apbuf {
	struct kref ref;
	struct psl_vivian_dctx *dctx;	/* B1 DMA context (device + reserved pool) */
	void *cpu;
	dma_addr_t dma;
	size_t size;
	bool visible;			/* address sent to Vivian */
};

struct psl_lq_inst {
	struct auxiliary_device *adev;
	struct psl_vivian *v;
	struct psl_liteipc *li;
	struct psl_liteipc_ctx *ctx;	/* open while the AP instance exists */
	struct notifier_block nb;
	struct work_struct online_work;
	bool stopping;			/* offline requested: abort the online work */
	bool first_online;		/* the online after probe (link up) not done yet */
	spinlock_t cmd_lock;
	bool cmd_pending;
	u32 cmd_resp;			/* word 4 of the accepted reply */
	struct completion cmd_done;
};

struct psl_lq_core {
	struct mutex state_lock;	/* online/offline transitions, probe, remove */
	struct mutex lock;		/* tables, instance pointers, misc device */
	spinlock_t vlock;		/* inst, for the lockless stall check */
	u32 *state;			/* state page */
	struct page *state_page;
	struct psl_lq_inst *inst;	/* bound instance or NULL */
	bool online;
	void __iomem *copro_tbl;
	unsigned int copro_cnt;
	bool copro_fake;		/* copro_tbl is the test_hooks RAM window */
	struct psl_lq_apbuf *ap;	/* AP buffer, kept across offline (core reference) */
	unsigned int ap_cnt;		/* 0 = AP table not published */
	DECLARE_BITMAP(used, PSL_LQ_MAX_MAP);	/* "in use", debugfs only */
	struct miscdevice misc;
	struct dentry *dbg;
	struct dentry *dbg_link;	/* copro_litequeue -> psl_litequeue */
	void *fake;			/* test_hooks RAM window */
	unsigned int cmd_attempts;	/* last online: AP command attempts */
	int cmd_result;			/* ... and their result */
	bool ap_retry;			/* online without AP instance for lack of DMA memory */
};

static bool test_hooks;
module_param(test_hooks, bool, 0444);
MODULE_PARM_DESC(test_hooks,
		 "TEST ONLY: RAM stand-in for region 19 when B1 has none, debugfs test_copro/test_ap");

static const struct file_operations psl_lq_fops;

static struct psl_lq_core lq = {
	.state_lock = __MUTEX_INITIALIZER(lq.state_lock),
	.lock = __MUTEX_INITIALIZER(lq.lock),
	.vlock = __SPIN_LOCK_UNLOCKED(lq.vlock),
	.misc = {
		.minor = MISC_DYNAMIC_MINOR,
		.name = "lq",
		.fops = &psl_lq_fops,
	},
};

/* ----------------------------------------------------------- state page */

static void psl_lq_state_set(unsigned int word, u32 val)
{
	WRITE_ONCE(lq.state[word], val);
	smp_wmb();	/* user space polls the page without locks */
}

static u32 psl_lq_state_get(unsigned int word)
{
	return READ_ONCE(lq.state[word]);
}

/* ---------------------------------------------------------- AP buffer */

static void psl_lq_retry_ap(void);

static void psl_lq_apbuf_release(struct kref *ref)
{
	struct psl_lq_apbuf *ap = container_of(ref, struct psl_lq_apbuf, ref);

	psl_vivian_dctx_free(ap->dctx, ap->size, ap->cpu, ap->dma, ap->visible);
	psl_vivian_dctx_put(ap->dctx);
	kfree(ap);
	/* a binding that went online without AP instance (DMA memory held by this one) */
	psl_lq_retry_ap();
}

static void psl_lq_apbuf_put(struct psl_lq_apbuf *ap)
{
	kref_put(&ap->ref, psl_lq_apbuf_release);
}

static struct psl_lq_apbuf *psl_lq_apbuf_alloc(struct psl_vivian *v)
{
	struct psl_lq_apbuf *ap;
	struct device *dev;

	ap = kzalloc(sizeof(*ap), GFP_KERNEL);
	if (!ap)
		return NULL;
	ap->size = PSL_LQ_AP_BUF_SIZE;
	ap->dctx = psl_vivian_dctx_get(v);
	dev = psl_vivian_dctx_dev(ap->dctx);
	/*
	 * A buffer an earlier load of this module left with B1 (Vivian still
	 * knew its address), else B1's DMA device. 16 MiB contiguous needs CMA
	 * (cma=64M without a DT memory-region); a failure only costs the AP
	 * instance.
	 */
	ap->cpu = psl_vivian_dctx_reclaim(ap->dctx, ap->size, &ap->dma);
	if (ap->cpu)
		memset(ap->cpu, 0, ap->size);
	else
		ap->cpu = dma_alloc_attrs(dev, ap->size, &ap->dma,
					  GFP_KERNEL | __GFP_NOWARN, 0);
	if (!ap->cpu) {
		dev_warn(dev, "no 16 MiB DMA buffer for the LiteQueue AP instance (CMA too small?)\n");
		psl_vivian_dctx_put(ap->dctx);
		kfree(ap);
		return NULL;
	}
	kref_init(&ap->ref);
	return ap;
}

static void psl_lq_ap_vm_open(struct vm_area_struct *vma)
{
	struct psl_lq_apbuf *ap = vma->vm_private_data;

	kref_get(&ap->ref);
}

static void psl_lq_ap_vm_close(struct vm_area_struct *vma)
{
	psl_lq_apbuf_put(vma->vm_private_data);
}

static const struct vm_operations_struct psl_lq_ap_vm_ops = {
	.open = psl_lq_ap_vm_open,
	.close = psl_lq_ap_vm_close,
};

/* ---------------------------------------------------------------- tables */

/*
 * AP table entry i, written by Vivian through DMA with the name last
 * (device-spec 13): name, then (after a read barrier) the fields, then the
 * name again; a name that changed meanwhile gives an empty entry.
 */
static void psl_lq_ap_entry_read(unsigned int i, struct psl_lq_entry *e)
{
	const struct psl_lq_entry *src = lq.ap->cpu + i * sizeof(*e);

	memcpy(e->name, src->name, PSL_LQ_NAME_LEN);
	dma_rmb();
	e->e_sz = READ_ONCE(src->e_sz);
	e->e_cnt = READ_ONCE(src->e_cnt);
	e->addr = READ_ONCE(src->addr);
	dma_rmb();
	if (memcmp(e->name, src->name, PSL_LQ_NAME_LEN))
		memset(e, 0, sizeof(*e));
}

/* Entry of mapping number map (< copro_cnt + ap_cnt). lq.lock held. */
static void psl_lq_entry_read(unsigned int map, struct psl_lq_entry *e)
{
	if (map < lq.copro_cnt)
		memcpy_fromio(e, lq.copro_tbl + map * sizeof(*e), sizeof(*e));
	else
		psl_lq_ap_entry_read(map - lq.copro_cnt, e);
}

/*
 * Lookup by name: AP table first, then the COPRO table; 32-byte compare
 * (an empty name matches the first entry with an empty name). Returns the
 * mapping number (COPRO i -> i, AP i -> copro_cnt + i) or -ENOENT.
 * lq.lock held.
 */
static int psl_lq_find(const char *name, struct psl_lq_entry *e)
{
	char n[PSL_LQ_NAME_LEN];
	unsigned int i;

	for (i = 0; i < lq.ap_cnt; i++) {
		psl_lq_ap_entry_read(i, e);
		if (!strncmp(name, e->name, PSL_LQ_NAME_LEN))
			return lq.copro_cnt + i;
	}
	for (i = 0; i < lq.copro_cnt; i++) {
		memcpy_fromio(n, lq.copro_tbl + i * sizeof(*e), sizeof(n));
		if (!strncmp(name, n, PSL_LQ_NAME_LEN)) {
			psl_lq_entry_read(i, e);
			return i;
		}
	}
	return -ENOENT;
}

/* 0x6c03: clear the 48-byte entry in the shared table. lq.lock held. */
static void psl_lq_entry_clear(unsigned int map)
{
	if (map < lq.copro_cnt)
		memset_io(lq.copro_tbl + map * sizeof(struct psl_lq_entry), 0,
			  sizeof(struct psl_lq_entry));
	else
		memset(lq.ap->cpu + (map - lq.copro_cnt) *
		       sizeof(struct psl_lq_entry), 0,
		       sizeof(struct psl_lq_entry));
}

/* Required mmap length: round_up(e_sz * e_cnt + 0x40, 4096), 32-bit math. */
static u32 psl_lq_map_len(const struct psl_lq_entry *e)
{
	u32 bytes = le32_to_cpu(e->e_sz) * le32_to_cpu(e->e_cnt);

	return (bytes + 0x103f) & 0xfffff000;
}

/* Same for the current COPRO instance (test_hooks RAM window). lq.lock held. */
static int psl_lq_copro_phys(u64 va, u32 len, phys_addr_t *phys)
{
	u64 start;

	if (lq.copro_fake) {
		if (va < PSL_LQ_FAKE_VA || va - PSL_LQ_FAKE_VA >= PSL_LQ_FAKE_SIZE)
			return -ENOMEM;
		start = (va - PSL_LQ_FAKE_VA) & ~(u64)(PAGE_SIZE - 1);
		if (start + len > PSL_LQ_FAKE_SIZE)
			return -ENOMEM;
		*phys = virt_to_phys(lq.fake) + start;
		return 0;
	}
	if (!lq.inst)
		return -ENODEV;
	/* B1's translation: the whole mapping must stay inside one iATU window */
	return psl_vivian_v2phys(lq.inst->v, va, len, phys);
}

/* ------------------------------------------------------- gating helpers */

static bool psl_lq_stalled(void)
{
	bool stalled = false;

	spin_lock(&lq.vlock);
	if (lq.inst)
		stalled = psl_vivian_stalled(lq.inst->v);
	spin_unlock(&lq.vlock);
	return stalled;
}

/* Runtime PM reference on the PCI device around an access. lq.lock held. */
static struct device *psl_lq_pm_get(void)
{
	struct device *dev;

	if (!lq.inst)
		return NULL;
	dev = &psl_vivian_pdev(lq.inst->v)->dev;
	pm_runtime_get_sync(dev);	/* result ignored, like the stock driver */
	return dev;
}

static void psl_lq_pm_put(struct device *dev)
{
	if (dev)
		pm_runtime_put(dev);
}

/* --------------------------------------------------------------- /dev/lq */

static long psl_lq_ioctl(struct file *file, unsigned int cmd,
			 unsigned long arg)
{
	void __user *uarg = (void __user *)arg;
	struct psl_lq_info info;
	struct psl_lq_entry e;
	struct device *pm;
	int map = -ENOENT;
	long ret;

	/* common prologue of every command, in the stock order */
	if (psl_lq_stalled())
		return -EBUSY;
	if (copy_from_user(&info, uarg, sizeof(info)))
		return -EFAULT;
	info.name[PSL_LQ_NAME_LEN - 1] = '\0';
	if (mutex_lock_interruptible(&lq.lock))
		return -EINTR;
	pm = psl_lq_pm_get();

	switch (cmd) {
	case PSL_LQ_IOC_CREATE:
		pr_notice_ratelimited("psl_litequeue: creating queues on the AP side is not supported\n");
		ret = -ENOTSUPP;	/* 524, part of the ABI */
		break;
	case PSL_LQ_IOC_OPEN:
		map = psl_lq_find(info.name, &e);
		if (map < 0) {
			ret = -EPERM;	/* the stock driver returns -1 */
			break;
		}
		info.e_sz = le32_to_cpu(e.e_sz);
		info.e_cnt = le32_to_cpu(e.e_cnt);
		info.addr = le64_to_cpu(e.addr);
		if (map < lq.copro_cnt && info.e_sz % 8)
			pr_err_ratelimited("psl_litequeue: queue %s: e_sz %u is not a multiple of 8\n",
					   info.name, info.e_sz);
		set_bit(map, lq.used);
		ret = (long)map << PSL_LQ_MAP_SHIFT;
		break;
	case PSL_LQ_IOC_DESTROY:
		map = psl_lq_find(info.name, &e);
		if (map < 0) {
			ret = -EINVAL;
			break;
		}
		psl_lq_entry_clear(map);
		ret = 0;
		break;
	case PSL_LQ_IOC_CLOSE:
		map = psl_lq_find(info.name, &e);
		if (map < 0) {
			ret = -EINVAL;
			break;
		}
		clear_bit(map, lq.used);
		ret = 0;
		break;
	case PSL_LQ_IOC_WAKEUP:
		/* the effect is the runtime PM get/put around the command */
		pr_debug("psl_litequeue: WAKEUP from queue %s, suspended %u\n",
			 info.name, psl_lq_state_get(PSL_LQ_ST_SUSPENDED));
		ret = 0;
		break;
	default:
		ret = -EINVAL;
		break;
	}

	psl_lq_pm_put(pm);
	mutex_unlock(&lq.lock);

	/* copy back outside lq.lock (a fault may take mmap_lock) */
	if (cmd == PSL_LQ_IOC_OPEN && ret >= 0 &&
	    copy_to_user(uarg, &info, sizeof(info))) {
		mutex_lock(&lq.lock);
		clear_bit(map, lq.used);
		mutex_unlock(&lq.lock);
		ret = -EPERM;
	}
	return ret;
}

static int psl_lq_mmap_copro(struct vm_area_struct *vma, u64 va, u32 len)
{
	phys_addr_t phys;
	int ret;

	ret = psl_lq_copro_phys(va, len, &phys);
	if (ret)
		return ret;
	vma->vm_page_prot = pgprot_noncached(vma->vm_page_prot);
	return remap_pfn_range(vma, vma->vm_start, PHYS_PFN(phys), len,
			       vma->vm_page_prot);
}

static int psl_lq_mmap_ap(struct vm_area_struct *vma, u64 addr)
{
	struct psl_lq_apbuf *ap = lq.ap;
	int ret;

	/*
	 * The queue's offset inside the AP buffer becomes the page offset of
	 * dma_mmap_attrs() over the whole buffer (stock behaviour); an
	 * address outside the buffer makes it fail with -ENXIO.
	 */
	vma->vm_pgoff = (addr - ap->dma) >> PAGE_SHIFT;
	ret = dma_mmap_attrs(psl_vivian_dctx_dev(ap->dctx), vma, ap->cpu,
			     ap->dma, ap->size, 0);
	if (ret)
		return ret;
	vma->vm_private_data = ap;
	vma->vm_ops = &psl_lq_ap_vm_ops;
	kref_get(&ap->ref);
	return 0;
}

static int psl_lq_mmap(struct file *file, struct vm_area_struct *vma)
{
	unsigned long len = vma->vm_end - vma->vm_start;
	unsigned long map = vma->vm_pgoff;
	struct psl_lq_entry e;
	struct device *pm;
	u32 want;
	int ret;

	/* state page: one page, never gated (user space maps it once) */
	if (map == PSL_LQ_STATE_PGOFF)
		return vm_insert_page(vma, vma->vm_start, lq.state_page);

	if (psl_lq_stalled())
		return -EBUSY;
	if (mutex_lock_interruptible(&lq.lock))
		return -EINTR;
	pm = psl_lq_pm_get();
	if (map >= lq.copro_cnt + lq.ap_cnt) {
		ret = -EINVAL;
		goto out;
	}
	psl_lq_entry_read(map, &e);
	want = psl_lq_map_len(&e);
	if (len != want) {
		ret = -EINVAL;
		goto out;
	}
	if (map < lq.copro_cnt)
		ret = psl_lq_mmap_copro(vma, le64_to_cpu(e.addr), want);
	else
		ret = psl_lq_mmap_ap(vma, le64_to_cpu(e.addr));
out:
	psl_lq_pm_put(pm);
	mutex_unlock(&lq.lock);
	return ret;
}

/* no compat_ioctl, read, write or poll: the stock device has none */
static const struct file_operations psl_lq_fops = {
	.owner = THIS_MODULE,
	.unlocked_ioctl = psl_lq_ioctl,
	.mmap = psl_lq_mmap,
};

/* ------------------------------------------------- in-kernel reader API */

#define PSL_LQ_DATA_OFF		0x40	/* slots start here, write index at 0 */

/**
 * struct psl_lq_handle - kernel reader of one queue
 * @inst:	instance the queue was found on (compared, never dereferenced)
 * @tbl:	its COPRO table (COPRO queue; compared only)
 * @ap:		its AP buffer (AP queue; reference held)
 * @io:		queue memory of a COPRO queue (BAR mapping or test window)
 * @mem:	queue memory of an AP queue
 * @map:	mapping number, for the "in use" bit
 * @rd:		read index
 * @info:	table entry as read at open
 */
struct psl_lq_handle {
	const struct psl_lq_inst *inst;
	const void __iomem *tbl;
	struct psl_lq_apbuf *ap;
	const void __iomem *io;
	const void *mem;
	unsigned int map;
	u32 rd;
	struct psl_litequeue_info info;
};

/* attempts of psl_litequeue_open() to get lq.lock, 0.5-1 ms apart */
#define PSL_LQ_KLOCK_TRIES	20

/*
 * lq.lock for the reader API. Its callers come with locks of their own, and
 * some of those are taken inside lq.lock elsewhere: /dev/lq is registered
 * and deregistered under lq.lock (misc_mtx inside lq.lock), while the open()
 * of any other misc device runs under misc_mtx. A reader API that slept on
 * lq.lock from such an open() - or under a lock that is also taken there -
 * could deadlock against an online / offline transition. So it only tries.
 */
static bool psl_lq_klock(unsigned int tries)
{
	while (!mutex_trylock(&lq.lock)) {
		if (!--tries)
			return false;
		usleep_range(500, 1000);
	}
	return true;
}

/* The instance h was opened on is still published. lq.lock held. */
static bool psl_lq_handle_valid(const struct psl_lq_handle *h)
{
	if (!lq.online || lq.inst != h->inst)
		return false;
	if (h->ap)
		return lq.ap == h->ap && lq.ap_cnt;
	return lq.copro_tbl == h->tbl;
}

static u32 psl_lq_handle_wr(const struct psl_lq_handle *h)
{
	u32 wr;

	if (h->ap) {
		wr = le32_to_cpu(READ_ONCE(*(const __le32 *)h->mem));
		dma_rmb();	/* index before the slots it covers */
		return wr;
	}
	return readl(h->io);
}

/* Queue memory of entry map for a kernel reader. lq.lock held. */
static int psl_lq_handle_map(struct psl_lq_handle *h, unsigned int map,
			     u64 bytes)
{
	u64 addr = h->info.addr;

	if (map >= lq.copro_cnt) {
		struct psl_lq_apbuf *ap = lq.ap;

		if (addr < ap->dma || addr - ap->dma > ap->size ||
		    bytes > ap->size - (addr - ap->dma))
			return -ERANGE;
		h->mem = ap->cpu + (addr - ap->dma);
		h->ap = ap;
		kref_get(&ap->ref);
		return 0;
	}
	if (lq.copro_fake) {
		if (addr < PSL_LQ_FAKE_VA || addr - PSL_LQ_FAKE_VA > PSL_LQ_FAKE_SIZE ||
		    bytes > PSL_LQ_FAKE_SIZE - (addr - PSL_LQ_FAKE_VA))
			return -ERANGE;
		h->io = (__force void __iomem *)lq.fake + (addr - PSL_LQ_FAKE_VA);
	} else {
		/* the whole queue must lie inside one iATU window */
		h->io = psl_vivian_v2virt(lq.inst->v, addr, bytes);
		if (!h->io)
			return -ERANGE;
	}
	h->tbl = lq.copro_tbl;
	return 0;
}

struct psl_lq_handle *psl_litequeue_open(const char *name)
{
	char key[PSL_LQ_NAME_LEN] = { };
	struct psl_lq_handle *h;
	struct psl_lq_entry e;
	u64 bytes;
	int map;
	int ret;

	if (strnlen(name, PSL_LQ_NAME_LEN) >= PSL_LQ_NAME_LEN)
		return ERR_PTR(-EINVAL);
	strscpy(key, name);
	if (psl_lq_stalled())
		return ERR_PTR(-EBUSY);
	h = kzalloc(sizeof(*h), GFP_KERNEL);
	if (!h)
		return ERR_PTR(-ENOMEM);

	if (!psl_lq_klock(PSL_LQ_KLOCK_TRIES)) {
		kfree(h);
		return ERR_PTR(-EAGAIN);
	}
	if (!lq.online || !lq.inst) {
		ret = -ENODEV;
		goto err;
	}
	map = psl_lq_find(key, &e);
	if (map < 0) {
		ret = map;
		goto err;
	}
	memcpy(h->info.name, e.name, PSL_LQ_NAME_LEN);
	h->info.e_sz = le32_to_cpu(e.e_sz);
	h->info.e_cnt = le32_to_cpu(e.e_cnt);
	h->info.addr = le64_to_cpu(e.addr);
	if (!h->info.e_sz || !h->info.e_cnt) {
		ret = -ERANGE;
		goto err;
	}
	bytes = (u64)h->info.e_sz * h->info.e_cnt + PSL_LQ_DATA_OFF;
	ret = psl_lq_handle_map(h, map, bytes);
	if (ret)
		goto err;
	h->inst = lq.inst;
	h->map = map;
	/* only what is produced from now on; a bad index reads as empty */
	h->rd = psl_lq_handle_wr(h);
	if (h->rd >= h->info.e_cnt)
		h->rd = 0;
	set_bit(map, lq.used);
	mutex_unlock(&lq.lock);
	return h;
err:
	mutex_unlock(&lq.lock);
	kfree(h);
	return ERR_PTR(ret);
}
EXPORT_SYMBOL_GPL(psl_litequeue_open);

void psl_litequeue_close(struct psl_lq_handle *h)
{
	if (IS_ERR_OR_NULL(h))
		return;
	/* the "in use" bit is debugfs information: not worth waiting for */
	if (psl_lq_klock(1)) {
		if (psl_lq_handle_valid(h))
			clear_bit(h->map, lq.used);
		mutex_unlock(&lq.lock);
	}
	if (h->ap)
		psl_lq_apbuf_put(h->ap);
	kfree(h);
}
EXPORT_SYMBOL_GPL(psl_litequeue_close);

void psl_litequeue_info(const struct psl_lq_handle *h,
			struct psl_litequeue_info *info)
{
	*info = h->info;
}
EXPORT_SYMBOL_GPL(psl_litequeue_info);

int psl_litequeue_read(struct psl_lq_handle *h, void *buf, size_t size)
{
	u32 e_sz = h->info.e_sz, e_cnt = h->info.e_cnt;
	size_t max = min_t(size_t, size / e_sz, e_cnt);
	size_t off, n = 0;
	int ret;
	u32 wr;

	if (psl_lq_stalled())
		return -EBUSY;
	/* a transition or an ioctl is in progress: the elements wait */
	if (!psl_lq_klock(1))
		return 0;
	if (!psl_lq_handle_valid(h)) {
		ret = -ENODEV;
		goto out;
	}
	wr = psl_lq_handle_wr(h);
	if (wr >= e_cnt) {
		ret = -EIO;	/* all ones: link down */
		goto out;
	}
	while (h->rd != wr && n < max) {
		off = PSL_LQ_DATA_OFF + (size_t)h->rd * e_sz;
		if (h->ap)
			memcpy(buf, h->mem + off, e_sz);
		else
			memcpy_fromio(buf, h->io + off, e_sz);
		buf += e_sz;
		h->rd = (h->rd + 1) % e_cnt;
		n++;
	}
	ret = n;
out:
	mutex_unlock(&lq.lock);
	return ret;
}
EXPORT_SYMBOL_GPL(psl_litequeue_read);

/* ------------------------------------------------ AP instance command */

static void psl_lq_rx(void *priv, const struct psl_ipc_msg *msg)
{
	struct psl_lq_inst *inst = priv;
	struct device *dev = &inst->adev->dev;

	/* longer replies cannot be represented (struct psl_ipc_msg): defensive */
	if (msg->n > PSL_IPC_WORDS) {
		dev_err(dev, "LiteQueue reply of %u words ignored (max %u)\n",
			msg->n, PSL_IPC_WORDS);
		return;
	}
	if (msg->n < PSL_LQ_REQ_WORDS) {
		dev_err(dev, "LiteQueue reply of %u words ignored (short)\n", msg->n);
		return;
	}
	if (msg->w[0] != PSL_MSGID_LQ_AP) {
		dev_err(dev, "LiteQueue reply: invalid msg_id %#x\n", msg->w[0]);
		return;
	}
	if ((msg->w[4] & 0xf) != PSL_LQ_MSG_TYPE_REPLY) {
		dev_err(dev, "LiteQueue reply: invalid msg type %#x\n", msg->w[4]);
		return;
	}
	spin_lock(&inst->cmd_lock);
	if (inst->cmd_pending) {
		inst->cmd_resp = msg->w[4];
		inst->cmd_pending = false;
		complete(&inst->cmd_done);
	}
	spin_unlock(&inst->cmd_lock);
}

static void psl_lq_cmd_arm(struct psl_lq_inst *inst, bool pending)
{
	spin_lock(&inst->cmd_lock);
	inst->cmd_pending = pending;
	spin_unlock(&inst->cmd_lock);
}

/*
 * Create the AP instance on Vivian: 51 attempts, each a send plus a 1.5 s
 * wait for the reply (a failed send waits 500 ms instead). 0 on success,
 * -EIO when Vivian reports a failure (no further attempts), -ETIMEDOUT /
 * -EAGAIN after the last attempt, -ECANCELED when offline was requested.
 */
static int psl_lq_create_instance(struct psl_lq_inst *inst, dma_addr_t dma,
				  u32 size, u32 entries, u32 type)
{
	const u32 req[PSL_LQ_REQ_WORDS] = {
		PSL_MSGID_LQ_AP,
		lower_32_bits(dma),
		upper_32_bits(dma),
		(size >> 14) & 0xffff,
		0x20 | (type & 3) << 14 | (entries & 0xff) << 16,
	};
	struct device *dev = &inst->adev->dev;
	unsigned long left;
	int i, ret = -ETIMEDOUT;
	u32 resp;

	for (i = 0; i < PSL_LQ_CMD_TRIES; i++) {
		if (READ_ONCE(inst->stopping))
			return -ECANCELED;
		WRITE_ONCE(lq.cmd_attempts, i + 1);
		reinit_completion(&inst->cmd_done);
		psl_lq_cmd_arm(inst, true);
		ret = psl_liteipc_send(inst->ctx, req, PSL_LQ_REQ_WORDS,
				       PSL_LQ_CMD_SEND_TOUT_MS);
		if (ret) {
			psl_lq_cmd_arm(inst, false);
			dev_warn_ratelimited(dev, "LiteQueue command send failed: %d\n", ret);
			/* sleep 500 ms; offline completes cmd_done early */
			wait_for_completion_timeout(&inst->cmd_done,
						    msecs_to_jiffies(PSL_LQ_CMD_RESEND_MS));
			ret = -EAGAIN;
			continue;
		}
		left = wait_for_completion_timeout(&inst->cmd_done,
						   msecs_to_jiffies(PSL_LQ_CMD_WAIT_MS));
		spin_lock(&inst->cmd_lock);
		inst->cmd_pending = false;
		resp = inst->cmd_resp;
		spin_unlock(&inst->cmd_lock);
		if (READ_ONCE(inst->stopping))
			return -ECANCELED;
		if (!left) {
			ret = -ETIMEDOUT;
			continue;
		}
		if ((resp >> 28) == PSL_LQ_RESULT_OK)
			return 0;
		dev_err(dev, "LiteQueue command failed with code %u\n", resp >> 28);
		return -EIO;
	}
	return ret;
}

/*
 * Buffer for the next AP instance: the kept one if it belongs to the same
 * PCI device (cleared, as a fresh allocation would be), else a new one (the
 * old one, if any, was for a PCI device that is gone). Returns a new
 * reference; the core keeps its own in lq.ap.
 */
static struct psl_lq_apbuf *psl_lq_ap_buffer(struct psl_lq_inst *inst)
{
	struct psl_vivian_dctx *d = psl_vivian_dctx_get(inst->v);
	struct psl_lq_apbuf *ap, *old = NULL;

	mutex_lock(&lq.lock);
	ap = lq.ap;
	if (ap && ap->dctx == d) {
		kref_get(&ap->ref);
		memset(ap->cpu, 0, ap->size);
		mutex_unlock(&lq.lock);
		psl_vivian_dctx_put(d);
		return ap;
	}
	old = lq.ap;
	lq.ap = NULL;
	mutex_unlock(&lq.lock);
	psl_vivian_dctx_put(d);
	if (old)
		psl_lq_apbuf_put(old);
	ap = psl_lq_apbuf_alloc(inst->v);
	if (!ap)
		return NULL;
	mutex_lock(&lq.lock);
	lq.ap = ap;			/* the core's reference */
	kref_get(&ap->ref);		/* the caller's */
	mutex_unlock(&lq.lock);
	return ap;
}

/* lite_ipc context of the AP-instance command (inst->ctx), opened once per online. */
static int psl_lq_ctx_open(struct psl_lq_inst *inst)
{
	struct psl_liteipc_ctx *ctx;

	ctx = psl_liteipc_open(inst->li, PSL_MSGID_LQ_AP, psl_lq_rx, inst, 0);
	if (IS_ERR(ctx))
		return PTR_ERR(ctx);
	spin_lock(&inst->cmd_lock);
	inst->ctx = ctx;
	spin_unlock(&inst->cmd_lock);
	if (READ_ONCE(inst->stopping))
		psl_liteipc_abort(ctx);
	return 0;
}

static void psl_lq_ctx_close(struct psl_lq_inst *inst)
{
	struct psl_liteipc_ctx *ctx;

	spin_lock(&inst->cmd_lock);
	ctx = inst->ctx;
	inst->ctx = NULL;
	spin_unlock(&inst->cmd_lock);
	psl_liteipc_close(ctx);		/* NULL-safe */
}

/* AP instance: 16 MiB buffer + create command (inst->ctx open). */
static struct psl_lq_apbuf *psl_lq_ap_setup(struct psl_lq_inst *inst)
{
	struct device *dev = &inst->adev->dev;
	struct psl_lq_apbuf *ap;
	int ret;

	WRITE_ONCE(lq.cmd_attempts, 0);
	ap = psl_lq_ap_buffer(inst);
	if (!ap) {
		ret = -ENOMEM;
		goto fail;
	}
	ap->visible = true;		/* from the first send on, Vivian may know it */
	ret = psl_lq_create_instance(inst, ap->dma, ap->size, PSL_LQ_ENTRIES,
				     PSL_LQ_AP_TYPE);
	if (ret) {
		psl_lq_apbuf_put(ap);	/* the core keeps the buffer */
		goto fail;
	}
	WRITE_ONCE(lq.cmd_result, 0);
	return ap;
fail:
	WRITE_ONCE(lq.cmd_result, ret);
	if (ret != -ECANCELED)
		dev_warn(dev, "LiteQueue: failed to create the AP instance: %d\n", ret);
	return NULL;
}

/* COPRO table: B1 region 19, offset 0 (test_hooks: RAM stand-in). */
static int psl_lq_copro_setup(struct psl_lq_inst *inst, void __iomem **tbl,
			      bool *fake)
{
	struct device *dev = &inst->adev->dev;
	struct psl_vivian_region r;
	int ret;

	*fake = false;
	ret = psl_vivian_region(inst->v, PSL_VIVIAN_RGN_SH_LITEQUEUE_SM, &r);
	if (!ret && (!r.virt || r.size < PSL_LQ_TBL_BYTES))
		ret = -EINVAL;
	if (!ret) {
		*tbl = r.virt;
		return 0;
	}
	if (lq.fake) {
		dev_warn(dev, "test_hooks: region 19 unavailable (%d), using the RAM window\n",
			 ret);
		*tbl = (__force void __iomem *)lq.fake;
		*fake = true;
		return 0;
	}
	dev_err(dev, "no COPRO LiteQueue table (region 19: %d), staying offline\n", ret);
	return ret;
}

/* ----------------------------------------------------- online / offline */

/* /dev/lq with the COPRO table and, if given, the AP table; state page online. */
static int psl_lq_go_online(struct psl_lq_inst *inst, void __iomem *tbl, bool fake,
			    struct psl_lq_apbuf *ap)
{
	struct device *dev = &inst->adev->dev;
	int ret;

	mutex_lock(&lq.lock);
	if (READ_ONCE(inst->stopping) || lq.online) {
		mutex_unlock(&lq.lock);
		return -ECANCELED;
	}
	lq.copro_tbl = tbl;
	lq.copro_cnt = PSL_LQ_ENTRIES;
	lq.copro_fake = fake;
	lq.ap_cnt = ap && lq.ap == ap ? PSL_LQ_ENTRIES : 0;
	bitmap_zero(lq.used, PSL_LQ_MAX_MAP);
	lq.misc.minor = MISC_DYNAMIC_MINOR;
	lq.misc.parent = dev;
	ret = misc_register(&lq.misc);
	if (ret) {
		dev_err(dev, "cannot register /dev/lq: %d\n", ret);
		lq.copro_tbl = NULL;
		lq.copro_cnt = 0;
		lq.copro_fake = false;
		lq.ap_cnt = 0;
		mutex_unlock(&lq.lock);
		return ret;
	}
	psl_lq_state_set(PSL_LQ_ST_SUSPENDED, 0);
	psl_lq_state_set(PSL_LQ_ST_STALL, 0);
	psl_lq_state_set(PSL_LQ_ST_USERS, 0);
	psl_lq_state_set(PSL_LQ_ST_ONLINE, 1);
	WRITE_ONCE(lq.online, true);
	mutex_unlock(&lq.lock);
	return 0;
}

/*
 * Online. After probe (a new link cycle) /dev/lq appears right away with
 * the COPRO table and the AP table is published when Vivian accepted the
 * instance: the stock driver gets its reply at once in register mode, the
 * clean-room command goes through the rings after the memory-mode handshake
 * (driver-plan 4.2) and Vivian holds ring replies until its post-handshake
 * delay is over (device-spec 6.6) - about when /dev/literpc_ctrl0 appears.
 * Registering first keeps /dev/lq ahead of /dev/literpc_ctrl0 as in
 * configuration (a) (P3 fix V1). A later online request (debugfs, link up
 * long ago, replies immediate) and any online whose command can go out at
 * once otherwise create the AP instance first and register /dev/lq with
 * both tables, the stock order.
 */
static void psl_lq_online_work(struct work_struct *work)
{
	struct psl_lq_inst *inst = container_of(work, struct psl_lq_inst,
						online_work);
	struct device *dev = &inst->adev->dev;
	struct psl_lq_apbuf *ap;
	void __iomem *tbl = NULL;
	bool fake = false, early;
	int ret;

	if (READ_ONCE(inst->stopping))
		return;
	if (READ_ONCE(lq.online)) {
		/*
		 * Online without AP instance because the DMA memory was still held
		 * (an AP-queue mapping of the previous PCI device kept its buffer):
		 * re-queued when that buffer was freed. Only the AP instance.
		 */
		if (!READ_ONCE(lq.ap_retry) || READ_ONCE(lq.ap_cnt))
			return;
		WRITE_ONCE(lq.ap_retry, false);
		if (psl_lq_ctx_open(inst))
			return;
		early = true;
		dev_info(dev, "LiteQueue: DMA memory released, creating the AP instance again\n");
		goto ap_only;
	}
	ret = psl_lq_copro_setup(inst, &tbl, &fake);
	if (ret)
		return;
	ret = psl_lq_ctx_open(inst);
	if (ret) {
		dev_warn(dev, "LiteQueue: no lite_ipc context (%d): online without AP instance\n", ret);
		WRITE_ONCE(lq.cmd_result, ret);
		if (!psl_lq_go_online(inst, tbl, fake, NULL))
			dev_info(dev, "LiteQueue online (without AP instance)\n");
		return;
	}
	early = READ_ONCE(inst->first_online) || !psl_liteipc_tx_ready(inst->ctx);
	WRITE_ONCE(inst->first_online, false);
	if (early) {
		if (psl_lq_go_online(inst, tbl, fake, NULL)) {
			psl_lq_ctx_close(inst);
			return;
		}
		dev_info(dev, "LiteQueue online (COPRO table; AP instance follows)\n");
	}

ap_only:
	ap = psl_lq_ap_setup(inst);
	if (!ap) {
		psl_lq_ctx_close(inst);
		if (READ_ONCE(lq.cmd_result) == -ENOMEM && !READ_ONCE(inst->stopping))
			WRITE_ONCE(lq.ap_retry, true);
	}
	if (!early) {
		if (!psl_lq_go_online(inst, tbl, fake, ap))
			dev_info(dev, "LiteQueue online (%s AP instance)\n", ap ? "with" : "without");
	} else if (ap) {
		mutex_lock(&lq.lock);
		if (lq.online && !READ_ONCE(inst->stopping) && lq.ap == ap)
			lq.ap_cnt = PSL_LQ_ENTRIES;
		ret = lq.ap_cnt ? 0 : -ECANCELED;
		mutex_unlock(&lq.lock);
		if (!ret)
			dev_info(dev, "LiteQueue AP instance created\n");
	} else if (!READ_ONCE(inst->stopping)) {
		dev_info(dev, "LiteQueue stays online without AP instance\n");
	}
	if (ap)
		psl_lq_apbuf_put(ap);
}

/* queue the AP-only online work of the bound instance (any context but hard irq) */
static void psl_lq_retry_ap(void)
{
	unsigned long flags;

	if (!READ_ONCE(lq.ap_retry))
		return;
	spin_lock_irqsave(&lq.vlock, flags);
	if (lq.inst && !READ_ONCE(lq.inst->stopping))
		queue_work(system_long_wq, &lq.inst->online_work);
	spin_unlock_irqrestore(&lq.vlock, flags);
}

/* lq.state_lock held */
static void psl_lq_request_online(struct psl_lq_inst *inst)
{
	if (READ_ONCE(lq.online))
		return;
	WRITE_ONCE(inst->stopping, false);
	queue_work(system_long_wq, &inst->online_work);
}

/*
 * lq.state_lock held. drop: the PCI device goes away (link down for
 * Vivian), the core's reference to the AP buffer is dropped as well.
 */
static void psl_lq_offline(struct psl_lq_inst *inst, bool drop)
{
	struct device *dev = &inst->adev->dev;
	struct psl_lq_apbuf *ap = NULL;
	unsigned int i;

	WRITE_ONCE(inst->stopping, true);
	WRITE_ONCE(lq.ap_retry, false);
	complete(&inst->cmd_done);		/* wake a waiting AP command */
	spin_lock(&inst->cmd_lock);
	if (inst->ctx)
		psl_liteipc_abort(inst->ctx);	/* ... or one waiting for the handshake */
	spin_unlock(&inst->cmd_lock);
	cancel_work_sync(&inst->online_work);

	mutex_lock(&lq.lock);
	if (!lq.online) {
		mutex_unlock(&lq.lock);
		goto out;
	}
	psl_lq_state_set(PSL_LQ_ST_ONLINE, 0);
	WRITE_ONCE(lq.online, false);
	misc_deregister(&lq.misc);
	mutex_unlock(&lq.lock);

	for (i = 0; i < PSL_LQ_DRAIN_TRIES && psl_lq_state_get(PSL_LQ_ST_USERS); i++)
		msleep(PSL_LQ_DRAIN_STEP_MS);
	if (psl_lq_state_get(PSL_LQ_ST_USERS))
		dev_warn(dev, "LiteQueue offline with user count %u\n",
			 psl_lq_state_get(PSL_LQ_ST_USERS));

	mutex_lock(&lq.lock);
	lq.ap_cnt = 0;
	lq.copro_tbl = NULL;
	lq.copro_cnt = 0;
	lq.copro_fake = false;
	mutex_unlock(&lq.lock);
	dev_info(dev, "LiteQueue offline\n");
out:
	if (drop) {
		mutex_lock(&lq.lock);
		ap = lq.ap;
		lq.ap = NULL;
		lq.ap_cnt = 0;
		mutex_unlock(&lq.lock);
		if (ap)
			psl_lq_apbuf_put(ap);	/* freed by B1 once MSI/BME are off */
	}
	psl_lq_ctx_close(inst);
}

/*
 * debugfs state write: online queues the online work (asynchronous, like
 * the stock driver; -ENODEV without a bound device), offline is synchronous.
 */
static int psl_lq_request_state(bool online)
{
	int ret = 0;

	mutex_lock(&lq.state_lock);
	if (!lq.inst)
		ret = online ? -ENODEV : 0;
	else if (online)
		psl_lq_request_online(lq.inst);
	else
		psl_lq_offline(lq.inst, false);
	mutex_unlock(&lq.state_lock);
	return ret;
}

/* B1 events (atomic notifier chain): stall -> state page +8. */
static int psl_lq_vivian_event(struct notifier_block *nb, unsigned long ev,
			       void *data)
{
	switch (ev) {
	case PSL_VIVIAN_EVT_STALL:
		psl_lq_state_set(PSL_LQ_ST_STALL, 1);
		break;
	case PSL_VIVIAN_EVT_UNSTALL:
		psl_lq_state_set(PSL_LQ_ST_STALL, 0);
		break;
	default:
		break;
	}
	return NOTIFY_OK;
}

/* ------------------------------------------------------- auxiliary driver */

static int psl_lq_probe(struct auxiliary_device *adev,
			const struct auxiliary_device_id *id)
{
	struct psl_vivian *v = psl_vivian_from_adev(adev);
	struct psl_lq_inst *inst;
	struct psl_liteipc *li;
	int ret;

	if (!v)
		return -ENODEV;
	li = psl_vivian_get_liteipc(adev);
	if (IS_ERR(li))
		return PTR_ERR(li);		/* -EPROBE_DEFER until B2b is there */

	inst = kzalloc(sizeof(*inst), GFP_KERNEL);
	if (!inst)
		return -ENOMEM;
	inst->adev = adev;
	inst->v = v;
	inst->li = li;
	inst->nb.notifier_call = psl_lq_vivian_event;
	inst->first_online = true;
	INIT_WORK(&inst->online_work, psl_lq_online_work);
	spin_lock_init(&inst->cmd_lock);
	init_completion(&inst->cmd_done);

	mutex_lock(&lq.state_lock);
	if (lq.inst) {
		dev_err(&adev->dev, "only one LiteQueue device is supported\n");
		ret = -EBUSY;
		goto err;
	}
	ret = psl_vivian_register_notifier(v, &inst->nb);
	if (ret)
		goto err;
	mutex_lock(&lq.lock);
	spin_lock(&lq.vlock);
	lq.inst = inst;
	spin_unlock(&lq.vlock);
	mutex_unlock(&lq.lock);
	auxiliary_set_drvdata(adev, inst);
	psl_lq_request_online(inst);
	mutex_unlock(&lq.state_lock);
	return 0;
err:
	mutex_unlock(&lq.state_lock);
	kfree(inst);
	return ret;
}

/* Removal = link down: offline, keep the core and the state page. */
static void psl_lq_remove(struct auxiliary_device *adev)
{
	struct psl_lq_inst *inst = auxiliary_get_drvdata(adev);

	mutex_lock(&lq.state_lock);
	/* PCI remove: Vivian loses the AP instance with the link, the buffer goes */
	psl_lq_offline(inst, psl_vivian_removing(inst->v));
	psl_vivian_unregister_notifier(inst->v, &inst->nb);
	mutex_lock(&lq.lock);
	spin_lock(&lq.vlock);
	lq.inst = NULL;
	spin_unlock(&lq.vlock);
	mutex_unlock(&lq.lock);
	mutex_unlock(&lq.state_lock);
	kfree(inst);
}

static const struct auxiliary_device_id psl_lq_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_VIVIAN_AUX_LQ) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_lq_ids);

static struct auxiliary_driver psl_lq_driver = {
	.probe = psl_lq_probe,
	.remove = psl_lq_remove,
	.id_table = psl_lq_ids,
};

/* ---------------------------------------------------------------- debugfs */

/* state: "online" / "offline", same semantics as stock copro_litequeue/state */
static ssize_t psl_lq_dbg_state_read(struct file *file, char __user *ubuf,
				     size_t count, loff_t *ppos)
{
	const char *s = READ_ONCE(lq.online) ? "online\n" : "offline\n";

	return simple_read_from_buffer(ubuf, count, ppos, s, strlen(s));
}

static ssize_t psl_lq_dbg_state_write(struct file *file,
				      const char __user *ubuf, size_t count,
				      loff_t *ppos)
{
	char buf[16];
	int ret;

	if (!count || count >= sizeof(buf))
		return -EINVAL;
	if (copy_from_user(buf, ubuf, count))
		return -EFAULT;
	buf[count] = '\0';
	if (sysfs_streq(buf, "online"))
		ret = psl_lq_request_state(true);
	else if (sysfs_streq(buf, "offline"))
		ret = psl_lq_request_state(false);
	else
		ret = -EINVAL;
	return ret ? ret : count;
}

static const struct file_operations psl_lq_dbg_state_fops = {
	.owner = THIS_MODULE,
	.read = psl_lq_dbg_state_read,
	.write = psl_lq_dbg_state_write,
	.llseek = default_llseek,
};

static int psl_lq_info_show(struct seq_file *s, void *unused)
{
	mutex_lock(&lq.lock);
	seq_printf(s, "online=%d\nbound=%d\nstalled=%d\n", lq.online,
		   lq.inst != NULL, psl_lq_stalled());
	seq_printf(s, "copro_cnt=%u\ncopro_fake=%d\nap_cnt=%u\n", lq.copro_cnt,
		   lq.copro_fake, lq.ap_cnt);
	if (lq.ap)
		seq_printf(s, "ap_dma=%pad\nap_size=0x%zx\n", &lq.ap->dma, lq.ap->size);
	else
		seq_puts(s, "ap_dma=none\nap_size=0\n");
	seq_printf(s, "cmd_attempts=%u\ncmd_result=%d\n",
		   READ_ONCE(lq.cmd_attempts), READ_ONCE(lq.cmd_result));
	seq_printf(s, "state=%u,%u,%u,%u\n", psl_lq_state_get(PSL_LQ_ST_SUSPENDED),
		   psl_lq_state_get(PSL_LQ_ST_ONLINE), psl_lq_state_get(PSL_LQ_ST_STALL),
		   psl_lq_state_get(PSL_LQ_ST_USERS));
	mutex_unlock(&lq.lock);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_lq_info);

/* tbl_copro / tbl_ap: entries with addr != 0 */
static int psl_lq_tbl_show(struct seq_file *s, void *unused)
{
	bool ap = s->private != NULL;
	struct psl_lq_entry e;
	unsigned int i, first, cnt;
	char name[PSL_LQ_NAME_LEN + 1];

	mutex_lock(&lq.lock);
	first = ap ? lq.copro_cnt : 0;
	cnt = ap ? lq.ap_cnt : lq.copro_cnt;
	for (i = 0; i < cnt; i++) {
		psl_lq_entry_read(first + i, &e);
		if (!e.addr)
			continue;
		memcpy(name, e.name, PSL_LQ_NAME_LEN);
		name[PSL_LQ_NAME_LEN] = '\0';
		seq_printf(s, "%u map=%u name=%s e_sz=%u e_cnt=%u addr=0x%llx used=%d\n",
			   i, first + i, name, le32_to_cpu(e.e_sz),
			   le32_to_cpu(e.e_cnt), le64_to_cpu(e.addr),
			   test_bit(first + i, lq.used));
	}
	mutex_unlock(&lq.lock);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_lq_tbl);

/* test_hooks only: raw access to the RAM window and to the AP buffer */
static ssize_t psl_lq_test_copro_read(struct file *file, char __user *ubuf,
				      size_t count, loff_t *ppos)
{
	return simple_read_from_buffer(ubuf, count, ppos, lq.fake, PSL_LQ_FAKE_SIZE);
}

static ssize_t psl_lq_test_copro_write(struct file *file,
				       const char __user *ubuf, size_t count,
				       loff_t *ppos)
{
	return simple_write_to_buffer(lq.fake, PSL_LQ_FAKE_SIZE, ppos, ubuf, count);
}

static const struct file_operations psl_lq_test_copro_fops = {
	.owner = THIS_MODULE,
	.read = psl_lq_test_copro_read,
	.write = psl_lq_test_copro_write,
	.llseek = default_llseek,
};

static struct psl_lq_apbuf *psl_lq_ap_get(void)
{
	struct psl_lq_apbuf *ap;

	mutex_lock(&lq.lock);
	ap = lq.ap;
	if (ap)
		kref_get(&ap->ref);
	mutex_unlock(&lq.lock);
	return ap;
}

static ssize_t psl_lq_test_ap_read(struct file *file, char __user *ubuf,
				   size_t count, loff_t *ppos)
{
	struct psl_lq_apbuf *ap = psl_lq_ap_get();
	ssize_t ret;

	if (!ap)
		return -ENODEV;
	ret = simple_read_from_buffer(ubuf, count, ppos, ap->cpu, ap->size);
	psl_lq_apbuf_put(ap);
	return ret;
}

static ssize_t psl_lq_test_ap_write(struct file *file, const char __user *ubuf,
				    size_t count, loff_t *ppos)
{
	struct psl_lq_apbuf *ap = psl_lq_ap_get();
	ssize_t ret;

	if (!ap)
		return -ENODEV;
	ret = simple_write_to_buffer(ap->cpu, ap->size, ppos, ubuf, count);
	psl_lq_apbuf_put(ap);
	return ret;
}

static const struct file_operations psl_lq_test_ap_fops = {
	.owner = THIS_MODULE,
	.read = psl_lq_test_ap_read,
	.write = psl_lq_test_ap_write,
	.llseek = default_llseek,
};

/*
 * test_v2phys: write "<vivian address> <length>", read back the result of
 * the reference-window translation on the bound endpoint ("phys=0x..." or
 * "err=<n>"), independent of the COPRO instance (test_hooks only).
 */
static char psl_lq_test_v2phys_res[64];

static ssize_t psl_lq_test_v2phys_write(struct file *file,
					const char __user *ubuf, size_t count,
					loff_t *ppos)
{
	char buf[64], *p = buf;
	phys_addr_t phys = 0;
	u64 va, len;
	int ret;

	if (!count || count >= sizeof(buf))
		return -EINVAL;
	if (copy_from_user(buf, ubuf, count))
		return -EFAULT;
	buf[count] = '\0';
	ret = kstrtou64(strsep(&p, " "), 0, &va);
	if (!ret)
		ret = p ? kstrtou64(strim(p), 0, &len) : -EINVAL;
	if (ret)
		return ret;
	mutex_lock(&lq.lock);
	if (!lq.inst)
		ret = -ENODEV;
	else
		ret = psl_vivian_v2phys(lq.inst->v, va, (size_t)len, &phys);
	if (ret)
		snprintf(psl_lq_test_v2phys_res, sizeof(psl_lq_test_v2phys_res),
			 "err=%d\n", ret);
	else
		snprintf(psl_lq_test_v2phys_res, sizeof(psl_lq_test_v2phys_res),
			 "phys=%pa\n", &phys);
	mutex_unlock(&lq.lock);
	return count;
}

static ssize_t psl_lq_test_v2phys_read(struct file *file, char __user *ubuf,
				       size_t count, loff_t *ppos)
{
	char res[sizeof(psl_lq_test_v2phys_res)];

	mutex_lock(&lq.lock);
	memcpy(res, psl_lq_test_v2phys_res, sizeof(res));
	mutex_unlock(&lq.lock);
	return simple_read_from_buffer(ubuf, count, ppos, res, strnlen(res, sizeof(res)));
}

static const struct file_operations psl_lq_test_v2phys_fops = {
	.owner = THIS_MODULE,
	.read = psl_lq_test_v2phys_read,
	.write = psl_lq_test_v2phys_write,
	.llseek = default_llseek,
};

static void psl_lq_debugfs_init(void)
{
	lq.dbg = debugfs_create_dir("psl_litequeue", NULL);
	/* same path as the stock driver for the P3 runner (never loaded together) */
	lq.dbg_link = debugfs_create_symlink("copro_litequeue", NULL, "psl_litequeue");
	debugfs_create_file("state", 0644, lq.dbg, NULL, &psl_lq_dbg_state_fops);
	debugfs_create_file("info", 0444, lq.dbg, NULL, &psl_lq_info_fops);
	debugfs_create_file("tbl_copro", 0444, lq.dbg, NULL, &psl_lq_tbl_fops);
	debugfs_create_file("tbl_ap", 0444, lq.dbg, &lq, &psl_lq_tbl_fops);
	if (lq.fake) {
		debugfs_create_file("test_copro", 0600, lq.dbg, NULL,
				    &psl_lq_test_copro_fops);
		debugfs_create_file("test_ap", 0600, lq.dbg, NULL,
				    &psl_lq_test_ap_fops);
		debugfs_create_file("test_v2phys", 0600, lq.dbg, NULL,
				    &psl_lq_test_v2phys_fops);
	}
}

/* ----------------------------------------------------------------- module */

static int __init psl_lq_init(void)
{
	unsigned long page;
	int ret;

	BUILD_BUG_ON(PAGE_SIZE != SZ_4K);	/* mmap offsets and lengths are ABI */
	page = get_zeroed_page(GFP_KERNEL);
	if (!page)
		return -ENOMEM;
	lq.state = (u32 *)page;
	lq.state_page = virt_to_page((void *)page);
	if (test_hooks) {
		lq.fake = alloc_pages_exact(PSL_LQ_FAKE_SIZE, GFP_KERNEL | __GFP_ZERO);
		if (!lq.fake) {
			ret = -ENOMEM;
			goto err_page;
		}
		pr_warn("psl_litequeue: test_hooks enabled (test builds only)\n");
	}
	psl_lq_debugfs_init();
	ret = auxiliary_driver_register(&psl_lq_driver);
	if (ret)
		goto err_dbg;
	return 0;
err_dbg:
	debugfs_remove(lq.dbg_link);
	debugfs_remove(lq.dbg);
	if (lq.fake)
		free_pages_exact(lq.fake, PSL_LQ_FAKE_SIZE);
err_page:
	free_page(page);
	return ret;
}

static void __exit psl_lq_exit(void)
{
	auxiliary_driver_unregister(&psl_lq_driver);
	/*
	 * Kept AP buffer: if its PCI device is still bound with the link up,
	 * Vivian still has the address; B1 then keeps the memory until the PCI
	 * device goes (freed after MSI/BME off) or hands it back to the next
	 * load of this module (psl_vivian_dctx_free, dev_visible).
	 */
	if (lq.ap)
		psl_lq_apbuf_put(lq.ap);
	lq.ap = NULL;
	debugfs_remove(lq.dbg_link);
	debugfs_remove(lq.dbg);
	if (lq.fake)
		free_pages_exact(lq.fake, PSL_LQ_FAKE_SIZE);
	/* mappings hold their own page references (vm_insert_page) */
	free_page((unsigned long)lq.state);
}

module_init(psl_lq_init);
module_exit(psl_lq_exit);

MODULE_DESCRIPTION("LiteQueue /dev/lq ABI (clean-room, stage B)");
MODULE_LICENSE("GPL");
