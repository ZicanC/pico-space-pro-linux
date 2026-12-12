/* SPDX-License-Identifier: MIT */
/*
 * psl-dfs-params - the parameter model of the reference decoder (B16).
 *
 * Everything the Vivian-side record does not pin down lives here, never in
 * the code: which half is the right eye, rotation, where the metadata row
 * sits, how the values are carried in the pixels, which interpolation and how
 * it treats zone and picture edges, and what to do when the metadata fails
 * its checks.
 *
 * File format: `key = value` lines, plus three annotations
 *
 *     <key>.source = <section of the Vivian-side record>
 *     <key>.assumed = 1          the record does not state it
 *     <key>.note    = ...
 *
 * A key WITH a value and NEITHER `.source` NOR `.assumed = 1` makes the
 * loader refuse the whole file. There is no way to put a number in without
 * saying where it comes from. `record` and the `*.note` keys are bookkeeping
 * and need no source.
 */

#ifndef PSL_DFS_PARAMS_H
#define PSL_DFS_PARAMS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>

#define PSL_DFS_PARAM_ZONES 5u

typedef enum { PSL_ROT_0 = 0, PSL_ROT_90 = 90, PSL_ROT_180 = 180,
               PSL_ROT_270 = 270 } PslRot;
typedef enum { PSL_ROW_TOP, PSL_ROW_BOTTOM } PslRowPos;
typedef enum { PSL_INTERP_NEAREST, PSL_INTERP_BILINEAR,
               PSL_INTERP_LANCZOS3 } PslInterp;
typedef enum { PSL_ZEDGE_TRUNCATE,  /* the kernel stays inside its zone */
               PSL_ZEDGE_CROSS      /* it may reach into the next zone */
             } PslZoneEdge;
typedef enum { PSL_INVALID_PRESET, PSL_INVALID_REFUSE,
               PSL_INVALID_HOLD } PslInvalidAction;
typedef enum { PSL_MARK_TL, PSL_MARK_BL } PslMarkOrigin;

typedef struct {
    /* geometry - record section 3 [确认] */
    unsigned in_w, in_h;            /* whole link frame   4160 x 2176 */
    unsigned eye_w, eye_h;          /* per eye            2080 x 2176 */
    unsigned panel_w, panel_h;      /* per eye DFS output 3552 x 3840 */
    bool eye_right_first;           /* section 3 [无证据] */
    PslRot rot;                     /* section 6 [无证据 for the AP's frame] */

    /* carrier - b15-comparison.md "载体层", AP side only */
    unsigned carrier_pixels;        /* 1376 = 172 * 8 */
    unsigned carrier_bits_per_px;   /* 2 */
    unsigned carrier_x_left;        /* 0 */
    unsigned carrier_x_right;       /* 2080 */
    PslRowPos carrier_row;          /* first or last row: no evidence */
    unsigned carrier_hi;            /* a channel >= this is a 1 */
    unsigned carrier_lo;            /* a channel <= this is a 0 */
    bool carrier_check_b;           /* use B as a redundancy bit */

    /* structure checks - section 5.4 and the samples' reference validator */
    bool check_markers, check_crc, check_count, check_monotonic;
    bool check_last_equals_size, check_sf_range, check_zone_consistency;
    bool check_16bit, check_fs_mode;

    /* interpolation - section 4.5 */
    PslInterp interp;
    PslZoneEdge zone_edge;

    /* what to do when the metadata fails - section 5.7 [无证据] */
    PslInvalidAction invalid_action;

    /* the startup preset, section 4.3 [确认] - used by invalid_action=preset */
    unsigned preset_tcxo[PSL_DFS_PARAM_ZONES], preset_tcyo[PSL_DFS_PARAM_ZONES];
    unsigned preset_tcxi[PSL_DFS_PARAM_ZONES], preset_tcyi[PSL_DFS_PARAM_ZONES];
    unsigned preset_sfx[PSL_DFS_PARAM_ZONES], preset_sfy[PSL_DFS_PARAM_ZONES];
    bool preset_set;

    /* the frame-number band of this project, docs/b11-frame-interface.md */
    PslMarkOrigin mark_origin;

    /* bookkeeping */
    char path[512];
    char record[160];
    unsigned n_set, n_assumed, n_sourced;
} PslDfsParams;

void psl_dfs_params_init(PslDfsParams *p);
bool psl_dfs_params_load(PslDfsParams *p, const char *path,
                         char *err, size_t errlen);
void psl_dfs_params_dump(const PslDfsParams *p, FILE *fp);

const char *psl_interp_name(PslInterp i);
const char *psl_invalid_action_name(PslInvalidAction a);
const char *psl_row_pos_name(PslRowPos r);

#endif /* PSL_DFS_PARAMS_H */
