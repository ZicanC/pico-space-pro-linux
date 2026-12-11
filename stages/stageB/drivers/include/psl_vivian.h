/* SPDX-License-Identifier: GPL-2.0 */
/*
 * psl_vivian.h - B1 provider API of psl_vivian_pci for its child drivers.
 *
 * Specification: docs/driver-plan.md sections 0, 2, 3; docs/device-spec.md
 * sections 1-3, 5.5; interfaces: docs/p1-interfaces.md.
 * Owner next phase: drv-ipc. Other owners may only ADD declarations to the
 * headers of modules they own (see docs/p1-interfaces.md).
 *
 * Binding model: psl_vivian_pci binds PCI 1e93:100b, keeps a struct
 * psl_vivian in its PCI drvdata and creates auxiliary devices
 *   psl_vivian.ipc     -> psl_vivian_mbox   (B2a)
 *   psl_vivian.virtio  -> psl_vivian_virtio (B3)
 *   psl_vivian.lq      -> psl_litequeue     (B5)
 * psl_vivian_mbox creates psl_vivian.liteipc -> psl_liteipc (B2b).
 * All four are added with modname PSL_VIVIAN_AUX_MODNAME so the match names
 * do not depend on which module creates them.
 *
 * Discovery: providers (mbox, liteipc) register in the slots of struct
 * psl_vivian at the end of their probe and unregister first thing in remove;
 * consumers call psl_vivian_get_mbox()/psl_vivian_get_liteipc() in probe and
 * get ERR_PTR(-EPROBE_DEFER) until the provider is there. The getters add a
 * device link (consumer -> provider device, DL_FLAG_AUTOREMOVE_CONSUMER) so
 * the driver core unbinds a consumer before its provider goes away.
 *
 * Context: all functions may sleep unless marked "any context".
 *
 * Status (drv-ipc phase): implemented in psl_vivian_pci (BAR checks and
 * mapping, 32-bit DMA mask, the 9 reference iATU windows, 32 MSI vectors,
 * region table, vector ownership, stall flag + debugfs, provider slots,
 * auxiliary devices, link-down latch). Runtime PM is out of P3 scope.
 */
#ifndef _PSL_VIVIAN_H
#define _PSL_VIVIAN_H

#include <linux/auxiliary_bus.h>
#include <linux/device.h>
#include <linux/dma-mapping.h>
#include <linux/notifier.h>
#include <linux/pci.h>
#include <linux/types.h>

#define PSL_VIVIAN_VENDOR_ID	0x1e93
#define PSL_VIVIAN_DEVICE_ID	0x100b
/* alias id of the stock id table (copro_pcie (C)1); bound too, harmless */
#define PSL_VIVIAN_ALT_VENDOR_ID	0x15b3
#define PSL_VIVIAN_ALT_DEVICE_ID	0x101f
#define PSL_VIVIAN_NR_VECTORS	32		/* exactly, like the stock driver */
#define PSL_VIVIAN_DMA_BITS	32		/* DMA mask on the PCI device */

/* Auxiliary devices (names "psl_vivian.<name>", id = PCI domain/bus/devfn). */
#define PSL_VIVIAN_AUX_MODNAME	"psl_vivian"
#define PSL_VIVIAN_AUX_IPC	"ipc"
#define PSL_VIVIAN_AUX_VIRTIO	"virtio"
#define PSL_VIVIAN_AUX_LQ	"lq"
#define PSL_VIVIAN_AUX_LITEIPC	"liteipc"
/* for struct auxiliary_device_id tables */
#define PSL_VIVIAN_AUX_MATCH(n)	PSL_VIVIAN_AUX_MODNAME "." n

/* MSI vector map (device-spec 5.5). */
#define PSL_VIVIAN_VEC_RX(c)		(11 + (c))	/* (4,c), c = 0..8 */
#define PSL_VIVIAN_VEC_VQ		11		/* (4,0): 0xa55 + vq notify */
#define PSL_VIVIAN_VEC_TXACK_A55(c)	(20 + (c))	/* (2,c) */
#define PSL_VIVIAN_VEC_TXACK_SH0(c)	(23 + (c))	/* (3,c) */
#define PSL_VIVIAN_VEC_TXACK_SCP(c)	(26 + (c))	/* (1,c) */

/* The 9 inbound iATU windows programmed by psl_vivian_pci (device-spec 3.3). */
#define PSL_VIVIAN_NR_IATU	9

