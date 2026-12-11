// SPDX-License-Identifier: GPL-2.0
/*
 * psl_vivian_pci - B1: PCI driver of the Vivian co-processor endpoint.
 *
 * Specification (clean room, see the header of docs/driver-plan.md):
 *   docs/driver-plan.md 2 (binding, discovery, remove order) and 3 (probe
 *   order, BAR checks, iATU, MSI, lifecycle, stall);
 *   docs/device-spec.md 1 (PCI identity, MSI rules), 2 (region table),
 *   3.3 (iATU register layout, reference windows), 5.5 (vector map);
 *   docs/p0-dep-copro_pcie.md (C)1-8, 11.
 * Interface: include/psl_vivian.h.
 *
 * Probe (externally visible order, driver-plan 3):
 *   1. pcim_enable_device; BAR0/2/4 must be memory BARs of at least
 *      0x9000 / 0x4000 / 0x8000000 bytes (the stock driver does not check;
 *      we do) and are mapped whole.
 *   2. 32-bit DMA mask (streaming + coherent); bus master.
 *   3. inbound iATU: disable the 9 regions we use, then program the 9
 *      reference windows (device-spec 3.3) with the same register order and
 *      values as the stock driver: LOWER/UPPER_BASE (BAR bus address +
 *      offset), LOWER/UPPER_TARGET, CTRL1 |= INCREASE_REGION_SIZE (TYPE =
 *      MEM), LIMIT/UPPER_LIMIT, CTRL2 &= ~MATCH_MODE, CTRL2 |= REGION_EN,
 *      then CTRL2 is read back: EN clear -> -EIO (iatu_strict=1, default),
 *      all ones -> -ENODEV (link down). The stock driver also clears
 *      regions 9..31 (24..31 land in the mailbox block); we do not
 *      ((C)5, device-spec 14.3 N10).
 *   4. exactly 32 MSI vectors (pci_alloc_irq_vectors(32, 32, MSI)).
 *   5. pci_save_state, debugfs psl_vivian/{stall,info}, auxiliary devices
 *      psl_vivian.{ipc,virtio,lq}.
 * Remove: chain PSL_VIVIAN_EVT_REMOVE, delete lq -> virtio -> ipc (the
 * mailbox driver deletes psl_vivian.liteipc in its own remove), free the
 * vectors; pcim releases the mappings and disables the device. A PCI
 * remove + rescan is a new link cycle (device-spec 1.1).
 *
 * Not reproduced (driver-plan 3): interconnect votes, ipc_logging/trace
 * reporting, msm_pcie event/error registration, wake GPIO, pci_lsm_*
 * dmabuf interface. Runtime PM/suspend is out of P3 scope (orchestrator
 * decision); the CPUSS handshake is therefore not implemented here.
 */
#include <linux/atomic.h>
#include <linux/auxiliary_bus.h>
#include <linux/debugfs.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/notifier.h>
#include <linux/pci.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"

static bool iatu_strict = true;
module_param(iatu_strict, bool, 0444);
MODULE_PARM_DESC(iatu_strict,
		 "fail probe when an iATU window does not read back enabled (default 1; 0 for device models without iATU semantics)");

/* Minimum BAR lengths implied by the accesses (device-spec 1, driver-plan 3). */
#define PSL_BAR0_MIN	0x9000UL
#define PSL_BAR2_MIN	0x4000UL
#define PSL_BAR4_MIN	0x8000000UL

/* DesignWare unrolled iATU, inbound block of region n (device-spec 3.3, (C)4). */
#define IATU_IB(n)			(0x5100 + (n) * 0x200)
#define IATU_CTRL1			0x00
#define IATU_CTRL2			0x04
#define IATU_LOWER_BASE			0x08
#define IATU_UPPER_BASE			0x0c
#define IATU_LIMIT			0x10
#define IATU_LOWER_TARGET		0x14
#define IATU_UPPER_TARGET		0x18
#define IATU_UPPER_LIMIT		0x20
#define IATU_CTRL1_TYPE			GENMASK(4, 0)	/* 0 = MEM */
#define IATU_CTRL1_INCREASE_SIZE	BIT(13)
#define IATU_CTRL2_MATCH_MODE		BIT(30)		/* 0 = address match */
#define IATU_CTRL2_REGION_EN		BIT(31)

