// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_vivian_hdma - glue between the Vivian endpoint and the dw-edma core.
 *
 * Specification (clean room): docs/b6-hdma-spec.md 2.1/2.2 (register block
 * and linked-list regions), 2.5 (interrupts), 5.2/5.3 (fit of the mainline
 * driver). Design: docs/b6-driver.md.
 *
 * The endpoint carries a DesignWare HDMA engine (native register map) whose
 * channels 0..2 of both directions are programmed by the AP through BAR0: a
 * remote setup in dw-edma terms (DW_EDMA_CHIP_LOCAL clear). dw-edma-pcie
 * cannot be used because the PCI function is bound by psl_vivian_pci, which
 * also owns the BAR mappings and the 32 MSI vectors. This driver describes
 * the engine in a struct dw_edma_chip and hands it to dw_edma_probe():
 *   registers   region PSL_VIVIAN_RGN_HDMA (BAR0 + 0x4000)
 *   LL memory   0x8000 bytes per channel in PSL_VIVIAN_RGN_HDMA_LL_WR/_RD
 *               (BAR4, Vivian memory behind the inbound iATU); the engine
 *               gets the PCI bus address of each block
 *   interrupts  one MSI vector per channel: 0..2 (write channels) and 5..7
 *               (read channels), or vector 0 for all with nr_irqs=1
 *   data        both ends of a transfer come from the dmaengine client
 *               (Vivian address in dma_slave_config, AP memory in the
 *               scatterlist); no data regions and no pci_address() hook
 *
 * The dmaengine device is the PCI device, like with dw-edma-pcie: clients
 * map their buffers with chan->device->dev and get its DMA mask and IOMMU
 * context. What dw_edma_probe() allocates with devm on that device is put
 * in a devres group which is released when this driver unbinds.
 *
 * Binding: nothing in psl_vivian_pci knows about HDMA. This module adds an
 * auxiliary device "psl_vivian.hdma.<n>" below every endpoint bound to
 * psl_vivian_pci (PCI bus notifier) and deletes it before the endpoint's
 * driver is removed; both run under the endpoint's device lock.
 */
#include <linux/auxiliary_bus.h>
#include <linux/device.h>
#include <linux/dma/edma.h>
#include <linux/idr.h>
#include <linux/list.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/notifier.h>
#include <linux/pci.h>
#include <linux/slab.h>

#include "psl_vivian.h"

#define PSL_HDMA_AUX_NAME	"hdma"
#define PSL_HDMA_NR_CH		3	/* AP-programmed channels per direction */
#define PSL_HDMA_LL_SZ		0x8000	/* linked-list memory per channel */

/*
 * Offsets inside the register block (layout of mainline
 * drivers/dma/dw-edma/dw-hdma-v0-regs.h, struct dw_hdma_v0_regs): channel n
 * at n * 0x200, write direction at +0x000, read direction at +0x100, and
 * msi_msgdata inside struct dw_hdma_v0_ch_regs. Used for the multi-MSI
 * message fix-up below, nothing else.
 */
#define PSL_HDMA_CH_STRIDE	0x200
#define PSL_HDMA_RD_OFF		0x100
#define PSL_HDMA_MSI_MSGDATA	0x0a8

static unsigned int psl_hdma_nr_irqs = 2 * PSL_HDMA_NR_CH;
module_param_named(nr_irqs, psl_hdma_nr_irqs, uint, 0444);
MODULE_PARM_DESC(nr_irqs,
		 "MSI vectors: 6 = one per channel (default), 1 = one shared by all channels");

/* dw-edma irq number (write channels first) -> MSI vector of the endpoint */
static const u8 psl_hdma_vector[2 * PSL_HDMA_NR_CH] = { 0, 1, 2, 5, 6, 7 };

struct psl_hdma {
	struct psl_vivian *v;
	struct dw_edma_chip chip;
	unsigned int nr_claimed;
};

