/* SPDX-License-Identifier: MIT */
/*
 * psl-dfs-meta - layer 2: the 172-element structure and its checks.
 *
 * Vivian-side evidence only: b15-dfs-vivian-side.md sections 5.1 (layout),
 * 5.2 (element count and lengths), 5.3 (u16 little endian), 5.4 (CRC-32 over
 * elements 4..167 serialised as u16 LE), 4.2 (the zone model), 4.4 (fs_mode).
 *
 * Each check carries its basis:
 *   [确认]  the Vivian-side software performs it too - the element count
 *           (section 5.2: both modules refuse anything but 172) and fs_mode
 *           being 2 bits wide (section 4.4: the library masks it).
 *   [实验]  this project's rule, taken from the model of sections 4.2 and 5.1
 *           and from the reference validator of the sample script. There is
 *           NO evidence that the hardware checks any of these. The record is
 *           explicit that the software checks neither the CRC nor the markers
 *           (section 5.4), and that what the hardware does with a bad frame is
 *           unknown (section 5.7).
 *
 * So "the metadata is invalid" here means "this project's reference decoder
 * rejects it", never "the device would reject it".
 */

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "psl-dfs.h"

const char *psl_basis_name(PslBasis b)
{
    return b == PSL_BASIS_CONFIRMED ? "确认" : "实验";
}

const char *psl_dfs_zone_src_name(PslDfsZoneSrc s)
{
    switch (s) {
    case PSL_DFS_SRC_FRAME:  return "frame";
    case PSL_DFS_SRC_PRESET: return "preset";
    case PSL_DFS_SRC_HOLD:   return "hold";
    case PSL_DFS_SRC_NONE:   return "none";
    default:                 return "?";
    }
}

/* zlib CRC-32, the algorithm record section 5.4 names. */
uint32_t psl_dfs_crc32(const uint8_t *p, size_t n)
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

/* Section 5.4: elements [4, 168), each serialised as u16 little endian. */
uint32_t psl_dfs_meta_crc(const uint32_t *elem)
{
    uint8_t buf[(PSL_DFS_CRC_LAST - PSL_DFS_CRC_FIRST) * 2];
    unsigned i;

    for (i = PSL_DFS_CRC_FIRST; i < PSL_DFS_CRC_LAST; i++) {
        buf[(i - PSL_DFS_CRC_FIRST) * 2] = (uint8_t)(elem[i] & 0xff);
        buf[(i - PSL_DFS_CRC_FIRST) * 2 + 1] = (uint8_t)(elem[i] >> 8);
    }
    return psl_dfs_crc32(buf, sizeof(buf));
}

static void issue(PslMeta *m, PslBasis basis, const char *fmt, ...)
{
    va_list ap;

    m->valid = false;
    if (m->n_issue >= PSL_DFS_ISSUES_MAX) {
        return;
    }
    m->issue[m->n_issue].basis = basis;
    va_start(ap, fmt);
    vsnprintf(m->issue[m->n_issue].text, sizeof(m->issue[0].text), fmt, ap);
    va_end(ap);
    m->n_issue++;
}

