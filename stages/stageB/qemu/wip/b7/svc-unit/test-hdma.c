/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * svc-unit: host unit tests of vivian-hdma.c (the HDMA engine, stage B6) with
 * the mocks of mock-env.c (fake AP memory, four V RAM regions, one BAR4
 * window onto the linked-list region, 32 MSI vectors). Specification:
 * docs/b6-hdma-spec.md section 2, implementation record docs/b6-model.md.
 * Expected contents and checksums are computed here, independently of the
 * model code. Run under ASan + UBSan by run.sh.
 */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "svcu.h"
#include "vivian-vspace.h"
#include "vivian-hdma.h"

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

/* channel register offsets (struct dw_hdma_v0_ch_regs) */
#define R_CH_EN     0x00
#define R_DOORBELL  0x04
#define R_LLP       0x10
#define R_CYCLE     0x18
#define R_XSIZE     0x1c
#define R_SAR       0x20
#define R_DAR       0x28
#define R_CONTROL1  0x34
#define R_CH_STAT   0x80
#define R_INT_STAT  0x84
#define R_INT_SETUP 0x88
#define R_INT_CLEAR 0x8c
#define R_MSI_STOP  0x90
#define R_MSI_ABORT 0xa0
#define R_MSI_DATA  0xa8
#define INT_STOP    1u
#define INT_ABORT   4u
#define LL_CB       1u
#define LL_TCB      2u
#define LL_LLP      4u

#define AP          (SVCU_AP_BASE + 0x100000)
#define V_LL        VIVIAN_V_HDMA_LL
#define V_X         VIVIAN_V_HDMA_XFER

static unsigned creg(unsigned ch, bool rd, unsigned r)
{
    return ch * 0x200 + (rd ? 0x100 : 0) + r;
}

static void wr(unsigned ch, bool rd, unsigned r, uint32_t v)
{
    vivian_hdma_write(svcu_s->hdma, creg(ch, rd, r), v, 4);
}

static uint32_t rd32(unsigned ch, bool rd, unsigned r)
{
    return vivian_hdma_read(svcu_s->hdma, creg(ch, rd, r), 4);
}

static void wr64(unsigned ch, bool rd, unsigned r, uint64_t v)
{
    wr(ch, rd, r, v & 0xffffffff);
    wr(ch, rd, r + 4, v >> 32);
}

/* CRC-32 (zlib / crc32_le(~0, ..) ^ ~0), computed here for the expectations */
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

static uint8_t pattern(uint32_t seed, uint32_t i)
{
    return (uint32_t)((i + seed) * 0x9e3779b1u) >> 24;
}

static void fill(uint8_t *p, size_t len, uint32_t seed)
{
    size_t i;

    for (i = 0; i < len; i++) {
        p[i] = pattern(seed, i);
    }
}

static bool is_pattern(const uint8_t *p, size_t len, uint32_t seed)
{
    size_t i;

    for (i = 0; i < len; i++) {
        if (p[i] != pattern(seed, i)) {
            return false;
        }
    }
    return true;
}

/* data element i of a list in V RAM at va */
static void ll_data(uint64_t va, unsigned i, uint32_t ctl, uint32_t sz,
                    uint64_t sar, uint64_t dar)
{
    uint8_t *e = svcu_vram(va + 24 * i, 24);

    stl_le_p(e, ctl);
    stl_le_p(e + 4, sz);
    stq_le_p(e + 8, sar);
    stq_le_p(e + 16, dar);
}

static void ll_link(uint64_t va, unsigned i, uint32_t ctl, uint64_t ptr)
{
    uint8_t *e = svcu_vram(va + 24 * i, 24);

    memset(e, 0, 24);
    stl_le_p(e, ctl);
    stq_le_p(e + 8, ptr);
}

/* mainline dw_hdma_v0_core_ch_config + start(first) of channel (ch, rd) */
static void ch_config(unsigned ch, bool rd, unsigned vec)
{
    wr64(ch, rd, R_MSI_STOP, SVCU_MSI_ADDR);
    wr64(ch, rd, R_MSI_ABORT, SVCU_MSI_ADDR);
    wr(ch, rd, R_MSI_DATA, SVCU_MSI_DATA0 + vec);
}