/* Reference windows, region number = index (device-spec 3.3). */
static const struct psl_iatu_win {
	u8 bar;
	u32 off;
	u64 target;
	u32 size;
} psl_iatu_ref[PSL_VIVIAN_NR_IATU] = {
	{ 2, 0x0000000, 0x040000000ULL, 0x0001000 },	/* SCP_PLC */
	{ 2, 0x0001000, 0x040613000ULL, 0x0001000 },	/* A55_PLC1 */
	{ 2, 0x0002000, 0x040800000ULL, 0x0001000 },	/* SH_PLC0 */
	{ 2, 0x0003000, 0x040801000ULL, 0x0001000 },	/* SH_PLC1 */
	{ 4, 0x0000000, 0x201c00000ULL, 0x0200000 },	/* DSP_LOG */
	{ 4, 0x0200000, 0x020400000ULL, 0x0020000 },	/* SENSOR_HUB_SRAM */
	{ 4, 0x0220000, 0x27fc00000ULL, 0x0200000 },	/* SENSOR_HUB_DDR */
	{ 4, 0x0420000, 0x040208000ULL, 0x0001000 },	/* CPUSS */
	{ 4, 0x0421000, 0x20c421000ULL, 0x7bdf000 },	/* DDR window up to BAR4 end */
};

/* Region table (device-spec 2): ids as in include/psl_vivian.h. */
static const struct psl_rgn {
	u8 bar;
	u32 off;
	u32 size;
	u64 vaddr;
} psl_rgn[PSL_VIVIAN_NR_REGIONS] = {
	[PSL_VIVIAN_RGN_PORT_LOGIC]	 = { 0, 0x0000700, 0x000594, 0 },
	[PSL_VIVIAN_RGN_HDMA]		 = { 0, 0x0004000, 0x001000, 0 },
	[PSL_VIVIAN_RGN_IATU]		 = { 0, 0x0005000, 0x003000, 0 },
	[PSL_VIVIAN_RGN_PCIE_MAILBOX]	 = { 0, 0x0008000, 0x001000, 0 },
	[PSL_VIVIAN_RGN_SCP_PLC]	 = { 2, 0x0000000, 0x001000, 0x040000000ULL },
	[PSL_VIVIAN_RGN_A55_PLC1]	 = { 2, 0x0001000, 0x001000, 0x040613000ULL },
	[PSL_VIVIAN_RGN_SH_PLC0]	 = { 2, 0x0002000, 0x001000, 0x040800000ULL },
	[PSL_VIVIAN_RGN_SH_PLC1]	 = { 2, 0x0003000, 0x001000, 0x040801000ULL },
	[PSL_VIVIAN_RGN_DSP_LOG]	 = { 4, 0x0000000, 0x200000, 0x201c00000ULL },
	[PSL_VIVIAN_RGN_SENSOR_HUB_SRAM] = { 4, 0x0200000, 0x020000, 0x020400000ULL },
	[PSL_VIVIAN_RGN_SENSOR_HUB_DDR]	 = { 4, 0x0220000, 0x200000, 0x27fc00000ULL },
	[PSL_VIVIAN_RGN_CPUSS]		 = { 4, 0x0420000, 0x001000, 0x040208000ULL },
	[PSL_VIVIAN_RGN_DFX]		 = { 4, 0x6000000, 0x400000, 0x212000000ULL },
	[PSL_VIVIAN_RGN_HDMA_LL_WR]	 = { 4, 0x6400000, 0x080000, 0x212400000ULL },
	[PSL_VIVIAN_RGN_HDMA_LL_RD]	 = { 4, 0x6480000, 0x080000, 0x212480000ULL },
	[PSL_VIVIAN_RGN_A55_RSC_TBL]	 = { 4, 0x6500000, 0x002000, 0x212500000ULL },
	[PSL_VIVIAN_RGN_A55_VIRTIO_SM]	 = { 4, 0x6502000, 0xffe000, 0x212502000ULL },
	[PSL_VIVIAN_RGN_SH_RSC_TBL]	 = { 4, 0x7500000, 0x002000, 0x213500000ULL },
	[PSL_VIVIAN_RGN_SH_VIRTIO_SM]	 = { 4, 0x7502000, 0x6fe000, 0x213502000ULL },
	[PSL_VIVIAN_RGN_SH_LITEQUEUE_SM] = { 4, 0x7c00000, 0x400000, 0x213c00000ULL },
};

