/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: PRIVATE MOCK of vivian-ipc for the SERVICES layer
 * tests (qemu/wip/services only; never part of the main overlay).
 *
 * Provides what vivian-lq needs from vivian-ipc.h before CORE delivers it:
 * msg_id routing driven by the contract test hook
 *   x-ipc-a2v <dom> <chan> <w0> [w1 .. w6]   -> "ok" | "unhandled"
 * (logged like the real module: "S lipc.<id> ipc-tx d= c= mode=reg n= w=[..]")
 * and vivian_ipc_send() logged as the register-mode receive line the real
 * stack prints ("S lipc.<id> ipc-rx d=4 c= mode=reg w=[..]"), refused with
 * -EAGAIN while the link is not up, plus the mock-only hook
 *   x-ipc-v2a-last  -> "<chan> <w0> .. <wn-1>" (hex) or "none".
 * Everything else keeps the stub behaviour of vivian-ipc.c.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/cutils.h"
#include "../vivian-ep.h"
#include "../vivian-hooks.h"
#include "../vivian-ipc.h"

#define MOD "vivian-ipc-svcmock"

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
    char *last_v2a;
};

static void hook_a2v(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    g_auto(GStrv) w = g_strsplit(args, " ", -1);
    VivianIpcMsg m = { 0 };
    uint64_t dom, chan, v;
    VivianIpcHandler *h;
    g_autofree char *words = NULL;
    VivianStr st;
    unsigned i;

    if (!w[0] || !w[1] || !w[2] || qemu_strtou64(w[0], NULL, 0, &dom) ||
        qemu_strtou64(w[1], NULL, 0, &chan)) {
        vivian_hook_reply(ctx, "usage: x-ipc-a2v <dom> <chan> <w0> [..w6]");
        return;
    }
    for (i = 0; w[2 + i] && i < VIVIAN_IPC_WORDS; i++) {
        if (qemu_strtou64(w[2 + i], NULL, 0, &v)) {
            vivian_hook_reply(ctx, "bad-word");
            return;
        }
        m.w[i] = v;
    }
    m.n = i;
    words = vivian_log_fmt_words(m.w, m.n);
    h = g_hash_table_lookup(ipc->handlers, GUINT_TO_POINTER(m.w[0]));
    VLOG_S(ipc->s->log, vivian_log_stream_lipc(&st, m.w[0]), "ipc-tx",
           "d=%u c=%u mode=reg n=%u %s%s", (unsigned)dom, (unsigned)chan, m.n,
           words, h ? "" : " unhandled=1");
    if (!h) {
        vivian_hook_reply(ctx, "unhandled");
        return;
    }
    h->fn(h->opaque, dom, chan, &m);
    vivian_hook_reply(ctx, "ok");
}

static void hook_v2a_last(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;

    vivian_hook_reply(ctx, "%s", ipc->last_v2a ? ipc->last_v2a : "none");
}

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
                          (void *)MOD, "heartbeat on|off");
    vivian_hooks_register(ipc->s->hooks, "x-ipc-a2v", hook_a2v, ipc,
                          "x-ipc-a2v <dom> <chan> <w0> [..w6]");
    vivian_hooks_register(ipc->s->hooks, "x-ipc-v2a-last", hook_v2a_last, ipc,
                          "x-ipc-v2a-last: last V->AP message (svcmock)");
    VLOG_X(ipc->s->log, VIVIAN_STREAM_MODEL, "mock", "mod=vivian-ipc");
    return true;
}

void vivian_ipc_reset(VivianIPC *ipc)
{
    g_clear_pointer(&ipc->last_v2a, g_free);
}

void vivian_ipc_free(VivianIPC *ipc)
{
    if (!ipc) {
        return;
    }
    g_hash_table_destroy(ipc->handlers);
    g_free(ipc->last_v2a);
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
    g_autofree char *words = NULL;
    GString *s;
    VivianStr st;
    unsigned i;

    if (chan < 1 || chan >= VIVIAN_PCIE_CHANS || n < 1 ||
        n > VIVIAN_IPC_WORDS || VIVIAN_MSGID_RX_CHAN(w[0]) != chan) {
        VLOG_X(ipc->s->log, VIVIAN_STREAM_MODEL, "ipc-msgid-chan",
               "chan=%u n=%u w0=0x%x", chan, n, n ? w[0] : 0);
        return -EINVAL;
    }
    if (!vivian_link_is_up(ipc->s)) {
        return -EAGAIN;
    }
    words = vivian_log_fmt_words(w, n);
    VLOG_S(ipc->s->log, vivian_log_stream_lipc(&st, w[0]), "ipc-rx",
           "d=4 c=%u mode=reg %s", chan, words);
    s = g_string_new(NULL);
    g_string_printf(s, "%u", chan);
    for (i = 0; i < n; i++) {
        g_string_append_printf(s, " 0x%x", w[i]);
    }
    g_free(ipc->last_v2a);
    ipc->last_v2a = g_string_free(s, false);
    return 0;
}

int vivian_ipc_notify(VivianIPC *ipc, uint32_t word, bool coalesce)
{
    vivian_log_unimpl(ipc->s->log, MOD, "notify");
    return -ENOSYS;
}

bool vivian_ipc_consumed(VivianIPC *ipc, unsigned chan)
{
    return false;
}

void vivian_ipc_msi_resend(VivianIPC *ipc, unsigned chan)
{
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
}

void vivian_ipc_ap_mem_doorbell(VivianIPC *ipc, unsigned a55_chan)
{
}

void vivian_ipc_ap_send0(VivianIPC *ipc, int dom, unsigned chan)
{
}

void vivian_ipc_ap_ack(VivianIPC *ipc, unsigned chan, bool spurious)
{
}
