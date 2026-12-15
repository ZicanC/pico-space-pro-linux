/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: display frame tap.
 * Specification: docs/b11-frame-interface.md. Interface: vivian-frame.h.
 *
 * Three ways in, one way through:
 *   console   a DisplayChangeListener on the virtual adapter's console; every
 *             qemu_console_update() of that console (which is what
 *             VIRTIO_GPU_CMD_RESOURCE_FLUSH ends in) offers one frame;
 *   replay    the hook "frame replay <path>" reads a binary PPM (P6) from the
 *             host and offers it as one frame, without a compositor;
 *   backend   vivian_frame_emit(), how the B13 eye backend records its output.
 *
 * Every offered frame is converted to the canonical payload - height rows of
 * width * 3 bytes, R, G, B, 8 bits each, no padding - with pixman, exactly as
 * QMP screendump does, so the payload does not depend on the surface format
 * the adapter happens to use. The frame number is read out of the pixels
 * (vivian_frame_mark_decode); an independent channel may only confirm it.
 */

#include "qemu/osdep.h"
#include <glib/gstdio.h>
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/notify.h"
#include "qemu/timer.h"
#include "system/system.h"
#include "ui/console.h"
#include "ui/surface.h"
#include "ui/qemu-pixman.h"
#include "hw/virtio/virtio.h"
#include "vivian-ep.h"
#include "vivian-frame.h"
#include "vivian-preview.h"
#include "vivian-hooks.h"
#include "vivian-par.h"
#include "vivian-svc-display.h"
#include "vivian-tsync.h"
#include "vivian-timing.h"

#define MOD "vivian-frame"

/* status / drop reasons, also the strings of the evidence table */
#define FR_OK "ok"

typedef enum FrMark {
    FR_MARK_REQUIRE = 0,
    FR_MARK_OPTIONAL,
    FR_MARK_OFF,
} FrMark;

/*
 * Fault injection on the model's INPUT side (frame-inject, stage B14 item 3).
 * The eye backend already injects on the output side; this is the other end, so
 * that a detector which checks "every frame number arrived, in order, exactly
 * once" has a case it must reject. Off by default: with frame-inject unset the
 * pipeline below is the one every frozen result was produced with.
 */
typedef enum FrInject {
    FR_INJECT_OFF = 0,
    FR_INJECT_DROP,             /* drop every Nth frame from outside */
    FR_INJECT_REPLAY,           /* offer the PREVIOUS frame's pixels again */
} FrInject;

struct VivianFrame {
    VivianEPState *s;
    bool realized;
    bool enabled;                   /* frame-tap == console */
    FrMark mark_mode;
    unsigned cell;
    bool bottom;
    const char *mode;               /* declared mode string */
    uint32_t max;
    bool dup_ok;
    bool gate_display;      /* frame-gate=display (stage B12) */
    bool csv_drops;
    FrInject inject;        /* frame-inject (stage B14), default off */
    uint32_t inject_every;

    /* console side */
    Notifier mid_notifier;          /* machine init done */
    bool mid_registered;
    DisplayChangeListener dcl;
    bool dcl_registered;
    /*
     * "frame dump off": keep recording every frame in frames.csv and the
     * transcript, but write no PPM / sidecar for it (the file column is "-").
     * A bypass frame and its two eyes are ~80 MB; psl displaytest at GPU
     * speed turns dumping on only around the frames it reads. Default on.
     */
    bool dump_off;
    QemuConsole *con;
    char *con_label;
    DisplaySurface *surface;        /* current, not owned */
    unsigned switch_seq;            /* frame-unlock: dpy_gfx_switch calls */

    /* capture state */
    uint8_t *rgb;                   /* reusable canonical payload buffer */
    size_t rgb_cap;
    uint8_t *prev;                  /* last recorded input frame (frame-inject=replay) */
    size_t prev_cap;
    unsigned prev_w, prev_h;
    uint64_t n_offer;               /* input frames counted for the injector */
    uint64_t n_inject;              /* injections actually performed */
    unsigned seq[4];                /* per kind */
    int64_t last_frame_no;
    uint64_t n_updates;
    uint64_t n_in, n_out;
    uint64_t n_drop;
    const char *last_drop;          /* reason of the latest drop (frame-timing) */

    /* files */
    char *dir;
    FILE *csv;

    VivianFrameSinkFn sink;
    void *sink_opaque;
};

/* ------------------------------------------------------------- marker */

static uint8_t fr_crc8(const uint8_t *p, size_t len)
{
    uint8_t crc = 0;
    size_t i;
    int b;

    for (i = 0; i < len; i++) {
        crc ^= p[i];
        for (b = 0; b < 8; b++) {
            crc = (crc & 0x80) ? (uint8_t)((crc << 1) ^ 0x07) : (uint8_t)(crc << 1);
        }
    }
    return crc;
}

void vivian_frame_mark_geom(const VivianFrame *f, unsigned *cell,
                            bool *bottom)
{
    *cell = f->cell;
    *bottom = f->bottom;
}

void vivian_frame_mark_encode(uint8_t *out, VivianFrameKind kind,
                              uint32_t frame_no, uint8_t flags)
{
    out[0] = VIVIAN_FRAME_MARK_MAGIC;
    out[1] = (uint8_t)((VIVIAN_FRAME_MARK_VERSION << 4) | (kind & 0xf));
    out[2] = (uint8_t)(frame_no >> 24);
    out[3] = (uint8_t)(frame_no >> 16);
    out[4] = (uint8_t)(frame_no >> 8);
    out[5] = (uint8_t)frame_no;
    out[6] = flags;
    out[7] = fr_crc8(out, 7);
}

/* Luma of the central quarter of cell i, from canonical RGB rows. */
static int fr_cell_bit(const uint8_t *rgb, unsigned w, unsigned cell,
                       unsigned y0, unsigned i)
{
    unsigned x0 = i * cell + cell / 4;
    unsigned x1 = i * cell + cell - cell / 4;
    unsigned ys = y0 + cell / 4;
    unsigned ye = y0 + cell - cell / 4;
    uint64_t sum = 0;
    unsigned n = 0;
    unsigned x, y;

    for (y = ys; y < ye; y++) {
        for (x = x0; x < x1; x++) {
            const uint8_t *p = rgb + ((size_t)y * w + x) * 3;
            sum += (54u * p[0] + 183u * p[1] + 19u * p[2]) >> 8;
            n++;
        }
    }
    if (n == 0) {
        return -1;
    }
    sum /= n;
    if (sum <= 63) {
        return 0;
    }
    if (sum >= 192) {
        return 1;
    }
    return -1;
}