static const struct {
	u8 bar;
	resource_size_t min;
} psl_bars[] = { { 0, PSL_BAR0_MIN }, { 2, PSL_BAR2_MIN }, { 4, PSL_BAR4_MIN } };

struct psl_vivian {
	struct pci_dev *pdev;
	struct mutex lock;			/* provider slots, vector owners, stall */
	bool stalled;
	unsigned long flags;
#define PSL_VIVIAN_F_LINK_DOWN	0
#define PSL_VIVIAN_F_NOTIFIED	1
	struct atomic_notifier_head chain;
	struct work_struct link_work;
	void *prov[PSL_VIVIAN_NR_PROV];
	struct device *prov_dev[PSL_VIVIAN_NR_PROV];
	const char *vec_owner[PSL_VIVIAN_NR_VECTORS];
	void __iomem *bar[PCI_STD_NUM_BARS];
	u64 bar_bus[PCI_STD_NUM_BARS];		/* bus address (iATU base) */
	int nvec;
	bool iatu_ok;
	struct dentry *dbg;
	struct auxiliary_device *aux_ipc;
	struct auxiliary_device *aux_virtio;
	struct auxiliary_device *aux_lq;
};

struct psl_vivian_aux {
	struct auxiliary_device adev;
};

static struct pci_driver psl_vivian_pci_driver;

/* ------------------------------------------------------------- lookup */

struct psl_vivian *psl_vivian_from_dev(struct device *dev)
{
	for (; dev; dev = dev->parent) {
		if (dev->driver == &psl_vivian_pci_driver.driver)
			return pci_get_drvdata(to_pci_dev(dev));
	}
	return NULL;
}
EXPORT_SYMBOL_GPL(psl_vivian_from_dev);

struct pci_dev *psl_vivian_pdev(struct psl_vivian *v)
{
	return v->pdev;
}
EXPORT_SYMBOL_GPL(psl_vivian_pdev);

struct device *psl_vivian_dma_dev(struct psl_vivian *v)
{
	return &v->pdev->dev;
}
EXPORT_SYMBOL_GPL(psl_vivian_dma_dev);

struct dentry *psl_vivian_debugfs(struct psl_vivian *v)
{
	return IS_ERR_OR_NULL(v->dbg) ? NULL : v->dbg;
}
EXPORT_SYMBOL_GPL(psl_vivian_debugfs);

/* ------------------------------------------------------------ regions */

int psl_vivian_region(struct psl_vivian *v, enum psl_vivian_region_id id,
		      struct psl_vivian_region *r)
{
	const struct psl_rgn *g;

	if ((unsigned int)id >= PSL_VIVIAN_NR_REGIONS || !r)
		return -EINVAL;
	if (!v || !v->bar[0])
		return -ENODEV;
	g = &psl_rgn[id];
	r->virt = v->bar[g->bar] + g->off;
	r->phys = pci_resource_start(v->pdev, g->bar) + g->off;
	r->vaddr = g->vaddr;
	r->size = g->size;
	r->bar = g->bar;
	r->bar_off = g->off;
	return 0;
}
EXPORT_SYMBOL_GPL(psl_vivian_region);

void __iomem *psl_vivian_v2virt(struct psl_vivian *v, u64 va, size_t len)
{
	int i;

	if (!v || !v->bar[0] || !len)
		return NULL;
	for (i = 0; i < PSL_VIVIAN_NR_IATU; i++) {
		const struct psl_iatu_win *w = &psl_iatu_ref[i];

		if (va >= w->target && len <= w->size &&
		    va - w->target <= w->size - len)
			return v->bar[w->bar] + w->off + (va - w->target);
	}
	return NULL;
}
EXPORT_SYMBOL_GPL(psl_vivian_v2virt);

/* ---------------------------------------------------------------- MSI */

int psl_vivian_irq_claim(struct psl_vivian *v, unsigned int vector,
			 const char *owner)
{
	int ret = 0;

	if (vector >= PSL_VIVIAN_NR_VECTORS || !owner)
		return -EINVAL;
	mutex_lock(&v->lock);
	if (v->vec_owner[vector] && strcmp(v->vec_owner[vector], owner))
		ret = -EBUSY;
	else
		v->vec_owner[vector] = owner;
	mutex_unlock(&v->lock);
	if (ret)
		return ret;
	ret = psl_vivian_irq(v, vector);
	if (ret < 0)
		psl_vivian_irq_release(v, vector);
	return ret;
}
EXPORT_SYMBOL_GPL(psl_vivian_irq_claim);

