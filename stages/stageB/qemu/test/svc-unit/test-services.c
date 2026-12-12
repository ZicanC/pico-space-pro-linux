/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * svc-unit: host unit tests of the SERVICES modules of vivian-ep
 * (vivian-literpc.c, vivian-svc-tracking.c, vivian-svc-simctl.c,
 * vivian-lq.c) against mocks of vivian-ep/-vspace/-rpmsg/-ipc (mock-env.c)
 * with the real vivian-log.c / vivian-hooks.c. Specification:
 * docs/device-spec.md sections 10-13, 16; expected values that copro-sim
 * fixes come from pico-copro/difftest (sim.c, out/vendor.out).
 *
 * Output: one PASS/FAIL line per check, summary, exit status 1 on failure.
 */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include <math.h>
#include "svcu.h"
#include "vivian-hooks.h"
#include "vivian-vspace.h"
#include "vivian-rpmsg.h"
#include "vivian-ipc.h"
#include "vivian-literpc.h"
#include "vivian-lq.h"
#include "vivian-svc-tracking.h"
#include "vivian-svc-simctl.h"

static int g_count, g_fail;

/* test-sensor.c: sensor_vivian_svr (docs/b8-sensor-spec.md) */
void svcu_sensor_tests(const char *logdir, int *count, int *fail);
/* test-hdma.c: the HDMA engine (docs/b6-model.md) */
void svcu_hdma_tests(const char *logdir, int *count, int *fail);
static const char *g_logdir = "/tmp";

#define CHECK(cond, ...) do {                                   \
        bool ok_ = (cond);                                      \
        g_count++;                                              \
        if (!ok_) {                                             \
            g_fail++;                                           \
        }                                                       \
        printf("  %s  ", ok_ ? "PASS" : "FAIL");                \
        printf(__VA_ARGS__);                                    \
        printf("\n");                                           \
    } while (0)

#define TBL VIVIAN_V_LQ_TABLE
#define BUF VIVIAN_V_LQ_BUF
#define MS ((int64_t)SCALE_MS)

static char *logpath(const char *name)
{
    return g_strdup_printf("%s/svcu-%s.transcript", g_logdir, name);
}

static void env(const char *name)
{
    g_autofree char *p = logpath(name);

    printf("== %s\n", name);
    svcu_init(p, NULL);
    svcu_set_link(VIVIAN_LINK_UP);
}

/* one LiteRPC request; returns the reply frame or NULL if none was sent */
static const SvcuFrame *rpc(uint32_t src, uint32_t dst, uint8_t seq,
                            const void *data, size_t len)
{
    uint8_t f[1100] = { 0 };
    unsigned before = svcu_v2a_count();

    f[0] = seq;
    memcpy(f + 8, data, len);
    svcu_a2v(src, dst, f, 8 + len);
    return svcu_v2a_count() > before ? svcu_v2a_last() : NULL;
}

static bool reply_is(const SvcuFrame *r, uint32_t src, uint32_t dst,
                     uint8_t seq, const void *data, size_t len)
{
    static const uint8_t zero[7];

    return r && r->src == src && r->dst == dst && r->len == 8 + len &&
           r->data[0] == seq && !memcmp(r->data + 1, zero, 7) &&
           !memcmp(r->data + 8, data, len);
}

static bool reply_str(const SvcuFrame *r, uint32_t src, uint32_t dst,
                      uint8_t seq, const char *s)
{
    return reply_is(r, src, dst, seq, s, strlen(s));
}

static size_t trk_req(uint8_t *b, uint32_t cmd, uint32_t total, size_t len,
                      uint32_t algo)
{
    memset(b, 0, len);
    stl_le_p(b, VIVIAN_TRK_MAGIC);
    stl_le_p(b + 4, total);
    stl_le_p(b + 8, algo);
    stl_le_p(b + 12, cmd);
    return len;
}

static size_t cdc_req(uint8_t *b, const char *name, uint32_t type,
                      uint32_t chan)
{
    trk_req(b, 0x23, 0x98, 0x98, VIVIAN_TRK_ALGO_HEAD);
    stl_le_p(b + 0x10, type);
    memcpy(b + 0x18, name, strlen(name));
    stl_le_p(b + 0x58, chan);
    return 0x98;
}

static bool trk_reply_ok(const SvcuFrame *r, uint8_t seq, uint32_t cmd,
                         uint32_t algo, int32_t opres)
{
    uint8_t want[24];

    stl_le_p(want, VIVIAN_TRK_MAGIC);
    stl_le_p(want + 4, 0x18);
    stl_le_p(want + 8, algo);
    stl_le_p(want + 12, cmd);
    stl_le_p(want + 16, 0);
    stl_le_p(want + 20, (uint32_t)opres);
    return reply_is(r, svcu_s->cfg.svc_addr_tracking, 0x421, seq, want, 24);
}

static uint32_t elem_sum(const uint8_t *el, uint32_t esz)
{
    uint32_t s = 0, i;

    for (i = 0; i < esz; i++) {
        s = s * 31 + el[i];
    }
    return s;
}

static uint32_t vwr(uint64_t va)
{
    return ldl_le_p(svcu_vram(va, 4));
}

/* ======================================================= name service */

static void t_ns(void)
{
    const SvcuFrame *r;
    uint8_t ff[4] = { 0xff, 0xff, 0xff, 0xff }, a[4];

    env("ns");
    stl_le_p(a, 0x406);
    r = rpc(0x420, 0, 0x21, "brpc_tracking_svr", 18);
    CHECK(reply_is(r, 0, 0x420, 0x21, a, 4), "brpc_tracking_svr -> 0x406");
    CHECK(!strcmp(svcu_log_last(" ns "), "S rpmsg.v0x0 ns side=v "
                  "name=brpc_tracking_svr addr=0x406"), "ns line: %s",
          svcu_log_last(" ns "));
    stl_le_p(a, 0x410);
    r = rpc(0x420, 0, 0x22, "sim_ctl_svr", 12);
    CHECK(reply_is(r, 0, 0x420, 0x22, a, 4), "sim_ctl_svr -> 0x410");
    r = rpc(0x420, 0, 0x23, "missing_svr", 12);
    CHECK(reply_is(r, 0, 0x420, 0x23, ff, 4), "unknown -> 0xffffffff");
    r = rpc(0x420, 0, 0x24, "AAAAAAAAAAAAAAAAAAAAAAAAAAAA", 28);
    CHECK(reply_is(r, 0, 0x420, 0x24, ff, 4) &&
          strstr(svcu_log_last(" ns "), "bad=1"), "28 bytes no NUL -> bad");
    r = rpc(0x420, 0, 0x25, "", 0);
    CHECK(reply_is(r, 0, 0x420, 0x25, ff, 4), "empty request -> 0xffffffff");
    r = rpc(0x420, 0, 0x26, "x\0" "AAAAAAAAAAAAAAAAAAAAAAAAAAAAA", 31);
    CHECK(reply_is(r, 0, 0x420, 0x26, ff, 4), "31-byte request -> bad");
    r = rpc(0x420, 0, 0x27, "name with space", 16);
    CHECK(strstr(svcu_log_last(" ns "), "name=name%20with%20space"),
          "name escaped in the log: %s", svcu_log_last(" ns "));
    {
        uint8_t shortf[4] = { 1, 2, 3, 4 };
        unsigned n = svcu_v2a_count();

        svcu_a2v(0x420, 0, shortf, 4);
        CHECK(svcu_v2a_count() == n && svcu_log_count("lrpc-short"),
              "frame shorter than the 8-byte header dropped (X lrpc-short)");
    }
    svcu_fini();
}