/*
 * MSI message of a channel with more than one vector.
 *
 * The endpoint has 32 vectors from one PCI MSI capability (multi-MSI), so
 * all of them share a single struct msi_desc and only the first vector's
 * message is written to the device. get_cached_msi_msg(), which dw-edma
 * uses per IRQ in dw_edma_irq_request(), therefore returns the message of
 * vector 0 for every one of our vectors, and every channel would raise its
 * completion on vector 0 - where only the write-channel handler runs, so a
 * read channel would never complete. (With MSI-X, or one vector per
 * capability, the core's values are already right.)
 *
 * Multi-MSI devices form the message of vector n themselves, by setting the
 * low bits of the data word: data = base_data | n (the base data has those
 * bits clear, which pci_alloc_irq_vectors() guarantees by aligning the
 * block). The engine writes msi_msgdata verbatim, so the glue applies that
 * rule itself: after dw_edma_probe() it ORs the vector number of each
 * channel into the msi_msgdata the core wrote. The address is identical for
 * all vectors (the MSI controller's doorbell), so only the data changes.

 */
static void psl_hdma_fix_msi_data(struct psl_hdma *h)
{
	void __iomem *reg = h->chip.reg_base;
	unsigned int i;
	u32 base;

	if (h->chip.nr_irqs < 2)
		return;		/* one shared vector: the core's message is used */
	/* one vector per channel: channel i got the IRQ of psl_hdma_vector[i] */
	base = readl(reg + PSL_HDMA_MSI_MSGDATA);	/* write channel 0 */
	for (i = 0; i < 2 * PSL_HDMA_NR_CH; i++) {
		unsigned int ch = i % PSL_HDMA_NR_CH;
		void __iomem *p = reg + ch * PSL_HDMA_CH_STRIDE +
				  (i < PSL_HDMA_NR_CH ? 0 : PSL_HDMA_RD_OFF) +
				  PSL_HDMA_MSI_MSGDATA;

		writel(base | psl_hdma_vector[i], p);
	}
	dev_info(h->chip.dev,
		 "MSI data 0x%08x | vector (multi-MSI: one message for all vectors)\n",
		 base);
}

static int psl_hdma_irq_vector(struct device *dev, unsigned int nr)
{
	struct psl_vivian *v = psl_vivian_from_dev(dev);

	if (!v || nr >= ARRAY_SIZE(psl_hdma_vector))
		return -EINVAL;
	return psl_vivian_irq(v, psl_hdma_vector[nr]);
}

static const struct dw_edma_plat_ops psl_hdma_plat_ops = {
	.irq_vector = psl_hdma_irq_vector,
};

static int psl_hdma_ll_regions(struct psl_hdma *h, enum psl_vivian_region_id id,
			       struct dw_edma_region *ll)
{
	struct pci_dev *pdev = psl_vivian_pdev(h->v);
	struct pci_bus_region bus;
	struct psl_vivian_region r;
	unsigned int i;
	int ret;

	ret = psl_vivian_region(h->v, id, &r);
	if (ret)
		return ret;
	if (r.size < PSL_HDMA_NR_CH * PSL_HDMA_LL_SZ)
		return -ENXIO;
	pcibios_resource_to_bus(pdev->bus, &bus, &pdev->resource[r.bar]);
	for (i = 0; i < PSL_HDMA_NR_CH; i++) {
		ll[i].vaddr.io = r.virt + i * PSL_HDMA_LL_SZ;
		ll[i].paddr = bus.start + r.bar_off + i * PSL_HDMA_LL_SZ;
		ll[i].sz = PSL_HDMA_LL_SZ;
	}
	return 0;
}

static void psl_hdma_release_vectors(struct psl_hdma *h)
{
	while (h->nr_claimed)
		psl_vivian_irq_release(h->v, psl_hdma_vector[--h->nr_claimed]);
}

