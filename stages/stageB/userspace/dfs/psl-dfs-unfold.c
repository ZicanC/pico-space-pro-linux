/* SPDX-License-Identifier: MIT */
/*
 * psl-dfs-unfold - layer 3: one eye's 2080x2176 input expanded to 3552x3840
 * by the zones in the metadata.
 *
 * Vivian-side evidence: b15-dfs-vivian-side.md sections 4.2 (the zone model),
 * 4.3 (the startup preset), 4.5 (filters), 6 (no rotation in the DPU path).
 *
 * WHAT THE RECORD DOES NOT SAY, and what this file therefore fixes IN ADVANCE
 * as an experimental sampling rule (section 4.5 lists exactly these as having
 * no evidence):
 *
 *   a) Where in the input an output pixel samples from. Rule: inside zone k,
 *      with the output pixel's centre at u + 0.5 counted from the zone's
 *      output start, the input position is
 *          xf = tci[k-1] + (u + 0.5) * sf[k] / 4096 - 0.5
 *      i.e. centre-aligned, which maps a zone's two edges symmetrically. In
 *      integer terms the numerator is ((2u + 1) * sf[k]) and the denominator
 *      2 * 4096, so a 1:1 zone (sf = 4096) gives xf = u exactly and the zone
 *      is copied pixel for pixel with NO interpolation error.
 *
 *   b) What the kernel does at a zone boundary. Rule: interp.zone_edge =
 *      truncate (default) keeps every tap inside the zone's own input
 *      rectangle by clamping; `cross` clamps to the whole eye instead, so
 *      taps may reach into the neighbouring zone. Each clamped tap is
 *      counted and reported (n_clamped), so a judge can see how much of the
 *      picture the rule touched.
 *
 *   c) What happens at the picture edge. Rule: clamp to the edge pixel
 *      (no mirroring, no black border).
 *
 *   d) Whether the three channels share one kernel. Rule: they do.
 *
 * ERROR BOUNDS, declared here and not adjusted afterwards:
 *   nearest   exact. Every output pixel is one input pixel, chosen by
 *             floor(xf + 0.5) with xf as above. Hand-computable.
 *   bilinear  the two taps per axis with weights 1-frac and frac, accumulated
 *             in double and rounded half-up to an integer: at most 1 LSB from
 *             a real-valued bilinear. On a 1:1 zone it is exactly identity.
 *   lanczos3  the continuous Lanczos kernel with a = 3, 6 taps per axis,
 *             normalised by the sum of the weights actually used (so a
 *             clamped edge keeps unit gain), accumulated in double, rounded
 *             half-up, clamped to 0..255. On a 1:1 zone the kernel is a delta
 *             and the zone is bit-exact identity; a constant region stays
 *             exactly that constant. Elsewhere there is no reference to be
 *             exact against: the record gives the filter's name and its
 *             97-entry table but not the hardware's phase quantisation, so
 *             this is an INDEPENDENT Lanczos3, not a model of the DPU's.
 *   The 32-phase half-kernel table of section 4.5 is NOT reproduced; using it
 *   would need the stock weight table, which is a vendor file.
 *
 * The record says the DPU path does not rotate (section 6) and that the
 * default gamma tables are linear (section 4.5), so gamma is not applied.
 * Rotation is still a parameter because whether the AP's frame is already
 * rotated has no evidence.
 */

#include <math.h>

/* PSL_PI is not in C99; -std=c99 -pedantic does not define it. */
#define PSL_PI 3.14159265358979323846
#include <string.h>

#include "psl-dfs.h"

#define TAPS_MAX 6

/* Lanczos3, a = 3. */
static double lanczos3(double x)
{
    const double a = 3.0;
    double px, pxa;

    if (x < 0) {
        x = -x;
    }
    if (x < 1e-12) {
        return 1.0;
    }
    if (x >= a) {
        return 0.0;
    }
    px = PSL_PI * x;
    pxa = px / a;
    return (sin(px) / px) * (sin(pxa) / pxa);
}

/*
 * Taps for one axis. `pos` is the real input position (rule (a)), [lo, hi] is
 * the clamping window (rule (b)/(c)). Returns the number of taps; *n_clamp
 * counts taps that had to be clamped.
 */