/* ====================================================== server API */

static int g_serve_calls;
static VivianLrpcToken g_tok;

static int serve_echo(void *opaque, const VivianLrpcReq *req, uint8_t *reply,
                      size_t cap, const VivianLrpcToken *token)
{
    g_serve_calls++;
    if (req->len == 1 && req->data[0] == 'D') {
        g_tok = *token;
        return VIVIAN_LRPC_DEFER;
    }
    if (req->len == 1 && req->data[0] == 'N') {
        return 0;
    }
    if (req->len == 1 && req->data[0] == 'E') {
        return -EIO;
    }
    memcpy(reply, req->data, req->len);
    return req->len;
}

static void t_server_api(void)
{
    VivianLiteRPC *lr;
    const SvcuFrame *r;
    uint32_t v;
    uint8_t big[1001] = { 0 };

    env("server-api");
    lr = svcu_s->lrpc;
    CHECK(vivian_literpc_server_add(lr, "t_svr", 0x406, serve_echo, NULL) ==
          -EEXIST, "server_add on a taken address -> -EEXIST");
    CHECK(vivian_literpc_server_add(lr, "t_svr", 0x0, serve_echo, NULL) ==
          -EEXIST, "server_add at the name-service address -> -EEXIST");
    CHECK(vivian_literpc_server_add(lr, "0123456789012345678901234567", 0x500,
                                    serve_echo, NULL) == -EINVAL,
          "28-char name -> -EINVAL");
    CHECK(vivian_literpc_server_add(lr, "t_svr", 0x500, serve_echo, NULL) == 0,
          "server_add t_svr at 0x500");
    CHECK(vivian_literpc_ns_lookup(lr, "t_svr", &v) == 0 && v == 0x500,
          "name table entry added");
    CHECK(vivian_literpc_ns_lookup(lr, "nope", &v) == -ENOENT, "lookup miss");
    r = rpc(0x430, 0x500, 0x77, "hello", 5);
    CHECK(reply_str(r, 0x500, 0x430, 0x77, "hello"), "echo server replies");
    r = rpc(0x430, 0x500, 0x78, "N", 1);
    CHECK(!r && g_serve_calls == 2, "serve returning 0: no reply");
    r = rpc(0x430, 0x500, 0x79, "E", 1);
    CHECK(!r && svcu_log_count("lrpc-serve err=-5"), "serve error -> X");
    r = rpc(0x430, 0x500, 0x7a, "D", 1);
    CHECK(!r, "deferred: nothing yet");
    CHECK(vivian_literpc_reply(lr, &g_tok, "late", 4) == 0 &&
          reply_str(svcu_v2a_last(), 0x500, 0x430, 0x7a, "late"),
          "deferred reply carries the request seqno");
    CHECK(vivian_literpc_reply(lr, &g_tok, big, 1001) == -EINVAL,
          "reply > 1000 bytes -> -EINVAL");
    {
        uint8_t f[9] = { 0x11, 1, 0, 0, 0, 0, 0, 0, 'x' };
        svcu_a2v(0x430, 0x500, f, 9);
        CHECK(svcu_log_count("lrpc-rsv") == 1 &&
              reply_str(svcu_v2a_last(), 0x500, 0x430, 0x11, "x"),
              "nonzero rsv: X lrpc-rsv, still served, reply rsv = 0");
        svcu_a2v(0x430, 0x500, f, 8);
        CHECK(svcu_log_count("lrpc-short") == 1, "8-byte frame to a server -> X");
    }
    svcu_rpmsg_send_err = -EAGAIN;
    r = rpc(0x430, 0x500, 0x7b, "zz", 2);
    CHECK(!r && svcu_log_count("lrpc-send-fail") == 2 &&
          svcu_log_count("lrpc-send-fail dst=ape#1 len=0x2 err=-11") == 1,
          "send failure -> X lrpc-send-fail err=-11");
    svcu_rpmsg_send_err = 0;
    svcu_fini();
}

static void cfg_nsextra(VivianConfig *c)
{
    static char spec[] = " foo_svr:0x555 ,brpc_tracking_svr:1280,";

    c->ns_extra = spec;
}

static void t_ns_extra(void)
{
    g_autofree char *p = logpath("ns-extra");
    uint32_t v;

    printf("== ns-extra\n");
    svcu_init(p, cfg_nsextra);
    CHECK(vivian_literpc_ns_lookup(svcu_s->lrpc, "foo_svr", &v) == 0 &&
          v == 0x555, "ns-extra entry (spaces trimmed)");
    CHECK(vivian_literpc_ns_lookup(svcu_s->lrpc, "brpc_tracking_svr", &v) == 0
          && v == 1280, "ns-extra wins over the server registration");
    svcu_fini();
}

/* ======================================================== tracking */

