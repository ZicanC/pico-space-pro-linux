/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: the MR stage of the eye backend (stage B18d).
 * Specification: docs/b18-mr-plan.md, section "对接约定（实验格式）".
 *
 * EVERYTHING HERE IS AN EXPERIMENTAL CONVENTION. Neither B15 record says how
 * the alpha plane reaches Vivian, how the camera picture is calibrated, or how
 * the blend is ordered; the AP side only has one property whose width is twice
 * the link frame's. docs/b18-mr-plan.md fixes a convention so the compositor
 * and this model can be built against the same thing, and this file implements
 * exactly that convention - not a stock behaviour.
 *
 * What the stage does, per eye:
 *
 *   1. the carrier: the link frame is twice as wide. The left half is the
 *      premultiplied RGB picture, the right half is the same-size alpha map
 *      with the alpha value written into R, G and B. The eye split, the DPU
 *      unfold, the metadata row and the frame-number band all belong to the
 *      LEFT half; the right half goes through the same geometry so that the
 *      alpha lands on the panel with the picture.
 *   2. the blend:  out = graphics + (1 - alpha) * camera,
 *      with the graphics already premultiplied. In integers, per channel:
 *          out = g + ((255 - a) * c + 127) / 255
 *      so a = 255 gives exactly g and a = 0 gives exactly g + c. Both ends
 *      are hand-computable, which is what the tests check. The sum is clamped
 *      to 255 and every clamped pixel is counted (n_clip): a premultiplied
 *      source should not need the clamp, so a non-zero count is evidence
 *      about the input, not a detail to hide.
 *
 * The alpha value is taken from the R channel. G and B carry the same value by
 * the convention, so a disagreement is counted (n_disagree) the way the DFS
 * carrier's B redundancy bit is - a cheap check that the halves really are
 * what the convention says.
 *
 * The camera plane in B18d comes from a property: a constant colour or one
 * still PPM. B18c replaces that with the host camera directory, the
 * calibration file and the reprojection; the plane interface below does not
 * change when it does.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-eyes.h"
#include "vivian-frame.h"
#include "vivian-log.h"
#include "vivian-par.h"
#include "vivian-timing.h"

typedef enum {
    MR_CAM_OFF,                 /* no camera plane: the picture passes through */
    MR_CAM_RGB,                 /* a constant colour */
    MR_CAM_FILE,                /* one still PPM, nearest-scaled to the panel */
    MR_CAM_DIR,                 /* B18c: a recording directory, see cam.c */
} MrCamKind;

struct VivianEyeMr {
    VivianEPState *s;

    MrCamKind cam;
    uint8_t rgb[3];
    char *path;
    uint8_t *still;             /* MR_CAM_FILE: the decoded still */
    unsigned still_w, still_h;
    VivianEyeCam *dir;          /* MR_CAM_DIR: the camera path (B18c) */

    VivianEyeMrInject inject;
    /* M5.11: blend_term[a][c] = ((255 - a) * c + 127) / 255, the camera term */
    uint8_t blend_term[256][256];

    uint8_t *plane;             /* the camera plane, panel-sized */
    size_t plane_len;
    /*
     * M5.11: the rgb / file plane is a function of the panel size only (the
     * colour and the still are fixed at realize), so the plane in the buffer
     * is kept while the size stays the same. Nothing else writes the buffer.
     */
    bool plane_ok;
    unsigned plane_w, plane_h;

    uint64_t n_blend, n_clip, n_disagree, n_noplane;
};

static int mr_cam_detail(VivianEyeMr *m, char *buf, size_t len)
{
    if (m->cam != MR_CAM_DIR) {
        return snprintf(buf, len, "%s", "");
    }
    return vivian_eye_cam_status(m->dir, buf, len);
}

const char *vivian_eye_mr_inject_name(VivianEyeMrInject v)
{
    switch (v) {
    case VIVIAN_EYE_MR_INJECT_ALPHA_INVERT: return "alpha-invert";
    case VIVIAN_EYE_MR_INJECT_CAM_STALE:    return "cam-stale";
    case VIVIAN_EYE_MR_INJECT_NO_RECOVER:   return "no-recover";
    case VIVIAN_EYE_MR_INJECT_OFF:
    default:                                return "off";
    }
}

static const char *mr_cam_name(MrCamKind v)
{
    switch (v) {
    case MR_CAM_RGB:  return "rgb";
    case MR_CAM_FILE: return "file";
    case MR_CAM_DIR:  return "dir";
    case MR_CAM_OFF:
    default:          return "off";
    }
}

/* ------------------------------------------------------- the camera plane */