static int psl_hdma_probe(struct auxiliary_device *adev,
			  const struct auxiliary_device_id *id)
{
	struct psl_vivian *v = psl_vivian_from_adev(adev);
	struct dw_edma_chip *chip;
	struct psl_vivian_region r;
	struct psl_hdma *h;
	struct device *dev;
	int ret;

	if (!v)
		return -ENODEV;
	if (psl_hdma_nr_irqs != 1 &&
	    psl_hdma_nr_irqs != ARRAY_SIZE(psl_hdma_vector))
		return dev_err_probe(&adev->dev, -EINVAL,
				     "nr_irqs must be 1 or %zu\n",
				     ARRAY_SIZE(psl_hdma_vector));
	dev = &psl_vivian_pdev(v)->dev;
	h = devm_kzalloc(&adev->dev, sizeof(*h), GFP_KERNEL);
	if (!h)
		return -ENOMEM;
	h->v = v;

	chip = &h->chip;
	chip->dev = dev;
	chip->ops = &psl_hdma_plat_ops;
	chip->nr_irqs = psl_hdma_nr_irqs;
	chip->mf = EDMA_MF_HDMA_NATIVE;
	chip->flags = 0;		/* remote setup: not DW_EDMA_CHIP_LOCAL */
	ret = psl_vivian_region(v, PSL_VIVIAN_RGN_HDMA, &r);
	if (ret)
		return ret;
	chip->reg_base = r.virt;
	chip->ll_wr_cnt = PSL_HDMA_NR_CH;
	chip->ll_rd_cnt = PSL_HDMA_NR_CH;
	ret = psl_hdma_ll_regions(h, PSL_VIVIAN_RGN_HDMA_LL_WR, chip->ll_region_wr);
	if (!ret)
		ret = psl_hdma_ll_regions(h, PSL_VIVIAN_RGN_HDMA_LL_RD,
					  chip->ll_region_rd);
	if (ret)
		return ret;

	for (; h->nr_claimed < psl_hdma_nr_irqs; h->nr_claimed++) {
		ret = psl_vivian_irq_claim(v, psl_hdma_vector[h->nr_claimed],
					   KBUILD_MODNAME);
		if (ret < 0)
			goto err_vectors;
	}

	if (!devres_open_group(dev, h, GFP_KERNEL)) {
		ret = -ENOMEM;
		goto err_vectors;
	}
	ret = dw_edma_probe(chip);
	devres_close_group(dev, h);
	if (ret) {
		dev_err(&adev->dev, "dw_edma_probe: %d\n", ret);
		goto err_group;
	}
	psl_hdma_fix_msi_data(h);
	auxiliary_set_drvdata(adev, h);
	dev_info(&adev->dev,
		 "HDMA: %u write + %u read channels, %u MSI vector(s), LL at bus 0x%llx / 0x%llx\n",
		 chip->ll_wr_cnt, chip->ll_rd_cnt, psl_hdma_nr_irqs,
		 chip->ll_region_wr[0].paddr, chip->ll_region_rd[0].paddr);
	return 0;

err_group:
	devres_release_group(dev, h);
err_vectors:
	psl_hdma_release_vectors(h);
	return ret;
}

static void psl_hdma_remove(struct auxiliary_device *adev)
{
	struct psl_hdma *h = auxiliary_get_drvdata(adev);

	dw_edma_remove(&h->chip);
	devres_release_group(h->chip.dev, h);
	psl_hdma_release_vectors(h);
}

static const struct auxiliary_device_id psl_hdma_aux_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_HDMA_AUX_NAME) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_hdma_aux_ids);

static struct auxiliary_driver psl_hdma_aux_driver = {
	.probe = psl_hdma_probe,
	.remove = psl_hdma_remove,
	.id_table = psl_hdma_aux_ids,
};

/* One auxiliary device below every endpoint bound to psl_vivian_pci. */
struct psl_hdma_link {
	struct list_head node;
	struct device *parent;
	struct auxiliary_device *adev;
	int id;
};

static DEFINE_MUTEX(psl_hdma_links_lock);
static LIST_HEAD(psl_hdma_links);
static DEFINE_IDA(psl_hdma_link_ida);