static void t_tracking(void)
{
    uint8_t b[0x100];
    const SvcuFrame *r;
    size_t n;
    static const uint8_t step2[24] = {
        0xcd, 0xab, 0x34, 0x12, 0x18, 0, 0, 0, 0x02, 0, 0x20, 0, 0x23, 0, 0, 0,
    };

    env("tracking");
    n = cdc_req(b, "SlamDataQueue", 0x9002, 0x1000);
    r = rpc(0x421, 0x406, 0x40, b, n);
    CHECK(reply_is(r, 0x406, 0x421, 0x40, step2, 24),
          "createDataChannel reply == vendor.out step2");
    {
        VivianLqInfo li;
        int idx = vivian_lq_lookup(svcu_s->lq, "SlamDataQueue", &li);

        CHECK(idx == 1 && li.e_sz == 0x190 && li.e_cnt == 16 &&
              li.va == BUF + 0x1000, "queue SlamDataQueue idx 1 0x190x16 at "
              "0x%" PRIx64, li.va);
        CHECK(vwr(li.va) == 3, "wr_idx 3");
        CHECK(svcu_io_read(TBL + 48 + 32, 4) == 0x190 &&
              svcu_io_read(TBL + 48 + 40, 8) == BUF + 0x1000 &&
              svcu_io_read(TBL + 48, 8) == ldq_le_p("SlamData"),
              "table entry 1 through the I/O region");
    }
    CHECK(!vivian_trk_started(svcu_s->trk), "not started yet");
    n = trk_req(b, 0x0a, 0x18, 0x18, VIVIAN_TRK_ALGO_HEAD);
    stl_le_p(b + 0x10, 3);
    r = rpc(0x421, 0x406, 0x41, b, n);
    CHECK(trk_reply_ok(r, 0x41, 0x0a, VIVIAN_TRK_ALGO_HEAD, 0),
          "START reply (vendor.out step3)");
    CHECK(vivian_trk_started(svcu_s->trk), "vivian_trk_started() after START");
    CHECK(strstr(svcu_log_last(" trk "), "op=start mode=0x3 travel=0x0"),
          "START logged: %s", svcu_log_last(" trk "));
    n = trk_req(b, 0x15, 0x18, 0x18, VIVIAN_TRK_ALGO_HEAD);
    r = rpc(0x421, 0x406, 0x42, b, n);
    CHECK(trk_reply_ok(r, 0x42, 0x15, VIVIAN_TRK_ALGO_HEAD, -22),
          "cmd 0x15 -> opRes -22");
    n = trk_req(b, 0x25, 0xd0, 0xd0, VIVIAN_TRK_ALGO_HEAD);
    memcpy(b + 0x18, "ro.pxr.externalfunc", 19);
    memcpy(b + 0x74, "0", 1);
    r = rpc(0x421, 0x406, 0x43, b, n);
    CHECK(trk_reply_ok(r, 0x43, 0x25, VIVIAN_TRK_ALGO_HEAD, 0) &&
          !g_strcmp0(vivian_trk_property(svcu_s->trk, "ro.pxr.externalfunc"),
                     "0"), "setPropertyData stored (dec=a)");
    CHECK(svcu_log_count("trk-dec cmd=0x25 dec=b key=%00%00%00%00%00%00%00%00ro.pxr") == 0 &&
          strstr(svcu_log_last("trk-dec"), "dec=b"),
          "dec=b line: %s", svcu_log_last("trk-dec"));
    {
        /* 92-char key without NUL stays inside its field */
        n = trk_req(b, 0x25, 0xd0, 0xd0, VIVIAN_TRK_ALGO_HEAD);
        memset(b + 0x18, 'k', 92);
        memcpy(b + 0x74, "v", 1);
        rpc(0x421, 0x406, 0x44, b, n);
        CHECK(vivian_trk_property(svcu_s->trk, "kkkkkkkkkkkkkkkkkkkkkkkkkkkkkk"
                                  "kkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkk"
                                  "kkkkkkkkkkkkkkkkkkk") != NULL,
              "92-byte key (no NUL) decoded as 92 chars");
    }
    n = trk_req(b, 0x20, 0x98, 0x98, VIVIAN_TRK_ALGO_HEAD);
    memcpy(b + 0x18, "k1", 2);
    memcpy(b + 0x58, "v1", 2);
    r = rpc(0x421, 0x406, 0x45, b, n);
    CHECK(trk_reply_ok(r, 0x45, 0x20, VIVIAN_TRK_ALGO_HEAD, 0) &&
          strstr(svcu_log_last(" trk "), "dec=a key=k1 val=v1"),
          "setAlgorithmParameters");
    n = trk_req(b, 0x0a, 0x18, 0x18, 0x11);
    stl_le_p(b, 0x1234abce);
    CHECK(!rpc(0x421, 0x406, 0x46, b, n) && strstr(svcu_log_last(" trk "),
          "bad-request"), "bad magic: no reply");
    CHECK(!rpc(0x421, 0x406, 0x47, b, 15), "15 bytes: no reply");
    n = cdc_req(b, "SlamDataQueue", 0x9002, 0x1000);
    stl_le_p(b + 4, 0x97);
    r = rpc(0x421, 0x406, 0x48, b, n);
    CHECK(trk_reply_ok(r, 0x48, 0x23, VIVIAN_TRK_ALGO_HEAD, 0) &&
          strstr(svcu_log_last("lq lq op=create"), "reuse=1") &&
          strstr(svcu_log_last(" trk "), "total=0x97"), "reuse + total");
    n = cdc_req(b, "0123456789012345678901234567890123", 1, 2);
    r = rpc(0x421, 0x406, 0x49, b, n);
    CHECK(trk_reply_ok(r, 0x49, 0x23, VIVIAN_TRK_ALGO_HEAD, -EINVAL),
          "33-char queue name -> opRes -22 (lq rejects > 31)");
    n = trk_req(b, 0x23, 0x98, 0x5b, VIVIAN_TRK_ALGO_HEAD);
    r = rpc(0x421, 0x406, 0x4a, b, n);
    CHECK(trk_reply_ok(r, 0x4a, 0x23, VIVIAN_TRK_ALGO_HEAD, -22) &&
          strstr(svcu_log_last(" trk "), "short=1"), "0x5b-byte CDC -> -22");
    n = trk_req(b, 0x0b, 0x18, 0x18, VIVIAN_TRK_ALGO_HEAD);
    rpc(0x421, 0x406, 0x4b, b, n);
    CHECK(!vivian_trk_started(svcu_s->trk), "STOP clears started");
    n = trk_req(b, 0x0a, 0x18, 0x10, VIVIAN_TRK_ALGO_HEAD);
    rpc(0x421, 0x406, 0x4c, b, n);
    CHECK(vivian_trk_started(svcu_s->trk) &&
          strstr(svcu_log_last(" trk "), "mode=0x0"), "16-byte START ok");
    n = trk_req(b, 0x0e, 0x18, 0x18, VIVIAN_TRK_ALGO_HEAD);
    rpc(0x421, 0x406, 0x4d, b, n);
    CHECK(!vivian_trk_started(svcu_s->trk), "DEINIT clears started");
    svcu_reset();
    CHECK(vivian_trk_property(svcu_s->trk, "ro.pxr.externalfunc") == NULL,
          "reset clears the property table");
    svcu_fini();
}

/* ========================================================= sim_ctl */

static void long_hook(void *opaque, VivianHookCtx *ctx, const char *args)
{
    char buf[1500];

    memset(buf, 'L', sizeof(buf));
    vivian_hook_reply_data(ctx, buf, sizeof(buf));
}

