/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: PL320 IPCM channel registers, register-mode
 * transfers, tx-ack MSIs and the domain-4 send queues
 * (docs/device-spec.md sections 5.1-5.5).
 * Owner: CORE. Status: IMPLEMENTED.
 *
 * Register blocks: domain 4 = BAR0 0x8000-0x8fff (routed here by vivian-ep,
 * space "mbx"); domains 1/2/3/5 = V:0x4000_0000 / 0x4061_3000 /
 * 0x4080_0000 / 0x4080_1000 (spaces plc.scp / plc.a55 / plc.sh0 / plc.sh1),
 * I/O regions created here and registered with vivian_vspace_add_io().
 * Channel c at block + c*0x40: +0x00..0x1c store, +0x20 SEND, +0x24 DR0..DR6;
 * offsets past the last channel: store. All registers reset to 0, read back
 * the current value, reads have no side effect. Every AP access is logged
 * "A ipc.d<d>c<c> R|W <space>+0x<off> <size> <val> sym=c<c>.<REG>" (c =
 * off / 0x40 even past the channel count).
 *
 * AP->V (domains 1/2/3/5), SEND write v:
 *   v = 0  store; remember "SEND=0 seen" for the channel; for (2,c<=2) call
 *          vivian_ipc_ap_send0()
 *   v = 1  memory-mode doorbell iff domain 2, c <= 2, SEND=0 was seen since
 *          the last doorbell and vivian_ipc_ring_known():
 *          vivian_ipc_ap_mem_doorbell(), SEND unchanged, no tx-ack.
 *          Otherwise register mode: message = DR0..DR6 with n = highest DR
 *          written since the last doorbell + 1 (words >= n passed as 0),
 *          SEND := 2, tx-ack MSI (domain 1: 26+c, 2: 20+c, 3: 23+c; domain 5:
 *          none) through vivian_msi() inside the MMIO callback, then
 *          vivian_ipc_ap_message().
 *          With ipc-stall on: SEND stays 1, no MSI, no delivery, only
 *          "S ipc.d<d>c<c> ipc-stalled d= c=". P3: at "ipc-stall off" each
 *          doorbell swallowed this way whose SEND is still 1 (link up) is
 *          delivered as above, after "S ipc.d<d>c<c> ipc-stall-resume d= c="
 *          (cleared at link down / reset without delivery).
 *   other  store, "X ipc.d<d>c<c> ipc-unexpected-send d= c= v="
 * V->AP (domain 4): FIFO per channel (depth 64); one message in flight:
 *   DR0..DR6 := words (unused 0), SEND := 1, log
 *   "S <stream> ipc-rx d=4 c= mode=reg w=[..]" (stream lipc.0x<id> for c >= 1,
 *   ipc.d4c0 for c = 0), vivian_msi(11 + c); the next message only after the
 *   AP wrote SEND = 2 ("S ipc.d4c<c> ipc-ack d=4 c="); >1 s waiting -> one
 *   "X ipc.d4c<c> ipc-rx-stuck d=4 c=". AP SEND=2 with nothing in flight ->
 *   "S ipc.d4c<c> ipc-ack d=4 c= spurious=1". Other AP values: store only.
 *   Messages are sent only while the link is UP (held while SUSPENDED,
 *   dropped at link down).
 * Link down (spec 1.1): FIFOs and in-flight state dropped; AP->V channels
 * forget their DR bitmap and SEND=0 flag, and a SEND left at 1 by a memory-
 * mode doorbell is cleared to 0 (choice: otherwise the AP's first register-
 * mode send of the next cycle would find the channel busy).
 */

#ifndef HW_MISC_VIVIAN_MBOX_H
#define HW_MISC_VIVIAN_MBOX_H

#include "exec/hwaddr.h"
#include "vivian-types.h"
#include "vivian-ipc.h"

#define VIVIAN_MBOX_TXQ_DEPTH   64

VivianMbox *vivian_mbox_new(VivianEPState *s);
bool vivian_mbox_realize(VivianMbox *mb, Error **errp);
void vivian_mbox_reset(VivianMbox *mb);
void vivian_mbox_free(VivianMbox *mb);

/* Domain 4 block, off = 0x000..0xfff relative to BAR0 + 0x8000. */
uint64_t vivian_mbox_bar0_read(VivianMbox *mb, hwaddr off, unsigned size);
void vivian_mbox_bar0_write(VivianMbox *mb, hwaddr off, uint64_t val,
                            unsigned size);

/*
 * Queues a register-mode V->AP message on (4,chan), chan 0..8 (used by
 * vivian-ipc only; other modules call vivian_ipc_send). Returns 0, -EINVAL
 * (bad chan / n), -ENOSPC (FIFO full: newest dropped, "X ipc-txq-overflow").
 */
int vivian_mbox_post(VivianMbox *mb, unsigned chan, const VivianIpcMsg *m);
/* Messages queued or in flight on (4,chan). */
unsigned vivian_mbox_pending(VivianMbox *mb, unsigned chan);

/* Hook "ipc-stall on|off" (registered here). */
void vivian_mbox_set_stall(VivianMbox *mb, bool on);
bool vivian_mbox_stalled(VivianMbox *mb);

#endif /* HW_MISC_VIVIAN_MBOX_H */