int vivian_frame_mark_decode(const uint8_t *rgb, unsigned w, unsigned h,
                             unsigned cell, bool bottom,
                             VivianFrameKind *kind, uint32_t *frame_no,
                             uint8_t *flags, const char **why)
{
    uint8_t b[VIVIAN_FRAME_MARK_BYTES] = { 0 };
    unsigned y0, i;
    int bit;

    if (cell < 2) {
        *why = "cell";
        return -EINVAL;
    }
    if (w < cell * VIVIAN_FRAME_MARK_CELLS || h < cell) {
        *why = "size";
        return -EINVAL;
    }
    y0 = bottom ? h - cell : 0;
    for (i = 0; i < VIVIAN_FRAME_MARK_CELLS; i++) {
        bit = fr_cell_bit(rgb, w, cell, y0, i);
        if (bit < 0) {
            *why = "level";
            return -EINVAL;
        }
        b[i / 8] |= (uint8_t)(bit << (7 - (i % 8)));
    }
    if (b[0] != VIVIAN_FRAME_MARK_MAGIC) {
        *why = "magic";
        return -EINVAL;
    }
    if ((b[1] >> 4) != VIVIAN_FRAME_MARK_VERSION) {
        *why = "version";
        return -EINVAL;
    }
    if (fr_crc8(b, 7) != b[7]) {
        *why = "crc";
        return -EINVAL;
    }
    if (kind) {
        *kind = (VivianFrameKind)(b[1] & 0xf);
    }
    if (frame_no) {
        *frame_no = ((uint32_t)b[2] << 24) | ((uint32_t)b[3] << 16) |
                    ((uint32_t)b[4] << 8) | b[5];
    }
    if (flags) {
        *flags = b[6];
    }
    *why = FR_OK;
    return 0;
}

void vivian_frame_mark_draw(uint8_t *rgb, unsigned w, unsigned h,
                            unsigned cell, bool bottom, VivianFrameKind kind,
                            uint32_t frame_no, uint8_t flags)
{
    uint8_t b[VIVIAN_FRAME_MARK_BYTES];
    unsigned y0, i, x, y;

    if (cell < 2 || w < cell * VIVIAN_FRAME_MARK_CELLS || h < cell) {
        return;
    }
    vivian_frame_mark_encode(b, kind, frame_no, flags);
    y0 = bottom ? h - cell : 0;
    for (i = 0; i < VIVIAN_FRAME_MARK_CELLS; i++) {
        uint8_t v = (b[i / 8] >> (7 - (i % 8))) & 1 ? 0xff : 0x00;
        for (y = y0; y < y0 + cell; y++) {
            for (x = i * cell; x < (i + 1) * cell; x++) {
                uint8_t *p = rgb + ((size_t)y * w + x) * 3;
                p[0] = p[1] = p[2] = v;
            }
        }
    }
}

/* ------------------------------------------------------------- helpers */

static const char *fr_kind_name(VivianFrameKind k)
{
    switch (k) {
    case VIVIAN_FRAME_IN:    return "in";
    case VIVIAN_FRAME_EYE_L: return "eyeL";
    case VIVIAN_FRAME_EYE_R: return "eyeR";
    case VIVIAN_FRAME_TEST:  return "test";
    default:                 return "?";
    }
}

static const char *fr_pixman_name(pixman_format_code_t f, VivianStr *b)
{
    switch (f) {
    case PIXMAN_a8r8g8b8: return "a8r8g8b8";
    case PIXMAN_x8r8g8b8: return "x8r8g8b8";
    case PIXMAN_a8b8g8r8: return "a8b8g8r8";
    case PIXMAN_x8b8g8r8: return "x8b8g8r8";
    case PIXMAN_b8g8r8a8: return "b8g8r8a8";
    case PIXMAN_b8g8r8x8: return "b8g8r8x8";
    case PIXMAN_r8g8b8:   return "r8g8b8";
    case PIXMAN_b8g8r8:   return "b8g8r8";
    case PIXMAN_r5g6b5:   return "r5g6b5";
    default:
        snprintf(b->s, sizeof(b->s), "pixman:0x%x", (unsigned)f);
        return b->s;
    }
}

/* "%XX" escape of everything outside 0x21..0x7e and '%', as the hooks do. */
static char *fr_escape(const char *s)
{
    GString *g = g_string_new(NULL);

    for (; s && *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c < 0x21 || c > 0x7e || c == '%') {
            g_string_append_printf(g, "%%%02x", c);
        } else {
            g_string_append_c(g, (char)c);
        }
    }
    return g_string_free(g, false);
}

static void fr_drop(VivianFrame *f, const char *why)
{
    g_autofree char *key = g_strdup_printf("frame:drop:%s", why);

    f->n_drop++;
    f->last_drop = why;
    if (vivian_log_once(f->s->log, key)) {
        VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "drop", "why=%s first=1", why);
    }
}

static uint8_t *fr_buf(VivianFrame *f, unsigned w, unsigned h)
{
    size_t need = (size_t)w * h * 3;

    if (need > f->rgb_cap) {
        f->rgb = g_realloc(f->rgb, need);
        f->rgb_cap = need;
    }
    return f->rgb;
}

/* ------------------------------------------------------------ PPM (P6) */

static bool fr_ppm_write(const char *path, unsigned w, unsigned h,
                         const uint8_t *rgb)
{
    FILE *fp = fopen(path, "wb");
    bool ok;

    if (!fp) {
        return false;
    }
    fprintf(fp, "P6\n%u %u\n255\n", w, h);
    ok = fwrite(rgb, 1, (size_t)w * h * 3, fp) == (size_t)w * h * 3;
    ok = (fclose(fp) == 0) && ok;
    return ok;
}

/*
 * Reads one P6 file; *why names the problem on failure. Exported because the
 * MR stage (stage B18) reads camera frames the same way.
 */
uint8_t *vivian_frame_ppm_read(const char *path, unsigned *wp, unsigned *hp,
                               const char **why)
{
    FILE *fp;
    char magic[3] = { 0 };
    long vals[3] = { 0, 0, 0 };
    int i, c;
    size_t need;
    uint8_t *buf;

    fp = fopen(path, "rb");
    if (!fp) {
        *why = "open";
        return NULL;
    }
    if (fread(magic, 1, 2, fp) != 2 || magic[0] != 'P' || magic[1] != '6') {
        *why = "magic";
        fclose(fp);
        return NULL;
    }
    for (i = 0; i < 3; i++) {
        do {
            c = fgetc(fp);
            if (c == '#') {
                while (c != '\n' && c != EOF) {
                    c = fgetc(fp);
                }
            }
        } while (c == ' ' || c == '\t' || c == '\n' || c == '\r');
        if (c < '0' || c > '9') {
            *why = "header";
            fclose(fp);
            return NULL;
        }
        vals[i] = 0;
        while (c >= '0' && c <= '9') {
            vals[i] = vals[i] * 10 + (c - '0');
            if (vals[i] > 100000) {
                *why = "header";
                fclose(fp);
                return NULL;
            }
            c = fgetc(fp);
        }
    }
    if (vals[0] < 1 || vals[1] < 1 ||
        vals[0] > VIVIAN_FRAME_MAX_DIM || vals[1] > VIVIAN_FRAME_MAX_DIM) {
        *why = "size";
        fclose(fp);
        return NULL;
    }
    if (vals[2] != 255) {
        *why = "maxval";
        fclose(fp);
        return NULL;
    }
    need = (size_t)vals[0] * vals[1] * 3;
    buf = g_malloc(need);
    if (fread(buf, 1, need, fp) != need) {
        *why = "short";
        g_free(buf);
        fclose(fp);
        return NULL;
    }
    fclose(fp);
    *wp = (unsigned)vals[0];
    *hp = (unsigned)vals[1];
    *why = FR_OK;
    return buf;
}

