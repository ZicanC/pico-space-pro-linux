/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: rpmsg layer on the V side - endpoint table,
 * routing by destination address, V->AP pending queue
 * (docs/device-spec.md sections 9.4, 9.6, 10).
 * Owner: VIRTIO. Status: IMPLEMENTED. A drop-in mock for SERVICES tests is
 * mock/vivian-rpmsg-mock.c (see docs/p1-interfaces.md); it implements the
 * same API, log format and hooks without a transport.
 *
 * This is the ONLY interface between the transport (VIRTIO) and the
 * services (SERVICES): services register endpoints and send frames here and
 * never touch vrings or IPC.
 *
 * Routing (spec 10): an AP->V message consumed from vq1 is handed to the
 * endpoint registered at its rpmsg dst; no endpoint -> logged with drop=1.
 * V->AP: vivian_rpmsg_send() goes straight to vivian_vq_deliver() when the
 * FIFO is empty and an AP vq0 buffer is available; otherwise the message is
 * kept in a FIFO (depth 512) that is retried when the AP posts vq0 buffers
 * (kick word 1 -> vivian_rpmsg_tx_ready). The FIFO is dropped at link down,
 * vdev reset and QEMU reset ("X rpmsg rpmsg-v2a-flush n= why=").
 *
 * Logging owned here (one line per message, both directions; N4: the AP
 * side is renumbered with vivian_log_ape(), raw value in raw=):
 *   S rpmsg.v0x<vaddr> rpmsg dir=a2v src=ape#<k> dst=0x<vaddr> len=<n> data=<hex> [sha=.. lsha=..] raw=0x<ap> [drop=1]
 *   S rpmsg.v0x<vaddr> rpmsg dir=v2a src=0x<vaddr> dst=ape#<k> len=<n> data=<hex> [sha=.. lsha=..] raw=0x<ap>
 * (len decimal; data via vivian_log_fmt_data; for len > 256 also lsha= via
 * vivian_log_fmt_lsha (P3); drop=1 = no endpoint at dst).
 * The v2a line is written when the service hands the message over (sent or
 * queued), so its position does not depend on AP buffer availability.
 *   X rpmsg.v0x<vaddr> rpmsg-v2a-overflow / rpmsg-v2a-drop why=link|desc|dma
 *   X rpmsg rpmsg-v2a-flush n= why=link|vdev-reset|reset
 *   X model rpmsg-too-long src= len=
 *
 * Test hooks registered here (the mock registers the same ones):
 *   x-rpmsg-a2v <src> <dst> <hex>   inject an AP->V frame as if read from vq1
 *                                   (reply "ok" or "drop")
 *   x-rpmsg-v2a-last                last V->AP frame "<src> <dst> <hex>" or "none"
 *   x-rpmsg-v2a <src> <dst> <hex>   send a V->AP frame from V address src to AP
 *                                   address dst through vivian_rpmsg_send()
 *                                   (reply "ok" = sent or queued, "link-down",
 *                                   "full", "dma", "bad-hex", "too-long")
 *   x-rpmsg-echo <vaddr> on|off     test endpoint at V address vaddr that sends
 *                                   every received payload back to its source
 *                                   (reply "ok", or "busy" if vaddr is taken)
 */

#ifndef HW_MISC_VIVIAN_RPMSG_H
#define HW_MISC_VIVIAN_RPMSG_H

#include "vivian-types.h"

#define VIVIAN_RPMSG_PENDING_MAX 512

/*
 * Receive callback of a V-side endpoint: AP endpoint src sent len bytes of
 * rpmsg payload (after the 16-byte header) to V address dst. data is valid
 * only during the call. The callback may call vivian_rpmsg_send().
 */
typedef void (*VivianRpmsgRxFn)(void *opaque, uint32_t src, uint32_t dst,
                                const uint8_t *data, size_t len);

VivianRpmsg *vivian_rpmsg_new(VivianEPState *s);
bool vivian_rpmsg_realize(VivianRpmsg *rp, Error **errp);
void vivian_rpmsg_reset(VivianRpmsg *rp);
void vivian_rpmsg_free(VivianRpmsg *rp);

/* Endpoint table. Returns 0 or -EEXIST; name is copied (for the log only). */
int vivian_rpmsg_ept_add(VivianRpmsg *rp, uint32_t vaddr, const char *name,
                         VivianRpmsgRxFn fn, void *opaque);
void vivian_rpmsg_ept_del(VivianRpmsg *rp, uint32_t vaddr);

/*
 * V->AP: sends len (<= 1008) payload bytes from V address src to AP address
 * dst through vivian_vq_deliver(); kept in a FIFO (depth 512) while no AP
 * buffer is available. Returns 0 (sent or queued), -EINVAL (len), -ENOSPC
 * (FIFO full, "X rpmsg-v2a-overflow"), -VIV_EAGAIN (link down: dropped),
 * -EIO (DMA failure while delivering: dropped, X dma-fail logged).
 */
int vivian_rpmsg_send(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                      const void *data, size_t len);

/* AP->V message consumed from vq1 (called by vivian-vq): route by dst. */
void vivian_rpmsg_rx(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                     const uint8_t *data, size_t len);
/* vq0 received new AP buffers (called by vivian-vq): retry the FIFO. */
void vivian_rpmsg_tx_ready(VivianRpmsg *rp);
/*
 * Drops every queued V->AP message (called by vivian-vq when the vdev is
 * reset); logs one X line with the count when the FIFO was not empty.
 */
void vivian_rpmsg_flush(VivianRpmsg *rp, const char *why);
/* Number of queued V->AP messages. */
unsigned vivian_rpmsg_pending(VivianRpmsg *rp);

#endif /* HW_MISC_VIVIAN_RPMSG_H */
