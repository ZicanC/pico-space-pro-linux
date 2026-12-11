/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * svc-unit: host unit tests of vivian-boot.c (the fake boot stage, stage B7)
 * together with the real vivian-hdma.c, on the mocks of mock-env.c.
 * Specification: docs/b7-boot-spec.md section 5; implementation record
 * docs/b7-impl.md. The test plays the AP: it reads the requests the model
 * sends on (4,6), moves bytes with an HDMA read channel and replies on
 * (1,0). Expected checksums are computed here. Run under ASan + UBSan.
 */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "svcu.h"
#include "vivian-vspace.h"
#include "vivian-hdma.h"
#include "vivian-boot.h"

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

#define MS          1000000LL
#define AP          (SVCU_AP_BASE + 0x100000)
#define V_LL        VIVIAN_V_HDMA_LL
#define A3          0x240000000ULL
#define A4          0x250000000ULL
#define A5          0x260000000ULL
#define BLK         VIVIAN_BOOT_CMDLINE_BLK

static uint32_t crc32z(const uint8_t *p, size_t len)
{
    uint32_t crc = ~0u;
    size_t i;
    unsigned k;

    for (i = 0; i < len; i++) {
        crc ^= p[i];
        for (k = 0; k < 8; k++) {
            crc = (crc & 1) ? 0xedb88320u ^ (crc >> 1) : crc >> 1;
        }
    }
    return ~crc;
}

static void hw(unsigned ch, bool rd, unsigned r, uint32_t v)
{
    vivian_hdma_write(svcu_s->hdma, ch * 0x200 + (rd ? 0x100 : 0) + r, v, 4);
}

/* one doorbell: nel elements moving AP[src..src+len) to V dst (or back) */
static void dma(unsigned ch, bool rd, uint64_t src, uint64_t dst, uint32_t len,
                unsigned nel)
{
    uint32_t off = 0, step = (len + nel - 1) / nel;
    unsigned i;
    uint8_t *e;

    for (i = 0; i < nel; i++) {
        uint32_t n = MIN(step, len - off);

        e = svcu_vram(V_LL + 24 * i, 24);
        stl_le_p(e, 1);
        stl_le_p(e + 4, n);
        stq_le_p(e + 8, rd ? src + off : dst + off);
        stq_le_p(e + 16, rd ? dst + off : src + off);
        off += n;
    }
    e = svcu_vram(V_LL + 24 * nel, 24);
    memset(e, 0, 24);
    stl_le_p(e, 4 | 2);
    stq_le_p(e + 8, V_LL);
    hw(ch, rd, 0x00, 1);                /* ch_en */
    hw(ch, rd, 0x88, 0x78);             /* int_setup */
    hw(ch, rd, 0x34, 1);                /* control1: linked list */
    hw(ch, rd, 0x10, V_LL & 0xffffffff);
    hw(ch, rd, 0x14, V_LL >> 32);
    hw(ch, rd, 0x18, 3);
    hw(ch, rd, 0x04, 1);                /* doorbell */
}

static void fill(uint64_t ap, uint32_t len, uint32_t seed)
{
    uint8_t *p = svcu_ap(ap, len ? len : 1);
    uint32_t i;

    for (i = 0; i < len; i++) {
        p[i] = (uint32_t)((i + seed) * 0x9e3779b1u) >> 24;
    }
}

static uint32_t ap_crc(uint64_t ap, uint32_t len)
{
    return crc32z(svcu_ap(ap, len ? len : 1), len);
}

/* the request the model sent last */
static bool req_is(uint32_t cmd, uint32_t img, uint64_t addr, uint32_t w6)
{
    const SvcuIpc *m = svcu_ipc_last();

    return m && m->chan == 6 && m->n == 7 && m->w[0] == VIVIAN_MSGID_BOOT &&
           m->w[1] == cmd && m->w[2] == 0x1c && m->w[3] == img &&
           m->w[4] == (uint32_t)addr && m->w[5] == addr >> 32 && m->w[6] == w6;
}

