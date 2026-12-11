/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: DesignWare HDMA engine (stage B6).
 * Owner: CORE. Status: IMPLEMENTED.
 * Specification: docs/b6-hdma-spec.md section 2; implementation record,
 * hooks and transcript vocabulary: docs/b6-model.md.
 *
 * Register block: BAR0+0x4000, 0x1000 bytes, layout of mainline
 * drivers/dma/dw-edma/dw-hdma-v0-regs.h (struct dw_hdma_v0_regs): channel n
 * at n * 0x200, write direction at +0x000, read direction at +0x100.
 * Every AP access is logged exactly as the former store did
 * ("A hdma R|W hdma+0x<off> <size> <value>", no sym). Semantics:
 *   ch_en      bit 0 enables the channel; writing 0 cancels a transfer whose
 *              completion is still pending and clears ch_stat
 *   doorbell   bit 0 written as 1 starts a transfer (see below)
 *   llp        linked-list pointer; a write re-arms the list cursor
 *   ch_stat    read-only: 0 idle, 1 running, 3 stopped (done), 2 aborted
 *   int_stat   read-only: bit 0 stop, bit 2 abort
 *   int_clear  write 1 to clear the int_stat bits
 *   everything else (int_setup, control1, cycle_sync, transfer_size, sar,
 *   dar, msi_*, prefetch, handshake, watermark_en, func_num, qos, padding)
 *   reads back the last value written.
 *
 * Direction (remote setup, "inverted logic" of mainline dw-edma):
 *   write channel: Vivian -> AP, sar = V address,      dar = AP bus address
 *   read channel:  AP -> Vivian, sar = AP bus address, dar = V address
 * V side: RAM regions of the V map only (vivian-vspace); AP side: the
 * vivian_dma_* helpers (bus master, link and own-BAR rules apply).
 *
 * Transfer: doorbell with control1.LINKLIST_EN walks 24-byte elements from
 * the list cursor (llp as written by the AP: a bus address inside BAR2/BAR4
 * is translated with the inbound iATU, anything else is taken as a V
 * address) until a link element with TCB; a link element moves the cursor
 * to its pointer, so the next doorbell without an llp write continues there
 * (what mainline dw_hdma_v0_core_start(first = false) relies on). The CB
 * bits and cycle_sync are recorded, never checked (spec unknown U1). Without
 * LINKLIST_EN the transfer is the single element transfer_size/sar/dar.
 * Completion is synchronous unless a delay is configured (property
 * hdma-delay-us, hook x-hdma-delay): ch_stat, int_stat, then the MSI
 * message msi_stop/msi_abort + msi_msgdata when int_setup has the remote
 * enable set and the mask clear.
 */

#ifndef HW_MISC_VIVIAN_HDMA_H
#define HW_MISC_VIVIAN_HDMA_H

#include "exec/hwaddr.h"
#include "vivian-types.h"

#define VIVIAN_HDMA_BASE        0x4000      /* BAR0 offset */
#define VIVIAN_HDMA_SIZE        0x1000
#define VIVIAN_HDMA_CHANS       8           /* per direction */
#define VIVIAN_HDMA_LL_MAX      4096        /* elements per doorbell */

VivianHdma *vivian_hdma_new(VivianEPState *s);
bool vivian_hdma_realize(VivianHdma *h, Error **errp);
void vivian_hdma_reset(VivianHdma *h);      /* registers 0, nothing pending */
void vivian_hdma_stop_timers(VivianHdma *h);
void vivian_hdma_free(VivianHdma *h);

/*
 * Observer of the AP -> Vivian direction (stage B7, vivian-boot). While
 * active() returns true:
 *   - event() is called for every accepted doorbell (START), completion
 *     (DONE, ABORT) and cancelled completion (CANCEL) of any channel;
 *   - rd_data() receives every piece a read channel moved, in order, with
 *     its V address; a destination outside the V RAM regions is then read
 *     from the AP and handed over instead of being dropped (no "v-miss").
 * With no tap, or active() false, the engine behaves exactly as without it.
 */
typedef enum VivianHdmaTapEvent {
    VIVIAN_HDMA_TAP_START,
    VIVIAN_HDMA_TAP_DONE,
    VIVIAN_HDMA_TAP_ABORT,
    VIVIAN_HDMA_TAP_CANCEL,
} VivianHdmaTapEvent;

typedef struct VivianHdmaTap {
    bool (*active)(void *opaque);
    void (*event)(void *opaque, unsigned ch, bool rd, VivianHdmaTapEvent ev);
    void (*rd_data)(void *opaque, unsigned ch, uint64_t va,
                    const uint8_t *data, uint64_t len);
} VivianHdmaTap;

void vivian_hdma_set_tap(VivianHdma *h, const VivianHdmaTap *tap,
                         void *opaque);

/* AP accesses; off is relative to VIVIAN_HDMA_BASE, off + size <= SIZE. */
uint64_t vivian_hdma_read(VivianHdma *h, hwaddr off, unsigned size);
void vivian_hdma_write(VivianHdma *h, hwaddr off, uint64_t val,
                       unsigned size);

#endif /* HW_MISC_VIVIAN_HDMA_H */