void psl_dfs_meta_check(const uint32_t *elem, unsigned n_elem,
                        const PslDfsParams *p, PslMeta *m)
{
    unsigned axis, k;

    memset(m, 0, sizeof(*m));
    m->valid = true;

    /* [确认] section 5.2: GpMdDec::initProps and GpDfs::initProps both
     * require exactly 172 elements and log "Invalid metadata length". */
    if (n_elem != PSL_DFS_N_ELEMS) {
        if (p->check_count) {
            issue(m, PSL_BASIS_CONFIRMED,
                  "element count %u, must be %u (section 5.2)",
                  n_elem, PSL_DFS_N_ELEMS);
        }
        if (n_elem < PSL_DFS_N_ELEMS) {
            return;             /* nothing below can be read safely */
        }
    }

    m->crc_read = (uint32_t)elem[PSL_DFS_I_CRC_LO] |
                  ((uint32_t)elem[PSL_DFS_I_CRC_HI] << 16);
    m->crc_calc = psl_dfs_meta_crc(elem);

    m->fs_mode = elem[PSL_DFS_I_FS_MODE];
    m->ho_unit = elem[PSL_DFS_I_HO_UNIT];
    m->vo_unit = elem[PSL_DFS_I_VO_UNIT];
    /* section 5.1: dpu_info[4..7] are the per-eye input and the DFS output */
    m->in_w  = elem[PSL_DFS_I_DPU_INFO + 4];
    m->in_h  = elem[PSL_DFS_I_DPU_INFO + 5];
    m->out_w = elem[PSL_DFS_I_DPU_INFO + 6];
    m->out_h = elem[PSL_DFS_I_DPU_INFO + 7];
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        m->tcxo[k] = elem[PSL_DFS_I_TCXO + k];
        m->tcyo[k] = elem[PSL_DFS_I_TCYO + k];
        m->tcxi[k] = elem[PSL_DFS_I_TCXI + k];
        m->tcyi[k] = elem[PSL_DFS_I_TCYI + k];
        m->sfx[k]  = elem[PSL_DFS_I_SFX + k];
        m->sfy[k]  = elem[PSL_DFS_I_SFY + k];
    }

    /* [确认] section 5.2: a value wider than 16 bits is truncated when it
     * goes into the decoder preset while GpDfs keeps the full 32 bits, so the
     * preset and the DFS registers disagree. Only reachable from a u32
     * source; the pixel carrier cannot represent such a value at all. */
    if (p->check_16bit) {
        unsigned i;

        for (i = 0; i < PSL_DFS_N_ELEMS; i++) {
            if (elem[i] > 0xffffu) {
                issue(m, PSL_BASIS_CONFIRMED,
                      "element %u is %u, wider than 16 bits: the md preset "
                      "would keep %u and the DFS register %u (section 5.2)",
                      i, elem[i], elem[i] & 0xffffu, elem[i]);
                break;
            }
        }
    }
    /* [实验] the markers. Section 5.4: the software does not check them. */
    if (p->check_markers) {
        if (elem[PSL_DFS_I_START] != PSL_DFS_MARK) {
            issue(m, PSL_BASIS_EXPERIMENT, "start marker %u, not %u",
                  elem[PSL_DFS_I_START], PSL_DFS_MARK);
        }
        if (elem[PSL_DFS_I_END] != PSL_DFS_MARK) {
            issue(m, PSL_BASIS_EXPERIMENT, "end marker %u, not %u",
                  elem[PSL_DFS_I_END], PSL_DFS_MARK);
        }
    }
    /* [实验] the CRC. Checked INDEPENDENTLY of the markers, and the range
     * checks below run even when it matches: the samples include metadata
     * whose CRC is correct and whose geometry is not. */
    if (p->check_crc && m->crc_read != m->crc_calc) {
        issue(m, PSL_BASIS_EXPERIMENT, "crc %08x, computed %08x",
              m->crc_read, m->crc_calc);
    }
    /* [确认] section 4.4: the library writes only the low 2 bits. A wider
     * value means the preset and the DFS register disagree. */
    if (p->check_fs_mode && m->fs_mode > 3) {
        issue(m, PSL_BASIS_CONFIRMED,
              "fs_mode %u does not fit in 2 bits (section 4.4)", m->fs_mode);
    }
    if (p->check_fs_mode && m->fs_mode != PSL_DFS_FS_MODE_5X5) {
        issue(m, PSL_BASIS_EXPERIMENT,
              "fs_mode %u: this decoder only implements the 5x5 partition "
              "(fs_mode 2); whole-picture mode is not implemented", m->fs_mode);
    }

    for (axis = 0; axis < 2; axis++) {
        const unsigned *tco = axis ? m->tcyo : m->tcxo;
        const unsigned *tci = axis ? m->tcyi : m->tcxi;
        const unsigned *sf  = axis ? m->sfy  : m->sfx;
        unsigned out_size = axis ? m->out_h : m->out_w;
        unsigned in_size  = axis ? m->in_h  : m->in_w;
        const char *an = axis ? "y" : "x";
        unsigned prev_o = 0, prev_i = 0;

        /* [实验] monotonic, section 4.2: the bounds are cumulative */
        if (p->check_monotonic) {
            for (k = 0; k < PSL_DFS_ZONES; k++) {
                if (tco[k] < prev_o) {
                    issue(m, PSL_BASIS_EXPERIMENT,
                          "%s output bounds not non-decreasing at zone %u "
                          "(%u after %u)", an, k, tco[k], prev_o);
                }
                if (tci[k] < prev_i) {
                    issue(m, PSL_BASIS_EXPERIMENT,
                          "%s input bounds not non-decreasing at zone %u "
                          "(%u after %u)", an, k, tci[k], prev_i);
                }
                prev_o = tco[k];
                prev_i = tci[k];
            }
        }
        /* [实验] section 4.2: the last bound equals the size */
        if (p->check_last_equals_size) {
            if (tco[PSL_DFS_ZONES - 1] != out_size) {
                issue(m, PSL_BASIS_EXPERIMENT,
                      "%s last output bound %u != output size %u",
                      an, tco[PSL_DFS_ZONES - 1], out_size);
            }
            if (tci[PSL_DFS_ZONES - 1] != in_size) {
                issue(m, PSL_BASIS_EXPERIMENT,
                      "%s last input bound %u != input size %u",
                      an, tci[PSL_DFS_ZONES - 1], in_size);
            }
        }
        prev_o = prev_i = 0;
        for (k = 0; k < PSL_DFS_ZONES; k++) {
            unsigned wo = tco[k] > prev_o ? tco[k] - prev_o : 0;
            unsigned wi = tci[k] > prev_i ? tci[k] - prev_i : 0;

            /* [实验] section 4.2: 0 < sf <= 4096; a zone of width 0 is
             * allowed (mode9_l.json has one), and then sf does not matter */
            if (p->check_sf_range && wo &&
                (sf[k] == 0 || sf[k] > PSL_DFS_SF_ONE)) {
                issue(m, PSL_BASIS_EXPERIMENT,
                      "%s zone %u scale %u outside (0, %u]",
                      an, k, sf[k], PSL_DFS_SF_ONE);
            }
            /* [实验] section 4.2: output width * sf == input width * 4096 */
            if (p->check_zone_consistency &&
                (uint64_t)wo * sf[k] != (uint64_t)wi * PSL_DFS_SF_ONE) {
                issue(m, PSL_BASIS_EXPERIMENT,
                      "%s zone %u: output %u * scale %u != input %u * %u",
                      an, k, wo, sf[k], wi, PSL_DFS_SF_ONE);
            }
            prev_o = tco[k];
            prev_i = tci[k];
        }
    }

    /* [实验] the sizes the metadata declares must be the ones we decode */
    if (p->check_last_equals_size) {
        if (m->in_w != p->eye_w || m->in_h != p->eye_h) {
            issue(m, PSL_BASIS_EXPERIMENT,
                  "metadata input %ux%u != eye %ux%u",
                  m->in_w, m->in_h, p->eye_w, p->eye_h);
        }
        if (m->out_w != p->panel_w || m->out_h != p->panel_h) {
            issue(m, PSL_BASIS_EXPERIMENT,
                  "metadata output %ux%u != panel %ux%u",
                  m->out_w, m->out_h, p->panel_w, p->panel_h);
        }
    }
}