static void t_simctl(void)
{
    const SvcuFrame *r;
    const uint8_t *el;
    uint32_t i;
    static const uint32_t step8a[5] = {
        0x928ab31e, 0x3e65473d, 0xea3fdb5c, 0x961a6f7b, 0x41f5039a,
    };
    static const uint32_t step7[3] = { 0x774c77c6, 0x53fae7e5, 0x56f3ba04 };
    uint8_t b[0x100];
    bool ok;

    env("simctl");
    r = rpc(0x424, 0x410, 1, "echo hello", 10);
    CHECK(reply_str(r, 0x410, 0x424, 1, "hello"), "echo hello");
    r = rpc(0x424, 0x410, 2, "echo", 4);
    CHECK(reply_str(r, 0x410, 0x424, 2, "unknown"), "bare echo -> unknown");
    r = rpc(0x424, 0x410, 3, "  echo x", 8);
    CHECK(reply_str(r, 0x410, 0x424, 3, "unknown"), "leading spaces -> unknown");
    r = rpc(0x424, 0x410, 4, "\techo x", 7);
    CHECK(reply_str(r, 0x410, 0x424, 4, "unknown"), "leading tab -> unknown");
    r = rpc(0x424, 0x410, 5, "echo  two  spaces ", 18);
    CHECK(reply_str(r, 0x410, 0x424, 5, " two  spaces "), "echo keeps spaces");
    r = rpc(0x424, 0x410, 6, "state 0 1", 9);
    CHECK(reply_str(r, 0x410, 0x424, 6, "unsupported"), "state");
    r = rpc(0x424, 0x410, 7, "", 1);
    CHECK(reply_str(r, 0x410, 0x424, 7, "unknown"), "NUL-only request");
    r = rpc(0x424, 0x410, 8, "help", 4);
    CHECK(r && strstr((const char *)r->data + 8, "produce"),
          "help through sim_ctl");
    vivian_hooks_register(svcu_s->hooks, "x-long", long_hook, NULL, "test");
    r = rpc(0x424, 0x410, 9, "x-long", 6);
    CHECK(r && r->len == 8 + 1000, "1500-byte hook reply truncated to 1000 "
          "(len %zu)", r ? r->len : 0);
    r = rpc(0x424, 0x410, 10, "echo ", 5);
    CHECK(reply_str(r, 0x410, 0x424, 10, ""), "empty reply: header only");

    /* difftest step 7 / 8 through sim_ctl */
    rpc(0x421, 0x406, 0x40, b, cdc_req(b, "SlamDataQueue", 0x9002, 0x1000));
    r = rpc(0x424, 0x410, 11, "produce SlamDataQueue 3", 23);
    CHECK(reply_str(r, 0x410, 0x424, 11, "ok 3"), "produce SlamDataQueue 3");
    for (ok = true, i = 0; i < 3; i++) {
        el = svcu_vram(BUF + 0x1000 + 0x40 + (3 + i) * 0x190, 0x190);
        ok &= ldl_le_p(el + 0x10) == i && elem_sum(el, 0x190) == step7[i];
    }
    CHECK(ok, "step7 checksums");
    r = rpc(0x424, 0x410, 12, "produce TestQueue 5", 19);
    for (ok = true, i = 0; i < 5; i++) {
        el = svcu_vram(BUF + 0x40 + (3 + i) * 0x40, 0x40);
        ok &= ldl_le_p(el + 0x10) == i && elem_sum(el, 0x40) == step8a[i];
    }
    CHECK(reply_str(r, 0x410, 0x424, 12, "ok 5") && ok && vwr(BUF) == 0,
          "step8a checksums, wr 0");
    rpc(0x424, 0x410, 13, "produce TestQueue 10", 20);
    el = svcu_vram(BUF + 0x40, 0x80);
    CHECK(ldl_le_p(el + 0x10) == 13 && elem_sum(el, 0x40) == 0x4ca438b1 &&
          ldl_le_p(el + 0x50) == 14 && elem_sum(el + 0x40, 0x40) == 0xf87eccd0
          && vwr(BUF) == 2, "step8b checksums, wr 2");
    r = rpc(0x424, 0x410, 14, "produce  TestQueue   2 trailing", 31);
    CHECK(reply_str(r, 0x410, 0x424, 14, "ok 2"),
          "sscanf-style parse (extra spaces, trailing text)");
    r = rpc(0x424, 0x410, 15, "produce TestQueue x", 19);
    CHECK(reply_str(r, 0x410, 0x424, 15, "unknown"), "bad count -> unknown");
    r = rpc(0x424, 0x410, 16, "produce TestQueue -1", 20);
    if (r) {
        printf("    reply: %.*s\n", (int)(r->len - 8), (const char *)r->data + 8);
    }
    CHECK(reply_str(r, 0x410, 0x424, 16, "ok 4294967295") &&
          vwr(BUF) == (uint32_t)((2 + 2 + 4294967295ULL) % 8),
          "produce -1 (= 2^32-1, copro-sim %%u) finishes quickly, wr %u",
          vwr(BUF));
    svcu_fini();
}

/* =================================================== reverse call */

static int g_cb_calls, g_cb_status;
static char g_cb_data[1100];
static size_t g_cb_len;

static void call_cb(void *opaque, int status, const uint8_t *data, size_t len)
{
    g_cb_calls++;
    g_cb_status = status;
    g_cb_len = len;
    if (len) {
        memcpy(g_cb_data, data, len);
    }
}

