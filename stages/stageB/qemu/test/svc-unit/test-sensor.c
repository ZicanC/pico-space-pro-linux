/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * svc-unit: host unit tests of vivian-svc-sensor.c (sensor_vivian_svr) with
 * the mocks of mock-env.c. Specification: docs/b8-sensor-spec.md sections 2
 * (wire format, queues) and 4 (synthetic data, hooks, faults); expected
 * bytes are computed here from the formulas of 4.2 / 4.3, independently of
 * the model code.
 */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "svcu.h"
#include "vivian-vspace.h"
#include "vivian-literpc.h"
#include "vivian-lq.h"
#include "vivian-svc-sensor.h"

static int *g_count, *g_fail;
static const char *g_logdir;

#define CHECK(cond, ...) do {                                   \
        bool ok_ = (cond);                                      \
        (*g_count)++;                                           \
        if (!ok_) {                                             \
            (*g_fail)++;                                        \
        }                                                       \
        printf("  %s  ", ok_ ? "PASS" : "FAIL");                \
        printf(__VA_ARGS__);                                    \
        printf("\n");                                           \
    } while (0)

#define SVC 0x412
#define AP1 0x400
#define AP2 0x401
#define IMU VIVIAN_SNS_IMU_VA
#define TBL VIVIAN_V_LQ_TABLE
#define TS0 1000000000000ULL

static uint8_t g_seq = 0x10;

static void env(const char *name, void (*cfg)(VivianConfig *c))
{
    g_autofree char *p = g_strdup_printf("%s/svcu-%s.transcript", g_logdir,
                                         name);

    printf("== %s\n", name);
    svcu_init(p, cfg);
    svcu_set_link(VIVIAN_LINK_UP);
}

/* one request; reply payload (after the 8-byte LiteRPC header) or NULL */
static const uint8_t *rpc(uint32_t src, const void *data, size_t len,
                          size_t *rlen)
{
    uint8_t f[1100] = { 0 };
    unsigned before = svcu_v2a_count();
    const SvcuFrame *r;

    f[0] = ++g_seq;
    memcpy(f + 8, data, len);
    svcu_a2v(src, SVC, f, 8 + len);
    if (svcu_v2a_count() == before) {
        return NULL;
    }
    r = svcu_v2a_last();
    if (r->src != SVC || r->dst != src || r->len < 8 || r->data[0] != g_seq) {
        return NULL;
    }
    *rlen = r->len - 8;
    return r->data + 8;
}

static void hdr(uint8_t *b, uint32_t total, uint32_t cmd)
{
    stl_le_p(b, 0x1234abcd);
    stl_le_p(b + 4, total);
    stl_le_p(b + 8, 0x00100004);
    stl_le_p(b + 12, cmd);
}

static const uint8_t *do_open(uint32_t src, bool flick, size_t *rlen)
{
    uint8_t b[0x60] = { 0 };

    hdr(b, 0x60, 1);
    stl_le_p(b + 0x10, 128);
    stl_le_p(b + 0x14, flick);
    strcpy((char *)b + 0x18, "sensor_vivian_svr");
    strcpy((char *)b + 0x38, "sensor_vivian_svr");
    stl_le_p(b + 0x58, flick ? 0x1380 : 0xc0);
    b[0x5c] = flick;
    b[0x5d] = flick;
    return rpc(src, b, sizeof(b), rlen);
}

static int32_t do_config(uint32_t src, uint32_t chl, uint32_t type,
                         uint32_t client, uint64_t rate, uint32_t p0,
                         uint32_t p1, uint32_t p2, uint32_t p3)
{
    uint8_t b[0x38] = { 0 };
    const uint8_t *r;
    size_t rlen = 0;

    hdr(b, 0x38, 2);
    stl_le_p(b + 0x10, chl);
    stl_le_p(b + 0x14, type);
    stl_le_p(b + 0x18, client);
    stq_le_p(b + 0x20, rate);
    stl_le_p(b + 0x28, p0);
    stl_le_p(b + 0x2c, p1);
    stl_le_p(b + 0x30, p2);
    stl_le_p(b + 0x34, p3);
    r = rpc(src, b, sizeof(b), &rlen);
    if (!r || rlen != 0x18 || ldl_le_p(r) != 0x1234abcd ||
        ldl_le_p(r + 4) != 0x18 || ldl_le_p(r + 8) != 0x00100004) {
        return -999;
    }
    return ldl_le_p(r + 12);
}

static int32_t do_close(uint32_t src, uint32_t chl, bool flick,
                        uint32_t client)
{
    uint8_t b[0x20] = { 0 };
    const uint8_t *r;
    size_t rlen = 0;

    hdr(b, 0x20, 3);
    stl_le_p(b + 0x10, chl);
    stl_le_p(b + 0x14, flick);
    stl_le_p(b + 0x18, client);
    r = rpc(src, b, sizeof(b), &rlen);
    return r && rlen == 0x18 ? ldl_le_p(r + 12) : -999;
}

