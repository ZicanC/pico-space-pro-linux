/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: the DFS unfold stage of the eye backend (stage B16).
 * Specification: docs/b16-dfs-decoder.md section 7.
 *
 * This is the SECOND implementation of the documented algorithm. The first is
 * the independent CPU reference decoder in userspace/dfs/, which is the one
 * written straight from the records; this one exists so that the model can
 * actually produce unfolded panels in dpu mode, and so that a qtest can hold
 * the two side by side on the same frame. They share NO code on purpose: an
 * agreement between them is a check, a shared bug would not be.
 *
 * Scope here is deliberately smaller than the reference decoder's:
 *
 *   - only the nearest-neighbour sampling rule (reference decoder's
 *     interp=nearest). The reference decoder also has bilinear and lanczos3;
 *     the record's own default filter is lanczos3 (b15-dfs-vivian-side.md
 *     section 4.5), so this stage is NOT a model of the DPU's picture quality
 *     and must not be read as one. It is a model of the GEOMETRY.
 *   - only fs_mode 2, the 5x5 partition (section 4.4).
 *
 * Evidence, kept apart exactly as in the reference decoder:
 *   carrier (pixels -> 172 u16)      AP-side only, docs/b15-comparison.md
 *                                    "载体层". Single-sourced.
 *   structure (172 u16 -> fields)    Vivian side, sections 5.1, 5.2, 5.4.
 *   zones (the unfold)               Vivian side, sections 4.2, 4.3.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-eyes.h"
#include "vivian-frame.h"
#include "vivian-log.h"
#include "vivian-par.h"

/* ---- the structure, record section 5.1 [确认] ------------------------- */

#define DFS_N_ELEMS   172u
#define DFS_ZONES       5u
#define DFS_I_START     0u
#define DFS_I_CRC_LO    2u
#define DFS_I_CRC_HI    3u
#define DFS_I_FS_MODE   6u
#define DFS_I_DPU_INFO  8u
#define DFS_I_TCXO     30u
#define DFS_I_TCYO     35u
#define DFS_I_TCXI     40u
#define DFS_I_TCYI     72u
#define DFS_I_SFX     104u
#define DFS_I_SFY     136u
#define DFS_I_END     168u
#define DFS_MARK      240u
#define DFS_SF_ONE   4096u
#define DFS_CRC_FIRST   4u
#define DFS_CRC_LAST  168u
#define DFS_FS_5X5      2u

/* the carrier, docs/b15-comparison.md "载体层" (AP-side evidence) */
#define DFS_CARRIER_PX (DFS_N_ELEMS * 8u)       /* 1376 */
#define DFS_LEVEL_HI    128u                    /* >= this is a 1 */

/*
 * The device's own startup preset, record section 4.3 [确认]: what VstService
 * writes into the DFS registers from bist.meta_enc.meta_data at boot. The
 * model is a model of Vivian, so Vivian's startup preset belongs in it.
 * Output zone widths 512/704/1120/704/512, heights 640/704/1152/704/640,
 * centre 1120x1152 at 1:1.
 */
static const unsigned dfs_preset_tcxo[DFS_ZONES] = { 512, 1216, 2336, 3040, 3552 };
static const unsigned dfs_preset_tcxi[DFS_ZONES] = { 128,  480, 1600, 1952, 2080 };
static const unsigned dfs_preset_tcyo[DFS_ZONES] = { 640, 1344, 2496, 3200, 3840 };
static const unsigned dfs_preset_tcyi[DFS_ZONES] = { 160,  512, 1664, 2016, 2176 };
static const unsigned dfs_preset_sf[DFS_ZONES]   = { 1024, 2048, 4096, 2048, 1024 };

typedef struct DfsZones {
    bool valid;
    unsigned in_w, in_h, out_w, out_h;
    unsigned tcxo[DFS_ZONES], tcyo[DFS_ZONES];
    unsigned tcxi[DFS_ZONES], tcyi[DFS_ZONES];
    unsigned sfx[DFS_ZONES], sfy[DFS_ZONES];
} DfsZones;