static void start(unsigned ch, bool rd, bool first, uint64_t llp)
{
    if (first) {
        wr(ch, rd, R_CH_EN, 1);
        wr(ch, rd, R_INT_SETUP, (rd32(ch, rd, R_INT_SETUP) &
                                 ~(INT_STOP | INT_ABORT)) | 0x78);
        wr(ch, rd, R_CONTROL1, 1);
        wr64(ch, rd, R_LLP, llp);
    }
    wr(ch, rd, R_CYCLE, 3);
    wr(ch, rd, R_DOORBELL, 1);
}

static int irq(unsigned ch, bool rd)
{
    uint32_t st = rd32(ch, rd, R_INT_STAT);

    if (st & INT_STOP) {
        wr(ch, rd, R_INT_CLEAR, INT_STOP);
    }
    if (st & INT_ABORT) {
        wr(ch, rd, R_INT_CLEAR, INT_ABORT);
    }
    return st;
}

static void env(const char *name, void (*cfg)(VivianConfig *c))
{
    g_autofree char *p = g_strdup_printf("%s/svcu-%s.transcript", g_logdir,
                                         name);

    printf("== %s\n", name);
    svcu_init(p, cfg);
    svcu_set_link(VIVIAN_LINK_UP);
}

/* ------------------------------------------------------------- transfers */

static void t_single(void)
{
    const SvcuMsi *m;

    env("hdma-single", NULL);
    ch_config(0, true, 5);
    fill(svcu_ap(AP, 0x800), 0x800, 3);
    ll_data(V_LL, 0, LL_CB, 0x800, AP, V_X);
    ll_link(V_LL, 1, LL_LLP | LL_TCB, V_LL);
    start(0, true, true, V_LL);
    CHECK(is_pattern(svcu_vram(V_X, 0x800), 0x800, 3),
          "AP -> Vivian: the V side holds the pattern");
    CHECK(rd32(0, true, R_CH_STAT) == 3 && rd32(0, true, R_INT_STAT) == 1,
          "ch_stat = 3, int_stat = stop");
    m = svcu_msi_last();
    CHECK(svcu_msi_count() == 1 && m && m->addr == SVCU_MSI_ADDR &&
          m->vector == 5, "one completion MSI with the programmed message");
    CHECK(irq(0, true) == 1 && rd32(0, true, R_INT_STAT) == 0,
          "int_clear clears the stop bit");
    CHECK(svcu_log_count("D hdma done ch=0 dir=rd st=done n=1 bytes=0x800") == 1,
          "transcript: done line");
    CHECK(svcu_log_count("D hdma xfer ch=0 dir=rd i=0") == 1 &&
          svcu_log_count("D hdma link ch=0 dir=rd i=1") == 1,
          "transcript: one xfer and one link line");

    /* Vivian -> AP on the write channel */
    svcu_msi_clear();
    ch_config(1, false, 1);
    fill(svcu_vram(V_X + 0x1000, 0x400), 0x400, 9);
    memset(svcu_ap(AP + 0x1000, 0x500), 0xaa, 0x500);
    ll_data(V_LL + 0x100, 0, LL_CB, 0x400, V_X + 0x1000, AP + 0x1000);
    ll_link(V_LL + 0x100, 1, LL_LLP | LL_TCB, V_LL + 0x100);
    start(1, false, true, V_LL + 0x100);
    CHECK(is_pattern(svcu_ap(AP + 0x1000, 0x400), 0x400, 9) &&
          svcu_ap(AP + 0x1400, 1)[0] == 0xaa,
          "Vivian -> AP: exactly 0x400 bytes written into AP memory");
    m = svcu_msi_last();
    CHECK(svcu_msi_count() == 1 && m && m->vector == 1,
          "completion MSI of the write channel");
    irq(1, false);

    /* non-linked-list mode */
    svcu_msi_clear();
    wr(2, true, R_CH_EN, 1);
    wr(2, true, R_INT_SETUP, 0x78);
    wr(2, true, R_CONTROL1, 0);
    wr(2, true, R_XSIZE, 0x40);
    wr64(2, true, R_SAR, AP);
    wr64(2, true, R_DAR, V_X + 0x2000);
    ch_config(2, true, 7);
    wr(2, true, R_DOORBELL, 1);
    CHECK(is_pattern(svcu_vram(V_X + 0x2000, 0x40), 0x40, 3) &&
          svcu_msi_count() == 1 && svcu_log_count("mode=single") == 1,
          "non-linked-list mode moves transfer_size bytes");
    svcu_fini();
}

