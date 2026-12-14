/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: live preview console. See vivian-preview.h.
 */
#include "qemu/osdep.h"
#include "qemu/timer.h"
#include "qapi/error.h"
#include "ui/console.h"
#include "ui/surface.h"
#include "vivian-ep.h"
#include "vivian-preview.h"
#include "vivian-hooks.h"
#include "vivian-log.h"
#include "vivian-frame.h"
#include "vivian-par.h"

#define PV_STALE_MS     1000
#define PV_CHECK_MS     250

enum { PV_AP, PV_LEFT, PV_RIGHT, PV_SBS };
static const char *const pv_names[] = { "ap", "left", "right", "sbs" };

struct VivianPreview {
    VivianEPState *s;
    bool on;
    unsigned w, h;
    unsigned view;
    QemuConsole *con;
    QEMUTimer *check;
    int64_t last_ms[3];             /* host ms of the newest frame of each kind, 0 never */
    int64_t frame_no[3];
    uint64_t shown[3];
    bool stale;
    uint64_t stale_episodes;
};

static int64_t pv_now_ms(void)
{
    return qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
}

/*
 * Nearest-neighbour downscale of an RGB24 image into a box of the surface, keeping aspect.
 * M5.11: the surface rows are split across the device's worker pool (vivian-par.h). A
 * range clears its own rows of the box and then draws whatever part of the picture falls
 * on them, with the expressions of the loops this replaced (clear the whole box, then
 * draw), so every row ends up with the same pixels. The console update follows the join.
 */
typedef struct PvBlitJob {
    uint32_t *dst;
    unsigned stride;
    unsigned bx, bw, ox, oy, ow, oh;
    unsigned w, h;
    double sc;
    const uint8_t *rgb;
} PvBlitJob;

static void pv_blit_rows(void *opaque, unsigned y0, unsigned y1, unsigned idx)
{
    const PvBlitJob *j = opaque;
    uint32_t *dst = j->dst;
    const unsigned stride = j->stride, bx = j->bx, bw = j->bw;
    const unsigned ox = j->ox, oy = j->oy, ow = j->ow, oh = j->oh;
    const unsigned w = j->w, h = j->h;
    const double sc = j->sc;
    unsigned x, y;

    (void)idx;
    for (y = y0; y < y1; y++) {
        for (x = bx; x < bx + bw; x++) {
            dst[y * stride + x] = 0;
        }
        if (y >= oy && y - oy < oh) {
            unsigned yy = y - oy;
            const uint8_t *row = j->rgb + (size_t)MIN(h - 1, (unsigned)(yy / sc)) * w * 3;
            uint32_t *o = dst + (size_t)(oy + yy) * stride + ox;

            for (x = 0; x < ow; x++) {
                const uint8_t *px = row + (size_t)MIN(w - 1, (unsigned)(x / sc)) * 3;

                o[x] = 0xff000000u | ((uint32_t)px[0] << 16) | ((uint32_t)px[1] << 8) | px[2];
            }
        }
    }
}

static void pv_blit(VivianPreview *p, unsigned bx, unsigned bw, unsigned w, unsigned h,
                    const uint8_t *rgb)
{
    DisplaySurface *ds = qemu_console_surface(p->con);
    uint32_t *dst = surface_data(ds);
    unsigned stride = surface_stride(ds) / 4;
    double sc = MIN((double)bw / w, (double)p->h / h);
    unsigned ow = MAX(1u, (unsigned)(w * sc)), oh = MAX(1u, (unsigned)(h * sc));
    unsigned ox = bx + (bw - ow) / 2, oy = (p->h - oh) / 2;
    PvBlitJob j = {
        .dst = dst, .stride = stride, .bx = bx, .bw = bw,
        .ox = ox, .oy = oy, .ow = ow, .oh = oh, .w = w, .h = h, .sc = sc, .rgb = rgb,
    };

    vivian_par_rows(vivian_ep_par(p->s), p->h, pv_blit_rows, &j);
    qemu_console_update(p->con, bx, 0, bw, p->h);
}

/* The "no panel output" screen: dark red with diagonal stripes. */
static void pv_no_output(VivianPreview *p)
{
    DisplaySurface *ds = qemu_console_surface(p->con);
    uint32_t *dst = surface_data(ds);
    unsigned stride = surface_stride(ds) / 4;
    unsigned x, y;

    for (y = 0; y < p->h; y++) {
        for (x = 0; x < p->w; x++) {
            dst[y * stride + x] = ((x + y) / 24) % 2 ? 0xff400000u : 0xff200000u;
        }
    }
    qemu_console_update_full(p->con);
}

void vivian_preview_offer(VivianPreview *p, unsigned kind, int64_t frame_no, unsigned w,
                          unsigned h, const uint8_t *rgb)
{
    if (!p || !p->on || !p->con || kind > 2 || !w || !h) {
        return;
    }
    p->last_ms[kind] = pv_now_ms();
    p->frame_no[kind] = frame_no;
    switch (p->view) {
    case PV_AP:
        if (kind == 0) {
            pv_blit(p, 0, p->w, w, h, rgb);
            p->shown[0]++;
        }
        break;
    case PV_LEFT:
    case PV_RIGHT:
        if (kind == p->view) {
            pv_blit(p, 0, p->w, w, h, rgb);
            p->shown[kind]++;
        }
        break;
    case PV_SBS:
        if (kind == 1 || kind == 2) {
            pv_blit(p, kind == 1 ? 0 : p->w / 2, p->w / 2, w, h, rgb);
            p->shown[kind]++;
        }
        break;
    }
}

