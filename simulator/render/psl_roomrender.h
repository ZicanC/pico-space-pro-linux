/* psl_roomrender.h - deterministic software renderer for the virtual room.
 *
 * Casts one ray per pixel against the room's planes (floor, ceiling, walls) and boxes
 * (furniture, objects) and writes 8-bit RGB. Used by the camera renderer (psl-camrender) and
 * by the room application. Single header, C99; define PSL_ROOMRENDER_IMPLEMENTATION once.
 *
 * Deterministic by construction: only + - * / and comparisons on doubles, no libm, no
 * fused multiply-add (contraction is switched off for the implementation), integer colour
 * arithmetic. The same inputs give the same bytes with any compiler and optimisation level.
 *
 * Frames: the room frame of docs/simulator/conventions.md. A camera pose is the pose of an
 * OpenXR-style frame (+X right, +Y up, -Z forward) in the room. Pixel (i, j) has its centre
 * at (i + 0.5, j + 0.5), row 0 is the top row.
 */
#ifndef PSL_ROOMRENDER_H
#define PSL_ROOMRENDER_H

#include <stdint.h>

#define PSL_RR_MAX_PLANES 16
#define PSL_RR_MAX_BOXES 64

enum psl_rr_pattern {
    PSL_RR_FLAT = 0,
    PSL_RR_CHECKER = 1,     /* floor: 0.5 m squares */
    PSL_RR_STRIPES = 2,     /* walls: a dark stripe every metre and a skirting band */
};

struct psl_rr_plane {
    double center[3], normal[3], u[3], v[3], half[2];
    uint8_t color[3];
    int pattern;
};

/* State of a box that changes how it is drawn (the room application's feedback). */
enum { PSL_RR_NORMAL = 0, PSL_RR_GAZED = 1, PSL_RR_HELD = 2 };

struct psl_rr_box {
    double center[3], half[3], q[4];
    uint8_t color[3];
    int state;
    int is_object;
};

struct psl_rr_scene {
    struct psl_rr_plane planes[PSL_RR_MAX_PLANES];
    int n_planes;
    struct psl_rr_box boxes[PSL_RR_MAX_BOXES];
    int n_boxes;
};

/* View: pose of the camera frame in the room and the tangents of the four frustum edges
 * (left and down are negative for a centred view). */
struct psl_rr_view {
    double p[3], q[4];
    double tan_left, tan_right, tan_up, tan_down;
    int w, h;
};

/* A pinhole camera (fx, fy, cx, cy in pixels, image origin top left) as a view. */
void psl_rr_view_from_intrinsics(struct psl_rr_view *v, int w, int h, double fx, double fy, double cx, double cy);

void psl_rr_add_plane(struct psl_rr_scene *s, const double center[3], const double normal[3], const double u[3],
                      const double extent[2], const uint8_t color[3], int pattern);
/* Returns the index of the box. */
int psl_rr_add_box(struct psl_rr_scene *s, const double center[3], const double size[3], const double q[4],
                   const uint8_t color[3], int is_object);

/* rgb: w * h * 3 bytes. Pixels that hit nothing are black. */
void psl_rr_render(const struct psl_rr_scene *s, const struct psl_rr_view *v, uint8_t *rgb);

/* Pixel coordinates of a room point (continuous; the pixel is floor() of each). Returns 0
 * when the point is behind the camera. */
int psl_rr_project(const struct psl_rr_view *v, const double point[3], double out_xy[2]);

#ifdef PSL_ROOMRENDER_IMPLEMENTATION
#include <string.h>

#if defined(__clang__)
#pragma clang fp contract(off)
#elif defined(__GNUC__)
#pragma GCC push_options
#pragma GCC optimize("fp-contract=off")
#endif

static void psl_rr_rot(const double q[4], const double v[3], double out[3], int inverse)
{
    const double s = inverse ? -1.0 : 1.0, u[3] = { s * q[0], s * q[1], s * q[2] }, w = q[3];
    const double c1[3] = { u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0] };
    const double c2[3] = { u[1] * c1[2] - u[2] * c1[1], u[2] * c1[0] - u[0] * c1[2], u[0] * c1[1] - u[1] * c1[0] };
    for (int i = 0; i < 3; i++)
        out[i] = v[i] + 2.0 * (w * c1[i] + c2[i]);
}

