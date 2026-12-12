/* SPDX-License-Identifier: MIT */
/* psl-dfs-params - loader. See psl-dfs-params.h for the file format and the
 * rule the loader enforces: a value without a stated source is refused. */

#include <ctype.h>
#include <stdlib.h>
#include <string.h>

#include "psl-dfs-params.h"

/*
 * The defaults below are ONLY the record's confirmed geometry (section 3) and
 * the switches that select this project's own behaviour. No partition, scale,
 * carrier or metadata value is defaulted: those must come from the file.
 */
void psl_dfs_params_init(PslDfsParams *p)
{
    memset(p, 0, sizeof(*p));
    p->rot = PSL_ROT_0;
    p->carrier_row = PSL_ROW_TOP;
    p->carrier_hi = 128;
    p->carrier_lo = 127;
    p->carrier_check_b = true;
    p->check_markers = p->check_crc = p->check_count = true;
    p->check_monotonic = p->check_last_equals_size = true;
    p->check_sf_range = p->check_zone_consistency = true;
    p->check_16bit = p->check_fs_mode = true;
    p->interp = PSL_INTERP_NEAREST;
    p->zone_edge = PSL_ZEDGE_TRUNCATE;
    p->invalid_action = PSL_INVALID_PRESET;
    p->mark_origin = PSL_MARK_TL;
    snprintf(p->record, sizeof(p->record), "(not stated)");
}

const char *psl_interp_name(PslInterp i)
{
    switch (i) {
    case PSL_INTERP_NEAREST:  return "nearest";
    case PSL_INTERP_BILINEAR: return "bilinear";
    case PSL_INTERP_LANCZOS3: return "lanczos3";
    default:                  return "?";
    }
}

const char *psl_invalid_action_name(PslInvalidAction a)
{
    switch (a) {
    case PSL_INVALID_PRESET: return "preset";
    case PSL_INVALID_REFUSE: return "refuse";
    case PSL_INVALID_HOLD:   return "hold";
    default:                 return "?";
    }
}

const char *psl_row_pos_name(PslRowPos r)
{
    return r == PSL_ROW_BOTTOM ? "bottom" : "top";
}

/* ------------------------------------------------------------- helpers */

static char *trim(char *s)
{
    char *e;

    while (*s && isspace((unsigned char)*s)) {
        s++;
    }
    e = s + strlen(s);
    while (e > s && isspace((unsigned char)e[-1])) {
        *--e = '\0';
    }
    return s;
}

static bool parse_uint(const char *s, unsigned *out)
{
    char *end;
    unsigned long v;

    if (!*s) {
        return false;
    }
    v = strtoul(s, &end, 10);
    if (*end || v > 0xffffffffUL) {
        return false;
    }
    *out = (unsigned)v;
    return true;
}

/* "a b c d e" or "a,b,c,d,e" -> five unsigned */
static bool parse_zones(const char *s, unsigned *out, unsigned n)
{
    char buf[256];
    unsigned i = 0;
    char *p = buf;

    if (strlen(s) >= sizeof(buf)) {
        return false;
    }
    strcpy(buf, s);
    /* a hand-rolled split: strtok_r is POSIX, and this file is strict C99 */
    while (*p) {
        char *tok;

        while (*p == ' ' || *p == ',' || *p == '\t') {
            p++;
        }
        if (!*p) {
            break;
        }
        tok = p;
        while (*p && *p != ' ' && *p != ',' && *p != '\t') {
            p++;
        }
        if (*p) {
            *p++ = '\0';
        }
        if (i >= n || !parse_uint(tok, &out[i])) {
            return false;
        }
        i++;
    }
    return i == n;
}

/* ---------------------------------------------------------- key table */

enum PkKind { PK_UINT, PK_BOOL, PK_ROT, PK_ROW, PK_INTERP, PK_ZEDGE,
              PK_INVALID, PK_MARK, PK_ZONES, PK_STR };

struct PkEntry {
    const char *key;
    enum PkKind kind;
    size_t off;
    bool required;
};

#define O(f) offsetof(PslDfsParams, f)

