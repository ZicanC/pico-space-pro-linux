/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: FAKE boot stage (stage B7).
 * Specification: docs/b7-boot-spec.md section 5; interface: vivian-boot.h;
 * properties, hooks and transcript vocabulary: docs/b7-impl.md.
 *
 * Script (property bl-script, hook x-boot-restart): items separated by ','
 * or '/' (a comma needs doubling on a QEMU command line, a slash does not)
 *   [!]<img>@<addr>[+c][+n][+b<N>]   download request for image <img> to V
 *        address <addr>. +c: command line flag (DR6 bits 15:8 = 1); +b<N>:
 *        DR1 bits 25:24 = N; +n: no reply is expected (implied for <img>
 *        >= 6); "!": sent right after the AP acknowledged the previous
 *        request, without waiting for that request to be closed
 *   s<value>                         status message
 *   x<cmd>                           request with command <cmd> (image 0,
 *                                    address 0); no reply is expected
 *   stall                            stop here: nothing more is sent
 * An item that expects a reply is closed by the reply (checked, verdict) or
 * by bl-reply-timeout; an item that expects none is closed bl-noreply ms
 * after it was sent (verdict fail if a reply with its tag arrived). After
 * the last item the model hands over to the running system.
 *
 * Transcript (stream "boot"):
 *   S boot boot-stage state=<s> [i=] [why=]
 *   S boot boot-req i= kind=dl|status|raw cmd= img= dst= flags= tag= [resend=]
 *   S boot boot-img i= id= dst= len= crc= [cl_len= cl_crc=] n= verdict= [why=]
 *   S boot boot-noreply i= kind= verdict= [why=]
 *   S boot boot-handover mode=keep|relink
 *   X boot boot-unexpected-reply / boot-hdma-unsolicited / boot-hdma-wr /
 *     boot-late-reply / boot-capture-limit / boot-script
 * No payload byte is logged, only lengths and CRC-32 values.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-boot.h"
#include "vivian-hdma.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"
#include "vivian-mbox.h"

#define STREAM              "boot"
#define BOOT_MSI            (VIVIAN_MSI_RX_BASE + VIVIAN_BOOT_CHAN)
#define CMD_DOWNLOAD        1
#define CMD_STATUS          3
#define REPLY_W1            0x01000002u
#define REPLY_W2            0x0000001cu
#define CMDLINE_MAGIC       0x12345678u
#define CMDLINE_MAX         0x7fff8u        /* length must be below this */
#define NR_IMAGES           6

typedef enum BootState {
    BL_OFF = 0,     /* boot-stage=off */
    BL_WAIT,        /* waiting for the start condition */
    BL_ACTIVE,      /* the script runs */
    BL_HANDOVER,    /* script done, bl-handover-delay running */
    BL_STALLED,     /* script ended in "stall" or bl-handover=never */
    BL_FAIL,        /* a check failed and bl-on-fail=stop */
    BL_RUN,         /* running system */
} BootState;

typedef enum BootKind {
    IT_DL,
    IT_STATUS,
    IT_RAW,
    IT_STALL,
} BootKind;

typedef struct BootExtent {
    uint64_t start, end;    /* offsets from the request address */
} BootExtent;

typedef struct BootItem {
    BootKind kind;
    uint32_t img;
    uint64_t addr;
    uint32_t val;           /* status value or raw command */
    uint32_t hi;            /* DR1 bits 25:24 */
    bool cmdline;
    bool expect_none;
    bool burst;
    /* run state */
    bool sent, closed, ok, replied;
    uint32_t tag;
    unsigned resends;
    const char *why;
    uint32_t len, crc, cl_len, cl_crc;
    bool have_cl;
    /* capture */
    GArray *ext;            /* BootExtent, sorted, merged */
    uint8_t *buf;
    uint64_t buf_len;
    uint64_t outside, overlap, limited;
    unsigned n_done, n_abort, n_wr;
} BootItem;

typedef struct BootExpect {
    bool have;
    uint32_t size, crc;
} BootExpect;

struct VivianBoot {
    VivianEPState *s;
    bool on;
    BootState state;
    BootItem item[VIVIAN_BOOT_MAX_ITEMS];
    unsigned n_items, cur;
    uint32_t seq;
    int capture;            /* item receiving HDMA data, -1 = none */
    int inflight;           /* doorbells accepted, completion not yet seen */
    bool want_ack;          /* advance when the AP acknowledged (4,6) */
    bool burst_armed;       /* send the next ("!") item at the next ack */
    unsigned n_ok, n_fail, n_unsol, n_late, n_req;
    BootExpect exp[NR_IMAGES], exp_cl;
    uint32_t crc_table[256];
    QEMUTimer *start_timer, *step_timer, *reply_timer, *hand_timer;
    Notifier link_notifier, mask_notifier;
};

#define BLOG(b, cls, ev, ...) \
    vivian_log_event((b)->s->log, cls, STREAM, ev, __VA_ARGS__)