void psl_rr_view_from_intrinsics(struct psl_rr_view *v, int w, int h, double fx, double fy, double cx, double cy)
{
    v->w = w;
    v->h = h;
    v->tan_left = -cx / fx;
    v->tan_right = ((double)w - cx) / fx;
    v->tan_up = cy / fy;
    v->tan_down = -((double)h - cy) / fy;
}

void psl_rr_add_plane(struct psl_rr_scene *s, const double center[3], const double normal[3], const double u[3],
                      const double extent[2], const uint8_t color[3], int pattern)
{
    if (s->n_planes >= PSL_RR_MAX_PLANES)
        return;
    struct psl_rr_plane *p = &s->planes[s->n_planes++];
    memcpy(p->center, center, sizeof p->center);
    memcpy(p->normal, normal, sizeof p->normal);
    memcpy(p->u, u, sizeof p->u);
    p->v[0] = normal[1] * u[2] - normal[2] * u[1];
    p->v[1] = normal[2] * u[0] - normal[0] * u[2];
    p->v[2] = normal[0] * u[1] - normal[1] * u[0];
    p->half[0] = extent[0] / 2.0;
    p->half[1] = extent[1] / 2.0;
    memcpy(p->color, color, 3);
    p->pattern = pattern;
}

int psl_rr_add_box(struct psl_rr_scene *s, const double center[3], const double size[3], const double q[4],
                   const uint8_t color[3], int is_object)
{
    if (s->n_boxes >= PSL_RR_MAX_BOXES)
        return -1;
    struct psl_rr_box *b = &s->boxes[s->n_boxes];
    memcpy(b->center, center, sizeof b->center);
    for (int i = 0; i < 3; i++)
        b->half[i] = size[i] / 2.0;
    memcpy(b->q, q, sizeof b->q);
    memcpy(b->color, color, 3);
    b->state = PSL_RR_NORMAL;
    b->is_object = is_object;
    return s->n_boxes++;
}

static long psl_rr_floor(double x)
{
    long i = (long)x;
    return (double)i > x ? i - 1 : i;
}

static void psl_rr_shade(uint8_t *out, const uint8_t c[3], int k)   /* k / 256 */
{
    for (int i = 0; i < 3; i++)
        out[i] = (uint8_t)((c[i] * k) >> 8);
}