static bool open_ok(const uint8_t *r, size_t rlen, uint32_t chl,
                    uint32_t client, const char *q)
{
    uint8_t name[32] = { 0 };

    memcpy(name, q, strlen(q));
    return r && rlen == 0x40 && ldl_le_p(r) == 0x1234abcd &&
           ldl_le_p(r + 4) == 0x40 && ldl_le_p(r + 8) == 0x00100004 &&
           ldl_le_p(r + 12) == 0 && ldl_le_p(r + 0x10) == chl &&
           ldl_le_p(r + 0x14) == 0 && ldl_le_p(r + 0x18) == client &&
           !memcmp(r + 0x1c, name, 32) && ldl_le_p(r + 0x3c) == 0;
}

static void f32(uint8_t *p, float v)
{
    memcpy(p, &v, 4);           /* host is little-endian */
}

/* expected 192-byte image of an imu_raw_q element (spec 4.2 / 4.3) */
static void expect_imu(uint8_t *e, unsigned t, uint64_t n, uint64_t ts,
                       const uint32_t *p)
{
    int64_t k = n;
    unsigned i;

    memset(e, 0, 192);
    stl_le_p(e, 1);
    stl_le_p(e + 8, t);
    stq_le_p(e + 0x10, ts);
    switch (t) {
    case 1:
        f32(e + 0x18, ((int)(n % 64) - 32) * 0.25f);
        f32(e + 0x1c, 9.75f);
        f32(e + 0x20, -0.5f * (n % 8));
        f32(e + 0x24, 25 + 0.125f * (n % 16));
        stq_le_p(e + 0x30, n + 1);
        break;
    case 2:
        f32(e + 0x18, ((int)(n % 128) - 64) * 0.015625f);
        f32(e + 0x1c, ((int)(3 * n % 128) - 64) * 0.0078125f);
        f32(e + 0x20, 0.5f);
        f32(e + 0x24, 25 + 0.125f * (n % 16));
        stq_le_p(e + 0x30, n + 1);
        break;
    case 3:
        f32(e + 0x18, 20 + 0.5f * (n % 32));
        f32(e + 0x1c, -10 - 0.25f * (n % 16));
        f32(e + 0x20, 40);
        stq_le_p(e + 0x30, n + 1);
        break;
    case 6:
        k = n / 2;
        e[0x18] = 1 + n % 2;
        stw_le_p(e + 0x19, (uint16_t)(3 * k % 2001 - 1000));
        stw_le_p(e + 0x1b, (uint16_t)(-(k % 501)));
        stw_le_p(e + 0x1d, 250);
        stw_le_p(e + 0x1f, (uint16_t)(k % 257 - 128));
        stw_le_p(e + 0x21, 2048);
        stw_le_p(e + 0x23, (uint16_t)(-(5 * k % 1001)));
        stw_le_p(e + 0x25, k % 64);
        e[0x27] = k;
        e[0x28] = k + 1;
        stq_le_p(e + 0x2a, ts - 500000);
        break;
    case 10:
        e[0x18] = 1;
        stw_le_p(e + 0x19, (uint16_t)(7 * k % 2001 - 1000));
        stw_le_p(e + 0x1b, k % 301);
        stw_le_p(e + 0x1d, (uint16_t)-125);
        stw_le_p(e + 0x1f, (uint16_t)(-(k % 129)));
        stw_le_p(e + 0x21, (uint16_t)(k % 65 - 32));
        stw_le_p(e + 0x23, 2048);
        stw_le_p(e + 0x25, k % 64);
        e[0x27] = k;
        e[0x28] = k + 1;
        stq_le_p(e + 0x2a, ts - 500000);
        break;
    case 7:
        e[0x18] = 1;
        e[0x1a] = n + 1;
        stq_le_p(e + 0x1c, ts - 500000);
        stw_le_p(e + 0x28, (uint16_t)(3 * k % 2001 - 1000));
        stw_le_p(e + 0x2a, (uint16_t)(-(k % 501)));
        stw_le_p(e + 0x2c, 250);
        stw_le_p(e + 0x2e, (uint16_t)(k % 257 - 128));
        stw_le_p(e + 0x30, 2048);
        stw_le_p(e + 0x32, (uint16_t)(-(5 * k % 1001)));
        stw_le_p(e + 0x34, 32768 + k % 512);
        stw_le_p(e + 0x36, 32768 - k % 256);
        stw_le_p(e + 0x38, 33000);
        stw_le_p(e + 0x3a, k % 64);
        break;
    case 8:
        e[0x18] = 1;
        e[0x28] = n;
        e[0x29] = n >> 8;
        break;
    case 9:
    case 15:
        e[0x18] = 1;
        e[0x19] = n;
        e[0x1a] = n >> 8;
        stq_le_p(e + 0x1c, ts);
        break;
    case 11:
        stw_le_p(e + 0x18, p[1]);
        stw_le_p(e + 0x1a, p[1] >> 16);
        stw_le_p(e + 0x1c, p[2]);
        for (i = 0; i < 13; i++) {
            stw_le_p(e + 0x30 + 2 * i, 1000 * (i + 1) + n);
        }
        break;
    case 12:
        stl_le_p(e + 0x0c, 10);
        for (i = 0; i < 10; i++) {
            stw_le_p(e + 0x18 + 10 * i, 2048 + 37 * (10 * n + i) % 1024);
            stw_le_p(e + 0x1a + 10 * i, p[0]);
            stw_le_p(e + 0x1c + 10 * i, p[0] >> 16);
        }
        break;
    }
}