void psl_vivian_irq_release(struct psl_vivian *v, unsigned int vector)
{
	if (vector >= PSL_VIVIAN_NR_VECTORS)
		return;
	mutex_lock(&v->lock);
	v->vec_owner[vector] = NULL;
	mutex_unlock(&v->lock);
}
EXPORT_SYMBOL_GPL(psl_vivian_irq_release);

int psl_vivian_irq(struct psl_vivian *v, unsigned int vector)
{
	if (vector >= PSL_VIVIAN_NR_VECTORS)
		return -EINVAL;
	if (v->nvec != PSL_VIVIAN_NR_VECTORS)
		return -ENODEV;
	return pci_irq_vector(v->pdev, vector);
}
EXPORT_SYMBOL_GPL(psl_vivian_irq);

/* ---------------------------------------------------------- DMA memory */

void *psl_vivian_dma_alloc(struct psl_vivian *v, size_t size,
			   dma_addr_t *dma, gfp_t gfp)
{
	return dma_alloc_attrs(&v->pdev->dev, size, dma, gfp, 0);
}
EXPORT_SYMBOL_GPL(psl_vivian_dma_alloc);

void psl_vivian_dma_free(struct psl_vivian *v, size_t size, void *cpu,
			 dma_addr_t dma)
{
	dma_free_attrs(&v->pdev->dev, size, cpu, dma, 0);
}
EXPORT_SYMBOL_GPL(psl_vivian_dma_free);

/* -------------------------------------------------- stall and events */

bool psl_vivian_stalled(struct psl_vivian *v)
{
	return READ_ONCE(v->stalled);
}
EXPORT_SYMBOL_GPL(psl_vivian_stalled);

void psl_vivian_set_stall(struct psl_vivian *v, bool stall)
{
	mutex_lock(&v->lock);
	if (READ_ONCE(v->stalled) == stall) {
		mutex_unlock(&v->lock);
		return;
	}
	WRITE_ONCE(v->stalled, stall);
	mutex_unlock(&v->lock);
	dev_info(&v->pdev->dev, "%s\n", stall ? "stalled" : "stall cleared");
	psl_vivian_notify(v, stall ? PSL_VIVIAN_EVT_STALL : PSL_VIVIAN_EVT_UNSTALL);
}
EXPORT_SYMBOL_GPL(psl_vivian_set_stall);

int psl_vivian_register_notifier(struct psl_vivian *v, struct notifier_block *nb)
{
	return atomic_notifier_chain_register(&v->chain, nb);
}
EXPORT_SYMBOL_GPL(psl_vivian_register_notifier);

int psl_vivian_unregister_notifier(struct psl_vivian *v, struct notifier_block *nb)
{
	return atomic_notifier_chain_unregister(&v->chain, nb);
}
EXPORT_SYMBOL_GPL(psl_vivian_unregister_notifier);

void psl_vivian_notify(struct psl_vivian *v, enum psl_vivian_event ev)
{
	atomic_notifier_call_chain(&v->chain, ev, v);
}
EXPORT_SYMBOL_GPL(psl_vivian_notify);

/* ---------------------------------------------------------- link state */

bool psl_vivian_link_down(struct psl_vivian *v)
{
	return test_bit(PSL_VIVIAN_F_LINK_DOWN, &v->flags);
}
EXPORT_SYMBOL_GPL(psl_vivian_link_down);

static void psl_vivian_link_work(struct work_struct *work)
{
	struct psl_vivian *v = container_of(work, struct psl_vivian, link_work);

	if (!test_and_set_bit(PSL_VIVIAN_F_NOTIFIED, &v->flags))
		psl_vivian_notify(v, PSL_VIVIAN_EVT_LINK_DOWN);
}

void psl_vivian_report_link_down(struct psl_vivian *v)
{
	u32 val;

	if (!v || psl_vivian_link_down(v))
		return;
	/* confirm: region 0 CTRL2 is never all ones while the link is up */
	val = readl(v->bar[0] + IATU_IB(0) + IATU_CTRL2);
	if (!PCI_POSSIBLE_ERROR(val))
		return;
	if (test_and_set_bit(PSL_VIVIAN_F_LINK_DOWN, &v->flags))
		return;
	dev_err(&v->pdev->dev,
		"link down (BAR0 reads all ones); recovery needs PCI remove + rescan\n");
	schedule_work(&v->link_work);
}
EXPORT_SYMBOL_GPL(psl_vivian_report_link_down);