static const struct PkEntry pk_table[] = {
    { "in.w",                 PK_UINT,   O(in_w),            true  },
    { "in.h",                 PK_UINT,   O(in_h),            true  },
    { "eye.w",                PK_UINT,   O(eye_w),           true  },
    { "eye.h",                PK_UINT,   O(eye_h),           true  },
    { "panel.w",              PK_UINT,   O(panel_w),         true  },
    { "panel.h",              PK_UINT,   O(panel_h),         true  },
    { "eye.right_first",      PK_BOOL,   O(eye_right_first), true  },
    { "rotation",             PK_ROT,    O(rot),             true  },

    { "carrier.pixels",       PK_UINT,   O(carrier_pixels),  true  },
    { "carrier.bits_per_px",  PK_UINT,   O(carrier_bits_per_px), true },
    { "carrier.x_left",       PK_UINT,   O(carrier_x_left),  true  },
    { "carrier.x_right",      PK_UINT,   O(carrier_x_right), true  },
    { "carrier.row",          PK_ROW,    O(carrier_row),     true  },
    { "carrier.hi",           PK_UINT,   O(carrier_hi),      true  },
    { "carrier.lo",           PK_UINT,   O(carrier_lo),      true  },
    { "carrier.b_redundancy", PK_BOOL,   O(carrier_check_b), true  },

    { "check.markers",            PK_BOOL, O(check_markers),            false },
    { "check.crc",                PK_BOOL, O(check_crc),                false },
    { "check.count",              PK_BOOL, O(check_count),              false },
    { "check.monotonic",          PK_BOOL, O(check_monotonic),          false },
    { "check.last_equals_size",   PK_BOOL, O(check_last_equals_size),   false },
    { "check.sf_range",           PK_BOOL, O(check_sf_range),           false },
    { "check.zone_consistency",   PK_BOOL, O(check_zone_consistency),   false },
    { "check.16bit",              PK_BOOL, O(check_16bit),              false },
    { "check.fs_mode",            PK_BOOL, O(check_fs_mode),            false },

    { "interp",               PK_INTERP, O(interp),          true  },
    { "interp.zone_edge",     PK_ZEDGE,  O(zone_edge),       true  },
    { "meta.invalid.action",  PK_INVALID, O(invalid_action), true  },
    { "frame.mark_origin",    PK_MARK,   O(mark_origin),     false },

    { "preset.tcxo",          PK_ZONES,  O(preset_tcxo),     false },
    { "preset.tcyo",          PK_ZONES,  O(preset_tcyo),     false },
    { "preset.tcxi",          PK_ZONES,  O(preset_tcxi),     false },
    { "preset.tcyi",          PK_ZONES,  O(preset_tcyi),     false },
    { "preset.sfx",           PK_ZONES,  O(preset_sfx),      false },
    { "preset.sfy",           PK_ZONES,  O(preset_sfy),      false },

    { "record",               PK_STR,    O(record),          false },
};

#define PK_N (sizeof(pk_table) / sizeof(pk_table[0]))

static const struct PkEntry *pk_find(const char *key)
{
    size_t i;

    for (i = 0; i < PK_N; i++) {
        if (!strcmp(pk_table[i].key, key)) {
            return &pk_table[i];
        }
    }
    return NULL;
}

/* ------------------------------------------------------------- loading */

#define SEEN_MAX 128

struct Seen {
    char key[64];
    bool has_value, sourced, assumed;
};

static struct Seen *seen_of(struct Seen *tab, unsigned *n, const char *key)
{
    unsigned i;

    for (i = 0; i < *n; i++) {
        if (!strcmp(tab[i].key, key)) {
            return &tab[i];
        }
    }
    if (*n >= SEEN_MAX || strlen(key) >= sizeof(tab[0].key)) {
        return NULL;
    }
    memset(&tab[*n], 0, sizeof(tab[0]));
    strcpy(tab[*n].key, key);
    return &tab[(*n)++];
}

