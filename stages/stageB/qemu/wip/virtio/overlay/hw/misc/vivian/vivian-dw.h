/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: DesignWare register file in BAR0 and the inbound
 * iATU (docs/device-spec.md sections 2, 3).
 * Owner next phase: CORE. Status: STUB (BAR accesses are logged raw and read
 * as 0; no translation, no aliases, iatu-ready never fires).
 *
 * BAR0 map handled here: 0x0000-0x7fff and 0x9000-0xffff
 *   0x0700-0x0c93 PORT_LOGIC (space "dbi"), other dbi ranges: store
 *   0x4000-0x4fff HDMA (space "hdma"), store only
 *   0x5000-0x7fff iATU, 24 regions x 0x200, inbound block at +0x100
 * (0x8000-0x8fff is the PCIe_MAILBOX block, routed to vivian-mbox by
 * vivian-ep.)
 * BAR2/BAR4: every access is translated with the current inbound windows
 * (64-bit compare, lowest region number wins). Aligned windows are mapped as
 * memory_region_init_alias() subregions of the BAR container (priority 1)
 * onto vivian_vspace_root(); the rest goes through the fallback MMIO below.
 * Translation miss: read all-ones, write dropped, "X iatu-miss bar=b off=o".
 * Commit point: after any inbound register write that changes a region's
 * activation or parameters -> "S iatu iatu-commit r= en= base=barN+off
 * limit=.. target=V:.. size=.. ref=ok|mismatch|extra"; when the 9 reference
 * windows are all ref=ok -> "S iatu iatu-ready" and the ready notifiers run.
 */

#ifndef HW_MISC_VIVIAN_DW_H
#define HW_MISC_VIVIAN_DW_H

#include "exec/hwaddr.h"
#include "qemu/notify.h"
#include "vivian-types.h"

#define VIVIAN_IATU_BASE        0x5000
#define VIVIAN_IATU_REGIONS     24
#define VIVIAN_IATU_STRIDE      0x200
#define VIVIAN_IATU_IB          0x100   /* inbound block inside a region */
#define VIVIAN_IATU_REF_WINDOWS 9       /* reference table, spec 3.3 */

typedef struct VivianIatuRef {
    int pci_bar;            /* 2 or 4 */
    uint64_t bar_off;
    uint64_t target;        /* V address */
    uint64_t size;
} VivianIatuRef;

/* Reference window i (0..8) of spec 3.3; NULL for i out of range. */
const VivianIatuRef *vivian_dw_ref_window(unsigned i);

VivianDW *vivian_dw_new(VivianEPState *s);
bool vivian_dw_realize(VivianDW *dw, Error **errp);
void vivian_dw_reset(VivianDW *dw);     /* all registers 0, no windows */
void vivian_dw_free(VivianDW *dw);

/* BAR0 accesses outside the mailbox block (off = BAR0 offset). */
uint64_t vivian_dw_bar0_read(VivianDW *dw, hwaddr off, unsigned size);
void vivian_dw_bar0_write(VivianDW *dw, hwaddr off, uint64_t val,
                          unsigned size);

/* BAR2/BAR4 accesses not covered by an alias subregion (pci_bar 2 or 4). */
uint64_t vivian_dw_fallback_read(VivianDW *dw, int pci_bar, hwaddr off,
                                 unsigned size);
void vivian_dw_fallback_write(VivianDW *dw, int pci_bar, hwaddr off,
                              uint64_t val, unsigned size);

/*
 * Translates BAR offset -> V address with the current windows; false on a
 * miss (nothing is logged). For tests and for services that need to know
 * where the AP sees a V address.
 */
bool vivian_dw_translate(VivianDW *dw, int pci_bar, hwaddr off, uint64_t *va);
/* Inverse for the reference layout: V address -> (bar, offset); false if none. */
bool vivian_dw_v_to_bar(VivianDW *dw, uint64_t va, int *pci_bar, hwaddr *off);

/* True while all 9 reference windows are active with ref=ok. */
bool vivian_dw_iatu_ready(VivianDW *dw);
/* Runs (data = NULL) each time iatu-ready becomes true. */
void vivian_dw_ready_notifier_add(VivianDW *dw, Notifier *n);

/* link-down hook support: disable / re-enable all alias subregions. */
void vivian_dw_set_aliases_enabled(VivianDW *dw, bool enabled);

#endif /* HW_MISC_VIVIAN_DW_H */
