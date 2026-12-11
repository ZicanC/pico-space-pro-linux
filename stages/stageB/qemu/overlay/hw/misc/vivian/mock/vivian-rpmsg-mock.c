/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: MOCK of vivian-rpmsg.h for layer tests.
 *
 * Not built by the main overlay. A private overlay copy (SERVICES) swaps it
 * in by replacing 'vivian-rpmsg.c' with 'mock/vivian-rpmsg-mock.c' in its
 * meson.build. It implements the full vivian-rpmsg.h contract without any
 * transport: V->AP frames are logged and captured instead of going to vq0,
 * AP->V frames are injected with a test hook. The log lines have exactly the
 * format the real module must produce (docs/p1-interfaces.md), so tests
 * written against the mock run unchanged on the integrated device.
 *
 * Test hooks (the real vivian-rpmsg.c provides the same ones):
 *   x-rpmsg-a2v <src> <dst> <hex payload>   inject an AP->V frame
 *                                           reply "ok" or "drop"
 *   x-rpmsg-v2a-last                        last V->AP frame:
 *                                           "<src> <dst> <hex payload>" or "none"
 *   x-rpmsg-v2a <src> <dst> <hex payload>   V->AP frame through
 *                                           vivian_rpmsg_send() (captured here)
 *   x-rpmsg-echo <vaddr> on|off             echo endpoint at vaddr
 * There is no transport, so nothing is ever queued: vivian_rpmsg_pending()
 * is 0 and vivian_rpmsg_flush() / vivian_rpmsg_tx_ready() do nothing.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/cutils.h"
#include "../vivian-ep.h"
#include "../vivian-hooks.h"
#include "../vivian-rpmsg.h"

#define MOD "vivian-rpmsg-mock"

typedef struct VivianRpmsgEpt {
    char *name;
    VivianRpmsgRxFn fn;
    void *opaque;
    bool echo;
} VivianRpmsgEpt;

struct VivianRpmsg {
    VivianEPState *s;
    GHashTable *epts;           /* vaddr -> VivianRpmsgEpt */
    char *last_v2a;             /* "<src> <dst> <hex>" */
};

static void ept_free(gpointer p)
{
    VivianRpmsgEpt *e = p;

    g_free(e->name);
    g_free(e);
}

static void log_msg(VivianRpmsg *rp, bool a2v, uint32_t src, uint32_t dst,
                    const uint8_t *data, size_t len, bool drop)
{
    uint32_t vaddr = a2v ? dst : src, apaddr = a2v ? src : dst;
    unsigned k = vivian_log_ape(rp->s->log, apaddr);
    g_autofree char *d = vivian_log_fmt_data(data, len);
    g_autofree char *ls = vivian_log_fmt_lsha(data, len);
    VivianStr st;

    /* canonical format, see vivian-rpmsg.h */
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

VivianRpmsg *vivian_rpmsg_new(VivianEPState *s)
{
    VivianRpmsg *rp = g_new0(VivianRpmsg, 1);

    rp->s = s;
    rp->epts = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                                     ept_free);
    return rp;
}

static void hook_a2v(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;
    g_auto(GStrv) w = g_strsplit(args, " ", 3);
    uint64_t src, dst;
    size_t hl, i;
    g_autofree uint8_t *buf = NULL;
    bool known;

    if (!w[0] || !w[1] || qemu_strtou64(w[0], NULL, 0, &src) ||
        qemu_strtou64(w[1], NULL, 0, &dst)) {
        vivian_hook_reply(ctx, "usage: x-rpmsg-a2v <src> <dst> <hex>");
        return;
    }
    hl = w[2] ? strlen(w[2]) : 0;
    if (hl % 2 || hl / 2 > VIVIAN_RPMSG_MTU) {
        vivian_hook_reply(ctx, "bad-hex");
        return;
    }
    buf = g_malloc0(hl / 2 + 1);
    for (i = 0; i < hl / 2; i++) {
        char b[3] = { w[2][2 * i], w[2][2 * i + 1], 0 };
        if (!g_ascii_isxdigit(b[0]) || !g_ascii_isxdigit(b[1])) {
            vivian_hook_reply(ctx, "bad-hex");
            return;
        }
        buf[i] = strtoul(b, NULL, 16);
    }
    known = g_hash_table_contains(rp->epts, GUINT_TO_POINTER((uint32_t)dst));
    vivian_rpmsg_rx(rp, src, dst, buf, hl / 2);
    vivian_hook_reply(ctx, known ? "ok" : "drop");
}

