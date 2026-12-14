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
#include "vivian-par.h"
#include "vivian-timing.h"

#define MOD "vivian-eyes"

struct VivianEyes {
    VivianEPState *s;
    bool realized;
    bool enabled;

    VivianEyeSplit split;
    VivianEyeLink link;
    const VivianEyeUnfoldOps *unfold;
    VivianEyeUnfoldOps pass_ops;    /* passthrough, opaque = this backend */
    VivianEyeDfs *dfs;              /* non-NULL only with unfold=dfs */
    VivianEyeUnfoldOps dfs_ops;
    VivianEyeAlpha alpha;           /* the MR alpha carrier (stage B18d) */
    VivianEyeMr *mr;                /* non-NULL only with frame-mr-camera */
    unsigned mr_hz;                 /* 72 or 90: the display frame interval */
    /*
     * The virtual clock (stage B18f). It advances by one frame interval per
     * display frame and never reads the host's own elapsed time. Over a rate
     * switch, over a frame-number restart (the compositor restarted: the
     * convention says numbers start again at 1) and over an unnumbered frame
     * it rebases - the next frame is simply "one interval later" - so the
     * time never runs backwards and a capture can span a restart.
     */
    int64_t clk_ns;                 /* time of the last display frame, -1 none */
    int64_t clk_frame;
    bool clk_rebase;
    uint64_t n_rebase, n_svc_reset;
    VivianEyeScreen *screen;        /* non-NULL only with a table named */
    uint8_t *abuf;                  /* one eye's alpha panel */
    size_t abuf_len;
    uint64_t n_mrgeom, n_noalpha;
    unsigned panel_w, panel_h;      /* 0 = the region's own size */
    uint64_t n_geom;                /* inputs whose size was not the DPU one */
    bool nearest;                   /* frame-eye-fit=nearest */
    bool tag;

