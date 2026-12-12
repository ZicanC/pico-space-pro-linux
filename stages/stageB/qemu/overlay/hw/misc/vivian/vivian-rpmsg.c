/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: V-side rpmsg endpoint table, routing, pending
 * queue. Specification: docs/device-spec.md sections 9.4, 9.6, 10.
 * Interface: vivian-rpmsg.h.
 *
 * The 16-byte rpmsg header is built and parsed by vivian-vq (it is part of
 * the vring buffer); this layer only sees (src, dst, payload).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/cutils.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-rpmsg.h"
#include "vivian-vq.h"

#define MOD "vivian-rpmsg"

typedef struct VivianRpmsgEpt {
    char *name;
    VivianRpmsgRxFn fn;
    void *opaque;
    bool echo;                  /* created by the x-rpmsg-echo test hook */
} VivianRpmsgEpt;

/* One queued V->AP message. */
typedef struct VivianRpmsgMsg {
    uint32_t src;
    uint32_t dst;
    size_t len;
    uint8_t data[];
} VivianRpmsgMsg;

struct VivianRpmsg {
    VivianEPState *s;
    GHashTable *epts;           /* vaddr -> VivianRpmsgEpt */
    GQueue fifo;                /* VivianRpmsgMsg *, oldest first */
    bool flushing;              /* inside vivian_rpmsg_tx_ready */
    char *last_v2a;             /* "<src> <dst> <hex>" (x-rpmsg-v2a-last) */
    Notifier link_notifier;
};

static void ept_free(gpointer p)
{
    VivianRpmsgEpt *e = p;

    g_free(e->name);
    g_free(e);
}

/* ------------------------------------------------------------ logging */

/* Canonical message line (vivian-rpmsg.h, docs/p1-interfaces.md 2.6). */
static void log_msg(VivianRpmsg *rp, bool a2v, uint32_t src, uint32_t dst,
                    const uint8_t *data, size_t len, bool drop)
{
    uint32_t vaddr = a2v ? dst : src, apaddr = a2v ? src : dst;
    unsigned k = vivian_log_ape(rp->s->log, apaddr);
    g_autofree char *d = vivian_log_fmt_data(data, len);
    g_autofree char *ls = vivian_log_fmt_lsha(data, len);
    VivianStr st;

    if (a2v) {
        VLOG_S(rp->s->log, vivian_log_stream_rpmsg(&st, vaddr), "rpmsg",
               "dir=a2v src=ape#%u dst=0x%x len=%zu %s%s raw=0x%x%s", k, vaddr,
               len, d, ls, apaddr, drop ? " drop=1" : "");
    } else {
        VLOG_S(rp->s->log, vivian_log_stream_rpmsg(&st, vaddr), "rpmsg",
               "dir=v2a src=0x%x dst=ape#%u len=%zu %s%s raw=0x%x", vaddr, k,
               len, d, ls, apaddr);
    }
}

static void log_drop(VivianRpmsg *rp, const VivianRpmsgMsg *m,
                     const char *why)
{
    VivianStr st;

    VLOG_X(rp->s->log, vivian_log_stream_rpmsg(&st, m->src),
           "rpmsg-v2a-drop", "why=%s src=0x%x dst=ape#%u len=%zu", why,
           m->src, vivian_log_ape(rp->s->log, m->dst), m->len);
}

static void remember_v2a(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                         const uint8_t *data, size_t len)
{
    GString *g = g_string_new(NULL);
    size_t i;

    g_string_printf(g, "0x%x 0x%x ", src, dst);
    for (i = 0; i < len; i++) {
        g_string_append_printf(g, "%02x", data[i]);
    }
    g_free(rp->last_v2a);
    rp->last_v2a = g_string_free(g, false);
}

/* ------------------------------------------------------------- FIFO */

static unsigned fifo_drop_all(VivianRpmsg *rp)
{
    unsigned n = 0;
    VivianRpmsgMsg *m;

    while ((m = g_queue_pop_head(&rp->fifo))) {
        g_free(m);
        n++;
    }
    return n;
}

void vivian_rpmsg_flush(VivianRpmsg *rp, const char *why)
{
    unsigned n = fifo_drop_all(rp);

    if (n) {
        VLOG_X(rp->s->log, "rpmsg", "rpmsg-v2a-flush", "n=%u why=%s", n, why);
    }
}

unsigned vivian_rpmsg_pending(VivianRpmsg *rp)
{
    return g_queue_get_length(&rp->fifo);
}

/*
 * Delivers m through vq0. Returns 0 (delivered), -VIV_EAGAIN (keep it queued),
 * or another negative errno (m must be dropped; the reason is logged).
 */
static int try_deliver(VivianRpmsg *rp, const VivianRpmsgMsg *m)
{
    int r;

    if (vivian_link_state(rp->s) != VIVIAN_LINK_UP) {
        return -VIV_EAGAIN;         /* D3hot: deferred to D0 (spec 15.2) */
    }
    r = vivian_vq_deliver(rp->s->vq, m->src, m->dst, m->data, m->len);
    if (r == 0 || r == -VIV_EAGAIN) {
        return r;
    }
    log_drop(rp, m, r == -EIO ? "dma" : "desc");
    return r;
}