/* Region table (device-spec 2): ids as in the stock driver, 20 valid. */
enum psl_vivian_region_id {
	PSL_VIVIAN_RGN_PORT_LOGIC = 0,	/* BAR0+0x0700 */
	PSL_VIVIAN_RGN_HDMA,		/* BAR0+0x4000 */
	PSL_VIVIAN_RGN_IATU,		/* BAR0+0x5000 */
	PSL_VIVIAN_RGN_PCIE_MAILBOX,	/* BAR0+0x8000, IPC domain 4 */
	PSL_VIVIAN_RGN_SCP_PLC,		/* BAR2+0x0000, IPC domain 1 */
	PSL_VIVIAN_RGN_A55_PLC1,	/* BAR2+0x1000, IPC domain 2 */
	PSL_VIVIAN_RGN_SH_PLC0,		/* BAR2+0x2000, IPC domain 3 */
	PSL_VIVIAN_RGN_SH_PLC1,		/* BAR2+0x3000, IPC domain 5 */
	PSL_VIVIAN_RGN_DSP_LOG,		/* BAR4+0x0000000 */
	PSL_VIVIAN_RGN_SENSOR_HUB_SRAM,	/* BAR4+0x0200000 */
	PSL_VIVIAN_RGN_SENSOR_HUB_DDR,	/* BAR4+0x0220000 */
	PSL_VIVIAN_RGN_CPUSS,		/* BAR4+0x0420000 */
	PSL_VIVIAN_RGN_DFX,		/* BAR4+0x6000000 */
	PSL_VIVIAN_RGN_HDMA_LL_WR,	/* BAR4+0x6400000 */
	PSL_VIVIAN_RGN_HDMA_LL_RD,	/* BAR4+0x6480000 */
	PSL_VIVIAN_RGN_A55_RSC_TBL,	/* BAR4+0x6500000 */
	PSL_VIVIAN_RGN_A55_VIRTIO_SM,	/* BAR4+0x6502000 */
	PSL_VIVIAN_RGN_SH_RSC_TBL,	/* BAR4+0x7500000 */
	PSL_VIVIAN_RGN_SH_VIRTIO_SM,	/* BAR4+0x7502000 */
	PSL_VIVIAN_RGN_SH_LITEQUEUE_SM,	/* BAR4+0x7c00000 */
	PSL_VIVIAN_NR_REGIONS
};

struct psl_vivian_region {
	void __iomem *virt;		/* kernel mapping (BARs mapped whole) */
	phys_addr_t phys;		/* CPU physical address */
	u64 vaddr;			/* Vivian address behind it (0 for BAR0) */
	u32 size;
	u8 bar;				/* 0, 2 or 4 */
	u32 bar_off;
};

/* Stall / lifecycle events on the atomic notifier chain (data = struct psl_vivian *). */
enum psl_vivian_event {
	PSL_VIVIAN_EVT_STALL = 1,	/* psl_vivian_stalled() became true */
	PSL_VIVIAN_EVT_UNSTALL,		/* ... became false */
	PSL_VIVIAN_EVT_SUSPEND_REQ,	/* Vivian asked to suspend (0x22131309) */
	PSL_VIVIAN_EVT_REMOVE,		/* parent removal started, before aux devices go */
	PSL_VIVIAN_EVT_LINK_DOWN,	/* BAR reads return all ones: stop I/O; recovery
					 * is PCI remove + rescan (device-spec 16) */
};

/* Provider slots. */
enum psl_vivian_provider {
	PSL_VIVIAN_PROV_MBOX = 0,	/* struct psl_vivian_mbox * (psl_vivian_mbox) */
	PSL_VIVIAN_PROV_LITEIPC,	/* struct psl_liteipc * (psl_liteipc) */
	PSL_VIVIAN_NR_PROV
};

struct psl_vivian;		/* opaque, owned by psl_vivian_pci */
struct psl_vivian_mbox;		/* opaque, owned by psl_vivian_mbox */
struct psl_liteipc;		/* opaque, owned by psl_liteipc */
struct dentry;

/* ------------------------------------------------------------- lookup */
/*
 * The psl_vivian above dev (dev itself, a child aux device, a virtio or
 * rpmsg device created below it ...), or NULL. Any context; the pointer is
 * valid while dev is bound below the PCI device.
 */
struct psl_vivian *psl_vivian_from_dev(struct device *dev);

