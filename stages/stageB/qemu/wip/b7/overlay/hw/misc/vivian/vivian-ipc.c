/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: memory-mode rings, handshake, V-side msg_id
 * routing. Specification: docs/device-spec.md 5.4 (transport choice), 6.1-6.4
 * (rings), 6.6 (handshake, races), 7 (routing), 14.2/14.3 N9 N15 (logging).
 * Interface and log formats: vivian-ipc.h.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-dw.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"
#include "vivian-boot.h"
#include "vivian-mbox.h"
#include "vivian-vspace.h"

#define IPC_A55_CHANS       3               /* (2,0..2) / (4,0..2) have rings */
#define IPC_TXQ_DEPTH       64
#define IPC_RING_RETRY_MS   1               /* ring full: retry (spec 6.4) */
#define IPC_HS_HINT_MS      130000          /* 120 s + 10 s (spec 6.6 race 1) */
#define IPC_HEARTBEAT_MS    10000
#define IPC_COALESCE_MSI_MS 2000            /* spec 9.5 */
#define IPC_ELEM_BYTES      (4 * VIVIAN_IPC_WORDS)

typedef struct VivianIpcHandler {
    VivianIpcMsgFn fn;
    void *opaque;
} VivianIpcHandler;

/* AP -> V ring of (2,c): ring 2c+1 */
typedef struct VivianIpcTxRing {
    uint32_t r;                     /* model read index */
    bool corrupt;
    bool hdr_checked;
} VivianIpcTxRing;

/* V -> AP ring of (4,c): ring 2c+2, plus the send queue of the channel */
typedef struct VivianIpcRxRing {
    VivianIPC *ipc;
    unsigned c;
    uint32_t w;                     /* model write index */
    bool corrupt;
    bool hdr_checked;
    bool paused;                    /* hs-ap-still-reg: wait one post-delay */
    VivianIpcMsg q[IPC_TXQ_DEPTH];
    unsigned qhead;
    unsigned qcount;
    bool last_valid;                /* last element written (coalescing) */
    uint32_t last_word0;
    int64_t last_ms;
    QEMUTimer *retry_timer;         /* ring full */
    QEMUTimer *pause_timer;         /* end of a still-reg pause */
} VivianIpcRxRing;

struct VivianIPC {
    VivianEPState *s;
    bool realized;
    GHashTable *handlers;           /* msg_id -> VivianIpcHandler */
    VivianIpcKickFn kick_fn;
    void *kick_opaque;
    unsigned kick_chan;
    NotifierList ready_notifiers;
    Notifier link_notifier;
    Notifier mask_notifier;
    Notifier iatu_notifier;

    /* handshake (one link cycle) */
    VivianHsState hs;
    bool trigger_armed;             /* H0: hs-delay timer running */
    unsigned retry;                 /* requests sent - 1 */
    bool ringinfo_seen;
    uint64_t ringbuf;
    uint32_t ring_n;
    uint32_t ring_esz;
    bool mem_ready;
    QEMUTimer *hs_timer;            /* H0 delay, H1 resend, H2 delay, H3 timeout */
    QEMUTimer *post_timer;          /* H4 post-delay */
    QEMUTimer *hint_timer;          /* 130 s without ring info */
    VivianIpcTxRing tx[IPC_A55_CHANS];
    VivianIpcRxRing rx[IPC_A55_CHANS];

    bool heartbeat;
    QEMUTimer *hb_timer;

    /* B2a test hooks (P3): kept across link cycles, cleared at QEMU reset */
    bool hs_reject_armed;           /* x-ipc-hs-reject: next ring info -> {id, 1} */
    unsigned hs_burst;              /* x-ipc-hs-burst <n>: next request sent n times */
};
#define IPC_HS_BURST_MAX    16

static const char *hs_name(VivianHsState st)
{
    switch (st) {
    case VIVIAN_HS_IDLE: return "idle";
    case VIVIAN_HS_REQUEST: return "req";
    case VIVIAN_HS_RINGINFO: return "ringinfo";
    case VIVIAN_HS_RESPONSE: return "resp";
    case VIVIAN_HS_MEM: return "done";
    case VIVIAN_HS_FAILED: return "failed";
    default: return "?";
    }
}

static int64_t now_ms(void)
{
    return qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL);
}

static uint64_t ring_addr(VivianIPC *ipc, unsigned k)
{
    return ipc->ringbuf + (uint64_t)(k - 1) * VIVIAN_IPC_RING_SIZE;
}

/* ------------------------------------------------------- formatting */

/* index of the low word of an AP DMA address in an AP->V message, or -1 */
static int addr_word(uint32_t msg_id, unsigned n)
{
    switch (msg_id) {
    case VIVIAN_MSGID_HANDSHAKE:
    case VIVIAN_MSGID_GETLOG:
        return n >= 4 ? 2 : -1;
    case VIVIAN_MSGID_LQ_AP:
        return n >= 3 ? 1 : -1;
    default:
        return -1;
    }
}

static char *fmt_words_sym(VivianLog *log, const uint32_t *w, unsigned n,
                           int aw)
{
    GString *s = g_string_new("w=[");
    unsigned i;

    for (i = 0; i < n; i++) {
        const char *sep = i ? "," : "";
        if (aw >= 0 && (int)i == aw && (w[i] || w[i + 1])) {
            VivianStr b;
            const char *sym = vivian_log_ap_addr(
                log, ((uint64_t)w[i + 1] << 32) | w[i], &b);
            g_string_append_printf(s, "%s%s.lo,%s.hi", sep, sym, sym);
            i++;
            continue;
        }
        g_string_append_printf(s, "%s0x%x", sep, w[i]);
    }
    g_string_append_c(s, ']');
    return g_string_free(s, false);
}

static unsigned mem_len(uint32_t msg_id, bool *known)
{
    *known = true;
    switch (msg_id) {
    case VIVIAN_MSGID_HANDSHAKE: return 6;
    case VIVIAN_MSGID_LQ_AP: return 5;
    default:
        *known = false;
        return VIVIAN_IPC_WORDS;
    }
}

/* ---------------------------------------------------------- routing */

/*
 * Delivers one AP->V message (spec 7). mem: arrived through a ring (m->n is
 * then the full element, trimmed here for the log). Returns true when a
 * handler took it.
 */