/*
 * The unfold's index tables (M5.11). For one set of zones and one panel size
 * the source column of every output column, and the source row of every
 * output row, are fixed; computing them per pixel (a 64-bit division each)
 * was most of the unfold. They are built once per (zones, panel size) and
 * rebuilt whenever either changes - a new gaze point moves the zones, so a
 * stale table can never be used. Runs of consecutive source columns (the 1:1
 * zone) are copied as one block. The output is meant to be byte for byte
 * what the per pixel loop produced: qtest-vivian-eyes.py compares whole panels
 * against a port of that loop (frame zones, a zone change and back, the
 * preset), on a reduced geometry; full-size frames were compared once, old
 * binary against new, through the qtest transcripts' panel hashes.
 */
#define DFS_NONE UINT32_MAX

typedef struct DfsSeg {
    unsigned ox, n;                 /* output columns [ox, ox + n) */
    uint32_t sx;                    /* first source column (copy) */
    uint8_t kind;                   /* 0 black, 1 copy, 2 gather via col[] */
} DfsSeg;

typedef struct DfsMap {
    bool ok;
    DfsZones key;
    unsigned pw, ph;
    uint32_t *col, *row;            /* source index or DFS_NONE */
    DfsSeg *seg;
    unsigned n_seg;
} DfsMap;

struct VivianEyeDfs {
    VivianEPState *s;
    DfsMap map[2];                  /* per eye */
    uint64_t n_map_build;
    VivianEyeDfsRow row;
    VivianEyeDfsInvalid invalid;
    DfsZones prev[2];               /* per eye, for invalid=hold */
    DfsZones used[2];               /* per eye, what the last frame unfolded
                                     * with - the alpha half of an MR frame
                                     * reuses exactly this (stage B18d) */
    uint64_t n_frame, n_preset, n_hold, n_refuse;
    uint64_t n_redundancy;
};

const char *vivian_eye_dfs_row_name(VivianEyeDfsRow v)
{
    return v == VIVIAN_EYE_DFS_ROW_BOTTOM ? "bottom" : "top";
}

const char *vivian_eye_dfs_invalid_name(VivianEyeDfsInvalid v)
{
    switch (v) {
    case VIVIAN_EYE_DFS_INVALID_REFUSE: return "refuse";
    case VIVIAN_EYE_DFS_INVALID_HOLD:   return "hold";
    case VIVIAN_EYE_DFS_INVALID_PRESET:
    default:                            return "preset";
    }
}

/* ---- layer 2: CRC-32 over elements 4..167 as u16 LE, section 5.4 ----- */

static uint32_t dfs_crc32(const uint8_t *p, size_t n)
{
    uint32_t crc = 0xffffffffu;
    size_t i;
    int b;

    for (i = 0; i < n; i++) {
        crc ^= p[i];
        for (b = 0; b < 8; b++) {
            crc = (crc & 1) ? (crc >> 1) ^ 0xedb88320u : crc >> 1;
        }
    }
    return crc ^ 0xffffffffu;
}

static uint32_t dfs_meta_crc(const uint16_t *e)
{
    uint8_t buf[(DFS_CRC_LAST - DFS_CRC_FIRST) * 2];
    unsigned i;

    for (i = DFS_CRC_FIRST; i < DFS_CRC_LAST; i++) {
        buf[(i - DFS_CRC_FIRST) * 2] = (uint8_t)(e[i] & 0xff);
        buf[(i - DFS_CRC_FIRST) * 2 + 1] = (uint8_t)(e[i] >> 8);
    }
    return dfs_crc32(buf, sizeof(buf));
}

/* ---- layer 1: the carrier row (AP-side evidence only) ---------------- */

/*
 * The metadata row of ONE eye. The row is the eye region's own first or last
 * row, not the frame's: with frame-eye-split=tb the two eyes are different
 * bands of the frame and each carries its own copy.
 */
