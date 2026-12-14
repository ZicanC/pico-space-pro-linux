/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: host-side stage timing of the display path (M5.11).
 * Owner: DISPLAY. Status: IMPLEMENTED, measurement only.
 *
 * What it is for: "where does a frame's time go inside the model" - the frame
 * tap's copy out of the adapter's surface, the DFS unfold, the camera
 * reprojection, the alpha blend, the screen-side stages, the copies around
 * them - measured per frame on the HOST clock, so a profile run
 * (simulator/interactive/launch.py profile) can put the model's share of the
 * frame budget next to the guest compositor's. It also notes, per frame, how
 * much of a small thumbnail changed against the previous accepted frame; the
 * profile run uses that to find the first frame that shows an input, on the
 * same host clock it injected the input with.
 *
 * What it must not do: change what the model does. Nothing here is read back
 * by the model; there is no transcript line, no timer, no host-clock event.
 * The clock is QEMU_CLOCK_REALTIME (CLOCK_MONOTONIC on POSIX hosts), read only
 * while frame-timing=on. With the property off (the default) the module is
 * not even allocated: s->timing is NULL and every call below returns at once,
 * so a frozen run sees exactly the model it was produced with.
 *
 * Property:
 *   frame-timing     off (default) | on
 * Hook word "timing" (decimal numbers):
 *   timing status        "ok on=1 recs=<total> kept=<in ring> taken=<n>
 *                         drops=<n> <stage>=<total ns> ..."
 *                        (with frame-timing=off the hook word is not
 *                         registered at all, so there is no "on=0" reply)
 *   timing now           "ok <ns>"  the clock the records use (for a caller
 *                         that wants to check it shares that clock)
 *   timing save <path>   writes the ring as CSV (one row per offered input
 *                         frame, oldest first): "ok rows=<n>" | "err <why>"
 *   timing reset         "ok"
 *
 * One record = one input frame offered to the tap (a console update or a
 * "frame replay"), accepted or dropped. Stage durations are the sum over that
 * frame, both eyes included; what no stage covers is t_done - t_in minus the
 * sum (the evidence table, the transcript, bookkeeping).
 */

#ifndef HW_MISC_VIVIAN_TIMING_H
#define HW_MISC_VIVIAN_TIMING_H

#include "vivian-types.h"


typedef enum VivianTimingStage {
    VIVIAN_T_TAP_COPY = 0,  /* surface -> canonical RGB (the AP output capture) */
    VIVIAN_T_TAP_MARK,      /* frame-number band decode */
    VIVIAN_T_HASH,          /* sha256 of input and eye frames (frame-hash) */
    VIVIAN_T_FILES,         /* PPM dumps, evidence table, sidecars */
    VIVIAN_T_PREVIEW,       /* preview console blits (input and eyes) */
    VIVIAN_T_THUMB,         /* this module's own change thumbnail */
    VIVIAN_T_UNFOLD,        /* eye region -> panel: DFS unfold or bypass fit */
    VIVIAN_T_ALPHA_UNFOLD,  /* the MR alpha half through the same geometry */
    VIVIAN_T_CAMERA,        /* the camera plane: reprojection / scaling
                             * (rgb / file cameras: cached per panel size since
                             * M5.11 round 3, so ~0 after a size's first eye) */
    VIVIAN_T_BLEND,         /* out = picture + (1 - alpha) * camera */
    VIVIAN_T_SCREEN,        /* screen-side correction stages */
    VIVIAN_T_EYE_MARK,      /* eye frame-number band + tag */
    VIVIAN_T_STASH,         /* the copy kept for the eyes' stale fault */
    VIVIAN_T_INJECT_COPY,   /* the copy kept for frame-inject=replay */
    VIVIAN_T_N
} VivianTimingStage;

VivianTiming *vivian_timing_new(VivianEPState *s);
/* Sets s->timing (NULL unless frame-timing=on) and registers the hook. */
bool vivian_timing_realize(VivianEPState *s, Error **errp);
void vivian_timing_free(VivianTiming *t);

const char *vivian_timing_stage_name(unsigned stage);

/* The clock, or 0 when t is NULL (so callers pay nothing with timing off). */
int64_t vivian_timing_t0(VivianTiming *t);
/* Adds now - t0 to the open record's stage; no-op when t is NULL or closed. */
void vivian_timing_add(VivianTiming *t, VivianTimingStage stage, int64_t t0);

/* Open a record for one offered input frame; t_in is its arrival time. */
void vivian_timing_begin(VivianTiming *t, int64_t t_in);
/* The accepted frame's pixels: frame number and the change thumbnail. */
void vivian_timing_frame(VivianTiming *t, int64_t frame_no,
                         const uint8_t *rgb, unsigned w, unsigned h);
/* The frame number of a frame that is then dropped (a duplicate, say). */
void vivian_timing_frame_no(VivianTiming *t, int64_t frame_no);
void vivian_timing_eye(VivianTiming *t);
/* Close the record: why = NULL for an accepted frame, else the drop reason
 * (a string with static storage). */
void vivian_timing_end(VivianTiming *t, const char *why);

#endif /* HW_MISC_VIVIAN_TIMING_H */