static const uint8_t *imu_slot(unsigned slot)
{
    return svcu_vram(IMU + 0x40 + 192 * (uint64_t)(slot % 128), 192);
}

static uint32_t imu_wr(void)
{
    return ldl_le_p(svcu_vram(IMU, 4));
}

/* COPRO table entry idx, read like the AP does (8-byte reads) */
static uint8_t *tbl_entry(unsigned idx)
{
    static uint8_t e[48];
    unsigned i;

    for (i = 0; i < 48; i += 8) {
        stq_le_p(e + i, svcu_io_read(TBL + 48 * idx + i, 8));
    }
    return e;
}

static void t_passive(void)
{
    g_autofree char *text = NULL;
    uint8_t name[18] = "sensor_vivian_svr";
    uint8_t f[64] = { 0x21 };
    uint32_t a = 0;

    env("sns-passive", NULL);
    text = svcu_log_text();
    CHECK(!strstr(text, "sns") && !strstr(text, "imu_raw_q"),
          "no sensor line in the transcript after realize + reset + link up");
    CHECK(vivian_literpc_ns_lookup(svcu_s->lrpc, "sensor_vivian_svr", &a) == 0
          && a == SVC, "name table: sensor_vivian_svr -> 0x412");
    memcpy(f + 8, name, 18);
    svcu_a2v(AP1, 0, f, 8 + 18);
    CHECK(svcu_v2a_last() && ldl_le_p(svcu_v2a_last()->data + 8) == SVC,
          "name service answers 0x412");
    CHECK(ldq_le_p(tbl_entry(1)) == 0,
          "COPRO table entry 1 empty (no queue before the first OPEN)");
    CHECK(!strcmp(svcu_hook("sensor-emit 1 1"), "not-enabled 1"),
          "sensor-emit before any client -> not-enabled 1");
    CHECK(strstr(svcu_hook("sensor-state"), "run=step clients=0") != NULL,
          "sensor-state: %s", svcu_hook_last());
    CHECK(vivian_sns_clients(svcu_s->sns) == 0, "no clients");
    svcu_fini();
}

static void t_rpc(void)
{
    const uint8_t *r;
    size_t rlen = 0;
    uint8_t b[0x60] = { 0 };
    uint8_t *e;

    env("sns-rpc", NULL);
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q"),
          "OPEN: 0x40 bytes, result 0, chl 1, client 1, name imu_raw_q + NUL "
          "padding");
    e = tbl_entry(1);
    CHECK(!strcmp((char *)e, "imu_raw_q") && ldl_le_p(e + 32) == 0xc0 &&
          ldl_le_p(e + 36) == 128 && ldq_le_p(e + 40) == IMU,
          "COPRO table entry 1 = {imu_raw_q, 0xc0, 128, V:0x20400000}");
    CHECK(imu_wr() == 3, "imu_raw_q wr_idx = 3 (model convention)");
    CHECK(svcu_log_count("lq op=create name=imu_raw_q idx=0x1 e_sz=0xc0 "
                         "e_cnt=0x80 addr=0x20400000 wr=0x3 ext=1") == 1,
          "S lq lq op=create ... ext=1 logged");
    CHECK(svcu_log_count("sns op=open len=0x60 elem_cnt=0x80 is_ap=0x0 "
                         "inst=sensor_vivian_svr lq=sensor_vivian_svr "
                         "e_sz=0xc0 is_ddr=0x0 is_flick=0x0 chl=0x1 "
                         "client=0x1 q=imu_raw_q res=0") == 1,
          "S rpmsg.v0x412 sns op=open line: %s", svcu_log_last("op=open"));

    r = do_open(AP2, true, &rlen);
    CHECK(open_ok(r, rlen, 2, 2, "flick_data_q"),
          "OPEN is_flick: chl 2, client 2, name flick_data_q");
    e = tbl_entry(2);
    CHECK(!strcmp((char *)e, "flick_data_q") && ldl_le_p(e + 32) == 0x1380 &&
          ldl_le_p(e + 36) == 128 && ldq_le_p(e + 40) == VIVIAN_V_LQ_BUF +
          0x1000, "COPRO table entry 2 = {flick_data_q, 0x1380, 128, queue "
          "area}");

    CHECK(do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0,
          "CONFIG type 1 @ 1000 Hz -> 0");
    CHECK(svcu_log_count("sns op=config len=0x38 chl=0x1 type=0x1 client=0x1 "
                         "rate=0xfa000 p=[0x0,0x0,0x0,0x0] res=0") == 1,
          "config line: %s", svcu_log_last("op=config"));
    CHECK(do_config(AP1, 1, 1, 9, 0xfa000, 0, 0, 0, 0) == -1,
          "CONFIG unknown client_id -> -1");
    CHECK(do_config(AP1, 1, 16, 1, 0xfa000, 0, 0, 0, 0) == -1,
          "CONFIG type 16 -> -1");
    CHECK(do_config(AP1, 1, 0xffffffff, 1, 5, 0, 0, 0, 0) == -1,
          "CONFIG type 0xffffffff with rate != 0 -> -1");
    CHECK(do_config(AP1, 77, 2, 1, 0x7d000, 0, 0, 0, 0) == 0,
          "CONFIG with a wrong chl_id is accepted (looked up by client_id)");
    CHECK(!strcmp(svcu_hook("sensor-emit 1,2 1"), "ok 2"), "types 1, 2 on");
    CHECK(do_config(AP1, 1, 0xffffffff, 1, 0, 0, 0, 0, 0) == 0,
          "CONFIG all-off -> 0");
    CHECK(!strcmp(svcu_hook("sensor-emit 1 1"), "not-enabled 1") &&
          !strcmp(svcu_hook("sensor-emit 2 1"), "not-enabled 2"),
          "all-off disabled types 1 and 2");

    hdr(b, 0x18, 9);
    r = rpc(AP1, b, 0x18, &rlen);
    CHECK(r && rlen == 0x18 && (int32_t)ldl_le_p(r + 12) == -1 &&
          svcu_log_count("sns op=unhandled cmd=0x9") == 1,
          "unknown command 9 -> 0x18 bytes, result -1");
    hdr(b, 0x60, 1);
    stl_le_p(b, 0xdeadbeef);
    r = rpc(AP1, b, 0x60, &rlen);
    CHECK(r && rlen == 0x18 && (int32_t)ldl_le_p(r + 12) == -1 &&
          svcu_log_count("X rpmsg.v0x412 sns-bad-request") == 1 &&
          strstr(svcu_log_last("sns-bad-request"), "why=header"),
          "bad magic -> 0x18 bytes, result -1, X line");
    hdr(b, 0x60, 1);
    stl_le_p(b + 8, 0x00100005);
    r = rpc(AP1, b, 0x60, &rlen);
    CHECK(r && rlen == 0x18 && (int32_t)ldl_le_p(r + 12) == -1,
          "bad word +0x08 -> result -1");
    hdr(b, 0x30, 2);
    r = rpc(AP1, b, 0x30, &rlen);
    CHECK(r && rlen == 0x18 && (int32_t)ldl_le_p(r + 12) == -1 &&
          strstr(svcu_log_last("sns-bad-request"), "why=short"),
          "CONFIG shorter than 0x38 -> result -1 (why=short)");
    CHECK(vivian_sns_clients(svcu_s->sns) == 2, "still two clients");

    CHECK(do_close(AP1, 1, false, 5) == -1, "CLOSE unknown client -> -1");
    CHECK(do_close(AP1, 1, false, 1) == 0, "CLOSE client 1 -> 0");
    CHECK(do_close(AP1, 1, false, 1) == -1, "CLOSE again -> -1");
    CHECK(do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == -1,
          "CONFIG after CLOSE -> -1");
    e = tbl_entry(1);
    CHECK(!strcmp((char *)e, "imu_raw_q"), "CLOSE keeps the queue entry");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q") &&
          svcu_log_count("op=create name=imu_raw_q idx=0x1 e_sz=0xc0 "
                         "e_cnt=0x80 addr=0x20400000 reuse=1 ext=1") == 1,
          "re-OPEN: slot 0 again (client 1), queue reused");
    CHECK(do_close(AP2, 2, true, 2) == 0 && do_close(AP1, 1, false, 1) == 0,
          "both closed");
    svcu_fini();
}