static void hook_v2a_last(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;

    vivian_hook_reply(ctx, "%s", rp->last_v2a ? rp->last_v2a : "none");
}

static void hook_v2a(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;
    g_auto(GStrv) w = g_strsplit(args, " ", 3);
    uint64_t src, dst;
    size_t hl, i;
    g_autofree uint8_t *buf = NULL;

    if (!w[0] || !w[1] || qemu_strtou64(w[0], NULL, 0, &src) ||
        qemu_strtou64(w[1], NULL, 0, &dst)) {
        vivian_hook_reply(ctx, "usage: x-rpmsg-v2a <src> <dst> <hex>");
        return;
    }
    hl = w[2] ? strlen(w[2]) : 0;
    if (hl % 2 || hl / 2 > VIVIAN_RPMSG_MTU) {
        vivian_hook_reply(ctx, hl % 2 ? "bad-hex" : "too-long");
        return;
    }
    buf = g_malloc0(hl / 2 + 1);
    for (i = 0; i < hl / 2; i++) {
        char b[3] = { w[2][2 * i], w[2][2 * i + 1], 0 };
        if (!g_ascii_isxdigit(b[0]) || !g_ascii_isxdigit(b[1])) {
            vivian_hook_reply(ctx, "bad-hex");
            return;
        }
        buf[i] = strtoul(b, NULL, 16);
    }
    vivian_rpmsg_send(rp, src, dst, buf, hl / 2);
    vivian_hook_reply(ctx, "ok");
}

static void echo_rx(void *opaque, uint32_t src, uint32_t dst,
                    const uint8_t *data, size_t len)
{
    vivian_rpmsg_send(opaque, dst, src, data, len);
}

static void hook_echo(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRpmsg *rp = opaque;
    g_auto(GStrv) w = g_strsplit(args, " ", 2);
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

bool vivian_rpmsg_realize(VivianRpmsg *rp, Error **errp)
{
    vivian_hooks_register(rp->s->hooks, "x-rpmsg-a2v", hook_a2v, rp,
                          "x-rpmsg-a2v <src> <dst> <hex>: inject AP->V frame");
    vivian_hooks_register(rp->s->hooks, "x-rpmsg-v2a-last", hook_v2a_last, rp,
                          "x-rpmsg-v2a-last: last V->AP frame");
    vivian_hooks_register(rp->s->hooks, "x-rpmsg-v2a", hook_v2a, rp,
                          "x-rpmsg-v2a <src> <dst> <hex>: send V->AP frame");
    vivian_hooks_register(rp->s->hooks, "x-rpmsg-echo", hook_echo, rp,
                          "x-rpmsg-echo <vaddr> on|off: test echo endpoint");
    VLOG_X(rp->s->log, VIVIAN_STREAM_MODEL, "mock", "mod=vivian-rpmsg");
    return true;
}

void vivian_rpmsg_reset(VivianRpmsg *rp)
{
    g_clear_pointer(&rp->last_v2a, g_free);
}

void vivian_rpmsg_free(VivianRpmsg *rp)
{
    if (!rp) {
        return;
    }
    g_hash_table_destroy(rp->epts);
    g_free(rp->last_v2a);
    g_free(rp);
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

int vivian_rpmsg_send(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                      const void *data, size_t len)
{
    GString *s;
    size_t i;

    if (len > VIVIAN_RPMSG_MTU) {
        VLOG_X(rp->s->log, VIVIAN_STREAM_MODEL, "rpmsg-too-long",
               "src=0x%x len=%zu", src, len);
        return -EINVAL;
    }
    log_msg(rp, false, src, dst, data, len, false);
    s = g_string_new(NULL);
    g_string_printf(s, "0x%x 0x%x ", src, dst);
    for (i = 0; i < len; i++) {
        g_string_append_printf(s, "%02x", ((const uint8_t *)data)[i]);
    }
    g_free(rp->last_v2a);
    rp->last_v2a = g_string_free(s, false);
    return 0;
}

void vivian_rpmsg_rx(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                     const uint8_t *data, size_t len)
{
    VivianRpmsgEpt *e = g_hash_table_lookup(rp->epts, GUINT_TO_POINTER(dst));

    log_msg(rp, true, src, dst, data, len, !e);
    if (e && e->fn) {
        e->fn(e->opaque, src, dst, data, len);
    }
}

void vivian_rpmsg_tx_ready(VivianRpmsg *rp)
{
}

void vivian_rpmsg_flush(VivianRpmsg *rp, const char *why)
{
}

unsigned vivian_rpmsg_pending(VivianRpmsg *rp)
{
    return 0;
}