/* ------------------------------------------------------ provider slots */

int psl_vivian_register_provider(struct psl_vivian *v,
				 enum psl_vivian_provider slot,
				 struct device *provider_dev, void *provider)
{
	int ret = 0;

	if ((unsigned int)slot >= PSL_VIVIAN_NR_PROV || !provider || !provider_dev)
		return -EINVAL;
	mutex_lock(&v->lock);
	if (v->prov[slot]) {
		ret = -EBUSY;
	} else {
		v->prov[slot] = provider;
		v->prov_dev[slot] = provider_dev;
	}
	mutex_unlock(&v->lock);
	return ret;
}
EXPORT_SYMBOL_GPL(psl_vivian_register_provider);

void psl_vivian_unregister_provider(struct psl_vivian *v,
				    enum psl_vivian_provider slot,
				    void *provider)
{
	if ((unsigned int)slot >= PSL_VIVIAN_NR_PROV)
		return;
	mutex_lock(&v->lock);
	if (v->prov[slot] == provider) {
		v->prov[slot] = NULL;
		v->prov_dev[slot] = NULL;
	}
	mutex_unlock(&v->lock);
}
EXPORT_SYMBOL_GPL(psl_vivian_unregister_provider);

void *psl_vivian_get_provider(struct device *consumer,
			      enum psl_vivian_provider slot)
{
	struct psl_vivian *v = psl_vivian_from_dev(consumer);
	void *p;

	if (!v || (unsigned int)slot >= PSL_VIVIAN_NR_PROV)
		return ERR_PTR(-ENODEV);
	mutex_lock(&v->lock);
	p = v->prov[slot];
	/* no link from a provider to itself (it may use its own helpers) */
	if (p && v->prov_dev[slot] != consumer &&
	    !device_link_add(consumer, v->prov_dev[slot],
			     DL_FLAG_AUTOREMOVE_CONSUMER))
		dev_warn(consumer, "no device link to %s\n",
			 dev_name(v->prov_dev[slot]));
	mutex_unlock(&v->lock);
	return p ? p : ERR_PTR(-EPROBE_DEFER);
}
EXPORT_SYMBOL_GPL(psl_vivian_get_provider);

/* --------------------------------------------------- auxiliary devices */

static void psl_vivian_aux_release(struct device *dev)
{
	struct auxiliary_device *adev = to_auxiliary_dev(dev);

	kfree(container_of(adev, struct psl_vivian_aux, adev));
}

struct auxiliary_device *psl_vivian_aux_create(struct device *parent,
					       const char *name, u32 id)
{
	struct psl_vivian_aux *a;
	int ret;

	a = kzalloc(sizeof(*a), GFP_KERNEL);
	if (!a)
		return ERR_PTR(-ENOMEM);
	a->adev.name = name;
	a->adev.id = id;
	a->adev.dev.parent = parent;
	a->adev.dev.release = psl_vivian_aux_release;
	ret = auxiliary_device_init(&a->adev);
	if (ret) {
		kfree(a);
		return ERR_PTR(ret);
	}
	ret = __auxiliary_device_add(&a->adev, PSL_VIVIAN_AUX_MODNAME);
	if (ret) {
		auxiliary_device_uninit(&a->adev);	/* releases a */
		return ERR_PTR(ret);
	}
	return &a->adev;
}
EXPORT_SYMBOL_GPL(psl_vivian_aux_create);

void psl_vivian_aux_destroy(struct auxiliary_device *adev)
{
	if (IS_ERR_OR_NULL(adev))
		return;
	auxiliary_device_delete(adev);
	auxiliary_device_uninit(adev);
}
EXPORT_SYMBOL_GPL(psl_vivian_aux_destroy);

/* --------------------------------------------------------------- iATU */