static unsigned dfs_carrier(const uint8_t *src, unsigned sw,
                            unsigned rx, unsigned ry, unsigned rh,
                            VivianEyeDfsRow rowpos, uint16_t *elem)
{
    unsigned row = rowpos == VIVIAN_EYE_DFS_ROW_BOTTOM ? ry + rh - 1 : ry;
    unsigned n, n_red = 0;

    memset(elem, 0, DFS_N_ELEMS * sizeof(*elem));
    for (n = 0; n < DFS_CARRIER_PX; n++) {
        const uint8_t *px = src + ((size_t)row * sw + rx + n) * 3;
        unsigned lo = px[0] >= DFS_LEVEL_HI;
        unsigned hi = px[1] >= DFS_LEVEL_HI;
        unsigned b = px[2] >= DFS_LEVEL_HI;

        if (b != (lo && hi)) {
            n_red++;
        }
        elem[n / 8] = (uint16_t)(elem[n / 8] |
                                 (lo << (2 * (n % 8))) |
                                 (hi << (2 * (n % 8) + 1)));
    }
    return n_red;
}

/* ---- layer 2: the checks (see the reference decoder for the bases) --- */

static unsigned dfs_check(const uint16_t *e, unsigned eye_w, unsigned eye_h,
                          unsigned pan_w, unsigned pan_h, DfsZones *z)
{
    unsigned issues = 0, axis, k;

    memset(z, 0, sizeof(*z));
    z->in_w  = e[DFS_I_DPU_INFO + 4];
    z->in_h  = e[DFS_I_DPU_INFO + 5];
    z->out_w = e[DFS_I_DPU_INFO + 6];
    z->out_h = e[DFS_I_DPU_INFO + 7];
    for (k = 0; k < DFS_ZONES; k++) {
        z->tcxo[k] = e[DFS_I_TCXO + k];
        z->tcyo[k] = e[DFS_I_TCYO + k];
        z->tcxi[k] = e[DFS_I_TCXI + k];
        z->tcyi[k] = e[DFS_I_TCYI + k];
        z->sfx[k]  = e[DFS_I_SFX + k];
        z->sfy[k]  = e[DFS_I_SFY + k];
    }
    if (e[DFS_I_START] != DFS_MARK || e[DFS_I_END] != DFS_MARK) {
        issues++;                                   /* [实验] markers */
    }
    if ((((uint32_t)e[DFS_I_CRC_HI] << 16) | e[DFS_I_CRC_LO]) !=
        dfs_meta_crc(e)) {
        issues++;                                   /* [实验] crc */
    }
    if (e[DFS_I_FS_MODE] != DFS_FS_5X5) {
        issues++;                                   /* [确认]/[实验] fs_mode */
    }
    if (z->in_w != eye_w || z->in_h != eye_h ||
        z->out_w != pan_w || z->out_h != pan_h) {
        issues++;                                   /* [实验] sizes */
    }
    for (axis = 0; axis < 2; axis++) {
        const unsigned *tco = axis ? z->tcyo : z->tcxo;
        const unsigned *tci = axis ? z->tcyi : z->tcxi;
        const unsigned *sf = axis ? z->sfy : z->sfx;
        unsigned out_size = axis ? z->out_h : z->out_w;
        unsigned in_size = axis ? z->in_h : z->in_w;
        unsigned prev_o = 0, prev_i = 0;

        if (tco[DFS_ZONES - 1] != out_size ||
            tci[DFS_ZONES - 1] != in_size) {
            issues++;                               /* [实验] last == size */
        }
        for (k = 0; k < DFS_ZONES; k++) {
            unsigned wo, wi;

            if (tco[k] < prev_o || tci[k] < prev_i) {
                issues++;                           /* [实验] monotonic */
                prev_o = tco[k];
                prev_i = tci[k];
                continue;
            }
            wo = tco[k] - prev_o;
            wi = tci[k] - prev_i;
            if (wo && (sf[k] == 0 || sf[k] > DFS_SF_ONE)) {
                issues++;                           /* [实验] sf range */
            }
            if ((uint64_t)wo * sf[k] != (uint64_t)wi * DFS_SF_ONE) {
                issues++;                           /* [实验] consistency */
            }
            prev_o = tco[k];
            prev_i = tci[k];
        }
    }
    z->valid = issues == 0;
    return issues;
}