static void t_slots(void)
{
    const uint8_t *r;
    size_t rlen = 0;
    unsigned i, ok = 0;

    env("sns-slots", NULL);
    for (i = 0; i < 32; i++) {
        r = do_open(AP1, false, &rlen);
        ok += open_ok(r, rlen, 1, i + 1, "imu_raw_q");
    }
    CHECK(ok == 32, "32 clients: client_id 1..32 (%u)", ok);
    r = do_open(AP1, false, &rlen);
    CHECK(r && rlen == 0x40 && (int32_t)ldl_le_p(r + 12) == -1 &&
          r[0x1c] == 0 && ldl_le_p(r + 0x18) == 0,
          "33rd OPEN -> 0x40 bytes, result -1, empty name");
    CHECK(do_close(AP1, 1, false, 7) == 0, "close client 7");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 7, "imu_raw_q"), "lowest free slot reused (7)");
    svcu_fini();
}

static void t_data(void)
{
    static const unsigned all[] = { 1, 2, 3, 6, 7, 8, 9, 10, 11, 12, 15 };
    static const uint32_t p11[4] = { 0, 512 | 77u << 16, 35970, 0 };
    static const uint32_t p12[4] = { 512 | 500u << 16, 0, 0, 0 };
    static const uint32_t pz[4] = { 0 };
    uint8_t want[192];
    const uint8_t *r;
    size_t rlen = 0;
    unsigned i, k, bad = 0, slot;
    uint64_t ts;

    env("sns-data", NULL);
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q"), "OPEN");
    for (i = 0; i < G_N_ELEMENTS(all); i++) {
        const uint32_t *p = all[i] == 11 ? p11 : all[i] == 12 ? p12 : pz;

        bad += do_config(AP1, 1, all[i], 1, 0xfa000, p[0], p[1], p[2],
                         p[3]) != 0;
    }
    CHECK(!bad, "11 types configured @ 1000 Hz");
    CHECK(!strcmp(svcu_hook("sensor-emit 1,2,3,6,7,8,9,10,11,12,15 5"),
                  "ok 55"), "sensor-emit 11 types x 5 rounds -> ok 55 (%s)",
          svcu_hook_last());
    CHECK(imu_wr() == 3 + 55, "wr_idx advanced by 55 (%u)", imu_wr());
    for (k = 0, bad = 0; k < 5; k++) {
        for (i = 0; i < G_N_ELEMENTS(all); i++) {
            const uint32_t *p = all[i] == 11 ? p11 : all[i] == 12 ? p12 : pz;

            expect_imu(want, all[i], k, TS0 + k * 1000000ULL, p);
            if (memcmp(imu_slot(3 + k * 11 + i), want, 192)) {
                bad++;
                printf("    mismatch type %u n %u\n", all[i], k);
            }
        }
    }
    CHECK(!bad, "55 elements byte-identical to the spec formulas (192 bytes "
          "each, 40 bytes of zero padding)");
    CHECK(svcu_log_count("S lq sns-emit type=") == 55 &&
          svcu_log_count("sns-emit type=0x1 n=0x0 q=imu_raw_q slot=0x3") == 1
          && svcu_log_count("sns-emit type=0xf n=0x4 q=imu_raw_q slot=0x39")
          == 1, "one S lq sns-emit line per event with n and slot");

    /* rate change: timestamp step follows the rate, n continues */
    CHECK(do_config(AP1, 1, 2, 1, 0x7d000, 0, 0, 0, 0) == 0,
          "type 2 -> 500 Hz");
    CHECK(!strcmp(svcu_hook("sensor-emit 2 3"), "ok 3"), "3 more of type 2");
    ts = TS0 + 5 * 1000000ULL;
    for (k = 0, bad = 0; k < 3; k++) {
        expect_imu(want, 2, 5 + k, ts + k * 2000000ULL, pz);
        bad += memcmp(imu_slot(58 + k), want, 192) != 0;
    }
    CHECK(!bad, "type 2 n = 5..7 with 2 000 000 ns steps");
    /* 270 Hz: P = floor(1024e9 / 0x43800) = 3703703 */
    CHECK(do_config(AP1, 1, 3, 1, 0x43800, 0, 0, 0, 0) == 0 &&
          !strcmp(svcu_hook("sensor-emit 3 2"), "ok 2"), "type 3 @ 270 Hz");
    expect_imu(want, 3, 6, TS0 + 5 * 1000000ULL + 3703703, pz);
    CHECK(!memcmp(imu_slot(62), want, 192), "270 Hz step = 3 703 703 ns");

    /* disable / enable keeps n */
    CHECK(do_config(AP1, 1, 1, 1, 0, 0, 0, 0, 0) == 0 &&
          !strcmp(svcu_hook("sensor-emit 1 1"), "not-enabled 1"),
          "rate 0 disables type 1");
    CHECK(do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0 &&
          !strcmp(svcu_hook("sensor-emit 1 1"), "ok 1"), "re-enabled");
    expect_imu(want, 1, 5, TS0 + 5 * 1000000ULL, pz);
    slot = (imu_wr() + 127) % 128;
    CHECK(!memcmp(imu_slot(slot), want, 192), "type 1 continues at n = 5");

    /* limits and parsing */
    CHECK(!strcmp(svcu_hook("sensor-emit 1 65"), "too-many"),
          "65 events for one queue -> too-many");
    CHECK(!strcmp(svcu_hook("sensor-emit 1,2 33"), "too-many"),
          "2 types x 33 -> too-many");
    CHECK(!strcmp(svcu_hook("sensor-emit 1,2 32"), "ok 64"), "2 x 32 -> ok");
    CHECK(!strcmp(svcu_hook("sensor-emit 1,x 1"), "unknown") &&
          !strcmp(svcu_hook("sensor-emit 16 1"), "unknown") &&
          !strcmp(svcu_hook("sensor-emit 1"), "unknown") &&
          !strcmp(svcu_hook("sensor-burst 1"), "unknown"), "bad arguments");
    CHECK(!strcmp(svcu_hook("sensor-emit 13 1"), "not-enabled 13"),
          "type 13 not enabled");
    CHECK(do_config(AP1, 1, 13, 1, 0x2800, 0, 0, 0, 0) == 0 &&
          !strcmp(svcu_hook("sensor-emit 13 1"), "no-queue"),
          "type 13 enabled through the normal channel, no flick queue -> "
          "no-queue");

    /* burst: laps the 128-slot queue */
    {
        uint32_t wr0 = imu_wr();
        uint64_t n0 = 5 + 1 + 32;      /* type 1 samples so far */

        CHECK(!strcmp(svcu_hook("sensor-burst 1 200"), "ok 200"),
              "sensor-burst 1 200 -> ok 200");
        CHECK(imu_wr() == (wr0 + 200) % 128, "wr_idx = (wr + 200) mod 128");
        expect_imu(want, 1, n0 + 199, TS0 + (n0 + 199) * 1000000ULL, pz);
        CHECK(!memcmp(imu_slot((wr0 + 199) % 128), want, 192),
              "newest slot holds burst sample 199");
        expect_imu(want, 1, n0 + 72, TS0 + (n0 + 72) * 1000000ULL, pz);
        CHECK(!memcmp(imu_slot((wr0 + 72) % 128), want, 192),
              "oldest surviving slot holds burst sample 72");
        CHECK(!strcmp(svcu_hook("sensor-burst 1 1025"), "too-many"),
              "burst 1025 -> too-many");
    }
    CHECK(strstr(svcu_hook("sensor-state"), "type 1 en=1 rate=0xfa000 n=238")
          != NULL, "sensor-state lists type 1 n=238: %s", svcu_hook_last());

    /* a new session restarts n and ts */
    CHECK(do_close(AP1, 1, false, 1) == 0, "CLOSE");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q") &&
          do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0 &&
          !strcmp(svcu_hook("sensor-emit 1 1"), "ok 1"), "new session");
    expect_imu(want, 1, 0, TS0, pz);
    CHECK(!memcmp(imu_slot((imu_wr() + 127) % 128), want, 192),
          "n = 0 and ts = TS0 again after clients went 0 -> 1");
    svcu_fini();
}