static inline struct psl_vivian *psl_vivian_from_adev(struct auxiliary_device *adev)
{
	return psl_vivian_from_dev(&adev->dev);
}

struct pci_dev *psl_vivian_pdev(struct psl_vivian *v);
/* Device for every DMA allocation and mapping (= &pdev->dev, 32-bit mask). */
struct device *psl_vivian_dma_dev(struct psl_vivian *v);

/* ------------------------------------------------------------ regions */
/* Fills *r for region id; 0, -EINVAL (bad id), -ENODEV (not probed). Any context. */
int psl_vivian_region(struct psl_vivian *v, enum psl_vivian_region_id id,
		      struct psl_vivian_region *r);
/*
 * Vivian address -> kernel mapping through the 9 reference iATU windows
 * (device-spec 3.3); NULL if va..va+len is not inside one window. Any context.
 */
void __iomem *psl_vivian_v2virt(struct psl_vivian *v, u64 va, size_t len);

/* --------------------------------------------------------------- MSI */
/*
 * Claims MSI vector (0..31) for owner (used as the irq name) and returns its
 * Linux irq number for request_irq(); -EBUSY if claimed by someone else,
 * -EINVAL for a bad vector. Each vector has exactly one owner; the
 * ownership map is in docs/p1-interfaces.md (mbox: 11..28).
 */
int psl_vivian_irq_claim(struct psl_vivian *v, unsigned int vector,
			 const char *owner);
void psl_vivian_irq_release(struct psl_vivian *v, unsigned int vector);
/* Linux irq number of vector without claiming (diagnostics); <0 on error. */
int psl_vivian_irq(struct psl_vivian *v, unsigned int vector);

/* --------------------------------------------------------- DMA memory */
/*
 * dma_alloc_attrs() on the PCI device; returns NULL on failure. During the
 * PCI remove (psl_vivian_removing()) psl_vivian_dma_free() only queues the
 * buffer: psl_vivian_pci frees it after it switched MSI and bus mastering
 * off, so memory whose address Vivian holds is never freed while the
 * endpoint can still write to it (process context).
 */
void *psl_vivian_dma_alloc(struct psl_vivian *v, size_t size,
			   dma_addr_t *dma, gfp_t gfp);
void psl_vivian_dma_free(struct psl_vivian *v, size_t size, void *cpu,
			 dma_addr_t dma);
/* True from the start of the PCI remove (before the children go). */
bool psl_vivian_removing(struct psl_vivian *v);

/*
 * DMA context of the PCI device, for a buffer that may outlive the binding
 * (a LiteQueue AP buffer kept alive by user mappings). The context holds the
 * struct device and its DT reserved-memory attachment until the last
 * reference is gone, so a late dma_free returns the pages to the pool they
 * came from. psl_vivian_dctx_free() queues like psl_vivian_dma_free() while
 * the owning binding is being removed; with dev_visible (Vivian may still
 * hold the address) on a bound device whose link is up, psl_vivian_pci
 * adopts the buffer: it frees it at the PCI remove (after MSI and BME are
 * off) unless psl_vivian_dctx_reclaim() hands it back first (a buffer of
 * exactly size, contents undefined; NULL if none). All process context.
 */
struct psl_vivian_dctx;
struct psl_vivian_dctx *psl_vivian_dctx_get(struct psl_vivian *v);
void psl_vivian_dctx_put(struct psl_vivian_dctx *d);
struct device *psl_vivian_dctx_dev(struct psl_vivian_dctx *d);
void psl_vivian_dctx_free(struct psl_vivian_dctx *d, size_t size, void *cpu,
			  dma_addr_t dma, bool dev_visible);
void *psl_vivian_dctx_reclaim(struct psl_vivian_dctx *d, size_t size,
			      dma_addr_t *dma);
/*
 * Vivian address -> physical address in the BAR through the 9 reference
 * iATU windows, for a user mapping of len bytes starting at the page of va:
 * the whole range must lie inside one window. 0 or -ENOMEM.
 */
int psl_vivian_v2phys(struct psl_vivian *v, u64 va, size_t len,
		      phys_addr_t *phys);

/*
 * Bus mastering (device-spec 1.1: the device's link is up <=> Memory, BME and
 * MSI enable). A child that handed DMA addresses to Vivian (ring buffer,
 * vrings, LiteQueue buffers) and goes away while the PCI device stays bound
 * calls psl_vivian_dma_quiesce() before it frees that memory: BME off, the
 * endpoint can no longer DMA into it (for the device model this ends the link
 * cycle and its protocol state). psl_vivian_dma_resume() (called by the next
 * probe of that child) switches BME back on: a new link cycle, so the
 * handshake and 0xa55 run again. Both are no-ops when nothing changes.
 */
