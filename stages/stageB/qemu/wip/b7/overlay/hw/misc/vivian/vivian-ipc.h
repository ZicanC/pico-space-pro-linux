/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: IPC engine above the PL320 registers: memory-mode
 * rings, the Vivian-initiated handshake and V-side routing by msg_id
 * (docs/device-spec.md sections 5.4, 6, 7).
 * Owner: CORE. Status: IMPLEMENTED.
 *
 * Users:
 *   vivian-mbox  -> the "called by vivian-mbox" functions (AP doorbells)
 *   vivian-rsc   -> vivian_ipc_notify(0xa55), consumed check, ready notifier
 *   vivian-vq    -> kick handler on (2, peer_ipc_rx_chan), vivian_ipc_notify()
 *   vivian-lq    -> msg_id 0x22231308 handler, vivian_ipc_send() on (4,2)
 *   vivian-pm    -> vivian_ipc_send() of 0x22131309 on (4,1)
 *
 * Logging owned here:
 *   S lipc.<id> ipc-tx d= c= mode=reg|mem n= w=[..] [len=?] [unhandled=1]
 *        AP->V lite_ipc. N9: register mode lists the DRs written before the
 *        doorbell, memory mode trims to the known length of the msg_id
 *        (0x2223130a 6, 0x22231308 5, else 7 + "len=?"). N15: words that
 *        carry an AP DMA address (0x2223130a words 2-3, 0x22231308 words 1-2,
 *        0x2223130c words 2-3) print as "<sym>.lo,<sym>.hi" (registered
 *        "ap:*" symbol or "ap:?k"); ap:ipcbuf (handshake, H1) and ap:lqbuf
 *        (0x22231308, size = w3 << 14) are registered before the line.
 *   S ipc.d2c<c> ipc-tx d=2 c= mode= n= w=[..]        AP->V raw kick word
 *   X ipc.d2c<c> kick-bad w= / kick-unhandled w=
 *   S lipc.<id>|ipc.d4c0 ipc-rx d=4 c= mode=mem w=[..] V->AP written to a ring
 *     (register-mode ipc-rx lines are logged by vivian-mbox when it writes DRs)
 *   S hs hs state=req retry=K
 *   S hs hs state=ringinfo base=ap:ipcbuf size= n= esz= retry=K
 *   S hs hs state=resp
 *   S hs hs state=done why=ack|timeout|send0 [early=1] | state=done forced=1
 *   S hs hs state=ready            (hs-post-delay over: memory mode usable)
 *   S hs hs state=failed why=no-ringinfo|bad-ringinfo
 *   S hs hs state=idle why=link    (link down left a non-idle handshake)
 *   X hs hs-no-ringinfo / hs-bad-ringinfo / hs-failed / hs-unexpected /
 *     hs-ap-still-reg / hs-req-skipped,
 *   X ipc.d2c<c>|ipc.d4c<c> ipc-ring-idx / ipc-ring-hdr / ipc-txq-overflow /
 *     ipc-msgid-chan
 * Memory-mode ring indexes are accessed only with vivian_dma_ld32/st32, in a
 * separate call after the payload (spec 6.2).
 *
 * Handshake (spec 6.6, model side): trigger = link UP and iatu-ready and MSI
 * vector 13 unmasked, then hs-delay -> request {0x2223130a, 0 x6} on (4,2)
 * (register mode), resent every hs-retry while no ring info arrived (at most
 * hs-retry-max resends; a resend is skipped while (4,2) is still busy);
 * ring info {id, 0xc000, lo, hi, n, esz} validated (size 0xc000, n >= 2,
 * esz >= 28 and a multiple of 4, n*esz + 0x40 <= 0x2000, address != 0);
 * after hs-resp-delay the response {id, 0 x6} -> H3; H4 on the AP's SEND=2
 * for the response, hs-resp-timeout, or an AP SEND=0 on (2,c<=2) in H2/H3
 * (early=1, the response is then not sent). H4 reads the ring indexes from
 * the ring headers; V->AP messages of (4,0..2) are queued from H2 until
 * hs-post-delay after H4, then written to the rings. "X hs-no-ringinfo
 * hint=ap-replay?" 130 s after the first request without ring info.
 *
 * Test hooks registered here (contract for layer tests, see
 * docs/p1-interfaces.md; not part of the device behaviour):
 *   x-ipc-force-mem <ap-ringbuf-addr>  jump to H4 with the post-delay already
 *        elapsed, ring buffer at the given AP address (laid out by the test
 *        with qtestlib ipc_ringbuf_init: n=254, esz=32); ready notifiers run;
 *        reply "ok" ("no-link" when the link is not up)
 *   x-ipc-a2v <dom> <chan> <w0> [w1 .. w6]  route an AP->V message as if it
 *        arrived in register mode on (dom,chan) (no SEND/tx-ack); reply "ok"
 *        or "unhandled"
 *   x-ipc-v2a <chan> <w0> [w1 .. w6]  vivian_ipc_send() (chan 1..8) or
 *        vivian_ipc_notify(w0, false) (chan 0); reply "ok" or "err <errno>"
 *   x-ipc-notify <word> [coalesce 0|1]  vivian_ipc_notify(); "ok"/"err <errno>"
 *   x-ipc-state  reply "hs=<state> mem=<0|1> ring=<0|1>"
 * Hook "heartbeat on|off" (spec 7, 16): {0x22231003, 2, 0 x5} on (4,2) every
 * 10 s while on (property heartbeat= sets the initial value).
 */