static void expect_flick(uint8_t *e, unsigned t, uint64_t n, uint64_t ts)
{
    unsigned o;

    memset(e, 0, 4992);
    stl_le_p(e, 1);
    stl_le_p(e + 8, t);
    stq_le_p(e + 0x10, ts);
    if (t == 13) {
        stl_le_p(e + 0x18, 2700 + n % 3800);
        stl_le_p(e + 0x1c, n % 1000);
        f32(e + 0x1364, 0.25f);
        f32(e + 0x1368, 0.5f);
        f32(e + 0x136c, 0.75f);
    } else {
        stl_le_p(e + 0x18, n % 2);
        stl_le_p(e + 0x1c, 100 + 20 * (n % 2));
        f32(e + 0x20, 0.125f * (n % 8));
        stq_le_p(e + 0x28, ts - 1000000);
    }
    for (o = 0x30; o < 0x1364; o++) {
        e[o] = ((t == 13 ? 7 : 11) * o + n) & 0xff;
    }
}

static void cfg_flick_ap(VivianConfig *c)
{
    static char v[] = "ap";

    c->sensor_flick = v;           /* not owned by the mock */
}

static void t_flick(bool ap)
{
    g_autofree uint8_t *want = g_malloc(4992);
    uint64_t qva = VIVIAN_V_LQ_BUF + 0x1000, P = 1024000000000ULL / 0x2800;
    const uint8_t *r, *q;
    size_t rlen = 0;
    unsigned k, bad = 0;

    env(ap ? "sns-flick-ap" : "sns-flick", ap ? cfg_flick_ap : NULL);
    if (ap) {
        uint32_t w[5] = { 0x22231308, 0x40100000, 0, 0x400, 0x00800020 };

        r = do_open(AP1, true, &rlen);
        CHECK(r && rlen == 0x40 && (int32_t)ldl_le_p(r + 12) == -2 &&
              r[0x1c] == 0, "sensor-flick=ap without an AP instance: OPEN "
              "result -2, no name");
        CHECK(vivian_sns_clients(svcu_s->sns) == 0, "no client left behind");
        CHECK(svcu_ipc_a2v(2, 2, w, 5), "AP instance announced");
    }
    r = do_open(AP1, true, &rlen);
    CHECK(open_ok(r, rlen, 2, 1, "flick_data_q"), "OPEN is_flick");
    if (ap) {
        CHECK(svcu_log_count("op=create name=flick_data_q idx=0x0 "
                             "e_sz=0x1380 e_cnt=0x80") == 1 &&
              strstr(svcu_log_last("name=flick_data_q"), "where=ap"),
              "flick_data_q created in the AP instance");
        q = svcu_ap(0x40100000 + 0x2000, 0x9d000);
    } else {
        q = svcu_vram(qva, 0x9d000);
    }
    CHECK(do_config(AP1, 2, 13, 1, 0x2800, 0, 0x11, 0x22, 0) == 0 &&
          do_config(AP1, 2, 14, 1, 0x2800, 0x33, 0, 0, 0) == 0,
          "types 13, 14 @ 10 Hz");
    CHECK(!strcmp(svcu_hook("sensor-emit 13,14 10"), "ok 20"),
          "sensor-emit 13,14 10 -> ok 20");
    CHECK(ldl_le_p(q) == 3 + 20, "flick_data_q wr_idx = 23");
    for (k = 0; k < 20; k++) {
        expect_flick(want, k % 2 ? 14 : 13, k / 2, TS0 + (k / 2) * P);
        bad += memcmp(q + 0x40 + (3 + k) * 4992ULL, want, 4992) != 0;
    }
    CHECK(!bad, "20 elements of 4992 bytes match the formulas (%u bad)", bad);
    CHECK(svcu_log_count("sns-emit type=0xd n=0x9 q=flick_data_q slot=0x15")
          == 1, "emit lines name flick_data_q");
    CHECK(!strcmp(svcu_hook("sensor-emit 13 64"), "ok 64") &&
          !strcmp(svcu_hook("sensor-emit 13,14 33"), "too-many"),
          "64 per call, 66 -> too-many");
    if (ap) {
        svcu_set_link(VIVIAN_LINK_DOWN);
        CHECK(svcu_log_count("sns op=link-drop clients=0x1") == 1 &&
              vivian_sns_clients(svcu_s->sns) == 0,
              "link down drops the client (logged)");
        svcu_set_link(VIVIAN_LINK_UP);
    }
    svcu_fini();
}