static int psl_vivian_iatu_program(struct psl_vivian *v)
{
	void __iomem *iatu = v->bar[0];
	struct device *dev = &v->pdev->dev;
	unsigned int i;
	u32 val;

	/* (C)5: first disable every region that is about to be used */
	for (i = 0; i < PSL_VIVIAN_NR_IATU; i++) {
		void __iomem *r = iatu + IATU_IB(i);

		val = readl(r + IATU_CTRL2);
		writel(val & ~IATU_CTRL2_REGION_EN, r + IATU_CTRL2);
		val = readl(r + IATU_CTRL2);
		if (PCI_POSSIBLE_ERROR(val)) {
			dev_err(dev, "iATU reads all ones: link down\n");
			return -ENODEV;
		}
	}

	for (i = 0; i < PSL_VIVIAN_NR_IATU; i++) {
		const struct psl_iatu_win *w = &psl_iatu_ref[i];
		void __iomem *r = iatu + IATU_IB(i);
		u64 base = v->bar_bus[w->bar] + w->off;
		u64 limit = base + w->size - 1;

		writel(lower_32_bits(base), r + IATU_LOWER_BASE);
		writel(upper_32_bits(base), r + IATU_UPPER_BASE);
		writel(lower_32_bits(w->target), r + IATU_LOWER_TARGET);
		writel(upper_32_bits(w->target), r + IATU_UPPER_TARGET);
		val = readl(r + IATU_CTRL1);
		writel((val & ~IATU_CTRL1_TYPE) | IATU_CTRL1_INCREASE_SIZE,
		       r + IATU_CTRL1);
		writel(lower_32_bits(limit), r + IATU_LIMIT);
		writel(upper_32_bits(limit), r + IATU_UPPER_LIMIT);
		val = readl(r + IATU_CTRL2);
		writel(val & ~IATU_CTRL2_MATCH_MODE, r + IATU_CTRL2);
		val = readl(r + IATU_CTRL2);
		writel(val | IATU_CTRL2_REGION_EN, r + IATU_CTRL2);
		val = readl(r + IATU_CTRL2);
		if (PCI_POSSIBLE_ERROR(val)) {
			dev_err(dev, "iATU region %u reads all ones: link down\n", i);
			return -ENODEV;
		}
		if (!(val & IATU_CTRL2_REGION_EN)) {
			if (iatu_strict) {
				dev_err(dev, "iATU region %u not enabled (CTRL2 0x%08x)\n",
					i, val);
				return -EIO;
			}
			dev_warn_once(dev,
				      "iATU region %u reads back CTRL2 0x%08x (iatu_strict=0: continuing)\n",
				      i, val);
		}
	}
	v->iatu_ok = true;
	dev_info(dev, "iATU: %u inbound windows, BAR2 bus 0x%llx, BAR4 bus 0x%llx\n",
		 PSL_VIVIAN_NR_IATU, v->bar_bus[2], v->bar_bus[4]);
	return 0;
}

/* ------------------------------------------------------------ debugfs */

static int psl_vivian_stall_get(void *data, u64 *val)
{
	*val = psl_vivian_stalled(data);
	return 0;
}

static int psl_vivian_stall_set(void *data, u64 val)
{
	if (val > 1)
		return -EINVAL;
	psl_vivian_set_stall(data, val);
	return 0;
}
DEFINE_DEBUGFS_ATTRIBUTE(psl_vivian_stall_fops, psl_vivian_stall_get,
			 psl_vivian_stall_set, "%llu\n");

static int psl_vivian_info_show(struct seq_file *m, void *unused)
{
	struct psl_vivian *v = m->private;
	unsigned int i;

	seq_printf(m, "target %s link_down %d stalled %d msi %d iatu_ok %d\n",
		   PSL_TARGET_NAME, psl_vivian_link_down(v), psl_vivian_stalled(v),
		   v->nvec, v->iatu_ok);
	for (i = 0; i < PCI_STD_NUM_BARS; i++) {
		if (!v->bar[i])
			continue;
		seq_printf(m, "bar%u bus 0x%llx len 0x%llx\n", i, v->bar_bus[i],
			   (u64)pci_resource_len(v->pdev, i));
	}
	for (i = 0; i < PSL_VIVIAN_NR_IATU; i++) {
		void __iomem *r = v->bar[0] + IATU_IB(i);

		seq_printf(m, "iatu%u ctrl1 0x%08x ctrl2 0x%08x base 0x%08x%08x limit 0x%08x%08x target 0x%08x%08x\n",
			   i, readl(r + IATU_CTRL1), readl(r + IATU_CTRL2),
			   readl(r + IATU_UPPER_BASE), readl(r + IATU_LOWER_BASE),
			   readl(r + IATU_UPPER_LIMIT), readl(r + IATU_LIMIT),
			   readl(r + IATU_UPPER_TARGET), readl(r + IATU_LOWER_TARGET));
	}
	mutex_lock(&v->lock);
	for (i = 0; i < PSL_VIVIAN_NR_VECTORS; i++) {
		if (v->vec_owner[i])
			seq_printf(m, "vector %u irq %d owner %s\n", i,
				   pci_irq_vector(v->pdev, i), v->vec_owner[i]);
	}
	for (i = 0; i < PSL_VIVIAN_NR_PROV; i++)
		seq_printf(m, "provider %u %s\n", i,
			   v->prov_dev[i] ? dev_name(v->prov_dev[i]) : "-");
	mutex_unlock(&v->lock);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_vivian_info);

