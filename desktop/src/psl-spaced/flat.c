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
	pthread_mutex_t mine; // held while the rows of one picture are drawn
	pthread_mutex_t lock;
	pthread_cond_t start, end;
	bool running;
	int threads;
	unsigned long turn;
	int working;
	rows_fn *fn;
	const struct fl *f;
	struct fl_rect area;
	void *data;
	atomic_int next;
} pool = {.mine = PTHREAD_MUTEX_INITIALIZER,
          .lock = PTHREAD_MUTEX_INITIALIZER,
          .start = PTHREAD_COND_INITIALIZER,
          .end = PTHREAD_COND_INITIALIZER};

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
	bool few = area.y1 - area.y0 <= BAND || (area.y1 - area.y0) * (area.x1 - area.x0) < 20000;
	if (few || pthread_mutex_trylock(&pool.mine)) { // the threads are at work for another picture: do not wait for them
		fn(f, &area, data);
		return;
	}
	if (!pool.running) {
		pool.running = true;
		for (int i = 1; i < THREADS; i++) {
			pthread_t t;
			if (pthread_create(&t, NULL, worker, NULL) == 0) {
				pthread_detach(t);
				pool.threads++;
			}
		}
	}
	pthread_mutex_lock(&pool.lock);
	pool.fn = fn;
	pool.f = f;
	pool.area = area;
	pool.data = data;
	atomic_store(&pool.next, area.y0);
	pool.working = pool.threads;
	pool.turn++;
	pthread_cond_broadcast(&pool.start);
	pthread_mutex_unlock(&pool.lock);
	bands();
	pthread_mutex_lock(&pool.lock);
	while (pool.working > 0) {
		pthread_cond_wait(&pool.end, &pool.lock);
	}
	pthread_mutex_unlock(&pool.lock);
	pthread_mutex_unlock(&pool.mine);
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
 * What is behind everything: a plain room with a line for every metre, and in front of it the picture around the user.
 */

static const double low[3] = {-2.6, 0, -3.6}, high[3] = {2.6, 2.7, 1.6};