static bool ipc_route(VivianIPC *ipc, int dom, int chan,
                      const VivianIpcMsg *m, bool mem)
{
    VivianEPState *s = ipc->s;
    VivianIpcHandler *h;
    VivianIpcMsg msg = *m;
    g_autofree char *words = NULL;
    uint32_t id = msg.w[0];
    bool known = true;
    VivianStr st;
    int aw;

    if (dom == VIVIAN_DOM_A55 && (unsigned)chan == ipc->kick_chan) {
        /* raw virtio kick: word = 1 << vq (spec 7, 9.5) */
        unsigned n = mem ? 1 : msg.n;
        words = vivian_log_fmt_words(msg.w, n);
        VLOG_S(s->log, vivian_log_stream_ipc(&st, dom, chan), "ipc-tx",
               "d=%d c=%d mode=%s n=%u %s", dom, chan, mem ? "mem" : "reg",
               n, words);
        if (id != 1 && id != 2) {
            VLOG_X(s->log, vivian_log_stream_ipc(&st, dom, chan), "kick-bad",
                   "w=0x%x", id);
            return false;
        }
        if (!ipc->kick_fn) {
            VLOG_X(s->log, vivian_log_stream_ipc(&st, dom, chan),
                   "kick-unhandled", "w=0x%x", id);
            return false;
        }
        ipc->kick_fn(ipc->kick_opaque, id);
        return true;
    }

    if (mem) {
        unsigned i;

        /* N9 length; words past it are stale slot bytes: pass them as 0 */
        msg.n = mem_len(id, &known);
        for (i = msg.n; i < VIVIAN_IPC_WORDS; i++) {
            msg.w[i] = 0;
        }
    }
    /* N15: register the AP addresses the line introduces before logging */
    if (id == VIVIAN_MSGID_HANDSHAKE && ipc->hs == VIVIAN_HS_REQUEST &&
        msg.n >= 4) {
        uint64_t a = ((uint64_t)msg.w[3] << 32) | msg.w[2];
        if (a) {
            vivian_dma_register(s, "ap:ipcbuf", a, VIVIAN_IPC_RINGBUF_SIZE, 0,
                                "ipcbuf");
        }
    } else if (id == VIVIAN_MSGID_LQ_AP && msg.n >= 4) {
        uint64_t a = ((uint64_t)msg.w[2] << 32) | msg.w[1];
        if (a) {
            vivian_dma_register(s, "ap:lqbuf", a, (uint64_t)msg.w[3] << 14, 0,
                                "lqbuf");
        }
    }
    h = g_hash_table_lookup(ipc->handlers, GUINT_TO_POINTER(id));
    aw = addr_word(id, msg.n);
    words = fmt_words_sym(s->log, msg.w, msg.n, aw);
    VLOG_S(s->log, vivian_log_stream_lipc(&st, id), "ipc-tx",
           "d=%d c=%d mode=%s n=%u %s%s%s", dom, chan, mem ? "mem" : "reg",
           msg.n, words, known ? "" : " len=?", h ? "" : " unhandled=1");
    if (!h) {
        return false;
    }
    h->fn(h->opaque, dom, chan, &msg);
    return true;
}

void vivian_ipc_register_msgid(VivianIPC *ipc, uint32_t msg_id,
                               VivianIpcMsgFn fn, void *opaque)
{
    VivianIpcHandler *h = g_new0(VivianIpcHandler, 1);

    if (g_hash_table_contains(ipc->handlers, GUINT_TO_POINTER(msg_id))) {
        VLOG_X(ipc->s->log, VIVIAN_STREAM_MODEL, "ipc-msgid-dup",
               "id=0x%08x", msg_id);
    }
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

/* ------------------------------------------------------ ring helpers */

/* header check of ring k against the handshake geometry (spec 6.3) */
static void ring_check_hdr(VivianIPC *ipc, unsigned k, bool *checked)
{
    uint32_t n, esz;
    uint64_t ra = ring_addr(ipc, k);
    VivianStr st;

    if (*checked) {
        return;
    }
    *checked = true;
    if (!vivian_dma_ld32(ipc->s, ra + 0x04, &n, "ipcbuf") ||
        !vivian_dma_ld32(ipc->s, ra + 0x08, &esz, "ipcbuf")) {
        return;
    }
    if (n != ipc->ring_n || esz != ipc->ring_esz) {
        VLOG_X(ipc->s->log, (k & 1) ?
               vivian_log_stream_ipc(&st, VIVIAN_DOM_A55, (k - 1) / 2) :
               vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, (k - 2) / 2),
               "ipc-ring-hdr", "k=%u n=0x%x esz=0x%x want-n=0x%x "
               "want-esz=0x%x", k, n, esz, ipc->ring_n, ipc->ring_esz);
    }
}

static void ring_bad_idx(VivianIPC *ipc, unsigned k, const char *which,
                         uint32_t v)
{
    VivianStr st;

    VLOG_X(ipc->s->log, (k & 1) ?
           vivian_log_stream_ipc(&st, VIVIAN_DOM_A55, (k - 1) / 2) :
           vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, (k - 2) / 2),
           "ipc-ring-idx", "k=%u %s=0x%x n=0x%x", k, which, v, ipc->ring_n);
}

/* read the model indexes from the ring headers at H4 (spec 6.6 H4) */
static void rings_init(VivianIPC *ipc)
{
    unsigned c;

    for (c = 0; c < IPC_A55_CHANS; c++) {
        VivianIpcTxRing *t = &ipc->tx[c];
        VivianIpcRxRing *x = &ipc->rx[c];
        unsigned kt = VIVIAN_IPC_RING_TX(c), kr = VIVIAN_IPC_RING_RX(c);
        uint32_t v;

        t->r = 0;
        t->corrupt = false;
        t->hdr_checked = false;
        ring_check_hdr(ipc, kt, &t->hdr_checked);
        if (vivian_dma_ld32(ipc->s, ring_addr(ipc, kt) + 0x0c, &v,
                            "ipcbuf")) {
            if (v >= ipc->ring_n) {
                ring_bad_idx(ipc, kt, "r", v);
                t->corrupt = true;
            } else {
                t->r = v;
            }
        }
        x->w = 0;
        x->corrupt = false;
        x->hdr_checked = false;
        x->last_valid = false;
        ring_check_hdr(ipc, kr, &x->hdr_checked);
        if (vivian_dma_ld32(ipc->s, ring_addr(ipc, kr) + 0x10, &v,
                            "ipcbuf")) {
            if (v >= ipc->ring_n) {
                ring_bad_idx(ipc, kr, "w", v);
                x->corrupt = true;
            } else {
                x->w = v;
            }
        }
    }
}

