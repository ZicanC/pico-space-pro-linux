/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: LiteRPC framing, V-side name service, reverse
 * calls. Specification: docs/device-spec.md sections 10, 11 and 16 (hooks
 * "call", "ns-query-raw"); frame and name-service formats from
 * docs/p0-dep-literpc-litequeue.md section 3 and (A).
 * Interface: vivian-literpc.h.
 *
 * Endpoints registered with vivian-rpmsg (the only transport interface):
 *   V 0x000  name service: request data = "<name>\0" (1..28 bytes with a
 *            NUL inside), reply u32 LE address or 0xffffffff
 *   V 0x411  reverse-call client (one outstanding request at a time)
 *   V <svc>  one endpoint per vivian_literpc_server_add()
 * Every frame is "u8 seqno; u8 rsv[7]; u8 data[]"; replies echo the seqno
 * of the request and carry rsv = 0.
 *
 * Transcript lines owned here (stream rpmsg.v0x<vaddr>, after the rpmsg
 * layer's own "rpmsg dir=.." line of the same frame):
 *   S rpmsg.v0x0 ns side=v name=<esc> addr=0x<v>|none [bad=1]
 *   S rpmsg.v0x411 lrpc-call svc=<esc> len=0x<n>
 *   S rpmsg.v0x411 ns side=ap name=<esc> addr=ape#<k>|none raw=0x<ap>
 *   S rpmsg.v0x411 lrpc-call-done svc=<esc> status=ok|no-server|timeout|io len=0x<n>
 *   S rpmsg.v0x411 ns-query-raw len=0x<n> / ns-query-raw-done status= len=
 *   X rpmsg.v0x<v> lrpc-short | lrpc-rsv | lrpc-unexpected | lrpc-seqno |
 *                  lrpc-serve | lrpc-send-fail | lrpc-call-bad
 * (<esc>: bytes outside 0x21..0x7e and '%' as %XX, at most 64 input bytes.)
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "qemu/bswap.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-rpmsg.h"
#include "vivian-literpc.h"

#define MOD "vivian-literpc"

typedef struct LrpcServer {
    VivianLiteRPC *lr;
    char *name;
    uint32_t vaddr;
    VivianLrpcServeFn fn;
    void *opaque;
} LrpcServer;

typedef enum LrpcPhase {
    LRPC_IDLE = 0,
    LRPC_NS,                    /* reverse call: name query sent to AP 0 */
    LRPC_CALL,                  /* reverse call: request sent to the server */
    LRPC_RAW,                   /* ns-query-raw sent to AP 0 */
} LrpcPhase;

struct VivianLiteRPC {
    VivianEPState *s;
    GHashTable *names;          /* char* name -> vaddr (V-side name table) */
    GHashTable *sticky;         /* names set by property ns-extra (not replaced) */
    GHashTable *servers;        /* vaddr -> LrpcServer */
    bool realized;

    /* reverse-call client at V 0x411 (spec 11.2, 11.3) */
    uint8_t seq;                /* seqno of the next frame sent by the client */
    LrpcPhase phase;
    char *svc;                  /* service name of the current call */
    uint8_t *payload;
    size_t plen;
    uint32_t target;            /* AP address resolved by the AP name service */
    uint8_t expect_seq;         /* seqno the pending reply must carry */
    VivianLrpcCallDone cb;
    void *cb_opaque;
    int deferred_status;        /* != 0: the timer completes with this status */
    QEMUTimer *timer;
    Notifier link_notifier;
};

/* ------------------------------------------------------------ helpers */

/* Transcript-safe rendering of a byte string (see the file header). */
static char *lrpc_esc(const void *p, size_t len)
{
    const uint8_t *b = p;
    GString *s = g_string_new(NULL);
    size_t i, n = MIN(len, (size_t)64);

    for (i = 0; i < n; i++) {
        if (b[i] > 0x20 && b[i] < 0x7f && b[i] != '%') {
            g_string_append_c(s, b[i]);
        } else {
            g_string_append_printf(s, "%%%02X", b[i]);
        }
    }
    if (n < len) {
        g_string_append_c(s, '~');
    }
    if (!s->len) {
        g_string_append(s, "-");
    }
    return g_string_free(s, false);
}

static const char *lrpc_stream(VivianStr *b, uint32_t vaddr)
{
    return vivian_log_stream_rpmsg(b, vaddr);
}

/* Sends one LiteRPC frame (seqno, rsv = 0, data) from V src to AP dst. */
static int lrpc_send_frame(VivianLiteRPC *lr, uint32_t src, uint32_t dst,
                           uint8_t seqno, const void *data, size_t len)
{
    uint8_t frame[VIVIAN_LRPC_HDR_LEN + VIVIAN_LRPC_MAX_DATA];
    VivianStr st;
    int r;

    if (len > VIVIAN_LRPC_MAX_DATA) {
        VLOG_X(lr->s->log, lrpc_stream(&st, src), "lrpc-send-fail",
               "dst=ape#%u len=0x%zx why=too-long",
               vivian_log_ape(lr->s->log, dst), len);
        return -EINVAL;
    }
    memset(frame, 0, VIVIAN_LRPC_HDR_LEN);
    frame[0] = seqno;
    if (len) {
        memcpy(frame + VIVIAN_LRPC_HDR_LEN, data, len);
    }
    r = vivian_rpmsg_send(lr->s->rpmsg, src, dst, frame,
                          VIVIAN_LRPC_HDR_LEN + len);
    if (r < 0) {
        VLOG_X(lr->s->log, lrpc_stream(&st, src), "lrpc-send-fail",
               "dst=ape#%u len=0x%zx err=%d",
               vivian_log_ape(lr->s->log, dst), len, r);
    }
    return r;
}

/* --------------------------------------------------------- servers */

static void lrpc_server_rx(void *opaque, uint32_t src, uint32_t dst,
                           const uint8_t *data, size_t len)
{
    LrpcServer *sv = opaque;
    VivianLiteRPC *lr = sv->lr;
    uint8_t reply[VIVIAN_LRPC_MAX_DATA];
    VivianLrpcReq req;
    VivianLrpcToken tok;
    VivianStr st;
    int i, rsv = 0, r;

    if (len < VIVIAN_LRPC_HDR_LEN + 1) {
        /* the AP cannot send an empty LiteRPC payload (write length >= 17) */
        VLOG_X(lr->s->log, lrpc_stream(&st, dst), "lrpc-short",
               "src=ape#%u len=0x%zx", vivian_log_ape(lr->s->log, src), len);
        return;
    }
    for (i = 1; i < VIVIAN_LRPC_HDR_LEN; i++) {
        rsv |= data[i];
    }
    if (rsv) {
        VLOG_X(lr->s->log, lrpc_stream(&st, dst), "lrpc-rsv",
               "src=ape#%u", vivian_log_ape(lr->s->log, src));
    }
    req.ap_addr = src;
    req.v_addr = dst;
    req.seqno = data[0];
    req.data = data + VIVIAN_LRPC_HDR_LEN;
    req.len = len - VIVIAN_LRPC_HDR_LEN;
    tok.ap_addr = src;
    tok.v_addr = dst;
    tok.seqno = data[0];

    r = sv->fn(sv->opaque, &req, reply, sizeof(reply), &tok);
    if (r > 0) {
        if (r > VIVIAN_LRPC_MAX_DATA) {
            VLOG_X(lr->s->log, lrpc_stream(&st, dst), "lrpc-serve",
                   "err=too-long len=0x%x", r);
            return;
        }
        lrpc_send_frame(lr, dst, src, req.seqno, reply, r);
    } else if (r < 0 && r != VIVIAN_LRPC_DEFER) {
        VLOG_X(lr->s->log, lrpc_stream(&st, dst), "lrpc-serve", "err=%d", r);
    }
}

int vivian_literpc_server_add(VivianLiteRPC *lr, const char *name,
                              uint32_t vaddr, VivianLrpcServeFn fn,
                              void *opaque)
{
    LrpcServer *sv;
    int r;

    if (!name || !*name || strlen(name) + 1 > VIVIAN_LRPC_NAME_MAX || !fn) {
        return -EINVAL;
    }
    if (vaddr == VIVIAN_RPMSG_ADDR_NS || vaddr == VIVIAN_RPMSG_ADDR_REVCALL ||
        g_hash_table_contains(lr->servers, GUINT_TO_POINTER(vaddr))) {
        return -EEXIST;
    }
    sv = g_new0(LrpcServer, 1);
    sv->lr = lr;
    sv->name = g_strdup(name);
    sv->vaddr = vaddr;
    sv->fn = fn;
    sv->opaque = opaque;
    r = vivian_rpmsg_ept_add(lr->s->rpmsg, vaddr, name, lrpc_server_rx, sv);
    if (r < 0) {
        g_free(sv->name);
        g_free(sv);
        return r;
    }
    g_hash_table_insert(lr->servers, GUINT_TO_POINTER(vaddr), sv);
    if (!g_hash_table_contains(lr->sticky, name)) {
        vivian_literpc_ns_add(lr, name, vaddr);
    }
    return 0;
}

int vivian_literpc_reply(VivianLiteRPC *lr, const VivianLrpcToken *token,
                         const void *data, size_t len)
{
    /* len 0 sends a header-only frame (sim_ctl empty result, as copro-sim) */
    return lrpc_send_frame(lr, token->v_addr, token->ap_addr, token->seqno,
                           data, len);
}

/* ------------------------------------------------- V-side name service */

void vivian_literpc_ns_add(VivianLiteRPC *lr, const char *name,
                           uint32_t vaddr)
{
    g_hash_table_insert(lr->names, g_strdup(name), GUINT_TO_POINTER(vaddr));
}

void vivian_literpc_ns_del(VivianLiteRPC *lr, const char *name)
{
    g_hash_table_remove(lr->names, name);
}

int vivian_literpc_ns_lookup(VivianLiteRPC *lr, const char *name,
                             uint32_t *vaddr)
{
    gpointer key, val;

    if (!g_hash_table_lookup_extended(lr->names, name, &key, &val)) {
        return -ENOENT;
    }
    if (vaddr) {
        *vaddr = GPOINTER_TO_UINT(val);
    }
    return 0;
}

static void lrpc_ns_rx(void *opaque, uint32_t src, uint32_t dst,
                       const uint8_t *data, size_t len)
{
    VivianLiteRPC *lr = opaque;
    const uint8_t *d = data + VIVIAN_LRPC_HDR_LEN;
    uint32_t addr = VIVIAN_LRPC_NOT_FOUND;
    uint8_t rep[4];
    g_autofree char *esc = NULL;
    VivianStr st;
    size_t dlen;
    const uint8_t *nul;

    if (len < VIVIAN_LRPC_HDR_LEN) {
        VLOG_X(lr->s->log, lrpc_stream(&st, dst), "lrpc-short",
               "src=ape#%u len=0x%zx", vivian_log_ape(lr->s->log, src), len);
        return;
    }
    dlen = len - VIVIAN_LRPC_HDR_LEN;
    nul = dlen ? memchr(d, 0, MIN(dlen, (size_t)VIVIAN_LRPC_NAME_MAX)) : NULL;
    if (!nul || dlen > VIVIAN_LRPC_NAME_MAX) {
        esc = lrpc_esc(d, MIN(dlen, (size_t)VIVIAN_LRPC_NAME_MAX + 4));
        VLOG_S(lr->s->log, lrpc_stream(&st, dst), "ns",
               "side=v name=%s addr=none bad=1", esc);
    } else {
        g_autofree char *name = g_strndup((const char *)d, nul - d);

        esc = lrpc_esc(name, strlen(name));
        if (vivian_literpc_ns_lookup(lr, name, &addr) < 0) {
            addr = VIVIAN_LRPC_NOT_FOUND;
            VLOG_S(lr->s->log, lrpc_stream(&st, dst), "ns",
                   "side=v name=%s addr=none", esc);
        } else {
            VLOG_S(lr->s->log, lrpc_stream(&st, dst), "ns",
                   "side=v name=%s addr=0x%x", esc, addr);
        }
    }
    stl_le_p(rep, addr);
    lrpc_send_frame(lr, dst, src, data[0], rep, sizeof(rep));
}

/* ------------------------------------------------ reverse-call client */

static const char *lrpc_status_name(int status)
{
    switch (status) {
    case 0: return "ok";
    case -ENOENT: return "no-server";
    case -VIV_ETIMEDOUT: return "timeout";
    default: return "io";
    }
}

/*
 * Ends the current client request exactly once: state is reset before the
 * completion runs, so the completion may start a new request.
 */
static void lrpc_finish(VivianLiteRPC *lr, int status, const uint8_t *data,
                        size_t len)
{
    VivianLrpcCallDone cb = lr->cb;
    void *opaque = lr->cb_opaque;
    g_autofree char *svc = lr->svc;
    LrpcPhase phase = lr->phase;
    VivianStr st;

    timer_del(lr->timer);
    lr->phase = LRPC_IDLE;
    lr->svc = NULL;
    g_clear_pointer(&lr->payload, g_free);
    lr->plen = 0;
    lr->cb = NULL;
    lr->cb_opaque = NULL;
    lr->deferred_status = 0;
    if (phase == LRPC_IDLE) {
        return;
    }
    if (phase == LRPC_RAW) {
        VLOG_S(lr->s->log, lrpc_stream(&st, VIVIAN_RPMSG_ADDR_REVCALL),
               "ns-query-raw-done", "status=%s len=0x%zx",
               lrpc_status_name(status), status ? (size_t)0 : len);
    } else {
        g_autofree char *esc = lrpc_esc(svc, svc ? strlen(svc) : 0);

        VLOG_S(lr->s->log, lrpc_stream(&st, VIVIAN_RPMSG_ADDR_REVCALL),
               "lrpc-call-done", "svc=%s status=%s len=0x%zx", esc,
               lrpc_status_name(status), status ? (size_t)0 : len);
    }
    if (cb) {
        cb(opaque, status, status ? NULL : data, status ? 0 : len);
    }
}

/* Completes the current request from the timer with status (asynchronous). */
static void lrpc_fail_async(VivianLiteRPC *lr, int status)
{
    lr->deferred_status = status;
    timer_mod(lr->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
}

static void lrpc_timer_cb(void *opaque)
{
    VivianLiteRPC *lr = opaque;

    lrpc_finish(lr, lr->deferred_status ? lr->deferred_status : -VIV_ETIMEDOUT,
                NULL, 0);
}

/* Sends the next client frame and arms the 3 s reply timeout. */
static int lrpc_client_send(VivianLiteRPC *lr, uint32_t dst, const void *data,
                            size_t len)
{
    uint8_t seqno = lr->seq++;
    int r;

    lr->expect_seq = seqno;
    r = lrpc_send_frame(lr, VIVIAN_RPMSG_ADDR_REVCALL, dst, seqno, data, len);
    if (r < 0) {
        return r;
    }
    timer_mod(lr->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
              (int64_t)VIVIAN_LRPC_CLIENT_TIMEOUT_MS * SCALE_MS);
    return 0;
}

static void lrpc_client_rx(void *opaque, uint32_t src, uint32_t dst,
                           const uint8_t *data, size_t len)
{
    VivianLiteRPC *lr = opaque;
    VivianLog *log = lr->s->log;
    uint32_t want_src = lr->phase == LRPC_CALL ? lr->target
                                                : VIVIAN_RPMSG_ADDR_AP_NS;
    const uint8_t *d = data + VIVIAN_LRPC_HDR_LEN;
    size_t dlen;
    VivianStr st;
    uint32_t addr;

    if (len < VIVIAN_LRPC_HDR_LEN) {
        VLOG_X(log, lrpc_stream(&st, dst), "lrpc-short", "src=ape#%u len=0x%zx",
               vivian_log_ape(log, src), len);
        return;
    }
    if (lr->phase == LRPC_IDLE || lr->deferred_status || src != want_src) {
        VLOG_X(log, lrpc_stream(&st, dst), "lrpc-unexpected",
               "src=ape#%u raw=0x%x pending=%d", vivian_log_ape(log, src), src,
               lr->phase != LRPC_IDLE);
        return;
    }
    if (data[0] != lr->expect_seq) {
        /* LiteRPC has no request id: a stale reply is dropped, keep waiting */
        VLOG_X(log, lrpc_stream(&st, dst), "lrpc-seqno",
               "src=ape#%u got=0x%x want=0x%x", vivian_log_ape(log, src),
               data[0], lr->expect_seq);
        return;
    }
    dlen = len - VIVIAN_LRPC_HDR_LEN;

    switch (lr->phase) {
    case LRPC_RAW:
    case LRPC_CALL:
        lrpc_finish(lr, 0, d, dlen);
        return;
    case LRPC_NS: {
        g_autofree char *esc = lrpc_esc(lr->svc, strlen(lr->svc));

        if (dlen < 4) {
            VLOG_X(log, lrpc_stream(&st, dst), "lrpc-short",
                   "src=ape#0 len=0x%zx why=ns-reply", len);
            lrpc_finish(lr, -EIO, NULL, 0);
            return;
        }
        addr = ldl_le_p(d);
        if (addr == VIVIAN_LRPC_NOT_FOUND) {
            VLOG_S(log, lrpc_stream(&st, dst), "ns",
                   "side=ap name=%s addr=none raw=0x%x", esc, addr);
            lrpc_finish(lr, -ENOENT, NULL, 0);
            return;
        }
        VLOG_S(log, lrpc_stream(&st, dst), "ns",
               "side=ap name=%s addr=ape#%u raw=0x%x", esc,
               vivian_log_ape(log, addr), addr);
        lr->target = addr;
        lr->phase = LRPC_CALL;
        if (lrpc_client_send(lr, addr, lr->payload, lr->plen) < 0) {
            lrpc_finish(lr, -EIO, NULL, 0);
        }
        return;
    }
    default:
        return;
    }
}

int vivian_literpc_call(VivianLiteRPC *lr, const char *svc,
                        const void *payload, size_t len,
                        VivianLrpcCallDone cb, void *opaque)
{
    g_autofree char *esc = NULL;
    VivianStr st;

    if (lr->phase != LRPC_IDLE) {
        return -EBUSY;
    }
    esc = lrpc_esc(svc, svc ? strlen(svc) : 0);
    /*
     * A name the AP name service cannot take is never sent (spec 11.2: an
     * over-long query is a fortify BUG -> panic in the stock AP kernel).
     */
    if (!svc || !*svc || strlen(svc) + 1 > VIVIAN_LRPC_NAME_MAX ||
        len < 1 || len > VIVIAN_LRPC_MAX_DATA) {
        VLOG_X(lr->s->log, lrpc_stream(&st, VIVIAN_RPMSG_ADDR_REVCALL),
               "lrpc-call-bad", "svc=%s len=0x%zx", esc, len);
        return -EINVAL;
    }
    lr->phase = LRPC_NS;
    lr->svc = g_strdup(svc);
    lr->payload = g_memdup2(payload, len);
    lr->plen = len;
    lr->target = 0;
    lr->cb = cb;
    lr->cb_opaque = opaque;
    lr->deferred_status = 0;
    VLOG_S(lr->s->log, lrpc_stream(&st, VIVIAN_RPMSG_ADDR_REVCALL),
           "lrpc-call", "svc=%s len=0x%zx", esc, len);
    if (lrpc_client_send(lr, VIVIAN_RPMSG_ADDR_AP_NS, svc,
                         strlen(svc) + 1) < 0) {
        lrpc_fail_async(lr, -EIO);
    }
    return 0;
}

int vivian_literpc_ns_query_raw(VivianLiteRPC *lr, const uint8_t *name,
                                size_t len, VivianLrpcCallDone cb,
                                void *opaque)
{
    VivianStr st;

    if (lr->phase != LRPC_IDLE) {
        return -EBUSY;
    }
    if (len < 1 || len > VIVIAN_LRPC_MAX_DATA) {
        return -EINVAL;
    }
    lr->phase = LRPC_RAW;
    lr->svc = NULL;
    lr->target = 0;
    lr->cb = cb;
    lr->cb_opaque = opaque;
    lr->deferred_status = 0;
    VLOG_S(lr->s->log, lrpc_stream(&st, VIVIAN_RPMSG_ADDR_REVCALL),
           "ns-query-raw", "len=0x%zx", len);
    if (lrpc_client_send(lr, VIVIAN_RPMSG_ADDR_AP_NS, name, len) < 0) {
        lrpc_fail_async(lr, -EIO);
    }
    return 0;
}

static void lrpc_link_event(Notifier *n, void *data)
{
    VivianLiteRPC *lr = container_of(n, VivianLiteRPC, link_notifier);
    VivianLinkEvent *ev = data;

    /* spec 1.1: AP endpoint addresses are protocol state of the cycle */
    if (ev->new_state == VIVIAN_LINK_DOWN && lr->phase != LRPC_IDLE &&
        !lr->deferred_status) {
        lrpc_fail_async(lr, -EIO);
    }
}

/* -------------------------------------------------------------- hooks */

static void hook_call_done(void *opaque, int status, const uint8_t *data,
                           size_t len)
{
    VivianHookCtx *ctx = opaque;

    if (status == 0) {
        /* copro-sim: "reply:%.*s" -> the data up to its first NUL */
        size_t n = data ? strnlen((const char *)data, len) : 0;
        g_autofree char *text = g_malloc(6 + n + 1);

        memcpy(text, "reply:", 6);
        if (n) {
            memcpy(text + 6, data, n);
        }
        vivian_hook_reply_data(ctx, text, 6 + n);
    } else {
        vivian_hook_reply(ctx, "no-server");
    }
}

/* call <svr> <payload>: parsed like copro-sim "call %63s %999[^\n]" */
static void hook_call(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianLiteRPC *lr = opaque;
    char svr[64] = "", payload[1000] = "";
    int r;

    if (sscanf(args, "%63s %999[^\n]", svr, payload) != 2) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    r = vivian_literpc_call(lr, svr, payload, strlen(payload),
                            hook_call_done, ctx);
    if (r == -EBUSY) {
        vivian_hook_reply(ctx, "busy");
    } else if (r < 0) {
        vivian_hook_reply(ctx, "no-server");
    }
}

static void hook_raw_done(void *opaque, int status, const uint8_t *data,
                          size_t len)
{
    VivianHookCtx *ctx = opaque;

    if (status == 0) {
        g_autofree char *hex = g_malloc(2 * len + 1);
        size_t i;

        for (i = 0; i < len; i++) {
            snprintf(hex + 2 * i, 3, "%02x", data[i]);
        }
        hex[2 * len] = 0;
        vivian_hook_reply_data(ctx, hex, 2 * len);
    } else if (status == -VIV_ETIMEDOUT) {
        vivian_hook_reply(ctx, "ok");       /* sent, no reply within 3 s */
    } else {
        vivian_hook_reply(ctx, "error");
    }
}

/* ns-query-raw <hex>: the bytes go to AP address 0 as-is (no NUL check) */
static void hook_ns_query_raw(void *opaque, VivianHookCtx *ctx,
                              const char *args)
{
    VivianLiteRPC *lr = opaque;
    size_t hl = strcspn(args, " \t\n"), i;
    g_autofree uint8_t *buf = NULL;
    int r;

    if (hl == 0 || hl % 2 || hl / 2 > VIVIAN_LRPC_MAX_DATA) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    buf = g_malloc(hl / 2);
    for (i = 0; i < hl / 2; i++) {
        int hi = g_ascii_xdigit_value(args[2 * i]);
        int lo = g_ascii_xdigit_value(args[2 * i + 1]);

        if (hi < 0 || lo < 0) {
            vivian_hook_reply(ctx, "unknown");
            return;
        }
        buf[i] = hi << 4 | lo;
    }
    r = vivian_literpc_ns_query_raw(lr, buf, hl / 2, hook_raw_done, ctx);
    if (r == -EBUSY) {
        vivian_hook_reply(ctx, "busy");
    } else if (r < 0) {
        vivian_hook_reply(ctx, "unknown");
    }
}

/* ---------------------------------------------------------- lifecycle */

/* Property ns-extra = "name:addr,name:addr,...". */
static bool lrpc_parse_ns_extra(VivianLiteRPC *lr, const char *spec,
                                Error **errp)
{
    g_auto(GStrv) items = g_strsplit(spec, ",", -1);
    unsigned i;

    for (i = 0; items[i]; i++) {
        char *it = g_strstrip(items[i]), *colon, *end;
        unsigned long long addr;

        if (!*it) {
            continue;
        }
        colon = strrchr(it, ':');
        if (!colon || colon == it) {
            error_setg(errp, "vivian-ep: ns-extra entry '%s': expected "
                       "name:addr", it);
            return false;
        }
        *colon = 0;
        errno = 0;
        addr = strtoull(colon + 1, &end, 0);
        if (errno || end == colon + 1 || *end || addr > UINT32_MAX ||
            strlen(it) + 1 > VIVIAN_LRPC_NAME_MAX) {
            error_setg(errp, "vivian-ep: ns-extra entry '%s:%s': bad name "
                       "(<= 27 chars) or address", it, colon + 1);
            return false;
        }
        vivian_literpc_ns_add(lr, it, addr);
        g_hash_table_add(lr->sticky, g_strdup(it));
    }
    return true;
}

static void lrpc_server_free(gpointer p)
{
    LrpcServer *sv = p;

    g_free(sv->name);
    g_free(sv);
}

VivianLiteRPC *vivian_literpc_new(VivianEPState *s)
{
    VivianLiteRPC *lr = g_new0(VivianLiteRPC, 1);

    lr->s = s;
    lr->names = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
    lr->sticky = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
    lr->servers = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                                        lrpc_server_free);
    lr->seq = VIVIAN_LRPC_CLIENT_SEQ_INIT;
    return lr;
}

bool vivian_literpc_realize(VivianLiteRPC *lr, Error **errp)
{
    VivianEPState *s = lr->s;

    if (s->cfg.ns_extra && *s->cfg.ns_extra &&
        !lrpc_parse_ns_extra(lr, s->cfg.ns_extra, errp)) {
        return false;
    }
    if (vivian_rpmsg_ept_add(s->rpmsg, VIVIAN_RPMSG_ADDR_NS, "lite_rpc_ns",
                             lrpc_ns_rx, lr) < 0 ||
        vivian_rpmsg_ept_add(s->rpmsg, VIVIAN_RPMSG_ADDR_REVCALL,
                             "lrpc-client", lrpc_client_rx, lr) < 0) {
        error_setg(errp, "vivian-ep: LiteRPC endpoints 0x0 / 0x411 taken");
        return false;
    }
    lr->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, lrpc_timer_cb, lr);
    lr->link_notifier.notify = lrpc_link_event;
    vivian_link_notifier_add(s, &lr->link_notifier);
    vivian_hooks_register(s->hooks, "call", hook_call, lr,
                          "call <svr> <payload>: reverse call of an AP service");
    vivian_hooks_register(s->hooks, "ns-query-raw", hook_ns_query_raw, lr,
                          "ns-query-raw <hex>: raw AP name query");
    lr->realized = true;
    return true;
}

void vivian_literpc_stop_timers(VivianLiteRPC *lr)
{
    if (lr && lr->timer) {
        timer_del(lr->timer);
    }
}

void vivian_literpc_reset(VivianLiteRPC *lr)
{
    if (lr->realized && lr->phase != LRPC_IDLE) {
        lrpc_finish(lr, -EIO, NULL, 0);
    }
    lr->seq = VIVIAN_LRPC_CLIENT_SEQ_INIT;
}

void vivian_literpc_free(VivianLiteRPC *lr)
{
    if (!lr) {
        return;
    }
    if (lr->timer) {
        timer_free(lr->timer);
    }
    g_free(lr->svc);
    g_free(lr->payload);
    g_hash_table_destroy(lr->servers);
    g_hash_table_destroy(lr->sticky);
    g_hash_table_destroy(lr->names);
    g_free(lr);
}
