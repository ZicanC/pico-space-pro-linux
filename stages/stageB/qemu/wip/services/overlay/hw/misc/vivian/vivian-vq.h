/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: legacy split virtqueues, device side
 * (docs/device-spec.md section 9).
 * Owner next phase: VIRTIO. Status: STUB (never running; deliver returns
 * -EAGAIN so rpmsg queues).
 *
 * vq0 = AP "input" (model delivers into AP buffers), vq1 = AP "output"
 * (model consumes AP messages). Layout from num/align: desc @0, avail @16*num,
 * used @align_up(avail + 6 + 2*num, align). All accesses via vivian_dma_*;
 * 16-bit indexes via vivian_dma_ld16/st16, element before idx.
 * vq1 messages -> vivian_rpmsg_rx(); kick word 1 (vq0 got buffers) ->
 * vivian_rpmsg_tx_ready(). Notifications to the AP: vivian_ipc_notify(1|2,
 * coalesce = true) honouring VRING_AVAIL_F_NO_INTERRUPT.
 * Logs: "S vq<q> kick q=", "S vq<q> notify q=", "S vq<q> vq-used q= head=
 * buf=ap:rpmsgbuf[i] len=", X vq-addr / vq-chain / vq-geom.
 * The kick handler on (2, vivian_rsc_peer_rx_chan()) is installed by this
 * module in its realize with vivian_ipc_set_kick_handler().
 */

#ifndef HW_MISC_VIVIAN_VQ_H
#define HW_MISC_VIVIAN_VQ_H

#include "vivian-types.h"
#include "vivian-rsc.h"

VivianVQ *vivian_vq_new(VivianEPState *s);
bool vivian_vq_realize(VivianVQ *vq, Error **errp);
void vivian_vq_reset(VivianVQ *vq);
void vivian_vq_free(VivianVQ *vq);

/* vdev-ready (called by vivian-rsc): activate both queues, scan vq1 once. */
void vivian_vq_start(VivianVQ *vq, const VivianVdevInfo *info);
/* vdev reset / link down: forget rings, indexes and buffers. */
void vivian_vq_stop(VivianVQ *vq);
bool vivian_vq_running(VivianVQ *vq);

/* AP kick word from (2, peer_ipc_rx_chan): 1 = vq0 buffers, 2 = vq1 messages. */
void vivian_vq_kick(VivianVQ *vq, uint32_t word);

/*
 * Delivers one rpmsg message (16-byte header built here + payload) into the
 * next vq0 AP buffer and notifies. len <= VIVIAN_RPMSG_MTU.
 * Returns 0, -EAGAIN (not running or no AP buffer: caller keeps it queued),
 * -EINVAL (too long / bad descriptor, X logged), -EIO (DMA failure).
 */
int vivian_vq_deliver(VivianVQ *vq, uint32_t src, uint32_t dst,
                      const void *payload, size_t len);

#endif /* HW_MISC_VIVIAN_VQ_H */
