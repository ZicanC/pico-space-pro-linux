/* SPDX-License-Identifier: GPL-2.0 */
/*
 * psl_vivian_mbox.h - B2a mailbox controllers of the Vivian IPC domains.
 *
 * Specification: docs/driver-plan.md 4.1; docs/device-spec.md 5, 6;
 * docs/p0-dep-copro_liteipc.md (C). Interfaces: docs/p1-interfaces.md.
 * Owner next phase: drv-ipc.
 *
 * psl_vivian_mbox binds psl_vivian.ipc and registers one mbox_controller per
 * IPC domain (channels 3/3/3/9/3; domain 5 txdone_poll, domains 1-3
 * txdone_irq, domain 4 receive only). Clients are bound without DT:
 *
 *	chan = psl_vivian_mbox_chan(adev, PSL_IPC_DOM_PCIE, 2);
 *	if (IS_ERR(chan)) return PTR_ERR(chan);	   // -EPROBE_DEFER too
 *	cl->dev = &adev->dev; cl->rx_callback = ...; cl->tx_block = true;
 *	cl->tx_tout = 1000;
 *	ret = mbox_bind_client(chan, cl);
 *
 * Messages are struct psl_ipc_msg in both directions:
 *  - mbox_send_message(chan, msg): msg must stay valid until the send
 *    completed (tx_block = true: until mbox_send_message returns). The
 *    controller copies it in send_data. The result of a blocking send is
 *    NOT the return value of mbox_send_message (the mailbox core returns
 *    the queue token there): it is the r of the client's tx_done callback:
 *    0, -ETIMEDOUT (no acknowledgement / channel busy / ring full for
 *    1 s, measured from the start of the transfer), -EIO (link down or
 *    ring corrupt), -EINVAL (n not 1..7), or -ETIME from the core's own
 *    tx_tout (use tx_tout >= 1100 so the controller's 1 s limit fires
 *    first). Domain 5 has no tx-ack: completion is SEND != 1 (polled).
 *  - rx_callback(cl, void *data): data is a const struct psl_ipc_msg *
 *    (n = 7: the wire format has no length), valid only during the
 *    callback (copy it). Called from the controller's threaded irq
 *    handler, from its handshake work, and from mbox_bind_client() itself
 *    (replay of the early buffer): the client must be ready to receive
 *    before it binds. Process context; may not sleep long; must not bind
 *    or free channels.
 * The controller owns all its MSI vectors (11..28), acknowledges register-
 * mode receives (SEND = 2) itself, runs the memory-mode handshake on (4,2)
 * and queues up to 64 early messages per channel until a client binds
 * (oldest dropped). A register-mode MSI with SEND != 1 is spurious and is
 * neither acknowledged nor delivered.
 *
 * Status (drv-ipc phase): implemented (driver-plan 4.1).
 */
#ifndef _PSL_VIVIAN_MBOX_H
#define _PSL_VIVIAN_MBOX_H

#include <linux/auxiliary_bus.h>
#include <linux/mailbox_client.h>
#include <linux/mailbox_controller.h>
#include <linux/types.h>

/* IPC domains (device-spec 5.1). */
#define PSL_IPC_DOM_SCP		1	/* AP->V, 3 channels, tx-ack 26+c */
#define PSL_IPC_DOM_A55		2	/* AP->V, 3 channels, tx-ack 20+c, rings */
#define PSL_IPC_DOM_SH0		3	/* AP->V, 3 channels, tx-ack 23+c */
#define PSL_IPC_DOM_PCIE	4	/* V->AP, 9 channels, rx 11+c, rings c<=2 */
#define PSL_IPC_DOM_SH1		5	/* AP->V, 3 channels, no tx-ack (poll) */
#define PSL_IPC_NR_DOMS		6	/* index 0 unused */
#define PSL_IPC_MAX_CHANS	9

#define PSL_IPC_WORDS		7

/* One lite_ipc message: n valid words (1..7) in w[]. */
struct psl_ipc_msg {
	u32 n;
	u32 w[PSL_IPC_WORDS];
};

/* lite_ipc msg_id fields (device-spec 7). */
#define PSL_MSGID_TX_DOM(id)	(((id) >> 28) & 0xf)
#define PSL_MSGID_TX_CHAN(id)	(((id) >> 24) & 0xf)
#define PSL_MSGID_RX_CHAN(id)	(((id) >> 20) & 0xf)	/* in domain 4 */
#define PSL_MSGID_HANDSHAKE	0x2223130a
#define PSL_MSGID_LQ_AP		0x22231308
#define PSL_MSGID_SUSPEND	0x22131309

/*
 * Mailbox channel (domain, chan) of the controllers above consumer adev.
 * ERR_PTR(-EPROBE_DEFER) until psl_vivian_mbox registered its provider slot,
 * ERR_PTR(-EINVAL) for a bad domain/channel, ERR_PTR(-ENODEV) outside a
 * psl_vivian device. Adds a device link like psl_vivian_get_mbox().
 */
struct mbox_chan *psl_vivian_mbox_chan(struct auxiliary_device *adev,
				       unsigned int domain, unsigned int chan);

/*
 * Memory-mode handshake state of the current link cycle (driver-plan 4.1):
 * psl_vivian_mbox_mem_ready() is true once the 6 A55 channels switched to
 * the rings. psl_vivian_mbox_wait_mem_ready() sleeps up to timeout jiffies:
 * 0, -ETIMEDOUT, -ERESTARTSYS, -ENODEV (removed / link down),
 * -EPROBE_DEFER, -EIO (the handshake failed in this cycle: the channels
 * stay in register mode; a new request from Vivian restarts it). Both may
 * sleep (they look up the provider slot).
 */
bool psl_vivian_mbox_mem_ready(struct auxiliary_device *adev);
int psl_vivian_mbox_wait_mem_ready(struct auxiliary_device *adev,
				   unsigned long timeout);

#endif /* _PSL_VIVIAN_MBOX_H */
