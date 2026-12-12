/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: the independent CPU eye backend (stage B13).
 * Specification: docs/b13-eye-backend.md. Frame interface: vivian-frame.h and
 * docs/b11-frame-interface.md. Owner: DISPLAY.
 *
 * What this is: the backend the frame tap hands every captured input frame to.
 * It stands in for "the decompressed DSI RX stream plus the two panels": it
 * takes the input frame, cuts the two eye regions out of it, fits each to a
 * panel size and hands them back to vivian-frame, which records them exactly
 * like input frames (evidence table, PPM dumps, transcript). No DSC, no DSI
 * timing and no DFS transform happen here - the DFS decoder is B16, and the
 * eye layout implemented here is an ASSUMPTION (see frame-eye-split).
 *
 * What is deliberately verifiable: the backend writes the frame number and the
 * eye into the output pixels with the same marker as the compositor uses
 * (vivian_frame_mark_draw, kind eyeL / eyeR), so a reader that only has the
 * dumped images can tell which eye it is looking at and which input frame it
 * came from. Nothing about the eye assignment is carried out of band.
 *
 * Everything is off unless frame-eyes=on, so a device created the way the
 * frozen P0-P3 / B6 / B8 / B10 / B11 runs create it behaves exactly as before.
 *
 * Properties (docs/b13-eye-backend.md section 3):
 *   frame-eyes       off (default) | on
 *   frame-eye-split  lr (default) | same | tb      ASSUMPTION, see the doc
 *   frame-eye-panel  "" (default) = the region's own size | "<w>x<h>"
 *   frame-eye-fit    crop (default) = crop / pad with black | nearest
 *   frame-eye-tag    off (default) | corner        visible asymmetric tag
 *   frame-eye-link   bypass (default) | dpu          which link the input is
 *   frame-eye-unfold passthrough (default)           the unfold stage (B16)
 *
 * The DPU link (stage B16 preparation, docs/b16-dfs-decoder.md section 2):
 * frame-eye-link=dpu says the input frame is a DPU-link frame, so each eye's
 * region is half of it (4160x2176 -> 2080x2176 each, the geometry of
 * docs/display-plan.md row B16) and the region is then handed to an UNFOLD
 * stage which produces one panel (3552x3840). The unfold stage is a plug:
 *   passthrough   the only implementation today - crop / pad, exactly what
 *                 the bypass path does, so the DPU entry can be exercised
 *                 end to end before any DFS format is known
 *   dfs           NOT IMPLEMENTED YET: B16, once the Vivian-side format
 *                 record exists. No DFS partition, scale, block, metadata or
 *                 rotation value appears anywhere in this file.
 * The two sizes above are the ones the plan states; they are defaults in dpu
 * mode, not assertions. An input of another size is recorded (X frame
 * eyes-geom) and still processed, like the B12 frame check does.
 *
 * Fault injection (for the reverse test cases of the display test; each is
 * armed for a count of frames and then disarms itself):
 *   eyes fault none              disarm
 *   eyes fault drop [n]          produce no output for the next n frames
 *   eyes fault stale [n]         freeze the panels: output the PREVIOUS
 *                                frame's pixels and its frame number for
 *                                the next n frames. "Previous" is the last
 *                                frame the panels actually showed, so a
 *                                frame that "drop" swallowed is not it; if
 *                                nothing has been shown yet this frame
 *                                passes through (X ... why=stale-none)
 *   eyes fault swap [n]          put the right region on the left panel and
 *                                the other way round for the next n frames
 * "Backend disconnected" is not a fault: it is frame-eyes=off / "eyes off",
 * which makes the model record input frames and no eye frames at all.
 *
 * Transcript (stream "frame", so the eye lines sit in the same stream as the
 * frames they belong to; decimal where stated):
 *   S frame eyes-attach split=<name> panel=<w>x<h>|auto fit=<name> tag=0|1
 *   S frame eyes frame=<decimal, the number the OUTPUT carries>
 *         in=<decimal, the input's number> split=<name> swap=0|1 stale=0|1
 *   X frame skip why=off|drop|stale-none|region|panel n=<decimal count>
 *   X frame fault kind=<name> n=<decimal>
 * The two output frames themselves are recorded by vivian-frame, so each one
 * also produces the "S frame out ..." line and an evidence-table row.
 * Hook word "eyes" (decimal numbers):
 *   eyes status                  "ok on=0|1 split=.. panel=.. fit=.. tag=0|1
 *                                 in=.. out=.. skipped=.. fault=<kind>:<n>"
 *   eyes on | eyes off           connect / disconnect the backend
 *   eyes split <same|lr|tb>      "ok" | "err arg"
 *   eyes tag <on|off>            "ok" | "err arg"
 *   eyes fault <kind> [n]        "ok" | "err arg"
 *   anything else                "unknown"
 */