/* -------------------------------------------------- AP -> V rings */

bool vivian_ipc_ring_known(VivianIPC *ipc)
{
    return ipc->ringbuf && (ipc->hs == VIVIAN_HS_RINGINFO ||
                            ipc->hs == VIVIAN_HS_RESPONSE ||
                            ipc->hs == VIVIAN_HS_MEM);
}

void vivian_ipc_ap_mem_doorbell(VivianIPC *ipc, unsigned a55_chan)
{
    VivianEPState *s = ipc->s;
    unsigned c = a55_chan, k, guard = 0;
    VivianIpcTxRing *t;
    uint64_t ra;
    uint32_t w;

    if (c >= IPC_A55_CHANS || !vivian_ipc_ring_known(ipc)) {
        return;
    }
    t = &ipc->tx[c];
    k = VIVIAN_IPC_RING_TX(c);
    ra = ring_addr(ipc, k);
    if (t->corrupt) {
        return;
    }
    ring_check_hdr(ipc, k, &t->hdr_checked);
    if (!vivian_dma_ld32(s, ra + 0x10, &w, "ipcbuf")) {
        return;
    }
    if (w >= ipc->ring_n) {
        ring_bad_idx(ipc, k, "w", w);
        t->corrupt = true;
        return;
    }
    while (t->r != w && guard++ < ipc->ring_n) {
        uint32_t el[VIVIAN_IPC_WORDS];
        VivianIpcMsg m = { .n = VIVIAN_IPC_WORDS };
        unsigned i;

        if (!vivian_dma_read(s, ra + VIVIAN_IPC_RING_HDR +
                             (uint64_t)ipc->ring_esz * t->r, el,
                             IPC_ELEM_BYTES, "ipcbuf")) {
            return;                     /* abort: r not written back */
        }
        for (i = 0; i < VIVIAN_IPC_WORDS; i++) {
            m.w[i] = le32_to_cpu(el[i]);
        }
        t->r = (t->r + 1) % ipc->ring_n;
        ipc_route(ipc, VIVIAN_DOM_A55, c, &m, true);
        if (!vivian_ipc_ring_known(ipc)) {
            return;                     /* the cycle ended meanwhile */
        }
    }
    vivian_dma_st32(s, ra + 0x0c, t->r, "ipcbuf");
}

/* -------------------------------------------------- V -> AP rings */

/* 0 written, -EAGAIN full, -EIO DMA failure or corrupt ring (logged) */
static int rx_ring_put(VivianIPC *ipc, unsigned c, const VivianIpcMsg *m)
{
    VivianEPState *s = ipc->s;
    VivianIpcRxRing *x = &ipc->rx[c];
    unsigned k = VIVIAN_IPC_RING_RX(c), i;
    uint64_t ra = ring_addr(ipc, k);
    uint32_t r, el[VIVIAN_IPC_WORDS];
    g_autofree char *words = NULL;
    VivianStr st;

    if (x->corrupt) {
        return -EIO;
    }
    if (!vivian_dma_ld32(s, ra + 0x0c, &r, "ipcbuf")) {
        return -EIO;
    }
    if (r >= ipc->ring_n) {
        ring_bad_idx(ipc, k, "r", r);
        x->corrupt = true;
        return -EIO;
    }
    if ((x->w + 1) % ipc->ring_n == r) {
        return -EAGAIN;
    }
    for (i = 0; i < VIVIAN_IPC_WORDS; i++) {
        el[i] = cpu_to_le32(i < m->n ? m->w[i] : 0);
    }
    if (!vivian_dma_write(s, ra + VIVIAN_IPC_RING_HDR +
                          (uint64_t)ipc->ring_esz * x->w, el, IPC_ELEM_BYTES,
                          "ipcbuf")) {
        return -EIO;
    }
    /* the index in a separate, later DMA call (spec 6.2) */
    if (!vivian_dma_st32(s, ra + 0x10, (x->w + 1) % ipc->ring_n, "ipcbuf")) {
        return -EIO;
    }
    x->w = (x->w + 1) % ipc->ring_n;
    words = vivian_log_fmt_words(m->w, m->n);
    VLOG_S(s->log, c ? vivian_log_stream_lipc(&st, m->w[0])
                     : vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, 0),
           "ipc-rx", "d=4 c=%u mode=mem %s", c, words);
    x->last_valid = true;
    x->last_word0 = m->w[0];
    x->last_ms = now_ms();
    vivian_msi(s, VIVIAN_MSI_RX_BASE + c);
    return 0;
}

static void rx_flush(VivianIPC *ipc, unsigned c)
{
    VivianIpcRxRing *x = &ipc->rx[c];

    while (x->qcount && !x->paused && ipc->mem_ready &&
           vivian_link_state(ipc->s) == VIVIAN_LINK_UP) {
        int r = rx_ring_put(ipc, c, &x->q[x->qhead]);
        if (r == -EAGAIN) {
            timer_mod(x->retry_timer, now_ms() + IPC_RING_RETRY_MS);
            return;
        }
        /* written, or dropped after a logged DMA failure */
        x->qhead = (x->qhead + 1) % IPC_TXQ_DEPTH;
        x->qcount--;
    }
}

static int rx_enqueue(VivianIPC *ipc, unsigned c, const VivianIpcMsg *m)
{
    VivianIpcRxRing *x = &ipc->rx[c];
    VivianStr st;

    if (x->qcount >= IPC_TXQ_DEPTH) {
        VLOG_X(ipc->s->log, vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, c),
               "ipc-txq-overflow", "d=4 c=%u id=0x%08x", c, m->w[0]);
        return -ENOSPC;
    }
    x->q[(x->qhead + x->qcount) % IPC_TXQ_DEPTH] = *m;
    x->qcount++;
    rx_flush(ipc, c);
    return 0;
}

static void rx_retry_cb(void *opaque)
{
    VivianIpcRxRing *x = opaque;

    rx_flush(x->ipc, x->c);
}