static void boot_send(VivianBoot *b, unsigned i);
static void boot_advance(VivianBoot *b);

static int64_t now_ns(void)
{
    return qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
}

static uint32_t boot_crc32(VivianBoot *b, uint32_t crc, const uint8_t *p,
                           uint64_t len)
{
    crc = ~crc;
    while (len--) {
        crc = b->crc_table[(crc ^ *p++) & 0xff] ^ (crc >> 8);
    }
    return ~crc;
}

static const char *state_name(BootState st)
{
    switch (st) {
    case BL_WAIT: return "wait";
    case BL_ACTIVE: return "active";
    case BL_HANDOVER: return "handover";
    case BL_STALLED: return "stalled";
    case BL_FAIL: return "fail";
    case BL_RUN: return "run";
    default: return "off";
    }
}

static const char *kind_name(BootKind k)
{
    switch (k) {
    case IT_DL: return "dl";
    case IT_STATUS: return "status";
    case IT_RAW: return "raw";
    default: return "stall";
    }
}

static void boot_set_state(VivianBoot *b, BootState st, const char *why)
{
    if (b->state == st) {
        return;
    }
    b->state = st;
    if (why) {
        BLOG(b, 'S', "boot-stage", "state=%s i=%u why=%s", state_name(st),
             b->cur, why);
    } else {
        BLOG(b, 'S', "boot-stage", "state=%s i=%u", state_name(st), b->cur);
    }
}

/* ------------------------------------------------------------- script */

static void item_clear_run(BootItem *it)
{
    if (it->ext) {
        g_array_free(it->ext, true);
    }
    g_free(it->buf);
    it->ext = NULL;
    it->buf = NULL;
    it->buf_len = 0;
    it->sent = it->closed = it->ok = it->replied = it->have_cl = false;
    it->tag = it->resends = 0;
    it->why = NULL;
    it->len = it->crc = it->cl_len = it->cl_crc = 0;
    it->outside = it->overlap = it->limited = 0;
    it->n_done = it->n_abort = it->n_wr = 0;
}

static void boot_clear_items(VivianBoot *b)
{
    unsigned i;

    for (i = 0; i < b->n_items; i++) {
        item_clear_run(&b->item[i]);
    }
}

static bool parse_u64(const char *w, char **end, uint64_t *v)
{
    if (!g_ascii_isdigit(*w)) {
        return false;
    }
    *v = g_ascii_strtoull(w, end, 0);
    return *end != w;
}

/* Parses one script; on error returns false and names the bad token. */
static bool boot_parse_script(const char *text, BootItem *out, unsigned *n,
                              char **bad)
{
    g_auto(GStrv) tok = g_strsplit_set(text ? text : "", ",/", -1);
    unsigned i, cnt = 0;

    for (i = 0; tok[i]; i++) {
        const char *t = g_strstrip(tok[i]);
        BootItem it = { .kind = IT_DL };
        uint64_t v;
        char *end;

        if (!*t) {
            continue;
        }
        if (cnt >= VIVIAN_BOOT_MAX_ITEMS) {
            goto fail;
        }
        if (!strcmp(t, "stall")) {
            it.kind = IT_STALL;
        } else if (*t == 's' || *t == 'x') {
            if (!parse_u64(t + 1, &end, &v) || *end || v > UINT32_MAX) {
                goto fail;
            }
            it.kind = *t == 's' ? IT_STATUS : IT_RAW;
            it.val = v;
            it.expect_none = true;
        } else {
            if (*t == '!') {
                it.burst = true;
                t++;
            }
            if (!parse_u64(t, &end, &v) || *end != '@' || v > UINT32_MAX) {
                goto fail;
            }
            it.img = v;
            if (it.img >= NR_IMAGES) {
                it.expect_none = true;
            }
            if (!parse_u64(end + 1, &end, &it.addr)) {
                goto fail;
            }
            while (*end == '+') {
                if (end[1] == 'c') {
                    it.cmdline = true;
                    end += 2;
                } else if (end[1] == 'n') {
                    it.expect_none = true;
                    end += 2;
                } else if (end[1] == 'b' && parse_u64(end + 2, &end, &v) &&
                           v <= 3) {
                    it.hi = v;
                } else {
                    goto fail;
                }
            }
            if (*end) {
                goto fail;
            }
        }
        if (it.burst && (!cnt || out[cnt - 1].kind != IT_DL)) {
            goto fail;              /* "!" needs a request to follow */
        }
        out[cnt++] = it;
        continue;
fail:
        *bad = g_strdup(tok[i]);
        return false;
    }
    *n = cnt;
    return true;
}

/*
 * "<img>:<size>:<crc>" entries and "c:<len>:<crc>" (command line text),
 * separated by ',' or '/'; empty = no expectations.
 */