static void reply(uint32_t img, uint32_t len, uint32_t tag)
{
    uint32_t w[7] = { VIVIAN_MSGID_BOOT, 0x01000002, 0x1c, img, len, 0, tag };

    svcu_ipc_a2v(VIVIAN_DOM_SCP, 0, w, 7);
}

static void cmdline_block(uint64_t ap, const char *text)
{
    uint8_t *p = svcu_ap(ap, BLK);

    memset(p, 0, BLK);
    stl_le_p(p, 0x12345678);
    stl_le_p(p + 4, strlen(text));
    memcpy(p + 8, text, strlen(text));
}

static const char *g_script, *g_manifest, *g_handover, *g_on_fail;
static const char *g_on_timeout;
static uint32_t g_reply_timeout, g_start_delay, g_capture_max;
static bool g_stage;

static void cfg_boot(VivianConfig *c)
{
    c->boot_stage = g_stage;
    c->bl_script = g_strdup(g_script);
    c->bl_manifest = g_strdup(g_manifest);
    c->bl_handover = g_strdup(g_handover);
    c->bl_on_fail = g_strdup(g_on_fail);
    c->bl_on_timeout = g_strdup(g_on_timeout);
    c->bl_reply_timeout_ms = g_reply_timeout;
    c->bl_start_delay_ms = g_start_delay;
    if (g_capture_max) {
        c->bl_capture_max = g_capture_max;
    }
}

static void env(const char *name, const char *script, const char *manifest)
{
    g_autofree char *p = g_strdup_printf("%s/svcu-%s.transcript", g_logdir,
                                         name);

    printf("== %s\n", name);
    g_stage = true;
    g_script = script;
    g_manifest = manifest;
    svcu_init(p, cfg_boot);
}

static void fini(void)
{
    VivianConfig *c = &svcu_s->cfg;

    g_free(c->bl_script);
    g_free(c->bl_manifest);
    g_free(c->bl_handover);
    g_free(c->bl_on_fail);
    g_free(c->bl_on_timeout);
    svcu_fini();
    g_handover = g_on_fail = g_on_timeout = NULL;
    g_reply_timeout = g_start_delay = g_capture_max = 0;
}

static bool state_is(const char *st)
{
    g_autofree char *want = g_strdup_printf("ok state=%s ", st);

    return g_str_has_prefix(svcu_hook("x-boot-state"), want);
}

/* ------------------------------------------------------------ happy path */