/* --------------------------------------------------- evidence table */

/*
 * Columns, in this exact order (docs/b11-frame-interface.md section 5). The
 * header line is written once, when the table is created.
 */
#define FR_CSV_HEADER \
    "#seq,kind,frame_no,frame_no_src,aux_frame_no,width,height,stride,format," \
    "native_format,damage_x,damage_y,damage_w,damage_h,full,vtime_ns," \
    "vclock_ns,mode,meta_src,source,sha,file,status,note\n"

static bool fr_open_files(VivianFrame *f, Error **errp)
{
    g_autofree char *csv = NULL;
    int k;

    if (!f->dir || !f->dir[0]) {
        return true;
    }
    if (g_mkdir_with_parents(f->dir, 0755) != 0) {
        error_setg_errno(errp, errno, "vivian-ep: cannot create frame-dir '%s'",
                         f->dir);
        return false;
    }
    for (k = 0; k < 4; k++) {
        g_autofree char *sub = g_build_filename(f->dir,
                                                fr_kind_name((VivianFrameKind)k),
                                                NULL);
        if (g_mkdir_with_parents(sub, 0755) != 0) {
            error_setg_errno(errp, errno, "vivian-ep: cannot create '%s'", sub);
            return false;
        }
    }
    csv = g_build_filename(f->dir, "frames.csv", NULL);
    f->csv = fopen(csv, "w");
    if (!f->csv) {
        error_setg_errno(errp, errno, "vivian-ep: cannot write '%s'", csv);
        return false;
    }
    fputs(FR_CSV_HEADER, f->csv);
    fflush(f->csv);
    return true;
}

static void fr_csv_row(VivianFrame *f, const VivianFrameInfo *fi,
                       const char *file, const char *note)
{
    if (!f->csv) {
        return;
    }
    fprintf(f->csv,
            "%u,%s,%" PRId64 ",%s,%" PRId64 ",%u,%u,%u,%s,%s,"
            "%u,%u,%u,%u,%d,%" PRId64 ",%" PRIu64 ",%s,%s,%s,%s,%s,%s,%s\n",
            fi->seq, fr_kind_name(fi->kind), fi->frame_no, fi->frame_no_src,
            fi->aux_frame_no, fi->width, fi->height, fi->stride, fi->format,
            fi->native_format, fi->dmg_x, fi->dmg_y, fi->dmg_w, fi->dmg_h,
            fi->full ? 1 : 0, fi->vtime_ns,
            fi->vclock_valid ? fi->vclock_ns : 0,
            fi->mode, fi->meta_src, fi->source, fi->sha,
            file ? file : "-", fi->status, note ? note : "-");
    fflush(f->csv);
}

static void fr_sidecar(VivianFrame *f, const VivianFrameInfo *fi,
                       const char *stem)
{
    g_autofree char *path = NULL;
    g_autofree char *vclock = NULL;
    FILE *fp;

    if (!f->dir || !f->dir[0]) {
        return;
    }
    path = g_strdup_printf("%s/%s/%s.json", f->dir, fr_kind_name(fi->kind), stem);
    fp = fopen(path, "w");
    if (!fp) {
        return;
    }
    vclock = fi->vclock_valid ? g_strdup_printf("%" PRIu64, fi->vclock_ns)
                              : g_strdup("null");
    fprintf(fp,
            "{\"seq\":%u,\"kind\":\"%s\",\"frame_no\":%" PRId64 ","
            "\"frame_no_src\":\"%s\",\"aux_frame_no\":%" PRId64 ","
            "\"mark_flags\":%u,\"width\":%u,\"height\":%u,\"stride\":%u,"
            "\"format\":\"%s\",\"native_format\":\"%s\","
            "\"damage\":[%u,%u,%u,%u],\"full\":%s,"
            "\"vtime_ns\":%" PRId64 ",\"vclock_ns\":%s,"
            "\"mode\":\"%s\",\"meta_src\":\"%s\",\"source\":\"%s\","
            "\"sha256\":\"%s\",\"status\":\"%s\"}\n",
            fi->seq, fr_kind_name(fi->kind), fi->frame_no, fi->frame_no_src,
            fi->aux_frame_no, fi->mark_flags, fi->width, fi->height,
            fi->stride, fi->format, fi->native_format,
            fi->dmg_x, fi->dmg_y, fi->dmg_w, fi->dmg_h,
            fi->full ? "true" : "false", fi->vtime_ns, vclock,
            fi->mode, fi->meta_src, fi->source, fi->sha, fi->status);
    fclose(fp);
}

/* ------------------------------------------------------- the pipeline */

/* Counts a drop and, with frame-csv-drops=on, gives it a row of its own. */
static bool fr_offer_drop(VivianFrame *f, const char *why,
                          VivianFrameInfo *fi, const char *file)
{
    fr_drop(f, why);
    if (f->csv_drops && f->csv) {
        g_autofree char *status = g_strdup_printf("drop:%s", why);
        fi->status = status;
        fr_csv_row(f, fi, file, NULL);
        fi->status = FR_OK;
    }
    return false;
}

/*
 * One offered frame. rgb holds h rows of w * 3 bytes and stays owned by the
 * caller. Returns true when the frame was recorded.
 */