static void rx_pause_cb(void *opaque)
{
    VivianIpcRxRing *x = opaque;

    x->paused = false;
    rx_flush(x->ipc, x->c);
}

int vivian_ipc_send(VivianIPC *ipc, unsigned chan, const uint32_t *w,
                    unsigned n)
{
    VivianEPState *s = ipc->s;
    VivianIpcMsg m = { .n = n };
    VivianStr st;
    unsigned i;

    if (chan == 0 || chan >= VIVIAN_PCIE_CHANS || !w || n == 0 ||
        n > VIVIAN_IPC_WORDS) {
        VLOG_X(s->log, VIVIAN_STREAM_MODEL, "ipc-send-bad", "c=%u n=%u",
               chan, n);
        return -EINVAL;
    }
    if (VIVIAN_MSGID_RX_CHAN(w[0]) != chan) {
        VLOG_X(s->log, vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, chan),
               "ipc-msgid-chan", "c=%u id=0x%08x", chan, w[0]);
        return -EINVAL;
    }
    if (vivian_link_state(s) == VIVIAN_LINK_DOWN) {
        return -EAGAIN;
    }
    for (i = 0; i < n; i++) {
        m.w[i] = w[i];
    }
    if (chan >= IPC_A55_CHANS || ipc->hs == VIVIAN_HS_IDLE ||
        ipc->hs == VIVIAN_HS_REQUEST || ipc->hs == VIVIAN_HS_FAILED) {
        return vivian_mbox_post(s->mbox, chan, &m);
    }
    /* (4,1..2) from H2 on: queued until the H4 post-delay is over */
    return rx_enqueue(ipc, chan, &m);
}

int vivian_ipc_notify(VivianIPC *ipc, uint32_t word, bool coalesce)
{
    VivianEPState *s = ipc->s;
    VivianIpcRxRing *x = &ipc->rx[0];
    VivianIpcMsg m = { .w = { word }, .n = 1 };

    if (ipc->hs != VIVIAN_HS_MEM || !ipc->mem_ready ||
        vivian_link_state(s) == VIVIAN_LINK_DOWN) {
        return -EAGAIN;
    }
    if (coalesce && x->last_valid && x->last_word0 == word && !x->qcount &&
        !x->corrupt) {
        uint32_t r;
        if (!vivian_dma_ld32(s, ring_addr(ipc, VIVIAN_IPC_RING_RX(0)) + 0x0c,
                             &r, "ipcbuf")) {
            return -EIO;
        }
        if (r != x->w) {
            /* the same word is still unconsumed: at most re-send the MSI */
            if (now_ms() - x->last_ms >= IPC_COALESCE_MSI_MS) {
                x->last_ms = now_ms();
                vivian_msi(s, VIVIAN_MSI_RX_BASE);
            }
            return 0;
        }
    }
    return rx_enqueue(ipc, 0, &m);
}

bool vivian_ipc_consumed(VivianIPC *ipc, unsigned chan)
{
    uint32_t r;

    if (chan >= IPC_A55_CHANS || ipc->hs != VIVIAN_HS_MEM) {
        return false;
    }
    if (!vivian_dma_ld32(ipc->s,
                         ring_addr(ipc, VIVIAN_IPC_RING_RX(chan)) + 0x0c, &r,
                         "ipcbuf")) {
        return false;
    }
    return r == ipc->rx[chan].w;
}

void vivian_ipc_msi_resend(VivianIPC *ipc, unsigned chan)
{
    if (chan < VIVIAN_PCIE_CHANS) {
        vivian_msi(ipc->s, VIVIAN_MSI_RX_BASE + chan);
    }
}

/* ---------------------------------------------------------- handshake */

static void hs_set(VivianIPC *ipc, VivianHsState st)
{
    ipc->hs = st;
}

static bool hs_trigger_ok(VivianIPC *ipc)
{
    VivianEPState *s = ipc->s;

    return vivian_link_is_up(s) && vivian_dw_iatu_ready(s->dw) &&
           !vivian_msi_is_masked(s, VIVIAN_MSI_HS) &&
           vivian_boot_hs_allowed(s->boot);
}

static void hs_check_trigger(VivianIPC *ipc)
{
    if (ipc->hs != VIVIAN_HS_IDLE || ipc->trigger_armed ||
        !hs_trigger_ok(ipc)) {
        return;
    }
    ipc->trigger_armed = true;
    timer_mod(ipc->hs_timer, now_ms() + ipc->s->cfg.hs_delay_ms);
}

static void hs_post(VivianIPC *ipc, uint32_t w1)
{
    VivianIpcMsg m = { .w = { VIVIAN_MSGID_HANDSHAKE, w1 },
                       .n = VIVIAN_IPC_WORDS };

    vivian_mbox_post(ipc->s->mbox, VIVIAN_MSGID_RX_CHAN(m.w[0]), &m);
}

static void hs_fail(VivianIPC *ipc, const char *why)
{
    timer_del(ipc->hs_timer);
    hs_set(ipc, VIVIAN_HS_FAILED);
    VLOG_S(ipc->s->log, VIVIAN_STREAM_HS, "hs", "state=failed why=%s", why);
    VLOG_X(ipc->s->log, VIVIAN_STREAM_HS, "hs-failed", "why=%s", why);
}

static void hs_send_request(VivianIPC *ipc)
{
    VivianEPState *s = ipc->s;
    unsigned busy = vivian_mbox_pending(s->mbox, 2);

    if (ipc->retry == 0) {
        timer_mod(ipc->hint_timer, now_ms() + IPC_HS_HINT_MS);
    }
    if (busy) {
        /* the previous message on (4,2) was not taken yet: do not pile up */
        VLOG_X(s->log, VIVIAN_STREAM_HS, "hs-req-skipped",
               "retry=%u pending=%u", ipc->retry, busy);
    } else if (ipc->hs_burst > 1) {
        /* x-ipc-hs-burst: n copies back-to-back in the (4,2) FIFO */
        unsigned i, n = ipc->hs_burst;

        ipc->hs_burst = 0;
        VLOG_S(s->log, VIVIAN_STREAM_HS, "hs", "state=req retry=%u burst=%u",
               ipc->retry, n);
        for (i = 0; i < n; i++) {
            hs_post(ipc, 0);
        }
    } else {
        ipc->hs_burst = 0;
        VLOG_S(s->log, VIVIAN_STREAM_HS, "hs", "state=req retry=%u",
               ipc->retry);
        hs_post(ipc, 0);
    }
    timer_mod(ipc->hs_timer, now_ms() + s->cfg.hs_retry_ms);
}