/*
 * One eye's camera plane, panel-sized. MR_CAM_FILE scales the still with the
 * same nearest-neighbour rule the eye backend's fit uses (centre-aligned
 * sampling, so the mapping is hand-computable); no interpolation is done here,
 * because B18c is where a real reprojection belongs.
 *
 * M5.11: for MR_CAM_RGB and MR_CAM_FILE the plane depends on nothing but the
 * panel size, so it is computed once per size and then reused (both eyes,
 * every frame); when it is computed, the rows are split across the device's
 * worker pool (vivian-par.h), each row written by the loop body below.
 */
typedef struct MrPlaneJob {
    const VivianEyeMr *m;
    unsigned pw, ph;
} MrPlaneJob;

static void mr_plane_rows(void *opaque, unsigned y0, unsigned y1,
                          unsigned idx)
{
    const MrPlaneJob *j = opaque;
    const VivianEyeMr *m = j->m;
    const unsigned pw = j->pw, ph = j->ph;
    unsigned x, y;

    (void)idx;
    if (m->cam == MR_CAM_RGB) {
        for (y = y0; y < y1; y++) {
            for (x = 0; x < pw; x++) {
                uint8_t *p = m->plane + ((size_t)y * pw + x) * 3;

                p[0] = m->rgb[0];
                p[1] = m->rgb[1];
                p[2] = m->rgb[2];
            }
        }
    } else {
        for (y = y0; y < y1; y++) {
            unsigned sy = (unsigned)(((uint64_t)y * 2 + 1) * m->still_h /
                                     (2ULL * ph));
            const uint8_t *s;

            if (sy >= m->still_h) {
                sy = m->still_h - 1;
            }
            s = m->still + (size_t)sy * m->still_w * 3;
            for (x = 0; x < pw; x++) {
                unsigned sx = (unsigned)(((uint64_t)x * 2 + 1) * m->still_w /
                                         (2ULL * pw));
                uint8_t *p = m->plane + ((size_t)y * pw + x) * 3;

                if (sx >= m->still_w) {
                    sx = m->still_w - 1;
                }
                p[0] = s[sx * 3 + 0];
                p[1] = s[sx * 3 + 1];
                p[2] = s[sx * 3 + 2];
            }
        }
    }
}

bool vivian_eye_mr_plane(VivianEyeMr *m, bool right, int64_t display,
                         unsigned pw, unsigned ph, const uint8_t **out)
{
    size_t need = (size_t)pw * ph * 3;

    (void)right;
    if (m->cam == MR_CAM_OFF) {
        m->n_noplane++;
        return false;
    }
    if (m->cam == MR_CAM_DIR) {
        if (!vivian_eye_cam_plane(m->dir, right, display, pw, ph, out)) {
            m->n_noplane++;
            return false;
        }
        return true;
    }
    if (!m->plane_ok || m->plane_w != pw || m->plane_h != ph) {
        MrPlaneJob j = { .m = m, .pw = pw, .ph = ph };

        if (m->plane_len < need) {
            m->plane = g_realloc(m->plane, need);
            m->plane_len = need;
        }
        vivian_par_rows(vivian_ep_par(m->s), ph, mr_plane_rows, &j);
        m->plane_ok = true;
        m->plane_w = pw;
        m->plane_h = ph;
    }
    *out = m->plane;
    return true;
}

/* -------------------------------------------------------------- the blend */

/*
 * M5.11: the same per-pixel arithmetic as before, with three things changed
 * that cannot change a byte or a count:
 *   - the camera term ((255 - a) * c + 127) / 255 comes from blend_term[a][c],
 *     filled with that very integer expression at realize;
 *   - a = 255 (after the alpha-invert fault) is skipped: its camera term is
 *     (0 * c + 127) / 255 = 0 for every channel, so out = d <= 255, which
 *     never clips and leaves d as it was. The alpha disagreement is checked
 *     before, as for every other pixel;
 *   - the fault-injection test is taken out of the loop (it is fixed for the
 *     call).
 * The rows are split across the device's worker pool (vivian-par.h): each range
 * writes only its own rows of dst and counts into its own slot; the slots are
 * added up after the call.
 */
typedef struct MrBlendJob {
    uint8_t *dst;
    const uint8_t *alpha, *cam;
    unsigned pw;
    bool invert;
    const uint8_t (*term)[256];
    uint64_t clip[VIVIAN_PAR_MAX], dis[VIVIAN_PAR_MAX];    /* per range */
} MrBlendJob;

