/* SPDX-License-Identifier: MIT */
/*
 * psl-dfs - image handling (binary PPM, the format the model dumps). The three
 * decoder layers are in psl-dfs-carrier.c, psl-dfs-meta.c and
 * psl-dfs-unfold.c; see psl-dfs.h for what each one may be written from.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "psl-dfs.h"

/* ------------------------------------------------------------------ image */

bool psl_img_alloc(PslImage *img, unsigned w, unsigned h)
{
    size_t n = (size_t)w * h * 3;

    img->w = w;
    img->h = h;
    img->px = (w && h) ? calloc(1, n) : NULL;
    return img->px != NULL;
}

void psl_img_free(PslImage *img)
{
    free(img->px);
    img->px = NULL;
    img->w = img->h = 0;
}

void psl_img_get(const PslImage *img, unsigned x, unsigned y, uint8_t rgb[3])
{
    if (!img->px || x >= img->w || y >= img->h) {
        rgb[0] = rgb[1] = rgb[2] = 0;
        return;
    }
    memcpy(rgb, img->px + ((size_t)y * img->w + x) * 3, 3);
}

void psl_img_set(PslImage *img, unsigned x, unsigned y, const uint8_t rgb[3])
{
    if (!img->px || x >= img->w || y >= img->h) {
        return;
    }
    memcpy(img->px + ((size_t)y * img->w + x) * 3, rgb, 3);
}

/* Binary PPM (P6), maxval 255: the same format the model dumps. */
bool psl_img_read_ppm(PslImage *img, const char *path, const char **why)
{
    FILE *fp = fopen(path, "rb");
    unsigned w = 0, h = 0, maxv = 0;
    int c;
    int field = 0;
    unsigned vals[3] = { 0, 0, 0 };

    *why = "ok";
    if (!fp) {
        *why = "open";
        return false;
    }
    if (fgetc(fp) != 'P' || fgetc(fp) != '6') {
        *why = "magic";
        fclose(fp);
        return false;
    }
    while (field < 3) {
        c = fgetc(fp);
        if (c == EOF) {
            *why = "header";
            fclose(fp);
            return false;
        }
        if (c == '#') {
            while (c != '\n' && c != EOF) {
                c = fgetc(fp);
            }
            continue;
        }
        if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
            continue;
        }
        if (c < '0' || c > '9') {
            *why = "header";
            fclose(fp);
            return false;
        }
        vals[field] = 0;
        while (c >= '0' && c <= '9') {
            vals[field] = vals[field] * 10 + (unsigned)(c - '0');
            c = fgetc(fp);
        }
        field++;
    }
    w = vals[0];
    h = vals[1];
    maxv = vals[2];
    if (!w || !h || maxv != 255 || w > 16384 || h > 16384) {
        *why = "geometry";
        fclose(fp);
        return false;
    }
    if (!psl_img_alloc(img, w, h)) {
        *why = "memory";
        fclose(fp);
        return false;
    }
    if (fread(img->px, 1, (size_t)w * h * 3, fp) != (size_t)w * h * 3) {
        *why = "short";
        psl_img_free(img);
        fclose(fp);
        return false;
    }
    fclose(fp);
    return true;
}

bool psl_img_write_ppm(const PslImage *img, const char *path)
{
    FILE *fp = fopen(path, "wb");
    bool ok;

    if (!fp) {
        return false;
    }
    fprintf(fp, "P6\n%u %u\n255\n", img->w, img->h);
    ok = fwrite(img->px, 1, (size_t)img->w * img->h * 3, fp) ==
         (size_t)img->w * img->h * 3;
    return fclose(fp) == 0 && ok;
}
