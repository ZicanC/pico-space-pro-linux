/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: row-parallel helper for the MR pixel loops (M5.11).
 * Owner: DISPLAY. Status: IMPLEMENTED.
 *
 * What it is for: the camera plane (reprojection, the reproject=off scaler)
 * and the alpha blend are per-pixel loops over a whole panel in which every
 * output row depends only on read-only inputs. They are split into
 * contiguous row ranges and run on a small pool of worker threads, the
 * calling thread taking the first range itself.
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
 * Thread count: frame-mr-threads (device property, 1..VIVIAN_PAR_MAX); 0 (the
 * default) takes the environment variable VIVIAN_MR_THREADS when it is set,
 * else min(4, online host CPUs). 1 runs everything in the calling thread and
 * creates no thread at all, which keeps the single-threaded path testable
 * (VIVIAN_MR_THREADS=1 applies to every QEMU a test runner starts). The
 * value is checked at device realize whether or not MR is configured: a
 * property above VIVIAN_PAR_MAX, or (with the property at 0) a
 * VIVIAN_MR_THREADS that is not a number in 1..VIVIAN_PAR_MAX, refuses the
 * device. A non-zero property wins, and the variable is then not looked at.
 *
 * The workers are started on the first call that needs them, so a device
 * that never blends creates none, and are joined by vivian_par_free() (device
 * teardown).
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
 * The thread count from the property value (0 = default, see above). False
 * with errp set for a value out of range, or an unusable VIVIAN_MR_THREADS.
 */
bool vivian_par_threads(uint32_t prop, unsigned *out, Error **errp);

VivianPar *vivian_par_new(unsigned threads);
void vivian_par_free(VivianPar *p);

/* How many ranges a call over `rows` rows uses: min(threads, rows), >= 1. */
unsigned vivian_par_ranges(VivianPar *p, unsigned rows);

/* Runs fn over rows 0 .. rows - 1 split into vivian_par_ranges() ranges and
 * returns when all of them are done. p may be NULL: one range, inline. */
void vivian_par_rows(VivianPar *p, unsigned rows, VivianParFn *fn,
                     void *opaque);

#endif /* HW_MISC_VIVIAN_PAR_H */