void psl_rr_render(const struct psl_rr_scene *s, const struct psl_rr_view *v, uint8_t *rgb)
{
    /* Rays in every box's own frame share the origin; precompute it. */
    double bo[PSL_RR_MAX_BOXES][3];
    for (int b = 0; b < s->n_boxes; b++) {
        const double rel[3] = { v->p[0] - s->boxes[b].center[0], v->p[1] - s->boxes[b].center[1],
                                v->p[2] - s->boxes[b].center[2] };
        psl_rr_rot(s->boxes[b].q, rel, bo[b], 1);
    }
    for (int j = 0; j < v->h; j++) {
        for (int i = 0; i < v->w; i++) {
            uint8_t *px = rgb + 3 * ((long)j * v->w + i);
            const double cam[3] = { v->tan_left + ((double)i + 0.5) / (double)v->w * (v->tan_right - v->tan_left),
                                    v->tan_up + ((double)j + 0.5) / (double)v->h * (v->tan_down - v->tan_up), -1.0 };
            double d[3];
            psl_rr_rot(v->q, cam, d, 0);
            double best = 1e30;
            px[0] = px[1] = px[2] = 0;

            for (int k = 0; k < s->n_planes; k++) {
                const struct psl_rr_plane *p = &s->planes[k];
                const double denom = d[0] * p->normal[0] + d[1] * p->normal[1] + d[2] * p->normal[2];
                if (denom >= -1e-12)
                    continue;                   /* parallel, or seen from behind */
                const double rel[3] = { p->center[0] - v->p[0], p->center[1] - v->p[1], p->center[2] - v->p[2] };
                const double t = (rel[0] * p->normal[0] + rel[1] * p->normal[1] + rel[2] * p->normal[2]) / denom;
                if (t <= 1e-9 || t >= best)
                    continue;
                const double h[3] = { v->p[0] + t * d[0] - p->center[0], v->p[1] + t * d[1] - p->center[1],
                                      v->p[2] + t * d[2] - p->center[2] };
                const double a = h[0] * p->u[0] + h[1] * p->u[1] + h[2] * p->u[2];
                const double c = h[0] * p->v[0] + h[1] * p->v[1] + h[2] * p->v[2];
                if (a < -p->half[0] || a > p->half[0] || c < -p->half[1] || c > p->half[1])
                    continue;
                best = t;
                int k256 = 256;
                if (p->pattern == PSL_RR_CHECKER) {
                    if ((psl_rr_floor((a + p->half[0]) * 2.0) + psl_rr_floor((c + p->half[1]) * 2.0)) & 1)
                        k256 = 176;
                } else if (p->pattern == PSL_RR_STRIPES) {
                    const double along = a + p->half[0], up = c + p->half[1];
                    if (up < 0.10)
                        k256 = 96;              /* skirting */
                    else if (along - (double)psl_rr_floor(along) < 0.04)
                        k256 = 200;             /* a stripe every metre */
                }
                psl_rr_shade(px, p->color, k256);
            }

            for (int b = 0; b < s->n_boxes; b++) {
                const struct psl_rr_box *x = &s->boxes[b];
                double ld[3];
                psl_rr_rot(x->q, d, ld, 1);
                double tmin = 1e-9, tmax = best;
                int axis = -1, hit = 1;
                for (int a = 0; a < 3 && hit; a++) {
                    if (ld[a] > -1e-12 && ld[a] < 1e-12) {
                        hit = bo[b][a] >= -x->half[a] && bo[b][a] <= x->half[a];
                        continue;
                    }
                    double t1 = (-x->half[a] - bo[b][a]) / ld[a], t2 = (x->half[a] - bo[b][a]) / ld[a];
                    if (t1 > t2) {
                        const double t = t1;
                        t1 = t2;
                        t2 = t;
                    }
                    if (t1 > tmin) {
                        tmin = t1;
                        axis = a;
                    }
                    if (t2 < tmax)
                        tmax = t2;
                    hit = tmin <= tmax;
                }
                if (!hit || axis < 0)
                    continue;                   /* missed, or the camera is inside the box */
                best = tmin;
                /* Face shading: top brightest, the two side pairs darker, bottom darkest. */
                const double side = bo[b][axis] + tmin * ld[axis];
                int k256 = axis == 1 ? (side > 0 ? 256 : 112) : axis == 0 ? 200 : 160;
                uint8_t c[3] = { x->color[0], x->color[1], x->color[2] };
                if (x->state == PSL_RR_HELD) {  /* held: the complementary colour */
                    c[0] = (uint8_t)(255 - c[0]);
                    c[1] = (uint8_t)(255 - c[1]);
                    c[2] = (uint8_t)(255 - c[2]);
                } else if (x->state == PSL_RR_GAZED) {
                    /* gazed: a white frame around every face, 15 % of the smaller face edge wide */
                    const int a1 = (axis + 1) % 3, a2 = (axis + 2) % 3;
                    const double h1 = bo[b][a1] + tmin * ld[a1], h2 = bo[b][a2] + tmin * ld[a2];
                    const double m = (x->half[a1] < x->half[a2] ? x->half[a1] : x->half[a2]) * 0.3;
                    if (h1 < -x->half[a1] + m || h1 > x->half[a1] - m || h2 < -x->half[a2] + m || h2 > x->half[a2] - m)
                        c[0] = c[1] = c[2] = 255;
                }
                psl_rr_shade(px, c, k256);
            }
        }
    }
}

int psl_rr_project(const struct psl_rr_view *v, const double point[3], double out_xy[2])
{
    const double rel[3] = { point[0] - v->p[0], point[1] - v->p[1], point[2] - v->p[2] };
    double c[3];
    psl_rr_rot(v->q, rel, c, 1);
    if (c[2] >= -1e-9)
        return 0;
    const double x = c[0] / -c[2], y = c[1] / -c[2];
    out_xy[0] = (x - v->tan_left) / (v->tan_right - v->tan_left) * (double)v->w;
    out_xy[1] = (y - v->tan_up) / (v->tan_down - v->tan_up) * (double)v->h;
    return 1;
}

#if !defined(__clang__) && defined(__GNUC__)
#pragma GCC pop_options
#endif
#endif /* PSL_ROOMRENDER_IMPLEMENTATION */
#endif /* PSL_ROOMRENDER_H */