/* The kinds the current view waits for: AP the input, the eye views their eye(s). */
static int64_t pv_newest(VivianPreview *p)
{
    switch (p->view) {
    case PV_AP:
        return p->last_ms[0];
    case PV_LEFT:
    case PV_RIGHT:
        return p->last_ms[p->view];
    default:
        return MIN(p->last_ms[1], p->last_ms[2]);
    }
}

static void pv_check(void *opaque)
{
    VivianPreview *p = opaque;
    int64_t now = pv_now_ms(), last = pv_newest(p);
    bool stale = !last || now - last > PV_STALE_MS;

    if (stale && !p->stale) {
        p->stale_episodes++;
        pv_no_output(p);
        VLOG_X(p->s->log, VIVIAN_STREAM_FRAME, "preview",
               "why=stale view=%s in_age_ms=%" PRId64 " eye_age_ms=%" PRId64,
               pv_names[p->view], p->last_ms[0] ? now - p->last_ms[0] : -1,
               p->last_ms[1] ? now - p->last_ms[1] : -1);
    } else if (!stale && p->stale) {
        VLOG_S(p->s->log, VIVIAN_STREAM_FRAME, "preview", "recovered view=%s",
               pv_names[p->view]);
    }
    p->stale = stale;
    timer_mod(p->check, now + PV_CHECK_MS);
}

static void pv_hook(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianPreview *p = opaque;
    int64_t now = pv_now_ms();
    char w[16] = "";
    unsigned i;

    if (sscanf(args, "%15s", w) != 1 || g_str_equal(w, "status")) {
        vivian_hook_reply(ctx, "ok preview=%s view=%s size=%ux%u stale=%d episodes=%" PRIu64
                          " in=%" PRId64 " left=%" PRId64 " right=%" PRId64
                          " in_age_ms=%" PRId64 " eye_age_ms=%" PRId64
                          " shown=%" PRIu64 ",%" PRIu64 ",%" PRIu64,
                          p->on ? "on" : "off", pv_names[p->view], p->w, p->h, p->stale ? 1 : 0,
                          p->stale_episodes, p->frame_no[0], p->frame_no[1], p->frame_no[2],
                          p->last_ms[0] ? now - p->last_ms[0] : -1,
                          p->last_ms[1] && p->last_ms[2] ? now - MIN(p->last_ms[1], p->last_ms[2]) : -1,
                          p->shown[0], p->shown[1], p->shown[2]);
        return;
    }
    for (i = 0; i < ARRAY_SIZE(pv_names); i++) {
        if (g_str_equal(w, pv_names[i])) {
            if (!p->on) {
                vivian_hook_reply(ctx, "off");
                return;
            }
            p->view = i;
            p->stale = false;           /* re-evaluated at the next check */
            pv_no_output(p);
            vivian_hook_reply(ctx, "ok view=%s", pv_names[i]);
            return;
        }
    }
    vivian_hook_reply(ctx, "unknown");
}

VivianPreview *vivian_preview_new(VivianEPState *s)
{
    VivianPreview *p = g_new0(VivianPreview, 1);

    p->s = s;
    p->view = PV_SBS;
    p->frame_no[0] = p->frame_no[1] = p->frame_no[2] = -1;
    return p;
}

static const GraphicHwOps pv_ops = { 0 };

bool vivian_preview_realize(VivianPreview *p, Error **errp)
{
    const char *on = p->s->cfg.frame_preview;
    const char *sz = p->s->cfg.frame_preview_size;

    vivian_hooks_register(p->s->hooks, "preview", pv_hook, p,
                          "preview ap|left|right|sbs|status: the live preview console (M5.6)");
    if (!on || !on[0] || g_str_equal(on, "off")) {
        return true;
    }
    if (!g_str_equal(on, "on")) {
        error_setg(errp, "vivian-ep: frame-preview must be on or off");
        return false;
    }
    p->w = 1280;
    p->h = 720;
    if (sz && sz[0] && (sscanf(sz, "%ux%u", &p->w, &p->h) != 2 || p->w < 64 || p->h < 64 ||
                        p->w > 4096 || p->h > 4096)) {
        error_setg(errp, "vivian-ep: frame-preview-size must be WxH, 64..4096");
        return false;
    }
    p->w &= ~1u;
    p->on = true;
    p->con = qemu_graphic_console_create(DEVICE(p->s), 0, &pv_ops, p);
    qemu_console_resize(p->con, (int)p->w, (int)p->h);
    pv_no_output(p);
    p->stale = true;
    p->check = timer_new_ms(QEMU_CLOCK_REALTIME, pv_check, p);
    timer_mod(p->check, pv_now_ms() + PV_CHECK_MS);
    VLOG_S(p->s->log, VIVIAN_STREAM_FRAME, "preview", "on size=%ux%u view=%s", p->w, p->h,
           pv_names[p->view]);
    return true;
}

bool vivian_preview_owns(VivianPreview *p, QemuConsole *con)
{
    return p && p->con && p->con == con;
}

void vivian_preview_free(VivianPreview *p)
{
    if (!p) {
        return;
    }
    if (p->check) {
        timer_free(p->check);
    }
    g_free(p);
}
