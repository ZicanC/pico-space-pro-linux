// SPDX-License-Identifier: BSL-1.0
#include "flat.h"

#include <math.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

#define NEAR 0.02 // m
#define STEP 16   // pixels between two exact places in a picture; in between they are interpolated
#define BAND 16   // rows a thread takes at a time
#define THREADS 4

static uint16_t lin[256]; // sRGB to linear light
static uint8_t enc[4096]; // and back
static pthread_once_t once = PTHREAD_ONCE_INIT;

static void
tables(void)
{
	for (int i = 0; i < 256; i++) {
		double v = i / 255.0;
		lin[i] = (uint16_t)lround(65535 * (v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4)));
	}
	for (int i = 0; i < 4096; i++) {
		double v = (i + 0.5) / 4096;
		enc[i] = (uint8_t)lround(255 * (v <= 0.0031308 ? v * 12.92 : 1.055 * pow(v, 1 / 2.4) - 0.055));
	}
	enc[0] = 0;
}

/*
 * Rows of pixels, shared between a few threads.
 */

typedef void rows_fn(const struct fl *f, const struct fl_rect *part, void *data);

static struct
{
	pthread_mutex_t lock;
	pthread_cond_t start, end;
	bool running;
	unsigned long turn;
	int working;
	rows_fn *fn;
	const struct fl *f;
	struct fl_rect area;
	void *data;
	atomic_int next;
} pool = {.lock = PTHREAD_MUTEX_INITIALIZER, .start = PTHREAD_COND_INITIALIZER, .end = PTHREAD_COND_INITIALIZER};

static void
bands(void)
{
	for (;;) {
		struct fl_rect part = pool.area;
		part.y0 = atomic_fetch_add(&pool.next, BAND);
		if (part.y0 >= pool.area.y1) {
			return;
		}
		part.y1 = part.y0 + BAND < pool.area.y1 ? part.y0 + BAND : pool.area.y1;
		pool.fn(pool.f, &part, pool.data);
	}
}

static void *
worker(void *arg)
{
	unsigned long done = 0;
	(void)arg;
	pthread_mutex_lock(&pool.lock);
	for (;;) {
		while (pool.turn == done) {
			pthread_cond_wait(&pool.start, &pool.lock);
		}
		done = pool.turn;
		pthread_mutex_unlock(&pool.lock);
		bands();
		pthread_mutex_lock(&pool.lock);
		if (--pool.working == 0) {
			pthread_cond_signal(&pool.end);
		}
	}
	return NULL;
}

static void
rows(const struct fl *f, struct fl_rect area, rows_fn *fn, void *data)
{
	static int threads;
	if (!pool.running) {
		pool.running = true;
		for (int i = 1; i < THREADS; i++) {
			pthread_t t;
			if (pthread_create(&t, NULL, worker, NULL) == 0) {
				pthread_detach(t);
				threads++;
			}
		}
	}
	if (threads == 0 || area.y1 - area.y0 <= BAND || (area.y1 - area.y0) * (area.x1 - area.x0) < 20000) {
		fn(f, &area, data);
		return;
	}
	pthread_mutex_lock(&pool.lock);
	pool.fn = fn;
	pool.f = f;
	pool.area = area;
	pool.data = data;
	atomic_store(&pool.next, area.y0);
	pool.working = threads;
	pool.turn++;
	pthread_cond_broadcast(&pool.start);
	pthread_mutex_unlock(&pool.lock);
	bands();
	pthread_mutex_lock(&pool.lock);
	while (pool.working > 0) {
		pthread_cond_wait(&pool.end, &pool.lock);
	}
	pthread_mutex_unlock(&pool.lock);
}

/*
 * Geometry.
 */