static void t_list(void)
{
    static const uint32_t sz[4] = { 0x10, 0x200, 0x33, 0x100 };
    uint64_t off = 0;
    unsigned i;
    bool ok = true;

    env("hdma-list", NULL);
    ch_config(0, true, 5);
    for (i = 0; i < 4; i++) {
        fill(svcu_ap(AP + 0x1000 * i, sz[i]), sz[i], 40 + i);
        ll_data(V_LL, i, LL_CB, sz[i], AP + 0x1000 * i, V_X + off);
        off += sz[i];
    }
    ll_link(V_LL, 4, LL_LLP | LL_TCB, V_LL);
    start(0, true, true, V_LL);
    off = 0;
    for (i = 0; i < 4; i++) {
        ok &= is_pattern(svcu_vram(V_X + off, sz[i]), sz[i], 40 + i);
        off += sz[i];
    }
    CHECK(ok, "4 elements land back to back on the V side");
    CHECK(svcu_log_count("st=done n=4 bytes=0x343") == 1,
          "done line counts 4 elements and 0x343 bytes");
    CHECK(svcu_msi_count() == 1, "one MSI for the whole list");
    irq(0, true);

    /* second chunk: no llp write, the cursor is back at the link target */
    svcu_msi_clear();
    fill(svcu_ap(AP + 0x8000, 0x80), 0x80, 77);
    ll_data(V_LL, 0, 0, 0x80, AP + 0x8000, V_X + 0x4000);
    ll_link(V_LL, 1, LL_LLP | LL_TCB | LL_CB, V_LL);
    start(0, true, false, 0);
    CHECK(is_pattern(svcu_vram(V_X + 0x4000, 0x80), 0x80, 77) &&
          svcu_msi_count() == 1,
          "second doorbell without an llp write continues at the link target");
    CHECK(svcu_log_count("S hdma start ch=0 dir=rd mode=ll llp=0x212400000"
                         " first=0") == 1,
          "start line of the second chunk: first=0, same list address");
    CHECK(svcu_log_count("cb=0") == 1,
          "the CB bit of the second chunk is recorded, not checked");
    irq(0, true);

    /* a link element without TCB chains to a second table */
    svcu_msi_clear();
    fill(svcu_ap(AP + 0x9000, 0x30), 0x30, 5);
    ll_data(V_LL, 0, 0, 0x30, AP + 0x9000, V_X + 0x5000);
    ll_link(V_LL, 1, LL_LLP, V_LL + 0x800);
    fill(svcu_ap(AP + 0x9100, 0x30), 0x30, 6);
    ll_data(V_LL + 0x800, 0, 0, 0x30, AP + 0x9100, V_X + 0x5030);
    ll_link(V_LL + 0x800, 1, LL_LLP | LL_TCB, V_LL);
    start(0, true, true, V_LL);
    CHECK(is_pattern(svcu_vram(V_X + 0x5000, 0x30), 0x30, 5) &&
          is_pattern(svcu_vram(V_X + 0x5030, 0x30), 0x30, 6) &&
          svcu_msi_count() == 1,
          "a link element without TCB continues in the next table");
    irq(0, true);

    /* llp as a bus address inside BAR4 (translated through the iATU) */
    svcu_msi_clear();
    fill(svcu_ap(AP + 0xa000, 0x20), 0x20, 8);
    ll_data(V_LL, 0, 0, 0x20, AP + 0xa000, V_X + 0x6000);
    ll_link(V_LL, 1, LL_LLP | LL_TCB, SVCU_BAR4_BASE);
    start(0, true, true, SVCU_BAR4_BASE);
    CHECK(is_pattern(svcu_vram(V_X + 0x6000, 0x20), 0x20, 8) &&
          svcu_msi_count() == 1,
          "llp inside BAR4 is translated with the inbound window");
    irq(0, true);
    svcu_fini();
}

/* --------------------------------------------------------------- errors */