static void t_happy(void)
{
    static const char cl[] = "console=ttyS0 synthetic=1";
    g_autofree char *man = NULL;
    uint32_t c3, c4, c5;

    env("boot-happy", NULL, NULL);
    fill(AP, 4097, 3);
    fill(AP + 0x200000, 300001, 4);
    fill(AP + 0x300000, 65537, 5);
    cmdline_block(AP + 0x100000, cl);
    c3 = ap_crc(AP, 4097);
    c4 = ap_crc(AP + 0x200000, 300001);
    c5 = ap_crc(AP + 0x300000, 65537);
    man = g_strdup_printf("x-boot-manifest 3:4097:0x%08x,4:300001:0x%08x,"
                          "5:65537:0x%08x,c:%zu:0x%08x", c3, c4, c5,
                          strlen(cl), crc32z((const uint8_t *)cl, strlen(cl)));
    CHECK(!strcmp(svcu_hook(man), "ok"), "x-boot-manifest accepted");
    CHECK(state_is("wait") && svcu_ipc_count() == 0 &&
          !vivian_boot_hs_allowed(svcu_s->boot),
          "before link up: waiting, nothing sent, handshake held back");
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(svcu_ipc_count() == 1 && req_is(1, 3, A3, 0x00),
          "link up with MSI 17 unmasked: request image 3 to V:0x240000000");
    CHECK(svcu_log_count("S boot boot-req i=0 kind=dl cmd=0x1 img=3 "
                         "dst=V:0x240000000 flags=0x0 tag=0x0") == 1,
          "boot-req line");
    dma(0, true, AP, A3, 4097, 3);
    CHECK(svcu_log_count("X hdma v-miss") == 0,
          "destination outside V RAM is captured, not a v-miss");
    reply(3, 4097, 0x00);
    {
        g_autofree char *want = g_strdup_printf(
            "S boot boot-img i=0 id=3 dst=V:0x240000000 len=0x1001 crc=0x%08x "
            "n=1 exp=manifest verdict=ok", c3);
        CHECK(!strcmp(svcu_log_last("boot-img"), want), "image 3: %s",
              svcu_log_last("boot-img"));
    }
    CHECK(svcu_ipc_count() == 1, "next request only after the gap");
    svcu_clock_step(2 * MS);
    CHECK(svcu_ipc_count() == 2 && req_is(1, 4, A4, 0x101),
          "request image 4 with the command line flag, sequence 1");
    dma(1, true, AP + 0x100000, A4, BLK, 8);
    dma(1, true, AP + 0x200000, A4 + BLK, 0x20000, 2);
    dma(2, true, AP + 0x220000, A4 + BLK + 0x20000, 300001 - 0x20000, 5);
    reply(4, 300001, 0x101);
    {
        g_autofree char *want = g_strdup_printf(
            "S boot boot-img i=1 id=4 dst=V:0x250000000 len=0x493e1 "
            "crc=0x%08x cl_len=%zu cl_crc=0x%08x n=3 exp=manifest verdict=ok",
            c4, strlen(cl), crc32z((const uint8_t *)cl, strlen(cl)));
        CHECK(!strcmp(svcu_log_last("boot-img"), want), "image 4: %s",
              svcu_log_last("boot-img"));
    }
    svcu_clock_step(2 * MS);
    CHECK(req_is(1, 5, A5, 0x02), "request image 5");
    dma(0, true, AP + 0x300000, A5, 65537, 1);
    reply(5, 65537, 0x02);
    CHECK(strstr(svcu_log_last("boot-img"), "id=5") &&
          strstr(svcu_log_last("boot-img"), "verdict=ok"), "image 5 ok");
    svcu_clock_step(2 * MS);
    CHECK(svcu_ipc_count() == 4 && req_is(3, 0, 1, 0x03), "status 1 sent");
    svcu_clock_step(2 * MS);
    CHECK(state_is("handover") && !vivian_boot_hs_allowed(svcu_s->boot) &&
          svcu_hs_kicks() == 0, "handover delay: handshake still held back");
    svcu_clock_step(100 * MS);
    CHECK(state_is("run") && vivian_boot_hs_allowed(svcu_s->boot) &&
          svcu_hs_kicks() == 1, "running system: handshake released, kicked once");
    CHECK(svcu_log_count("S boot boot-handover mode=keep ok=4 fail=0") == 1,
          "boot-handover line");
    CHECK(g_str_has_prefix(svcu_hook("x-boot-result 1"),
                           "ok kind=dl img=4 sent=1 closed=1 verdict=ok why=- "
                           "len=0x493e1"), "x-boot-result: %s", svcu_hook_last());
    /* after the handover the engine is the plain B6 engine again */
    dma(0, true, AP, A3, 16, 1);
    CHECK(svcu_log_count("X hdma v-miss") == 1 &&
          svcu_log_count("boot-hdma-unsolicited") == 0,
          "running system: a transfer outside V RAM is a v-miss again");
    reply(3, 16, 0);
    CHECK(svcu_log_count("X boot boot-late-reply") == 1, "late reply logged");
    {
        g_autofree char *t = svcu_log_text();
        CHECK(!strstr(t, "console=ttyS0"), "no payload text in the transcript");
    }
    svcu_reset();
    CHECK(state_is("wait") && !vivian_boot_hs_allowed(svcu_s->boot),
          "QEMU reset: boot stage again");
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(req_is(1, 3, A3, 0x00), "after reset the script starts over");
    fini();
}

/* -------------------------------------------------------------- failures */

