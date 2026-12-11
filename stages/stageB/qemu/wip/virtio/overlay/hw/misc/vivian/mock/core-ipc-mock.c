/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * PRIVATE TEST MOCK (VIRTIO layer, qemu/wip/virtio only; never merged):
 * the part of vivian-ipc.h the VIRTIO layer needs, following the contract
 * in that header: x-ipc-force-mem / x-ipc-a2v test hooks, memory-mode
 * rings 1 (AP->V drain on doorbell, spec 6.3) and 2 (V->AP notify with
 * coalescing, spec 6.4 / 9.5), consumed check, MSI resend, ready notifier.
 * No handshake, no register-mode sends, no other rings.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/cutils.h"
#include "qemu/timer.h"
#include "../vivian-ep.h"
#include "../vivian-hooks.h"
#include "../vivian-ipc.h"
#include "../vivian-vspace.h"

#define MOD "vivian-ipc-mock"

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
    Notifier link_notifier;
    bool mem;                   /* "H4 + post-delay" */
    uint64_t ringbuf;
    uint32_t w_rx[3];           /* model w of rings 2/4/6 */
    uint32_t r_tx[3];           /* model r of rings 1/3/5 */
    bool have_last;
    uint32_t last_word;         /* last element written to ring 2 */
    int64_t last_ms;
};

static uint64_t ring_addr(VivianIPC *ipc, unsigned k)
{
    return ipc->ringbuf + (k - 1) * VIVIAN_IPC_RING_SIZE;
}

static void kick_dispatch(VivianIPC *ipc, unsigned chan, uint32_t word,
                          const char *mode)
{
    VivianStr st;
    g_autofree char *w = vivian_log_fmt_words(&word, 1);

    VLOG_S(ipc->s->log, vivian_log_stream_ipc(&st, 2, chan), "ipc-tx",
           "d=2 c=%u mode=%s n=1 %s", chan, mode, w);
    if (word != 1 && word != 2) {
        VLOG_X(ipc->s->log, vivian_log_stream_ipc(&st, 2, chan), "kick-bad",
               "word=0x%x", word);
        return;
    }
    if (ipc->kick_fn) {
        ipc->kick_fn(ipc->kick_opaque, word);
    }
}

static bool msgid_dispatch(VivianIPC *ipc, int dom, int chan,
                           const VivianIpcMsg *m)
{
    VivianIpcHandler *h = g_hash_table_lookup(ipc->handlers,
                                              GUINT_TO_POINTER(m->w[0]));
    if (!h) {
        return false;
    }
    h->fn(h->opaque, dom, chan, m);
    return true;
}

/* ------------------------------------------------------------- hooks */

static void hook_force_mem(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    uint64_t a;
    unsigned c;

    if (!args || qemu_strtou64(args, NULL, 0, &a) || !a) {
        vivian_hook_reply(ctx, "usage: x-ipc-force-mem <ap-ringbuf>");
        return;
    }
    if (!vivian_link_is_up(ipc->s)) {
        vivian_hook_reply(ctx, "link-down");
        return;
    }
    ipc->ringbuf = a;
    vivian_dma_register(ipc->s, "ap:ipcbuf", a, VIVIAN_IPC_RINGBUF_SIZE, 0,
                        "ipcbuf");
    for (c = 0; c < 3; c++) {
        vivian_dma_ld32(ipc->s, ring_addr(ipc, VIVIAN_IPC_RING_RX(c)) + 0x10,
                        &ipc->w_rx[c], "ipcbuf");
        vivian_dma_ld32(ipc->s, ring_addr(ipc, VIVIAN_IPC_RING_TX(c)) + 0x0c,
                        &ipc->r_tx[c], "ipcbuf");
    }
    ipc->have_last = false;
    ipc->mem = true;
    VLOG_S(ipc->s->log, VIVIAN_STREAM_HS, "hs",
           "state=done forced=1 base=ap:ipcbuf");
    notifier_list_notify(&ipc->ready_notifiers, NULL);
    vivian_hook_reply(ctx, "ok");
}