static void t_errors(void)
{
    const SvcuMsi *m;
    int skips;

    env("hdma-errors", NULL);
    ch_config(0, true, 5);
    wr(0, true, R_DOORBELL, 1);
    CHECK(svcu_log_count("X hdma doorbell-disabled ch=0 dir=rd") == 1 &&
          !svcu_msi_count() && rd32(0, true, R_CH_STAT) == 0,
          "doorbell with ch_en = 0 does nothing");

    start(0, true, true, 0);
    m = svcu_msi_last();
    CHECK(svcu_log_count("X hdma abort ch=0 dir=rd why=llp-zero") == 1 &&
          rd32(0, true, R_CH_STAT) == 2 &&
          rd32(0, true, R_INT_STAT) == INT_ABORT && m && m->vector == 5,
          "llp = 0: abort status, abort bit, abort MSI");
    CHECK(irq(0, true) == INT_ABORT, "int_clear clears the abort bit");

    svcu_msi_clear();
    start(0, true, true, 0x700000000);
    CHECK(svcu_log_count("why=llp-not-ram") == 1 && svcu_msi_count() == 1,
          "llp outside the V RAM map: abort why=llp-not-ram");
    irq(0, true);
    svcu_msi_clear();
    start(0, true, true, SVCU_BAR4_BASE + 0x80000);
    CHECK(svcu_log_count("why=llp-untranslated") == 1,
          "llp inside BAR4 without a window: abort why=llp-untranslated");
    irq(0, true);

    /* a link element pointing at itself */
    svcu_msi_clear();
    ll_link(V_LL, 0, LL_LLP, V_LL);
    start(0, true, true, V_LL);
    CHECK(svcu_log_count("X hdma ll-overrun ch=0 dir=rd n=0 loop=1") == 1 &&
          svcu_log_count("why=ll-overrun") == 1,
          "a self link aborts with ll-overrun");
    irq(0, true);

    /*
     * A list of zero-length elements with no end mark: the cursor walks off
     * the end of the 0x10000 list region (2730 elements of 24 bytes fit).
     */
    svcu_msi_clear();
    memset(svcu_vram(V_LL, SVCU_LL_SIZE), 0, SVCU_LL_SIZE);
    start(0, true, true, V_LL);
    CHECK(svcu_log_count("X hdma elem-zero ch=0 dir=rd n=2730") == 1 &&
          svcu_log_count("why=llp-not-ram") == 2,
          "zero-length elements are counted, then the cursor leaves the RAM");
    irq(0, true);

    /* bad element addresses: skipped, the transfer still completes */
    svcu_msi_clear();
    fill(svcu_ap(AP, 0x40), 0x40, 1);
    ll_data(V_LL, 0, 0, 0x40, 0x10, V_X);                   /* AP: no memory */
    ll_data(V_LL, 1, 0, 0x40, SVCU_BAR4_BASE, V_X + 0x40);  /* AP: own BAR */
    ll_data(V_LL, 2, 0, 0x40, AP, 0x700000000);             /* V: not RAM */
    ll_data(V_LL, 3, 0, 0x40, AP, V_X + 0x80);              /* fine */
    ll_link(V_LL, 4, LL_LLP | LL_TCB, V_LL);
    start(0, true, true, V_LL);
    CHECK(svcu_log_count("X hdma elem-skip ch=0 dir=rd i=0 why=ap") == 1 &&
          svcu_log_count("X hdma elem-skip ch=0 dir=rd i=1 why=ap") == 1 &&
          svcu_log_count("X hdma v-miss ch=0 dir=rd i=2") == 1,
          "two AP-side failures and one V-side miss are reported");
    CHECK(svcu_log_count("st=done n=4 bytes=0x40") == 1 &&
          svcu_msi_count() == 1 &&
          is_pattern(svcu_vram(V_X + 0x80, 0x40), 0x40, 1),
          "the transfer completes and the good element landed");
    irq(0, true);

    /* V-side miss on the write channel: the AP gets zeros */
    svcu_msi_clear();
    memset(svcu_ap(AP + 0x2000, 0x40), 0xee, 0x40);
    ll_data(V_LL, 0, 0, 0x40, 0x700000000, AP + 0x2000);
    ll_link(V_LL, 1, LL_LLP | LL_TCB, V_LL);
    ch_config(0, false, 0);
    start(0, false, true, V_LL);
    CHECK(svcu_ap(AP + 0x2000, 1)[0] == 0 &&
          svcu_log_count("X hdma v-miss ch=0 dir=wr i=0") == 1,
          "write channel, V source not RAM: zeros and X v-miss");
    irq(0, false);

    /* injected abort, then a normal transfer */
    svcu_msi_clear();
    CHECK(!strcmp(svcu_hook("x-hdma-abort 0 rd"), "ok 1"), "x-hdma-abort arms");
    ll_data(V_LL, 0, 0, 0x40, AP, V_X + 0x100);
    ll_link(V_LL, 1, LL_LLP | LL_TCB, V_LL);
    start(0, true, true, V_LL);
    CHECK(svcu_log_count("why=inject") == 1 &&
          svcu_vram(V_X + 0x100, 1)[0] == 0,
          "an injected abort moves no data");
    irq(0, true);
    wr(0, true, R_DOORBELL, 1);
    CHECK(is_pattern(svcu_vram(V_X + 0x100, 0x40), 0x40, 1),
          "the transfer after the injected abort works");
    irq(0, true);

    /* AP-side rules of vivian_dma_*: Bus Master off */
    svcu_msi_clear();
    skips = svcu_log_count("X hdma elem-skip");
    svcu_set_bme(false);
    wr(0, true, R_DOORBELL, 1);
    CHECK(svcu_log_count("X hdma elem-skip") == skips + 1 &&
          svcu_log_count("X pci dma-drop why=bme-off") == 1 &&
          svcu_log_count("st=done n=1 bytes=0x0") >= 1,
          "with Bus Master off the element is skipped, the transfer completes");
    svcu_set_bme(true);
    irq(0, true);
    svcu_fini();
}