#ifndef HW_MISC_VIVIAN_IPC_H
#define HW_MISC_VIVIAN_IPC_H

#include "qemu/notify.h"
#include "vivian-types.h"

/* One lite_ipc message: n valid words (1..7), unused words are 0. */
typedef struct VivianIpcMsg {
    uint32_t w[VIVIAN_IPC_WORDS];
    unsigned n;
} VivianIpcMsg;

/* Memory-mode geometry (spec 6.1, 6.2). */
#define VIVIAN_IPC_RINGBUF_SIZE 0xc000
#define VIVIAN_IPC_RING_SIZE    0x2000
#define VIVIAN_IPC_RING_N       254
#define VIVIAN_IPC_RING_ESZ     32
#define VIVIAN_IPC_RING_HDR     0x40
/* Ring k (1..6) at (k-1)*0x2000: 1=(2,0) 2=(4,0) 3=(2,1) 4=(4,1) 5=(2,2) 6=(4,2) */
#define VIVIAN_IPC_RING_TX(c)   (2 * (c) + 1)       /* AP->V ring of (2,c) */
#define VIVIAN_IPC_RING_RX(c)   (2 * (c) + 2)       /* V->AP ring of (4,c) */

/* Handshake state (spec 6.6, model side). */
typedef enum VivianHsState {
    VIVIAN_HS_IDLE = 0,     /* H0 */
    VIVIAN_HS_REQUEST,      /* H1: request sent / being resent */
    VIVIAN_HS_RINGINFO,     /* H2: ring info received, response pending */
    VIVIAN_HS_RESPONSE,     /* H3: response sent, waiting for the AP switch */
    VIVIAN_HS_MEM,          /* H4: memory mode */
    VIVIAN_HS_FAILED,       /* H5 */
} VivianHsState;

VivianIPC *vivian_ipc_new(VivianEPState *s);
bool vivian_ipc_realize(VivianIPC *ipc, Error **errp);
void vivian_ipc_reset(VivianIPC *ipc);
void vivian_ipc_free(VivianIPC *ipc);

/* ------------------------------------------------- AP -> V routing */
/*
 * Handler for an AP->V lite_ipc message whose word 0 == msg_id (spec 7),
 * from any of (2,1) (2,2) and the domain 1/3/5 channels, in either mode.
 * dom/chan = channel it arrived on. m is valid only during the call.
 * Register-mode acknowledgement (SEND=2 + tx-ack) has already been done
 * by vivian-mbox before the handler runs. One handler per msg_id;
 * unregistered ids are logged "S lipc.<id> ipc-tx ... unhandled=1".
 * Built in (vivian-ipc): 0x2223130a handshake, 0x2213130d, 0x2223130c.
 */
typedef void (*VivianIpcMsgFn)(void *opaque, int dom, int chan,
                               const VivianIpcMsg *m);
void vivian_ipc_register_msgid(VivianIPC *ipc, uint32_t msg_id,
                               VivianIpcMsgFn fn, void *opaque);

/*
 * Handler for the raw virtio kick channel (2, a55_chan) (resource table
 * peer_ipc_rx_chan, template value 0): word = 1 << vq (spec 7, 9.5).
 * Other words are logged "X kick-bad" by vivian-ipc and not passed on.
 */