static unsigned taps_for(double pos, PslInterp interp, int lo, int hi,
                         int *idx, double *w, unsigned *n_clamp)
{
    unsigned n = 0, i;
    double sum = 0.0;

    switch (interp) {
    case PSL_INTERP_NEAREST: {
        int base = (int)floor(pos + 0.5);

        idx[0] = base;
        w[0] = 1.0;
        n = 1;
        break;
    }
    case PSL_INTERP_BILINEAR: {
        int base = (int)floor(pos);
        double f = pos - base;

        idx[0] = base;
        w[0] = 1.0 - f;
        idx[1] = base + 1;
        w[1] = f;
        n = 2;
        break;
    }
    case PSL_INTERP_LANCZOS3:
    default: {
        int base = (int)floor(pos) - 2;

        for (i = 0; i < TAPS_MAX; i++) {
            idx[i] = base + (int)i;
            w[i] = lanczos3(pos - idx[i]);
        }
        n = TAPS_MAX;
        break;
    }
    }
    for (i = 0; i < n; i++) {
        if (idx[i] < lo) {
            idx[i] = lo;
            (*n_clamp)++;
        } else if (idx[i] > hi) {
            idx[i] = hi;
            (*n_clamp)++;
        }
        sum += w[i];
    }
    if (sum > 1e-12) {                  /* unit gain after clamping */
        for (i = 0; i < n; i++) {
            w[i] /= sum;
        }
    }
    return n;
}

static uint8_t round_clamp(double v)
{
    double r = floor(v + 0.5);

    if (r < 0.0) {
        return 0;
    }
    if (r > 255.0) {
        return 255;
    }
    return (uint8_t)r;
}

/* Where a decoded panel pixel lands after the declared rotation. */
static void rot_map(PslRot rot, unsigned x, unsigned y,
                    unsigned w, unsigned h, unsigned *ox, unsigned *oy)
{
    switch (rot) {
    case PSL_ROT_90:  *ox = h - 1 - y; *oy = x;         break;
    case PSL_ROT_180: *ox = w - 1 - x; *oy = h - 1 - y; break;
    case PSL_ROT_270: *ox = y;         *oy = w - 1 - x; break;
    case PSL_ROT_0:
    default:          *ox = x;         *oy = y;         break;
    }
}

bool psl_dfs_unfold(const PslImage *src, const PslDfsParams *p, bool right,
                    const PslMeta *m, PslImage *dst, PslDfsResult *res)
{
    unsigned eye_x = (right != p->eye_right_first) ? p->eye_w : 0;
    unsigned zx, zy;

    if (src->w < eye_x + p->eye_w || src->h < p->eye_h) {
        res->why = "the frame is smaller than in.w x in.h";
        return false;
    }
    if (dst->w != p->panel_w || dst->h != p->panel_h) {
        res->why = "the destination is not panel.w x panel.h";
        return false;
    }
    if (p->rot == PSL_ROT_90 || p->rot == PSL_ROT_270) {
        if (p->panel_w != p->panel_h) {
            res->why = "rotation 90/270 needs a square panel (the panel is "
                       "3552x3840, so this build refuses it rather than "
                       "silently cropping)";
            return false;
        }
    }
    memset(dst->px, 0, (size_t)dst->w * dst->h * 3);

    for (zy = 0; zy < PSL_DFS_ZONES; zy++) {
        unsigned oy0 = zy ? m->tcyo[zy - 1] : 0;
        unsigned oy1 = m->tcyo[zy];
        unsigned iy0 = zy ? m->tcyi[zy - 1] : 0;
        unsigned iy1 = m->tcyi[zy];

        if (oy1 <= oy0 || oy1 > p->panel_h || iy1 > p->eye_h) {
            continue;
        }
        for (zx = 0; zx < PSL_DFS_ZONES; zx++) {
            unsigned ox0 = zx ? m->tcxo[zx - 1] : 0;
            unsigned ox1 = m->tcxo[zx];
            unsigned ix0 = zx ? m->tcxi[zx - 1] : 0;
            unsigned ix1 = m->tcxi[zx];
            int lox, hix, loy, hiy;
            unsigned ox, oy;

            if (ox1 <= ox0 || ox1 > p->panel_w || ix1 > p->eye_w) {
                continue;
            }
            res->n_zone++;
            if (p->zone_edge == PSL_ZEDGE_CROSS) {
                lox = 0;
                hix = (int)p->eye_w - 1;
                loy = 0;
                hiy = (int)p->eye_h - 1;
            } else {
                lox = (int)ix0;
                hix = (int)ix1 - 1;
                loy = (int)iy0;
                hiy = (int)iy1 - 1;
            }
            for (oy = oy0; oy < oy1; oy++) {
                double posy = (double)iy0 +
                    ((double)(2 * (oy - oy0) + 1) * m->sfy[zy]) /
                    (2.0 * PSL_DFS_SF_ONE) - 0.5;
                int iyi[TAPS_MAX];
                double wy[TAPS_MAX];
                unsigned ny = taps_for(posy, p->interp, loy, hiy, iyi, wy,
                                       &res->n_clamped);

                for (ox = ox0; ox < ox1; ox++) {
                    double posx = (double)ix0 +
                        ((double)(2 * (ox - ox0) + 1) * m->sfx[zx]) /
                        (2.0 * PSL_DFS_SF_ONE) - 0.5;
                    int ixi[TAPS_MAX];
                    double wx[TAPS_MAX];
                    unsigned nx = taps_for(posx, p->interp, lox, hix, ixi, wx,
                                           &res->n_clamped);
                    double acc[3] = { 0.0, 0.0, 0.0 };
                    uint8_t out[3];
                    unsigned a, b, ch, mx, my;

                    for (b = 0; b < ny; b++) {
                        for (a = 0; a < nx; a++) {
                            uint8_t rgb[3];
                            double wgt = wx[a] * wy[b];

                            psl_img_get(src, eye_x + (unsigned)ixi[a],
                                        (unsigned)iyi[b], rgb);
                            for (ch = 0; ch < 3; ch++) {
                                acc[ch] += wgt * rgb[ch];
                            }
                        }
                    }
                    for (ch = 0; ch < 3; ch++) {
                        out[ch] = round_clamp(acc[ch]);
                    }
                    rot_map(p->rot, ox, oy, p->panel_w, p->panel_h, &mx, &my);
                    psl_img_set(dst, mx, my, out);
                    res->n_sample++;
                }
            }
        }
    }
    res->ok = true;
    res->why = "ok";
    return true;
}

