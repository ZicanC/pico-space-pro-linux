/* SPDX-License-Identifier: MIT */
/*
 * psl-dfs - CPU reference decoder for the Vivian DPU link (stage B16).
 *
 * EVIDENCE SOURCES. This decoder has three layers and they do NOT have the
 * same standing. Keep them apart; the report and docs/b16-dfs-decoder.md say
 * which is which.
 *
 *   1. carrier layer (pixels -> 172 u16), psl-dfs-carrier.c
 *      SINGLE-SOURCED, AP side only: stages/stageB/docs/b15-comparison.md,
 *      section "载体层". The Vivian-side record has NO evidence for how the
 *      values sit in the pixels (b15-dfs-vivian-side.md section 5.6), so this
 *      layer cannot be written from it. The encoder (B17) is written from the
 *      same AP-side text, so agreement here is NOT independent verification.
 *
 *   2. structure layer (172 u16 -> fields + checks), psl-dfs-meta.c
 *      Vivian side only: b15-dfs-vivian-side.md sections 5.1, 5.2, 5.4, and
 *      the experimental rules of research/reverse-engineering/b15/
 *      vivian_dfs_samples.py's reference validator.
 *
 *   3. unfold layer (2080x2176 -> 3552x3840 by the zones in the metadata),
 *      psl-dfs-unfold.c. Vivian side only: sections 4.2, 4.3, 4.5.
 *
 * Agreement with the encoder on layers 2 and 3 is a real cross-check. On
 * layer 1 it is not.
 *
 * Nothing the Vivian-side record does not state is compiled in. Every such
 * value comes from the parameter file and must carry a `.source` or be marked
 * `.assumed = 1` (psl-dfs-params.h). The record's own numbers that the code
 * needs structurally - the element count, the field offsets, the marker
 * value, the CRC range - are below, each with its section.
 */

#ifndef PSL_DFS_H
#define PSL_DFS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "psl-dfs-params.h"

/* ---- the metadata structure, record section 5.1 [确认] ---------------- */

#define PSL_DFS_N_ELEMS     172u    /* section 5.2: both modules require 172 */
#define PSL_DFS_ZONES         5u    /* section 4.2: at most 5 zones per axis */

#define PSL_DFS_I_START       0u    /* start_info[4] */
#define PSL_DFS_I_CRC_LO      2u
#define PSL_DFS_I_CRC_HI      3u
#define PSL_DFS_I_DPU_MODE    4u
#define PSL_DFS_I_GP_MODE     5u
#define PSL_DFS_I_FS_MODE     6u
#define PSL_DFS_I_BMW_MODE    7u
#define PSL_DFS_I_DPU_INFO    8u    /* dpu_info[20]; [4..7] are the sizes */
#define PSL_DFS_I_HO_UNIT    28u
#define PSL_DFS_I_VO_UNIT    29u
#define PSL_DFS_I_TCXO       30u    /* [5]  output x bounds, cumulative */
#define PSL_DFS_I_TCYO       35u    /* [5] */
#define PSL_DFS_I_TCXI       40u    /* [32] input x bounds, first 5 used */
#define PSL_DFS_I_TCYI       72u    /* [32] */
#define PSL_DFS_I_SFX       104u    /* [32] x scale, Q12 */
#define PSL_DFS_I_SFY       136u    /* [32] */
#define PSL_DFS_I_END       168u    /* end_info[4] */

#define PSL_DFS_MARK        240u    /* section 5.1: the value in every preset */
#define PSL_DFS_SF_ONE     4096u    /* section 4.2: Q12 1.0 */
#define PSL_DFS_CRC_FIRST     4u    /* section 5.4: CRC covers [4, 168) */
#define PSL_DFS_CRC_LAST    168u
#define PSL_DFS_FS_MODE_5X5   2u    /* section 4.4: every 5-zone preset */

/* ---- images ---------------------------------------------------------- */

typedef struct {
    unsigned w, h;
    uint8_t *px;                    /* w*h*3, RGB8 */
} PslImage;

bool psl_img_alloc(PslImage *img, unsigned w, unsigned h);
void psl_img_free(PslImage *img);
void psl_img_get(const PslImage *img, unsigned x, unsigned y, uint8_t rgb[3]);
void psl_img_set(PslImage *img, unsigned x, unsigned y, const uint8_t rgb[3]);
bool psl_img_read_ppm(PslImage *img, const char *path, const char **why);
bool psl_img_write_ppm(const PslImage *img, const char *path);

/* ---- layer 1: the carrier (AP-side evidence only) -------------------- */