static void psl_vivian_debugfs_init(struct psl_vivian *v)
{
	char name[48];

	v->dbg = debugfs_create_dir("psl_vivian", NULL);
	if (IS_ERR(v->dbg)) {
		snprintf(name, sizeof(name), "psl_vivian-%s", pci_name(v->pdev));
		v->dbg = debugfs_create_dir(name, NULL);
	}
	if (IS_ERR(v->dbg)) {
		v->dbg = NULL;
		return;
	}
	debugfs_create_file_unsafe("stall", 0644, v->dbg, v, &psl_vivian_stall_fops);
	debugfs_create_file("info", 0444, v->dbg, v, &psl_vivian_info_fops);
}

/* ------------------------------------------------------------ PCI driver */

static int psl_vivian_map_bars(struct psl_vivian *v)
{
	struct pci_dev *pdev = v->pdev;
	void __iomem * const *tbl;
	struct pci_bus_region region;
	unsigned int i;
	int ret;

	for (i = 0; i < ARRAY_SIZE(psl_bars); i++) {
		unsigned int b = psl_bars[i].bar;

		if (!(pci_resource_flags(pdev, b) & IORESOURCE_MEM) ||
		    pci_resource_len(pdev, b) < psl_bars[i].min) {
			dev_err(&pdev->dev,
				"BAR%u: need a memory BAR of >= 0x%llx bytes (flags 0x%lx len 0x%llx)\n",
				b, (u64)psl_bars[i].min, pci_resource_flags(pdev, b),
				(u64)pci_resource_len(pdev, b));
			return -ENODEV;
		}
	}
	ret = pcim_iomap_regions(pdev, BIT(0) | BIT(2) | BIT(4), KBUILD_MODNAME);
	if (ret) {
		dev_err(&pdev->dev, "cannot map BARs: %d\n", ret);
		return ret;
	}
	tbl = pcim_iomap_table(pdev);
	if (!tbl)
		return -ENOMEM;
	for (i = 0; i < ARRAY_SIZE(psl_bars); i++) {
		unsigned int b = psl_bars[i].bar;

		v->bar[b] = tbl[b];
		if (!v->bar[b])
			return -ENOMEM;
		pcibios_resource_to_bus(pdev->bus, &region, &pdev->resource[b]);
		v->bar_bus[b] = region.start;
	}
	return 0;
}