/* ----------------------------------------------- interrupts, delay, reset */

static void t_int_delay(void)
{
    env("hdma-int-delay", NULL);
    ch_config(0, true, 5);
    ll_data(V_LL, 0, 0, 0x20, AP, V_X);
    ll_link(V_LL, 1, LL_LLP | LL_TCB, V_LL);

    wr(0, true, R_CH_EN, 1);
    wr(0, true, R_CONTROL1, 1);
    wr64(0, true, R_LLP, V_LL);
    wr(0, true, R_INT_SETUP, 0x78 | INT_STOP);
    wr(0, true, R_DOORBELL, 1);
    CHECK(rd32(0, true, R_INT_STAT) == INT_STOP && !svcu_msi_count() &&
          svcu_log_count("msi-skip ch=0 dir=rd kind=stop why=masked") == 1,
          "stop masked in int_setup: status set, no MSI");
    irq(0, true);
    wr(0, true, R_INT_SETUP, 0x50);
    wr(0, true, R_DOORBELL, 1);
    CHECK(!svcu_msi_count() &&
          svcu_log_count("msi-skip ch=0 dir=rd kind=stop why=remote-off") == 1,
          "remote stop enable clear: no MSI");
    irq(0, true);
    wr(0, true, R_INT_SETUP, 0x78);
    wr(0, true, R_MSI_DATA, 0x1234);
    wr(0, true, R_DOORBELL, 1);
    CHECK(svcu_msi_count() == 1 && svcu_msi_last()->vector == -1 &&
          svcu_msi_last()->data == 0x1234 &&
          svcu_log_count("raw=1") == 1,
          "an MSI message of no vector is sent raw");
    irq(0, true);
    ch_config(0, true, 5);

    /* delayed completion */
    svcu_msi_clear();
    CHECK(!strcmp(svcu_hook("x-hdma-delay 5000"), "ok 5000"), "x-hdma-delay");
    wr(0, true, R_DOORBELL, 1);
    CHECK(rd32(0, true, R_CH_STAT) == 1 && rd32(0, true, R_INT_STAT) == 0 &&
          !svcu_msi_count(), "in flight: ch_stat = 1, no interrupt yet");
    wr(0, true, R_DOORBELL, 1);
    CHECK(svcu_log_count("X hdma doorbell-busy ch=0 dir=rd") == 1,
          "a doorbell while in flight is refused");
    svcu_clock_step(4000 * 1000);
    CHECK(rd32(0, true, R_CH_STAT) == 1, "still in flight after 4 ms");
    svcu_clock_step(2000 * 1000);
    CHECK(rd32(0, true, R_CH_STAT) == 3 && svcu_msi_count() == 1,
          "completed after the configured delay");
    irq(0, true);

    svcu_msi_clear();
    wr(0, true, R_DOORBELL, 1);
    wr(0, true, R_CH_EN, 0);
    svcu_clock_step(10000 * 1000);
    CHECK(!svcu_msi_count() && rd32(0, true, R_CH_STAT) == 0 &&
          svcu_log_count("D hdma cancel ch=0 dir=rd why=ch-en") == 1,
          "ch_en = 0 in flight cancels the completion");

    wr(0, true, R_CH_EN, 1);
    wr(0, true, R_DOORBELL, 1);
    svcu_set_link(VIVIAN_LINK_DOWN);
    svcu_clock_step(10000 * 1000);
    CHECK(!svcu_msi_count() &&
          svcu_log_count("D hdma cancel ch=0 dir=rd why=link") == 1,
          "link down in flight cancels the completion");
    svcu_set_link(VIVIAN_LINK_UP);
    wr(0, true, R_DOORBELL, 1);
    CHECK(svcu_log_count("X hdma doorbell-link") == 0,
          "a doorbell with the link up is accepted again");
    svcu_clock_step(10000 * 1000);
    irq(0, true);

    /* reset: registers, counters and the hook-set delay */
    svcu_reset();
    svcu_set_link(VIVIAN_LINK_UP);
    CHECK(rd32(0, true, R_CH_EN) == 0 && rd32(0, true, R_CH_STAT) == 0 &&
          rd32(0, true, R_MSI_DATA) == 0,
          "reset clears the register block");
    CHECK(!strcmp(svcu_hook("x-hdma-delay"), "ok 0") &&
          !strcmp(svcu_hook("x-hdma-state"), "ok"),
          "reset restores the delay property and clears the counters");
    svcu_fini();
}