static void dfs_zones_preset(unsigned eye_w, unsigned eye_h,
                             unsigned pan_w, unsigned pan_h, DfsZones *z)
{
    unsigned k;

    memset(z, 0, sizeof(*z));
    z->valid = true;
    z->in_w = eye_w;
    z->in_h = eye_h;
    z->out_w = pan_w;
    z->out_h = pan_h;
    for (k = 0; k < DFS_ZONES; k++) {
        z->tcxo[k] = dfs_preset_tcxo[k];
        z->tcxi[k] = dfs_preset_tcxi[k];
        z->tcyo[k] = dfs_preset_tcyo[k];
        z->tcyi[k] = dfs_preset_tcyi[k];
        z->sfx[k] = dfs_preset_sf[k];
        z->sfy[k] = dfs_preset_sf[k];
    }
}

/* ---- layer 3: the unfold, nearest neighbour -------------------------- */

/*
 * Sampling rule (a) of userspace/dfs/psl-dfs-unfold.c, in integers:
 *   pos2 = 2 * in_start * SF_ONE + (2u + 1) * sf - SF_ONE     [in 1/8192 px]
 *   nearest index = (pos2 + SF_ONE) / (2 * SF_ONE)            [floor]
 * A 1:1 zone (sf = SF_ONE) gives exactly in_start + u, so it is a copy.
 */
static unsigned dfs_nearest(unsigned in_start, unsigned u, unsigned sf,
                            unsigned lo, unsigned hi)
{
    uint64_t pos2 = 2ULL * in_start * DFS_SF_ONE +
                    (uint64_t)(2 * u + 1) * sf;
    uint64_t idx;

    if (pos2 < DFS_SF_ONE) {
        return lo;
    }
    pos2 -= DFS_SF_ONE;                        /* the -0.5 of the rule */
    idx = (pos2 + DFS_SF_ONE) / (2ULL * DFS_SF_ONE);
    if (idx < lo) {
        return lo;
    }
    if (idx > hi) {
        return hi;
    }
    return (unsigned)idx;
}

static bool dfs_zones_same(const DfsZones *a, const DfsZones *b)
{
    return a->in_w == b->in_w && a->in_h == b->in_h &&
           !memcmp(a->tcxo, b->tcxo, sizeof(a->tcxo)) &&
           !memcmp(a->tcyo, b->tcyo, sizeof(a->tcyo)) &&
           !memcmp(a->tcxi, b->tcxi, sizeof(a->tcxi)) &&
           !memcmp(a->tcyi, b->tcyi, sizeof(a->tcyi)) &&
           !memcmp(a->sfx, b->sfx, sizeof(a->sfx)) &&
           !memcmp(a->sfy, b->sfy, sizeof(a->sfy));
}

/*
 * The tables follow the per-pixel loop this replaced exactly: zones are
 * visited in the same order with the same validity checks, and a later zone
 * overwrites an earlier one where they would overlap, as the loop's writes
 * did. Columns and rows no valid zone reaches stay black.
 */
