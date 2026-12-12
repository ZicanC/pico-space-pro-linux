/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: legacy split virtqueues, device side
 * (docs/device-spec.md section 9).
 * Owner: VIRTIO. Status: IMPLEMENTED.
 *
 * vq0 = AP "input" (model delivers into AP buffers), vq1 = AP "output"
 * (model consumes AP messages). Layout from num/align: desc @0, avail @16*num,
 * used @align_up(avail + 6 + 2*num, align). All accesses via vivian_dma_*;
 * 16-bit indexes via vivian_dma_ld16/st16, used element before used.idx.
 * vq1 messages -> vivian_rpmsg_rx(); kick word 1 (vq0 got buffers) ->
 * vivian_rpmsg_tx_ready(). Descriptor checks (spec 9.1, 9.3): address inside
 * [bufs_dma, bufs_dma + bufs_len), vq1: 16 <= len <= 1024, no WRITE flag,
 * rpmsg hdr.len <= len - 16; vq0: WRITE flag, len >= 16 + payload. A bad vq1
 * descriptor is returned in the used ring with len 0 (not dispatched); a bad
 * vq0 descriptor is skipped (not returned) and the message dropped.
 * used.len of a delivered vq0 buffer = the descriptor length (1024 with the
 * reference AP; spec 9.4 / 17 #12).
 *
 * Notifications to the AP: vivian_ipc_notify(1 for vq0 | 2 for vq1,
 * coalesce = true) honouring VRING_AVAIL_F_NO_INTERRUPT of the queue, at
 * most one per queue per batch: a kick, a vq1 scan or a FIFO flush is one
 * batch (all used entries written first, then the notifications, vq1 before
 * vq0). Notifications are held back while vivian_rsc_vq_notify_allowed() is
 * false (0xa55 quiet window, spec 8.5 rule 5) and retried every 10 ms while
 * vivian_ipc_notify() answers -VIV_EAGAIN.
 * Logs: "S vq<q> kick q=", "D vq<q> notify q=", "D vq<q> vq-used q= head=
 * buf=ap:rpmsgbuf[i] len=", "X vq<q> vq-addr|vq-chain|vq-len|vq-flags|
 * vq-hdr|vq-head|vq-avail|vq-kick-idle".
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
 * Returns 0, -VIV_EAGAIN (not running or no AP buffer: caller keeps it queued),
 * -EINVAL (too long / bad descriptor, X logged), -EIO (DMA failure).
 */
int vivian_vq_deliver(VivianVQ *vq, uint32_t src, uint32_t dst,
                      const void *payload, size_t len);

/* Sends notifications held back by the quiet window (called by vivian-rsc). */
void vivian_vq_notify_flush(VivianVQ *vq);

#endif /* HW_MISC_VIVIAN_VQ_H */
