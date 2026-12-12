/* SPDX-License-Identifier: MIT */
/*
 * psl-dfs-carrier - layer 1: pixels -> 172 u16.
 *
 * SINGLE-SOURCED. Everything in this file comes from the AP-side evidence as
 * summarised in stages/stageB/docs/b15-comparison.md, section "载体层". The
 * Vivian-side record states explicitly that it has no evidence for the pixel
 * layout (b15-dfs-vivian-side.md section 5.6). The encoder of B17 is written
 * from the same AP-side text, so the two agreeing on THIS layer is not
 * independent verification of anything - it only shows both read the same
 * paragraph. Layers 2 and 3 are where agreement means something.
 *
 * The layout, as that section states it:
 *   - one metadata copy per eye, 1376 pixels in one row; the left eye starts
 *     at column 0, the right eye at column 2080;
 *   - whether that row is the frame's first or last row: no evidence, so it
 *     is a parameter (carrier.row);
 *   - pixel n carries bits 2*(n mod 8) and the next one of u16 number n/8,
 *     low bit first;
 *   - in one pixel the low bit is in R, the high bit in G, and B is 1 only
 *     when both are 1; values are 0 or 255;
 *   - B is a redundancy bit; whether the stock decoder uses it: no evidence.
 *
 * The link is DSC-compressed and that is not modelled, so a channel is read
 * by threshold (carrier.hi / carrier.lo) rather than compared to 0 and 255,
 * and a value between the two thresholds is counted as ambiguous.
 */

#include <string.h>

#include "psl-dfs.h"

/* -1 ambiguous, 0, or 1 */
static int level(unsigned v, const PslDfsParams *p)
{
    if (v >= p->carrier_hi) {
        return 1;
    }
    if (v <= p->carrier_lo) {
        return 0;
    }
    return -1;
}

bool psl_dfs_carrier_read(const PslImage *src, const PslDfsParams *p,
                          bool right, PslCarrier *c)
{
    unsigned x0 = right ? p->carrier_x_right : p->carrier_x_left;
    unsigned row;
    unsigned n;

    memset(c, 0, sizeof(*c));
    c->why = "ok";

    if (!p->carrier_pixels || p->carrier_bits_per_px != 2) {
        c->why = "carrier.pixels unset, or carrier.bits_per_px is not 2 "
                 "(this build only knows the 2-bit layout)";
        return false;
    }
    if (p->carrier_pixels != PSL_DFS_N_ELEMS * 8) {
        c->why = "carrier.pixels is not 172 * 8: the structure needs 172 "
                 "elements (record section 5.2)";
        return false;
    }
    if (!src->w || !src->h || x0 + p->carrier_pixels > src->w) {
        c->why = "the metadata row does not hold carrier.pixels pixels";
        return false;
    }
    row = p->carrier_row == PSL_ROW_BOTTOM ? src->h - 1 : 0;

    for (n = 0; n < p->carrier_pixels; n++) {
        unsigned idx = n / 8;
        unsigned shift = 2 * (n % 8);
        uint8_t rgb[3];
        int lo, hi, b;

        psl_img_get(src, x0 + n, row, rgb);
        lo = level(rgb[0], p);
        hi = level(rgb[1], p);
        b = level(rgb[2], p);
        if (lo < 0 || hi < 0 || (p->carrier_check_b && b < 0)) {
            c->n_ambiguous++;
            lo = lo < 0 ? (rgb[0] >= 128 ? 1 : 0) : lo;
            hi = hi < 0 ? (rgb[1] >= 128 ? 1 : 0) : hi;
            b = b < 0 ? (rgb[2] >= 128 ? 1 : 0) : b;
        }
        if (p->carrier_check_b && b != (lo && hi)) {
            c->n_redundancy_err++;
        }
        c->elem[idx] |= ((uint32_t)lo << shift) |
                        ((uint32_t)hi << (shift + 1));
        c->n_pixel++;
    }
    c->n_elem = PSL_DFS_N_ELEMS;

    if (p->carrier_check_b && c->n_redundancy_err) {
        c->why = "the B redundancy bit contradicts R and G";
        c->ok = false;
        /* The elements are still returned: the structure checks of layer 2
         * then say whether the damage actually broke the metadata. */
        return false;
    }
    c->ok = true;
    return true;
}