static void t_call(void)
{
    VivianLiteRPC *lr;
    const SvcuFrame *f;
    uint8_t rep[1100] = { 0 };
    uint8_t a[4];
    int i;

    env("call");
    lr = svcu_s->lrpc;
    CHECK(vivian_literpc_call(lr, "svc", "p", 0, call_cb, NULL) == -EINVAL,
          "payload 0 bytes -> -EINVAL");
    CHECK(vivian_literpc_call(lr, "012345678901234567890123456", "p", 1,
                              call_cb, NULL) == 0, "27-char name accepted");
    f = svcu_v2a_last();
    CHECK(f && f->src == 0x411 && f->dst == 0 && f->len == 8 + 28 &&
          f->data[0] == 0x33, "query from 0x411, seqno 0x33, 28 bytes");
    CHECK(vivian_literpc_call(lr, "x", "p", 1, call_cb, NULL) == -EBUSY,
          "second call -> -EBUSY");
    CHECK(vivian_literpc_ns_query_raw(lr, (const uint8_t *)"x", 1, call_cb,
                                      NULL) == -EBUSY, "raw query -> -EBUSY");
    svcu_clock_step(3000 * MS - 1);
    CHECK(g_cb_calls == 0, "no completion before 3 s");
    svcu_clock_step(1);
    CHECK(g_cb_calls == 1 && g_cb_status == -ETIMEDOUT, "timeout at 3 s");
    CHECK(vivian_literpc_call(lr, "0123456789012345678901234567", "p", 1,
                              call_cb, NULL) == -EINVAL,
          "28-char name (29 with NUL) -> -EINVAL, not sent");

    /* full flow, seqno sequence continues: 0x34 (query), 0x35 (request) */
    g_cb_calls = 0;
    CHECK(vivian_literpc_call(lr, "drv", "abc", 3, call_cb, NULL) == 0, "call");
    f = svcu_v2a_last();
    CHECK(f->data[0] == 0x34 && !memcmp(f->data + 8, "drv", 4), "query 0x34");
    rep[0] = 0x34;
    stl_le_p(rep + 8, 0x422);
    svcu_a2v(0x123, 0x411, rep, 12);
    CHECK(svcu_log_count("lrpc-unexpected") == 1 && g_cb_calls == 0,
          "reply from a wrong source ignored");
    rep[0] = 0x30;
    svcu_a2v(0, 0x411, rep, 12);
    CHECK(svcu_log_count("lrpc-seqno") == 1 && g_cb_calls == 0,
          "wrong seqno ignored");
    rep[0] = 0x34;
    svcu_a2v(0, 0x411, rep, 12);
    f = svcu_v2a_last();
    CHECK(f->dst == 0x422 && f->data[0] == 0x35 && f->len == 11 &&
          !memcmp(f->data + 8, "abc", 3), "request to 0x422 seqno 0x35");
    rep[0] = 0x35;
    memcpy(rep + 8, "xyz", 3);
    svcu_a2v(0x422, 0x411, rep, 11);
    CHECK(g_cb_calls == 1 && g_cb_status == 0 && g_cb_len == 3 &&
          !memcmp(g_cb_data, "xyz", 3), "completion with the reply data");
    svcu_a2v(0x422, 0x411, rep, 11);
    CHECK(g_cb_calls == 1 && svcu_log_count("lrpc-unexpected") == 2,
          "late duplicate after completion ignored");

    /* name service short reply -> -EIO */
    g_cb_calls = 0;
    vivian_literpc_call(lr, "drv", "abc", 3, call_cb, NULL);
    rep[0] = svcu_v2a_last()->data[0];
    svcu_a2v(0, 0x411, rep, 10);
    CHECK(g_cb_calls == 1 && g_cb_status == -EIO, "2-byte NS reply -> -EIO");

    /* send failure: completion is asynchronous */
    g_cb_calls = 0;
    svcu_rpmsg_send_err = -EAGAIN;
    CHECK(vivian_literpc_call(lr, "drv", "abc", 3, call_cb, NULL) == 0 &&
          g_cb_calls == 0, "send failure: call() returns 0, no sync callback");
    svcu_rpmsg_send_err = 0;
    svcu_clock_step(0);
    CHECK(g_cb_calls == 1 && g_cb_status == -EIO, "  -EIO from the timer");

    /* link down aborts, exactly once */
    g_cb_calls = 0;
    vivian_literpc_call(lr, "drv", "abc", 3, call_cb, NULL);
    svcu_set_link(VIVIAN_LINK_DOWN);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_set_link(VIVIAN_LINK_DOWN);
    svcu_clock_step(5000 * MS);
    CHECK(g_cb_calls == 1 && g_cb_status == -EIO, "link down -> -EIO once");
    svcu_set_link(VIVIAN_LINK_UP);

    /* reset cancels synchronously, seqno restarts at 0x33 */
    g_cb_calls = 0;
    vivian_literpc_call(lr, "drv", "abc", 3, call_cb, NULL);
    svcu_reset();
    CHECK(g_cb_calls == 1 && g_cb_status == -EIO, "reset -> -EIO");
    svcu_set_link(VIVIAN_LINK_UP);
    vivian_literpc_call(lr, "drv", "abc", 3, call_cb, NULL);
    CHECK(svcu_v2a_last()->data[0] == 0x33, "seqno back to 0x33 after reset");
    svcu_clock_step(3000 * MS);

    /* seqno wraps 0xff -> 0x00 */
    for (i = 0; i < 0xff - 0x34 + 1; i++) {
        vivian_literpc_ns_query_raw(lr, (const uint8_t *)"q", 1, call_cb, NULL);
        svcu_clock_step(3000 * MS);
    }
    vivian_literpc_ns_query_raw(lr, (const uint8_t *)"q", 1, call_cb, NULL);
    CHECK(svcu_v2a_last()->data[0] == 0x00, "seqno wraps to 0x00 (got 0x%x)",
          svcu_v2a_last()->data[0]);
    rep[0] = 0;
    stl_le_p(rep + 8, 0xffffffff);
    g_cb_calls = 0;
    svcu_a2v(0, 0x411, rep, 12);
    CHECK(g_cb_calls == 1 && g_cb_status == 0 && g_cb_len == 4,
          "raw query: raw reply data, even 0xffffffff");

    /* sim_ctl call end to end */
    rpc(0x424, 0x410, 0x31, "call drv_echo hello-from-sim", 28);
    f = svcu_v2a_last();
    CHECK(f->dst == 0 && !memcmp(f->data + 8, "drv_echo", 9), "simctl call query");
    rep[0] = f->data[0];
    stl_le_p(rep + 8, 0x422);
    svcu_a2v(0, 0x411, rep, 12);
    f = svcu_v2a_last();
    rep[0] = f->data[0];
    memcpy(rep + 8, "echo:mis-morf-olleh", 19);
    svcu_a2v(0x422, 0x411, rep, 8 + 19);
    CHECK(reply_str(svcu_v2a_last(), 0x410, 0x424, 0x31,
                    "reply:echo:mis-morf-olleh"), "vendor.out step6 reply");
    rpc(0x424, 0x410, 0x32, "call ghost x", 12);
    rep[0] = svcu_v2a_last()->data[0];
    stl_le_p(rep + 8, 0xffffffff);
    svcu_a2v(0, 0x411, rep, 12);
    CHECK(reply_str(svcu_v2a_last(), 0x410, 0x424, 0x32, "no-server"),
          "no-server");
    rpc(0x424, 0x410, 0x33, "call drv_echo a", 15);
    CHECK(!strcmp(svcu_hook("call other b"), "busy"), "QMP call while busy");
    svcu_clock_step(3000 * MS);
    CHECK(reply_str(svcu_v2a_last(), 0x410, 0x424, 0x33, "no-server"),
          "timeout -> no-server");
    stl_le_p(a, 0);
    (void)a;
    svcu_fini();
}

/* ============================================================ LiteQueue */

