/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: rpmsg layer on the V side - endpoint table,
 * routing by destination address, V->AP pending queue
 * (docs/device-spec.md sections 9.6, 10).
 * Owner next phase: VIRTIO. Status: STUB (endpoints are recorded; nothing
 * is ever received; sends return -ENOSYS). A drop-in mock for SERVICES
 * tests is mock/vivian-rpmsg-mock.c (see docs/p1-interfaces.md).
 *
 * This is the ONLY interface between the transport (VIRTIO) and the
 * services (SERVICES): services register endpoints and send frames here and
 * never touch vrings or IPC.
 *
 * Logging owned here (one line per message, both directions; N4: the AP
 * side is renumbered with vivian_log_ape(), raw value in raw=):
 *   S rpmsg.v0x<vaddr> rpmsg dir=a2v src=ape#<k> dst=0x<vaddr> len=<n> data=<hex> [sha=..] raw=0x<ap> [drop=1]
 *   S rpmsg.v0x<vaddr> rpmsg dir=v2a src=0x<vaddr> dst=ape#<k> len=<n> data=<hex> [sha=..] raw=0x<ap>
 * (data via vivian_log_fmt_data; drop=1 = no endpoint at dst).
 *
 * Test hooks registered here (also by the mock; keep them in the real module):
 *   x-rpmsg-a2v <src> <dst> <hex>   inject an AP->V frame as if read from vq1
 *                                   (reply "ok" or "drop")
 *   x-rpmsg-v2a-last                last V->AP frame "<src> <dst> <hex>" or "none"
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
 * (FIFO full, "X rpmsg-v2a-overflow"), -EAGAIN (link down: dropped).
 */
int vivian_rpmsg_send(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                      const void *data, size_t len);

/* AP->V message consumed from vq1 (called by vivian-vq): route by dst. */
void vivian_rpmsg_rx(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                     const uint8_t *data, size_t len);
/* vq0 received new AP buffers (called by vivian-vq): retry the FIFO. */
void vivian_rpmsg_tx_ready(VivianRpmsg *rp);

#endif /* HW_MISC_VIVIAN_RPMSG_H */