static bool boot_parse_manifest(const char *text, BootExpect *exp,
                                BootExpect *cl, char **bad)
{
    g_auto(GStrv) tok = g_strsplit_set(text ? text : "", ",/", -1);
    unsigned i;

    memset(exp, 0, sizeof(*exp) * NR_IMAGES);
    memset(cl, 0, sizeof(*cl));
    for (i = 0; tok[i]; i++) {
        const char *t = g_strstrip(tok[i]);
        g_auto(GStrv) f = g_strsplit(t, ":", 3);
        BootExpect e = { .have = true };
        uint64_t id = 0, size, crc;
        char *end;

        if (!*t) {
            continue;
        }
        if (g_strv_length(f) != 3 ||
            !parse_u64(f[1], &end, &size) || *end || size > UINT32_MAX ||
            !parse_u64(f[2], &end, &crc) || *end || crc > UINT32_MAX) {
            *bad = g_strdup(t);
            return false;
        }
        e.size = size;
        e.crc = crc;
        if (!strcmp(f[0], "c")) {
            *cl = e;
        } else if (parse_u64(f[0], &end, &id) && !*end && id < NR_IMAGES) {
            exp[id] = e;
        } else {
            *bad = g_strdup(t);
            return false;
        }
    }
    return true;
}

/* -------------------------------------------------------------- capture */

static uint64_t item_window(VivianBoot *b, const BootItem *it)
{
    return (it->cmdline ? VIVIAN_BOOT_CMDLINE_BLK : 0) +
           (uint64_t)b->s->cfg.bl_capture_max;
}

static void item_add_extent(BootItem *it, uint64_t start, uint64_t end)
{
    BootExtent e = { start, end };
    unsigned i = 0;

    if (!it->ext) {
        it->ext = g_array_new(false, false, sizeof(BootExtent));
    }
    while (i < it->ext->len &&
           g_array_index(it->ext, BootExtent, i).end < start) {
        i++;
    }
    /* merge every extent that touches or overlaps [start, end) */
    while (i < it->ext->len &&
           g_array_index(it->ext, BootExtent, i).start <= e.end) {
        BootExtent *x = &g_array_index(it->ext, BootExtent, i);
        uint64_t lo = MAX(x->start, start), hi = MIN(x->end, end);

        if (hi > lo) {
            it->overlap += hi - lo;
        }
        e.start = MIN(e.start, x->start);
        e.end = MAX(e.end, x->end);
        g_array_remove_index(it->ext, i);
    }
    g_array_insert_val(it->ext, i, e);
}

static void boot_tap_data(void *opaque, unsigned ch, uint64_t va,
                          const uint8_t *data, uint64_t len)
{
    VivianBoot *b = opaque;
    BootItem *it;
    uint64_t off, win, keep;

    if (b->capture < 0) {
        return;                     /* counted at the START event */
    }
    it = &b->item[b->capture];
    win = item_window(b, it);
    if (va < it->addr || va - it->addr > UINT64_MAX - len) {
        it->outside += len;
        return;
    }
    off = va - it->addr;
    item_add_extent(it, off, off + len);
    if (off >= win) {
        it->limited += len;
        return;
    }
    keep = MIN(len, win - off);
    it->limited += len - keep;
    if (off + keep > it->buf_len) {
        uint64_t nl = MAX(off + keep, MIN(win, MAX(it->buf_len * 2, 0x10000)));

        it->buf = g_realloc(it->buf, nl);
        memset(it->buf + it->buf_len, 0, nl - it->buf_len);
        it->buf_len = nl;
    }
    memcpy(it->buf + off, data, keep);
}

static void boot_tap_event(void *opaque, unsigned ch, bool rd,
                           VivianHdmaTapEvent ev)
{
    VivianBoot *b = opaque;
    BootItem *it = b->capture >= 0 ? &b->item[b->capture] : NULL;

    if (ev == VIVIAN_HDMA_TAP_START) {
        b->inflight++;
        if (!it) {
            b->n_unsol++;
            BLOG(b, 'X', "boot-hdma-unsolicited", "ch=%u dir=%s i=%u", ch,
                 rd ? "rd" : "wr", b->cur);
        } else if (!rd) {
            it->n_wr++;
            BLOG(b, 'X', "boot-hdma-wr", "ch=%u i=%d", ch, b->capture);
        }
        return;
    }
    if (it && ev == VIVIAN_HDMA_TAP_ABORT) {
        it->n_abort++;
    } else if (it && ev == VIVIAN_HDMA_TAP_DONE) {
        it->n_done++;
    }
    if (b->inflight > 0) {
        b->inflight--;
    }
}

static bool boot_tap_active(void *opaque)
{
    VivianBoot *b = opaque;

    return b->on && b->state != BL_RUN && b->state != BL_OFF;
}

static const VivianHdmaTap boot_tap = {
    .active = boot_tap_active,
    .event = boot_tap_event,
    .rd_data = boot_tap_data,
};

/* ---------------------------------------------------------- verification */