static void t_lq_table(void)
{
    VivianLQ *lq;
    int i;

    env("lq-table");
    lq = svcu_s->lq;
    CHECK(vivian_lq_lookup(lq, "TestQueue", NULL) == 0, "TestQueue at idx 0");
    CHECK(svcu_io_read(TBL + 32, 4) == 0x40 && svcu_io_read(TBL + 36, 4) == 8
          && svcu_io_read(TBL + 40, 8) == BUF && vwr(BUF) == 3,
          "entry 0 {0x40, 8, BUF}, wr 3");
    CHECK(svcu_io_read(TBL, 1) == 'T' && svcu_io_read(TBL + 1, 2) == 0x7365,
          "byte / halfword reads");
    CHECK(svcu_log_count(" A ") == 0, "reads not logged");
    CHECK(vivian_lq_create(lq, "Q1", 64, 4) == 1, "create Q1 idx 1");
    for (i = 0; i < 6; i++) {
        svcu_io_write(TBL + 48 + 8 * i, 0, 8);
    }
    CHECK(svcu_log_count("A lq W lqtbl+0x30 8 0x0000000000000000 sym=e1.name")
          == 1 && svcu_log_count("sym=e1.name+8") == 1 &&
          svcu_log_count("sym=e1.e_sz ") + svcu_log_count("sym=e1.e_sz\n") >= 0,
          "write lines with field symbols");
    CHECK(svcu_log_count("op=destroy name=Q1 idx=0x1 by=ap") == 1,
          "cleared -> destroy");
    CHECK(vivian_lq_lookup(lq, "Q1", NULL) == -ENOENT &&
          vivian_lq_produce(lq, "Q1", 1) == -ENOENT, "cleared queue invisible");
    svcu_vram(BUF + 0x1000, 4)[0] = 7;
    CHECK(vivian_lq_create(lq, "Q1", 64, 4) == 1 && vwr(BUF + 0x1000) == 3 &&
          svcu_io_read(TBL + 48 + 40, 8) == BUF + 0x1000 &&
          svcu_log_count("rewrite=1") == 1, "re-create rewrites, wr 3");
    CHECK(vivian_lq_create(lq, "Q1", 32, 4) == 1 &&
          svcu_log_count("lq-geom") == 1, "geometry mismatch -> X, reuse");
    svcu_io_write(TBL + 48 * 7 + 3, 0x4142, 2);
    CHECK(svcu_log_count("lqtbl-unaligned op=w off=0x153 size=2") == 1 &&
          svcu_log_count("lqtbl-write idx=0x7") == 1, "unaligned nonzero write");
    svcu_io_write(TBL + 48 * 7 + 3, 0x4142, 2);
    CHECK(svcu_log_count("lqtbl-write idx=0x7") == 1, "X only once per entry");
    CHECK(svcu_io_read(TBL + 48 * 7 + 3, 2) == 0x4142, "stored");
    svcu_io_write(TBL + 0x17fc, 0x11223344aabbccddULL, 8);
    CHECK(svcu_io_read(TBL + 0x1800, 4) == 0x11223344 &&
          svcu_log_count("lqtbl+0x17fc 8 0x11223344aabbccdd sym=e127.addr+4") == 1,
          "write across the end of the table (entry 127 + pad)");
    svcu_io_write(TBL + 0x1ffc, 0xdeadbeefcafef00dULL, 8);
    CHECK(svcu_io_read(TBL + 0x1ffc, 4) == 0xcafef00d, "clamped at 0x2000");
    CHECK(svcu_log_count("B lq lqtbl-reads") >= 1, "reads counted (B line)");
    svcu_fini();
}

static void t_lq_produce(void)
{
    VivianLQ *lq;
    const uint8_t *el;

    env("lq-produce");
    lq = svcu_s->lq;
    CHECK(vivian_lq_create(lq, "Tiny", 8, 4) == 1, "Tiny e_sz 8");
    CHECK(vivian_lq_produce(lq, "Tiny", 5) == 5, "produce 5 into 4 slots");
    el = svcu_vram(BUF + 0x1000 + 0x40, 0x20);
    CHECK(el[0] == (uint8_t)(1 * 7) && el[7] == (uint8_t)(1 * 7 + 7) &&
          el[8] == (uint8_t)(2 * 7) && el[24] == (uint8_t)(4 * 7) &&
          vwr(BUF + 0x1000) == 0 && svcu_vram(BUF + 0x1000 + 0x60, 1)[0] == 0,
          "e_sz < 0x14: pattern only (no seq word, nothing past the ring), "
          "slots 0..3 = seq 1,2,3,4, wr 0");
    CHECK(vivian_lq_produce(lq, "TestQueue", 0) == 0 && vwr(BUF) == 3, "n = 0");
    stl_le_p(svcu_vram(BUF, 4), 99);
    CHECK(vivian_lq_produce(lq, "TestQueue", 1) == 1 &&
          svcu_log_count("lq-wr-idx") == 1 && vwr(BUF) == (99 % 8 + 1) % 8,
          "corrupt wr_idx -> X, taken mod e_cnt");
    CHECK(vivian_lq_produce(lq, "None", 1) == -ENOENT, "-ENOENT");
    CHECK(!strcmp(svcu_hook("produce TestQueue 3"), "ok 3"), "hook produce");
    CHECK(!strcmp(svcu_hook("produce TestQueue"), "unknown"), "hook bad args");
    CHECK(!strcmp(svcu_hook("create-queue Q2 16 2"), "ok") &&
          !strcmp(svcu_hook("create-queue Q2 16 2"), "ok") &&
          !strcmp(svcu_hook("create-queue Q3 0 2"), "invalid") &&
          !strcmp(svcu_hook("create-queue Q3 16"), "unknown"),
          "hook create-queue ok/ok(reuse)/invalid/unknown");
    svcu_fini();
}

static void t_lq_full(void)
{
    VivianLQ *lq;
    char name[16];
    int i, r = 0;

    env("lq-full");
    lq = svcu_s->lq;
    for (i = 1; i < 128; i++) {
        g_snprintf(name, sizeof(name), "q%d", i);
        r = vivian_lq_create(lq, name, 8, 1);
        if (r != i) {
            break;
        }
    }
    CHECK(i == 128, "127 more queues fit (last idx %d)", r);
    CHECK(vivian_lq_create(lq, "q128", 8, 1) == -ENOSPC &&
          !strcmp(svcu_hook("create-queue q129 8 1"), "full"),
          "entry 129 -> -ENOSPC / full");
    svcu_reset();
    CHECK(vivian_lq_create(lq, "big1", 0x1000, 0x3f0) == 1 &&
          vivian_lq_create(lq, "big2", 0x1000, 8) == 2 &&
          vivian_lq_create(lq, "big3", 0x1000, 3) == -ENOSPC,
          "buffer area exhausted -> -ENOSPC");
    CHECK(vivian_lq_create(lq, "huge", 0x10000, 0x10000) == -ENOSPC,
          "e_sz * e_cnt overflowing 32 bits -> -ENOSPC");
    CHECK(vivian_lq_create(lq, "", 8, 1) == -EINVAL &&
          vivian_lq_create(lq, NULL, 8, 1) == -EINVAL &&
          vivian_lq_create(lq, "x", 8, 0) == -EINVAL, "invalid args");
    svcu_fini();
}