/* one image, one deliberate defect; returns the why= of the verdict */
static const char *one(const char *name, int defect)
{
    static char why[64];
    const char *l, *w;

    env(name, "3@0x240000000,s1", NULL);
    fill(AP, 0x3000, 9);
    {
        g_autofree char *man = g_strdup_printf("x-boot-manifest 3:%u:0x%08x",
                                               0x3000, ap_crc(AP, 0x3000));
        svcu_hook(man);
    }
    svcu_set_link(VIVIAN_LINK_UP);
    switch (defect) {
    case 1:                             /* a byte differs */
        svcu_ap(AP + 5, 1)[0] ^= 1;
        dma(0, true, AP, A3, 0x3000, 2);
        reply(3, 0x3000, 0);
        break;
    case 2:                             /* hole in the middle */
        dma(0, true, AP, A3, 0x1000, 1);
        dma(0, true, AP + 0x2000, A3 + 0x2000, 0x1000, 1);
        reply(3, 0x3000, 0);
        break;
    case 3:                             /* a page sent twice */
        dma(0, true, AP, A3, 0x3000, 1);
        dma(0, true, AP + 0x1000, A3 + 0x1000, 0x1000, 1);
        reply(3, 0x3000, 0);
        break;
    case 4:                             /* a write below the request address */
        dma(0, true, AP, A3, 0x3000, 1);
        dma(0, true, AP, A3 - 0x1000, 0x10, 1);
        reply(3, 0x3000, 0);
        break;
    case 5:                             /* reply names another image */
        dma(0, true, AP, A3, 0x3000, 1);
        reply(4, 0x3000, 0);
        break;
    case 6:                             /* wrong constant word */
        dma(0, true, AP, A3, 0x3000, 1);
        {
            uint32_t w[7] = { VIVIAN_MSGID_BOOT, 0x00000002, 0x1c, 3, 0x3000,
                              0, 0 };
            svcu_ipc_a2v(VIVIAN_DOM_SCP, 0, w, 7);
        }
        break;
    case 7:                             /* reply on another channel */
        dma(0, true, AP, A3, 0x3000, 1);
        {
            uint32_t w[7] = { VIVIAN_MSGID_BOOT, 0x01000002, 0x1c, 3, 0x3000,
                              0, 0 };
            svcu_ipc_a2v(VIVIAN_DOM_SCP, 1, w, 7);
        }
        break;
    case 8:                             /* reply while a transfer is in flight */
        svcu_hook("x-hdma-delay 5000");
        dma(0, true, AP, A3, 0x3000, 1);
        reply(3, 0x3000, 0);
        break;
    case 9:                             /* the engine aborted */
        svcu_hook("x-hdma-abort 0 rd 1");
        dma(0, true, AP, A3, 0x3000, 1);
        dma(0, true, AP, A3, 0x3000, 1);
        reply(3, 0x3000, 0);
        break;
    case 10:                            /* data through a write channel */
        dma(0, true, AP, A3, 0x3000, 1);
        dma(0, false, AP + 0x8000, VIVIAN_V_HDMA_XFER, 0x10, 1);
        reply(3, 0x3000, 0);
        break;
    case 11:                            /* shorter than the manifest says */
        dma(0, true, AP, A3, 0x2000, 1);
        reply(3, 0x2000, 0);
        break;
    case 12:                            /* reply length without the data */
        reply(3, 0x3000, 0);
        break;
    case 13:                            /* wrong tag */
        dma(0, true, AP, A3, 0x3000, 1);
        reply(3, 0x3000, 0x55);
        break;
    default:
        dma(0, true, AP, A3, 0x3000, 1);
        reply(3, 0x3000, 0);
        break;
    }
    l = svcu_log_last("boot-img");
    w = strstr(l, "why=");
    g_strlcpy(why, w ? w + 4 : (strstr(l, "verdict=ok") ? "ok" : "none"),
              sizeof(why));
    return why;
}

