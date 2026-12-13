/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: display frame tap (stage B11).
 * Specification and on-disk contract: docs/b11-frame-interface.md.
 * Owner: DISPLAY. Status: IMPLEMENTED for the input side (console tap,
 * offline replay, marker codec, evidence table); the eye-output backend is
 * B13 and plugs in through vivian_frame_set_sink() / vivian_frame_emit().
 *
 * Where the frames come from: the model registers a QEMU DisplayChangeListener
 * on the console of the virtual graphics adapter (virtio-gpu-pci), so it sees
 * every refresh the guest causes (VIRTIO_GPU_CMD_RESOURCE_FLUSH and every
 * other path that ends in qemu_console_update()). The listener has no
 * dpy_refresh callback on purpose: QEMU only arms its REALTIME gui timer for
 * listeners that have one, so the tap adds no host-clock event and runs
 * are as reproducible as before. QMP screendump stays untouched and remains
 * the mechanism of the pre-B11 tests.
 *
 * Everything is off unless the properties below are set, so a device created
 * the way the frozen P0-P3 / B6 / B8 / B10 runs create it behaves exactly as
 * before (no console lookup, no listener, no file, no transcript line).
 *
 * Properties (docs/b11-frame-interface.md section 4):
 *   frame-tap         off (default) | console
 *   frame-console     "" = first graphic console | <device-id>[.<head>] |
 *                     index:<n>
 *   frame-dir         host directory for the evidence table and the dumps;
 *                     "" = transcript lines only
 *   frame-mark        require (default) | optional | off; it applies to the
 *                     frames that come from outside (console, replay), never
 *                     to the model's own output (vivian_frame_emit)
 *   frame-mark-cell   marker cell size in pixels, default 8
 *   frame-mark-origin tl (default) | bl
 *   frame-mode        unknown (default) | bypass | dpu  (declared, recorded)
 *   frame-max         frames to record, 0 (default) = unlimited
 *   frame-dup         off (default) = skip a repeated frame number
 *   frame-csv-drops   off (default) = the evidence table holds captures only
 *
 * Transcript (stream "frame", numbers hex unless stated):
 *   S frame tap con=<label> head=<n> w= h= fmt=<pixman name>
 *   S frame surface w= h= stride= fmt=<pixman name> placeholder=0|1
 *   S frame in seq= frame=<decimal> src=pixel|aux|none kind=in w= h=
 *         dmg=<x>,<y>,<w>,<h> full=0|1 mode= sha=<first 16 hex of sha256>
 *   S frame out seq= frame=<decimal> kind=eyeL|eyeR w= h= sha=
 *   S frame replay path=<escaped> w= h= frame=<decimal>
 *   X frame tap-failed why=no-console|not-graphic|gl|already
 *   X frame drop why=nomark|dup|partial|max|crc|cell n=<decimal count>
 * Hook word "frame" (decimal numbers in arguments and replies):
 *   frame status                 "ok tap=.. con=.. w=.. h=.. fmt=.. in=.. "
 *                                "out=.. drops=.. dir=.."
 *   frame replay <host path>     "ok seq=<n> frame=<n>" | "err <reason>"
 *   frame mark <frame_no> [kind] "ok <16 hex digits>" (the 8 marker bytes)
 *   frame reset                  "ok"
 *   anything else                "unknown"
 */

#ifndef HW_MISC_VIVIAN_FRAME_H
#define HW_MISC_VIVIAN_FRAME_H

#include "vivian-types.h"

#define VIVIAN_STREAM_FRAME         "frame"

/* Marker (docs/b11-frame-interface.md section 3). 8 bytes = 64 cells. */
#define VIVIAN_FRAME_MARK_BYTES     8
#define VIVIAN_FRAME_MARK_CELLS     (VIVIAN_FRAME_MARK_BYTES * 8)
#define VIVIAN_FRAME_MARK_MAGIC     0x5a
#define VIVIAN_FRAME_MARK_VERSION   1
#define VIVIAN_FRAME_MARK_CELL_DEF  8
/*
 * Raised from 8192 to 16384 in stage B18: the MR link frame carries the alpha
 * map beside the picture, so the dpu-mode frame is 8320 px wide
 * (docs/b18-mr-plan.md "对接约定"). Only a size ABOVE the old cap behaves
 * differently; everything that was accepted before still is.
 */
#define VIVIAN_FRAME_MAX_DIM        16384

typedef enum VivianFrameKind {
    VIVIAN_FRAME_IN = 0,        /* what the AP handed to the adapter */
    VIVIAN_FRAME_EYE_L = 1,
    VIVIAN_FRAME_EYE_R = 2,
    VIVIAN_FRAME_TEST = 3,      /* offline replay / generated pattern */
} VivianFrameKind;

/*
 * One row of the evidence table. Pointers are owned by the caller and valid
 * only for the duration of the call.
 */