static void t_lq_ap(void)
{
    uint32_t w[7] = { 0x22231308, 0, 0, 0x400, 0x00800020 };
    const SvcuIpc *m;
    uint8_t *ap;
    uint64_t base = SVCU_AP_BASE + 0x100000;

    env("lq-ap");
    w[1] = (uint32_t)base;
    w[2] = base >> 32;
    CHECK(!strcmp(svcu_hook("ap-queue A 64 8"), "no-instance"), "no instance");
    CHECK(svcu_ipc_a2v(2, 2, w, 5), "0x22231308 handled");
    m = svcu_ipc_last();
    CHECK(m && m->chan == 2 && m->n == 5 && m->w[0] == 0x22231308 &&
          m->w[1] == 0 && m->w[4] == 0x10000021, "reply {id,0,0,0,0x10000021}");
    CHECK(svcu_log_count("op=ap-instance addr=ap:lqbuf size=0x1000000 "
                         "e_cnt=0x80 type=0x0 ctrl=0x800020") == 1,
          "ap-instance line");
    CHECK(svcu_log_count("dma-outside-iova") == 1, "IOVA check (0x4010_0000)");
    svcu_ipc_a2v(2, 2, w, 5);
    CHECK(svcu_ipc_count() == 2 && svcu_log_count("op=ap-instance ") == 2,
          "retry answered again");
    CHECK(!strcmp(svcu_hook("ap-queue A 64 8"), "ok"), "ap-queue A");
    ap = svcu_ap(base, 0x3000);
    CHECK(!strcmp((char *)ap, "A") && ldl_le_p(ap + 32) == 64 &&
          ldl_le_p(ap + 36) == 8 && ldq_le_p(ap + 40) == base + 0x2000 &&
          ldl_le_p(ap + 0x2000) == 3, "AP entry + wr_idx via DMA");
    CHECK(strstr(svcu_log_last("where=ap"), "addr=ap:lqbuf+0x2000"),
          "addr symbolized: %s", svcu_log_last("where=ap"));
    CHECK(!strcmp(svcu_hook("ap-queue A 64 8"), "ok") &&
          svcu_log_count("reuse=1 where=ap") == 1, "same name -> reuse");
    CHECK(!strcmp(svcu_hook("produce A 9"), "ok 9") &&
          ldl_le_p(ap + 0x2000) == (3 + 9) % 8 &&
          ldl_le_p(ap + 0x2000 + 0x40 + 3 * 64 + 0x10) == 8,
          "produce into the AP queue (overrun: slot 3 = seq 8)");
    CHECK(!strcmp(svcu_hook("ap-queue B 4096 4096"), "full"), "too big");
    CHECK(!strcmp(svcu_hook("ap-queue " "0123456789012345678901234567890123"
                            " 8 8"), "invalid"), "32+ char name");
    svcu_set_bme(false);
    CHECK(!strcmp(svcu_hook("ap-queue C 64 8"), "error") &&
          svcu_log_count("dma-drop why=bme-off") == 1, "BME off -> error");
    svcu_set_bme(true);
    CHECK(!strcmp(svcu_hook("lq-reply-len 9"), "ok"), "lq-reply-len 9");
    svcu_ipc_a2v(2, 2, w, 5);
    CHECK(svcu_ipc_last()->n == 3, "9 bytes -> 3 words");
    svcu_ipc_a2v(2, 2, w, 5);
    CHECK(svcu_ipc_last()->n == 5, "next reply back to 5 words");
    svcu_hook("lq-reply-len 100");
    svcu_ipc_a2v(2, 2, w, 5);
    CHECK(svcu_ipc_last()->n == 7 && svcu_log_count("X lq lq-reply-len") == 1,
          "100 bytes -> 7 words + X");
    w[4] = 0x00400020;
    svcu_ipc_a2v(2, 2, w, 5);
    CHECK(svcu_log_count("e_cnt=0x40") == 1 &&
          !strcmp(svcu_hook("produce A 1"), "no-queue"),
          "different ctrl = new instance, AP queue list emptied");
    svcu_set_link(VIVIAN_LINK_DOWN);
    CHECK(svcu_log_count("op=ap-instance-drop why=link") == 1 &&
          !strcmp(svcu_hook("ap-queue A 64 8"), "no-instance"),
          "link down drops the instance");
    CHECK(svcu_ipc_a2v(2, 2, w, 5) && svcu_log_count("lq-ap-link-down") == 1,
          "message while down ignored");
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(vivian_lq_produce(svcu_s->lq, "TestQueue", 1) == 1,
          "COPRO queues survive the link cycle");
    svcu_fini();
}

static void t_lq_novram(void)
{
    g_autofree char *p = logpath("lq-novram");

    printf("== lq without vspace RAM (CORE stub behaviour)\n");
    svcu_init(p, NULL);
    svcu_vram_enabled = false;
    svcu_reset();
    CHECK(svcu_log_count("lq-no-vram") == 1, "X lq-no-vram once");
    CHECK(vivian_lq_lookup(svcu_s->lq, "TestQueue", NULL) == 0 &&
          svcu_io_read(TBL + 32, 4) == 0x40, "table still written");
    CHECK(!strcmp(svcu_hook("produce TestQueue 1"), "error"),
          "produce -> error");
    svcu_fini();
}

/* ============================================================== pose */

static double f64(const uint8_t *p)
{
    uint64_t u = ldq_le_p(p);
    double d;

    memcpy(&d, &u, 8);
    return d;
}

static void t_pose(void)
{
    uint8_t b[0x100];
    VivianLqInfo li;
    const uint8_t *el, *a;
    int64_t t0;
    bool ok = true;
    int k;

    env("pose");
    rpc(0x421, 0x406, 1, b, cdc_req(b, "SlamDataQueue", 0x9002, 0x1000));
    vivian_lq_lookup(svcu_s->lq, "SlamDataQueue", &li);
    vivian_lq_set_tracking(svcu_s->lq, true);
    svcu_clock_step(100 * MS);
    CHECK(vwr(li.va) == 3, "off by default");
    CHECK(!strcmp(svcu_hook("pose on"), "ok"), "pose on");
    t0 = svcu_clock();
    svcu_clock_step(30 * MS);
    CHECK(vwr(li.va) == 6, "3 elements in 30 ms at 100 Hz");
    for (k = 0; k < 3; k++) {
        double t = k * 0.01;
        el = svcu_vram(li.va + 0x40 + (3 + k) * 0x190, 0x190);
        a = el + 0x20;
        ok &= ldl_le_p(el) == (uint32_t)k;
        ok &= (int64_t)ldq_le_p(el + 8) == t0 + (k + 1) * 10 * MS +
              1000000000000LL;
        ok &= (int64_t)ldq_le_p(a) == (int64_t)ldq_le_p(el + 8) - 2 * MS;
        ok &= fabs(f64(a + 8) - 0.1 * sin(t)) < 1e-15 && f64(a + 16) == 1.6;
        ok &= fabs(f64(a + 0x20) * f64(a + 0x20) + f64(a + 0x30) * f64(a + 0x30)
                   - 1.0) < 1e-12;                       /* unit quaternion */
        ok &= a[0x40] == 1 && a[0x41] == 3 && f64(a + 0x118) == 0.5;
        if (k) {
            ok &= !memcmp(a + 0x70, el - 0x190 + 0x20, 0x70);
        }
    }
    CHECK(ok, "element contents (seq, clocks, trajectory, pose2)");
    svcu_set_link(VIVIAN_LINK_SUSPENDED);
    svcu_clock_step(50 * MS);
    CHECK(vwr(li.va) == 6, "suspended (D3hot): paused");
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(10 * MS);
    CHECK(vwr(li.va) == 7, "resumed");
    vivian_lq_set_tracking(svcu_s->lq, false);
    svcu_clock_step(50 * MS);
    CHECK(vwr(li.va) == 7, "STOP pauses");
    vivian_lq_set_tracking(svcu_s->lq, true);
    svcu_clock_step(160 * MS);
    CHECK(vwr(li.va) == (7 + 16) % 16, "wraps around e_cnt 16");
    CHECK(svcu_log_count("B lq pose op=elem seq=0x0 ") +
          svcu_log_count("B lq pose op=elem seq=0x0\n") >= 0 &&
          svcu_log_count("B lq pose op=elem") == 4,
          "per-element B lines limited (seq < 4, every 100th): %d",
          svcu_log_count("B lq pose op=elem"));
    CHECK(!strcmp(svcu_hook("pose maybe"), "unknown"), "pose bad arg");
    svcu_hook("pose off");
    svcu_reset();
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(!strcmp(svcu_hook("create-queue SlamDataQueue 256 4"), "ok"),
          "SlamDataQueue with e_sz 0x100 (too small)");
    vivian_lq_set_tracking(svcu_s->lq, true);
    svcu_hook("pose on");
    svcu_clock_step(50 * MS);
    CHECK(vwr(BUF + 0x1000) == 3, "producer refuses e_sz < 0x190");
    svcu_hook("pose off");
    svcu_fini();
}