static void hs_enter_mem(VivianIPC *ipc, const char *why, bool early)
{
    VivianEPState *s = ipc->s;
    VivianStr b;

    timer_del(ipc->hs_timer);
    hs_set(ipc, VIVIAN_HS_MEM);
    VLOG_S(s->log, VIVIAN_STREAM_HS, "hs", "state=done why=%s%s base=%s",
           why, early ? " early=1" : "",
           vivian_log_ap_addr(s->log, ipc->ringbuf, &b));
    rings_init(ipc);
    timer_mod(ipc->post_timer, now_ms() + s->cfg.hs_post_delay_ms);
}

static void hs_mem_ready(VivianIPC *ipc)
{
    unsigned c;

    if (ipc->mem_ready) {
        return;
    }
    ipc->mem_ready = true;
    VLOG_S(ipc->s->log, VIVIAN_STREAM_HS, "hs", "state=ready");
    for (c = 0; c < IPC_A55_CHANS; c++) {
        rx_flush(ipc, c);
    }
    notifier_list_notify(&ipc->ready_notifiers, NULL);
}

static void hs_post_cb(void *opaque)
{
    VivianIPC *ipc = opaque;

    if (ipc->hs == VIVIAN_HS_MEM) {
        hs_mem_ready(ipc);
    }
}

static void hs_hint_cb(void *opaque)
{
    VivianIPC *ipc = opaque;

    if (!ipc->ringinfo_seen) {
        VLOG_X(ipc->s->log, VIVIAN_STREAM_HS, "hs-no-ringinfo",
               "hint=ap-replay? retry=%u", ipc->retry);
    }
}

static void hs_timer_cb(void *opaque)
{
    VivianIPC *ipc = opaque;
    VivianEPState *s = ipc->s;

    switch (ipc->hs) {
    case VIVIAN_HS_IDLE:
        if (!ipc->trigger_armed) {
            return;
        }
        ipc->trigger_armed = false;
        if (!vivian_link_is_up(s)) {
            return;
        }
        hs_set(ipc, VIVIAN_HS_REQUEST);
        ipc->retry = 0;
        hs_send_request(ipc);
        break;
    case VIVIAN_HS_REQUEST:
        if (ipc->retry >= s->cfg.hs_retry_max) {
            VLOG_X(s->log, VIVIAN_STREAM_HS, "hs-no-ringinfo", "retry=%u",
                   ipc->retry);
            hs_fail(ipc, "no-ringinfo");
            return;
        }
        ipc->retry++;
        hs_send_request(ipc);
        break;
    case VIVIAN_HS_RINGINFO:
        if (ipc->hs_reject_armed) {
            /* x-ipc-hs-reject: response {id, 1} = rejection (spec 6.6 H2/H5) */
            ipc->hs_reject_armed = false;
            VLOG_S(s->log, VIVIAN_STREAM_HS, "hs", "state=resp reject=1");
            hs_post(ipc, 1);
            hs_fail(ipc, "reject-hook");
            break;
        }
        /* response {id, 0, ...} (spec 6.6 H3) */
        hs_set(ipc, VIVIAN_HS_RESPONSE);
        VLOG_S(s->log, VIVIAN_STREAM_HS, "hs", "state=resp");
        hs_post(ipc, 0);
        timer_mod(ipc->hs_timer, now_ms() + s->cfg.hs_resp_timeout_ms);
        break;
    case VIVIAN_HS_RESPONSE:
        hs_enter_mem(ipc, "timeout", false);
        break;
    default:
        break;
    }
}

/* msg_id 0x2223130a from the AP (spec 6.6 H1 -> H2) */
static void hs_msg(void *opaque, int dom, int chan, const VivianIpcMsg *m)
{
    VivianIPC *ipc = opaque;
    VivianEPState *s = ipc->s;
    uint64_t addr;
    uint32_t size, n, esz;
    VivianStr b;

    if (ipc->hs != VIVIAN_HS_REQUEST) {
        VLOG_X(s->log, VIVIAN_STREAM_HS, "hs-unexpected",
               "state=%s d=%d c=%d n=%u", hs_name(ipc->hs), dom, chan, m->n);
        return;
    }
    size = m->w[1];
    addr = ((uint64_t)m->w[3] << 32) | m->w[2];
    n = m->w[4];
    esz = m->w[5];
    if (m->n < 6 || size != VIVIAN_IPC_RINGBUF_SIZE || n < 2 || esz < 28 ||
        (esz & 3) || (uint64_t)n * esz + VIVIAN_IPC_RING_HDR >
        VIVIAN_IPC_RING_SIZE || !addr) {
        VLOG_X(s->log, VIVIAN_STREAM_HS, "hs-bad-ringinfo",
               "n-words=%u size=0x%x n=0x%x esz=0x%x addr=%s", m->n, size, n,
               esz, vivian_log_ap_addr(s->log, addr, &b));
        hs_post(ipc, 1);                /* reject */
        hs_fail(ipc, "bad-ringinfo");
        return;
    }
    timer_del(ipc->hs_timer);
    timer_del(ipc->hint_timer);
    ipc->ringinfo_seen = true;
    ipc->ringbuf = addr;
    ipc->ring_n = n;
    ipc->ring_esz = esz;
    hs_set(ipc, VIVIAN_HS_RINGINFO);
    VLOG_S(s->log, VIVIAN_STREAM_HS, "hs",
           "state=ringinfo base=%s size=0x%x n=0x%x esz=0x%x retry=%u",
           vivian_log_ap_addr(s->log, addr, &b), size, n, esz, ipc->retry);
    timer_mod(ipc->hs_timer, now_ms() + s->cfg.hs_resp_delay_ms);
}

/* 0x2213130d power-off notice, 0x2223130c log buffer: log + ack only */
static void noop_msg(void *opaque, int dom, int chan, const VivianIpcMsg *m)
{
}

/* -------------------------------------------- called by vivian-mbox */