static void t_faults(void)
{
    const uint8_t *r;
    size_t rlen = 0;
    uint8_t *e;
    uint32_t a;

    env("sns-faults", NULL);
    CHECK(!strcmp(svcu_hook("sensor-fault open-result -1"), "ok"), "armed");
    r = do_open(AP1, false, &rlen);
    CHECK(r && rlen == 0x40 && (int32_t)ldl_le_p(r + 12) == -1 &&
          r[0x1c] == 0 && vivian_sns_clients(svcu_s->sns) == 0 &&
          strstr(svcu_log_last("op=open"), "fault=open-result"),
          "open-result -1: result -1, no name, no client");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q"), "fault was one-shot");
    CHECK(do_close(AP1, 1, false, 1) == 0, "close");

    svcu_hook("sensor-fault open-result-only -1");
    r = do_open(AP1, false, &rlen);
    CHECK(r && (int32_t)ldl_le_p(r + 12) == -1 && ldl_le_p(r + 0x18) == 1 &&
          !strcmp((const char *)r + 0x1c, "imu_raw_q") &&
          vivian_sns_clients(svcu_s->sns) == 1,
          "open-result-only -1: result -1 but name and ids present");

    svcu_hook("sensor-fault config-result -1");
    CHECK(do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == -1 &&
          !strcmp(svcu_hook("sensor-emit 1 1"), "not-enabled 1"),
          "config-result -1: result -1, not applied");
    CHECK(do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0, "one-shot");

    svcu_hook("sensor-fault drop-reply config");
    CHECK(do_config(AP1, 1, 2, 1, 0xfa000, 0, 0, 0, 0) == -999 &&
          strstr(svcu_log_last("op=config"), "fault=drop-reply") &&
          !strcmp(svcu_hook("sensor-emit 2 1"), "not-enabled 2"),
          "drop-reply config: no reply, not applied");
    svcu_hook("sensor-fault drop-reply close");
    CHECK(do_close(AP1, 1, false, 1) == -999 &&
          vivian_sns_clients(svcu_s->sns) == 1, "drop-reply close");
    CHECK(do_close(AP1, 1, false, 1) == 0, "close");
    svcu_hook("sensor-fault drop-reply open");
    r = do_open(AP1, false, &rlen);
    CHECK(!r && vivian_sns_clients(svcu_s->sns) == 0, "drop-reply open");

    svcu_hook("sensor-fault imu-esz 152");
    r = do_open(AP1, false, &rlen);
    e = tbl_entry(1);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q") && ldl_le_p(e + 32) == 152 &&
          strstr(svcu_log_last("op=create name=imu_raw_q"), "rewrite=1"),
          "imu-esz 152: table entry e_sz = 152 (rewrite=1)");
    CHECK(do_close(AP1, 1, false, 1) == 0, "close");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q") &&
          ldl_le_p(tbl_entry(1) + 32) == 0xc0,
          "next OPEN registers 0xc0 again");
    CHECK(do_close(AP1, 1, false, 1) == 0, "close");

    svcu_hook("sensor-fault open-name-raw");
    r = do_open(AP1, false, &rlen);
    CHECK(r && rlen == 0x40 && !memchr(r + 0x1c, 0, 32) &&
          !memcmp(r + 0x1c, "imu_raw_qXXX", 12),
          "open-name-raw: 32 name bytes without NUL (only on request)");
    CHECK(do_close(AP1, 1, false, 1) == 0, "close");
    svcu_hook("sensor-fault open-client-id -5");
    r = do_open(AP1, false, &rlen);
    CHECK(r && (int32_t)ldl_le_p(r + 0x18) == -5, "open-client-id -5");
    CHECK(do_close(AP1, 1, false, 1) == 0, "close (real id 1)");

    CHECK(!strcmp(svcu_hook("sensor-fault ns-hide on"), "ok") &&
          vivian_literpc_ns_lookup(svcu_s->lrpc, "sensor_vivian_svr", &a) ==
          -ENOENT, "ns-hide on: name gone");
    CHECK(!strcmp(svcu_hook("sensor-fault ns-hide off"), "ok") &&
          vivian_literpc_ns_lookup(svcu_s->lrpc, "sensor_vivian_svr", &a) == 0
          && a == SVC, "ns-hide off: name back at 0x412");
    svcu_hook("sensor-fault open-result -2");
    CHECK(!strcmp(svcu_hook("sensor-fault clear"), "ok"), "clear");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q"), "cleared fault not applied");
    CHECK(!strcmp(svcu_hook("sensor-fault bogus"), "unknown") &&
          !strcmp(svcu_hook("sensor-fault imu-esz 0"), "unknown") &&
          !strcmp(svcu_hook("sensor-fault drop-reply x"), "unknown"),
          "unknown fault names");
    svcu_fini();
}