void vivian_rpmsg_tx_ready(VivianRpmsg *rp)
{
    VivianRpmsgMsg *m;

    if (rp->flushing) {
        return;
    }
    rp->flushing = true;
    while ((m = g_queue_peek_head(&rp->fifo))) {
        int r = try_deliver(rp, m);

        if (r == -VIV_EAGAIN) {
            break;
        }
        g_queue_pop_head(&rp->fifo);
        g_free(m);
        if (r == -EIO) {
            break;              /* DMA trouble: the rest waits for a new kick */
        }
    }
    rp->flushing = false;
}

int vivian_rpmsg_send(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                      const void *data, size_t len)
{
    VivianLinkState link = vivian_link_state(rp->s);
    VivianRpmsgMsg *m;
    VivianStr st;
    int r;

    if (len > VIVIAN_RPMSG_MTU) {
        VLOG_X(rp->s->log, VIVIAN_STREAM_MODEL, "rpmsg-too-long",
               "src=0x%x len=%zu", src, len);
        return -EINVAL;
    }
    m = g_malloc(sizeof(*m) + len);
    m->src = src;
    m->dst = dst;
    m->len = len;
    if (len) {
        memcpy(m->data, data, len);
    }
    if (link == VIVIAN_LINK_DOWN) {
        log_drop(rp, m, "link");
        g_free(m);
        return -VIV_EAGAIN;
    }
    if (g_queue_get_length(&rp->fifo) >= VIVIAN_RPMSG_PENDING_MAX) {
        VLOG_X(rp->s->log, vivian_log_stream_rpmsg(&st, src),
               "rpmsg-v2a-overflow", "src=0x%x dst=ape#%u len=%zu", src,
               vivian_log_ape(rp->s->log, dst), len);
        g_free(m);
        return -ENOSPC;
    }
    log_msg(rp, false, src, dst, m->data, len, false);
    remember_v2a(rp, src, dst, m->data, len);
    if (!g_queue_is_empty(&rp->fifo) || rp->flushing) {
        g_queue_push_tail(&rp->fifo, m);
        return 0;
    }
    r = try_deliver(rp, m);
    if (r == -VIV_EAGAIN) {
        g_queue_push_tail(&rp->fifo, m);
        return 0;
    }
    g_free(m);
    return r == 0 ? 0 : -EIO;
}

/* ----------------------------------------------------------- receive */

void vivian_rpmsg_rx(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                     const uint8_t *data, size_t len)
{
    VivianRpmsgEpt *e = g_hash_table_lookup(rp->epts, GUINT_TO_POINTER(dst));

    log_msg(rp, true, src, dst, data, len, !e);
    if (e && e->fn) {
        e->fn(e->opaque, src, dst, data, len);
    }
}

int vivian_rpmsg_ept_add(VivianRpmsg *rp, uint32_t vaddr, const char *name,
                         VivianRpmsgRxFn fn, void *opaque)
{
    VivianRpmsgEpt *e;

    if (g_hash_table_contains(rp->epts, GUINT_TO_POINTER(vaddr))) {
        return -EEXIST;
    }
    e = g_new0(VivianRpmsgEpt, 1);
    e->name = g_strdup(name);
    e->fn = fn;
    e->opaque = opaque;
    g_hash_table_insert(rp->epts, GUINT_TO_POINTER(vaddr), e);
    return 0;
}

void vivian_rpmsg_ept_del(VivianRpmsg *rp, uint32_t vaddr)
{
    g_hash_table_remove(rp->epts, GUINT_TO_POINTER(vaddr));
}

/* ------------------------------------------------------------- hooks */

/* "<src> <dst> <hex>" -> values + malloc'ed payload; NULL reply on success. */
static const char *parse_frame(const char *args, uint64_t *src, uint64_t *dst,
                               uint8_t **buf, size_t *len)
{
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 3);
    size_t hl, i;

    *buf = NULL;
    *len = 0;
    if (!w[0] || !w[1] || qemu_strtou64(w[0], NULL, 0, src) ||
        qemu_strtou64(w[1], NULL, 0, dst) || *src > UINT32_MAX ||
        *dst > UINT32_MAX) {
        return "usage";
    }
    hl = w[2] ? strlen(w[2]) : 0;
    if (hl % 2) {
        return "bad-hex";
    }
    if (hl / 2 > VIVIAN_RPMSG_MTU) {
        return "too-long";
    }
    *buf = g_malloc0(hl / 2 + 1);
    for (i = 0; i < hl / 2; i++) {
        char b[3] = { w[2][2 * i], w[2][2 * i + 1], 0 };

        if (!g_ascii_isxdigit(b[0]) || !g_ascii_isxdigit(b[1])) {
            g_clear_pointer(buf, g_free);
            return "bad-hex";
        }
        (*buf)[i] = strtoul(b, NULL, 16);
    }
    *len = hl / 2;
    return NULL;
}

