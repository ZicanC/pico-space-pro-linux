/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: row-parallel helper for the pixel loops (M5.11).
 * Owner: DISPLAY. Status: IMPLEMENTED.
 *
 * What it is for: the model's per-pixel loops over a whole frame or panel in
 * which every output row depends only on read-only inputs. They are split
 * into contiguous row ranges and run on a small pool of worker threads, the
 * calling thread taking the first range itself. The users (M5.11 rounds 2
 * and 3):
 *   - the frame tap's surface conversion (vivian-frame.c fr_surface_rgb);
 *   - the eye backend's bypass fit (crop and nearest) and the DFS unfold,
 *     for the picture and the MR alpha half (vivian-eyes.c,
 *     vivian-eyes-dfs.c);
 *   - the MR camera plane (reprojection, the reproject=off scaler, the
 *     constant and still cameras) and the alpha blend (vivian-eyes-cam.c,
 *     vivian-eyes-mr.c);
 *   - the preview console's downscale (vivian-preview.c pv_blit).
 *
 * ONE pool per device: it belongs to the device state (vivian_ep_par() in
 * vivian-ep.c creates it on the first call, after realize has resolved the
 * thread count) and every user borrows it for the duration of one call. All
 * users run in the QEMU main loop with the BQL held (vivian-types.h), so two
 * jobs can never overlap on the pool; vivian_par_rows() asserts both (BQL
 * held, no job in flight on this pool).
 *
 * The rules that keep the output independent of the thread count:
 *   - vivian_par_rows() returns only when every range is done (fork-join):
 *     nothing runs in the background between two calls, and the caller still
 *     holds the BQL for the whole call, as for any other model code;
 *   - a range function writes only the rows it was given (disjoint output),
 *     reads only inputs that nobody writes during the call, and calls no QEMU
 *     or model API (no log, no transcript, no timing, no allocation shared
 *     with others);
 *   - whatever a range counts goes into its own slot (the range index), and
 *     the caller adds the slots up after the call, in index order;
 *   - every row is computed with exactly the code of the single-threaded
 *     loop, so the bytes are the same for 1 thread and for N.
 *
 * Thread count (resolved once, at device realize, whether or not any user is
 * configured), first match wins:
 *   1. the property frame-threads, when non-zero;
 *   2. the property frame-mr-threads, when non-zero (the round-2 name, kept
 *      as an alias: it now sets the one pool of the whole device);
 *   3. the environment variable VIVIAN_FRAME_THREADS, when set;
 *   4. the environment variable VIVIAN_MR_THREADS, when set (alias of 3);
 *   5. min(4, online host CPUs).
 * Both properties must be 0 or 1..VIVIAN_PAR_MAX, and the environment
 * variable that is used must be a number in 1..VIVIAN_PAR_MAX; otherwise the
 * device is refused. A source further down the list is not looked at once
 * one above it has matched. 1 runs everything in the calling thread and
 * creates no thread at all, which keeps the single-threaded path testable
 * (VIVIAN_MR_THREADS=1 or VIVIAN_FRAME_THREADS=1 applies to every QEMU a test
 * runner starts).
 *
 * The workers are started on the first call that needs them, so a device
 * that never converts a pixel creates none, and are joined by
 * vivian_par_free() (device exit, including a failed realize, and finalize).
 */

#ifndef HW_MISC_VIVIAN_PAR_H
#define HW_MISC_VIVIAN_PAR_H

#include "vivian-types.h"

#define VIVIAN_PAR_MAX 64u          /* threads, the caller included */

/*
 * One row range [y0, y1) of a call; idx is the range number, 0 ..
 * vivian_par_ranges() - 1, the slot for whatever the range counts.
 */
typedef void VivianParFn(void *opaque, unsigned y0, unsigned y1,
                         unsigned idx);

/*
 * The thread count from the two property values (frame-threads,
 * frame-mr-threads; 0 = not set) and the environment, in the order above.
 * False with errp set for a property out of range, or an unusable value of
 * the environment variable that was consulted.
 */
bool vivian_par_threads(uint32_t prop, uint32_t prop_mr, unsigned *out,
                        Error **errp);

VivianPar *vivian_par_new(unsigned threads);
void vivian_par_free(VivianPar *p);

/* How many ranges a call over `rows` rows uses: min(threads, rows), >= 1. */
unsigned vivian_par_ranges(VivianPar *p, unsigned rows);

/* Runs fn over rows 0 .. rows - 1 split into vivian_par_ranges() ranges and
 * returns when all of them are done. p may be NULL: one range, inline. */
void vivian_par_rows(VivianPar *p, unsigned rows, VivianParFn *fn,
                     void *opaque);

#endif /* HW_MISC_VIVIAN_PAR_H */