void psl_dfs_meta_from_preset(const PslDfsParams *p, PslMeta *m)
{
    unsigned k;

    memset(m, 0, sizeof(*m));
    m->valid = p->preset_set;
    m->fs_mode = PSL_DFS_FS_MODE_5X5;
    m->in_w = p->eye_w;
    m->in_h = p->eye_h;
    m->out_w = p->panel_w;
    m->out_h = p->panel_h;
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        m->tcxo[k] = p->preset_tcxo[k];
        m->tcyo[k] = p->preset_tcyo[k];
        m->tcxi[k] = p->preset_tcxi[k];
        m->tcyi[k] = p->preset_tcyi[k];
        m->sfx[k]  = p->preset_sfx[k];
        m->sfy[k]  = p->preset_sfy[k];
    }
    if (!p->preset_set) {
        issue(m, PSL_BASIS_EXPERIMENT,
              "meta.invalid.action is preset but no preset.* is configured");
    }
}

void psl_dfs_meta_dump(const PslMeta *m, FILE *fp)
{
    unsigned k;

    fprintf(fp, "fs_mode=%u ho_unit=%u vo_unit=%u in=%ux%u out=%ux%u "
            "crc=%08x/%08x %s\n", m->fs_mode, m->ho_unit, m->vo_unit,
            m->in_w, m->in_h, m->out_w, m->out_h, m->crc_read, m->crc_calc,
            m->valid ? "valid" : "INVALID");
    fprintf(fp, "  tcxo:");
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        fprintf(fp, " %5u", m->tcxo[k]);
    }
    fprintf(fp, "   tcxi:");
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        fprintf(fp, " %5u", m->tcxi[k]);
    }
    fprintf(fp, "   sfx:");
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        fprintf(fp, " %5u", m->sfx[k]);
    }
    fprintf(fp, "\n  tcyo:");
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        fprintf(fp, " %5u", m->tcyo[k]);
    }
    fprintf(fp, "   tcyi:");
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        fprintf(fp, " %5u", m->tcyi[k]);
    }
    fprintf(fp, "   sfy:");
    for (k = 0; k < PSL_DFS_ZONES; k++) {
        fprintf(fp, " %5u", m->sfy[k]);
    }
    fprintf(fp, "\n");
    for (k = 0; k < m->n_issue; k++) {
        fprintf(fp, "  [%s] %s\n", psl_basis_name(m->issue[k].basis),
                m->issue[k].text);
    }
}