static const DfsMap *dfs_map(VivianEyeDfs *d, bool right, const DfsZones *z,
                             unsigned pw, unsigned ph)
{
    DfsMap *m = &d->map[right ? 1 : 0];
    unsigned zx, zy, o;

    if (m->ok && m->pw == pw && m->ph == ph && dfs_zones_same(&m->key, z)) {
        return m;
    }
    if (!m->col || m->pw != pw) {
        m->col = g_renew(uint32_t, m->col, pw);
        m->seg = g_renew(DfsSeg, m->seg, pw);
    }
    if (!m->row || m->ph != ph) {
        m->row = g_renew(uint32_t, m->row, ph);
    }
    m->pw = pw;
    m->ph = ph;
    m->key = *z;
    for (o = 0; o < pw; o++) {
        m->col[o] = DFS_NONE;
    }
    for (o = 0; o < ph; o++) {
        m->row[o] = DFS_NONE;
    }
    for (zy = 0; zy < DFS_ZONES; zy++) {
        unsigned oy0 = zy ? z->tcyo[zy - 1] : 0, oy1 = z->tcyo[zy];
        unsigned iy0 = zy ? z->tcyi[zy - 1] : 0, iy1 = z->tcyi[zy];

        if (oy1 <= oy0 || oy1 > ph || iy1 > z->in_h || iy1 == 0) {
            continue;
        }
        for (o = oy0; o < oy1; o++) {
            m->row[o] = dfs_nearest(iy0, o - oy0, z->sfy[zy], iy0, iy1 - 1);
        }
    }
    for (zx = 0; zx < DFS_ZONES; zx++) {
        unsigned ox0 = zx ? z->tcxo[zx - 1] : 0, ox1 = z->tcxo[zx];
        unsigned ix0 = zx ? z->tcxi[zx - 1] : 0, ix1 = z->tcxi[zx];

        if (ox1 <= ox0 || ox1 > pw || ix1 > z->in_w || ix1 == 0) {
            continue;
        }
        for (o = ox0; o < ox1; o++) {
            m->col[o] = dfs_nearest(ix0, o - ox0, z->sfx[zx], ix0, ix1 - 1);
        }
    }
    /* segments: black runs, copy runs (consecutive source columns), gathers */
    m->n_seg = 0;
    for (o = 0; o < pw;) {
        DfsSeg *sg = &m->seg[m->n_seg++];
        unsigned e = o + 1;

        sg->ox = o;
        sg->sx = m->col[o];
        if (m->col[o] == DFS_NONE) {
            while (e < pw && m->col[e] == DFS_NONE) {
                e++;
            }
            sg->kind = 0;
        } else {
            while (e < pw && m->col[e] != DFS_NONE && m->col[e] == m->col[e - 1] + 1) {
                e++;
            }
            if (e - o >= 8) {
                sg->kind = 1;
            } else {
                /* a gather run: up to the next copy run of 8 or a black column */
                e = o + 1;
                while (e < pw && m->col[e] != DFS_NONE) {
                    unsigned r = e + 1;

                    while (r < pw && m->col[r] != DFS_NONE && m->col[r] == m->col[r - 1] + 1 &&
                           r - e < 8) {
                        r++;
                    }
                    if (r - e >= 8) {
                        break;
                    }
                    e++;
                }
                sg->kind = 2;
            }
        }
        sg->n = e - o;
        o = e;
    }
    m->ok = true;
    d->n_map_build++;
    return m;
}

/*
 * M5.11: the rows are split across the device's worker pool (vivian-par.h).
 * The table is built (or found) before the job starts, in the calling thread;
 * during the job it, the source frame and the panel rows outside a range are
 * only read, and each range writes its own rows with the loop body below.
 */
typedef struct DfsUnfoldJob {
    const DfsMap *m;
    const uint8_t *src;
    unsigned sw, rx, ry;
    uint8_t *dst;
    unsigned pw;
} DfsUnfoldJob;

static void dfs_unfold_rows(void *opaque, unsigned y0, unsigned y1,
                            unsigned idx)
{
    const DfsUnfoldJob *j = opaque;
    const DfsMap *m = j->m;
    const uint8_t *src = j->src;
    const unsigned sw = j->sw, rx = j->rx, ry = j->ry, pw = j->pw;
    uint8_t *dst = j->dst;
    unsigned oy, i, k;

    (void)idx;
    for (oy = y0; oy < y1; oy++) {
        uint8_t *drow = dst + (size_t)oy * pw * 3;
        const uint8_t *srow;

        if (m->row[oy] == DFS_NONE) {
            memset(drow, 0, (size_t)pw * 3);
            continue;
        }
        srow = src + ((size_t)(ry + m->row[oy]) * sw + rx) * 3;
        for (i = 0; i < m->n_seg; i++) {
            const DfsSeg *sg = &m->seg[i];
            uint8_t *out = drow + (size_t)sg->ox * 3;

            if (sg->kind == 0) {
                memset(out, 0, (size_t)sg->n * 3);
            } else if (sg->kind == 1) {
                memcpy(out, srow + (size_t)sg->sx * 3, (size_t)sg->n * 3);
            } else {
                const uint32_t *col = m->col + sg->ox;

                for (k = 0; k < sg->n; k++, out += 3) {
                    const uint8_t *in = srow + (size_t)col[k] * 3;

                    out[0] = in[0];
                    out[1] = in[1];
                    out[2] = in[2];
                }
            }
        }
    }
}

