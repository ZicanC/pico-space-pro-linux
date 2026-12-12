/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: the independent CPU eye backend (stage B13).
 * Specification: docs/b13-eye-backend.md. Interface: vivian-eyes.h.
 *
 * One input frame in, two panel frames out:
 *
 *   vivian-frame (tap)  ->  ey_sink()  ->  region cut  ->  panel fit
 *                                       ->  marker band (eyeL / eyeR)
 *                                       ->  optional visible corner tag
 *                                       ->  vivian_frame_emit()
 *
 * Nothing here is interpolated unless frame-eye-fit=nearest is asked for, so
 * the default path is exact: every output pixel is a copy of an input pixel or
 * black padding, which is what lets the tests compare pixel values by hand.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "vivian-ep.h"
#include "vivian-eyes.h"
#include "vivian-frame.h"
#include "vivian-hooks.h"
#include "vivian-log.h"

#define MOD "vivian-eyes"

struct VivianEyes {
    VivianEPState *s;
    bool realized;
    bool enabled;

    VivianEyeSplit split;
    VivianEyeLink link;
    const VivianEyeUnfoldOps *unfold;
    VivianEyeDfs *dfs;              /* non-NULL only with unfold=dfs */
    VivianEyeUnfoldOps dfs_ops;
    unsigned panel_w, panel_h;      /* 0 = the region's own size */
    uint64_t n_geom;                /* inputs whose size was not the DPU one */
    bool nearest;                   /* frame-eye-fit=nearest */
    bool tag;

    VivianEyeFault fault;
    unsigned fault_left;

    /* the previous input frame, for the "stale" fault */
    uint8_t *prev;
    size_t prev_len;
    unsigned prev_w, prev_h;
    int64_t prev_frame_no;
    bool have_prev;

    uint8_t *out;                   /* one panel's canonical rows */
    size_t out_len;

    uint64_t n_in, n_out, n_skip;
};

static const char *ey_split_name(VivianEyeSplit v)
{
    switch (v) {
    case VIVIAN_EYE_SPLIT_SAME: return "same";
    case VIVIAN_EYE_SPLIT_TB:   return "tb";
    case VIVIAN_EYE_SPLIT_LR:
    default:                    return "lr";
    }
}

static const char *ey_fault_name(VivianEyeFault v)
{
    switch (v) {
    case VIVIAN_EYE_FAULT_DROP:  return "drop";
    case VIVIAN_EYE_FAULT_STALE: return "stale";
    case VIVIAN_EYE_FAULT_SWAP:  return "swap";
    case VIVIAN_EYE_FAULT_NONE:
    default:                     return "none";
    }
}

/* One X line per reason, with a running count, like the frame tap does. */
static void ey_skip(VivianEyes *e, const char *why)
{
    g_autofree char *key = g_strdup_printf("eyes:skip:%s", why);

    e->n_skip++;
    if (vivian_log_once(e->s->log, key)) {
        VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "skip", "why=%s n=%" PRIu64,
               why, e->n_skip);
    }
}

static uint8_t *ey_buf(VivianEyes *e, size_t need)
{
    if (e->out_len < need) {
        e->out = g_realloc(e->out, need);
        e->out_len = need;
    }
    return e->out;
}

static const char *ey_link_name(VivianEyeLink v)
{
    return v == VIVIAN_EYE_LINK_DPU ? "dpu" : "bypass";
}

/* ---------------------------------------------------------- unfold stage */

/*
 * The DPU link's nominal geometry, from docs/display-plan.md row B16. These
 * are frame sizes, not DFS format values: no partition, scale, block size or
 * metadata layout is implied by them.
 */
#define EY_DPU_IN_W   4160u
#define EY_DPU_IN_H   2176u
#define EY_DPU_PANEL_W 3552u
#define EY_DPU_PANEL_H 3840u

static void ey_copy_crop(const uint8_t *src, unsigned sw,
                         unsigned rx, unsigned ry, unsigned rw, unsigned rh,
                         uint8_t *dst, unsigned pw, unsigned ph);

/*
 * passthrough: the region lands in the panel's top left corner, cropped when
 * it is larger and padded with black when it is smaller. It performs NO
 * transform - it exists so that the DPU entry, the plumbing and the tests can
 * run before the format is known. A picture it produces is not a decoded eye
 * image and must not be reported as one.
 */
