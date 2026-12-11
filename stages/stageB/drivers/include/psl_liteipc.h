/* SPDX-License-Identifier: GPL-2.0 */
/*
 * psl_liteipc.h - B2b lite_ipc routing by msg_id (kernel API for B5 and tests).
 *
 * Specification: docs/driver-plan.md 4.2; docs/p0-dep-copro_liteipc.md 5.2
 * and (C)4. Interfaces: docs/p1-interfaces.md. Owner next phase: drv-ipc.
 *
 * psl_liteipc binds psl_vivian.liteipc (created by psl_vivian_mbox), binds
 * the lite_ipc mailbox channels as a client and registers the
 * PSL_VIVIAN_PROV_LITEIPC slot. A consumer:
 *
 *	struct psl_liteipc *li = psl_vivian_get_liteipc(adev); // may defer
 *	ctx = psl_liteipc_open(li, PSL_MSGID_LQ_AP, my_rx, priv,
 *			       PSL_LITEIPC_F_REPLAY);
 *	ret = psl_liteipc_send(ctx, words, 5, 1500);
 *
 * Routing: the send channel is (msg_id[31:28], msg_id[27:24]), the receive
 * channel (4, msg_id[23:20]); a received message goes to every context with
 * the same receive channel and word 0 == msg_id (32-bit compare). Messages
 * with no matching context are kept (up to 64) and replayed to a context
 * opened with PSL_LITEIPC_F_REPLAY. Sends on domain 2 block until the
 * memory-mode handshake completed (at most until 120 s after psl_liteipc
 * bound, or until the handshake failed; then register mode).
 *
 * Channels: tx (2,1) (2,2) and rx (4,1..8) are bound at probe; tx channels
 * of domains 1/3/5 when the first context needs them. (2,0)/(4,0) belong to
 * the virtio transport and are refused. A received 0x22131309 (Vivian asks
 * to suspend) also runs the psl_vivian chain with PSL_VIVIAN_EVT_SUSPEND_REQ.
 * debugfs (below psl_vivian/): liteipc (state, unmatched messages),
 * liteipc_send (test hook: write "<msg_id> [w1..w6]" in hex, a temporary
 * context sends it and waits 1.5 s for a message with the same msg_id; or
 * "wait <msg_id> <ms>": a temporary context opened with
 * PSL_LITEIPC_F_REPLAY waits for one message; or "burst <count> <msg_id>
 * [w1]": count sends without reply wait, stops at the first error; read
 * gives the last result).
 *
 * Status (drv-ipc phase): implemented (driver-plan 4.2).
 */
#ifndef _PSL_LITEIPC_H
#define _PSL_LITEIPC_H

#include <linux/types.h>
#include "psl_vivian_mbox.h"

struct psl_liteipc;
struct psl_liteipc_ctx;

#define PSL_LITEIPC_F_REPLAY	BIT(0)	/* replay buffered early messages on open */

/*
 * Receive callback: process context (workqueue), may sleep; msg valid only
 * during the call. NULL at open: messages are queued (64 max, oldest
 * dropped) for psl_liteipc_recv().
 */
typedef void (*psl_liteipc_rx_fn)(void *priv, const struct psl_ipc_msg *msg);

/*
 * Opens a context for msg_id. Several contexts may share one msg_id.
 * Returns the context or ERR_PTR(-EINVAL) (domain/channel nibbles invalid),
 * ERR_PTR(-ENOMEM), ERR_PTR(-ENODEV) (provider going away), or the error
 * of binding the tx channel. Process context; not from a callback.
 */
struct psl_liteipc_ctx *psl_liteipc_open(struct psl_liteipc *li, u32 msg_id,
					 psl_liteipc_rx_fn cb, void *priv,
					 unsigned int flags);
/* Closes ctx; no callback runs after it returns. Not from a callback. */
void psl_liteipc_close(struct psl_liteipc_ctx *ctx);
/*
 * Makes every running and later psl_liteipc_send() on ctx return -ECANCELED
 * (a send waiting for the handshake stops within 100 ms), so that a caller
 * can cancel a work item that sends without waiting up to the 120 s
 * handshake limit. Any context; the context stays open.
 */
void psl_liteipc_abort(struct psl_liteipc_ctx *ctx);
/*
 * True when a send on ctx goes out without waiting for the domain-2
 * memory-mode handshake (other domain, handshake done, or its wait limit
 * passed). Any context.
 */
bool psl_liteipc_tx_ready(struct psl_liteipc_ctx *ctx);

/*
 * Sends n (1..7) words; words[0] must equal the context's msg_id. Blocks up
 * to timeout_ms for the tx acknowledgement (at least the controller's 1 s
 * transfer limit; 0 = default 1000), plus the domain-2 handshake wait.
 * 0, -EINVAL, -EBUSY (stalled), -ETIMEDOUT, -ENODEV (removed / link down),
 * -EIO, -ERESTARTSYS (signal during the handshake wait), -ECANCELED
 * (psl_liteipc_abort()). Process context;
 * may be called from a receive callback.
 */
int psl_liteipc_send(struct psl_liteipc_ctx *ctx, const u32 *words,
		     unsigned int n, unsigned int timeout_ms);

/*
 * Takes one queued message (contexts opened with cb == NULL): waits up to
 * timeout jiffies (0 = do not wait). 0, -EAGAIN (empty, timeout 0),
 * -ETIMEDOUT, -ERESTARTSYS, -EINVAL (context has a callback).
 */
int psl_liteipc_recv(struct psl_liteipc_ctx *ctx, struct psl_ipc_msg *msg,
		     unsigned long timeout);

#endif /* _PSL_LITEIPC_H */