static inline void mr_blend_span(MrBlendJob *j, size_t i, size_t end,
                                 bool invert, unsigned idx)
{
    /* locals: dst is written through uint8_t, which may alias the job */
    const uint8_t *alpha = j->alpha, *cam = j->cam;
    const uint8_t (*tab)[256] = j->term;
    uint8_t *dst = j->dst;
    uint64_t clip = 0, dis = 0;
    unsigned ch;

    for (; i < end; i++) {
        const uint8_t *a = alpha + i * 3;
        const uint8_t *c = cam + i * 3;
        uint8_t *d = dst + i * 3;
        const uint8_t *term;
        unsigned av = a[0];

        if (a[1] != av || a[2] != av) {
            dis++;
        }
        if (invert) {
            av = 255u - av;
        }
        if (av == 255u) {
            continue;                   /* camera term 0: d unchanged, no clip */
        }
        term = tab[av];
        for (ch = 0; ch < 3; ch++) {
            unsigned v = d[ch] + term[c[ch]];

            if (v > 255u) {
                v = 255u;
                clip++;
            }
            d[ch] = (uint8_t)v;
        }
    }
    j->clip[idx] = clip;
    j->dis[idx] = dis;
}

static void mr_blend_rows(void *opaque, unsigned y0, unsigned y1,
                          unsigned idx)
{
    MrBlendJob *j = opaque;
    size_t i = (size_t)y0 * j->pw, end = (size_t)y1 * j->pw;

    if (j->invert) {
        mr_blend_span(j, i, end, true, idx);
    } else {
        mr_blend_span(j, i, end, false, idx);
    }
}

bool vivian_eye_mr_blend(VivianEyeMr *m, bool right, int64_t display,
                         uint8_t *dst, const uint8_t *alpha,
                         unsigned pw, unsigned ph)
{
    const uint8_t *cam;
    unsigned i, n;
    uint64_t clip = 0, dis = 0;
    int64_t t0 = vivian_timing_t0(m->s->timing);
    MrBlendJob job, *j = &job;
    VivianPar *par;

    /*
     * VIVIAN_T_CAMERA: for the rgb / file cameras the plane is cached per
     * panel size (M5.11 round 3), so apart from the first eye at each size
     * this segment times only the cache check (about 0); it is not a per-frame
     * cost comparable with rounds 1 and 2. Since round 4 the dir camera also
     * reuses its plane while the image content, matrix and panel size stay
     * the same (head still): such frames time the cache check plus any
     * changed-name PPM read (about 0.2 ms), the others the full reprojection.
     * For the dir camera this segment is therefore a mix of the two; report
     * still and moving frames separately rather than comparing one number
     * with rounds 1 to 3.
     */
    if (!vivian_eye_mr_plane(m, right, display, pw, ph, &cam)) {
        vivian_timing_add(m->s->timing, VIVIAN_T_CAMERA, t0);
        return false;
    }
    vivian_timing_add(m->s->timing, VIVIAN_T_CAMERA, t0);
    t0 = vivian_timing_t0(m->s->timing);
    j->dst = dst;
    j->alpha = alpha;
    j->cam = cam;
    j->pw = pw;
    j->invert = m->inject == VIVIAN_EYE_MR_INJECT_ALPHA_INVERT;
    j->term = (const uint8_t (*)[256])m->blend_term;
    par = vivian_ep_par(m->s);
    n = vivian_par_ranges(par, ph);
    vivian_par_rows(par, ph, mr_blend_rows, j);
    for (i = 0; i < n; i++) {
        clip += j->clip[i];
        dis += j->dis[i];
    }
    vivian_timing_add(m->s->timing, VIVIAN_T_BLEND, t0);
    m->n_blend++;
    m->n_clip += clip;
    m->n_disagree += dis;
    VLOG_S(m->s->log, VIVIAN_STREAM_FRAME, "mr",
           "eye=%s cam=%s inject=%s clip=%" PRIu64 " alphadis=%" PRIu64,
           right ? "R" : "L", mr_cam_name(m->cam),
           vivian_eye_mr_inject_name(m->inject), clip, dis);
    return true;
}

/* --------------------------------------------------------------- lifetime */

void vivian_eye_mr_svc_reset(VivianEyeMr *m)
{
    if (m && m->dir) {
        vivian_eye_cam_svc_reset(m->dir);
    }
}

bool vivian_eye_mr_stalled(VivianEyeMr *m)
{
    return m && m->dir && vivian_eye_cam_stalled(m->dir);
}