static bool ey_unfold_passthrough(void *opaque, bool right,
                                  const uint8_t *src, unsigned sw, unsigned sh,
                                  unsigned rx, unsigned ry,
                                  unsigned rw, unsigned rh,
                                  uint8_t *dst, unsigned pw, unsigned ph)
{
    (void)opaque; (void)right; (void)sh;
    ey_copy_crop(src, sw, rx, ry, rw, rh, dst, pw, ph);
    return true;
}

static const VivianEyeUnfoldOps ey_unfold_passthrough_ops = {
    .name = "passthrough",
    .run = ey_unfold_passthrough,
    .opaque = NULL,
};

/* --------------------------------------------------------------- regions */

/*
 * The region of the input frame that belongs to one eye. ASSUMPTION: which
 * layout the real link uses is not established (docs/b13-eye-backend.md
 * section 2). An odd width / height leaves the middle column / row out of
 * both eyes; that is recorded rather than rounded away.
 */
static bool ey_region(VivianEyes *e, bool right, unsigned w, unsigned h,
                      unsigned *rx, unsigned *ry, unsigned *rw, unsigned *rh)
{
    switch (e->split) {
    case VIVIAN_EYE_SPLIT_SAME:
        *rx = 0; *ry = 0; *rw = w; *rh = h;
        break;
    case VIVIAN_EYE_SPLIT_TB:
        *rx = 0; *rw = w; *rh = h / 2;
        *ry = right ? h - *rh : 0;
        break;
    case VIVIAN_EYE_SPLIT_LR:
    default:
        *ry = 0; *rh = h; *rw = w / 2;
        *rx = right ? w - *rw : 0;
        break;
    }
    return *rw >= 1 && *rh >= 1;
}

/*
 * Copy the region into the panel. "crop": aligned at the top left, cropped
 * when the region is larger and padded with black when it is smaller, so
 * every output pixel is either an input pixel or black. "nearest": nearest
 * neighbour, with the sample point at the centre of the output pixel.
 */
/* Top-left aligned copy: crop what does not fit, pad the rest with black. */
static void ey_copy_crop(const uint8_t *src, unsigned sw,
                         unsigned rx, unsigned ry, unsigned rw, unsigned rh,
                         uint8_t *dst, unsigned pw, unsigned ph)
{
    unsigned y;

    memset(dst, 0, (size_t)pw * ph * 3);
    for (y = 0; y < ph && y < rh; y++) {
        const uint8_t *s = src + ((size_t)(ry + y) * sw + rx) * 3;

        memcpy(dst + (size_t)y * pw * 3, s, (size_t)MIN(pw, rw) * 3);
    }
}

static void ey_fit(VivianEyes *e, const uint8_t *src, unsigned sw,
                   unsigned rx, unsigned ry, unsigned rw, unsigned rh,
                   uint8_t *dst, unsigned pw, unsigned ph)
{
    unsigned y, x;

    if (!e->nearest) {
        ey_copy_crop(src, sw, rx, ry, rw, rh, dst, pw, ph);
        return;
    }
    for (y = 0; y < ph; y++) {
        unsigned sy = ry + (unsigned)(((uint64_t)y * 2 + 1) * rh / (2ULL * ph));
        const uint8_t *s;

        if (sy >= ry + rh) {
            sy = ry + rh - 1;
        }
        s = src + (size_t)sy * sw * 3;
        for (x = 0; x < pw; x++) {
            unsigned sx = rx + (unsigned)(((uint64_t)x * 2 + 1) * rw /
                                          (2ULL * pw));
            uint8_t *d = dst + ((size_t)y * pw + x) * 3;

            if (sx >= rx + rw) {
                sx = rx + rw - 1;
            }
            d[0] = s[sx * 3 + 0];
            d[1] = s[sx * 3 + 1];
            d[2] = s[sx * 3 + 2];
        }
    }
}

/*
 * The visible tag: asymmetric so that a swap, a mirror or a rotation shows up
 * in the picture itself. One filled square at the top left for the left eye,
 * two for the right eye, each VIVIAN_FRAME_MARK_CELL_DEF pixels, drawn below
 * the marker band so the two never overlap. The tag follows the CONTENT, so
 * under the "swap" fault the left panel carries the right eye's tag - which is
 * exactly what an eye-order bug looks like from the outside.
 */