static bool set_value(PslDfsParams *p, const struct PkEntry *e, const char *val,
                      const char *path, unsigned line, char *err, size_t el)
{
    void *dst = (char *)p + e->off;

    switch (e->kind) {
    case PK_UINT:
        if (!parse_uint(val, (unsigned *)dst)) {
            snprintf(err, el, "%s:%u: '%s' is not a number", path, line, val);
            return false;
        }
        return true;
    case PK_BOOL:
        if (!strcmp(val, "1") || !strcmp(val, "true") || !strcmp(val, "yes")) {
            *(bool *)dst = true;
        } else if (!strcmp(val, "0") || !strcmp(val, "false") ||
                   !strcmp(val, "no")) {
            *(bool *)dst = false;
        } else {
            snprintf(err, el, "%s:%u: '%s' must be 0 or 1", path, line, val);
            return false;
        }
        return true;
    case PK_ROT:
        if (!strcmp(val, "0")) {
            *(PslRot *)dst = PSL_ROT_0;
        } else if (!strcmp(val, "90")) {
            *(PslRot *)dst = PSL_ROT_90;
        } else if (!strcmp(val, "180")) {
            *(PslRot *)dst = PSL_ROT_180;
        } else if (!strcmp(val, "270")) {
            *(PslRot *)dst = PSL_ROT_270;
        } else {
            snprintf(err, el, "%s:%u: rotation must be 0, 90, 180 or 270",
                     path, line);
            return false;
        }
        return true;
    case PK_ROW:
        if (!strcmp(val, "top")) {
            *(PslRowPos *)dst = PSL_ROW_TOP;
        } else if (!strcmp(val, "bottom")) {
            *(PslRowPos *)dst = PSL_ROW_BOTTOM;
        } else {
            snprintf(err, el, "%s:%u: carrier.row must be top or bottom",
                     path, line);
            return false;
        }
        return true;
    case PK_INTERP:
        if (!strcmp(val, "nearest")) {
            *(PslInterp *)dst = PSL_INTERP_NEAREST;
        } else if (!strcmp(val, "bilinear")) {
            *(PslInterp *)dst = PSL_INTERP_BILINEAR;
        } else if (!strcmp(val, "lanczos3")) {
            *(PslInterp *)dst = PSL_INTERP_LANCZOS3;
        } else {
            snprintf(err, el, "%s:%u: interp must be nearest, bilinear or "
                     "lanczos3 (the record's default filter is lanczos3, "
                     "section 4.5)", path, line);
            return false;
        }
        return true;
    case PK_ZEDGE:
        if (!strcmp(val, "truncate")) {
            *(PslZoneEdge *)dst = PSL_ZEDGE_TRUNCATE;
        } else if (!strcmp(val, "cross")) {
            *(PslZoneEdge *)dst = PSL_ZEDGE_CROSS;
        } else {
            snprintf(err, el, "%s:%u: interp.zone_edge must be truncate or "
                     "cross", path, line);
            return false;
        }
        return true;
    case PK_INVALID:
        if (!strcmp(val, "preset")) {
            *(PslInvalidAction *)dst = PSL_INVALID_PRESET;
        } else if (!strcmp(val, "refuse")) {
            *(PslInvalidAction *)dst = PSL_INVALID_REFUSE;
        } else if (!strcmp(val, "hold")) {
            *(PslInvalidAction *)dst = PSL_INVALID_HOLD;
        } else {
            snprintf(err, el, "%s:%u: meta.invalid.action must be preset, "
                     "refuse or hold", path, line);
            return false;
        }
        return true;
    case PK_MARK:
        if (!strcmp(val, "tl")) {
            *(PslMarkOrigin *)dst = PSL_MARK_TL;
        } else if (!strcmp(val, "bl")) {
            *(PslMarkOrigin *)dst = PSL_MARK_BL;
        } else {
            snprintf(err, el, "%s:%u: frame.mark_origin must be tl or bl",
                     path, line);
            return false;
        }
        return true;
    case PK_ZONES:
        if (!parse_zones(val, (unsigned *)dst, PSL_DFS_PARAM_ZONES)) {
            snprintf(err, el, "%s:%u: '%s' must be %u numbers", path, line,
                     val, PSL_DFS_PARAM_ZONES);
            return false;
        }
        p->preset_set = true;
        return true;
    case PK_STR:
        snprintf((char *)dst, sizeof(p->record), "%s", val);
        return true;
    default:
        snprintf(err, el, "%s:%u: internal: unknown kind", path, line);
        return false;
    }
}