static void t_failures(void)
{
    static const struct {
        const char *name;
        int defect;
        const char *why;
    } tc[] = {
        { "boot-f-none", 0, "ok" },
        { "boot-f-crc", 1, "crc" },
        { "boot-f-hole", 2, "coverage" },
        { "boot-f-overlap", 3, "overlap" },
        { "boot-f-outside", 4, "outside" },
        { "boot-f-img", 5, "reply-img" },
        { "boot-f-const", 6, "reply-const" },
        { "boot-f-chan", 7, "reply-chan" },
        { "boot-f-inflight", 8, "hdma-in-flight" },
        { "boot-f-abort", 9, "hdma-abort" },
        { "boot-f-wr", 10, "hdma-wr" },
        { "boot-f-size", 11, "size" },
        { "boot-f-nodata", 12, "coverage" },
        { "boot-f-tag", 13, "reply-tag" },
    };
    unsigned i;

    for (i = 0; i < G_N_ELEMENTS(tc); i++) {
        const char *why = one(tc[i].name, tc[i].defect);
        bool ok = !strcmp(why, tc[i].why);

        CHECK(ok, "defect %d: verdict %s (want %s)", tc[i].defect, why,
              tc[i].why);
        svcu_clock_step(500 * MS);
        if (tc[i].defect) {
            CHECK(state_is("fail") && !vivian_boot_hs_allowed(svcu_s->boot) &&
                  svcu_ipc_count() == 1 && svcu_hs_kicks() == 0,
                  "  bl-on-fail=stop: no further request, no handover");
        } else {
            CHECK(state_is("run"), "  clean run reaches the running system");
        }
        fini();
    }

    g_on_fail = "continue";
    one("boot-f-continue", 1);
    svcu_clock_step(500 * MS);
    CHECK(state_is("run") && svcu_ipc_count() == 2 &&
          svcu_log_count("boot-handover mode=keep ok=1 fail=1") == 1,
          "bl-on-fail=continue: the script goes on after a failed image");
    fini();
}

/* --------------------------------------------- no-reply items, timeouts */

