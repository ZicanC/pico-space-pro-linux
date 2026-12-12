/* SPDX-License-Identifier: MIT */
/*
 * psl-dfs-decode - command line front end of the reference decoder (B16).
 *
 *   psl-dfs-decode --params <f> --dump                 print the parameters
 *   psl-dfs-decode --params <f> --in <ppm> [--left <ppm>] [--right <ppm>]
 *                  [--eye left|right|both] [--meta-json <f>] [--quiet]
 *   psl-dfs-decode --params <f> --meta-bin <f> [--right]   check a 344-byte
 *                  u16-LE metadata blob (the B15 sample files) without pixels
 *
 * Exit status: 0 done, 1 refused, 2 usage, 3 the metadata failed its checks
 * (with meta.invalid.action=preset|hold the pixels were still written).
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "psl-dfs.h"

unsigned psl_dfs_params_missing(const PslDfsParams *p, char *out, size_t len);

static void usage(void)
{
    fprintf(stderr,
            "usage: psl-dfs-decode --params <file> [--dump]\n"
            "       psl-dfs-decode --params <file> --in <ppm> "
            "[--left <ppm>] [--right <ppm>]\n"
            "                      [--eye left|right|both] "
            "[--meta-json <file>] [--quiet]\n"
            "       psl-dfs-decode --params <file> --meta-bin <file> "
            "[--u32]\n");
}

static void print_issues(const PslMeta *m, const char *tag)
{
    unsigned i;

    for (i = 0; i < m->n_issue; i++) {
        printf("psl-dfs-decode: %s issue [%s] %s\n", tag,
               psl_basis_name(m->issue[i].basis), m->issue[i].text);
    }
}

static void meta_json(FILE *fp, const char *eye, const PslDfsResult *r)
{
    unsigned i;

    fprintf(fp, "  \"%s\": {\"valid\": %s, \"zone_src\": \"%s\", "
            "\"crc_read\": %u, \"crc_calc\": %u, \"carrier\": "
            "{\"pixels\": %u, \"redundancy_err\": %u, \"ambiguous\": %u}, "
            "\"zones\": %u, \"samples\": %llu, \"clamped\": %u, "
            "\"issues\": [", eye, r->meta.valid ? "true" : "false",
            psl_dfs_zone_src_name(r->zone_src), r->meta.crc_read,
            r->meta.crc_calc, r->carrier.n_pixel, r->carrier.n_redundancy_err,
            r->carrier.n_ambiguous, r->n_zone,
            (unsigned long long)r->n_sample, r->n_clamped);
    for (i = 0; i < r->meta.n_issue; i++) {
        fprintf(fp, "%s{\"basis\": \"%s\", \"text\": \"%s\"}", i ? ", " : "",
                psl_basis_name(r->meta.issue[i].basis), r->meta.issue[i].text);
    }
    fprintf(fp, "]}");
}

static int do_meta_bin(const char *path, const PslDfsParams *p, unsigned width)
{
    uint32_t elem[PSL_DFS_N_ELEMS];
    unsigned char buf[PSL_DFS_N_ELEMS * 4];
    FILE *fp = fopen(path, "rb");
    size_t got;
    unsigned i, n;
    PslMeta m;

    if (!fp) {
        fprintf(stderr, "psl-dfs-decode: cannot open %s\n", path);
        return 1;
    }
    got = fread(buf, 1, width == 4 ? sizeof(buf) : sizeof(buf) / 2, fp);
    fclose(fp);
    n = (unsigned)(got / width);
    memset(elem, 0, sizeof(elem));
    for (i = 0; i < n && i < PSL_DFS_N_ELEMS; i++) {
        const unsigned char *b = buf + (size_t)i * width;

        elem[i] = width == 4
            ? (uint32_t)b[0] | ((uint32_t)b[1] << 8) |
              ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24)
            : (uint32_t)b[0] | ((uint32_t)b[1] << 8);
    }
    printf("psl-dfs-decode: %s: %zu bytes, %u u%u element(s)\n", path, got, n,
           width * 8);
    psl_dfs_meta_check(elem, n, p, &m);
    psl_dfs_meta_dump(&m, stdout);
    return m.valid ? 0 : 3;
}

int main(int argc, char **argv)
{
    const char *pfile = NULL, *in = NULL, *outl = NULL, *outr = NULL;
    const char *mjson = NULL, *eye = "both", *mbin = NULL;
    bool dump = false, quiet = false, mbin_u32 = false;
    PslDfsParams p;
    PslImage src = { 0, 0, NULL }, panel = { 0, 0, NULL };
    PslMeta prev;
    char err[800], miss[256];
    int i, rc = 0;
    bool meta_bad = false;

    memset(&prev, 0, sizeof(prev));
    for (i = 1; i < argc; i++) {
#define ARG(n, v) (!strcmp(argv[i], n) && i + 1 < argc ? (v = argv[++i], 1) : 0)
        if (ARG("--params", pfile) || ARG("--in", in) || ARG("--left", outl) ||
            ARG("--right", outr) || ARG("--meta-json", mjson) ||
            ARG("--eye", eye) || ARG("--meta-bin", mbin)) {
            continue;
        }
#undef ARG
        if (!strcmp(argv[i], "--dump")) {
            dump = true;
        } else if (!strcmp(argv[i], "--u32")) {
            mbin_u32 = true;
        } else if (!strcmp(argv[i], "--quiet")) {
            quiet = true;
        } else if (!strcmp(argv[i], "--check")) {
            dump = false;           /* kept for the older call sites */
        } else {
            usage();
            return 2;
        }
    }
    if (!pfile || (!dump && !in && !mbin)) {
        usage();
        return 2;
    }
    if (strcmp(eye, "both") && strcmp(eye, "left") && strcmp(eye, "right")) {
        usage();
        return 2;
    }
    if (!psl_dfs_params_load(&p, pfile, err, sizeof(err))) {
        fprintf(stderr, "psl-dfs-decode: %s\n", err);
        return 1;
    }
    if (psl_dfs_params_missing(&p, miss, sizeof(miss))) {
        fprintf(stderr, "psl-dfs-decode: unset: %s\n", miss);
        return 1;
    }
    if (dump) {
        psl_dfs_params_dump(&p, stdout);
        if (!in && !mbin) {
            return 0;
        }
    }
    if (mbin) {
        return do_meta_bin(mbin, &p, mbin_u32 ? 4 : 2);
    }

    {
        const char *why = "ok";

        if (!psl_img_read_ppm(&src, in, &why)) {
            fprintf(stderr, "psl-dfs-decode: cannot read %s (%s)\n", in, why);
            return 1;
        }
    }
    if (src.w != p.in_w || src.h != p.in_h) {
        printf("psl-dfs-decode: note: the frame is %ux%u, the parameters say "
               "%ux%u\n", src.w, src.h, p.in_w, p.in_h);
    }
    if (!psl_img_alloc(&panel, p.panel_w, p.panel_h)) {
        fprintf(stderr, "psl-dfs-decode: out of memory for the panel\n");
        psl_img_free(&src);
        return 1;
    }
    if (mjson) {
        FILE *fp = fopen(mjson, "w");

        if (fp) {
            fprintf(fp, "{\n");
            fclose(fp);
        }
    }
    for (i = 0; i < 2; i++) {
        bool right = i == 1;
        const char *name = right ? "right" : "left";
        const char *out = right ? outr : outl;
        PslDfsResult res;
        bool ok;

        if ((!strcmp(eye, "left") && right) ||
            (!strcmp(eye, "right") && !right)) {
            continue;
        }
        ok = psl_dfs_decode_eye(&src, &p, right, &prev, &panel, &res);
        printf("psl-dfs-decode: %s eye: %s zones=%s carrier=%u px "
               "(redundancy_err=%u ambiguous=%u) metadata=%s issues=%u "
               "zones_walked=%u samples=%llu clamped=%u\n", name,
               ok ? "ok" : "REFUSED", psl_dfs_zone_src_name(res.zone_src),
               res.carrier.n_pixel, res.carrier.n_redundancy_err,
               res.carrier.n_ambiguous, res.meta.valid ? "valid" : "invalid",
               res.meta.n_issue, res.n_zone,
               (unsigned long long)res.n_sample, res.n_clamped);
        if (!quiet) {
            print_issues(&res.meta, name);
        }
        if (!ok) {
            fprintf(stderr, "psl-dfs-decode: %s eye refused: %s\n", name,
                    res.why);
            rc = 1;
        }
        if (!res.meta.valid) {
            meta_bad = true;
        }
        if (mjson) {
            FILE *fp = fopen(mjson, "a");

            if (fp) {
                meta_json(fp, name, &res);
                fprintf(fp, "%s\n", right || strcmp(eye, "both") ? "\n}" : ",");
                fclose(fp);
            }
        }
        if (ok && out && !psl_img_write_ppm(&panel, out)) {
            fprintf(stderr, "psl-dfs-decode: cannot write %s\n", out);
            rc = 1;
        }
    }
    psl_img_free(&panel);
    psl_img_free(&src);
    return rc ? rc : (meta_bad ? 3 : 0);
}