bool psl_dfs_params_load(PslDfsParams *p, const char *path,
                         char *err, size_t errlen)
{
    FILE *fp;
    char line[1024];
    unsigned lineno = 0, n_seen = 0, i;
    bool last_was_annotation = false;
    static struct Seen seen[SEEN_MAX];

    psl_dfs_params_init(p);
    snprintf(p->path, sizeof(p->path), "%s", path);
    memset(seen, 0, sizeof(seen));

    fp = fopen(path, "r");
    if (!fp) {
        snprintf(err, errlen, "cannot open %s", path);
        return false;
    }
    while (fgets(line, sizeof(line), fp)) {
        char *s, *eq, *key, *val, *dot;
        struct Seen *sn;
        bool indented = line[0] == ' ' || line[0] == '\t';

        lineno++;
        s = strchr(line, '#');
        if (s) {
            *s = '\0';
        }
        s = trim(line);
        if (!*s) {
            continue;
        }
        /*
         * An INDENTED line right after an annotation continues it (a .source
         * or .note spilling over several lines). Annotations are
         * documentation, so a continuation is not parsed at all - it may well
         * contain an '=' itself, as in "with carrier.row=top the band ...".
         */
        if (indented && last_was_annotation) {
            continue;
        }
        eq = strchr(s, '=');
        if (!eq) {
            snprintf(err, errlen, "%s:%u: no '=' in '%s'", path, lineno, s);
            fclose(fp);
            return false;
        }
        *eq = '\0';
        key = trim(s);
        val = trim(eq + 1);

        /* annotations */
        dot = strrchr(key, '.');
        if (dot && (!strcmp(dot, ".source") || !strcmp(dot, ".assumed") ||
                    !strcmp(dot, ".note"))) {
            char base[64];

            if ((size_t)(dot - key) >= sizeof(base)) {
                snprintf(err, errlen, "%s:%u: key too long", path, lineno);
                fclose(fp);
                return false;
            }
            memcpy(base, key, (size_t)(dot - key));
            base[dot - key] = '\0';
            if (!pk_find(base)) {
                snprintf(err, errlen, "%s:%u: annotation for unknown key '%s'",
                         path, lineno, base);
                fclose(fp);
                return false;
            }
            sn = seen_of(seen, &n_seen, base);
            if (!sn) {
                snprintf(err, errlen, "%s:%u: too many keys", path, lineno);
                fclose(fp);
                return false;
            }
            if (!strcmp(dot, ".source") && *val) {
                sn->sourced = true;
            } else if (!strcmp(dot, ".assumed") && !strcmp(val, "1")) {
                sn->assumed = true;
            }
            last_was_annotation = true;
            continue;
        }

        {
            const struct PkEntry *e = pk_find(key);

            if (!e) {
                snprintf(err, errlen, "%s:%u: unknown key '%s'", path, lineno,
                         key);
                fclose(fp);
                return false;
            }
            sn = seen_of(seen, &n_seen, key);
            if (!sn) {
                snprintf(err, errlen, "%s:%u: too many keys", path, lineno);
                fclose(fp);
                return false;
            }
            last_was_annotation = false;
            if (!*val) {
                continue;               /* "key =" : still unset */
            }
            sn->has_value = true;
            if (!set_value(p, e, val, path, lineno, err, errlen)) {
                fclose(fp);
                return false;
            }
            if (strcmp(key, "record")) {
                p->n_set++;     /* `record` is bookkeeping, not a value */
            }
        }
    }
    fclose(fp);

    /* the rule: a value must say where it comes from */
    for (i = 0; i < n_seen; i++) {
        if (!seen[i].has_value || !strcmp(seen[i].key, "record")) {
            continue;
        }
        if (seen[i].sourced) {
            p->n_sourced++;
        } else if (seen[i].assumed) {
            p->n_assumed++;
        } else {
            snprintf(err, errlen,
                     "%s: '%s' has a value but neither '%s.source' nor "
                     "'%s.assumed = 1'; every value must say where it comes "
                     "from (docs/b16-dfs-decoder.md section 3)",
                     path, seen[i].key, seen[i].key, seen[i].key);
            return false;
        }
    }
    return true;
}