static void hook_a2v(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;
    g_autofree uint8_t *buf = NULL;
    uint64_t src, dst;
    size_t len;
    const char *err = parse_frame(args, &src, &dst, &buf, &len);
    bool known;

    if (err) {
        vivian_hook_reply(ctx, "%s", !strcmp(err, "usage")
                          ? "usage: x-rpmsg-a2v <src> <dst> <hex>" : err);
        return;
    }
    known = g_hash_table_contains(rp->epts, GUINT_TO_POINTER((uint32_t)dst));
    vivian_rpmsg_rx(rp, src, dst, buf, len);
    vivian_hook_reply(ctx, known ? "ok" : "drop");
}

static void hook_v2a(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;
    g_autofree uint8_t *buf = NULL;
    uint64_t src, dst;
    size_t len;
    const char *err = parse_frame(args, &src, &dst, &buf, &len);
    int r;

    if (err) {
        vivian_hook_reply(ctx, "%s", !strcmp(err, "usage")
                          ? "usage: x-rpmsg-v2a <src> <dst> <hex>" : err);
        return;
    }
    r = vivian_rpmsg_send(rp, src, dst, buf, len);
    vivian_hook_reply(ctx, "%s", r == 0 ? "ok" : r == -VIV_EAGAIN ? "link-down"
                      : r == -ENOSPC ? "full" : r == -EINVAL ? "too-long"
                      : "dma");
}

static void hook_v2a_last(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;

    vivian_hook_reply(ctx, "%s", rp->last_v2a ? rp->last_v2a : "none");
}

static void echo_rx(void *opaque, uint32_t src, uint32_t dst,
                    const uint8_t *data, size_t len)
{
    vivian_rpmsg_send(opaque, dst, src, data, len);
}

static void hook_echo(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 2);
    VivianRpmsgEpt *e;
    uint64_t va;

    if (!w[0] || !w[1] || qemu_strtou64(w[0], NULL, 0, &va) ||
        va > UINT32_MAX || (strcmp(w[1], "on") && strcmp(w[1], "off"))) {
        vivian_hook_reply(ctx, "usage: x-rpmsg-echo <vaddr> on|off");
        return;
    }
    e = g_hash_table_lookup(rp->epts, GUINT_TO_POINTER((uint32_t)va));
    if (!strcmp(w[1], "on")) {
        if (e) {
            vivian_hook_reply(ctx, "%s", e->echo ? "ok" : "busy");
            return;
        }
        vivian_rpmsg_ept_add(rp, va, "x-echo", echo_rx, rp);
        e = g_hash_table_lookup(rp->epts, GUINT_TO_POINTER((uint32_t)va));
        e->echo = true;
    } else if (e) {
        if (!e->echo) {
            vivian_hook_reply(ctx, "busy");
            return;
        }
        vivian_rpmsg_ept_del(rp, va);
    }
    vivian_hook_reply(ctx, "ok");
}

/* --------------------------------------------------------- lifecycle */

static void rpmsg_link_changed(Notifier *n, void *data)
{
    VivianRpmsg *rp = container_of(n, VivianRpmsg, link_notifier);
    const VivianLinkEvent *ev = data;

    if (ev->new_state == VIVIAN_LINK_DOWN) {
        vivian_rpmsg_flush(rp, "link");     /* spec 1.1 */
    } else if (ev->new_state == VIVIAN_LINK_UP &&
               ev->old_state == VIVIAN_LINK_SUSPENDED) {
        vivian_rpmsg_tx_ready(rp);          /* spec 15.2: resume at D0 */
    }
}

VivianRpmsg *vivian_rpmsg_new(VivianEPState *s)
{
    VivianRpmsg *rp = g_new0(VivianRpmsg, 1);

    rp->s = s;
    rp->epts = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                                     ept_free);
    g_queue_init(&rp->fifo);
    return rp;
}

bool vivian_rpmsg_realize(VivianRpmsg *rp, Error **errp)
{
    VivianHooks *h = rp->s->hooks;

    rp->link_notifier.notify = rpmsg_link_changed;
    vivian_link_notifier_add(rp->s, &rp->link_notifier);
    vivian_hooks_register(h, "x-rpmsg-a2v", hook_a2v, rp,
                          "x-rpmsg-a2v <src> <dst> <hex>: inject AP->V frame");
    vivian_hooks_register(h, "x-rpmsg-v2a-last", hook_v2a_last, rp,
                          "x-rpmsg-v2a-last: last V->AP frame");
    vivian_hooks_register(h, "x-rpmsg-v2a", hook_v2a, rp,
                          "x-rpmsg-v2a <src> <dst> <hex>: send V->AP frame");
    vivian_hooks_register(h, "x-rpmsg-echo", hook_echo, rp,
                          "x-rpmsg-echo <vaddr> on|off: test echo endpoint");
    return true;
}

void vivian_rpmsg_reset(VivianRpmsg *rp)
{
    vivian_rpmsg_flush(rp, "reset");
    g_clear_pointer(&rp->last_v2a, g_free);
}

void vivian_rpmsg_free(VivianRpmsg *rp)
{
    if (!rp) {
        return;
    }
    fifo_drop_all(rp);
    g_hash_table_destroy(rp->epts);
    g_free(rp->last_v2a);
    g_free(rp);
}