static bool fr_offer(VivianFrame *f, VivianFrameKind kind, const uint8_t *rgb,
                     unsigned w, unsigned h, const char *native,
                     const char *source, unsigned dx, unsigned dy,
                     unsigned dw, unsigned dh)
{
    VivianFrameInfo fi = { 0 };
    const bool is_eye = kind == VIVIAN_FRAME_EYE_L || kind == VIVIAN_FRAME_EYE_R;
    VivianFrameKind mkind = kind;
    uint32_t mno = 0;
    uint8_t mflags = 0;
    const char *why = FR_OK;
    const uint8_t *px = rgb;        /* what is decoded, hashed, dumped and sunk */
    const char *note = NULL;
    bool inject_replay = false;
    g_autofree char *hex = NULL;
    g_autofree char *stem = NULL;
    g_autofree char *file = NULL;
    bool have_mark = false;
    uint64_t vts = 0;
    int64_t tf0;
    int rc;

    /*
     * Geometry and timing first: a dropped update is described by the same
     * row as a captured one (frame-csv-drops), with status "drop:<reason>".
     */
    fi.kind = kind;
    fi.frame_no = -1;
    fi.frame_no_src = "none";
    fi.aux_frame_no = -1;
    fi.width = w;
    fi.height = h;
    fi.stride = w * 3;
    fi.format = "RGB8";
    fi.native_format = native;
    fi.dmg_x = dx;
    fi.dmg_y = dy;
    fi.dmg_w = dw;
    fi.dmg_h = dh;
    fi.full = dx == 0 && dy == 0 && dw == w && dh == h;
    fi.vtime_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (vivian_tsync_vclock(f->s->tsync, fi.vtime_ns, &vts)) {
        fi.vclock_ns = vts;
        fi.vclock_valid = true;
    }
    fi.mode = f->mode;
    fi.meta_src = "none";
    fi.source = source;
    fi.status = FR_OK;
    snprintf(fi.sha, sizeof(fi.sha), "-");

    if (f->max && f->n_in >= f->max && !is_eye) {
        return fr_offer_drop(f, "max", &fi, NULL);
    }
    /*
     * frame-gate=display: while the display service says the panels are not
     * lit, a frame from outside is not evidence of anything the panels showed,
     * so it is dropped ("display-off"). The service keeps the count; see
     * docs/b12-display-rpc.md section 6. Checked before the marker is decoded
     * (it does not depend on it) so that the injector below counts only the
     * frames that would otherwise reach the evidence table.
     */
    if (!is_eye && f->gate_display &&
        !vivian_display_frames_allowed(f->s->display)) {
        return fr_offer_drop(f, "display-off", &fi, NULL);
    }
    /*
     * frame-inject: every Nth frame that arrives from outside is either
     * swallowed (a gap in the frame numbers) or replaced by the pixels of the
     * previous one (a stale frame, recorded under its OLD number because the
     * duplicate check is bypassed for it). Both are what a continuity check
     * must catch; see docs/b11-frame-interface.md section 9.
     */
    if (!is_eye && kind == VIVIAN_FRAME_IN && f->inject != FR_INJECT_OFF &&
        f->inject_every) {
        f->n_offer++;
        if (f->n_offer % f->inject_every == 0) {
            if (f->inject == FR_INJECT_DROP) {
                f->n_inject++;
                VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "inject",
                       "why=drop n=0x%" PRIx64 " seen=0x%" PRIx64,
                       f->n_inject, f->n_offer);
                return fr_offer_drop(f, "inject-drop", &fi, NULL);
            }
            if (f->prev && f->prev_w == w && f->prev_h == h) {
                f->n_inject++;
                px = f->prev;
                inject_replay = true;
                note = "inject-replay";
                VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "inject",
                       "why=replay n=0x%" PRIx64 " seen=0x%" PRIx64
                       " prev=%" PRId64, f->n_inject, f->n_offer,
                       f->last_frame_no);
            } else {
                VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "inject",
                       "why=replay-skipped seen=0x%" PRIx64 " reason=%s",
                       f->n_offer, f->prev ? "size" : "no-prev");
            }
        }
    }
    if (f->mark_mode != FR_MARK_OFF) {
        int64_t t0 = vivian_timing_t0(f->s->timing);

        rc = vivian_frame_mark_decode(px, w, h, f->cell, f->bottom, &mkind,
                                      &mno, &mflags, &why);
        have_mark = rc == 0;
        if (!is_eye) {
            vivian_timing_add(f->s->timing, VIVIAN_T_TAP_MARK, t0);
        }
    }
    /*
     * frame-mark governs frames that arrive from OUTSIDE the model (the
     * console tap and offline replay): without a marker the model cannot say
     * which frame it is looking at, so it refuses it. The model's own output
     * (vivian_frame_emit, the B13 eye backend) is always recorded: its
     * provenance is known, and dropping it would hide the evidence the eye
     * tests are about. A panel too narrow for the 64-cell band therefore
     * yields a row with frame_no_src=none rather than no row at all.
     */
    if (!is_eye) {
        if (!have_mark && f->mark_mode == FR_MARK_REQUIRE) {
            return fr_offer_drop(f, g_str_equal(why, "crc") ? "crc" : "nomark",
                                 &fi, NULL);
        }
        if (!have_mark && f->mark_mode == FR_MARK_OPTIONAL && !fi.full) {
            return fr_offer_drop(f, "partial", &fi, NULL);
        }
    }
    if (have_mark && !f->dup_ok && !inject_replay && !is_eye &&
        kind == VIVIAN_FRAME_IN && (int64_t)mno == f->last_frame_no) {
        fi.frame_no = (int64_t)mno;
        fi.frame_no_src = "pixel";
        vivian_timing_frame_no(f->s->timing, fi.frame_no);
        return fr_offer_drop(f, "dup", &fi, NULL);
    }

    fi.seq = f->seq[kind & 3]++;
    fi.frame_no = have_mark ? (int64_t)mno : -1;
    fi.frame_no_src = have_mark ? "pixel" : "none";
    fi.mark_flags = mflags;
    fi.meta_src = have_mark ? "pixel" : "none";
    /*
     * frame-hash=off (interactive runs, M5.6): no sha256 over the pixels. It is most of the
     * per-frame cost at link resolution (~80 MB per bypass frame through GLib's software
     * SHA-256); frames.csv and the transcript then carry "-" as for a dropped frame.
     */
    if (f->s->cfg.frame_hash) {
        int64_t t0 = vivian_timing_t0(f->s->timing);

        hex = g_compute_checksum_for_data(G_CHECKSUM_SHA256, px, (size_t)w * h * 3);
        snprintf(fi.sha, sizeof(fi.sha), "%s", hex);
        vivian_timing_add(f->s->timing, VIVIAN_T_HASH, t0);
    } else {
        snprintf(fi.sha, sizeof(fi.sha), "-");
    }

    if (have_mark) {
        stem = g_strdup_printf("%06u-f%06u", fi.seq, mno);
    } else {
        stem = g_strdup_printf("%06u-fnone", fi.seq);
    }
    tf0 = vivian_timing_t0(f->s->timing);
    if (f->dir && f->dir[0] && !f->dump_off) {
        g_autofree char *path = g_strdup_printf("%s/%s/%s.ppm", f->dir,
                                                fr_kind_name(kind), stem);
        if (!fr_ppm_write(path, w, h, px)) {
            VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "dump-failed",
                   "path=%s", stem);
        }
        file = g_strdup_printf("%s/%s.ppm", fr_kind_name(kind), stem);
        fr_sidecar(f, &fi, stem);
    }
    fr_csv_row(f, &fi, file, note ? note : (have_mark ? NULL : why));
    vivian_timing_add(f->s->timing, VIVIAN_T_FILES, tf0);

    if (is_eye) {
        f->n_out++;
        tf0 = vivian_timing_t0(f->s->timing);
        vivian_preview_offer(f->s->preview, kind == VIVIAN_FRAME_EYE_L ? 1 : 2, fi.frame_no, w, h, px);
        vivian_timing_add(f->s->timing, VIVIAN_T_PREVIEW, tf0);
        vivian_timing_eye(f->s->timing);
        VLOG_S(f->s->log, VIVIAN_STREAM_FRAME, "out",
               "seq=0x%x frame=%" PRId64 " kind=%s w=0x%x h=0x%x sha=%.16s",
               fi.seq, fi.frame_no, fr_kind_name(kind), w, h, fi.sha);
        return true;
    }

    f->n_in++;
    if (have_mark) {
        f->last_frame_no = (int64_t)mno;
    }
    tf0 = vivian_timing_t0(f->s->timing);
    vivian_preview_offer(f->s->preview, 0, fi.frame_no, w, h, px);
    vivian_timing_add(f->s->timing, VIVIAN_T_PREVIEW, tf0);
    vivian_timing_frame(f->s->timing, fi.frame_no, px, w, h);
    if (f->inject == FR_INJECT_REPLAY && !inject_replay) {
        size_t need = (size_t)w * h * 3;

        tf0 = vivian_timing_t0(f->s->timing);
        if (f->prev_cap < need) {
            f->prev = g_realloc(f->prev, need);
            f->prev_cap = need;
        }
        memcpy(f->prev, px, need);
        f->prev_w = w;
        f->prev_h = h;
        vivian_timing_add(f->s->timing, VIVIAN_T_INJECT_COPY, tf0);
    }
    VLOG_S(f->s->log, VIVIAN_STREAM_FRAME, "in",
           "seq=0x%x frame=%" PRId64 " src=%s kind=%s w=0x%x h=0x%x "
           "dmg=0x%x,0x%x,0x%x,0x%x full=%d mode=%s src2=%s sha=%.16s",
           fi.seq, fi.frame_no, fi.frame_no_src, fr_kind_name(mkind), w, h,
           dx, dy, dw, dh, fi.full ? 1 : 0, fi.mode, source, fi.sha);

    if (!is_eye) {
        /*
         * What the AP asked for against what actually arrived (stage B12's
         * "S vst frame-check"); a no-op while the display service is off.
         */
        vivian_display_check_frame(f->s->display, w, h);
    }
    if (f->sink) {
        rc = f->sink(f->sink_opaque, &fi, px);
        if (rc < 0) {
            VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "sink", "rc=%d", rc);
        }
    }
    return true;
}