typedef struct {
    /*
     * u32 even though the carrier delivers 16 bits per element: a u32 source
     * (the record's own .u32le sample files, and the struct dpu_meta_data of
     * section 5.1) can hold a value wider than 16 bits, and section 5.2 says
     * the preset then truncates it while the DFS register keeps it - which the
     * check.16bit rule is there to catch. Through the pixel carrier the top
     * bits simply do not exist, so that case is undetectable there; the
     * self-test records exactly that.
     */
    uint32_t elem[PSL_DFS_N_ELEMS];
    unsigned n_elem;
    unsigned n_pixel;               /* pixels read */
    unsigned n_redundancy_err;      /* B disagreed with R and G */
    unsigned n_ambiguous;           /* a channel landed in the dead band */
    bool ok;
    const char *why;
} PslCarrier;

/*
 * Read one eye's metadata row. Fails when the row the parameters point at
 * cannot hold carrier.pixels pixels, or - with carrier.b_redundancy=check -
 * when the B channel contradicts R and G.
 */
bool psl_dfs_carrier_read(const PslImage *src, const PslDfsParams *p,
                          bool right, PslCarrier *c);

/* ---- layer 2: the structure and its checks (Vivian-side evidence) ---- */

typedef enum {
    PSL_BASIS_CONFIRMED,   /* the Vivian-side software has this check too */
    PSL_BASIS_EXPERIMENT,  /* this project's rule; no evidence the hw checks */
} PslBasis;

typedef struct {
    PslBasis basis;
    char text[160];
} PslIssue;

#define PSL_DFS_ISSUES_MAX 48u

typedef struct {
    bool valid;                     /* no issue at all */
    PslIssue issue[PSL_DFS_ISSUES_MAX];
    unsigned n_issue;
    uint32_t crc_read, crc_calc;
    /* the fields the unfold needs, section 5.1 */
    unsigned fs_mode, ho_unit, vo_unit;
    unsigned in_w, in_h, out_w, out_h;
    unsigned tcxo[PSL_DFS_ZONES], tcyo[PSL_DFS_ZONES];
    unsigned tcxi[PSL_DFS_ZONES], tcyi[PSL_DFS_ZONES];
    unsigned sfx[PSL_DFS_ZONES], sfy[PSL_DFS_ZONES];
} PslMeta;

const char *psl_basis_name(PslBasis b);
uint32_t psl_dfs_crc32(const uint8_t *p, size_t n);        /* zlib CRC-32 */
uint32_t psl_dfs_meta_crc(const uint32_t *elem);           /* section 5.4 */

/* Parse and check. n_elem != 172 is itself an issue (section 5.2). */
void psl_dfs_meta_check(const uint32_t *elem, unsigned n_elem,
                        const PslDfsParams *p, PslMeta *m);
/* Fill a PslMeta straight from the parameter file's preset (section 4.3). */
void psl_dfs_meta_from_preset(const PslDfsParams *p, PslMeta *m);
void psl_dfs_meta_dump(const PslMeta *m, FILE *fp);

/* ---- layer 3: the unfold (Vivian-side evidence) ---------------------- */

typedef enum {
    PSL_DFS_SRC_FRAME,     /* the zones came from this frame's metadata */
    PSL_DFS_SRC_PRESET,    /* metadata invalid, the configured preset used */
    PSL_DFS_SRC_HOLD,      /* metadata invalid, the previous frame's zones */
    PSL_DFS_SRC_NONE,      /* metadata invalid and the action is refuse */
} PslDfsZoneSrc;

typedef struct {
    bool ok;
    const char *why;
    PslCarrier carrier;
    PslMeta meta;
    PslDfsZoneSrc zone_src;
    unsigned n_zone;                /* non-empty zone rectangles walked */
    uint64_t n_sample;
    unsigned n_clamped;             /* samples clamped at a zone edge */
} PslDfsResult;

const char *psl_dfs_zone_src_name(PslDfsZoneSrc s);

/*
 * Unfold one eye with the zones in `m`. dst must be panel.w x panel.h.
 * Deterministic, no state.
 */
bool psl_dfs_unfold(const PslImage *src, const PslDfsParams *p, bool right,
                    const PslMeta *m, PslImage *dst, PslDfsResult *res);

/*
 * All three layers: carrier -> checks -> fallback action -> unfold.
 * `prev` may be NULL; with meta.invalid.action=hold it supplies the zones of
 * the last frame that decoded, and is updated on success.
 */
bool psl_dfs_decode_eye(const PslImage *src, const PslDfsParams *p, bool right,
                        PslMeta *prev, PslImage *dst, PslDfsResult *res);

#endif /* PSL_DFS_H */
