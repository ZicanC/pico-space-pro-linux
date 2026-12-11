/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: DesignWare register file in BAR0 and the inbound
 * iATU (docs/device-spec.md sections 2, 3).
 * Owner: CORE. Status: IMPLEMENTED.
 *
 * BAR0 map handled here: 0x0000-0x7fff and 0x9000-0xffff
 *   0x0700-0x0c93 PORT_LOGIC and every other non-HDMA/iATU offset:
 *                 space/stream "dbi" (offset = BAR0 offset), 32-bit store
 *   0x4000-0x4fff HDMA: space/stream "hdma" (offset from 0x4000): routed to
 *                 vivian-hdma (register block + DMA engine, stage B6)
 *   0x5000-0x7fff iATU: space/stream "iatu" (offset from 0x5000), 24 regions
 *                 x 0x200: outbound block +0x000 (store only, sym ob<n>.*),
 *                 inbound block +0x100 (sym ib<n>.CTRL1 .. ib<n>.UPPER_LIMIT)
 * (0x8000-0x8fff is the PCIe_MAILBOX block, routed to vivian-mbox by
 * vivian-ep.) Every access is logged as an A line; values read back = last
 * written, reset 0, no side effects except the inbound commit point.
 * BAR2/BAR4: every access is translated with the current inbound windows
 * (64-bit compare, lowest region number wins). Windows that lie inside BAR2
 * or BAR4 with 4 KiB aligned base/target/size are mapped as
 * memory_region_init_alias() subregions of the BAR container (priority
 * 1 + 24 - n, so lower region numbers win) onto vivian_vspace_root(); the
 * rest goes through the fallback MMIO below (address_space_rw on V).
 * Translation miss: read all-ones, write dropped, logged as
 * "A iatu R|W bar2|bar4+0x<off> ..." plus "X iatu iatu-miss bar=b off=0x..
 * dir=R|W" once per 4 KiB page per iATU configuration.
 * Commit point: after an inbound register write that changes a region's
 * effective window (active flag, base, limit, target) ->
 *   "S iatu iatu-commit r=<n> en=1 base=barN+0x.. limit=barN+0x..
 *    target=V:0x.. size=0x.. ref=ok|mismatch|extra"   or
 *   "S iatu iatu-commit r=<n> en=0 ref=off"
 * (ref compares region n with reference window n of spec 3.3, base taken as
 * BAR+offset; n >= 9 -> extra). Enabled but unusable windows log
 * "X iatu iatu-bad r=" (limit < base), "X iatu iatu-barmatch r=" (BAR match
 * mode) or "X iatu iatu-type r= type=" (TYPE != MEM) and stay inactive.
 * When the 9 reference windows are all active and ref=ok ->
 * "S iatu iatu-ready n=<active windows>" and the ready notifiers run (again
 * after every loss/regain, e.g. a resume re-programming).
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
/*
 * Inverse with the current windows: V address -> (bar, offset) of the
 * lowest-numbered active window inside BAR2/BAR4 that maps it (and whose
 * forward translation gives it back); false if none.
 */
bool vivian_dw_v_to_bar(VivianDW *dw, uint64_t va, int *pci_bar, hwaddr *off);

/* True while all 9 reference windows are active with ref=ok. */
bool vivian_dw_iatu_ready(VivianDW *dw);
/* Runs (data = NULL) each time iatu-ready becomes true. */
void vivian_dw_ready_notifier_add(VivianDW *dw, Notifier *n);

/* link-down hook support: disable / re-enable all alias subregions. */
void vivian_dw_set_aliases_enabled(VivianDW *dw, bool enabled);

#endif /* HW_MISC_VIVIAN_DW_H */