static struct psl_hdma_link *psl_hdma_link_find(struct device *parent)
{
	struct psl_hdma_link *l;

	list_for_each_entry(l, &psl_hdma_links, node)
		if (l->parent == parent)
			return l;
	return NULL;
}

static void psl_hdma_link_free(struct psl_hdma_link *l)
{
	list_del(&l->node);
	psl_vivian_aux_destroy(l->adev);
	ida_free(&psl_hdma_link_ida, l->id);
	kfree(l);
}

static void psl_hdma_link_add(struct device *parent)
{
	struct psl_vivian *v = psl_vivian_from_dev(parent);
	struct psl_hdma_link *l;

	/* only the endpoint itself, not a device below it */
	if (!v || &psl_vivian_pdev(v)->dev != parent)
		return;
	mutex_lock(&psl_hdma_links_lock);
	if (psl_hdma_link_find(parent))
		goto unlock;
	l = kzalloc(sizeof(*l), GFP_KERNEL);
	if (!l)
		goto unlock;
	l->parent = parent;
	l->id = ida_alloc(&psl_hdma_link_ida, GFP_KERNEL);
	if (l->id < 0)
		goto err_free;
	l->adev = psl_vivian_aux_create(parent, PSL_HDMA_AUX_NAME, l->id);
	if (IS_ERR(l->adev)) {
		dev_err(parent, "no %s auxiliary device: %pe\n",
			PSL_HDMA_AUX_NAME, l->adev);
		goto err_ida;
	}
	list_add_tail(&l->node, &psl_hdma_links);
	goto unlock;
err_ida:
	ida_free(&psl_hdma_link_ida, l->id);
err_free:
	kfree(l);
unlock:
	mutex_unlock(&psl_hdma_links_lock);
}

static void psl_hdma_link_del(struct device *parent)
{
	struct psl_hdma_link *l;

	mutex_lock(&psl_hdma_links_lock);
	l = psl_hdma_link_find(parent);
	if (l)
		psl_hdma_link_free(l);
	mutex_unlock(&psl_hdma_links_lock);
}

static int psl_hdma_pci_event(struct notifier_block *nb, unsigned long action,
			      void *data)
{
	switch (action) {
	case BUS_NOTIFY_BOUND_DRIVER:
		psl_hdma_link_add(data);
		break;
	case BUS_NOTIFY_UNBIND_DRIVER:
		psl_hdma_link_del(data);
		break;
	}
	return NOTIFY_DONE;
}

static struct notifier_block psl_hdma_pci_nb = {
	.notifier_call = psl_hdma_pci_event,
};

static int __init psl_hdma_init(void)
{
	struct pci_dev *pdev = NULL;
	int ret;

	ret = auxiliary_driver_register(&psl_hdma_aux_driver);
	if (ret)
		return ret;
	ret = bus_register_notifier(&pci_bus_type, &psl_hdma_pci_nb);
	if (ret) {
		auxiliary_driver_unregister(&psl_hdma_aux_driver);
		return ret;
	}
	for_each_pci_dev(pdev) {
		device_lock(&pdev->dev);
		psl_hdma_link_add(&pdev->dev);
		device_unlock(&pdev->dev);
	}
	return 0;
}
module_init(psl_hdma_init);

static void __exit psl_hdma_exit(void)
{
	struct psl_hdma_link *l, *tmp;

	bus_unregister_notifier(&pci_bus_type, &psl_hdma_pci_nb);
	mutex_lock(&psl_hdma_links_lock);
	list_for_each_entry_safe(l, tmp, &psl_hdma_links, node)
		psl_hdma_link_free(l);
	mutex_unlock(&psl_hdma_links_lock);
	auxiliary_driver_unregister(&psl_hdma_aux_driver);
	ida_destroy(&psl_hdma_link_ida);
}
module_exit(psl_hdma_exit);

MODULE_DESCRIPTION("Vivian endpoint HDMA glue for the dw-edma core");
MODULE_LICENSE("GPL");