static void ey_tag(uint8_t *rgb, unsigned w, unsigned h, bool right)
{
    const unsigned c = VIVIAN_FRAME_MARK_CELL_DEF;
    unsigned n = right ? 2 : 1;
    unsigned i, y, x;

    for (i = 0; i < n; i++) {
        unsigned x0 = i * 2 * c;

        for (y = c; y < 2 * c && y < h; y++) {
            for (x = x0; x < x0 + c && x < w; x++) {
                uint8_t *p = rgb + ((size_t)y * w + x) * 3;

                p[0] = p[1] = p[2] = 0xff;
            }
        }
    }
}

/* ------------------------------------------------------------- the sink */

static bool ey_one(VivianEyes *e, const VivianFrameInfo *in, bool right,
                   const uint8_t *src, unsigned sw, unsigned sh,
                   int64_t frame_no)
{
    unsigned rx, ry, rw, rh, pw, ph;
    bool content_right = right;
    uint8_t *dst;

    if (e->fault == VIVIAN_EYE_FAULT_SWAP && e->fault_left) {
        content_right = !right;
    }
    if (!ey_region(e, content_right, sw, sh, &rx, &ry, &rw, &rh)) {
        ey_skip(e, "region");
        return false;
    }
    if (e->panel_w) {
        pw = e->panel_w;
        ph = e->panel_h;
    } else if (e->link == VIVIAN_EYE_LINK_DPU) {
        pw = EY_DPU_PANEL_W;
        ph = EY_DPU_PANEL_H;
    } else {
        pw = rw;
        ph = rh;
    }
    if (pw < 1 || ph < 1 || pw > VIVIAN_FRAME_MAX_DIM ||
        ph > VIVIAN_FRAME_MAX_DIM) {
        ey_skip(e, "panel");
        return false;
    }
    dst = ey_buf(e, (size_t)pw * ph * 3);
    if (e->link == VIVIAN_EYE_LINK_DPU) {
        /*
         * The DPU path always goes through the unfold stage, even when that
         * stage does nothing yet: the plumbing is what is being tested here.
         */
        if (!e->unfold->run(e->unfold->opaque, content_right, src, sw, sh,
                            rx, ry, rw, rh, dst, pw, ph)) {
            ey_skip(e, "unfold");
            return false;
        }
    } else {
        ey_fit(e, src, sw, rx, ry, rw, rh, dst, pw, ph);
    }

    /*
     * The frame number and the eye go into the pixels, with the same marker
     * the compositor draws (docs/b11-frame-interface.md section 3). The band
     * describes the PANEL (eyeL on the left panel even when the content was
     * swapped); the tag describes the CONTENT. The band needs 64 cells of
     * room; a panel narrower than that gets none, and the evidence table then
     * records the output with frame_no_src=none.
     */
    if (frame_no >= 0 && pw >= VIVIAN_FRAME_MARK_CELLS *
                               VIVIAN_FRAME_MARK_CELL_DEF &&
        ph >= VIVIAN_FRAME_MARK_CELL_DEF) {
        vivian_frame_mark_draw(dst, pw, ph, VIVIAN_FRAME_MARK_CELL_DEF, false,
                               right ? VIVIAN_FRAME_EYE_R : VIVIAN_FRAME_EYE_L,
                               (uint32_t)frame_no, 0);
    }
    if (e->tag) {
        ey_tag(dst, pw, ph, content_right);
    }
    return vivian_frame_emit(e->s->frame,
                             right ? VIVIAN_FRAME_EYE_R : VIVIAN_FRAME_EYE_L,
                             in, pw, ph, dst);
}