VivianEyeMr *vivian_eye_mr_new(VivianEPState *s, const char *camera,
                               const char *inject, const char *reproject,
                               const char *stall, Error **errp)
{
    VivianEyeMr *m = g_new0(VivianEyeMr, 1);
    unsigned a, c;

    m->s = s;
    m->cam = MR_CAM_OFF;
    m->inject = VIVIAN_EYE_MR_INJECT_OFF;

    for (a = 0; a < 256; a++) {
        for (c = 0; c < 256; c++) {
            m->blend_term[a][c] = (uint8_t)(((255u - a) * c + 127u) / 255u);
        }
    }

    if (camera && camera[0] && !g_str_equal(camera, "off")) {
        if (g_str_has_prefix(camera, "rgb:")) {
            unsigned r, g, b;

            /* '/' and not ',': a comma would end the -device option. */
            if (sscanf(camera + 4, "%u/%u/%u", &r, &g, &b) != 3 ||
                r > 255 || g > 255 || b > 255) {
                error_setg(errp, "vivian-ep: frame-mr-camera=rgb:R/G/B needs "
                           "three values 0..255 separated by '/'");
                goto fail;
            }
            m->cam = MR_CAM_RGB;
            m->rgb[0] = (uint8_t)r;
            m->rgb[1] = (uint8_t)g;
            m->rgb[2] = (uint8_t)b;
        } else if (g_str_has_prefix(camera, "file:")) {
            const char *why = "?";

            m->still = vivian_frame_ppm_read(camera + 5, &m->still_w,
                                             &m->still_h, &why);
            if (!m->still) {
                error_setg(errp, "vivian-ep: frame-mr-camera=file:%s: %s",
                           camera + 5, why);
                goto fail;
            }
            m->path = g_strdup(camera + 5);
            m->cam = MR_CAM_FILE;
        } else if (g_str_has_prefix(camera, "dir:")) {
            m->dir = vivian_eye_cam_new(s, camera + 4, reproject, errp);
            if (!m->dir) {
                goto fail;
            }
            if (stall && stall[0]) {
                unsigned long v;
                char *end = NULL;

                v = strtoul(stall, &end, 10);
                if (!end || *end || v > 1000) {
                    error_setg(errp, "vivian-ep: frame-mr-stall must be a "
                               "number of display frames, 0..1000 "
                               "(0 = never report a stall)");
                    goto fail;
                }
                vivian_eye_cam_stall_limit(m->dir, (unsigned)v);
            }
            m->path = g_strdup(camera + 4);
            m->cam = MR_CAM_DIR;
        } else {
            error_setg(errp, "vivian-ep: frame-mr-camera must be 'off', "
                       "'rgb:R/G/B', 'file:<ppm>' or 'dir:<recording>'");
            goto fail;
        }
    }
    if (inject && inject[0] && !g_str_equal(inject, "off")) {
        if (g_str_equal(inject, "alpha-invert")) {
            m->inject = VIVIAN_EYE_MR_INJECT_ALPHA_INVERT;
        } else if (g_str_equal(inject, "no-recover")) {
            if (m->cam != MR_CAM_DIR) {
                error_setg(errp, "vivian-ep: frame-mr-inject=no-recover needs "
                           "frame-mr-camera=dir:<recording>");
                goto fail;
            }
            m->inject = VIVIAN_EYE_MR_INJECT_NO_RECOVER;
            vivian_eye_cam_no_recover(m->dir, true);
        } else if (g_str_equal(inject, "cam-stale")) {
            if (m->cam != MR_CAM_DIR) {
                error_setg(errp, "vivian-ep: frame-mr-inject=cam-stale needs "
                           "frame-mr-camera=dir:<recording>");
                goto fail;
            }
            m->inject = VIVIAN_EYE_MR_INJECT_CAM_STALE;
            vivian_eye_cam_stale(m->dir, true);
        } else {
            error_setg(errp, "vivian-ep: frame-mr-inject must be 'off', "
                       "'alpha-invert', 'cam-stale' or 'no-recover'");
            goto fail;
        }
    }
    return m;

fail:
    vivian_eye_cam_free(m->dir);
    g_free(m->still);
    g_free(m->path);
    g_free(m);
    return NULL;
}

void vivian_eye_mr_free(VivianEyeMr *m)
{
    if (!m) {
        return;
    }
    vivian_eye_cam_free(m->dir);
    g_free(m->still);
    g_free(m->path);
    g_free(m->plane);
    g_free(m);
}

int vivian_eye_mr_status(VivianEyeMr *m, char *buf, size_t len)
{
    char cam[128];
    char detail[640];

    switch (m->cam) {
    case MR_CAM_RGB:
        snprintf(cam, sizeof(cam), "rgb:%u/%u/%u", m->rgb[0], m->rgb[1],
                 m->rgb[2]);
        break;
    case MR_CAM_FILE:
        snprintf(cam, sizeof(cam), "file:%ux%u", m->still_w, m->still_h);
        break;
    case MR_CAM_DIR:
        snprintf(cam, sizeof(cam), "dir");
        break;
    case MR_CAM_OFF:
    default:
        snprintf(cam, sizeof(cam), "off");
        break;
    }
    mr_cam_detail(m, detail, sizeof(detail));
    return snprintf(buf, len,
                    "cam=%s inject=%s blended=%" PRIu64 " clip=%" PRIu64
                    " alphadis=%" PRIu64 " noplane=%" PRIu64 "%s%s",
                    cam, vivian_eye_mr_inject_name(m->inject),
                    m->n_blend, m->n_clip, m->n_disagree, m->n_noplane,
                    detail[0] ? " " : "", detail);
}