static void t_lifecycle(void)
{
    const uint8_t *r;
    size_t rlen = 0;
    uint8_t want[192];
    static const uint32_t pz[4] = { 0 };

    env("sns-lifecycle", NULL);
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q") &&
          do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0 &&
          !strcmp(svcu_hook("sensor-emit 1 4"), "ok 4"), "session, 4 events");
    svcu_set_link(VIVIAN_LINK_DOWN);
    CHECK(vivian_sns_clients(svcu_s->sns) == 0 &&
          svcu_log_count("sns op=link-drop clients=0x1") == 1,
          "link down: clients dropped");
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(!strcmp(svcu_hook("sensor-emit 1 1"), "not-enabled 1"),
          "enable state gone after the link cycle");
    CHECK(!strcmp((char *)tbl_entry(1), "imu_raw_q") &&
          imu_wr() == 7, "queue and wr_idx survive the link cycle");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q") &&
          do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0 &&
          !strcmp(svcu_hook("sensor-emit 1 1"), "ok 1"), "new session");
    expect_imu(want, 1, 0, TS0, pz);
    CHECK(!memcmp(imu_slot(7), want, 192), "n restarted at 0, slot 7");

    svcu_reset();
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(vivian_sns_clients(svcu_s->sns) == 0 &&
          ldq_le_p(tbl_entry(1)) == 0,
          "reset: no clients, table entry gone");
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q") && imu_wr() == 3 &&
          ldl_le_p(imu_slot(7) + 8) == 0,
          "OPEN after reset: buffer zeroed, wr_idx 3");
    svcu_fini();
}