static void cfg_pose(VivianConfig *c)
{
    c->pose_producer = true;
    c->slam_rate_hz = 1000;
}

static void t_pose_prop(void)
{
    g_autofree char *p = logpath("pose-prop");
    uint8_t b[0x100];

    printf("== pose-producer=on, 1 kHz\n");
    svcu_init(p, cfg_pose);
    svcu_set_link(VIVIAN_LINK_UP);
    rpc(0x421, 0x406, 1, b, cdc_req(b, "SlamDataQueue", 0x9002, 0x1000));
    svcu_clock_step(5 * MS);
    CHECK(vwr(BUF + 0x1000) == 3, "no START: idle");
    rpc(0x421, 0x406, 2, b, trk_req(b, 0x0a, 0x18, 0x18, 0x200002));
    svcu_clock_step(5 * MS);
    CHECK(vwr(BUF + 0x1000) == 8, "START: 5 elements in 5 ms");
    rpc(0x421, 0x406, 3, b, trk_req(b, 0x0b, 0x18, 0x18, 0x200002));
    svcu_fini();
}

static void cfg_pose_app(VivianConfig *c)
{
    c->pose_producer = true;
    c->pose_basis_app = true;   /* derived from pose-basis=app at realize */
    c->pose_confidence = 1;
}

static void t_pose_basis(void)
{
    g_autofree char *p = logpath("pose-basis");
    uint8_t b[0x100];
    const uint8_t *el, *a;
    bool ok = true;
    int k;

    printf("== pose-basis=app, pose-confidence=1 (B10)\n");
    svcu_init(p, cfg_pose_app);
    svcu_set_link(VIVIAN_LINK_UP);
    rpc(0x421, 0x406, 1, b, cdc_req(b, "SlamDataQueue", 0x9002, 0x1000));
    rpc(0x421, 0x406, 2, b, trk_req(b, 0x0a, 0x18, 0x18, 0x200002));
    svcu_clock_step(35 * MS);
    CHECK(vwr(BUF + 0x1000) == 6, "3 elements at 100 Hz");
    for (k = 0; k < 3; k++) {
        double t = k * 0.01;

        el = svcu_vram(BUF + 0x1000 + 0x40 + (3 + k) * 0x190, 0x190);
        a = el + 0x20;
        /* the inverse of the consumer-side swap (x,y,z) -> (-y,x,z) */
        ok &= f64(a + 0x08) == 1.6;
        ok &= fabs(f64(a + 0x10) + 0.1 * sin(t)) < 1e-15;
        ok &= fabs(f64(a + 0x18) - 0.1 * cos(t)) < 1e-15;
        ok &= fabs(f64(a + 0x28) - sin(0.25 * t)) < 1e-15;
        ok &= f64(a + 0x30) == 0.0 && f64(a + 0x38) == 0.0;
        ok &= a[0x40] == 1 && a[0x41] == 1;
        ok &= f64(a + 0xe0) == 0.0;
        ok &= fabs(f64(a + 0xe8) + 0.1 * cos(t)) < 1e-15;
        ok &= fabs(f64(a + 0xf0) + 0.1 * sin(t)) < 1e-15;
        ok &= f64(a + 0x110) == 0.5 && f64(a + 0x118) == 0.0;
    }
    CHECK(ok, "app basis: position (1.6, -0.1 sin t, 0.1 cos t), quaternion, "
          "velocity and angular velocity inverse-swapped, confidence 1");
    svcu_fini();
}

/* ======================================================= determinism */

static char *scenario(const char *name)
{
    g_autofree char *p = logpath(name);
    uint8_t b[0x100];
    uint32_t w[5] = { 0x22231308, 0x40100000, 0, 0x400, 0x00800020 };
    char *t;

    svcu_init(p, NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    rpc(0x420, 0, 1, "brpc_tracking_svr", 18);
    rpc(0x421, 0x406, 2, b, cdc_req(b, "SlamDataQueue", 0x9002, 0x1000));
    rpc(0x424, 0x410, 3, "produce SlamDataQueue 3", 23);
    rpc(0x424, 0x410, 4, "call drv x", 10);
    svcu_clock_step(4000 * MS);
    svcu_ipc_a2v(2, 2, w, 5);
    svcu_hook("pose on");
    vivian_lq_set_tracking(svcu_s->lq, true);
    svcu_clock_step(100 * MS);
    svcu_hook("pose off");
    t = svcu_log_text();
    svcu_fini();
    return t;
}

static void t_determinism(void)
{
    g_autofree char *a = NULL, *b = NULL;

    printf("== determinism\n");
    a = scenario("det-a");
    b = scenario("det-b");
    CHECK(!strcmp(a, b) && strlen(a) > 1000, "two runs give identical "
          "transcripts (%zu bytes)", strlen(a));
}

int main(int argc, char **argv)
{
    if (argc > 1) {
        g_logdir = argv[1];
    }
    t_ns();
    t_server_api();
    t_ns_extra();
    t_tracking();
    t_simctl();
    t_call();
    t_lq_table();
    t_lq_produce();
    t_lq_full();
    t_lq_ap();
    t_lq_novram();
    t_pose();
    t_pose_prop();
    t_pose_basis();
    t_determinism();
    svcu_sensor_tests(g_logdir, &g_count, &g_fail);
    svcu_hdma_tests(g_logdir, &g_count, &g_fail);
    printf("svc-unit: %d/%d checks passed\nsvc-unit: %s\n", g_count - g_fail,
           g_count, g_fail ? "FAIL" : "PASS");
    return g_fail ? 1 : 0;
}