typedef void (*VivianIpcKickFn)(void *opaque, uint32_t word);
void vivian_ipc_set_kick_handler(VivianIPC *ipc, unsigned a55_chan,
                                 VivianIpcKickFn fn, void *opaque);

/* -------------------------------------------------------- V -> AP */
/*
 * Sends a lite_ipc message on (4,chan), chan 1..8 (chan 0 is the raw
 * channel: use vivian_ipc_notify). Checks w[0][23:20] == chan ("X ipc-msgid-
 * chan", -EINVAL). The transport is chosen per spec 6.6 (last paragraph):
 * register mode via vivian_mbox_post() in H0/H1/H5 and always for chan >= 3;
 * for chan <= 2 queued from H2 until the H4 post-delay ends, then written to
 * ring 2c+2 (+ vivian_msi(11+chan)); ring full -> retried every 1 ms.
 * Returns 0 (sent or queued), -EINVAL, -ENOSPC (queue overflow, X logged),
 * -EAGAIN (link not up: dropped, spec 1.1).
 */
int vivian_ipc_send(VivianIPC *ipc, unsigned chan, const uint32_t *w,
                    unsigned n);

/*
 * Raw one-word message on (4,0) through ring 2 + MSI 11 (0xa55, vq
 * notifications 1/2; spec 8.5, 9.5). Only possible once the handshake is in
 * H4 and the post-delay is over (-EAGAIN otherwise, nothing logged).
 * coalesce: if the last unconsumed element of ring 2 equals word, no new
 * element is written (only the MSI is re-sent when it is older than 2 s).
 * Returns 0, -EAGAIN, -EIO (DMA failure, logged).
 */
int vivian_ipc_notify(VivianIPC *ipc, uint32_t word, bool coalesce);

/*
 * True when the AP has consumed everything the model wrote to the ring of
 * (4,chan) (DMA read of r == model w). False when not in memory mode or on
 * a DMA failure. Used for the 0xa55 consumption rule and the MSI 11 expiry.
 */
bool vivian_ipc_consumed(VivianIPC *ipc, unsigned chan);
/* Re-sends only the MSI of (4,chan) (11 + chan), through vivian_msi(). */
void vivian_ipc_msi_resend(VivianIPC *ipc, unsigned chan);

/* ------------------------------------------------------ handshake state */
VivianHsState vivian_ipc_hs_state(VivianIPC *ipc);
/*
 * Re-evaluates the handshake trigger (stage B7: vivian-boot calls it when
 * the boot stage ends; the trigger itself also requires
 * vivian_boot_hs_allowed()).
 */
void vivian_ipc_hs_kick(VivianIPC *ipc);
/* H4 reached and hs-post-delay elapsed in the current link cycle. */
bool vivian_ipc_mem_ready(VivianIPC *ipc);
/* Runs (data = NULL) when vivian_ipc_mem_ready() becomes true (once per cycle). */
void vivian_ipc_ready_notifier_add(VivianIPC *ipc, Notifier *n);
/* AP ring buffer DMA address ("ap:ipcbuf"), 0 before H2 of this cycle. */
uint64_t vivian_ipc_ringbuf(VivianIPC *ipc);

/* ------------------------------------------- called by vivian-mbox only */
/* Ring base known (H2 or later in this cycle). */
bool vivian_ipc_ring_known(VivianIPC *ipc);
/* Register-mode AP->V message on (dom,chan); n = DR words written since the last doorbell. */
void vivian_ipc_ap_message(VivianIPC *ipc, int dom, int chan,
                           const VivianIpcMsg *m);
/* Memory-mode doorbell on (2,a55_chan): drain ring 2c+1 (spec 6.3). */
void vivian_ipc_ap_mem_doorbell(VivianIPC *ipc, unsigned a55_chan);
/* AP wrote SEND = 0 on (dom,chan) (memory-mode preamble, spec 5.3 / 6.6 H3). */
void vivian_ipc_ap_send0(VivianIPC *ipc, int dom, unsigned chan);
/* AP wrote SEND = 2 on (4,chan) (register-mode receive ack). */
void vivian_ipc_ap_ack(VivianIPC *ipc, unsigned chan, bool spurious);

#endif /* HW_MISC_VIVIAN_IPC_H */