bool vivian_frame_emit(VivianFrame *f, VivianFrameKind kind,
                       const VivianFrameInfo *in, unsigned w, unsigned h,
                       const uint8_t *rgb)
{
    if (!f || !f->realized) {
        return false;
    }
    if ((kind != VIVIAN_FRAME_EYE_L && kind != VIVIAN_FRAME_EYE_R) ||
        w < 1 || h < 1 || w > VIVIAN_FRAME_MAX_DIM || h > VIVIAN_FRAME_MAX_DIM) {
        VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "emit-bad",
               "kind=%d w=0x%x h=0x%x", (int)kind, w, h);
        return false;
    }
    return fr_offer(f, kind, rgb, w, h, in ? in->native_format : "-",
                    "backend", 0, 0, w, h);
}

bool vivian_frame_take_rgb(VivianFrame *f, const uint8_t *px, uint8_t **buf,
                           size_t *cap)
{
    uint8_t *t;
    size_t c;

    if (!f || !f->rgb || px != f->rgb) {
        return false;
    }
    t = f->rgb;
    c = f->rgb_cap;
    f->rgb = *buf;
    f->rgb_cap = *buf ? *cap : 0;
    *buf = t;
    *cap = c;
    return true;
}

void vivian_frame_set_sink(VivianFrame *f, VivianFrameSinkFn fn, void *opaque)
{
    f->sink = fn;
    f->sink_opaque = opaque;
}

/* ------------------------------------------------------- console side */

/*
 * Canonical RGB rows of the whole surface. The conversion is written out
 * here rather than taken from qemu_pixman_linebuf_fill() (what QMP
 * screendump uses) because the pinned stage B QEMU is configured without
 * pixman (ui/pixman-minimal.h provides the surfaces, but the composite
 * helpers do not exist in that build). pixman names a 32-bpp format by the
 * channel order inside one host-endian 32-bit word, and a 16-bpp format
 * inside one host-endian 16-bit word, which is what the shifts below use.
 *
 * M5.11: the rows are split across the device's worker pool (vivian-par.h);
 * each row is converted by exactly the loop below, from the surface into its
 * own row of the payload. The surface memory stays valid for the whole call:
 * it is replaced or freed only through dpy_gfx_switch / the adapter's own
 * code, and the call returns only after every range is done. With
 * frame-unlock the job may run with the BQL released (round 5); then:
 *   - the DisplaySurface is freed by the console only after every listener's
 *     dpy_gfx_switch has returned, and ours waits at the device's gate first
 *     (fr_dpy_gfx_switch), so a switch from another thread (virtio-gpu-gl's
 *     reset on a vCPU, a reset bottom half run by another BQL holder) frees
 *     it only after the job; virtio-gpu's resource destroy drops the
 *     resource's scanouts (a switch) before it frees the image;
 *   - the adapter writes the pixels behind it only in its own command
 *     processing (virtio-gpu: the control queue bottom half), which does not
 *     re-enter while the main loop thread is suspended in it; its unrealize
 *     could come from a vCPU only on a hot-pluggable bus, and then
 *     fr_dpy_gfx_update holds a veto (no window);
 *   - a surface whose memory is guest RAM (bochs-display VRAM, ramfb) can be
 *     written by guest code during the conversion, as before: a vCPU runs
 *     guest code without the BQL, with or without a window.
 */
typedef struct FrSurfaceJob {
    const uint8_t *src;
    unsigned stride;
    unsigned w;
    bool rgb565;
    int rs, gs, bs;
    uint8_t *out;
} FrSurfaceJob;

static void fr_surface_rows(void *opaque, unsigned y0, unsigned y1,
                            unsigned idx)
{
    const FrSurfaceJob *j = opaque;
    const unsigned w = j->w;
    const int rs = j->rs, gs = j->gs, bs = j->bs;
    unsigned x, y;

    (void)idx;
    for (y = y0; y < y1; y++) {
        const uint8_t *row = j->src + (size_t)y * j->stride;
        uint8_t *o = j->out + (size_t)y * w * 3;

        if (j->rgb565) {
            for (x = 0; x < w; x++, o += 3) {
                uint16_t p = lduw_he_p(row + 2 * x);
                o[0] = (uint8_t)(((p >> 11) & 0x1f) * 255 / 31);
                o[1] = (uint8_t)(((p >> 5) & 0x3f) * 255 / 63);
                o[2] = (uint8_t)((p & 0x1f) * 255 / 31);
            }
        } else {
            for (x = 0; x < w; x++, o += 3) {
                uint32_t p = ldl_he_p(row + 4 * x);
                o[0] = (uint8_t)(p >> rs);
                o[1] = (uint8_t)(p >> gs);
                o[2] = (uint8_t)(p >> bs);
            }
        }
    }
}

static const uint8_t *fr_surface_rgb(VivianFrame *f, DisplaySurface *ds,
                                     unsigned *wp, unsigned *hp,
                                     const char **why)
{
    unsigned w = surface_width(ds), h = surface_height(ds);
    int stride = surface_stride(ds);
    const uint8_t *src = surface_data(ds);
    pixman_format_code_t fmt = surface_format(ds);
    int rs, gs, bs;             /* right shift of each 8-bit channel */
    FrSurfaceJob j;

    if (w < 1 || h < 1 || w > VIVIAN_FRAME_MAX_DIM ||
        h > VIVIAN_FRAME_MAX_DIM || stride < 0 || !src) {
        *why = "surface-size";
        return NULL;
    }
    switch (fmt) {
    case PIXMAN_a8r8g8b8:
    case PIXMAN_x8r8g8b8: rs = 16; gs = 8;  bs = 0;  break;
    case PIXMAN_a8b8g8r8:
    case PIXMAN_x8b8g8r8: rs = 0;  gs = 8;  bs = 16; break;
    case PIXMAN_b8g8r8a8:
    case PIXMAN_b8g8r8x8: rs = 8;  gs = 16; bs = 24; break;
    case PIXMAN_r5g6b5:   rs = -1; gs = -1; bs = -1; break;
    default:
        *why = "surface-format";
        return NULL;
    }
    j.src = src;
    j.stride = (unsigned)stride;
    j.w = w;
    j.rgb565 = fmt == PIXMAN_r5g6b5;
    j.rs = rs;
    j.gs = gs;
    j.bs = bs;
    j.out = fr_buf(f, w, h);
    vivian_par_rows(vivian_ep_par(f->s), h, fr_surface_rows, &j);
    *wp = w;
    *hp = h;
    *why = FR_OK;
    return j.out;
}