static int ey_sink(void *opaque, const VivianFrameInfo *in, const uint8_t *rgb)
{
    VivianEyes *e = opaque;
    const uint8_t *src = rgb;
    unsigned sw = in->width, sh = in->height;
    int64_t frame_no = in->frame_no;
    bool stale = false, swap = false;
    size_t need;

    if (!e->enabled) {
        ey_skip(e, "off");
        return 0;
    }
    e->n_in++;
    /*
     * In dpu mode the plan's nominal input is EY_DPU_IN_W x EY_DPU_IN_H. A
     * different size is a fact worth recording, not a reason to refuse the
     * frame: the eye regions are still halves of whatever arrived.
     */
    if (e->link == VIVIAN_EYE_LINK_DPU &&
        (sw != EY_DPU_IN_W || sh != EY_DPU_IN_H)) {
        e->n_geom++;
        if (vivian_log_once(e->s->log, "eyes:geom")) {
            VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "eyes-geom",
                   "why=unexpected got=%ux%u want=%ux%u n=%" PRIu64,
                   sw, sh, EY_DPU_IN_W, EY_DPU_IN_H, e->n_geom);
        }
    }

    if (e->fault_left) {
        switch (e->fault) {
        case VIVIAN_EYE_FAULT_DROP:
            e->fault_left--;
            ey_skip(e, "drop");
            return 0;
        case VIVIAN_EYE_FAULT_STALE:
            if (!e->have_prev) {
                /*
                 * Nothing has been shown yet, so there is nothing to freeze
                 * on: pass this frame through (and stash it) so that a fault
                 * armed before the first frame freezes the panels from the
                 * second one on instead of producing nothing at all.
                 */
                ey_skip(e, "stale-none");
                break;
            }
            src = e->prev;
            sw = e->prev_w;
            sh = e->prev_h;
            frame_no = e->prev_frame_no;
            stale = true;
            break;
        case VIVIAN_EYE_FAULT_SWAP:
            swap = true;
            break;
        case VIVIAN_EYE_FAULT_NONE:
        default:
            break;
        }
    }

    VLOG_S(e->s->log, VIVIAN_STREAM_FRAME, "eyes",
           "frame=%" PRId64 " in=%" PRId64 " split=%s swap=%d stale=%d",
           frame_no, in->frame_no, ey_split_name(e->split), swap, stale);

    if (ey_one(e, in, false, src, sw, sh, frame_no)) {
        e->n_out++;
    }
    if (ey_one(e, in, true, src, sw, sh, frame_no)) {
        e->n_out++;
    }
    if (e->fault_left) {
        e->fault_left--;
    }

    /* Stash this input for a later "stale" fault - the real frame, never a
     * replayed one, so arming the fault twice in a row cannot chain. */
    if (!stale) {
        need = (size_t)in->width * in->height * 3;
        if (e->prev_len < need) {
            e->prev = g_realloc(e->prev, need);
            e->prev_len = need;
        }
        memcpy(e->prev, rgb, need);
        e->prev_w = in->width;
        e->prev_h = in->height;
        e->prev_frame_no = in->frame_no;
        e->have_prev = true;
    }
    return 0;
}

/* --------------------------------------------------------------- hooks */

static bool ey_parse_split(const char *v, VivianEyeSplit *out)
{
    if (g_str_equal(v, "lr")) {
        *out = VIVIAN_EYE_SPLIT_LR;
    } else if (g_str_equal(v, "same")) {
        *out = VIVIAN_EYE_SPLIT_SAME;
    } else if (g_str_equal(v, "tb")) {
        *out = VIVIAN_EYE_SPLIT_TB;
    } else {
        return false;
    }
    return true;
}