#ifndef HW_MISC_VIVIAN_EYES_H
#define HW_MISC_VIVIAN_EYES_H

#include "vivian-types.h"

/* Eye layout. Which one the real link uses is NOT established; see the doc. */
typedef enum VivianEyeSplit {
    VIVIAN_EYE_SPLIT_LR = 0,    /* left half -> left eye, right half -> right */
    VIVIAN_EYE_SPLIT_SAME,      /* the whole frame goes to both eyes */
    VIVIAN_EYE_SPLIT_TB,        /* top half -> left eye, bottom half -> right */
} VivianEyeSplit;

/* Which link the input frame came over. bypass = the B13/B14 path. */
typedef enum VivianEyeLink {
    VIVIAN_EYE_LINK_BYPASS = 0,
    VIVIAN_EYE_LINK_DPU,
} VivianEyeLink;

/*
 * The unfold stage: region of the DPU frame in, one panel out. Plain C, no
 * QEMU types in the signature, so the same implementation can later be shared
 * with the standalone reference decoder (userspace/dfs/). Returns false when
 * it cannot produce the panel; the caller then records a skip.
 */
/*
 * The DFS unfold stage (stage B16, docs/b16-dfs-decoder.md section 7). This is
 * a SECOND implementation of the documented algorithm - the independent
 * reference decoder in userspace/dfs/ is the first - and it does only the
 * nearest-neighbour geometry, not the record's lanczos3 picture quality.
 */
typedef enum {
    VIVIAN_EYE_DFS_ROW_TOP,
    VIVIAN_EYE_DFS_ROW_BOTTOM,
} VivianEyeDfsRow;

typedef enum {
    VIVIAN_EYE_DFS_INVALID_PRESET,  /* fall back to the startup preset */
    VIVIAN_EYE_DFS_INVALID_REFUSE,  /* no panel at all */
    VIVIAN_EYE_DFS_INVALID_HOLD,    /* keep the last valid frame's zones */
} VivianEyeDfsInvalid;

typedef struct VivianEyeDfs VivianEyeDfs;

typedef struct VivianEyeUnfoldOps {
    const char *name;
    bool (*run)(void *opaque, bool right,
                const uint8_t *src, unsigned sw, unsigned sh,
                unsigned rx, unsigned ry, unsigned rw, unsigned rh,
                uint8_t *dst, unsigned pw, unsigned ph);
    void *opaque;
} VivianEyeUnfoldOps;

typedef enum VivianEyeFault {
    VIVIAN_EYE_FAULT_NONE = 0,
    VIVIAN_EYE_FAULT_DROP,
    VIVIAN_EYE_FAULT_STALE,
    VIVIAN_EYE_FAULT_SWAP,
} VivianEyeFault;

VivianEyes *vivian_eyes_new(VivianEPState *s);
bool vivian_eyes_realize(VivianEyes *e, Error **errp);
void vivian_eyes_reset(VivianEyes *e);
void vivian_eyes_free(VivianEyes *e);

VivianEyeDfs *vivian_eye_dfs_new(VivianEPState *s, const char *row,
                                 const char *invalid, Error **errp);
void vivian_eye_dfs_free(VivianEyeDfs *d);
void vivian_eye_dfs_ops(VivianEyeDfs *d, VivianEyeUnfoldOps *ops);
int vivian_eye_dfs_status(VivianEyeDfs *d, char *buf, size_t len);
const char *vivian_eye_dfs_row_name(VivianEyeDfsRow v);
const char *vivian_eye_dfs_invalid_name(VivianEyeDfsInvalid v);

#endif /* HW_MISC_VIVIAN_EYES_H */