static void hook_a2v(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 0);
    uint64_t dom, chan, v;
    VivianIpcMsg m = { .n = 0 };
    unsigned i;

    if (!w[0] || !w[1] || !w[2] || qemu_strtou64(w[0], NULL, 0, &dom) ||
        qemu_strtou64(w[1], NULL, 0, &chan)) {
        vivian_hook_reply(ctx, "usage: x-ipc-a2v <dom> <chan> <w0> [..w6]");
        return;
    }
    for (i = 0; w[2 + i] && i < VIVIAN_IPC_WORDS; i++) {
        if (qemu_strtou64(w[2 + i], NULL, 0, &v)) {
            vivian_hook_reply(ctx, "usage: bad word");
            return;
        }
        m.w[i] = v;
        m.n = i + 1;
    }
    if (dom == VIVIAN_DOM_A55 && chan == ipc->kick_chan) {
        kick_dispatch(ipc, chan, m.w[0], "reg");
        vivian_hook_reply(ctx, "ok");
        return;
    }
    vivian_hook_reply(ctx, msgid_dispatch(ipc, dom, chan, &m) ? "ok"
                                                              : "unhandled");
}

/* --------------------------------------------------------- lifecycle */

static void ipc_link_changed(Notifier *n, void *data)
{
    VivianIPC *ipc = container_of(n, VivianIPC, link_notifier);
    const VivianLinkEvent *ev = data;

    if (ev->new_state == VIVIAN_LINK_DOWN) {
        ipc->mem = false;
        ipc->ringbuf = 0;
        memset(ipc->w_rx, 0, sizeof(ipc->w_rx));
        memset(ipc->r_tx, 0, sizeof(ipc->r_tx));
        ipc->have_last = false;
    }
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
    ipc->link_notifier.notify = ipc_link_changed;
    vivian_link_notifier_add(ipc->s, &ipc->link_notifier);
    vivian_hooks_register(ipc->s->hooks, "heartbeat", vivian_hook_stub,
                          (void *)MOD, "heartbeat on|off: (mock)");
    vivian_hooks_register(ipc->s->hooks, "x-ipc-force-mem", hook_force_mem,
                          ipc, "x-ipc-force-mem <addr>: jump to H4");
    vivian_hooks_register(ipc->s->hooks, "x-ipc-a2v", hook_a2v, ipc,
                          "x-ipc-a2v <dom> <chan> <w0> [..]: route AP->V");
    VLOG_X(ipc->s->log, VIVIAN_STREAM_MODEL, "mock", "mod=vivian-ipc");
    return true;
}

void vivian_ipc_reset(VivianIPC *ipc)
{
    ipc->mem = false;
    ipc->ringbuf = 0;
    ipc->have_last = false;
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
    VivianEPState *s = ipc->s;
    uint64_t ring = ring_addr(ipc, VIVIAN_IPC_RING_RX(0));
    int64_t now = qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL);
    uint8_t el[VIVIAN_IPC_RING_ESZ] = { 0 };
    uint32_t r, w = ipc->w_rx[0];
    VivianStr st;
    g_autofree char *ws = NULL;

    if (!ipc->mem || !vivian_link_is_up(s)) {
        return -EAGAIN;
    }
    if (!vivian_dma_ld32(s, ring + 0x0c, &r, "ipcbuf")) {
        return -EIO;
    }
    if (coalesce && ipc->have_last && ipc->last_word == word && r != w) {
        if (now - ipc->last_ms >= 2000) {
            ipc->last_ms = now;
            vivian_msi(s, VIVIAN_MSI_VQ);
        }
        return 0;
    }
    if ((w + 1) % VIVIAN_IPC_RING_N == r) {
        return -EAGAIN;
    }
    stl_le_p(el, word);
    if (!vivian_dma_write(s, ring + VIVIAN_IPC_RING_HDR +
                          VIVIAN_IPC_RING_ESZ * w, el, sizeof(el), "ipcbuf")) {
        return -EIO;
    }
    w = (w + 1) % VIVIAN_IPC_RING_N;
    if (!vivian_dma_st32(s, ring + 0x10, w, "ipcbuf")) {
        return -EIO;
    }
    ipc->w_rx[0] = w;
    ipc->have_last = true;
    ipc->last_word = word;
    ipc->last_ms = now;
    ws = vivian_log_fmt_words(&word, 1);
    VLOG_S(s->log, vivian_log_stream_ipc(&st, 4, 0), "ipc-rx",
           "d=4 c=0 mode=mem %s", ws);
    vivian_msi(s, VIVIAN_MSI_VQ);
    return 0;
}

