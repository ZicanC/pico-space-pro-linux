/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: host-side stage timing of the display path (M5.11).
 * Interface and rules: vivian-timing.h. Measurement only - nothing in the
 * model reads any of this back.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-timing.h"

#define VT_RING 4096                /* records kept: ~17 min at 4 frames/s */
#define VT_THUMB_W 64
#define VT_THUMB_H 36
#define VT_THUMB_N (VT_THUMB_W * VT_THUMB_H)
#define VT_THUMB_EDGE 16            /* rows kept out: marker band, DFS metadata row */
#define VT_THUMB_DIFF 24            /* |dR|+|dG|+|dB| above which a sample changed */
#define VT_PPM_UNKNOWN UINT32_MAX

typedef struct VtRec {
    uint64_t seq;
    int64_t t_in, t_done;
    int64_t frame_no;
    const char *why;                /* NULL = accepted */
    uint32_t change_ppm;            /* VT_PPM_UNKNOWN: no previous thumbnail */
    uint32_t eyes;
    int64_t ns[VIVIAN_T_N];
} VtRec;

struct VivianTiming {
    VivianEPState *s;
    VtRec *ring;
    uint64_t n_rec;                 /* records ever closed */
    uint64_t n_taken, n_drop;
    int64_t total[VIVIAN_T_N];
    VtRec cur;
    bool open;
    uint8_t thumb[VT_THUMB_N * 3];
    bool have_thumb;
};

static const char *const vt_names[VIVIAN_T_N] = {
    [VIVIAN_T_TAP_COPY] = "tap_copy",
    [VIVIAN_T_TAP_MARK] = "tap_mark",
    [VIVIAN_T_HASH] = "hash",
    [VIVIAN_T_FILES] = "files",
    [VIVIAN_T_PREVIEW] = "preview",
    [VIVIAN_T_THUMB] = "thumb",
    [VIVIAN_T_UNFOLD] = "unfold",
    [VIVIAN_T_ALPHA_UNFOLD] = "alpha_unfold",
    [VIVIAN_T_CAMERA] = "camera",
    [VIVIAN_T_BLEND] = "blend",
    [VIVIAN_T_SCREEN] = "screen",
    [VIVIAN_T_EYE_MARK] = "eye_mark",
    [VIVIAN_T_STASH] = "stash",
    [VIVIAN_T_INJECT_COPY] = "inject_copy",
};

const char *vivian_timing_stage_name(unsigned stage)
{
    return stage < VIVIAN_T_N ? vt_names[stage] : "?";
}

static int64_t vt_now(void)
{
    return qemu_clock_get_ns(QEMU_CLOCK_REALTIME);
}

int64_t vivian_timing_t0(VivianTiming *t)
{
    return t ? vt_now() : 0;
}

void vivian_timing_add(VivianTiming *t, VivianTimingStage stage, int64_t t0)
{
    if (!t || !t->open || stage >= VIVIAN_T_N) {
        return;
    }
    t->cur.ns[stage] += vt_now() - t0;
}

void vivian_timing_begin(VivianTiming *t, int64_t t_in)
{
    if (!t) {
        return;
    }
    memset(&t->cur, 0, sizeof(t->cur));
    t->cur.t_in = t_in;
    t->cur.frame_no = -1;
    t->cur.change_ppm = VT_PPM_UNKNOWN;
    t->open = true;
}

void vivian_timing_frame(VivianTiming *t, int64_t frame_no,
                         const uint8_t *rgb, unsigned w, unsigned h)
{
    uint8_t now[VT_THUMB_N * 3];
    unsigned i, j, changed = 0;
    int64_t t0;

    if (!t || !t->open) {
        return;
    }
    t->cur.frame_no = frame_no;
    if (!rgb || w < VT_THUMB_W || h < VT_THUMB_H + 2 * VT_THUMB_EDGE) {
        return;
    }
    t0 = vt_now();
    for (j = 0; j < VT_THUMB_H; j++) {
        unsigned y = VT_THUMB_EDGE +
                     (unsigned)(((uint64_t)j * 2 + 1) * (h - 2 * VT_THUMB_EDGE) /
                                (2ULL * VT_THUMB_H));
        const uint8_t *row = rgb + (size_t)y * w * 3;

        for (i = 0; i < VT_THUMB_W; i++) {
            unsigned x = (unsigned)(((uint64_t)i * 2 + 1) * w / (2ULL * VT_THUMB_W));
            uint8_t *o = now + (j * VT_THUMB_W + i) * 3;

            memcpy(o, row + (size_t)x * 3, 3);
        }
    }
    if (t->have_thumb) {
        for (i = 0; i < VT_THUMB_N; i++) {
            const uint8_t *a = now + i * 3, *b = t->thumb + i * 3;
            int d = abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]);

            if (d > VT_THUMB_DIFF) {
                changed++;
            }
        }
        t->cur.change_ppm = (uint32_t)((uint64_t)changed * 1000000u / VT_THUMB_N);
    }
    memcpy(t->thumb, now, sizeof(now));
    t->have_thumb = true;
    t->cur.ns[VIVIAN_T_THUMB] += vt_now() - t0;
}

void vivian_timing_frame_no(VivianTiming *t, int64_t frame_no)
{
    if (t && t->open) {
        t->cur.frame_no = frame_no;
    }
}