    VivianEyeFault fault;
    unsigned fault_left;
    /*
     * "eyes fault <kind> <n> at=<frame>": the armed fault waits until an
     * input carries that frame number (or a later one), so a test can put
     * it inside a chosen run of frames however late the hook arrives
     * (psl displaytest at GPU speed). -1 = apply from the next input.
     */
    int64_t fault_at;
    bool fault_wait;                /* this input is before fault_at */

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

/*
 * The MR link frame of docs/b18-mr-plan.md: twice as wide, the right half the
 * alpha map. Bypass 7104x3840, dpu 8320x2176. EXPERIMENTAL CONVENTION.
 */
#define EY_MR_BYPASS_W 7104u
#define EY_MR_BYPASS_H 3840u
#define EY_MR_DPU_W    8320u
#define EY_MR_DPU_H    2176u

static void ey_copy_crop(VivianEyes *e, const uint8_t *src, unsigned sw,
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
    (void)right; (void)sh;
    ey_copy_crop(opaque, src, sw, rx, ry, rw, rh, dst, pw, ph);
    return true;
}

/* the opaque is set per backend at realize (the backend itself) */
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
/*
 * M5.11: both run row-parallel on the device's worker pool (vivian-par.h).
 * A range writes only its own rows of dst and reads the input frame, which
 * nobody writes during the call; every row gets the same bytes as the loop
 * it replaced (for the crop: the copied part, then black up to the panel
 * width, or a black row below the region, which is what clearing the whole
 * panel first and then copying the rows left there).
 */
typedef struct EyFitJob {
    const uint8_t *src;
    unsigned sw, rx, ry, rw, rh;
    uint8_t *dst;
    unsigned pw, ph;
} EyFitJob;

static void ey_crop_rows(void *opaque, unsigned y0, unsigned y1,
                         unsigned idx)
{
    const EyFitJob *j = opaque;
    const size_t row = (size_t)j->pw * 3;
    const size_t n = (size_t)MIN(j->pw, j->rw) * 3;
    unsigned y;

    (void)idx;
    for (y = y0; y < y1; y++) {
        uint8_t *d = j->dst + (size_t)y * j->pw * 3;

        if (y < j->rh) {
            const uint8_t *s = j->src + ((size_t)(j->ry + y) * j->sw + j->rx) * 3;

            memcpy(d, s, n);
            memset(d + n, 0, row - n);
        } else {
            memset(d, 0, row);
        }
    }
}

static void ey_nearest_rows(void *opaque, unsigned y0, unsigned y1,
                            unsigned idx)
{
    const EyFitJob *j = opaque;
    const uint8_t *src = j->src;
    const unsigned sw = j->sw, rx = j->rx, ry = j->ry, rw = j->rw, rh = j->rh;
    const unsigned pw = j->pw, ph = j->ph;
    uint8_t *dst = j->dst;
    unsigned y, x;

    (void)idx;
    for (y = y0; y < y1; y++) {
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

/* Top-left aligned copy: crop what does not fit, pad the rest with black. */
static void ey_copy_crop(VivianEyes *e, const uint8_t *src, unsigned sw,
                         unsigned rx, unsigned ry, unsigned rw, unsigned rh,
                         uint8_t *dst, unsigned pw, unsigned ph)
{
    EyFitJob j = {
        .src = src, .sw = sw, .rx = rx, .ry = ry, .rw = rw, .rh = rh,
        .dst = dst, .pw = pw, .ph = ph,
    };

    vivian_par_rows(vivian_ep_par(e->s), ph, ey_crop_rows, &j);
}

static void ey_fit(VivianEyes *e, const uint8_t *src, unsigned sw,
                   unsigned rx, unsigned ry, unsigned rw, unsigned rh,
                   uint8_t *dst, unsigned pw, unsigned ph)
{
    EyFitJob j = {
        .src = src, .sw = sw, .rx = rx, .ry = ry, .rw = rw, .rh = rh,
        .dst = dst, .pw = pw, .ph = ph,
    };

    if (!e->nearest) {
        ey_copy_crop(e, src, sw, rx, ry, rw, rh, dst, pw, ph);
        return;
    }
    vivian_par_rows(vivian_ep_par(e->s), ph, ey_nearest_rows, &j);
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
                   unsigned pic_w, int64_t frame_no)
{
    unsigned rx, ry, rw, rh, pw, ph;
    bool content_right = right;
    uint8_t *dst;
    VivianTiming *tm = e->s->timing;
    int64_t t0;

    if (e->fault == VIVIAN_EYE_FAULT_SWAP && e->fault_left && !e->fault_wait) {
        content_right = !right;
    }
    /*
     * With the MR alpha carrier the eye split, the panel fit and the DPU
     * unfold all work on the PICTURE half (pic_w wide); sw stays the row
     * stride of the whole frame.
     */
    if (!ey_region(e, content_right, pic_w, sh, &rx, &ry, &rw, &rh)) {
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
    t0 = vivian_timing_t0(tm);
    if (e->link == VIVIAN_EYE_LINK_DPU) {
        /*
         * The DPU path always goes through the unfold stage, even when that
         * stage does nothing yet: the plumbing is what is being tested here.
         */
        if (!e->unfold->run(e->unfold->opaque, content_right, src, sw, sh,
                            rx, ry, rw, rh, dst, pw, ph)) {
            vivian_timing_add(tm, VIVIAN_T_UNFOLD, t0);   /* a refused frame too */
            ey_skip(e, "unfold");
            return false;
        }
    } else {
        ey_fit(e, src, sw, rx, ry, rw, rh, dst, pw, ph);
    }
    vivian_timing_add(tm, VIVIAN_T_UNFOLD, t0);

    /*
     * The alpha half (stage B18d): the same region shifted by pic_w, through
     * the same geometry, then out = graphics + (1 - alpha) * camera. Without a
     * camera source the alpha is still split and checked but the picture is
     * left alone, so frame-alpha=split on its own is a pure carrier test.
     */
    if (e->alpha == VIVIAN_EYE_ALPHA_SPLIT && e->mr) {
        size_t need = (size_t)pw * ph * 3;
        bool ok;

        if (e->abuf_len < need) {
            e->abuf = g_realloc(e->abuf, need);
            e->abuf_len = need;
        }
        t0 = vivian_timing_t0(tm);
        if (e->link == VIVIAN_EYE_LINK_DPU) {
            ok = e->dfs ?
                 vivian_eye_dfs_again(e->dfs, content_right, src, sw,
                                      rx + pic_w, ry, rw, rh,
                                      e->abuf, pw, ph) :
                 e->unfold->run(e->unfold->opaque, content_right, src, sw, sh,
                                rx + pic_w, ry, rw, rh, e->abuf, pw, ph);
        } else {
            ey_fit(e, src, sw, rx + pic_w, ry, rw, rh, e->abuf, pw, ph);
            ok = true;
        }
        vivian_timing_add(tm, VIVIAN_T_ALPHA_UNFOLD, t0);
        if (!ok) {
            ey_skip(e, "alpha-unfold");
            return false;
        }
        if (!vivian_eye_mr_blend(e->mr, right, e->clk_ns, dst, e->abuf,
                                 pw, ph)) {
            ey_skip(e, "mr-plane");
            return false;
        }
    }

    /*
     * The screen-side stages (B18e). They run on the finished panel image,
     * before the frame-number band: the band is a test marker of ours, and
     * keeping it out of these stages is what lets the other tests read it.
     */
    if (e->screen) {
        t0 = vivian_timing_t0(tm);
        vivian_eye_screen_run(e->screen, dst, pw, ph);
        vivian_timing_add(tm, VIVIAN_T_SCREEN, t0);
    }

    /*
     * The frame number and the eye go into the pixels, with the same marker
     * the compositor draws (docs/b11-frame-interface.md section 3). The band
     * describes the PANEL (eyeL on the left panel even when the content was
     * swapped); the tag describes the CONTENT. The band needs 64 cells of
     * room; a panel narrower than that gets none, and the evidence table then
     * records the output with frame_no_src=none.
     */
    t0 = vivian_timing_t0(tm);
    if (frame_no >= 0) {
        unsigned cell;
        bool bottom;

        /*
         * The SAME geometry the evidence table decodes with: drawing at a
         * fixed top-left cell 8 while frame-mark-origin=bl had the model
         * read the input band that the copied region carries at the bottom
         * and report it as the eye output's own frame number.
         */
        vivian_frame_mark_geom(e->s->frame, &cell, &bottom);
        if (pw >= VIVIAN_FRAME_MARK_CELLS * cell && ph >= cell) {
            vivian_frame_mark_draw(dst, pw, ph, cell, bottom,
                                   right ? VIVIAN_FRAME_EYE_R
                                         : VIVIAN_FRAME_EYE_L,
                                   (uint32_t)frame_no, 0);
        }
    }
    if (e->tag) {
        ey_tag(dst, pw, ph, content_right);
    }
    vivian_timing_add(tm, VIVIAN_T_EYE_MARK, t0);
    return vivian_frame_emit(e->s->frame,
                             right ? VIVIAN_FRAME_EYE_R : VIVIAN_FRAME_EYE_L,
                             in, pw, ph, dst);
}

static int ey_sink(void *opaque, const VivianFrameInfo *in, const uint8_t *rgb)
{
    VivianEyes *e = opaque;
    const uint8_t *src = rgb;
    unsigned sw = in->width, sh = in->height;
    unsigned pic_w = in->width;     /* the picture half; the whole frame
                                     * unless the MR alpha carrier is on */
    int64_t frame_no = in->frame_no;
    bool stale = false, swap = false;
    size_t need;

    if (!e->enabled) {
        ey_skip(e, "off");
        return 0;
    }
    e->n_in++;
    /*
     * With the MR alpha carrier the frame must be splittable in two halves,
     * and the nominal size is the doubled one (7104x3840 bypass, 8320x2176
     * dpu). An odd width cannot be split, so that one IS refused; any other
     * size is recorded once and let through, like the dpu geometry below.
     */
    if (e->alpha == VIVIAN_EYE_ALPHA_SPLIT) {
        unsigned want_w = e->link == VIVIAN_EYE_LINK_DPU ?
                          EY_MR_DPU_W : EY_MR_BYPASS_W;
        unsigned want_h = e->link == VIVIAN_EYE_LINK_DPU ?
                          EY_MR_DPU_H : EY_MR_BYPASS_H;

        if (sw % 2) {
            ey_skip(e, "alpha-odd");
            return 0;
        }
        if (sw != want_w || sh != want_h) {
            e->n_mrgeom++;
            if (vivian_log_once(e->s->log, "eyes:mr-geom")) {
                VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "mr-geom",
                       "why=unexpected got=%ux%u want=%ux%u n=%" PRIu64,
                       sw, sh, want_w, want_h, e->n_mrgeom);
            }
        }
        pic_w = sw / 2;
    }

    /*
     * In dpu mode the plan's nominal input is EY_DPU_IN_W x EY_DPU_IN_H. A
     * different size is a fact worth recording, not a reason to refuse the
     * frame: the eye regions are still halves of whatever arrived.
     */
    if (e->link == VIVIAN_EYE_LINK_DPU && e->alpha == VIVIAN_EYE_ALPHA_OFF &&
        (sw != EY_DPU_IN_W || sh != EY_DPU_IN_H)) {
        e->n_geom++;
        if (vivian_log_once(e->s->log, "eyes:geom")) {
            VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "eyes-geom",
                   "why=unexpected got=%ux%u want=%ux%u n=%" PRIu64,
                   sw, sh, EY_DPU_IN_W, EY_DPU_IN_H, e->n_geom);
        }
    }

    e->fault_wait = e->fault_left && e->fault_at >= 0 && frame_no < e->fault_at;
    if (e->fault_left && e->fault_at >= 0 && !e->fault_wait) {
        VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "fault-start",
               "kind=%s at=%" PRId64 " frame=%" PRId64,
               ey_fault_name(e->fault), e->fault_at, frame_no);
        e->fault_at = -1;
    }
    if (e->fault_left && !e->fault_wait) {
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

    if (e->alpha == VIVIAN_EYE_ALPHA_SPLIT) {
        pic_w = sw / 2;             /* src may be the stashed previous frame */
    } else {
        pic_w = sw;
    }
    /* the virtual clock: one interval per display frame (B18f) */
    {
        int64_t iv = e->mr_hz == 90 ? 11111111 : 13888889;

        if (e->clk_ns < 0) {
            e->clk_ns = frame_no >= 1 ? (frame_no - 1) * iv : 0;
        } else if (e->clk_rebase || frame_no < 1 || frame_no <= e->clk_frame) {
            e->clk_ns += iv;
            if (e->clk_rebase) {
                e->clk_rebase = false;
            } else {
                e->n_rebase++;      /* a frame-number restart or no number */
            }
        } else {
            e->clk_ns += (frame_no - e->clk_frame) * iv;
        }
        e->clk_frame = frame_no;
    }
    if (ey_one(e, in, false, src, sw, sh, pic_w, frame_no)) {
        e->n_out++;
    }
    if (ey_one(e, in, true, src, sw, sh, pic_w, frame_no)) {
        e->n_out++;
    }
    if (e->fault_left && !e->fault_wait) {
        e->fault_left--;
    }

    /* Stash this input for a later "stale" fault - the real frame, never a
     * replayed one, so arming the fault twice in a row cannot chain. */
    if (!stale) {
        int64_t t0 = vivian_timing_t0(e->s->timing);

        need = (size_t)in->width * in->height * 3;
        /*
         * M5.11: a console frame is kept by swapping buffers with the tap
         * (no copy of the whole frame); a replayed or injected one is copied.
         */
        if (!vivian_frame_take_rgb(e->s->frame, rgb, &e->prev, &e->prev_len)) {
            if (e->prev_len < need) {
                e->prev = g_realloc(e->prev, need);
                e->prev_len = need;
            }
            memcpy(e->prev, rgb, need);
        }
        e->prev_w = in->width;
        e->prev_h = in->height;
        e->prev_frame_no = in->frame_no;
        e->have_prev = true;
        vivian_timing_add(e->s->timing, VIVIAN_T_STASH, t0);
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
                          " fault=%s:%u fault_at=%" PRId64,
                          e->enabled, ey_split_name(e->split), panel,
                          e->nearest ? "nearest" : "crop", e->tag,
                          ey_link_name(e->link), e->unfold->name,
                          e->n_in, e->n_out, e->n_skip, e->n_geom,
                          ey_fault_name(e->fault), e->fault_left,
                          e->fault_left ? e->fault_at : (int64_t)-1);
    } else if (g_str_equal(dup, "dfs")) {
        char buf[256];

        if (!e->dfs) {
            vivian_hook_reply(ctx, "ok dfs=off");
        } else {
            vivian_eye_dfs_status(e->dfs, buf, sizeof(buf));
            vivian_hook_reply(ctx, "ok %s", buf);
        }
    } else if (g_str_equal(dup, "mr")) {
        char buf[1024];

        if (!e->mr) {
            vivian_hook_reply(ctx, "ok mr=off alpha=%s",
                              e->alpha == VIVIAN_EYE_ALPHA_SPLIT ?
                              "split" : "off");
        } else {
            vivian_eye_mr_status(e->mr, buf, sizeof(buf));
            vivian_hook_reply(ctx, "ok alpha=%s %s geom=%" PRIu64,
                              e->alpha == VIVIAN_EYE_ALPHA_SPLIT ?
                              "split" : "off", buf, e->n_mrgeom);
        }
    } else if (g_str_equal(dup, "clock")) {
        vivian_hook_reply(ctx, "ok hz=%u interval=%d t=%" PRId64
                          " frame=%" PRId64 " rebases=%" PRIu64
                          " svcresets=%" PRIu64 " stalled=%s",
                          e->mr_hz, e->mr_hz == 90 ? 11111111 : 13888889,
                          e->clk_ns, e->clk_frame, e->n_rebase,
                          e->n_svc_reset,
                          vivian_eye_mr_stalled(e->mr) ? "on" : "off");
    } else if (g_str_equal(dup, "hz")) {
        if (!g_str_equal(rest, "72") && !g_str_equal(rest, "90")) {
            vivian_hook_reply(ctx, "err arg");
            return;
        }
        e->mr_hz = g_str_equal(rest, "90") ? 90 : 72;
        e->clk_rebase = true;       /* the next frame is one NEW interval on */
        VLOG_S(e->s->log, VIVIAN_STREAM_FRAME, "clock",
               "hz=%u interval=%d t=%" PRId64, e->mr_hz,
               e->mr_hz == 90 ? 11111111 : 13888889, e->clk_ns);
        vivian_hook_reply(ctx, "ok");
    } else if (g_str_equal(dup, "svc-reset")) {
        /*
         * The model's display service was reset (stage B18f). The display
         * side forgets its clock, its stashed frame and the camera stall; the
         * counters stay, because one run is one evidence table.
         */
        e->n_svc_reset++;
        e->clk_ns = -1;
        e->clk_frame = -1;
        e->clk_rebase = false;
        e->have_prev = false;
        e->prev_frame_no = -1;
        vivian_eye_mr_svc_reset(e->mr);
        VLOG_S(e->s->log, VIVIAN_STREAM_FRAME, "svc-reset",
               "n=%" PRIu64 " hz=%u", e->n_svc_reset, e->mr_hz);
        vivian_hook_reply(ctx, "ok");
    } else if (g_str_equal(dup, "screen")) {
        char buf[512];

        if (!e->screen) {
            vivian_hook_reply(ctx, "ok screen=off");
        } else {
            vivian_eye_screen_status(e->screen, buf, sizeof(buf));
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
        int64_t at = -1;
        VivianEyeFault f;

        if (sp2) {
            /* "<n>" and/or "at=<frame number>" after the kind */
            g_auto(GStrv) tok = NULL;
            char *end;

            *sp2 = '\0';
            tok = g_strsplit(sp2 + 1, " ", -1);
            for (int i = 0; tok[i]; i++) {
                if (!tok[i][0]) {
                    continue;
                }
                if (g_str_has_prefix(tok[i], "at=")) {
                    long long v = strtoll(tok[i] + 3, &end, 10);

                    if (end == tok[i] + 3 || *end || v < 0) {
                        vivian_hook_reply(ctx, "err arg");
                        return;
                    }
                    at = v;
                } else {
                    n = strtoul(tok[i], &end, 10);
                    if (end == tok[i]) {
                        vivian_hook_reply(ctx, "err arg");
                        return;
                    }
                }
            }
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
        e->fault_at = f == VIVIAN_EYE_FAULT_NONE ? -1 : at;
        e->fault_wait = false;
        if (e->fault_at >= 0) {
            VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "fault",
                   "kind=%s n=%u at=%" PRId64,
                   ey_fault_name(f), e->fault_left, e->fault_at);
        } else {
            VLOG_X(e->s->log, VIVIAN_STREAM_FRAME, "fault", "kind=%s n=%u",
                   ey_fault_name(f), e->fault_left);
        }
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
    e->clk_ns = -1;
    e->clk_frame = -1;
    e->fault_at = -1;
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
        e->pass_ops = ey_unfold_passthrough_ops;
        e->pass_ops.opaque = e;
        e->unfold = &e->pass_ops;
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

    /*
     * The MR alpha carrier and the camera plane (stage B18d,
     * docs/b18-mr-plan.md). Both default off, so a command line without them
     * behaves exactly as B13/B16 did.
     */
    if (!c->frame_alpha || !c->frame_alpha[0] ||
        g_str_equal(c->frame_alpha, "off")) {
        e->alpha = VIVIAN_EYE_ALPHA_OFF;
    } else if (g_str_equal(c->frame_alpha, "split")) {
        e->alpha = VIVIAN_EYE_ALPHA_SPLIT;
    } else {
        error_setg(errp, "vivian-ep: frame-alpha must be 'off' or 'split'");
        return false;
    }
    e->mr_hz = 72;
    if (c->frame_mr_hz && c->frame_mr_hz[0]) {
        if (g_str_equal(c->frame_mr_hz, "90")) {
            e->mr_hz = 90;
        } else if (!g_str_equal(c->frame_mr_hz, "72")) {
            error_setg(errp, "vivian-ep: frame-mr-hz must be '72' or '90'");
            return false;
        }
    }
    if ((c->frame_mr_camera && c->frame_mr_camera[0] &&
         !g_str_equal(c->frame_mr_camera, "off")) ||
        (c->frame_mr_inject && c->frame_mr_inject[0] &&
         !g_str_equal(c->frame_mr_inject, "off")) ||
        (c->frame_mr_reproject && c->frame_mr_reproject[0] &&
         !g_str_equal(c->frame_mr_reproject, "off")) ||
        (c->frame_mr_stall && c->frame_mr_stall[0])) {
        if (e->alpha != VIVIAN_EYE_ALPHA_SPLIT) {
            error_setg(errp, "vivian-ep: frame-mr-camera / frame-mr-inject "
                       "need frame-alpha=split");
            return false;
        }
        e->mr = vivian_eye_mr_new(e->s, c->frame_mr_camera,
                                  c->frame_mr_inject, c->frame_mr_reproject,
                                  c->frame_mr_stall, errp);
        if (!e->mr) {
            return false;
        }
    }
    {
        const char *paths[VIVIAN_EYE_SCREEN_STAGES] = {
            c->frame_screen_chroma, c->frame_screen_uniformity,
            c->frame_screen_gamma, c->frame_screen_tonemap,
            c->frame_screen_lut3d,
        };
        unsigned i;
        bool any = false;

        for (i = 0; i < VIVIAN_EYE_SCREEN_STAGES; i++) {
            if (paths[i] && paths[i][0] && !g_str_equal(paths[i], "off")) {
                any = true;
            }
        }
        if (any) {
            e->screen = vivian_eye_screen_new(e->s, paths, errp);
            if (!e->screen) {
                return false;
            }
        }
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
    e->fault_at = -1;
    e->fault_wait = false;
    e->have_prev = false;
    e->prev_frame_no = -1;
    e->clk_ns = -1;
    e->clk_frame = -1;
    e->clk_rebase = false;
    vivian_eye_mr_svc_reset(e->mr);
}

void vivian_eyes_free(VivianEyes *e)
{
    if (!e) {
        return;
    }
    vivian_eye_dfs_free(e->dfs);
    vivian_eye_mr_free(e->mr);
    vivian_eye_screen_free(e->screen);
    g_free(e->abuf);
    g_free(e->prev);
    g_free(e->out);
    g_free(e);
}