static int psl_vivian_probe(struct pci_dev *pdev, const struct pci_device_id *id)
{
	u32 aux_id = (pci_domain_nr(pdev->bus) << 16) | pci_dev_id(pdev);
	struct device *dev = &pdev->dev;
	struct psl_vivian *v;
	int ret;

	ret = pcim_enable_device(pdev);
	if (ret)
		return ret;
	v = kzalloc(sizeof(*v), GFP_KERNEL);
	if (!v)
		return -ENOMEM;
	v->pdev = pdev;
	mutex_init(&v->lock);
	ATOMIC_INIT_NOTIFIER_HEAD(&v->chain);
	INIT_WORK(&v->link_work, psl_vivian_link_work);

	ret = psl_vivian_map_bars(v);
	if (ret)
		goto err_free;

	ret = dma_set_mask(dev, DMA_BIT_MASK(PSL_VIVIAN_DMA_BITS));
	if (!ret)
		ret = dma_set_coherent_mask(dev, DMA_BIT_MASK(PSL_VIVIAN_DMA_BITS));
	if (ret) {
		dev_err(dev, "no 32-bit DMA: %d\n", ret);
		goto err_free;
	}
	pci_set_master(pdev);

	ret = psl_vivian_iatu_program(v);
	if (ret)
		goto err_free;

	ret = pci_alloc_irq_vectors(pdev, PSL_VIVIAN_NR_VECTORS,
				    PSL_VIVIAN_NR_VECTORS, PCI_IRQ_MSI);
	if (ret != PSL_VIVIAN_NR_VECTORS) {
		dev_err(dev, "need %d MSI vectors: %d\n", PSL_VIVIAN_NR_VECTORS, ret);
		if (ret >= 0) {
			pci_free_irq_vectors(pdev);
			ret = -ENOSPC;
		}
		goto err_free;
	}
	v->nvec = ret;
	pci_save_state(pdev);
	pci_set_drvdata(pdev, v);
	psl_vivian_debugfs_init(v);

	/* children last: they may probe synchronously and use v */
	v->aux_ipc = psl_vivian_aux_create(dev, PSL_VIVIAN_AUX_IPC, aux_id);
	if (IS_ERR(v->aux_ipc)) {
		ret = PTR_ERR(v->aux_ipc);
		v->aux_ipc = NULL;
		goto err_aux;
	}
	v->aux_virtio = psl_vivian_aux_create(dev, PSL_VIVIAN_AUX_VIRTIO, aux_id);
	if (IS_ERR(v->aux_virtio)) {
		ret = PTR_ERR(v->aux_virtio);
		v->aux_virtio = NULL;
		goto err_aux;
	}
	v->aux_lq = psl_vivian_aux_create(dev, PSL_VIVIAN_AUX_LQ, aux_id);
	if (IS_ERR(v->aux_lq)) {
		ret = PTR_ERR(v->aux_lq);
		v->aux_lq = NULL;
		goto err_aux;
	}
	dev_info(dev, "psl_vivian_pci bound (%s target): %d MSI vectors, aux id 0x%x\n",
		 PSL_TARGET_NAME, v->nvec, aux_id);
	return 0;

err_aux:
	psl_vivian_aux_destroy(v->aux_lq);
	psl_vivian_aux_destroy(v->aux_virtio);
	psl_vivian_aux_destroy(v->aux_ipc);
	debugfs_remove(v->dbg);
	pci_set_drvdata(pdev, NULL);
	pci_free_irq_vectors(pdev);
err_free:
	kfree(v);
	return ret;
}

static void psl_vivian_remove(struct pci_dev *pdev)
{
	struct psl_vivian *v = pci_get_drvdata(pdev);
	unsigned int i;

	psl_vivian_notify(v, PSL_VIVIAN_EVT_REMOVE);
	/* driver-plan 2: lq -> virtio -> (liteipc, by mbox) -> ipc */
	psl_vivian_aux_destroy(v->aux_lq);
	psl_vivian_aux_destroy(v->aux_virtio);
	psl_vivian_aux_destroy(v->aux_ipc);
	cancel_work_sync(&v->link_work);
	debugfs_remove(v->dbg);
	for (i = 0; i < PSL_VIVIAN_NR_VECTORS; i++)
		WARN(v->vec_owner[i], "vector %u still owned by %s\n", i,
		     v->vec_owner[i]);
	for (i = 0; i < PSL_VIVIAN_NR_PROV; i++)
		WARN(v->prov[i], "provider slot %u still registered\n", i);
	pci_free_irq_vectors(pdev);
	pci_set_drvdata(pdev, NULL);
	dev_info(&pdev->dev, "psl_vivian_pci unbound\n");
	kfree(v);
}

static const struct pci_device_id psl_vivian_ids[] = {
	{ PCI_DEVICE(PSL_VIVIAN_VENDOR_ID, PSL_VIVIAN_DEVICE_ID) },
	{ PCI_DEVICE(PSL_VIVIAN_ALT_VENDOR_ID, PSL_VIVIAN_ALT_DEVICE_ID) },
	{ }
};
MODULE_DEVICE_TABLE(pci, psl_vivian_ids);

static struct pci_driver psl_vivian_pci_driver = {
	.name = "psl_vivian_pci",
	.id_table = psl_vivian_ids,
	.probe = psl_vivian_probe,
	.remove = psl_vivian_remove,
};
module_pci_driver(psl_vivian_pci_driver);

MODULE_DESCRIPTION("Vivian co-processor PCIe endpoint (clean-room, stage B)");
MODULE_LICENSE("GPL");
