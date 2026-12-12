/* psl-camrender - render camera frames of the virtual room from a job file.
 *
 * usage: psl-camrender <job-file> <output-dir>
 *
 * The job is written by `psl-sim camera` (simulator/psl_sim/camera.py); plain text, one
 * record per line, numbers in C hexadecimal floating point (%a) so nothing is lost:
 *
 *   plane <pattern> <r> <g> <b>  <center x y z> <normal x y z> <u x y z> <extent a b>
 *   box <object 0|1> <r> <g> <b>  <center x y z> <size x y z> <q x y z w>
 *   frame <file.ppm> <w> <h> <fx> <fy> <cx> <cy>  <camera pose in the room: p x y z, q x y z w>
 *         <n>  then n times: <box index> <center x y z> <q x y z w>      (boxes that have moved)
 *
 * Every frame line produces one binary PPM (P6). The same job gives the same bytes.
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PSL_ROOMRENDER_IMPLEMENTATION
#include "psl_roomrender.h"

static void die(const char *what, long line)
{
    fprintf(stderr, "psl-camrender: %s (job line %ld)\n", what, line);
    exit(1);
}

static void doubles(char **p, double *out, int n, long line)
{
    for (int i = 0; i < n; i++) {
        char *end;
        out[i] = strtod(*p, &end);
        if (end == *p)
            die("number expected", line);
        *p = end;
    }
}

int main(int argc, char **argv)
{
    if (argc != 3) {
        fprintf(stderr, "usage: psl-camrender <job-file> <output-dir>\n");
        return 2;
    }
    FILE *job = fopen(argv[1], "r");
    if (!job) {
        fprintf(stderr, "psl-camrender: %s: %s\n", argv[1], strerror(errno));
        return 1;
    }
    static struct psl_rr_scene scene, moved;
    static char line[8192];
    uint8_t *rgb = NULL;
    size_t cap = 0;
    long n = 0, frames = 0;
    while (fgets(line, sizeof line, job)) {
        n++;
        char *p = line;
        if (!strncmp(p, "plane ", 6)) {
            p += 6;
            double v[15];
            doubles(&p, v, 15, n);
            const uint8_t color[3] = { (uint8_t)v[1], (uint8_t)v[2], (uint8_t)v[3] };
            if (scene.n_planes == PSL_RR_MAX_PLANES)
                die("too many planes", n);
            psl_rr_add_plane(&scene, v + 4, v + 7, v + 10, v + 13, color, (int)v[0]);
        } else if (!strncmp(p, "box ", 4)) {
            p += 4;
            double v[14];
            doubles(&p, v, 14, n);
            const uint8_t color[3] = { (uint8_t)v[1], (uint8_t)v[2], (uint8_t)v[3] };
            if (psl_rr_add_box(&scene, v + 4, v + 7, v + 10, color, (int)v[0]) < 0)
                die("too many boxes", n);
        } else if (!strncmp(p, "frame ", 6)) {
            p += 6;
            char name[256];
            int used = 0;
            if (sscanf(p, "%255s%n", name, &used) != 1 || strchr(name, '/'))
                die("bad image name", n);
            p += used;
            double v[14];
            doubles(&p, v, 14, n);
            struct psl_rr_view view;
            const int w = (int)v[0], h = (int)v[1];
            if (w < 1 || h < 1 || w > 8192 || h > 8192)
                die("bad image size", n);
            psl_rr_view_from_intrinsics(&view, w, h, v[2], v[3], v[4], v[5]);
            memcpy(view.p, v + 6, sizeof view.p);
            memcpy(view.q, v + 9, sizeof view.q);
            moved = scene;
            const long count = (long)v[13];
            for (long k = 0; k < count; k++) {
                double m[8];
                doubles(&p, m, 8, n);
                const long idx = (long)m[0];
                if (idx < 0 || idx >= moved.n_boxes)
                    die("bad box index", n);
                memcpy(moved.boxes[idx].center, m + 1, sizeof moved.boxes[idx].center);
                memcpy(moved.boxes[idx].q, m + 4, sizeof moved.boxes[idx].q);
            }
            if ((size_t)w * (size_t)h * 3 > cap) {
                cap = (size_t)w * (size_t)h * 3;
                rgb = realloc(rgb, cap);
                if (!rgb)
                    die("out of memory", n);
            }
            psl_rr_render(&moved, &view, rgb);
            char path[1200];
            snprintf(path, sizeof path, "%s/%s", argv[2], name);
            FILE *out = fopen(path, "wb");
            if (!out || fprintf(out, "P6\n%d %d\n255\n", w, h) < 0 ||
                fwrite(rgb, 1, (size_t)w * (size_t)h * 3, out) != (size_t)w * (size_t)h * 3 || fclose(out) != 0) {
                fprintf(stderr, "psl-camrender: cannot write %s: %s\n", path, strerror(errno));
                return 1;
            }
            frames++;
        } else if (line[0] != '\n' && line[0] != '#') {
            die("unknown record", n);
        }
    }
    fclose(job);
    free(rgb);
    printf("psl-camrender: %ld frames\n", frames);
    return 0;
}