unsigned psl_dfs_params_missing(const PslDfsParams *p, char *out, size_t outlen)
{
    static const struct {
        const char *key;
        size_t off;
    } req[] = {
        { "in.w", O(in_w) }, { "in.h", O(in_h) },
        { "eye.w", O(eye_w) }, { "eye.h", O(eye_h) },
        { "panel.w", O(panel_w) }, { "panel.h", O(panel_h) },
        { "carrier.pixels", O(carrier_pixels) },
        { "carrier.bits_per_px", O(carrier_bits_per_px) },
    };
    unsigned n = 0, i;

    if (outlen) {
        out[0] = '\0';
    }
    for (i = 0; i < sizeof(req) / sizeof(req[0]); i++) {
        if (*(const unsigned *)((const char *)p + req[i].off)) {
            continue;
        }
        n++;
        if (outlen) {
            size_t len = strlen(out);

            snprintf(out + len, outlen - len, "%s%s", len ? ", " : "",
                     req[i].key);
        }
    }
    return n;
}

void psl_dfs_params_dump(const PslDfsParams *p, FILE *fp)
{
    unsigned i;

    fprintf(fp, "# %s\n", p->path);
    fprintf(fp, "record = %s\n", p->record);
    fprintf(fp, "in = %ux%u  eye = %ux%u  panel = %ux%u  right_first = %d  "
            "rotation = %d\n", p->in_w, p->in_h, p->eye_w, p->eye_h,
            p->panel_w, p->panel_h, p->eye_right_first, (int)p->rot);
    fprintf(fp, "carrier: %u px, %u bit/px, x %u|%u, row %s, "
            "levels <=%u / >=%u, B redundancy %s\n",
            p->carrier_pixels, p->carrier_bits_per_px, p->carrier_x_left,
            p->carrier_x_right, psl_row_pos_name(p->carrier_row),
            p->carrier_lo, p->carrier_hi, p->carrier_check_b ? "on" : "off");
    fprintf(fp, "interp = %s  zone_edge = %s  meta.invalid.action = %s  "
            "mark_origin = %s\n", psl_interp_name(p->interp),
            p->zone_edge == PSL_ZEDGE_CROSS ? "cross" : "truncate",
            psl_invalid_action_name(p->invalid_action),
            p->mark_origin == PSL_MARK_BL ? "bl" : "tl");
    fprintf(fp, "checks: markers %d crc %d count %d monotonic %d "
            "last_equals_size %d sf_range %d zone_consistency %d 16bit %d "
            "fs_mode %d\n", p->check_markers, p->check_crc, p->check_count,
            p->check_monotonic, p->check_last_equals_size, p->check_sf_range,
            p->check_zone_consistency, p->check_16bit, p->check_fs_mode);
    if (p->preset_set) {
        fprintf(fp, "preset tcxo =");
        for (i = 0; i < PSL_DFS_PARAM_ZONES; i++) {
            fprintf(fp, " %u", p->preset_tcxo[i]);
        }
        fprintf(fp, "\npreset tcxi =");
        for (i = 0; i < PSL_DFS_PARAM_ZONES; i++) {
            fprintf(fp, " %u", p->preset_tcxi[i]);
        }
        fprintf(fp, "\npreset sfx  =");
        for (i = 0; i < PSL_DFS_PARAM_ZONES; i++) {
            fprintf(fp, " %u", p->preset_sfx[i]);
        }
        fprintf(fp, "\n");
    } else {
        fprintf(fp, "preset: not set\n");
    }
    fprintf(fp, "values: %u set, %u with a record section, %u assumed\n",
            p->n_set, p->n_sourced, p->n_assumed);
}