static void dfs_unfold_zones(VivianEyeDfs *d, bool right, const DfsZones *z,
                             const uint8_t *src, unsigned sw, unsigned rx,
                             unsigned ry, uint8_t *dst, unsigned pw,
                             unsigned ph)
{
    DfsUnfoldJob j = {
        .m = dfs_map(d, right, z, pw, ph),
        .src = src, .sw = sw, .rx = rx, .ry = ry, .dst = dst, .pw = pw,
    };

    vivian_par_rows(vivian_ep_par(d->s), ph, dfs_unfold_rows, &j);
}

/* ---- the plug ------------------------------------------------------- */

static bool dfs_run(void *opaque, bool right,
                    const uint8_t *src, unsigned sw, unsigned sh,
                    unsigned rx, unsigned ry, unsigned rw, unsigned rh,
                    uint8_t *dst, unsigned pw, unsigned ph)
{
    VivianEyeDfs *d = opaque;
    uint16_t elem[DFS_N_ELEMS];
    DfsZones z;
    unsigned issues, n_red;
    const char *src_name;

    if (rw < DFS_CARRIER_PX || rh < 1) {
        VLOG_X(d->s->log, VIVIAN_STREAM_FRAME, "dfs",
               "why=narrow eye=%s w=%u need=%u", right ? "R" : "L", rw,
               DFS_CARRIER_PX);
        return false;
    }
    n_red = dfs_carrier(src, sw, rx, ry, rh, d->row, elem);
    d->n_redundancy += n_red;
    issues = dfs_check(elem, rw, rh, pw, ph, &z);

    if (z.valid) {
        src_name = "frame";
        d->n_frame++;
        d->prev[right ? 1 : 0] = z;
    } else {
        switch (d->invalid) {
        case VIVIAN_EYE_DFS_INVALID_REFUSE:
            d->n_refuse++;
            VLOG_X(d->s->log, VIVIAN_STREAM_FRAME, "dfs",
                   "why=invalid eye=%s issues=%u action=refuse",
                   right ? "R" : "L", issues);
            return false;
        case VIVIAN_EYE_DFS_INVALID_HOLD:
            if (!d->prev[right ? 1 : 0].valid) {
                d->n_refuse++;
                VLOG_X(d->s->log, VIVIAN_STREAM_FRAME, "dfs",
                       "why=invalid eye=%s issues=%u action=hold-no-prev",
                       right ? "R" : "L", issues);
                return false;
            }
            /*
             * The held zones were checked against the eye size of the frame
             * they came from; reading this frame with them is only safe at
             * that size (the unfold reads up to in_w x in_h of the eye).
             */
            if (d->prev[right ? 1 : 0].in_w != rw ||
                d->prev[right ? 1 : 0].in_h != rh) {
                d->n_refuse++;
                VLOG_X(d->s->log, VIVIAN_STREAM_FRAME, "dfs",
                       "why=invalid eye=%s issues=%u action=hold-geom "
                       "held=%ux%u now=%ux%u", right ? "R" : "L", issues,
                       d->prev[right ? 1 : 0].in_w, d->prev[right ? 1 : 0].in_h,
                       rw, rh);
                return false;
            }
            z = d->prev[right ? 1 : 0];
            src_name = "hold";
            d->n_hold++;
            break;
        case VIVIAN_EYE_DFS_INVALID_PRESET:
        default:
            dfs_zones_preset(rw, rh, pw, ph, &z);
            src_name = "preset";
            d->n_preset++;
            break;
        }
    }
    VLOG_S(d->s->log, VIVIAN_STREAM_FRAME, "dfs",
           "eye=%s zones=%s issues=%u redundancy=%u crc=%08x/%08x",
           right ? "R" : "L", src_name, issues, n_red,
           ((uint32_t)elem[DFS_I_CRC_HI] << 16) | elem[DFS_I_CRC_LO],
           dfs_meta_crc(elem));

    d->used[right ? 1 : 0] = z;
    dfs_unfold_zones(d, right, &z, src, sw, rx, ry, dst, pw, ph);
    return true;
}