static void t_noreply(void)
{
    env("boot-noreply", "6@0x1000,x9,x4,3@0x240000000+b3,s2,s1,stall", NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(req_is(1, 6, 0x1000, 0), "request for image 6");
    svcu_clock_step(100 * MS);
    CHECK(svcu_ipc_count() == 1, "no-reply item still settling at 100 ms");
    svcu_clock_step(150 * MS);
    CHECK(svcu_log_count("S boot boot-noreply i=0 kind=dl verdict=ok") == 1 &&
          req_is(9, 0, 0, 1), "image 6 closed ok without reply; raw command 9");
    svcu_clock_step(250 * MS);
    CHECK(req_is(4, 0, 0, 2), "raw command 4");
    svcu_clock_step(250 * MS);
    CHECK(req_is(0x03000001, 3, A3, 3), "DR1 bits 25:24 set by +b3");
    fill(AP, 100, 1);
    dma(0, true, AP, A3, 100, 1);
    reply(3, 100, 3);
    CHECK(strstr(svcu_log_last("boot-img"), "exp=none verdict=ok"),
          "no manifest: recorded, verdict ok: %s", svcu_log_last("boot-img"));
    svcu_clock_step(MS + MS / 2);
    CHECK(req_is(3, 0, 2, 4), "status 2");
    svcu_clock_step(MS);
    CHECK(req_is(3, 0, 1, 5), "status 1");
    svcu_clock_step(500 * MS);
    CHECK(state_is("stalled") && svcu_hs_kicks() == 0 && svcu_ipc_count() == 6,
          "script ends in stall: no handover");
    dma(0, true, AP, A3, 16, 1);
    CHECK(svcu_log_count("X boot boot-hdma-unsolicited") == 1,
          "HDMA activity without an open request is flagged");
    fini();

    env("boot-noreply-bad", "6@0x1000,s1", NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    reply(6, 0, 0);
    svcu_clock_step(250 * MS);
    CHECK(svcu_log_count("X boot boot-unexpected-reply i=0") == 1 &&
          svcu_log_count("boot-noreply i=0 kind=dl verdict=fail "
                         "why=unexpected-reply") == 1 && state_is("fail"),
          "a reply to image 6 fails the item");
    fini();

    g_reply_timeout = 100;
    env("boot-timeout-fail", "3@0x240000000,s1", NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(101 * MS);
    CHECK(strstr(svcu_log_last("boot-img"), "verdict=fail why=reply-timeout") &&
          state_is("fail"), "bl-reply-timeout: fail");
    fini();

    g_reply_timeout = 100;
    g_on_timeout = "resend";
    env("boot-timeout-resend", "3@0x240000000,s1", NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(101 * MS);
    CHECK(svcu_ipc_count() == 2 && req_is(1, 3, A3, 1) &&
          svcu_log_count("tag=0x1 resend=1") == 1,
          "bl-on-timeout=resend: same request again with the next sequence");
    reply(3, 0, 0);
    CHECK(svcu_log_count("boot-unexpected-reply tag=0x0") == 1,
          "a reply to the superseded request does not match");
    fini();
    g_reply_timeout = 100;
    g_on_timeout = "resend";
    env("boot-timeout-resend-max", "3@0x240000000,s1", NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(1000 * MS);
    CHECK(svcu_ipc_count() == 4 && state_is("fail"),
          "3 resends, then reply-timeout");
    fini();
}

/* ------------------------------------------------ start, link, handover */

static void t_start_link(void)
{
    env("boot-start-mask", "5@0x260000000,s1", NULL);
    svcu_set_msi_mask(17, true);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(1000 * MS);
    CHECK(svcu_ipc_count() == 0 && state_is("wait"),
          "MSI 17 masked: the loader waits");
    svcu_set_msi_mask(13, false);
    svcu_set_msi_mask(17, false);
    CHECK(svcu_ipc_count() == 1, "unmask of vector 17 starts the script");
    svcu_set_link(VIVIAN_LINK_DOWN);
    CHECK(state_is("wait") && svcu_log_count("boot-stage state=wait i=0 "
                                             "why=link") == 1,
          "link down during a request: back to wait");
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(svcu_ipc_count() == 2 && req_is(1, 5, A5, 1),
          "link up: the same request again");
    reply(5, 0, 1);
    CHECK(strstr(svcu_log_last("boot-img"), "len=0x0 crc=0x00000000") &&
          strstr(svcu_log_last("boot-img"), "verdict=ok"),
          "zero-length image: reply without data is ok");
    fini();

    g_start_delay = 30;
    env("boot-start-delay", "3@0x240000000,s1", NULL);
    svcu_set_msi_mask(17, true);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(29 * MS);
    CHECK(svcu_ipc_count() == 0, "bl-start-delay: nothing before the delay");
    svcu_clock_step(2 * MS);
    CHECK(svcu_ipc_count() == 1,
          "bl-start-delay: request sent although vector 17 is masked");
    fini();

    g_handover = "never";
    env("boot-handover-never", "s1", NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(500 * MS);
    CHECK(state_is("stalled") && svcu_hs_kicks() == 0, "bl-handover=never");
    fini();

    g_handover = "relink";
    env("boot-handover-relink", "s1", NULL);
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(110 * MS);
    CHECK(state_is("run") && vivian_link_is_forced_down(svcu_s) &&
          vivian_link_state(svcu_s) == VIVIAN_LINK_DOWN && svcu_hs_kicks() == 0,
          "bl-handover=relink: link forced down at the handover");
    svcu_clock_step(60 * MS);
    CHECK(!vivian_link_is_forced_down(svcu_s) && svcu_hs_kicks() == 1,
          "relink: link released after bl-relink-time, handshake kicked");
    fini();
}

static void t_ack_burst(void)
{
    env("boot-ack", "3@0x240000000,5@0x260000000,s1", NULL);
    svcu_mbox_manual(true);
    svcu_set_link(VIVIAN_LINK_UP);
    reply(3, 0, 0);
    svcu_clock_step(50 * MS);
    CHECK(svcu_ipc_count() == 1,
          "next request waits until the AP acknowledged (4,6)");
    svcu_mbox_ack();
    svcu_clock_step(1);
    CHECK(svcu_ipc_count() == 2 && req_is(1, 5, A5, 1),
          "acknowledgement releases the next request");
    fini();

    env("boot-burst", "3@0x240000000,!5@0x260000000,s1", NULL);
    svcu_mbox_manual(true);
    fill(AP, 64, 1);
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(svcu_ipc_count() == 1, "burst: first request");
    svcu_mbox_ack();
    CHECK(svcu_ipc_count() == 2 && req_is(1, 5, A5, 1),
          "burst: second request right after the acknowledgement");
    dma(0, true, AP, A3, 64, 1);
    reply(3, 64, 0);
    svcu_mbox_ack();
    svcu_clock_step(2 * MS);
    dma(0, true, AP, A5, 32, 1);
    reply(5, 32, 1);
    CHECK(svcu_log_count("boot-img i=0 id=3") == 1 &&
          strstr(svcu_log_last("boot-img"), "i=1 id=5") &&
          strstr(svcu_log_last("boot-img"), "len=0x20") &&
          strstr(svcu_log_last("boot-img"), "verdict=ok"),
          "burst: both requests served in order: %s", svcu_log_last("boot-img"));
    fini();
}

static void t_hooks_limits(void)
{
    g_capture_max = 0x1000;
    env("boot-limit", "3@0x240000000,s1", NULL);
    fill(AP, 0x3000, 2);
    svcu_set_link(VIVIAN_LINK_UP);
    dma(0, true, AP, A3, 0x3000, 1);
    reply(3, 0x3000, 0);
    CHECK(svcu_log_count("X boot boot-capture-limit i=0 bytes=0x2000") == 1 &&
          strstr(svcu_log_last("boot-img"), "crc=0x00000000") &&
          strstr(svcu_log_last("boot-img"), "verdict=ok"),
          "beyond bl-capture-max: coverage still checked, CRC skipped");
    CHECK(!strcmp(svcu_hook("x-boot-result 9"), "err usage") &&
          g_str_has_prefix(svcu_hook("x-boot-restart 3@1,zz"), "err script zz") &&
          g_str_has_prefix(svcu_hook("x-boot-restart 9"), "err script") &&
          g_str_has_prefix(svcu_hook("x-boot-restart !3@1"), "err script") &&
          g_str_has_prefix(svcu_hook("x-boot-manifest 3:1"), "err manifest") &&
          g_str_has_prefix(svcu_hook("x-boot-manifest 7:1:2"), "err manifest"),
          "hook argument errors");
    CHECK(!strcmp(svcu_hook("x-boot-restart 4@0x1000+c+n,s7"), "ok 2") &&
          req_is(1, 4, 0x1000, 0x100),
          "x-boot-restart with a new script: first request sent");
    fini();

    /* boot-stage=off: the module is inert */
    printf("== boot-off\n");
    g_stage = false;
    g_script = g_manifest = NULL;
    {
        g_autofree char *p = g_strdup_printf("%s/svcu-boot-off.transcript",
                                             g_logdir);
        svcu_init(p, cfg_boot);
    }
    svcu_set_link(VIVIAN_LINK_UP);
    svcu_clock_step(1000 * MS);
    CHECK(vivian_boot_hs_allowed(svcu_s->boot) && svcu_ipc_count() == 0 &&
          !strcmp(svcu_hook("x-boot-state"), "unknown") &&
          !strstr(svcu_hook("help"), "x-boot"),
          "boot-stage=off: no request, no hooks, handshake allowed");
    fill(AP, 16, 1);
    dma(0, true, AP, A3, 16, 1);
    CHECK(svcu_log_count("X hdma v-miss") == 1 && svcu_log_count(" boot ") == 0,
          "boot-stage=off: HDMA outside V RAM is a v-miss, no boot lines");
    {
        uint32_t w[7] = { VIVIAN_MSGID_BOOT, 0x01000002, 0x1c, 3, 0, 0, 0 };
        CHECK(!svcu_ipc_a2v(VIVIAN_DOM_SCP, 0, w, 7),
              "boot-stage=off: msg_id 0x10630f01 has no handler");
    }
    fini();
}

void svcu_boot_tests(const char *logdir, int *count, int *fail);

void svcu_boot_tests(const char *logdir, int *count, int *fail)
{
    g_logdir = logdir;
    g_count = count;
    g_fail = fail;
    t_happy();
    t_failures();
    t_noreply();
    t_start_link();
    t_ack_burst();
    t_hooks_limits();
}