void psl_vivian_dma_quiesce(struct psl_vivian *v);
void psl_vivian_dma_resume(struct psl_vivian *v);

/* ------------------------------------------------- stall and events */
/* Any context. */
bool psl_vivian_stalled(struct psl_vivian *v);
/* Sets/clears the stall flag and runs the chain (process context). */
void psl_vivian_set_stall(struct psl_vivian *v, bool stall);
int psl_vivian_register_notifier(struct psl_vivian *v, struct notifier_block *nb);
int psl_vivian_unregister_notifier(struct psl_vivian *v, struct notifier_block *nb);
/* Runs the chain with ev (e.g. psl_liteipc posting PSL_VIVIAN_EVT_SUSPEND_REQ). */
void psl_vivian_notify(struct psl_vivian *v, enum psl_vivian_event ev);

/* ---------------------------------------------------------- link state */
/*
 * Link-down handling (driver-plan 3, device-spec 1.1/16). The host sees a
 * dead link only as all-ones reads. A child that reads all ones from a
 * register that cannot hold that value calls psl_vivian_report_link_down()
 * (any context): psl_vivian_pci confirms it with a BAR0 read, latches the
 * state for the rest of this binding and runs the chain with
 * PSL_VIVIAN_EVT_LINK_DOWN from a work item (never from the caller's
 * context). There is no in-place recovery: the next link cycle starts with
 * PCI remove + rescan (a new struct psl_vivian). Any context.
 */
bool psl_vivian_link_down(struct psl_vivian *v);
void psl_vivian_report_link_down(struct psl_vivian *v);

/* ------------------------------------------------------------ debugfs */
/*
 * Per-device debugfs directory of psl_vivian_pci ("psl_vivian", or
 * "psl_vivian-<pci name>" for a second device), or NULL. Children may add
 * entries below it and must remove them in their remove(); it lives until
 * psl_vivian_pci's remove, after all auxiliary devices are gone.
 */
struct dentry *psl_vivian_debugfs(struct psl_vivian *v);

/* ------------------------------------------------------ provider slots */
/*
 * provider_dev is the device the provider driver is bound to (supplier of
 * the device links). Registering a filled slot returns -EBUSY.
 */
int psl_vivian_register_provider(struct psl_vivian *v,
				 enum psl_vivian_provider slot,
				 struct device *provider_dev, void *provider);
void psl_vivian_unregister_provider(struct psl_vivian *v,
				    enum psl_vivian_provider slot,
				    void *provider);
/*
 * Provider in slot for consumer dev: ERR_PTR(-ENODEV) without psl_vivian,
 * ERR_PTR(-EPROBE_DEFER) while the slot is empty. Adds the device link
 * (probe path). psl_vivian_peek_provider() only looks the slot up (no device
 * link, no driver-core locks): for hot paths of a consumer that already got
 * the provider in its probe, so its link exists while it is bound.
 */
void *psl_vivian_get_provider(struct device *consumer,
			      enum psl_vivian_provider slot);
void *psl_vivian_peek_provider(struct device *consumer,
			       enum psl_vivian_provider slot);

static inline struct psl_vivian_mbox *
psl_vivian_get_mbox(struct auxiliary_device *adev)
{
	return psl_vivian_get_provider(&adev->dev, PSL_VIVIAN_PROV_MBOX);
}

static inline struct psl_liteipc *
psl_vivian_get_liteipc(struct auxiliary_device *adev)
{
	return psl_vivian_get_provider(&adev->dev, PSL_VIVIAN_PROV_LITEIPC);
}

/* ------------------------------------------------ auxiliary devices */
/*
 * Creates and adds auxiliary device PSL_VIVIAN_AUX_MODNAME "." name below
 * parent (used by psl_vivian_pci for ipc/virtio/lq and by psl_vivian_mbox
 * for liteipc). Returns the device or an ERR_PTR. psl_vivian_aux_destroy()
 * deletes and releases it.
 */
struct auxiliary_device *psl_vivian_aux_create(struct device *parent,
					       const char *name, u32 id);
void psl_vivian_aux_destroy(struct auxiliary_device *adev);

#endif /* _PSL_VIVIAN_H */