static void cfg_timer(VivianConfig *c)
{
    static char v[] = "timer";

    c->sensor_run = v;             /* not owned by the mock */
}

static void t_timer(void)
{
    const uint8_t *r;
    size_t rlen = 0;
    uint8_t want[192];
    static const uint32_t pz[4] = { 0 };
    unsigned i, bad = 0;

    env("sns-timer", cfg_timer);
    r = do_open(AP1, false, &rlen);
    CHECK(open_ok(r, rlen, 1, 1, "imu_raw_q"), "OPEN (sensor-run=timer)");
    svcu_clock_step(50 * SCALE_MS);
    CHECK(imu_wr() == 3, "no events before a CONFIG");
    CHECK(do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0 &&
          do_config(AP1, 1, 2, 1, 0x7d000, 0, 0, 0, 0) == 0,
          "type 1 @ 1000 Hz, type 2 @ 500 Hz");
    CHECK(svcu_log_count("B lq sns-timer op=start") == 1, "timer started");
    for (i = 0; i < 20; i++) {
        svcu_clock_step(SCALE_MS);
    }
    CHECK(imu_wr() == 3 + 20 + 10, "20 ms: 20 + 10 events (wr %u)",
          imu_wr());
    for (i = 0; i < 30; i++) {
        const uint8_t *e = imu_slot(3 + i);
        unsigned t = ldl_le_p(e + 8);
        uint64_t n = ldq_le_p(e + 0x30) - 1;

        expect_imu(want, t, n, TS0 + n * (t == 1 ? 1000000ULL : 2000000ULL),
                   pz);
        bad += (t != 1 && t != 2) || memcmp(e, want, 192);
    }
    CHECK(!bad, "every timer event matches the formulas for its (type, n)");
    CHECK(svcu_log_count("S lq sns-emit") == 0 &&
          svcu_log_count("B lq sns-emit type=0x1 n=0x0 q=imu_raw_q slot=0x3 "
                         "src=timer") == 1,
          "timer events are background (B) lines");
    CHECK(do_config(AP1, 1, 0xffffffff, 1, 0, 0, 0, 0, 0) == 0 &&
          svcu_log_count("B lq sns-timer op=stop") == 1, "all-off stops it");
    svcu_clock_step(20 * SCALE_MS);
    CHECK(imu_wr() == 33, "no more events");
    CHECK(do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0) == 0, "on again");
    svcu_clock_step(5 * SCALE_MS);
    svcu_set_link(VIVIAN_LINK_DOWN);
    i = imu_wr();
    svcu_clock_step(20 * SCALE_MS);
    CHECK(i > 33 && imu_wr() == i, "link down stops the timer");
    svcu_fini();
}

static char *run_det(const char *name)
{
    g_autofree char *p = g_strdup_printf("%s/svcu-%s.transcript", g_logdir,
                                         name);
    char *text = NULL;
    size_t rlen = 0;

    svcu_init(p, NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    g_seq = 0x10;
    do_open(AP1, false, &rlen);
    do_open(AP2, true, &rlen);
    do_config(AP1, 1, 1, 1, 0xfa000, 0, 0, 0, 0);
    do_config(AP1, 1, 6, 1, 0xfa000, 0, 0, 0, 0);
    do_config(AP2, 2, 13, 2, 0x2800, 1, 2, 3, 0);
    svcu_hook("sensor-emit 1,6,13 8");
    svcu_hook("sensor-burst 6 130");
    do_close(AP2, 2, true, 2);
    do_close(AP1, 1, false, 1);
    text = svcu_log_text();
    svcu_fini();
    return text;
}

static void t_determinism(void)
{
    g_autofree char *a = NULL, *b = NULL;

    printf("== sns-determinism\n");
    a = run_det("sns-det-1");
    b = run_det("sns-det-2");
    CHECK(a && b && !strcmp(a, b) && strlen(a) > 2000,
          "two identical sessions give byte-identical transcripts");
}

void svcu_sensor_tests(const char *logdir, int *count, int *fail)
{
    g_logdir = logdir;
    g_count = count;
    g_fail = fail;
    t_passive();
    t_rpc();
    t_slots();
    t_data();
    t_flick(false);
    t_flick(true);
    t_faults();
    t_lifecycle();
    t_timer();
    t_determinism();
}