static void ey_hook(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianEyes *e = opaque;
    g_autofree char *dup = g_strdup(args ? args : "");
    char *sp = strchr(dup, ' ');
    const char *rest = "";

    if (sp) {
        *sp = '\0';
        rest = sp + 1;
    }
    if (g_str_equal(dup, "status")) {
        char panel[32];

        if (e->panel_w) {
            snprintf(panel, sizeof(panel), "%ux%u", e->panel_w, e->panel_h);
        } else {
            snprintf(panel, sizeof(panel), "auto");
        }
        vivian_hook_reply(ctx, "ok on=%d split=%s panel=%s fit=%s tag=%d "
                          "link=%s unfold=%s in=%" PRIu64 " out=%" PRIu64
                          " skipped=%" PRIu64 " geom=%" PRIu64
                          " fault=%s:%u",
                          e->enabled, ey_split_name(e->split), panel,
                          e->nearest ? "nearest" : "crop", e->tag,
                          ey_link_name(e->link), e->unfold->name,
                          e->n_in, e->n_out, e->n_skip, e->n_geom,
                          ey_fault_name(e->fault), e->fault_left);
    } else if (g_str_equal(dup, "dfs")) {
        char buf[256];

        if (!e->dfs) {
            vivian_hook_reply(ctx, "ok dfs=off");
        } else {
            vivian_eye_dfs_status(e->dfs, buf, sizeof(buf));
            vivian_hook_reply(ctx, "ok %s", buf);
        }
    } else if (g_str_equal(dup, "on") || g_str_equal(dup, "off")) {
        e->enabled = g_str_equal(dup, "on");
        vivian_hook_reply(ctx, "ok");
    } else if (g_str_equal(dup, "split")) {
        VivianEyeSplit v;

        if (!rest[0] || !ey_parse_split(rest, &v)) {
            vivian_hook_reply(ctx, "err arg");
            return;
        }
        e->split = v;
        vivian_hook_reply(ctx, "ok");
    } else if (g_str_equal(dup, "tag")) {
        if (g_str_equal(rest, "on")) {
            e->tag = true;
        } else if (g_str_equal(rest, "off")) {
            e->tag = false;
        } else {
            vivian_hook_reply(ctx, "err arg");
            return;
        }
        vivian_hook_reply(ctx, "ok");
    } else if (g_str_equal(dup, "fault")) {
        g_autofree char *kind = g_strdup(rest);
        char *sp2 = strchr(kind, ' ');
        unsigned long n = 1;
        VivianEyeFault f;

        if (sp2) {
            *sp2 = '\0';
            n = strtoul(sp2 + 1, NULL, 10);
        }
        if (g_str_equal(kind, "none")) {
            f = VIVIAN_EYE_FAULT_NONE;
            n = 0;
        } else if (g_str_equal(kind, "drop")) {
            f = VIVIAN_EYE_FAULT_DROP;
        } else if (g_str_equal(kind, "stale")) {
            f = VIVIAN_EYE_FAULT_STALE;
        } else if (g_str_equal(kind, "swap")) {
            f = VIVIAN_EYE_FAULT_SWAP;
        } else {
            vivian_hook_reply(ctx, "err arg");
            return;
        }
        if (f != VIVIAN_EYE_FAULT_NONE && (n < 1 || n > 1000000)) {
            vivian_hook_reply(ctx, "err arg");
            return;
        }
        e->fault = f;
        e->fault_left = (unsigned)n;
        VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "fault", "kind=%s n=%u",
               ey_fault_name(f), e->fault_left);
        vivian_hook_reply(ctx, "ok");
    } else {
        vivian_hook_reply(ctx, "unknown");
    }
}

/* ------------------------------------------------------------ lifecycle */

VivianEyes *vivian_eyes_new(VivianEPState *s)
{
    VivianEyes *e = g_new0(VivianEyes, 1);

    e->s = s;
    e->prev_frame_no = -1;
    return e;
}