/*
 * frame-unlock (vivian-par.h): the adapter chain behind the console, i.e.
 * the console's device and every device above it (virtio-gpu-pci: the
 * virtio-gpu device on the proxy's virtio bus, the proxy on the PCI bus, the
 * host bridge). Fills guards[] with the re-entrancy guards of the chain that
 * are engaged right now (at most VIVIAN_PAR_LEND_MAX); *hot: some device of
 * the chain sits on a hot-pluggable bus (the guest could unplug the adapter
 * from a vCPU while its update code is suspended under ours: the proxy is
 * hot-pluggable behind a PCIe root port, the virtio-gpu device itself never
 * is); *virtio: the console's device is a virtio device.
 */
static unsigned fr_chain(VivianFrame *f, MemReentrancyGuard **guards,
                         bool *hot, bool *virtio)
{
    Object *obj;
    DeviceState *d;
    unsigned n = 0;

    *hot = *virtio = false;
    if (!f->con) {
        return 0;
    }
    obj = object_property_get_link(OBJECT(f->con), "device", NULL);
    d = obj ? (DeviceState *)object_dynamic_cast(obj, TYPE_DEVICE) : NULL;
    if (d && object_dynamic_cast(OBJECT(d), TYPE_VIRTIO_DEVICE)) {
        *virtio = true;
    }
    for (; d; d = d->parent_bus ? d->parent_bus->parent : NULL) {
        if (object_property_get_bool(OBJECT(d), "hotpluggable", NULL)) {
            *hot = true;
        }
        if (d->mem_reentrancy_guard.engaged_in_io &&
            n < VIVIAN_PAR_LEND_MAX) {
            guards[n++] = &d->mem_reentrancy_guard;
        }
    }
    return n;
}

/*
 * The gate for the display listener callbacks. A thread that waits here
 * (not the window owner) came from the adapter's code: from a guarded bottom
 * half that another BQL holder dispatched (AIO_WAIT_WHILE), or from the
 * adapter's MMIO on a vCPU (virtio-gpu-gl's reset sets the scanouts to
 * NULL). The chain's engaged guards are handed off while it waits, so that
 * the other vCPUs' accesses to the adapter (the queue notify) are not
 * refused meanwhile. False: the device exited while it waited.
 */
static bool fr_gate(VivianFrame *f)
{
    MemReentrancyGuard *guards[VIVIAN_PAR_LEND_MAX];
    unsigned n;
    bool hot, virtio;

    if (!vivian_ep_gate_open(f->s)) {
        return true;
    }
    n = fr_chain(f, guards, &hot, &virtio);
    return vivian_ep_gate(f->s, guards, n);
}

static void fr_dpy_gfx_switch(DisplayChangeListener *dcl,
                              DisplaySurface *new_surface)
{
    VivianFrame *f = container_of(dcl, VivianFrame, dcl);
    VivianStr b;
    unsigned seq = ++f->switch_seq;

    /* frame-unlock: the old surface is freed when this returns */
    if (!fr_gate(f)) {
        return;
    }
    if (f->switch_seq != seq) {
        /*
         * It waited, and a newer switch of the console passed this listener
         * meanwhile (or waits too and stores its surface when it wakes): the
         * console has already freed new_surface or will, and f->surface is
         * or will be the newer one. Never without a wait.
         */
        return;
    }
    f->surface = new_surface;
    if (!new_surface) {
        VLOG_S(f->s->log, VIVIAN_STREAM_FRAME, "surface", "none=1");
        return;
    }
    VLOG_S(f->s->log, VIVIAN_STREAM_FRAME, "surface",
           "w=0x%x h=0x%x stride=0x%x fmt=%s placeholder=%d",
           surface_width(new_surface), surface_height(new_surface),
           surface_stride(new_surface),
           fr_pixman_name(surface_format(new_surface), &b),
           surface_is_placeholder(new_surface) ? 1 : 0);
}

static void fr_update(VivianFrame *f, int x, int y, int w, int h)
{
    DisplaySurface *ds = f->surface;
    const uint8_t *rgb;
    unsigned fw = 0, fh = 0;
    const char *why = FR_OK;
    VivianStr b;
    VivianTiming *tm = f->s->timing;
    int64_t t0;

    f->n_updates++;
    vivian_timing_begin(tm, vivian_timing_t0(tm));
    if (!ds || surface_is_placeholder(ds)) {
        fr_drop(f, "no-surface");
        vivian_timing_end(tm, "no-surface");
        return;
    }
    t0 = vivian_timing_t0(tm);
    rgb = fr_surface_rgb(f, ds, &fw, &fh, &why);
    vivian_timing_add(tm, VIVIAN_T_TAP_COPY, t0);
    if (!rgb) {
        fr_drop(f, why);
        vivian_timing_end(tm, why);
        return;
    }
    if (fr_offer(f, VIVIAN_FRAME_IN, rgb, fw, fh,
                 fr_pixman_name(surface_format(ds), &b), "console",
                 (unsigned)MAX(x, 0), (unsigned)MAX(y, 0),
                 (unsigned)MAX(w, 0), (unsigned)MAX(h, 0))) {
        vivian_timing_end(tm, NULL);
    } else {
        vivian_timing_end(tm, f->last_drop ? f->last_drop : "drop");
    }
}

static void fr_dpy_gfx_update(DisplayChangeListener *dcl, int x, int y,
                              int w, int h)
{
    VivianFrame *f = container_of(dcl, VivianFrame, dcl);
    MemReentrancyGuard *guards[VIVIAN_PAR_LEND_MAX];
    unsigned n;
    bool hot, virtio, allow;

    /* frame-unlock: a second update (from another thread) waits for the job */
    if (!fr_gate(f)) {
        return;
    }
    if (!f->s->cfg.frame_unlock_on) {
        fr_update(f, x, y, w, h);
        return;
    }
    /*
     * frame-unlock (vivian-par.h): this update's pixel jobs may open windows
     * unless the adapter is hot-pluggable, or it is a virtio device and none
     * of the chain's guards is engaged. virtio-gpu flushes from its guarded
     * bottom halves (control queue, command resume, async fence: allowed,
     * the engaged transport guard is handed off for each window) and from
     * virtio-gpu-gl's fence poll, a QEMU_CLOCK_VIRTUAL timer, where a window
     * could deadlock against pause_all_vcpus() (no guard engaged: vetoed).
     * Adapters outside virtio (ramfb, bochs-display) update from the console
     * refresh timer (QEMU_CLOCK_REALTIME) or a screendump.
     */
    n = fr_chain(f, guards, &hot, &virtio);
    allow = !hot && (n > 0 || !virtio);
    if (allow) {
        vivian_ep_gate_lend(f->s, guards, n);
        vivian_ep_gate_allow(f->s, true);
    } else {
        vivian_ep_gate_veto(f->s, true);
    }
    fr_update(f, x, y, w, h);
    if (allow) {
        vivian_ep_gate_allow(f->s, false);
        vivian_ep_gate_lend(f->s, NULL, 0);
    } else {
        vivian_ep_gate_veto(f->s, false);
    }
}