bool psl_dfs_decode_eye(const PslImage *src, const PslDfsParams *p, bool right,
                        PslMeta *prev, PslImage *dst, PslDfsResult *res)
{
    memset(res, 0, sizeof(*res));
    res->why = "ok";

    psl_dfs_carrier_read(src, p, right, &res->carrier);
    if (!res->carrier.n_elem) {
        res->why = res->carrier.why;        /* the row could not be read */
        res->zone_src = PSL_DFS_SRC_NONE;
        return false;
    }
    psl_dfs_meta_check(res->carrier.elem, res->carrier.n_elem, p, &res->meta);

    if (res->meta.valid) {
        res->zone_src = PSL_DFS_SRC_FRAME;
    } else {
        switch (p->invalid_action) {
        case PSL_INVALID_REFUSE:
            res->zone_src = PSL_DFS_SRC_NONE;
            res->why = "the metadata failed its checks and "
                       "meta.invalid.action is refuse";
            return false;
        case PSL_INVALID_HOLD:
            if (prev && prev->valid) {
                PslMeta keep = res->meta;

                res->zone_src = PSL_DFS_SRC_HOLD;
                res->meta = *prev;
                res->meta.n_issue = keep.n_issue;
                memcpy(res->meta.issue, keep.issue, sizeof(keep.issue));
                res->meta.valid = false;
                res->meta.crc_read = keep.crc_read;
                res->meta.crc_calc = keep.crc_calc;
            } else {
                res->zone_src = PSL_DFS_SRC_NONE;
                res->why = "the metadata failed its checks, "
                           "meta.invalid.action is hold and there is no "
                           "earlier frame to hold";
                return false;
            }
            break;
        case PSL_INVALID_PRESET:
        default: {
            PslMeta keep = res->meta;
            PslMeta pre;

            psl_dfs_meta_from_preset(p, &pre);
            if (!pre.valid) {
                res->zone_src = PSL_DFS_SRC_NONE;
                res->why = "the metadata failed its checks and no preset.* "
                           "is configured to fall back to";
                return false;
            }
            res->zone_src = PSL_DFS_SRC_PRESET;
            res->meta = pre;
            res->meta.n_issue = keep.n_issue;
            memcpy(res->meta.issue, keep.issue, sizeof(keep.issue));
            res->meta.valid = false;
            res->meta.crc_read = keep.crc_read;
            res->meta.crc_calc = keep.crc_calc;
            break;
        }
        }
    }
    if (!psl_dfs_unfold(src, p, right, &res->meta, dst, res)) {
        return false;
    }
    if (prev && res->zone_src == PSL_DFS_SRC_FRAME) {
        *prev = res->meta;
    }
    return true;
}