bool vivian_eyes_realize(VivianEyes *e, Error **errp)
{
    VivianConfig *c = &e->s->cfg;

    if (!c->frame_eyes || g_str_equal(c->frame_eyes, "off")) {
        e->enabled = false;
    } else if (g_str_equal(c->frame_eyes, "on")) {
        e->enabled = true;
    } else {
        error_setg(errp, "vivian-ep: frame-eyes must be 'off' or 'on'");
        return false;
    }
    if (!c->frame_eye_split || !c->frame_eye_split[0]) {
        e->split = VIVIAN_EYE_SPLIT_LR;
    } else if (!ey_parse_split(c->frame_eye_split, &e->split)) {
        error_setg(errp,
                   "vivian-ep: frame-eye-split must be 'lr', 'same' or 'tb'");
        return false;
    }
    if (c->frame_eye_panel && c->frame_eye_panel[0]) {
        unsigned w = 0, h = 0;
        char tail = 0;

        if (sscanf(c->frame_eye_panel, "%ux%u%c", &w, &h, &tail) != 2 ||
            w < 1 || h < 1 || w > VIVIAN_FRAME_MAX_DIM ||
            h > VIVIAN_FRAME_MAX_DIM) {
            error_setg(errp, "vivian-ep: frame-eye-panel must be "
                       "\"<w>x<h>\" with both 1..%d",
                       VIVIAN_FRAME_MAX_DIM);
            return false;
        }
        e->panel_w = w;
        e->panel_h = h;
    }
    if (!c->frame_eye_fit || g_str_equal(c->frame_eye_fit, "crop")) {
        e->nearest = false;
    } else if (g_str_equal(c->frame_eye_fit, "nearest")) {
        e->nearest = true;
    } else {
        error_setg(errp,
                   "vivian-ep: frame-eye-fit must be 'crop' or 'nearest'");
        return false;
    }
    if (!c->frame_eye_link || !c->frame_eye_link[0] ||
        g_str_equal(c->frame_eye_link, "bypass")) {
        e->link = VIVIAN_EYE_LINK_BYPASS;
    } else if (g_str_equal(c->frame_eye_link, "dpu")) {
        e->link = VIVIAN_EYE_LINK_DPU;
    } else {
        error_setg(errp, "vivian-ep: frame-eye-link must be 'bypass' or 'dpu'");
        return false;
    }
    /*
     * The unfold stage. Only "passthrough" exists; "dfs" is reserved for B16
     * and is refused with a message that says so, rather than silently doing
     * nothing, so a command line written for the finished decoder cannot pass
     * unnoticed.
     */
    if (!c->frame_eye_unfold || !c->frame_eye_unfold[0] ||
        g_str_equal(c->frame_eye_unfold, "passthrough")) {
        e->unfold = &ey_unfold_passthrough_ops;
    } else if (g_str_equal(c->frame_eye_unfold, "dfs")) {
        e->dfs = vivian_eye_dfs_new(e->s, c->frame_eye_dfs_row,
                                    c->frame_eye_dfs_invalid, errp);
        if (!e->dfs) {
            return false;
        }
        vivian_eye_dfs_ops(e->dfs, &e->dfs_ops);
        e->unfold = &e->dfs_ops;
    } else {
        error_setg(errp, "vivian-ep: frame-eye-unfold must be 'passthrough' "
                   "or 'dfs'");
        return false;
    }
    if (!c->frame_eye_tag || g_str_equal(c->frame_eye_tag, "off")) {
        e->tag = false;
    } else if (g_str_equal(c->frame_eye_tag, "corner")) {
        e->tag = true;
    } else {
        error_setg(errp,
                   "vivian-ep: frame-eye-tag must be 'off' or 'corner'");
        return false;
    }

    vivian_hooks_register(e->s->hooks, "eyes", ey_hook, e,
                          "eyes status|on|off|split <same|lr|tb>|tag <on|off>|"
                          "fault <none|drop|stale|swap> [n]: eye backend "
                          "(docs/b13-eye-backend.md)");
    /*
     * The sink is installed even when the backend starts disconnected, so that
     * "eyes on" works at runtime; while it is off the sink only counts.
     */
    vivian_frame_set_sink(e->s->frame, ey_sink, e);
    if (e->enabled) {
        char panel[32];

        if (e->panel_w) {
            snprintf(panel, sizeof(panel), "%ux%u", e->panel_w, e->panel_h);
        } else {
            snprintf(panel, sizeof(panel), "auto");
        }
        VLOG_S(e->s->log, VIVIAN_STREAM_FRAME, "eyes-attach",
               "split=%s panel=%s fit=%s tag=%d link=%s unfold=%s",
               ey_split_name(e->split), panel,
               e->nearest ? "nearest" : "crop", e->tag,
               ey_link_name(e->link), e->unfold->name);
    }
    e->realized = true;
    return true;
}

void vivian_eyes_reset(VivianEyes *e)
{
    if (!e) {
        return;
    }
    /*
     * A system reset disarms the fault injection and forgets the stashed
     * frame, but does not touch the counters: one run is one evidence table.
     */
    e->fault = VIVIAN_EYE_FAULT_NONE;
    e->fault_left = 0;
    e->have_prev = false;
    e->prev_frame_no = -1;
}

void vivian_eyes_free(VivianEyes *e)
{
    if (!e) {
        return;
    }
    vivian_eye_dfs_free(e->dfs);
    g_free(e->prev);
    g_free(e->out);
    g_free(e);
}