static const DisplayChangeListenerOps fr_dcl_ops = {
    .dpy_name = "vivian-frame",
    .dpy_gfx_switch = fr_dpy_gfx_switch,
    .dpy_gfx_update = fr_dpy_gfx_update,
    /*
     * No dpy_refresh: QEMU arms its QEMU_CLOCK_REALTIME gui timer only for
     * listeners that define one (ui/console.c gui_setup_refresh). Without it
     * the tap is driven purely by the guest's own flushes.
     */
};

/* frame-console: "" = first graphic console, "index:<n>", "<id>[.<head>]" */
static QemuConsole *fr_find_console(VivianFrame *f, const char *spec, const char **why)
{
    QemuConsole *con;
    unsigned i;

    *why = FR_OK;
    if (!spec || !spec[0]) {
        for (i = 0; i < 64; i++) {
            con = qemu_console_lookup_by_index(i);
            if (!con) {
                break;
            }
            /* never the model's own preview console (frame-preview=on) */
            if (qemu_console_is_graphic(con) && !vivian_preview_owns(f->s->preview, con)) {
                return con;
            }
        }
        *why = "no-console";
        return NULL;
    }
    if (g_str_has_prefix(spec, "index:")) {
        i = (unsigned)g_ascii_strtoull(spec + 6, NULL, 10);
        con = qemu_console_lookup_by_index(i);
        if (!con) {
            *why = "no-console";
            return NULL;
        }
    } else {
        g_autofree char *id = g_strdup(spec);
        char *dot = strrchr(id, '.');
        uint32_t head = 0;

        if (dot && dot[1] >= '0' && dot[1] <= '9') {
            head = (uint32_t)g_ascii_strtoull(dot + 1, NULL, 10);
            *dot = '\0';
        }
        con = qemu_console_lookup_by_device_name(id, head, NULL);
        if (!con) {
            *why = "no-console";
            return NULL;
        }
    }
    if (!qemu_console_is_graphic(con)) {
        *why = "not-graphic";
        return NULL;
    }
    return con;
}

static void fr_attach(Notifier *n, void *data)
{
    VivianFrame *f = container_of(n, VivianFrame, mid_notifier);
    const char *why = FR_OK;
    QemuConsole *con;

    if (f->dcl_registered) {
        VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "tap-failed", "why=already");
        return;
    }
    con = fr_find_console(f, f->s->cfg.frame_console, &why);
    if (!con) {
        VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "tap-failed", "why=%s", why);
        warn_report("%s: no usable graphics console for frame-tap (%s); "
                    "the frame tap stays off", MOD, why);
        return;
    }
    /*
     * A console with a GL context would make QEMU's own compatibility check
     * fatal (ui/console.c console_compatible_with with &error_fatal) because
     * this listener implements no GL callbacks. Refuse it here instead.
     */
    if (qemu_console_has_gl(con)) {
        VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "tap-failed", "why=gl");
        warn_report("%s: console has a GL context; use virtio-gpu-pci without "
                    "a GL display. The frame tap stays off", MOD);
        return;
    }
    f->con = con;
    f->con_label = qemu_console_get_label(con);
    qemu_console_register_listener(con, &f->dcl, &fr_dcl_ops);
    f->dcl_registered = true;
    VLOG_S(f->s->log, VIVIAN_STREAM_FRAME, "tap",
           "con=%s head=0x%x w=0x%x h=0x%x", f->con_label,
           qemu_console_get_head(con), qemu_console_get_width(con, 0),
           qemu_console_get_height(con, 0));
}

/* ----------------------------------------------------------------- hook */

static void fr_hook_frame(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianFrame *f = opaque;
    g_autofree char *dup = g_strdup(args ? args : "");
    char *sp = strchr(dup, ' ');
    const char *rest = "";
    VivianStr nb;

    if (sp) {
        *sp = '\0';
        rest = sp + 1;
    }
    if (g_str_equal(dup, "status")) {
        vivian_hook_reply(ctx,
                          "ok tap=%s con=%s w=%d h=%d fmt=%s updates=%"
                          PRIu64 " in=%" PRIu64 " out=%" PRIu64 " drops=%"
                          PRIu64 " mark=%d cell=%u inject=%s injected=%"
                          PRIu64 " dir=%s dump=%s",
                          f->enabled ? (f->dcl_registered ? "console" : "failed")
                                     : "off",
                          f->con_label ? f->con_label : "-",
                          f->surface ? surface_width(f->surface) : -1,
                          f->surface ? surface_height(f->surface) : -1,
                          f->surface && !surface_is_placeholder(f->surface)
                              ? fr_pixman_name(surface_format(f->surface), &nb)
                              : "none",
                          f->n_updates, f->n_in, f->n_out, f->n_drop,
                          (int)f->mark_mode, f->cell,
                          f->inject == FR_INJECT_OFF ? "off"
                              : (f->inject == FR_INJECT_DROP ? "drop"
                                                             : "replay"),
                          f->n_inject,
                          f->dir && f->dir[0] ? f->dir : "-",
                          f->dump_off ? "off" : "on");
    } else if (g_str_equal(dup, "replay")) {
        unsigned w = 0, h = 0;
        const char *why = FR_OK;
        uint8_t *buf;
        unsigned seq;

        if (!rest[0]) {
            vivian_hook_reply(ctx, "err args");
            return;
        }
        buf = vivian_frame_ppm_read(rest, &w, &h, &why);
        if (!buf) {
            VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "replay-failed",
                   "why=%s", why);
            vivian_hook_reply(ctx, "err %s", why);
            return;
        }
        {
            g_autofree char *esc = fr_escape(rest);
            VLOG_S(f->s->log, VIVIAN_STREAM_FRAME, "replay",
                   "path=%s w=0x%x h=0x%x", esc, w, h);
        }
        seq = f->seq[VIVIAN_FRAME_IN];
        vivian_timing_begin(f->s->timing, vivian_timing_t0(f->s->timing));
        if (fr_offer(f, VIVIAN_FRAME_IN, buf, w, h, "-", "replay",
                     0, 0, w, h)) {
            vivian_timing_end(f->s->timing, NULL);
            vivian_hook_reply(ctx, "ok seq=%u frame=%" PRId64, seq,
                              f->last_frame_no);
        } else {
            vivian_timing_end(f->s->timing,
                              f->last_drop ? f->last_drop : "drop");
            vivian_hook_reply(ctx, "err dropped");
        }
        g_free(buf);
    } else if (g_str_equal(dup, "mark")) {
        uint8_t b[VIVIAN_FRAME_MARK_BYTES];
        char hex[2 * VIVIAN_FRAME_MARK_BYTES + 1];
        unsigned long long no;
        unsigned kind = VIVIAN_FRAME_IN;
        char *end;
        int i;

        no = g_ascii_strtoull(rest, &end, 10);
        if (end == rest || no > 0xffffffffull) {
            vivian_hook_reply(ctx, "err args");
            return;
        }
        while (*end == ' ') {
            end++;
        }
        if (*end) {
            kind = (unsigned)g_ascii_strtoull(end, NULL, 10) & 0xf;
        }
        vivian_frame_mark_encode(b, (VivianFrameKind)kind, (uint32_t)no, 0);
        for (i = 0; i < VIVIAN_FRAME_MARK_BYTES; i++) {
            snprintf(hex + 2 * i, 3, "%02x", b[i]);
        }
        vivian_hook_reply(ctx, "ok %s", hex);
    } else if (g_str_equal(dup, "dump")) {
        if (g_str_equal(rest, "on") || g_str_equal(rest, "off")) {
            f->dump_off = g_str_equal(rest, "off");
            VLOG_X(f->s->log, VIVIAN_STREAM_FRAME, "dump", "on=%d", !f->dump_off);
            vivian_hook_reply(ctx, "ok");
        } else {
            vivian_hook_reply(ctx, "err arg");
        }
    } else if (g_str_equal(dup, "reset")) {
        int k;
        for (k = 0; k < 4; k++) {
            f->seq[k] = 0;
        }
        f->n_in = f->n_out = f->n_drop = f->n_updates = 0;
        f->last_frame_no = -1;
        vivian_hook_reply(ctx, "ok");
    } else {
        vivian_hook_reply(ctx, "unknown");
    }
}