bool vivian_ipc_consumed(VivianIPC *ipc, unsigned chan)
{
    uint32_t r;

    if (!ipc->mem || chan > 2 ||
        !vivian_dma_ld32(ipc->s, ring_addr(ipc, VIVIAN_IPC_RING_RX(chan)) +
                         0x0c, &r, "ipcbuf")) {
        return false;
    }
    return r == ipc->w_rx[chan];
}

void vivian_ipc_msi_resend(VivianIPC *ipc, unsigned chan)
{
    vivian_msi(ipc->s, VIVIAN_MSI_RX_BASE + chan);
}

VivianHsState vivian_ipc_hs_state(VivianIPC *ipc)
{
    return ipc->mem ? VIVIAN_HS_MEM : VIVIAN_HS_IDLE;
}

bool vivian_ipc_mem_ready(VivianIPC *ipc)
{
    return ipc->mem;
}

void vivian_ipc_ready_notifier_add(VivianIPC *ipc, Notifier *n)
{
    notifier_list_add(&ipc->ready_notifiers, n);
}

uint64_t vivian_ipc_ringbuf(VivianIPC *ipc)
{
    return ipc->ringbuf;
}

bool vivian_ipc_ring_known(VivianIPC *ipc)
{
    return ipc->ringbuf != 0;
}

void vivian_ipc_ap_message(VivianIPC *ipc, int dom, int chan,
                           const VivianIpcMsg *m)
{
    if (dom == VIVIAN_DOM_A55 && (unsigned)chan == ipc->kick_chan) {
        kick_dispatch(ipc, chan, m->w[0], "reg");
        return;
    }
    msgid_dispatch(ipc, dom, chan, m);
}

/* Memory-mode doorbell on (2,c): drain ring 2c+1 (spec 6.3). */
void vivian_ipc_ap_mem_doorbell(VivianIPC *ipc, unsigned a55_chan)
{
    VivianEPState *s = ipc->s;
    uint64_t ring;
    uint32_t w, r;

    if (a55_chan > 2 || !ipc->ringbuf) {
        return;
    }
    ring = ring_addr(ipc, VIVIAN_IPC_RING_TX(a55_chan));
    if (!vivian_dma_ld32(s, ring + 0x10, &w, "ipcbuf")) {
        return;
    }
    r = ipc->r_tx[a55_chan];
    if (w >= VIVIAN_IPC_RING_N) {
        VLOG_X(s->log, VIVIAN_STREAM_MODEL, "ipc-ring-idx", "w=0x%x", w);
        return;
    }
    while (r != w) {
        uint8_t el[VIVIAN_IPC_RING_ESZ];
        VivianIpcMsg m = { .n = VIVIAN_IPC_WORDS };
        unsigned i;

        if (!vivian_dma_read(s, ring + VIVIAN_IPC_RING_HDR +
                             VIVIAN_IPC_RING_ESZ * r, el, sizeof(el),
                             "ipcbuf")) {
            return;
        }
        r = (r + 1) % VIVIAN_IPC_RING_N;
        for (i = 0; i < VIVIAN_IPC_WORDS; i++) {
            m.w[i] = ldl_le_p(el + 4 * i);
        }
        ipc->r_tx[a55_chan] = r;
        vivian_dma_st32(s, ring + 0x0c, r, "ipcbuf");
        if (a55_chan == ipc->kick_chan) {
            kick_dispatch(ipc, a55_chan, m.w[0], "mem");
        } else {
            msgid_dispatch(ipc, VIVIAN_DOM_A55, a55_chan, &m);
        }
    }
}

void vivian_ipc_ap_send0(VivianIPC *ipc, int dom, unsigned chan)
{
}

void vivian_ipc_ap_ack(VivianIPC *ipc, unsigned chan, bool spurious)
{
}
