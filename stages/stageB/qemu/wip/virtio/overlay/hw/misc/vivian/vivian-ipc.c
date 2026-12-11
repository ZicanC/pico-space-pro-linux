/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: memory-mode rings, handshake, V-side msg_id
 * routing. Specification: docs/device-spec.md 5.4, 6, 7.
 * Interface: vivian-ipc.h.
 * Status: STUB - registrations are recorded, nothing is sent or routed.
 * To be implemented by CORE.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"

#define MOD "vivian-ipc"

typedef struct VivianIpcHandler {
    VivianIpcMsgFn fn;
    void *opaque;
} VivianIpcHandler;

struct VivianIPC {
    VivianEPState *s;
    GHashTable *handlers;       /* msg_id -> VivianIpcHandler */
    VivianIpcKickFn kick_fn;
    void *kick_opaque;
    unsigned kick_chan;
    NotifierList ready_notifiers;
};

VivianIPC *vivian_ipc_new(VivianEPState *s)
{
    VivianIPC *ipc = g_new0(VivianIPC, 1);

    ipc->s = s;
    ipc->handlers = g_hash_table_new_full(g_direct_hash, g_direct_equal,
                                          NULL, g_free);
    notifier_list_init(&ipc->ready_notifiers);
    return ipc;
}

bool vivian_ipc_realize(VivianIPC *ipc, Error **errp)
{
    vivian_hooks_register(ipc->s->hooks, "heartbeat", vivian_hook_stub,
                          (void *)MOD, "heartbeat on|off: 0x22231003 every "
                          "10 s on (4,2)");
    return true;
}

void vivian_ipc_reset(VivianIPC *ipc)
{
}

void vivian_ipc_free(VivianIPC *ipc)
{
    if (!ipc) {
        return;
    }
    g_hash_table_destroy(ipc->handlers);
    g_free(ipc);
}

void vivian_ipc_register_msgid(VivianIPC *ipc, uint32_t msg_id,
                               VivianIpcMsgFn fn, void *opaque)
{
    VivianIpcHandler *h = g_new0(VivianIpcHandler, 1);

    h->fn = fn;
    h->opaque = opaque;
    g_hash_table_insert(ipc->handlers, GUINT_TO_POINTER(msg_id), h);
}

void vivian_ipc_set_kick_handler(VivianIPC *ipc, unsigned a55_chan,
                                 VivianIpcKickFn fn, void *opaque)
{
    ipc->kick_chan = a55_chan;
    ipc->kick_fn = fn;
    ipc->kick_opaque = opaque;
}

int vivian_ipc_send(VivianIPC *ipc, unsigned chan, const uint32_t *w,
                    unsigned n)
{
    vivian_log_unimpl(ipc->s->log, MOD, "send");
    return -ENOSYS;
}

int vivian_ipc_notify(VivianIPC *ipc, uint32_t word, bool coalesce)
{
    vivian_log_unimpl(ipc->s->log, MOD, "notify");
    return -ENOSYS;
}

bool vivian_ipc_consumed(VivianIPC *ipc, unsigned chan)
{
    vivian_log_unimpl(ipc->s->log, MOD, "consumed");
    return false;
}

void vivian_ipc_msi_resend(VivianIPC *ipc, unsigned chan)
{
    vivian_log_unimpl(ipc->s->log, MOD, "msi_resend");
}

VivianHsState vivian_ipc_hs_state(VivianIPC *ipc)
{
    return VIVIAN_HS_IDLE;
}

bool vivian_ipc_mem_ready(VivianIPC *ipc)
{
    return false;
}

void vivian_ipc_ready_notifier_add(VivianIPC *ipc, Notifier *n)
{
    notifier_list_add(&ipc->ready_notifiers, n);
}

uint64_t vivian_ipc_ringbuf(VivianIPC *ipc)
{
    return 0;
}

bool vivian_ipc_ring_known(VivianIPC *ipc)
{
    return false;
}

void vivian_ipc_ap_message(VivianIPC *ipc, int dom, int chan,
                           const VivianIpcMsg *m)
{
    vivian_log_unimpl(ipc->s->log, MOD, "ap_message");
}

void vivian_ipc_ap_mem_doorbell(VivianIPC *ipc, unsigned a55_chan)
{
    vivian_log_unimpl(ipc->s->log, MOD, "ap_mem_doorbell");
}

void vivian_ipc_ap_send0(VivianIPC *ipc, int dom, unsigned chan)
{
    vivian_log_unimpl(ipc->s->log, MOD, "ap_send0");
}

void vivian_ipc_ap_ack(VivianIPC *ipc, unsigned chan, bool spurious)
{
    vivian_log_unimpl(ipc->s->log, MOD, "ap_ack");
}