void vivian_ipc_ap_message(VivianIPC *ipc, int dom, int chan,
                           const VivianIpcMsg *m)
{
    ipc_route(ipc, dom, chan, m, false);
}

void vivian_ipc_ap_send0(VivianIPC *ipc, int dom, unsigned chan)
{
    if (dom != VIVIAN_DOM_A55 || chan >= IPC_A55_CHANS) {
        return;
    }
    if (ipc->hs == VIVIAN_HS_RINGINFO || ipc->hs == VIVIAN_HS_RESPONSE) {
        /* the AP already switched (spec 5.3, 6.6 race 2) */
        hs_enter_mem(ipc, "send0", true);
    }
}

void vivian_ipc_ap_ack(VivianIPC *ipc, unsigned chan, bool spurious)
{
    VivianEPState *s = ipc->s;

    vivian_boot_ap_ack(s->boot, chan);
    if (ipc->hs == VIVIAN_HS_RESPONSE && chan == 2 && !spurious &&
        vivian_mbox_pending(s->mbox, 2) == 0) {
        hs_enter_mem(ipc, "ack", false);
        return;
    }
    if (ipc->hs == VIVIAN_HS_MEM && chan < IPC_A55_CHANS && spurious) {
        /* spec 6.6 race 3: the AP still reads (4,c) in register mode */
        VivianIpcRxRing *x = &ipc->rx[chan];
        VLOG_X(s->log, VIVIAN_STREAM_HS, "hs-ap-still-reg", "c=%u", chan);
        x->paused = true;
        timer_del(x->retry_timer);
        timer_mod(x->pause_timer, now_ms() + s->cfg.hs_post_delay_ms);
    }
}

/* ------------------------------------------------------------ state */

VivianHsState vivian_ipc_hs_state(VivianIPC *ipc)
{
    return ipc->hs;
}

void vivian_ipc_hs_kick(VivianIPC *ipc)
{
    hs_check_trigger(ipc);
}

bool vivian_ipc_mem_ready(VivianIPC *ipc)
{
    return ipc->hs == VIVIAN_HS_MEM && ipc->mem_ready;
}

void vivian_ipc_ready_notifier_add(VivianIPC *ipc, Notifier *n)
{
    notifier_list_add(&ipc->ready_notifiers, n);
}

uint64_t vivian_ipc_ringbuf(VivianIPC *ipc)
{
    return vivian_ipc_ring_known(ipc) ? ipc->ringbuf : 0;
}

/* drop all per-cycle protocol state (link down, reset) */
static void ipc_cycle_reset(VivianIPC *ipc)
{
    unsigned c;

    if (ipc->hs_timer) {
        timer_del(ipc->hs_timer);
        timer_del(ipc->post_timer);
        timer_del(ipc->hint_timer);
    }
    ipc->trigger_armed = false;
    ipc->retry = 0;
    ipc->ringinfo_seen = false;
    ipc->ringbuf = 0;
    ipc->ring_n = 0;
    ipc->ring_esz = 0;
    ipc->mem_ready = false;
    for (c = 0; c < IPC_A55_CHANS; c++) {
        VivianIpcRxRing *x = &ipc->rx[c];
        memset(&ipc->tx[c], 0, sizeof(ipc->tx[c]));
        if (x->retry_timer) {
            timer_del(x->retry_timer);
            timer_del(x->pause_timer);
        }
        x->w = 0;
        x->corrupt = false;
        x->hdr_checked = false;
        x->paused = false;
        x->qhead = 0;
        x->qcount = 0;
        x->last_valid = false;
    }
    hs_set(ipc, VIVIAN_HS_IDLE);
}

static void ipc_link_event(Notifier *n, void *data)
{
    VivianIPC *ipc = container_of(n, VivianIPC, link_notifier);
    const VivianLinkEvent *ev = data;
    unsigned c;

    if (ev->new_state == VIVIAN_LINK_DOWN) {
        if (ipc->hs != VIVIAN_HS_IDLE) {
            VLOG_S(ipc->s->log, VIVIAN_STREAM_HS, "hs", "state=idle why=link");
        }
        ipc_cycle_reset(ipc);
        return;
    }
    if (ev->new_state == VIVIAN_LINK_UP) {
        for (c = 0; c < IPC_A55_CHANS; c++) {
            rx_flush(ipc, c);           /* back from D3hot */
        }
        hs_check_trigger(ipc);
    }
}

static void ipc_mask_event(Notifier *n, void *data)
{
    VivianIPC *ipc = container_of(n, VivianIPC, mask_notifier);
    const VivianMsiMaskEvent *ev = data;

    if (ev->vector == VIVIAN_MSI_HS && !ev->masked) {
        hs_check_trigger(ipc);
    }
}

static void ipc_iatu_ready(Notifier *n, void *data)
{
    hs_check_trigger(container_of(n, VivianIPC, iatu_notifier));
}

/* ------------------------------------------------------------ heartbeat */

static void hb_cb(void *opaque)
{
    VivianIPC *ipc = opaque;
    static const uint32_t w[VIVIAN_IPC_WORDS] = { VIVIAN_MSGID_HEARTBEAT, 2 };

    if (!ipc->heartbeat) {
        return;
    }
    if (vivian_link_is_up(ipc->s)) {
        vivian_ipc_send(ipc, VIVIAN_MSGID_RX_CHAN(w[0]), w, VIVIAN_IPC_WORDS);
    }
    timer_mod(ipc->hb_timer, now_ms() + IPC_HEARTBEAT_MS);
}

static void ipc_set_heartbeat(VivianIPC *ipc, bool on)
{
    ipc->heartbeat = on;
    if (on) {
        timer_mod(ipc->hb_timer, now_ms() + IPC_HEARTBEAT_MS);
    } else {
        timer_del(ipc->hb_timer);
    }
}

/* ---------------------------------------------------------------- hooks */

static void hook_heartbeat(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;

    if (!strcmp(args, "on") || !strcmp(args, "off")) {
        ipc_set_heartbeat(ipc, !strcmp(args, "on"));
        vivian_hook_reply(ctx, "ok");
        return;
    }
    vivian_hook_reply(ctx, "usage: heartbeat on|off");
}