/* ------------------------------------------------------------ lifecycle */

VivianFrame *vivian_frame_new(VivianEPState *s)
{
    VivianFrame *f = g_new0(VivianFrame, 1);

    f->s = s;
    f->last_frame_no = -1;
    return f;
}

bool vivian_frame_realize(VivianFrame *f, Error **errp)
{
    VivianConfig *c = &f->s->cfg;

    if (!c->frame_tap || g_str_equal(c->frame_tap, "off")) {
        f->enabled = false;
    } else if (g_str_equal(c->frame_tap, "console")) {
        f->enabled = true;
    } else {
        error_setg(errp, "vivian-ep: frame-tap must be 'off' or 'console'");
        return false;
    }
    if (!c->frame_mark || g_str_equal(c->frame_mark, "require")) {
        f->mark_mode = FR_MARK_REQUIRE;
    } else if (g_str_equal(c->frame_mark, "optional")) {
        f->mark_mode = FR_MARK_OPTIONAL;
    } else if (g_str_equal(c->frame_mark, "off")) {
        f->mark_mode = FR_MARK_OFF;
    } else {
        error_setg(errp,
                   "vivian-ep: frame-mark must be 'require', 'optional' or 'off'");
        return false;
    }
    if (!c->frame_mode || g_str_equal(c->frame_mode, "unknown")) {
        f->mode = "unknown";
    } else if (g_str_equal(c->frame_mode, "bypass")) {
        f->mode = "bypass";
    } else if (g_str_equal(c->frame_mode, "dpu")) {
        f->mode = "dpu";
    } else {
        error_setg(errp,
                   "vivian-ep: frame-mode must be 'unknown', 'bypass' or 'dpu'");
        return false;
    }
    if (c->frame_mark_cell < 2 || c->frame_mark_cell > 64) {
        error_setg(errp, "vivian-ep: frame-mark-cell must be 2..64");
        return false;
    }
    if (!c->frame_mark_origin || g_str_equal(c->frame_mark_origin, "tl")) {
        f->bottom = false;
    } else if (g_str_equal(c->frame_mark_origin, "bl")) {
        f->bottom = true;
    } else {
        error_setg(errp, "vivian-ep: frame-mark-origin must be 'tl' or 'bl'");
        return false;
    }
    f->cell = c->frame_mark_cell;
    f->max = c->frame_max;
    f->dup_ok = c->frame_dup;
    if (!c->frame_gate || !c->frame_gate[0] ||
        g_str_equal(c->frame_gate, "off")) {
        f->gate_display = false;
    } else if (g_str_equal(c->frame_gate, "display")) {
        f->gate_display = true;
    } else {
        error_setg(errp, "vivian-ep: frame-gate must be 'off' or 'display'");
        return false;
    }
    /* frame-inject: "off" (default) | "drop:<N>" | "replay:<N>", N = 1..1000000 */
    f->inject = FR_INJECT_OFF;
    f->inject_every = 0;
    if (c->frame_inject && c->frame_inject[0] &&
        !g_str_equal(c->frame_inject, "off")) {
        const char *arg = NULL;
        char *end = NULL;
        guint64 every;

        if (g_str_has_prefix(c->frame_inject, "drop:")) {
            f->inject = FR_INJECT_DROP;
            arg = c->frame_inject + 5;
        } else if (g_str_has_prefix(c->frame_inject, "replay:")) {
            f->inject = FR_INJECT_REPLAY;
            arg = c->frame_inject + 7;
        } else {
            error_setg(errp, "vivian-ep: frame-inject must be 'off', "
                             "'drop:<N>' or 'replay:<N>'");
            return false;
        }
        every = g_ascii_strtoull(arg, &end, 10);
        if (!arg[0] || !end || *end || every < 1 || every > 1000000) {
            error_setg(errp, "vivian-ep: frame-inject '%s': N must be 1..1000000",
                       c->frame_inject);
            return false;
        }
        f->inject_every = (uint32_t)every;
        VLOG_S(f->s->log, VIVIAN_STREAM_FRAME, "inject-config",
               "mode=%s every=0x%x",
               f->inject == FR_INJECT_DROP ? "drop" : "replay",
               f->inject_every);
    }
    f->csv_drops = c->frame_csv_drops;
    f->dir = g_strdup(c->frame_dir ? c->frame_dir : "");
    if (!fr_open_files(f, errp)) {
        return false;
    }
    vivian_hooks_register(f->s->hooks, "frame", fr_hook_frame, f,
                          "frame status|replay <ppm>|mark <no> [kind]|reset: "
                          "display frame tap (docs/b11-frame-interface.md)");
    if (f->enabled) {
        /*
         * The adapter may be created after this device, so the console can
         * only be looked up once the machine is complete.
         */
        f->mid_notifier.notify = fr_attach;
        qemu_add_machine_init_done_notifier(&f->mid_notifier);
        f->mid_registered = true;
    }
    f->realized = true;
    return true;
}

void vivian_frame_reset(VivianFrame *f)
{
    /*
     * A system reset does not reset the capture counters: the evidence table
     * of one run is one table, and the frame numbers come from the frames
     * themselves, not from the model.
     */
}

void vivian_frame_unrealize(VivianFrame *f)
{
    if (!f) {
        return;
    }
    if (f->dcl_registered) {
        qemu_console_unregister_listener(&f->dcl);
        f->dcl_registered = false;
    }
    if (f->mid_registered) {
        qemu_remove_machine_init_done_notifier(&f->mid_notifier);
        f->mid_registered = false;
    }
    if (f->csv) {
        fclose(f->csv);
        f->csv = NULL;
    }
}

void vivian_frame_free(VivianFrame *f)
{
    if (!f) {
        return;
    }
    vivian_frame_unrealize(f);
    g_free(f->con_label);
    g_free(f->dir);
    g_free(f->rgb);
    g_free(f->prev);
    g_free(f);
}