void vivian_timing_eye(VivianTiming *t)
{
    if (t && t->open) {
        t->cur.eyes++;
    }
}

void vivian_timing_end(VivianTiming *t, const char *why)
{
    unsigned k;

    if (!t || !t->open) {
        return;
    }
    t->cur.t_done = vt_now();
    t->cur.why = why;
    t->cur.seq = t->n_rec;
    t->ring[t->n_rec % VT_RING] = t->cur;
    t->n_rec++;
    if (why) {
        t->n_drop++;
    } else {
        t->n_taken++;
    }
    for (k = 0; k < VIVIAN_T_N; k++) {
        t->total[k] += t->cur.ns[k];
    }
    t->open = false;
}

static bool vt_save(VivianTiming *t, const char *path, uint64_t *rows,
                    const char **why)
{
    FILE *fp = fopen(path, "w");
    uint64_t first, i;
    unsigned k;

    if (!fp) {
        *why = "open";
        return false;
    }
    fprintf(fp, "seq,t_in_ns,t_done_ns,frame,status,change_ppm,eyes");
    for (k = 0; k < VIVIAN_T_N; k++) {
        fprintf(fp, ",%s_ns", vt_names[k]);
    }
    fputc('\n', fp);
    first = t->n_rec > VT_RING ? t->n_rec - VT_RING : 0;
    for (i = first; i < t->n_rec; i++) {
        const VtRec *r = &t->ring[i % VT_RING];

        fprintf(fp, "%" PRIu64 ",%" PRId64 ",%" PRId64 ",%" PRId64 ",%s,",
                r->seq, r->t_in, r->t_done, r->frame_no,
                r->why ? r->why : "ok");
        if (r->change_ppm == VT_PPM_UNKNOWN) {
            fputc('-', fp);
        } else {
            fprintf(fp, "%u", r->change_ppm);
        }
        fprintf(fp, ",%u", r->eyes);
        for (k = 0; k < VIVIAN_T_N; k++) {
            fprintf(fp, ",%" PRId64, r->ns[k]);
        }
        fputc('\n', fp);
    }
    *rows = t->n_rec - first;
    if (fclose(fp) != 0) {
        *why = "write";
        return false;
    }
    return true;
}

static void vt_hook(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianTiming *t = opaque;
    g_autofree char *dup = g_strdup(args ? args : "");
    char *sp = strchr(dup, ' ');
    const char *rest = "";

    if (sp) {
        *sp = '\0';
        rest = sp + 1;
    }
    if (g_str_equal(dup, "status")) {
        GString *g = g_string_new(NULL);
        unsigned k;

        g_string_append_printf(g, "ok on=1 recs=%" PRIu64 " kept=%" PRIu64
                               " taken=%" PRIu64 " drops=%" PRIu64,
                               t->n_rec, MIN(t->n_rec, (uint64_t)VT_RING),
                               t->n_taken, t->n_drop);
        for (k = 0; k < VIVIAN_T_N; k++) {
            g_string_append_printf(g, " %s=%" PRId64, vt_names[k], t->total[k]);
        }
        vivian_hook_reply(ctx, "%s", g->str);
        g_string_free(g, true);
    } else if (g_str_equal(dup, "now")) {
        vivian_hook_reply(ctx, "ok %" PRId64, vt_now());
    } else if (g_str_equal(dup, "save")) {
        uint64_t rows = 0;
        const char *why = "";

        if (!rest[0]) {
            vivian_hook_reply(ctx, "err args");
            return;
        }
        if (!vt_save(t, rest, &rows, &why)) {
            vivian_hook_reply(ctx, "err %s", why);
            return;
        }
        vivian_hook_reply(ctx, "ok rows=%" PRIu64, rows);
    } else if (g_str_equal(dup, "reset")) {
        t->n_rec = t->n_taken = t->n_drop = 0;
        memset(t->total, 0, sizeof(t->total));
        t->have_thumb = false;
        t->open = false;
        vivian_hook_reply(ctx, "ok");
    } else {
        vivian_hook_reply(ctx, "unknown");
    }
}

/* ------------------------------------------------------------ lifecycle */

VivianTiming *vivian_timing_new(VivianEPState *s)
{
    VivianTiming *t = g_new0(VivianTiming, 1);

    t->s = s;
    t->ring = g_new0(VtRec, VT_RING);
    return t;
}

/*
 * Called from the device's realize, where the property is known (it is not
 * at instance_init). s->timing stays NULL unless frame-timing=on, and every
 * caller checks for NULL, so with timing off nothing here runs.
 */
bool vivian_timing_realize(VivianEPState *s, Error **errp)
{
    const char *on = s->cfg.frame_timing;

    if (!on || !on[0] || g_str_equal(on, "off")) {
        s->timing = NULL;
        return true;
    }
    if (!g_str_equal(on, "on")) {
        error_setg(errp, "vivian-ep: frame-timing must be 'off' or 'on'");
        return false;
    }
    if (!s->timing) {
        s->timing = vivian_timing_new(s);
    }
    vivian_hooks_register(s->hooks, "timing", vt_hook, s->timing,
                          "timing status|now|save <csv>|reset: host-side "
                          "stage timing of the display path (M5.11)");
    return true;
}

void vivian_timing_free(VivianTiming *t)
{
    if (!t) {
        return;
    }
    g_free(t->ring);
    g_free(t);
}