/* parse up to max unsigned numbers (base 0); returns the count or -1 */
static int parse_u64s(const char *args, uint64_t *out, int max)
{
    const char *p = args;
    int n = 0;

    while (*p) {
        char *end;
        unsigned long long v;

        while (*p == ' ') {
            p++;
        }
        if (!*p) {
            break;
        }
        if (n >= max) {
            return -1;
        }
        errno = 0;
        v = strtoull(p, &end, 0);
        if (end == p || errno || (*end && *end != ' ')) {
            return -1;
        }
        out[n++] = v;
        p = end;
    }
    return n;
}

static void hook_force_mem(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    VivianEPState *s = ipc->s;
    uint64_t addr;
    VivianStr b;

    if (parse_u64s(args, &addr, 1) != 1 || !addr) {
        vivian_hook_reply(ctx, "usage: x-ipc-force-mem <ap-ringbuf-addr>");
        return;
    }
    if (!vivian_link_is_up(s)) {
        vivian_hook_reply(ctx, "no-link");
        return;
    }
    timer_del(ipc->hs_timer);
    timer_del(ipc->hint_timer);
    timer_del(ipc->post_timer);
    ipc->trigger_armed = false;
    vivian_dma_register(s, "ap:ipcbuf", addr, VIVIAN_IPC_RINGBUF_SIZE, 0,
                        "ipcbuf");
    ipc->ringinfo_seen = true;
    ipc->ringbuf = addr;
    ipc->ring_n = VIVIAN_IPC_RING_N;
    ipc->ring_esz = VIVIAN_IPC_RING_ESZ;
    hs_set(ipc, VIVIAN_HS_MEM);
    VLOG_S(s->log, VIVIAN_STREAM_HS, "hs", "state=done forced=1 base=%s",
           vivian_log_ap_addr(s->log, addr, &b));
    rings_init(ipc);
    ipc->mem_ready = false;
    hs_mem_ready(ipc);
    vivian_hook_reply(ctx, "ok");
}

static void hook_a2v(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    uint64_t v[2 + VIVIAN_IPC_WORDS];
    VivianIpcMsg m = { .n = 0 };
    int n = parse_u64s(args, v, ARRAY_SIZE(v)), i;

    if (n < 3 || v[0] < 1 || v[0] >= VIVIAN_NUM_DOMS ||
        v[0] == VIVIAN_DOM_PCIE || v[1] >= VIVIAN_PLC_CHANS) {
        vivian_hook_reply(ctx, "usage: x-ipc-a2v <dom> <chan> <w0> [..w6]");
        return;
    }
    for (i = 2; i < n; i++) {
        m.w[m.n++] = v[i];
    }
    vivian_hook_reply(ctx, ipc_route(ipc, v[0], v[1], &m, false)
                           ? "ok" : "unhandled");
}

static void hook_v2a(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    uint64_t v[1 + VIVIAN_IPC_WORDS];
    uint32_t w[VIVIAN_IPC_WORDS] = { 0 };
    int n = parse_u64s(args, v, ARRAY_SIZE(v)), i, r;

    if (n < 2 || v[0] >= VIVIAN_PCIE_CHANS) {
        vivian_hook_reply(ctx, "usage: x-ipc-v2a <chan> <w0> [..w6]");
        return;
    }
    for (i = 1; i < n; i++) {
        w[i - 1] = v[i];
    }
    r = v[0] ? vivian_ipc_send(ipc, v[0], w, n - 1)
             : vivian_ipc_notify(ipc, w[0], false);
    if (r < 0) {
        vivian_hook_reply(ctx, "err %d", r);
    } else {
        vivian_hook_reply(ctx, "ok");
    }
}

static void hook_notify(void *opaque, VivianHookCtx *ctx, const char *args)
{
    uint64_t v[2];
    int n = parse_u64s(args, v, ARRAY_SIZE(v)), r;

    if (n < 1 || v[0] > UINT32_MAX) {
        vivian_hook_reply(ctx, "usage: x-ipc-notify <word> [coalesce 0|1]");
        return;
    }
    r = vivian_ipc_notify(opaque, v[0], n > 1 && v[1]);
    if (r < 0) {
        vivian_hook_reply(ctx, "err %d", r);
    } else {
        vivian_hook_reply(ctx, "ok");
    }
}

static void hook_state(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;

    vivian_hook_reply(ctx, "hs=%s mem=%d ring=%d", hs_name(ipc->hs),
                      vivian_ipc_mem_ready(ipc), vivian_ipc_ring_known(ipc));
}

/*
 * B2a test hooks (P3, requested by drv-ipc; docs/p3-reference.md 2):
 *   x-ipc-hs-reject [on|off]   the next valid ring info is answered (after
 *                              hs-resp-delay) with {0x2223130a, 1} = reject,
 *                              then H5 ("S hs hs state=resp reject=1",
 *                              "state=failed why=reject-hook")
 *   x-ipc-ring-w <c> <w>       DMA-write w into the write index of the V->AP
 *                              ring of (4,c), c = 0..2 (ring 2c+2, +0x10),
 *                              then MSI 11+c; the model's own index is kept
 *                              (reply "ok model-w=0x..", or "no-ring")
 *   x-ipc-hs-burst <n> [now]   n (2..16) handshake requests back-to-back in
 *                              the (4,2) FIFO (each one delivered right after
 *                              the AP's SEND=2): armed for the next request
 *                              the state machine sends (first or resend), or
 *                              with "now" immediately in any state, outside
 *                              the state machine ("S hs hs-inject n= state=";
 *                              deliberately breaks spec 6.6 rule 4)
 */
static void hook_hs_reject(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;

    if (!*args || !strcmp(args, "on")) {
        ipc->hs_reject_armed = true;
    } else if (!strcmp(args, "off")) {
        ipc->hs_reject_armed = false;
    } else {
        vivian_hook_reply(ctx, "usage: x-ipc-hs-reject [on|off]");
        return;
    }
    vivian_hook_reply(ctx, "ok");
}

static void hook_ring_w(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    VivianEPState *s = ipc->s;
    uint64_t v[2];

    if (parse_u64s(args, v, 2) != 2 || v[0] >= IPC_A55_CHANS ||
        v[1] > UINT32_MAX) {
        vivian_hook_reply(ctx, "usage: x-ipc-ring-w <chan 0..2> <w>");
        return;
    }
    if (!vivian_ipc_ring_known(ipc) || !vivian_link_is_up(s)) {
        vivian_hook_reply(ctx, "no-ring");
        return;
    }
    if (!vivian_dma_st32(s, ring_addr(ipc, VIVIAN_IPC_RING_RX(v[0])) + 0x10,
                         v[1], "ipcbuf")) {
        vivian_hook_reply(ctx, "dma");
        return;
    }
    vivian_msi(s, VIVIAN_MSI_RX_BASE + v[0]);
    vivian_hook_reply(ctx, "ok model-w=0x%x", ipc->rx[v[0]].w);
}