// n pixels of a row, d the first one. v: rays(), of this row: v[0] + x * v[1]
static void
room(const struct fl *f, double v[2][3], uint32_t *d, int x0, int n)
{
	static const double shades[3][2][3] = {
	    {{0.560, 0.590, 0.560}, {0.520, 0.555, 0.530}}, // left, right
	    {{0.420, 0.385, 0.340}, {0.700, 0.715, 0.690}}, // floor, ceiling
	    {{0.610, 0.640, 0.610}, {0.500, 0.530, 0.510}}, // in front, behind
	};
	const uint32_t dark = (uint32_t)lround(255 * f->dark);
	for (int x = x0; x < x0 + n; x++) {
		double r[3], best = 1e9;
		int face = 0;
		for (int i = 0; i < 3; i++) {
			r[i] = v[0][i] + x * v[1][i];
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
		*d = 0xff000000u | (uint32_t)(255 * c[0] * k) << 16 | (uint32_t)(255 * c[1] * k) << 8 | (uint32_t)(255 * c[2] * k);
		*d = dark ? over(*d, 0, 0, 0, dark) : *d;
		d++;
	}
}

/*
 * The picture around the user has its first row straight ahead of its front and its last one behind: a row is an angle
 * from there, a column the way that one turns from there, up in the middle, down at both ends.
 */

#define RUN 64 // pixels at a time; the loops over them have a fixed length and nothing to jump over, for the compiler's sake

// atan2(y, x), right to 0.00002
static inline float
angle(float y, float x)
{
	float ax = fabsf(x), ay = fabsf(y), t = (ax < ay ? ax : ay) / ((ax < ay ? ay : ax) + 1e-30f), s = t * t;
	float a = t * (0.9998660f + s * (-0.3302995f + s * (0.1801410f + s * (-0.0851330f + s * 0.0208351f))));
	a = (ax < ay ? (float)(SU_PI / 2) : 0) + (ax < ay ? -a : a);
	return copysignf((x < 0 ? (float)SU_PI : 0) + (x < 0 ? -a : a), y);
}

struct run // of pixels of the view
{
	float far[RUN]; // how far from the front
	int col[RUN], row[RUN], wide[RUN]; // the middle in the picture and how many columns it covers, 8 bits behind the point
};

// v: as in room(), but to the right, upwards and to the front of the picture
static void
places(const struct fl *f, double v[2][3], int x0, struct run *r)
{
	const struct su_view *s = &f->around;
	const float at[3] = {(float)(v[0][0] + x0 * v[1][0]), (float)(v[0][1] + x0 * v[1][1]), (float)(v[0][2] + x0 * v[1][2])};
	const float by[3] = {(float)v[1][0], (float)v[1][1], (float)v[1][2]};
	const float turn = (float)(256 * s->w), cols = (float)(turn / (2 * SU_PI)), rows = (float)(256 * s->h / SU_PI);
	const float size = (float)(cols / f->f);
	float z[RUN], side[RUN], b[RUN];
	for (int i = 0; i < RUN; i++) {
		float x = at[0] + (float)i * by[0], y = at[1] + (float)i * by[1];
		z[i] = at[2] + (float)i * by[2];
		side[i] = x * x + y * y;
		b[i] = angle(x, y);
	}
	for (int i = 0; i < RUN; i++) {
		side[i] = sqrtf(side[i]);
	}
	for (int i = 0; i < RUN; i++) {
		float wide = size / (side[i] + 1e-6f);
		wide = wide < 256 ? 256 : wide;
		r->far[i] = angle(side[i], z[i]);
		r->row[i] = (int)(r->far[i] * rows + 0.5f);
		r->col[i] = (int)((b[i] + (float)SU_PI) * cols + 0.5f);
		r->wide[i] = (int)(wide > turn ? turn : wide);
	}
}

/*
 * The mean of what a pixel covers of the picture: wide columns, high rows around a place, at least one of each. With one of each
 * this is the place between four pixels. Near the front and behind it are many columns in a pixel. Beyond the first and the last
 * row the same one goes on, half a turn further.
 */
static struct light
around(const struct su_view *s, int col, int row, int wide, int high)
{
	const int turn = s->w * 256, x0 = col - wide / 2, y0 = row - high / 2, y1 = y0 + high;
	if (wide == 256 && high == 256 && x0 >= 0 && y0 >= 0 && x0 < turn - 256 && y1 < s->h * 256) {
		return sample(s->px, (size_t)s->w, x0 * 256, y0 * 256);
	}
	uint64_t r = 0, g = 0, b = 0;
	for (int y = y0 >> 8; y * 256 < y1; y++) {
		bool past = y < 0 || y >= s->h;
		const uint32_t *px = s->px + (size_t)(y < 0 ? 0 : past ? s->h - 1 : y) * (size_t)s->w;
		uint64_t part = (uint64_t)((y1 < y * 256 + 256 ? y1 : y * 256 + 256) - (y0 > y * 256 ? y0 : y * 256)), rr = 0, gg = 0, bb = 0;
		int x = (x0 + (past ? turn + turn / 2 : turn)) % turn, c = x >> 8;
		for (int left = wide, n = 256 - (x & 255); left > 0; left -= n, n = 256) {
			uint32_t p = px[c], k = (uint32_t)(n < left ? n : left);
			rr += lin[p >> 16 & 255] * k, gg += lin[p >> 8 & 255] * k, bb += lin[p & 255] * k;
			c = c + 1 < s->w ? c + 1 : 0;
		}
		r += rr * part, g += gg * part, b += bb * part;
	}
	double k = 1.0 / ((double)wide * high);
	return (struct light){(uint32_t)((double)r * k), (uint32_t)((double)g * k), (uint32_t)((double)b * k), 255};
}

static void
behind_rows(const struct fl *f, const struct fl_rect *part, void *data)
{
	const struct su_view *s = &f->around;
	const double sn = sin(s->yaw), cs = cos(s->yaw);
	const int high = (int)fmax(256 * s->h / (SU_PI * f->f), 256);
	double v[3][3];
	(void)data;
	rays(f, v);
	for (int y = part->y0; y < part->y1; y++) {
		uint32_t *d = f->room + (size_t)y * (size_t)f->w;
		double at[2][3], front[2][3];
		for (int i = 0; i < 3; i++) {
			at[0][i] = v[0][i] + y * v[2][i];
			at[1][i] = v[1][i];
		}
		for (int k = 0; k < 2; k++) {
			front[k][0] = cs * at[k][0] - sn * at[k][2];
			front[k][1] = at[k][1];
			front[k][2] = -sn * at[k][0] - cs * at[k][2];
		}
		for (int x = 0; x < f->w; x += RUN) {
			struct run r;
			int n = f->w - x < RUN ? f->w - x : RUN;
			float near = 4, far = 0;
			if (s->px) {
				places(f, front, x, &r);
				for (int i = 0; i < n; i++) {
					near = r.far[i] < near ? r.far[i] : near;
					far = r.far[i] > far ? r.far[i] : far;
				}
			}
			// The further from the front, the less of it is seen.
			double most = s->px ? su_opacity(s, near) : 0, least = s->px ? su_opacity(s, far) : 0;
			if (least < 1) {
				room(f, at, d + x, x, n);
			}
			for (int i = 0; i < n && most > 0; i++) {
				struct light c = around(s, r.col[i], r.row[i], r.wide[i], high);
				uint32_t k = least < 1 ? (uint32_t)(65536 * su_opacity(s, r.far[i])) : 65536, to = d[x + i], rest = 65536 - k;
				d[x + i] = rest == 0 ? pack(c.r, c.g, c.b)
				                     : pack((c.r * k + lin[to >> 16 & 255] * rest) >> 16, (c.g * k + lin[to >> 8 & 255] * rest) >> 16,
				                            (c.b * k + lin[to & 255] * rest) >> 16);
			}
		}
	}
}

/*
 * The view.
 */

static void
aim(struct fl *f)
{
	f->f = f->h / (f->eye.up + f->eye.down);
	axes(f->eye.q, f->right, f->up, f->back);
	f->old = true;
}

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
	if (f->eye.up + f->eye.down > 0) {
		aim(f);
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
	if (f->px) {
		aim(f);
	}
}

void
fl_surround(struct fl *f, const struct su_view *v)
{
	struct su_view now = v->px && v->a > 0 && v->half > 0 ? *v : (struct su_view){0}; // one like the other when nothing is seen
	if (memcmp(&f->around, &now, sizeof(now))) {
		f->around = now;
		f->old = true;
	}
}

struct fl_rect
fl_frame(struct fl *f, const struct fl_quad *quads, int n)
{
	struct fl_shape now[FL_MAX_QUADS];
	struct fl_rect all = {0, 0, f->w, f->h}, change = {0};
	int count = 0;
	if (f->old) {
		rows(f, all, behind_rows, NULL);
		f->old = false;
		f->all = true;
	}
	for (int i = 0; i < n && count < FL_MAX_QUADS; i++) {
		const struct fl_quad *q = &quads[i];
		if (q->img && q->img->px && q->tw > 1 && q->th > 1 && q->tw <= q->img->w && q->th <= q->img->h && q->w > 0 && q->h > 0 &&
		    shape(f, q, &now[count])) {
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