/*
 * The alpha half of an MR link frame (docs/b18-mr-plan.md): no metadata row of
 * its own, so it is unfolded with the zones this eye's last successful decode
 * used. Fails when there has been no such decode.
 */
bool vivian_eye_dfs_again(VivianEyeDfs *d, bool right, const uint8_t *src,
                          unsigned sw, unsigned rx, unsigned ry,
                          unsigned rw, unsigned rh,
                          uint8_t *dst, unsigned pw, unsigned ph)
{
    const DfsZones *z = &d->used[right ? 1 : 0];

    (void)rw; (void)rh;
    if (!z->valid) {
        return false;
    }
    dfs_unfold_zones(d, right, z, src, sw, rx, ry, dst, pw, ph);
    return true;
}

VivianEyeDfs *vivian_eye_dfs_new(VivianEPState *s, const char *row,
                                 const char *invalid, Error **errp)
{
    VivianEyeDfs *d = g_new0(VivianEyeDfs, 1);

    d->s = s;
    d->row = VIVIAN_EYE_DFS_ROW_TOP;
    d->invalid = VIVIAN_EYE_DFS_INVALID_PRESET;

    if (row && row[0]) {
        if (g_str_equal(row, "top")) {
            d->row = VIVIAN_EYE_DFS_ROW_TOP;
        } else if (g_str_equal(row, "bottom")) {
            d->row = VIVIAN_EYE_DFS_ROW_BOTTOM;
        } else {
            error_setg(errp, "vivian-ep: frame-eye-dfs-row must be 'top' or "
                       "'bottom'");
            g_free(d);
            return NULL;
        }
    }
    if (invalid && invalid[0]) {
        if (g_str_equal(invalid, "preset")) {
            d->invalid = VIVIAN_EYE_DFS_INVALID_PRESET;
        } else if (g_str_equal(invalid, "refuse")) {
            d->invalid = VIVIAN_EYE_DFS_INVALID_REFUSE;
        } else if (g_str_equal(invalid, "hold")) {
            d->invalid = VIVIAN_EYE_DFS_INVALID_HOLD;
        } else {
            error_setg(errp, "vivian-ep: frame-eye-dfs-invalid must be "
                       "'preset', 'refuse' or 'hold'");
            g_free(d);
            return NULL;
        }
    }
    return d;
}

void vivian_eye_dfs_free(VivianEyeDfs *d)
{
    unsigned i;

    if (!d) {
        return;
    }
    for (i = 0; i < 2; i++) {
        g_free(d->map[i].col);
        g_free(d->map[i].row);
        g_free(d->map[i].seg);
    }
    g_free(d);
}

void vivian_eye_dfs_ops(VivianEyeDfs *d, VivianEyeUnfoldOps *ops)
{
    ops->name = "dfs";
    ops->run = dfs_run;
    ops->opaque = d;
}

int vivian_eye_dfs_status(VivianEyeDfs *d, char *buf, size_t len)
{
    return snprintf(buf, len,
                    "dfsrow=%s dfsinvalid=%s dfsframe=%" PRIu64
                    " dfspreset=%" PRIu64 " dfshold=%" PRIu64
                    " dfsrefuse=%" PRIu64 " dfsredundancy=%" PRIu64,
                    vivian_eye_dfs_row_name(d->row),
                    vivian_eye_dfs_invalid_name(d->invalid),
                    d->n_frame, d->n_preset, d->n_hold, d->n_refuse,
                    d->n_redundancy);
}