typedef struct VivianFrameInfo {
    VivianFrameKind kind;
    unsigned seq;               /* per-kind capture counter, from 0 */
    int64_t frame_no;           /* -1 when no frame number is known */
    const char *frame_no_src;   /* "pixel" | "aux" | "none" */
    int64_t aux_frame_no;       /* -1 when the aux channel said nothing */
    uint8_t mark_flags;         /* marker flags byte, 0 when unknown */
    unsigned width, height;
    unsigned stride;            /* of the canonical rows: width * 3 */
    const char *format;         /* canonical payload format, always "RGB8" */
    const char *native_format;  /* pixman format of the surface, or "-" */
    unsigned dmg_x, dmg_y, dmg_w, dmg_h;
    bool full;                  /* the update covered the whole surface */
    int64_t vtime_ns;           /* QEMU_CLOCK_VIRTUAL */
    uint64_t vclock_ns;         /* vivian-tsync V clock */
    bool vclock_valid;
    const char *mode;           /* "unknown" | "bypass" | "dpu" (declared) */
    const char *meta_src;       /* "none" | "pixel" | "aux" | "dfs" */
    const char *source;         /* "console" | "replay" | "backend" */
    const char *status;         /* "ok" or "drop:<reason>" */
    char sha[65];               /* sha256 of the canonical RGB rows */
} VivianFrameInfo;

/*
 * Output backend (B13). Called with the input frame and its canonical RGB
 * rows; it produces the eye frames by calling vivian_frame_emit(). Return 0
 * on success or a negative errno (logged as "X frame sink rc=<n>").
 */
typedef int (*VivianFrameSinkFn)(void *opaque, const VivianFrameInfo *in,
                                 const uint8_t *rgb);

VivianFrame *vivian_frame_new(VivianEPState *s);
bool vivian_frame_realize(VivianFrame *f, Error **errp);
void vivian_frame_reset(VivianFrame *f);
/* unrealize: unregister the listener and close the files (safe when unused) */
void vivian_frame_unrealize(VivianFrame *f);
void vivian_frame_free(VivianFrame *f);

/* At most one sink; fn == NULL removes it. */
void vivian_frame_set_sink(VivianFrame *f, VivianFrameSinkFn fn, void *opaque);

/*
 * For the sink (M5.11): when px is the tap's own conversion buffer - the
 * frame came from the console, not a replay or an injected stale frame -
 * exchange that buffer with *buf / *cap and return true, so the sink can keep
 * the frame without copying it; the tap converts the next frame into the
 * buffer it was handed (reallocating if it is too small). Returns false and
 * changes nothing otherwise. px stays readable until the sink returns.
 */
bool vivian_frame_take_rgb(VivianFrame *f, const uint8_t *px, uint8_t **buf,
                           size_t *cap);

/*
 * Record an output frame produced by the sink: kind must be EYE_L or EYE_R,
 * rgb holds h rows of w * 3 bytes. Returns false (and logs an X line) when
 * the arguments are out of range.
 */
bool vivian_frame_emit(VivianFrame *f, VivianFrameKind kind,
                       const VivianFrameInfo *in, unsigned w, unsigned h,
                       const uint8_t *rgb);

/* --------------------------------------------------------- marker codec */
/*
 * Fills out[VIVIAN_FRAME_MARK_BYTES]: magic, (version << 4) | kind, the
 * frame number big-endian, the flags byte and CRC-8 (poly 0x07, init 0).
 * Cell i of the band carries bit i, MSB first within each byte.
 */
/*
 * The band geometry the evidence table DECODES with (frame-mark-cell and
 * frame-mark-origin). Whoever draws a band the model will read back again
 * has to use these, or the model cannot name the frame in its own output.
 */
void vivian_frame_mark_geom(const VivianFrame *f, unsigned *cell,
                            bool *bottom);

void vivian_frame_mark_encode(uint8_t *out, VivianFrameKind kind,
                              uint32_t frame_no, uint8_t flags);
/*
 * Reads the band from canonical RGB rows. Returns 0 and fills the out
 * parameters that are non-NULL, or a negative errno; *why then names the
 * reason ("cell", "size", "level", "magic", "version", "crc").
 */
int vivian_frame_mark_decode(const uint8_t *rgb, unsigned w, unsigned h,
                             unsigned cell, bool bottom,
                             VivianFrameKind *kind, uint32_t *frame_no,
                             uint8_t *flags, const char **why);
/* Draws the band into canonical RGB rows (used by the model's test pattern). */
uint8_t *vivian_frame_ppm_read(const char *path, unsigned *wp, unsigned *hp,
                               const char **why);

void vivian_frame_mark_draw(uint8_t *rgb, unsigned w, unsigned h,
                            unsigned cell, bool bottom, VivianFrameKind kind,
                            uint32_t frame_no, uint8_t flags);

#endif /* HW_MISC_VIVIAN_FRAME_H */