static double
dot(const double a[3], const double b[3])
{
	return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

static void
axes(const double q[4], double x[3], double y[3], double z[3])
{
	double a = q[0], b = q[1], c = q[2], d = q[3];
	x[0] = 1 - 2 * (b * b + c * c), x[1] = 2 * (a * b + c * d), x[2] = 2 * (a * c - b * d);
	y[0] = 2 * (a * b - c * d), y[1] = 1 - 2 * (a * a + c * c), y[2] = 2 * (b * c + a * d);
	z[0] = 2 * (a * c + b * d), z[1] = 2 * (b * c - a * d), z[2] = 1 - 2 * (a * a + b * b);
}

struct fl_rect
fl_union(struct fl_rect a, struct fl_rect b)
{
	if (a.x0 >= a.x1 || a.y0 >= a.y1) {
		return b;
	}
	if (b.x0 >= b.x1 || b.y0 >= b.y1) {
		return a;
	}
	return (struct fl_rect){a.x0 < b.x0 ? a.x0 : b.x0, a.y0 < b.y0 ? a.y0 : b.y0, a.x1 > b.x1 ? a.x1 : b.x1, a.y1 > b.y1 ? a.y1 : b.y1};
}

static struct fl_rect
both(struct fl_rect a, struct fl_rect b)
{
	return (struct fl_rect){a.x0 > b.x0 ? a.x0 : b.x0, a.y0 > b.y0 ? a.y0 : b.y0, a.x1 < b.x1 ? a.x1 : b.x1, a.y1 < b.y1 ? a.y1 : b.y1};
}

// The direction of a pixel, not a unit vector: d = v[0] + x * v[1] + y * v[2], where x, y count from the middle of the
// first pixel.
static void
rays(const struct fl *f, double v[3][3])
{
	for (int i = 0; i < 3; i++) {
		v[1][i] = f->right[i] / f->f;
		v[2][i] = -f->up[i] / f->f;
		v[0][i] = -f->back[i] + f->up[i] * f->eye.up + (0.5 - f->w / 2.0) * v[1][i] + 0.5 * v[2][i];
	}
}

void
fl_ray(const struct fl *f, double x, double y, double d[3])
{
	double v[3][3];
	rays(f, v);
	for (int i = 0; i < 3; i++) {
		d[i] = v[0][i] + (x - 0.5) * v[1][i] + (y - 0.5) * v[2][i];
	}
	double n = sqrt(dot(d, d));
	for (int i = 0; i < 3; i++) {
		d[i] /= n;
	}
}

bool
fl_point(const struct fl *f, const double p[3], double *x, double *y)
{
	const double d[3] = {p[0] - f->eye.p[0], p[1] - f->eye.p[1], p[2] - f->eye.p[2]};
	double z = -dot(d, f->back);
	if (z < NEAR) {
		return false;
	}
	*x = f->w / 2.0 + f->f * dot(d, f->right) / z;
	*y = f->f * (f->eye.up - dot(d, f->up) / z);
	return true;
}

// Where a part of the picture of a shape is seen, with a pixel around it.
static struct fl_rect
seen(const struct fl *f, const struct fl_quad *q, struct fl_rect part)
{
	struct fl_rect all = {0, 0, f->w, f->h};
	double ax[3], ay[3], az[3], x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
	axes(q->q, ax, ay, az);
	for (int k = 0; k < 4; k++) {
		double u = ((k & 1 ? part.x1 : part.x0) / (double)q->tw - 0.5) * q->w, v = (0.5 - (k & 2 ? part.y1 : part.y0) / (double)q->th) * q->h;
		double p[3], x, y;
		for (int i = 0; i < 3; i++) {
			p[i] = q->p[i] + u * ax[i] + v * ay[i];
		}
		if (!fl_point(f, p, &x, &y)) {
			return all; // it goes on behind the eye
		}
		x0 = fmin(x0, x), x1 = fmax(x1, x), y0 = fmin(y0, y), y1 = fmax(y1, y);
	}
	if (x1 < -1 || y1 < -1 || x0 > f->w + 1 || y0 > f->h + 1) {
		return (struct fl_rect){0};
	}
	return both(all, (struct fl_rect){(int)fmax(floor(x0) - 1, 0), (int)fmax(floor(y0) - 1, 0), (int)fmin(ceil(x1) + 1, f->w), (int)fmin(ceil(y1) + 1, f->h)});
}

// How far a step of one pixel in the view goes in the picture: along x to the right and downwards, the same along y
static void
steps(const struct fl_shape *s, double u, double v, double z, double by[4])
{
	for (int i = 0; i < 2; i++) {
		by[i] = (s->m[0][1 + i] - u * s->m[2][1 + i]) / z;
		by[2 + i] = (s->m[1][1 + i] - v * s->m[2][1 + i]) / z;
	}
}

// false: it is not in view
static bool
shape(const struct fl *f, const struct fl_quad *q, struct fl_shape *s)
{
	double ax[3], ay[3], az[3], v[3][3];
	*s = (struct fl_shape){.quad = *q, .serial = q->img->serial};
	double seen_of_it = 1 - fmin(fmax(q->fade, 0), 1);
	s->alpha = (uint32_t)lround(65536 * seen_of_it);
	s->light = (uint32_t)lround(65536 * seen_of_it * (1 - fmin(fmax(q->shade, 0), 1)));
	if (s->alpha == 0) {
		return false;
	}
	axes(q->q, ax, ay, az);
	const double e[3] = {f->eye.p[0] - q->p[0], f->eye.p[1] - q->p[1], f->eye.p[2] - q->p[2]};
	double k = dot(e, az); // the distance of the eye from the plane
	if (k <= 1e-6) {
		return false;
	}
	rays(f, v);
	double cu = dot(e, ax) / q->w + 0.5, cv = 0.5 - dot(e, ay) / q->h;
	for (int i = 0; i < 3; i++) {
		double z = -dot(v[i], az);
		s->m[2][i] = z;
		s->m[0][i] = q->tw * (cu * z + k / q->w * dot(v[i], ax));
		s->m[1][i] = q->th * (cv * z - k / q->h * dot(v[i], ay));
	}
	for (int i = 0; i < 4; i++) { // left, top, right, bottom
		const double *m = s->m[i & 1], size = i & 1 ? q->th : q->tw;
		double l[3];
		for (int j = 0; j < 3; j++) {
			l[j] = i < 2 ? m[j] : size * s->m[2][j] - m[j];
		}
		double g = hypot(l[1], l[2]);
		for (int j = 0; j < 3; j++) {
			s->side[i][j] = g > 1e-12 ? l[j] / g : j ? 0 : l[0] >= 0 ? 1e9 : -1e9;
		}
	}
	s->box = seen(f, q, (struct fl_rect){0, 0, q->tw, q->th});
	if (s->box.x0 >= s->box.x1 || s->box.y0 >= s->box.y1) {
		return false;
	}
	double much = 0;
	for (int i = 0; i < 5; i++) { // the middle and the corners
		double u = (i == 4 ? 0.5 : i & 1) * q->tw, w = (i == 4 ? 0.5 : i >> 1) * q->th, x, y, by[4], p[3];
		for (int j = 0; j < 3; j++) {
			p[j] = q->p[j] + (u / q->tw - 0.5) * q->w * ax[j] + (0.5 - w / q->th) * q->h * ay[j];
		}
		if (fl_point(f, p, &x, &y)) {
			steps(s, u, w, s->m[2][0] + (x - 0.5) * s->m[2][1] + (y - 0.5) * s->m[2][2], by);
			much = fmax(much, fmax(hypot(by[0], by[2]), hypot(by[1], by[3])));
		}
	}
	s->fine = much > 2.6 ? 3 : much > 1.3 ? 2 : 1;
	return true;
}

/*
 * Pixels.
 */

static inline uint32_t
pack(uint32_t r, uint32_t g, uint32_t b)
{
	return 0xff000000u | (uint32_t)enc[r >> 4] << 16 | (uint32_t)enc[g >> 4] << 8 | enc[b >> 4];
}

// r, g, b: light, 0 ... 65535, multiplied with a already
static inline uint32_t
over(uint32_t d, uint32_t r, uint32_t g, uint32_t b, uint32_t a)
{
	if (a < 255) {
		uint32_t k = (255 - a) * 257;
		r += (uint32_t)(((uint64_t)lin[d >> 16 & 255] * k) >> 16);
		g += (uint32_t)(((uint64_t)lin[d >> 8 & 255] * k) >> 16);
		b += (uint32_t)(((uint64_t)lin[d & 255] * k) >> 16);
		r = r > 65535 ? 65535 : r;
		g = g > 65535 ? 65535 : g;
		b = b > 65535 ? 65535 : b;
	}
	return pack(r, g, b);
}

struct light
{
	uint32_t r, g, b, a;
};

// The colour as this shape shows it.
static inline struct light
shown(const struct fl_shape *s, struct light c)
{
	return (struct light){(uint32_t)((uint64_t)c.r * s->light >> 16), (uint32_t)((uint64_t)c.g * s->light >> 16),
	                      (uint32_t)((uint64_t)c.b * s->light >> 16), (c.a * s->alpha + 32768) >> 16};
}

// u, v: place in the picture, 16 bits behind the point
static inline struct light
sample(const uint32_t *px, size_t stride, int32_t u, int32_t v)
{
	const uint32_t *t = px + (size_t)(v >> 16) * stride + (u >> 16);
	uint32_t p = t[0], q = t[1], s = t[stride], w = t[stride + 1];
	uint32_t fx = (uint32_t)u >> 8 & 255, fy = (uint32_t)v >> 8 & 255;
	uint32_t c = fx * fy, k1 = (fx << 8) - c, k2 = (fy << 8) - c, k0 = 65536 - (fx << 8) - k2;
	return (struct light){
	    .r = (lin[p >> 16 & 255] * k0 + lin[q >> 16 & 255] * k1 + lin[s >> 16 & 255] * k2 + lin[w >> 16 & 255] * c) >> 16,
	    .g = (lin[p >> 8 & 255] * k0 + lin[q >> 8 & 255] * k1 + lin[s >> 8 & 255] * k2 + lin[w >> 8 & 255] * c) >> 16,
	    .b = (lin[p & 255] * k0 + lin[q & 255] * k1 + lin[s & 255] * k2 + lin[w & 255] * c) >> 16,
	    .a = ((p >> 24) * k0 + (q >> 24) * k1 + (s >> 24) * k2 + (w >> 24) * c + 32768) >> 16,
	};
}

static inline int32_t
fixed(double v, int size) // the middle of the first pixel is at 0.5; one that is outside is not read
{
	v = 65536 * (v - 0.5) + 128; // sample() looks at 8 bits behind the point: this rounds them
	double most = (size - 1) * 65536.0 - 1;
	return (int32_t)(v < 0 ? 0 : v > most ? most : v);
}

// The picture around (u, v), as much of it as a pixel of the view covers
static struct light
mean(const struct fl_shape *s, double u, double v, const double by[4])
{
	const uint32_t *px = s->quad.img->px;
	const size_t stride = (size_t)s->quad.img->w;
	const uint32_t fine = (uint32_t)s->fine, count = fine * fine;
	struct light sum = {0};
	for (uint32_t i = 0; i < count; i++) {
		double x = (i % fine + 0.5) / fine - 0.5, y = (i / fine + 0.5) / fine - 0.5;
		struct light c = sample(px, stride, fixed(u + x * by[0] + y * by[1], s->quad.tw), fixed(v + x * by[2] + y * by[3], s->quad.th));
		sum.r += c.r, sum.g += c.g, sum.b += c.b, sum.a += c.a;
	}
	return (struct light){sum.r / count, sum.g / count, sum.b / count, (sum.a + count / 2) / count};
}

/*
 * Pixels x0 ... x1 of a row, as far as they are in from ... to. The places in the picture are exact at some pixels and
 * interpolated between them; which ones does not depend on from and to, so that a part of the view that is drawn again
 * comes out as before.
 */
static void
inner(uint32_t *d, const struct fl_shape *s, int x0, int x1, int from, int to, const double at[3])
{
	const uint32_t *px = s->quad.img->px;
	const size_t stride = (size_t)s->quad.img->w;
	const int tw = s->quad.tw, th = s->quad.th;
	const bool plain = s->alpha == 65536 && s->light == 65536;
	double z = at[2] + x0 * s->m[2][1], u = (at[0] + x0 * s->m[0][1]) / z, v = (at[1] + x0 * s->m[1][1]) / z;
	for (int x = x0; x <= x1 && x <= to;) {
		int n = x1 - x < STEP ? x1 - x : STEP;
		double u1 = u, v1 = v, by[4];
		if (s->fine > 1) {
			steps(s, u, v, z, by);
		}
		for (; n > 0; n /= 2) {
			double z1 = at[2] + (x + n) * s->m[2][1];
			u1 = (at[0] + (x + n) * s->m[0][1]) / z1, v1 = (at[1] + (x + n) * s->m[1][1]) / z1;
			// how far a straight line is from the true way between them, in pixels of the picture
			if (n < 3 || (fabs(u1 - u) + fabs(v1 - v)) * fabs(z1 - z) / (z1 + z) < 0.5) {
				z = z1;
				break;
			}
		}
		int k = from > x ? from - x : 0, end = n == 0 ? 0 : n - 1;
		end = end > to - x ? to - x : end;
		if (k <= end && s->fine == 1) {
			int32_t fu = fixed(u, tw), fv = fixed(v, th), su = n ? (fixed(u1, tw) - fu) / n : 0, sv = n ? (fixed(v1, th) - fv) / n : 0;
			for (fu += k * su, fv += k * sv; k <= end; k++, fu += su, fv += sv) {
				const uint32_t *t = px + (size_t)(fv >> 16) * stride + (fu >> 16);
				uint32_t p = t[0];
				if (plain && p == t[1] && p == t[stride] && p == t[stride + 1]) {
					if (p >> 24 == 255) {
						d[x + k] = p;
					} else if (p) {
						d[x + k] = over(d[x + k], lin[p >> 16 & 255], lin[p >> 8 & 255], lin[p & 255], p >> 24);
					}
					continue;
				}
				struct light c = sample(px, stride, fu, fv);
				c = plain ? c : shown(s, c);
				d[x + k] = over(d[x + k], c.r, c.g, c.b, c.a);
			}
		}
		for (; k <= end && s->fine > 1; k++) {
			struct light c = shown(s, mean(s, n ? u + (u1 - u) * k / n : u, n ? v + (v1 - v) * k / n : v, by));
			d[x + k] = over(d[x + k], c.r, c.g, c.b, c.a);
		}
		x += n ? n : 1;
		u = u1;
		v = v1;
	}
}

// Where a + b * x >= 0
static void
clip(double a, double b, double *lo, double *hi)
{
	if (b > 0) {
		*lo = fmax(*lo, -a / b);
	} else if (b < 0) {
		*hi = fmin(*hi, -a / b);
	} else if (a < 0) {
		*hi = *lo - 1;
	}
}

// A pixel that an edge goes through
static void
edge(uint32_t *d, const struct fl_shape *s, int x, const double at[3], const double side[4])
{
	double cover = 256, z = at[2] + x * s->m[2][1], u = (at[0] + x * s->m[0][1]) / z, v = (at[1] + x * s->m[1][1]) / z, by[4];
	for (int i = 0; i < 4; i++) {
		cover *= fmin(fmax(0.5 + side[i] + x * s->side[i][1], 0), 1);
	}
	steps(s, u, v, z, by);
	struct light c = shown(s, mean(s, u, v, by));
	uint32_t k = (uint32_t)lround(cover);
	d[x] = over(d[x], c.r * k >> 8, c.g * k >> 8, c.b * k >> 8, (c.a * k + 128) >> 8);
}

static void
shape_rows(const struct fl *f, const struct fl_shape *s, const struct fl_rect *part)
{
	struct fl_rect r = both(*part, s->box);
	for (int y = r.y0; y < r.y1 && r.x0 < r.x1; y++) {
		uint32_t *d = f->px + (size_t)y * (size_t)f->w;
		double at[3], side[4], lo = s->box.x0, hi = s->box.x1 - 1;
		for (int i = 0; i < 3; i++) {
			at[i] = s->m[i][0] + y * s->m[i][2];
		}
		clip(at[2] - 1e-6, s->m[2][1], &lo, &hi);
		double in = lo, out = hi;
		for (int i = 0; i < 4; i++) {
			side[i] = s->side[i][0] + y * s->side[i][2];
			clip(side[i] + 0.5, s->side[i][1], &lo, &hi);
			clip(side[i] - 0.5, s->side[i][1], &in, &out);
		}
		if (lo > hi) {
			continue;
		}
		int x0 = (int)ceil(lo), x1 = (int)floor(hi), i0 = x1 + 1, i1 = x1; // i0 ... i1: whole pixels
		if (in <= out && ceil(in) <= floor(out)) {
			i0 = (int)ceil(in), i1 = (int)floor(out);
		}
		for (int x = x0 > r.x0 ? x0 : r.x0; x < i0 && x < r.x1; x++) {
			edge(d, s, x, at, side);
		}
		if (i0 <= i1) {
			inner(d, s, i0, i1, r.x0, r.x1 - 1, at);
		}
		for (int x = i1 + 1 > r.x0 ? i1 + 1 : r.x0; x <= x1 && x < r.x1; x++) {
			edge(d, s, x, at, side);
		}
	}
}

static void
picture_rows(const struct fl *f, const struct fl_rect *part, void *data)
{
	(void)data;
	for (int y = part->y0; y < part->y1; y++) {
		size_t at = (size_t)y * (size_t)f->w + (size_t)part->x0;
		memcpy(f->px + at, f->room + at, (size_t)(part->x1 - part->x0) * 4);
	}
	for (int i = 0; i < f->nshapes; i++) {
		shape_rows(f, &f->shapes[i], part);
	}
}

/*
 * The room: a plain one, with a line for every metre.
 */

static const double low[3] = {-2.6, 0, -3.6}, high[3] = {2.6, 2.7, 1.6};

static void
room_rows(const struct fl *f, const struct fl_rect *part, void *data)
{
	static const double shades[3][2][3] = {
	    {{0.560, 0.590, 0.560}, {0.520, 0.555, 0.530}}, // left, right
	    {{0.420, 0.385, 0.340}, {0.700, 0.715, 0.690}}, // floor, ceiling
	    {{0.610, 0.640, 0.610}, {0.500, 0.530, 0.510}}, // in front, behind
	};
	double v[3][3];
	(void)data;
	rays(f, v);
	for (int y = part->y0; y < part->y1; y++) {
		uint32_t *d = f->room + (size_t)y * (size_t)f->w;
		for (int x = part->x0; x < part->x1; x++) {
			double r[3], best = 1e9;
			int face = 0;
			for (int i = 0; i < 3; i++) {
				r[i] = v[0][i] + x * v[1][i] + y * v[2][i];
				double t = fabs(r[i]) < 1e-9 ? 1e9 : ((r[i] > 0 ? high[i] : low[i]) - f->eye.p[i]) / r[i];
				if (t < best) {
					best = t;
					face = i;
				}
			}
			best = fmax(best, 0);
			const double *c = shades[face][r[face] > 0];
			double line = 1, k = 1, wide = best / f->f; // metres per pixel
			for (int i = 0; i < 3; i++) {
				if (i != face) {
					double p = f->eye.p[i] + best * r[i], to = fabs(p - round(p)), edge = fmin(p - low[i], high[i] - p);
					line = fmin(line, to / fmax(wide * 1.5, 0.006));
					k *= 0.86 + 0.14 * fmin(fmax(edge, 0) / 0.7, 1); // darker in the corners
				}
			}
			k *= 0.90 + 0.10 * fmin(line, 1);
			d[x] = 0xff000000u | (uint32_t)(255 * c[0] * k) << 16 | (uint32_t)(255 * c[1] * k) << 8 | (uint32_t)(255 * c[2] * k);
		}
	}
}

/*
 * The view.
 */

bool
fl_size(struct fl *f, int w, int h)
{
	pthread_once(&once, tables);
	if (f->px && f->w == w && f->h == h) {
		return true;
	}
	uint32_t *px = w > 0 && h > 0 ? malloc((size_t)w * (size_t)h * 4) : NULL, *room = px ? malloc((size_t)w * (size_t)h * 4) : NULL;
	if (!room) {
		free(px);
		return false;
	}
	free(f->px);
	free(f->room);
	f->px = px;
	f->room = room;
	f->w = w;
	f->h = h;
	struct fl_eye eye = f->eye;
	f->eye.up = f->eye.down = 0;
	if (eye.up + eye.down > 0) {
		fl_look(f, &eye);
	}
	f->all = true;
	return true;
}

void
fl_look(struct fl *f, const struct fl_eye *eye)
{
	if (!memcmp(&f->eye, eye, sizeof(*eye)) && f->f > 0) {
		return;
	}
	f->eye = *eye;
	if (!f->px) {
		return;
	}
	f->f = f->h / (eye->up + eye->down);
	axes(eye->q, f->right, f->up, f->back);
	rows(f, (struct fl_rect){0, 0, f->w, f->h}, room_rows, NULL);
	f->all = true;
}

struct fl_rect
fl_frame(struct fl *f, const struct fl_quad *quads, int n)
{
	static struct fl_shape now[FL_MAX_QUADS];
	struct fl_rect all = {0, 0, f->w, f->h}, change = {0};
	int count = 0;
	for (int i = 0; i < n && count < FL_MAX_QUADS; i++) {
		const struct fl_quad *q = &quads[i];
		if (q->img && q->img->px && q->tw > 1 && q->th > 1 && q->tw <= q->img->w && q->th <= q->img->h && shape(f, q, &now[count])) {
			count++;
		}
	}
	for (int i = 0; i < count || i < f->nshapes; i++) {
		const struct fl_shape *a = i < f->nshapes ? &f->shapes[i] : NULL, *b = i < count ? &now[i] : NULL;
		bool same = a && b && a->quad.img == b->quad.img && a->quad.tw == b->quad.tw && a->quad.th == b->quad.th && a->alpha == b->alpha &&
		            a->light == b->light && !memcmp(a->m, b->m, sizeof(a->m));
		if (same && a->serial == b->serial) {
			continue;
		}
		if (same) {
			struct fl_rect r = b->quad.img->change;
			// A pixel of the picture reaches as far as the next one.
			r = both((struct fl_rect){r.x0 - 1, r.y0 - 1, r.x1 + 1, r.y1 + 1}, (struct fl_rect){0, 0, b->quad.tw, b->quad.th});
			if (r.x0 < r.x1 && r.y0 < r.y1) {
				change = fl_union(change, seen(f, &b->quad, r));
			}
		} else {
			change = fl_union(change, fl_union(a ? a->box : (struct fl_rect){0}, b ? b->box : (struct fl_rect){0}));
		}
	}
	memcpy(f->shapes, now, sizeof(now[0]) * (size_t)count);
	f->nshapes = count;
	for (int i = 0; i < count; i++) {
		now[i].quad.img->change = (struct fl_rect){0};
	}
	change = f->all ? all : both(change, all);
	f->all = false;
	if (change.x0 < change.x1 && change.y0 < change.y1) {
		rows(f, change, picture_rows, NULL);
		return change;
	}
	return (struct fl_rect){0};
}

void
fl_free(struct fl *f)
{
	free(f->px);
	free(f->room);
	*f = (struct fl){0};
}