static void hook_hs_burst(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianIPC *ipc = opaque;
    VivianEPState *s = ipc->s;
    unsigned long n;
    char *end;
    unsigned i;

    errno = 0;
    n = strtoul(args, &end, 0);
    if (end == args || errno || n < 2 || n > IPC_HS_BURST_MAX ||
        (*end && strcmp(end, " now"))) {
        vivian_hook_reply(ctx, "usage: x-ipc-hs-burst <2..%u> [now]",
                          IPC_HS_BURST_MAX);
        return;
    }
    if (!*end) {
        ipc->hs_burst = n;
        vivian_hook_reply(ctx, "ok");
        return;
    }
    if (!vivian_link_is_up(s)) {
        vivian_hook_reply(ctx, "no-link");
        return;
    }
    VLOG_S(s->log, VIVIAN_STREAM_HS, "hs-inject", "n=%lu state=%s", n,
           hs_name(ipc->hs));
    for (i = 0; i < n; i++) {
        hs_post(ipc, 0);
    }
    vivian_hook_reply(ctx, "ok");
}

/* ------------------------------------------------------------ lifecycle */

VivianIPC *vivian_ipc_new(VivianEPState *s)
{
    VivianIPC *ipc = g_new0(VivianIPC, 1);
    unsigned c;

    ipc->s = s;
    ipc->handlers = g_hash_table_new_full(g_direct_hash, g_direct_equal,
                                          NULL, g_free);
    notifier_list_init(&ipc->ready_notifiers);
    for (c = 0; c < IPC_A55_CHANS; c++) {
        ipc->rx[c].ipc = ipc;
        ipc->rx[c].c = c;
    }
    return ipc;
}

bool vivian_ipc_realize(VivianIPC *ipc, Error **errp)
{
    VivianEPState *s = ipc->s;
    VivianHooks *h = s->hooks;
    unsigned c;

    ipc->hs_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, hs_timer_cb, ipc);
    ipc->post_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, hs_post_cb, ipc);
    ipc->hint_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, hs_hint_cb, ipc);
    ipc->hb_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, hb_cb, ipc);
    for (c = 0; c < IPC_A55_CHANS; c++) {
        ipc->rx[c].retry_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, rx_retry_cb,
                                              &ipc->rx[c]);
        ipc->rx[c].pause_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, rx_pause_cb,
                                              &ipc->rx[c]);
    }
    vivian_ipc_register_msgid(ipc, VIVIAN_MSGID_HANDSHAKE, hs_msg, ipc);
    vivian_ipc_register_msgid(ipc, VIVIAN_MSGID_POWEROFF, noop_msg, ipc);
    vivian_ipc_register_msgid(ipc, VIVIAN_MSGID_GETLOG, noop_msg, ipc);

    ipc->link_notifier.notify = ipc_link_event;
    vivian_link_notifier_add(s, &ipc->link_notifier);
    ipc->mask_notifier.notify = ipc_mask_event;
    vivian_msi_mask_notifier_add(s, &ipc->mask_notifier);
    ipc->iatu_notifier.notify = ipc_iatu_ready;
    vivian_dw_ready_notifier_add(s->dw, &ipc->iatu_notifier);

    vivian_hooks_register(h, "heartbeat", hook_heartbeat, ipc,
                          "heartbeat on|off: 0x22231003 every 10 s on (4,2)");
    vivian_hooks_register(h, "x-ipc-force-mem", hook_force_mem, ipc,
                          "x-ipc-force-mem <ringbuf>: test: jump to H4");
    vivian_hooks_register(h, "x-ipc-a2v", hook_a2v, ipc,
                          "x-ipc-a2v <dom> <chan> <w0> [..w6]: test: route "
                          "an AP->V message");
    vivian_hooks_register(h, "x-ipc-v2a", hook_v2a, ipc,
                          "x-ipc-v2a <chan> <w0> [..w6]: test: V->AP send");
    vivian_hooks_register(h, "x-ipc-notify", hook_notify, ipc,
                          "x-ipc-notify <word> [coalesce]: test: (4,0) notify");
    vivian_hooks_register(h, "x-ipc-state", hook_state, ipc,
                          "x-ipc-state: test: handshake state");
    vivian_hooks_register(h, "x-ipc-hs-reject", hook_hs_reject, ipc,
                          "x-ipc-hs-reject [on|off]: test: reject the next "
                          "ring info");
    vivian_hooks_register(h, "x-ipc-ring-w", hook_ring_w, ipc,
                          "x-ipc-ring-w <c> <w>: test: write the (4,c) ring "
                          "w index + MSI");
    vivian_hooks_register(h, "x-ipc-hs-burst", hook_hs_burst, ipc,
                          "x-ipc-hs-burst <n> [now]: test: n handshake "
                          "requests back-to-back");
    ipc->realized = true;
    ipc_set_heartbeat(ipc, s->cfg.heartbeat);
    return true;
}

void vivian_ipc_reset(VivianIPC *ipc)
{
    ipc_cycle_reset(ipc);
    ipc->hs_reject_armed = false;
    ipc->hs_burst = 0;
    if (ipc->realized) {
        ipc_set_heartbeat(ipc, ipc->s->cfg.heartbeat);
    }
}

void vivian_ipc_free(VivianIPC *ipc)
{
    unsigned c;

    if (!ipc) {
        return;
    }
    if (ipc->hs_timer) {
        timer_free(ipc->hs_timer);
        timer_free(ipc->post_timer);
        timer_free(ipc->hint_timer);
        timer_free(ipc->hb_timer);
        for (c = 0; c < IPC_A55_CHANS; c++) {
            timer_free(ipc->rx[c].retry_timer);
            timer_free(ipc->rx[c].pause_timer);
        }
    }
    g_hash_table_destroy(ipc->handlers);
    g_free(ipc);
}