/* ---------------------------------------------------------------- hooks */

static void t_hooks(void)
{
    env("hdma-hooks", NULL);
    CHECK(g_str_has_prefix(svcu_hook("x-hdma-fill 0x210b00000 0x100 7"),
                           "ok len=0x100 crc=0x") &&
          is_pattern(svcu_vram(V_X, 0x100), 0x100, 7),
          "x-hdma-fill writes the pattern");
    {
        uint8_t want[0x100];
        g_autofree char *a = g_strdup(svcu_hook("x-hdma-sum 0x210b00000 0x100"));
        g_autofree char *e1 = NULL;
        g_autofree char *e2 = NULL;

        fill(want, sizeof(want), 7);
        e1 = g_strdup_printf("ok len=0x100 crc=0x%08x",
                             crc32z(want, sizeof(want)));
        CHECK(!strcmp(a, e1), "x-hdma-sum: crc32 of pattern(7, 0x100) [%s]", a);
        e2 = g_strdup_printf("ok %02x%02x%02x%02x", want[0], want[1], want[2],
                             want[3]);
        CHECK(!strcmp(svcu_hook("x-hdma-peek 0x210b00000 4"), e2),
              "x-hdma-peek [%s]", svcu_hook_last());
    }
    CHECK(!strcmp(svcu_hook("x-hdma-sum 0x1000 16"), "err not-ram") &&
          !strcmp(svcu_hook("x-hdma-sum 0x210b00000"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-sum 0x210b00000 0"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-fill 0x210b00000 16 zzz"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-peek 0x210b00000 65"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-fill"), "err usage"),
          "argument errors of the memory hooks");
    CHECK(!strcmp(svcu_hook("x-hdma-reg 9 wr 0"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-reg 1 xx 0"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-reg 1 wr 0x82"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-reg 1 wr 0x100"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-abort 1"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-delay zzz"), "err usage") &&
          !strcmp(svcu_hook("x-hdma-state 1"), "err usage"),
          "argument errors of the channel hooks");

    /* Vivian-local channel 4 programmed through x-hdma-reg */
    fill(svcu_vram(V_X + 0x1000, 0x40), 0x40, 11);
    memset(svcu_ap(AP, 0x40), 0, 0x40);
    svcu_hook("x-hdma-reg 4 wr 0x0 1");
    svcu_hook("x-hdma-reg 4 wr 0x1c 0x40");
    svcu_hook("x-hdma-reg 4 wr 0x20 0x10b01000");
    svcu_hook("x-hdma-reg 4 wr 0x24 0x2");
    svcu_hook("x-hdma-reg 4 wr 0x28 0x40100000");
    svcu_hook("x-hdma-reg 4 wr 0x2c 0x0");
    svcu_hook("x-hdma-reg 4 wr 0x4 1");
    CHECK(is_pattern(svcu_ap(AP, 0x40), 0x40, 11) &&
          !strcmp(svcu_hook("x-hdma-reg 4 wr 0x80"), "ok 0x3"),
          "x-hdma-reg programs a Vivian-local channel and reads ch_stat");
    CHECK(svcu_log_count("ap-wrote-local-chan") == 0,
          "hook writes are not AP writes (no diagnostic)");
    CHECK(svcu_log_count("msi-skip ch=4 dir=wr kind=stop why=remote-off") == 1,
          "the local channel sends no MSI (no remote enable bit set)");
    {
        g_autofree char *a = g_strdup(svcu_hook("x-hdma-state 4 wr"));
        CHECK(g_str_has_prefix(a, "ok en=1 stat=3 int=0x1 busy=0 db=1 done=1"
                               " abort=0 bytes=0x40"),
              "x-hdma-state of the channel [%s]", a);
    }
    CHECK(!strcmp(svcu_hook("x-hdma-state"), "ok wr4:1/1/0"),
          "x-hdma-state summary [%s]", svcu_hook_last());

    /* the AP touching a Vivian-local channel */
    wr(5, true, R_MSI_DATA, 0x1234);
    CHECK(svcu_log_count("X hdma ap-wrote-local-chan ch=5 dir=rd off=0xa8"
                         " val=0x1234") == 1,
          "AP write to a local channel is reported");
    wr(5, true, R_CH_EN, 0);
    wr(5, true, R_INT_SETUP, 5);
    wr(5, true, R_INT_CLEAR, 5);
    CHECK(svcu_log_count("ap-wrote-local-chan") == 1,
          "the engine-off sequence of the AP driver is exempt");
    svcu_fini();
}

/* 8-bit and 16-bit accesses, status registers, determinism of the records */
static void t_misc(void)
{
    env("hdma-misc", NULL);
    vivian_hdma_write(svcu_s->hdma, 0x08, 0x44332211, 4);
    CHECK(vivian_hdma_read(svcu_s->hdma, 0x08, 1) == 0x11 &&
          vivian_hdma_read(svcu_s->hdma, 0x0a, 2) == 0x4433 &&
          vivian_hdma_read(svcu_s->hdma, 0x08, 4) == 0x44332211,
          "byte and half-word reads of a store register");
    vivian_hdma_write(svcu_s->hdma, 0x09, 0xff, 1);
    CHECK(vivian_hdma_read(svcu_s->hdma, 0x08, 4) == 0x4433ff11,
          "byte write of a store register");
    wr(0, true, R_CH_STAT, 0xffffffff);
    wr(0, true, R_INT_STAT, 0xffffffff);
    CHECK(rd32(0, true, R_CH_STAT) == 0 && rd32(0, true, R_INT_STAT) == 0,
          "ch_stat and int_stat are read-only");
    vivian_hdma_write(svcu_s->hdma, creg(0, true, R_CH_EN),
                      0x0000000100000001ULL, 8);
    CHECK(rd32(0, true, R_CH_EN) == 1,
          "a 64-bit write covers ch_en and doorbell (doorbell: ch_en = 1)");
    CHECK(svcu_log_count("S hdma start ch=0 dir=rd mode=single") == 1 &&
          svcu_log_count("X hdma elem-zero ch=0 dir=rd n=1") == 1,
          "that doorbell started a transfer (transfer_size 0 -> elem-zero)");
    svcu_fini();
}

void svcu_hdma_tests(const char *logdir, int *count, int *fail);

void svcu_hdma_tests(const char *logdir, int *count, int *fail)
{
    g_logdir = logdir;
    g_count = count;
    g_fail = fail;
    t_single();
    t_list();
    t_errors();
    t_int_delay();
    t_hooks();
    t_misc();
}