static uint32_t ld32(const uint8_t *p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void item_fail(BootItem *it, const char *why)
{
    if (!it->why) {
        it->why = why;
    }
}

/* the command line block in front of image 4 (spec 5.4 check 4) */
static void boot_check_cmdline(VivianBoot *b, BootItem *it)
{
    const uint8_t *blk = it->buf;
    uint32_t magic, len;
    uint64_t i;

    if (it->buf_len < VIVIAN_BOOT_CMDLINE_BLK) {
        item_fail(it, "cl-missing");
        return;
    }
    magic = ld32(blk);
    len = ld32(blk + 4);
    it->have_cl = true;
    it->cl_len = len;
    if (magic != CMDLINE_MAGIC) {
        item_fail(it, "cl-magic");
        return;
    }
    if (len >= CMDLINE_MAX) {
        item_fail(it, "cl-len");
        return;
    }
    it->cl_crc = boot_crc32(b, 0, blk + 8, len);
    for (i = 8 + (uint64_t)len; i < VIVIAN_BOOT_CMDLINE_BLK; i++) {
        if (blk[i]) {
            item_fail(it, "cl-tail");
            return;
        }
    }
    if (memchr(blk + 8, 0, len)) {
        item_fail(it, "cl-nul");
    }
    if (b->exp_cl.have &&
        (len != b->exp_cl.size || it->cl_crc != b->exp_cl.crc)) {
        item_fail(it, "cl-content");
    }
}

static void boot_verify(VivianBoot *b, unsigned i, int dom, int chan,
                        const VivianIpcMsg *m)
{
    BootItem *it = &b->item[i];
    uint64_t pre = it->cmdline && it->img == 4 ? VIVIAN_BOOT_CMDLINE_BLK : 0;
    uint64_t want_end;
    unsigned next = it->ext ? it->ext->len : 0;
    g_autofree char *cl = NULL;

    it->len = m->w[4];
    want_end = pre + it->len;

    /* 1. order and constants */
    if (dom != VIVIAN_DOM_SCP || chan != 0) {
        item_fail(it, "reply-chan");
    }
    if (m->w[1] != REPLY_W1 || m->w[2] != REPLY_W2 || m->w[5] != 0) {
        item_fail(it, "reply-const");
    }
    if (m->w[3] != it->img) {
        item_fail(it, "reply-img");
    }
    if (b->inflight) {
        item_fail(it, "hdma-in-flight");
    }
    /* 5. channel use, aborts */
    if (it->n_wr) {
        item_fail(it, "hdma-wr");
    }
    if (it->n_abort) {
        item_fail(it, "hdma-abort");
    }
    /* 2. coverage: exactly [0, pre + len), no overlap, nothing outside */
    if (it->outside) {
        item_fail(it, "outside");
    }
    if (it->overlap) {
        item_fail(it, "overlap");
    }
    if (want_end == 0) {
        if (next) {
            item_fail(it, "coverage");
        }
    } else if (next != 1 ||
               g_array_index(it->ext, BootExtent, 0).start != 0 ||
               g_array_index(it->ext, BootExtent, 0).end != want_end) {
        item_fail(it, "coverage");
    }
    /* 4. command line block */
    if (pre) {
        boot_check_cmdline(b, it);
    }
    /* 3. size and content */
    if (it->limited || want_end > it->buf_len) {
        if (!it->why && it->limited) {
            BLOG(b, 'X', "boot-capture-limit", "i=%u bytes=0x%" PRIx64, i,
                 it->limited);
        }
        it->crc = 0;
        if (it->img < NR_IMAGES && b->exp[it->img].have &&
            b->exp[it->img].size != it->len) {
            item_fail(it, "size");
        }
        if (want_end > it->buf_len && !it->limited) {
            item_fail(it, "coverage");
        }
    } else {
        it->crc = boot_crc32(b, 0, it->buf ? it->buf + pre : NULL, it->len);
        if (it->img < NR_IMAGES && b->exp[it->img].have) {
            if (b->exp[it->img].size != it->len) {
                item_fail(it, "size");
            } else if (b->exp[it->img].crc != it->crc) {
                item_fail(it, "crc");
            }
        }
    }
    it->ok = !it->why;
    if (it->have_cl) {
        cl = g_strdup_printf(" cl_len=%u cl_crc=0x%08x", it->cl_len,
                             it->cl_crc);
    }
    BLOG(b, 'S', "boot-img",
         "i=%u id=%u dst=V:0x%" PRIx64 " len=0x%x crc=0x%08x%s n=%u exp=%s "
         "verdict=%s%s%s", i, it->img, it->addr, it->len, it->crc,
         cl ? cl : "", it->n_done,
         it->img < NR_IMAGES && b->exp[it->img].have ? "manifest" : "none",
         it->ok ? "ok" : "fail", it->ok ? "" : " why=", it->ok ? "" : it->why);
}

/* ------------------------------------------------------- state machine */

static void boot_del_timers(VivianBoot *b)
{
    if (b->start_timer) {
        timer_del(b->start_timer);
        timer_del(b->step_timer);
        timer_del(b->reply_timer);
        timer_del(b->hand_timer);
    }
}

static void boot_handover(VivianBoot *b)
{
    VivianEPState *s = b->s;
    bool relink = s->cfg.bl_handover && !strcmp(s->cfg.bl_handover, "relink");

    b->capture = -1;
    boot_set_state(b, BL_RUN, NULL);
    BLOG(b, 'S', "boot-handover", "mode=%s ok=%u fail=%u",
         relink ? "relink" : "keep", b->n_ok, b->n_fail);
    if (relink) {
        /* the running system re-initialises its endpoint controller */
        vivian_link_force_down(s);
        timer_mod(b->hand_timer, now_ns() +
                  (int64_t)s->cfg.bl_relink_ms * SCALE_MS);
        return;
    }
    vivian_ipc_hs_kick(s->ipc);
}

static void boot_hand_timer(void *opaque)
{
    VivianBoot *b = opaque;

    if (b->state == BL_HANDOVER) {
        boot_handover(b);
    } else if (b->state == BL_RUN && vivian_link_is_forced_down(b->s)) {
        vivian_link_force_up(b->s);     /* relink: second half */
        vivian_ipc_hs_kick(b->s->ipc);
    }
}

/* Closes item i with its verdict and decides how to go on. */
static void boot_close(VivianBoot *b, unsigned i)
{
    BootItem *it = &b->item[i];
    VivianEPState *s = b->s;

    it->closed = true;
    if (it->ok) {
        b->n_ok++;
    } else {
        b->n_fail++;
    }
    if ((int)i == b->capture) {
        b->capture = -1;
    }
    if (i != b->cur) {
        return;
    }
    timer_del(b->reply_timer);
    if (!it->ok && (!s->cfg.bl_on_fail || strcmp(s->cfg.bl_on_fail, "continue"))) {
        boot_set_state(b, BL_FAIL, it->why);
        return;
    }
    /* the next step after the gap, and only once the AP took our message */
    timer_mod(b->step_timer, now_ns() +
              (int64_t)s->cfg.bl_req_gap_us * SCALE_US);
}

static void boot_finish(VivianBoot *b)
{
    VivianEPState *s = b->s;

    if (s->cfg.bl_handover && !strcmp(s->cfg.bl_handover, "never")) {
        boot_set_state(b, BL_STALLED, "handover-never");
        return;
    }
    boot_set_state(b, BL_HANDOVER, NULL);
    timer_mod(b->hand_timer, now_ns() +
              (int64_t)s->cfg.bl_handover_delay_ms * SCALE_MS);
}

/* Arms what closes a sent item that is now the current one. */
static void boot_arm_current(VivianBoot *b)
{
    BootItem *it = &b->item[b->cur];
    VivianEPState *s = b->s;

    if (it->expect_none) {
        /* a status needs no settle time; anything else: no reply must come */
        int64_t d = it->kind == IT_STATUS ? 0
                    : (int64_t)s->cfg.bl_noreply_ms * SCALE_MS;

        timer_mod(b->reply_timer, now_ns() + d);
    } else if (s->cfg.bl_reply_timeout_ms) {
        timer_mod(b->reply_timer, now_ns() +
                  (int64_t)s->cfg.bl_reply_timeout_ms * SCALE_MS);
    }
}

static void boot_send(VivianBoot *b, unsigned i)
{
    BootItem *it = &b->item[i];
    uint32_t w[VIVIAN_IPC_WORDS] = { VIVIAN_MSGID_BOOT };
    uint32_t cmd = CMD_DOWNLOAD;
    int r;

    it->tag = ((b->seq++ & 0xff) | (it->cmdline ? 0x100 : 0));
    switch (it->kind) {
    case IT_STATUS:
        cmd = CMD_STATUS;
        w[4] = it->val;
        break;
    case IT_RAW:
        cmd = it->val;
        break;
    default:
        w[3] = it->img;
        w[4] = it->addr;
        w[5] = it->addr >> 32;
        break;
    }
    w[1] = cmd | (it->hi << 24);
    w[2] = REPLY_W2;
    w[6] = it->tag;
    it->sent = true;
    b->n_req++;
    if (it->resends) {
        BLOG(b, 'S', "boot-req",
             "i=%u kind=%s cmd=0x%x img=%u dst=V:0x%" PRIx64 " flags=0x%x "
             "tag=0x%x resend=%u", i, kind_name(it->kind), w[1], w[3],
             it->addr, it->tag >> 8, it->tag, it->resends);
    } else {
        BLOG(b, 'S', "boot-req",
             "i=%u kind=%s cmd=0x%x img=%u dst=V:0x%" PRIx64 " flags=0x%x "
             "tag=0x%x", i, kind_name(it->kind), w[1], w[3], it->addr,
             it->tag >> 8, it->tag);
    }
    if (i == b->cur && it->kind == IT_DL && !it->expect_none) {
        b->capture = i;             /* a "!" item captures once it is current */
    }
    r = vivian_ipc_send(b->s->ipc, VIVIAN_BOOT_CHAN, w, VIVIAN_IPC_WORDS);
    if (r < 0) {
        BLOG(b, 'X', "boot-send", "i=%u err=%d", i, r);
    }
    /* a "!" item follows as soon as the AP acknowledged this message */
    b->burst_armed = i + 1 < b->n_items && b->item[i + 1].burst &&
                     !b->item[i + 1].sent;
    if (i == b->cur) {
        boot_arm_current(b);
    }
}

/* Moves to the next item (step timer, or the ack that was waited for). */
static void boot_advance(VivianBoot *b)
{
    if (b->state != BL_ACTIVE) {
        return;
    }
    if (vivian_mbox_pending(b->s->mbox, VIVIAN_BOOT_CHAN)) {
        b->want_ack = true;         /* (4,6) SEND is not back to 2 yet */
        return;
    }
    b->want_ack = false;
    b->cur++;
    if (b->cur >= b->n_items) {
        boot_finish(b);
        return;
    }
    if (b->item[b->cur].kind == IT_STALL) {
        boot_set_state(b, BL_STALLED, "script");
        return;
    }
    if (b->item[b->cur].sent) {
        /* a "!" item, already on its way */
        if (b->item[b->cur].kind == IT_DL && !b->item[b->cur].expect_none &&
            !b->item[b->cur].closed) {
            b->capture = b->cur;
        }
        if (b->item[b->cur].closed) {
            timer_mod(b->step_timer, now_ns());
        } else {
            boot_arm_current(b);
        }
    } else {
        boot_send(b, b->cur);
    }
}

static void boot_step_timer(void *opaque)
{
    boot_advance(opaque);
}

static void boot_reply_timer(void *opaque)
{
    VivianBoot *b = opaque;
    BootItem *it;
    VivianEPState *s = b->s;

    if (b->state != BL_ACTIVE || b->cur >= b->n_items) {
        return;
    }
    it = &b->item[b->cur];
    if (it->closed) {
        return;
    }
    if (it->expect_none) {
        it->ok = !it->replied;
        if (!it->ok) {
            item_fail(it, "unexpected-reply");
        }
        if (it->kind != IT_STATUS) {
            BLOG(b, 'S', "boot-noreply", "i=%u kind=%s verdict=%s%s%s", b->cur,
                 kind_name(it->kind), it->ok ? "ok" : "fail",
                 it->ok ? "" : " why=", it->ok ? "" : it->why);
        }
        boot_close(b, b->cur);
        return;
    }
    if (s->cfg.bl_on_timeout && !strcmp(s->cfg.bl_on_timeout, "resend") &&
        it->resends < s->cfg.bl_resend_max) {
        unsigned n = it->resends + 1;

        item_clear_run(it);
        it->resends = n;
        boot_send(b, b->cur);
        return;
    }
    item_fail(it, "reply-timeout");
    it->ok = false;
    BLOG(b, 'S', "boot-img", "i=%u id=%u dst=V:0x%" PRIx64 " verdict=fail "
         "why=%s", b->cur, it->img, it->addr, it->why);
    boot_close(b, b->cur);
}

/* AP -> V message with our msg_id */
static void boot_msg(void *opaque, int dom, int chan, const VivianIpcMsg *m)
{
    VivianBoot *b = opaque;
    unsigned i;

    if (b->state == BL_RUN || b->state == BL_OFF) {
        b->n_late++;
        BLOG(b, 'X', "boot-late-reply", "d=%d c=%d img=%u", dom, chan,
             m->w[3]);
        return;
    }
    /* the newest open request with this tag */
    for (i = b->n_items; i-- > 0; ) {
        BootItem *it = &b->item[i];

        if (!it->sent || it->closed || it->kind != IT_DL ||
            it->tag != m->w[6]) {
            continue;
        }
        if (it->expect_none) {
            it->replied = true;
            BLOG(b, 'X', "boot-unexpected-reply", "i=%u img=%u len=0x%x", i,
                 m->w[3], m->w[4]);
            return;
        }
        it->replied = true;
        boot_verify(b, i, dom, chan, m);
        boot_close(b, i);
        return;
    }
    b->n_unsol++;
    BLOG(b, 'X', "boot-unexpected-reply", "tag=0x%x img=%u len=0x%x", m->w[6],
         m->w[3], m->w[4]);
    /* a reply with a wrong tag still answers the open request, wrongly */
    if (b->state == BL_ACTIVE && b->cur < b->n_items) {
        BootItem *it = &b->item[b->cur];

        if (it->sent && !it->closed && it->kind == IT_DL &&
            !it->expect_none) {
            item_fail(it, "reply-tag");
            it->replied = true;
            boot_verify(b, b->cur, dom, chan, m);
            boot_close(b, b->cur);
        }
    }
}

void vivian_boot_ap_ack(VivianBoot *b, unsigned chan)
{
    if (!b || !b->on || chan != VIVIAN_BOOT_CHAN || b->state != BL_ACTIVE) {
        return;
    }
    if (b->burst_armed) {
        b->burst_armed = false;
        boot_send(b, b->cur + 1);
        return;
    }
    if (b->want_ack) {
        /* vivian-mbox still counts the message it is acknowledging */
        b->want_ack = false;
        timer_mod(b->step_timer, now_ns());
    }
}

bool vivian_boot_hs_allowed(VivianBoot *b)
{
    return !b || !b->on || b->state == BL_RUN;
}

/* ------------------------------------------------------ start condition */

static bool boot_can_start(VivianBoot *b)
{
    VivianEPState *s = b->s;

    if (!vivian_link_is_up(s)) {
        return false;
    }
    /* with a start delay the request may be earlier than the AP's driver */
    return s->cfg.bl_start_delay_ms || !vivian_msi_is_masked(s, BOOT_MSI);
}

static void boot_start(VivianBoot *b)
{
    if (b->state != BL_WAIT || !b->n_items) {
        return;
    }
    boot_set_state(b, BL_ACTIVE, NULL);
    if (b->item[b->cur].kind == IT_STALL) {
        boot_set_state(b, BL_STALLED, "script");
        return;
    }
    item_clear_run(&b->item[b->cur]);
    boot_send(b, b->cur);
}

static void boot_check_start(VivianBoot *b)
{
    VivianEPState *s = b->s;

    if (b->state != BL_WAIT || !boot_can_start(b)) {
        return;
    }
    if (s->cfg.bl_start_delay_ms) {
        if (!timer_pending(b->start_timer)) {
            timer_mod(b->start_timer, now_ns() +
                      (int64_t)s->cfg.bl_start_delay_ms * SCALE_MS);
        }
        return;
    }
    boot_start(b);
}

static void boot_start_timer(void *opaque)
{
    VivianBoot *b = opaque;

    if (vivian_link_is_up(b->s)) {
        boot_start(b);
    }
}

static void boot_link_event(Notifier *n, void *data)
{
    VivianBoot *b = container_of(n, VivianBoot, link_notifier);
    const VivianLinkEvent *ev = data;

    if (b->state == BL_RUN || b->state == BL_OFF) {
        return;
    }
    if (ev->new_state == VIVIAN_LINK_UP) {
        boot_check_start(b);
        return;
    }
    if (ev->new_state != VIVIAN_LINK_DOWN) {
        return;
    }
    /* the loader lost its link: the current request starts over later */
    timer_del(b->start_timer);
    if (b->state == BL_ACTIVE || b->state == BL_HANDOVER) {
        timer_del(b->step_timer);
        timer_del(b->reply_timer);
        timer_del(b->hand_timer);
        b->want_ack = b->burst_armed = false;
        b->capture = -1;
        b->inflight = 0;
        if (b->cur >= b->n_items) {
            b->cur = b->n_items - 1;
        }
        boot_set_state(b, BL_WAIT, "link");
    }
}

static void boot_mask_event(Notifier *n, void *data)
{
    VivianBoot *b = container_of(n, VivianBoot, mask_notifier);
    const VivianMsiMaskEvent *ev = data;

    if (ev->vector == BOOT_MSI && !ev->masked) {
        boot_check_start(b);
    }
}

/* Back to the first item of the script. */
static void boot_restart(VivianBoot *b)
{
    boot_del_timers(b);
    boot_clear_items(b);
    b->cur = 0;
    b->seq = 0;
    b->capture = -1;
    b->inflight = 0;
    b->want_ack = b->burst_armed = false;
    b->n_ok = b->n_fail = b->n_unsol = b->n_late = b->n_req = 0;
    b->state = BL_WAIT;
    BLOG(b, 'S', "boot-stage", "state=wait i=0 items=%u", b->n_items);
    boot_check_start(b);
}

/* ---------------------------------------------------------------- hooks */

static void hook_state(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianBoot *b = opaque;

    vivian_hook_reply(ctx, "ok state=%s i=%u/%u req=%u ok=%u fail=%u "
                      "unsol=%u late=%u inflight=%d", state_name(b->state),
                      b->cur, b->n_items, b->n_req, b->n_ok, b->n_fail,
                      b->n_unsol, b->n_late, b->inflight);
}

static void hook_result(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianBoot *b = opaque;
    const BootItem *it;
    uint64_t i;
    char *end;

    if (!args || !parse_u64(args, &end, &i) || *end || i >= b->n_items) {
        vivian_hook_reply(ctx, "err usage");
        return;
    }
    it = &b->item[i];
    vivian_hook_reply(ctx, "ok kind=%s img=%u sent=%d closed=%d verdict=%s "
                      "why=%s len=0x%x crc=0x%08x cl_len=%u cl_crc=0x%08x "
                      "resends=%u done=%u", kind_name(it->kind), it->img,
                      it->sent, it->closed,
                      !it->closed ? "open" : it->ok ? "ok" : "fail",
                      it->why ? it->why : "-", it->len, it->crc, it->cl_len,
                      it->cl_crc, it->resends, it->n_done);
}

static void hook_restart(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianBoot *b = opaque;

    if (args && *args) {
        BootItem tmp[VIVIAN_BOOT_MAX_ITEMS];
        g_autofree char *bad = NULL;
        unsigned n = 0;

        if (!boot_parse_script(args, tmp, &n, &bad) || !n) {
            vivian_hook_reply(ctx, "err script %s", bad ? bad : "empty");
            return;
        }
        boot_clear_items(b);
        memcpy(b->item, tmp, sizeof(tmp[0]) * n);
        b->n_items = n;
    }
    boot_restart(b);
    vivian_hook_reply(ctx, "ok %u", b->n_items);
}

static void hook_manifest(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianBoot *b = opaque;
    BootExpect exp[NR_IMAGES], cl;
    g_autofree char *bad = NULL;

    if (!boot_parse_manifest(args, exp, &cl, &bad)) {
        vivian_hook_reply(ctx, "err manifest %s", bad);
        return;
    }
    memcpy(b->exp, exp, sizeof(exp));
    b->exp_cl = cl;
    vivian_hook_reply(ctx, "ok");
}

/* ------------------------------------------------------------ lifecycle */

VivianBoot *vivian_boot_new(VivianEPState *s)
{
    VivianBoot *b = g_new0(VivianBoot, 1);
    unsigned i, k;

    b->s = s;
    b->capture = -1;
    for (i = 0; i < 256; i++) {
        uint32_t c = i;

        for (k = 0; k < 8; k++) {
            c = (c & 1) ? 0xedb88320u ^ (c >> 1) : c >> 1;
        }
        b->crc_table[i] = c;
    }
    return b;
}

static bool one_of(const char *v, const char *a, const char *b2,
                   const char *c)
{
    return !v || !strcmp(v, a) || (b2 && !strcmp(v, b2)) ||
           (c && !strcmp(v, c));
}

bool vivian_boot_realize(VivianBoot *b, Error **errp)
{
    VivianEPState *s = b->s;
    VivianConfig *c = &s->cfg;
    g_autofree char *bad = NULL;
    VivianHooks *h = s->hooks;

    if (!c->boot_stage) {
        return true;                /* nothing registered, nothing changes */
    }
    if (!one_of(c->bl_handover, "keep", "relink", "never") ||
        !one_of(c->bl_on_timeout, "fail", "resend", NULL) ||
        !one_of(c->bl_on_fail, "stop", "continue", NULL)) {
        error_setg(errp, "vivian-ep: bl-handover must be keep|relink|never, "
                   "bl-on-timeout fail|resend, bl-on-fail stop|continue");
        return false;
    }
    if (!boot_parse_script(c->bl_script ? c->bl_script
                                        : VIVIAN_BOOT_DEF_SCRIPT,
                           b->item, &b->n_items, &bad) || !b->n_items) {
        error_setg(errp, "vivian-ep: bad bl-script item '%s'",
                   bad ? bad : "(empty)");
        return false;
    }
    if (!boot_parse_manifest(c->bl_manifest, b->exp, &b->exp_cl, &bad)) {
        error_setg(errp, "vivian-ep: bad bl-manifest entry '%s'", bad);
        return false;
    }
    b->on = true;
    b->state = BL_WAIT;
    b->start_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, boot_start_timer, b);
    b->step_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, boot_step_timer, b);
    b->reply_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, boot_reply_timer, b);
    b->hand_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, boot_hand_timer, b);
    b->link_notifier.notify = boot_link_event;
    vivian_link_notifier_add(s, &b->link_notifier);
    b->mask_notifier.notify = boot_mask_event;
    vivian_msi_mask_notifier_add(s, &b->mask_notifier);
    vivian_ipc_register_msgid(s->ipc, VIVIAN_MSGID_BOOT, boot_msg, b);
    vivian_hdma_set_tap(s->hdma, &boot_tap, b);
    vivian_hooks_register(h, "x-boot-state", hook_state, b,
                          "x-boot-state: boot stage state and counters");
    vivian_hooks_register(h, "x-boot-result", hook_result, b,
                          "x-boot-result <i>: verdict of script item i");
    vivian_hooks_register(h, "x-boot-restart", hook_restart, b,
                          "x-boot-restart [script]: run the boot stage again");
    vivian_hooks_register(h, "x-boot-manifest", hook_manifest, b,
                          "x-boot-manifest <img:size:crc,...,c:len:crc>");
    return true;
}

void vivian_boot_reset(VivianBoot *b)
{
    if (!b->on) {
        return;
    }
    /* the link is down at reset: the stage starts with the next link up */
    boot_restart(b);
}

void vivian_boot_stop_timers(VivianBoot *b)
{
    boot_del_timers(b);
}

void vivian_boot_free(VivianBoot *b)
{
    if (!b) {
        return;
    }
    boot_clear_items(b);
    if (b->start_timer) {
        timer_free(b->start_timer);
        timer_free(b->step_timer);
        timer_free(b->reply_timer);
        timer_free(b->hand_timer);
    }
    g_free(b);
}
