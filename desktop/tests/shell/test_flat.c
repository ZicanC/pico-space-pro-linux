// SPDX-License-Identifier: BSL-1.0
// Tests of flat.c: against a slow and simple drawing of the same rectangles and of the same surroundings.
#define _GNU_SOURCE
#include "../../src/psl-spaced/flat.h"

#include <math.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static int bad, before;
static const char *group;

static void
begin(const char *name) // the one before is over
{
	if (group) {
		printf("%s: %s\n", bad == before ? "PASS" : "FAIL", group);
	}
	group = name;
	before = bad;
}

#define CHECK(ok, ...) \
	do { \
		if (!(ok)) { \
			bad++; \
			fprintf(stderr, "%s, line %d: ", group, __LINE__); \
			fprintf(stderr, __VA_ARGS__); \
			fprintf(stderr, "\n"); \
		} \
	} while (0)

static unsigned seed = 7;
static double
rnd(double a, double b)
{
	seed = seed * 1103515245u + 12345u;
	return a + (b - a) * ((seed >> 8 & 0xffff) / 65535.0);
}

static double
lin(double v)
{
	return v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4);
}
static double
enc(double v)
{
	return v <= 0.0031308 ? v * 12.92 : 1.055 * pow(v, 1 / 2.4) - 0.055;
}

static double
now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec * 1e-9;
}

static void
turn(double yaw, double pitch, double q[4]) // yaw first: about the vertical, then the head up or down
{
	double cy = cos(yaw / 2), sy = sin(yaw / 2), cp = cos(pitch / 2), sp = sin(pitch / 2);
	q[0] = cy * sp, q[1] = sy * cp, q[2] = -sy * sp, q[3] = cy * cp;
}

static void
rotate(const double q[4], const double v[3], double o[3])
{
	double t[3] = {2 * (q[1] * v[2] - q[2] * v[1]), 2 * (q[2] * v[0] - q[0] * v[2]), 2 * (q[0] * v[1] - q[1] * v[0])};
	o[0] = v[0] + q[3] * t[0] + q[1] * t[2] - q[2] * t[1];
	o[1] = v[1] + q[3] * t[1] + q[2] * t[0] - q[0] * t[2];
	o[2] = v[2] + q[3] * t[2] + q[0] * t[1] - q[1] * t[0];
}

static void
roll(double a, double q[4]) // the head to its left shoulder, in its own frame
{
	const double z = sin(a / 2), w = cos(a / 2), t[4] = {q[0], q[1], q[2], q[3]};
	q[0] = t[0] * w + t[1] * z, q[1] = t[1] * w - t[0] * z, q[2] = t[2] * w + t[3] * z, q[3] = t[3] * w - t[2] * z;
}

static struct fl_image
image(int w, int h, bool clear)
{
	struct fl_image i = {.w = w, .h = h, .px = malloc((size_t)(w * h) * 4), .serial = 1};
	for (int y = 0; y < h; y++) {
		for (int x = 0; x < w; x++) {
			// smooth, so that a slightly other place in the picture is a slightly other colour
			int a = clear ? 128 + (int)(120 * sin(x * 0.02) * cos(y * 0.03)) : 255;
			int r = (int)(a * (0.5 + 0.5 * sin(x * 0.05))), g = (int)(a * (0.5 + 0.5 * cos(y * 0.04))), b = (int)(a * (0.5 + 0.5 * sin((x + y) * 0.03)));
			i.px[y * w + x] = (uint32_t)a << 24 | (uint32_t)r << 16 | (uint32_t)g << 8 | (uint32_t)b;
		}
	}
	return i;
}

// The colour of a pixel, slowly; false: too near to an edge to be compared
static bool
slow(const struct fl *f, const struct fl_quad *q, int n, int x, int y, double c[3])
{
	uint32_t room = f->room[y * f->w + x];
	double d[3];
	for (int i = 0; i < 3; i++) {
		c[i] = lin((room >> (16 - 8 * i) & 255) / 255.0);
	}
	fl_ray(f, x + 0.5, y + 0.5, d);
	for (int k = 0; k < n; k++) {
		const double ex[3] = {1, 0, 0}, ey[3] = {0, 1, 0}, ez[3] = {0, 0, 1};
		double ax[3], ay[3], az[3], to[3];
		rotate(q[k].q, ex, ax), rotate(q[k].q, ey, ay), rotate(q[k].q, ez, az);
		double up = 0, down = 0, u = 0, v = 0;
		for (int i = 0; i < 3; i++) {
			to[i] = q[k].p[i] - f->eye.p[i];
			up += to[i] * az[i], down += d[i] * az[i];
		}
		if (up >= 0 || down >= -1e-9) {
			continue;
		}
		double t = up / down;
		for (int i = 0; i < 3; i++) {
			double at = f->eye.p[i] + t * d[i] - q[k].p[i];
			u += at * ax[i], v += at * ay[i];
		}
		u = (u / q[k].w + 0.5) * q[k].tw, v = (0.5 - v / q[k].h) * q[k].th;
		double near = 1.2 * fmax(q[k].tw / (q[k].w * f->f / t), 0.2);
		near = fmax(near, 1.5) * (1 + 2 / fmax(-down, 0.15));
		if (fabs(u) < near || fabs(v) < near || fabs(u - q[k].tw) < near || fabs(v - q[k].th) < near) {
			return false;
		}
		if (u < 0 || v < 0 || u > q[k].tw || v > q[k].th) {
			continue;
		}
		u -= 0.5, v -= 0.5;
		int iu = (int)u, iv = (int)v;
		double fu = u - iu, fv = v - iv, s[4] = {0};
		for (int j = 0; j < 4; j++) {
			uint32_t p = q[k].img->px[(iv + (j >> 1)) * q[k].img->w + iu + (j & 1)];
			double w = (j & 1 ? fu : 1 - fu) * (j >> 1 ? fv : 1 - fv);
			for (int i = 0; i < 3; i++) {
				s[i] += w * lin((p >> (16 - 8 * i) & 255) / 255.0);
			}
			s[3] += w * (p >> 24) / 255.0;
		}
		for (int i = 0; i < 4; i++) {
			s[i] *= 1 - q[k].fade;
		}
		for (int i = 0; i < 3; i++) {
			c[i] = fmin(1, s[i] + (1 - s[3]) * c[i]);
		}
	}
	return true;
}

/*
 * The surroundings.
 */

// What a picture of them shows in a direction, smooth: a wrong place anywhere is a wrong colour. Light, 0 ... 1
static void
scene(const double d[3], double c[3])
{
	c[0] = 0.5 + 0.35 * sin(9 * d[0] + 1), c[1] = 0.5 + 0.35 * sin(9 * d[1] - 4 * d[2]), c[2] = 0.5 + 0.35 * sin(9 * d[2] + 3 * d[0]);
}

// How env_rows() lays them out: the first row straight ahead, the last one behind, up in the middle, down at both ends
static uint32_t *
scenery(int w, int h, bool noise)
{
	uint32_t *px = malloc((size_t)(w * h) * 4);
	for (int y = 0; y < h; y++) {
		for (int x = 0; x < w; x++) {
			double a = (y + 0.5) / h * M_PI, b = (x + 0.5) / w * 2 * M_PI - M_PI, c[3];
			const double d[3] = {sin(b) * sin(a), cos(b) * sin(a), -cos(a)};
			scene(d, c);
			px[y * w + x] = 0xff000000u;
			for (int i = 0; i < 3; i++) {
				px[y * w + x] |= (uint32_t)lround(noise ? rnd(60, 255) : 255 * enc(c[i])) << (16 - 8 * i);
			}
		}
	}
	return px;
}

// From the direction of a pixel to the angles in the picture: a from its front, b from up to the right
static void
angles(const struct su_view *v, const double d[3], double *a, double *b, double c[3])
{
	double x = cos(v->yaw) * d[0] - sin(v->yaw) * d[2], z = sin(v->yaw) * d[0] + cos(v->yaw) * d[2];
	const double to[3] = {x, d[1], z};
	*a = acos(fmin(fmax(-z, -1), 1));
	*b = atan2(x, d[1]);
	scene(to, c);
}

// The mean of the texels under a rectangle w x h around u, v, all in texels
static void
texels(const struct su_view *s, double u, double v, double w, double h, double c[3])
{
	c[0] = c[1] = c[2] = 0;
	for (int y = (int)floor(v - h / 2); y < v + h / 2; y++) {
		for (int x = (int)floor(u - w / 2); x < u + w / 2; x++) {
			double part = (fmin(x + 1, u + w / 2) - fmax(x, u - w / 2)) * (fmin(y + 1, v + h / 2) - fmax(y, v - h / 2)) / (w * h);
			int yy = y < 0 ? 0 : y >= s->h ? s->h - 1 : y, xx = (x + (y == yy ? 0 : s->w / 2) + 4 * s->w) % s->w;
			for (int i = 0; i < 3; i++) {
				c[i] += part * lin((s->px[yy * s->w + xx] >> (16 - 8 * i) & 255) / 255.0);
			}
		}
	}
}

static double
away(const double c[3], uint32_t p) // how far a pixel is from this light, of 255
{
	double most = 0;
	for (int i = 0; i < 3; i++) {
		most = fmax(most, fabs(255 * enc(c[i]) - (p >> (16 - 8 * i) & 255)));
	}
	return most;
}

struct job // one of two that draw at the same time
{
	struct fl f;
	struct su_view v[2];
	struct fl_quad q[40];
	int nq, frames; // so many rectangles, so many pictures: with v[0] and v[1] in turn
	uint32_t *want[2];
	int wrong;
	atomic_bool done;
};

static void *
draw(void *arg)
{
	struct job *j = arg;
	size_t size = (size_t)(j->f.w * j->f.h) * 4;
	for (int n = 0; n < j->frames; n++) {
		fl_surround(&j->f, &j->v[n & 1]);
		fl_frame(&j->f, j->q, j->nq - (n & 1));
		if (!j->want[n & 1]) {
			j->want[n & 1] = malloc(size);
			memcpy(j->want[n & 1], j->f.px, size);
		}
		j->wrong += memcmp(j->want[n & 1], j->f.px, size) != 0;
	}
	atomic_store(&j->done, true);
	return NULL;
}

static void
finish(struct job *j)
{
	fl_free(&j->f);
	free(j->want[0]), free(j->want[1]);
}

static void
picture(const struct fl *f, const char *file)
{
	FILE *o = fopen(file, "wb");
	fprintf(o, "P6\n%d %d\n255\n", f->w, f->h);
	for (int i = 0; i < f->w * f->h; i++) {
		uint8_t c[3] = {f->px[i] >> 16 & 255, f->px[i] >> 8 & 255, f->px[i] & 255};
		fwrite(c, 1, 3, o);
	}
	fclose(o);
}

int
main(int argc, char **argv)
{
	struct fl f = {0};
	struct fl_eye eye = {.p = {0, 1.6, 0}, .q = {0, 0, 0, 1}, .up = tan(28.5 * M_PI / 180), .down = tan(48 * M_PI / 180)};

	begin("flat: one to one");
	{
		CHECK(fl_size(&f, 640, 400), "no memory");
		fl_look(&f, &eye);
		struct fl_image i = image(256, 256, false);
		for (int k = 0; k < 256 * 256; k++) {
			i.px[k] = 0xff000000u | (uint32_t)(k & 255) << 16 | (uint32_t)(k >> 8) << 8 | (uint32_t)((k * 7) & 255);
		}
		// the middle of the view is at x = 320; the row of the horizon is no whole number: move the picture there
		double row = f.f * eye.up, off = (floor(row) - row) / f.f;
		struct fl_quad q = {&i, 256, 256, {0, 1.6 - off, -1}, {0, 0, 0, 1}, 256 / f.f, 256 / f.f, 0};
		fl_frame(&f, &q, 1);
		int x0 = 320 - 128, y0 = (int)floor(row) - 128, wrong = 0;
		for (int y = 1; y < 255; y++) {
			for (int x = 1; x < 255; x++) {
				wrong += f.px[(y0 + y) * 640 + x0 + x] != i.px[y * 256 + x];
			}
		}
		CHECK(wrong == 0, "%d pixels are not as in the picture", wrong);
		free(i.px);
	}

	begin("flat: like the slow way");
	double most = 0, sum = 0;
	long count = 0;
	for (int round = 0; round < 60; round++) {
		fl_size(&f, 320 + (round % 3) * 80, 200 + (round % 4) * 40);
		eye.p[0] = rnd(-0.5, 0.5), eye.p[1] = rnd(1.2, 1.8), eye.p[2] = rnd(-0.5, 0.5);
		turn(rnd(-0.6, 0.6), rnd(-0.4, 0.4), eye.q);
		fl_look(&f, &eye);
		struct fl_image im[4];
		struct fl_quad q[4];
		for (int k = 0; k < 4; k++) {
			im[k] = image(120 + (int)rnd(0, 200), 100 + (int)rnd(0, 150), k > 0);
			double far = rnd(0.4, 2.5), yaw = rnd(-0.7, 0.7), pitch = rnd(-0.5, 0.3), local[3] = {0, 0, -far}, p[3];
			turn(yaw, pitch, q[k].q);
			rotate(q[k].q, local, p);
			turn(yaw + rnd(-0.8, 0.8), pitch + rnd(-0.6, 0.6), q[k].q);
			q[k].fade = k == round % 5 ? rnd(0.01, 1) : 0;
			q[k].fade = k == round % 7 ? rnd(0.01, 1) : q[k].fade;
			q[k].img = &im[k], q[k].tw = im[k].w - (k == 2 ? 13 : 0), q[k].th = im[k].h - (k == 2 ? 9 : 0);
			// so large that no texel is left out
			q[k].w = q[k].tw / f.f * far * rnd(0.9, 2.5), q[k].h = q[k].w * q[k].th / q[k].tw;
			for (int i = 0; i < 3; i++) {
				q[k].p[i] = eye.p[i] + p[i];
			}
		}
		struct fl_rect r = fl_frame(&f, q, 4);
		CHECK(r.x1 == f.w && r.y1 == f.h && r.x0 == 0 && r.y0 == 0, "the first picture is not drawn whole");
		for (int y = 0; y < f.h; y++) {
			for (int x = 0; x < f.w; x++) {
				double c[3];
				if (!slow(&f, q, 4, x, y, c)) {
					continue;
				}
				for (int i = 0; i < 3; i++) {
					double e = fabs(255 * enc(c[i]) - (f.px[y * f.w + x] >> (16 - 8 * i) & 255));
					sum += e, count++;
					if (e > most) {
						most = e;
						if (e > 6) {
							CHECK(false, "round %d, pixel %d, %d: %.1f away", round, x, y, e);
						}
					}
				}
			}
		}
		// The same again draws nothing, and a part that has changed looks as if all had been drawn anew.
		r = fl_frame(&f, q, 4);
		CHECK(r.x0 >= r.x1, "drawn although nothing has changed");
		int k = round % 4, x0 = (int)rnd(0, q[k].tw - 20), y0 = (int)rnd(0, q[k].th - 20);
		for (int y = y0; y < y0 + 15; y++) {
			for (int x = x0; x < x0 + 18; x++) {
				im[k].px[y * im[k].w + x] = 0xffff2010;
			}
		}
		im[k].serial++;
		im[k].change = (struct fl_rect){x0, y0, x0 + 18, y0 + 15};
		r = fl_frame(&f, q, 4);
		CHECK((r.x1 - r.x0) * (r.y1 - r.y0) < f.w * f.h / 4 || q[k].w > 1, "%d x %d drawn for a small change", r.x1 - r.x0, r.y1 - r.y0);
		size_t size = (size_t)(f.w * f.h) * 4;
		uint32_t *keep = malloc(size);
		memcpy(keep, f.px, size);
		f.all = true;
		fl_frame(&f, q, 4);
		CHECK(!memcmp(keep, f.px, size), "round %d: a part drawn anew differs from the whole", round);
		// Two of them fade
		double was[2] = {q[2].fade, q[3].fade};
		q[2].fade = 0.4, q[3].fade = 0.7;
		fl_frame(&f, q, 4);
		CHECK(memcmp(keep, f.px, size), "round %d: a change of the opacity is not seen", round);
		memcpy(keep, f.px, size);
		f.all = true;
		fl_frame(&f, q, 4);
		CHECK(!memcmp(keep, f.px, size), "round %d: after a change of the opacity the picture differs from the whole", round);
		q[2].fade = was[0], q[3].fade = was[1];
		// One is moved, one is taken away
		q[1].p[0] += 0.1;
		fl_frame(&f, q, 3);
		memcpy(keep, f.px, size);
		f.all = true;
		fl_frame(&f, q, 3);
		CHECK(!memcmp(keep, f.px, size), "round %d: after a move the picture differs from the whole", round);
		free(keep);
		for (int i = 0; i < 4; i++) {
			free(im[i].px);
		}
	}
	printf("against the slow way: %.3f on average, %.1f at most (of 255)\n", sum / count, most);

	begin("flat: points and rays");
	for (int i = 0; i < 1000; i++) {
		double x = rnd(0, f.w), y = rnd(0, f.h), d[3], bx, by;
		fl_ray(&f, x, y, d);
		double p[3] = {f.eye.p[0] + 2 * d[0], f.eye.p[1] + 2 * d[1], f.eye.p[2] + 2 * d[2]};
		CHECK(fabs(d[0] * d[0] + d[1] * d[1] + d[2] * d[2] - 1) < 1e-9, "no unit vector");
		CHECK(fl_point(&f, p, &bx, &by) && fabs(bx - x) < 1e-6 && fabs(by - y) < 1e-6, "%g %g comes back as %g %g", x, y, bx, by);
	}

	begin("flat: odd ones");
	{
		struct fl_image i = image(64, 64, false);
		struct fl_quad q[6] = {
		    {&i, 64, 64, {0, 0, 3}, {0, 0, 0, 1}, 1, 1, 0},                     // behind the eye
		    {&i, 64, 64, {0, 1.6, 0}, {0, 0, 0, 1}, 1, 1, 0},                   // in the eye
		    {&i, 64, 64, {0, 1.0, 0}, {-0.7071, 0, 0, 0.7071}, 4, 4, 0},        // a floor below the eye, goes on behind it
		    {&i, 64, 64, {0, 1.6, -1}, {0, 1, 0, 0}, 1, 1, 0},                  // seen from behind
		    {&i, 1, 64, {0, 1.6, -1}, {0, 0, 0, 1}, 1, 1, 0},                   // too narrow
		    {NULL, 64, 64, {0, 1.6, -1}, {0, 0, 0, 1}, 1, 1, 0},                // no picture
		};
		turn(0, 0, eye.q);
		eye.p[0] = 0, eye.p[1] = 1.6, eye.p[2] = 0;
		fl_look(&f, &eye);
		fl_frame(&f, q, 6);
		int below = 0;
		for (int x = 0; x < f.w; x++) {
			below += f.px[(f.h - 1) * f.w + x] != f.room[(f.h - 1) * f.w + x];
			CHECK(f.px[x] == f.room[x], "something above");
		}
		CHECK(below > f.w / 2, "the floor is not seen");
		// Of one that has faded out nothing is left; of one that has done half of that both are seen
		struct fl_quad one = {&i, 64, 64, {0, 1.6, -1}, {0, 0, 0, 1}, 1, 1, 1};
		size_t size = (size_t)(f.w * f.h) * 4;
		fl_frame(&f, &one, 1);
		CHECK(!memcmp(f.px, f.room, size), "something is left");
		for (int k = 0; k < 64 * 64; k++) {
			i.px[k] = 0xffffffffu;
		}
		i.serial++;
		i.change = (struct fl_rect){0, 0, 64, 64};
		one.fade = 0.5;
		fl_frame(&f, &one, 1);
		double x, y;
		fl_point(&f, one.p, &x, &y);
		for (int k = 0; k < 3; k++) {
			uint32_t here = f.px[(int)y * f.w + (int)x] >> (8 * k) & 255, behind = f.room[(int)y * f.w + (int)x] >> (8 * k) & 255;
			CHECK(fabs(here - 255 * enc(0.5 + 0.5 * lin(behind / 255.0))) < 1.5, "white in front of %u is %u", behind, here);
		}
		// Without a size there is nothing to see
		const double no[3] = {0, -1, NAN};
		for (int k = 0; k < 6; k++) {
			struct fl_quad side = {&i, 64, 64, {0.13, 1.71, -1}, {0.05, 0.1, 0.02, 0.9935}, k & 1 ? 1 : no[k / 2], k & 1 ? no[k / 2] : 1, 0};
			fl_frame(&f, &side, 1);
			CHECK(!memcmp(f.px, f.room, size), "one of %g x %g is seen", side.w, side.h);
		}
		free(i.px);
	}

	/*
	 * The surroundings.
	 */

	begin("flat: surroundings in known directions");
	{
		struct fl p = {0}; // the same without them
		most = sum = 0, count = 0;
		for (int round = 0; round < 60; round++) {
			int w = 256 << round % 3;
			uint32_t *px = scenery(w, w / 2, false);
			struct su_view v = {px, w, w / 2, rnd(-4, 4), rnd(0.3, SU_PI), rnd(0.05, 0.3), round % 4 ? 1 : rnd(0.1, 1)};
			if (round % 5 == 0) {
				v.half = SU_PI, v.edge = 0;
			}
			fl_size(&f, 220 + (round % 3) * 80, 140 + (round % 4) * 60);
			fl_size(&p, f.w, f.h);
			eye.p[0] = rnd(-0.5, 0.5), eye.p[1] = rnd(1.2, 1.8), eye.p[2] = rnd(-0.5, 0.5);
			// Every third time straight to the front or to the point behind it, now and then straight up or down
			turn(round % 3 ? rnd(-SU_PI, SU_PI) : v.yaw + (round & 1) * SU_PI, round % 3 ? rnd(-SU_PI / 2, SU_PI / 2) : 0, eye.q);
			roll(round % 3 ? rnd(-1, 1) : 0, eye.q);
			fl_look(&f, &eye), fl_look(&p, &eye);
			fl_surround(&f, &v);
			fl_frame(&f, NULL, 0), fl_frame(&p, NULL, 0);
			for (int i = 0; i < f.w * f.h; i++) {
				double d[3], a, b, c[3];
				fl_ray(&f, i % f.w + 0.5, i / f.w + 0.5, d);
				angles(&v, d, &a, &b, c);
				double s = v.edge > 0 ? fmin(fmax((v.half - a) / v.edge, 0), 1) : 1, k = v.a * s * s * (3 - 2 * s);
				for (int j = 0; j < 3; j++) {
					c[j] = k * c[j] + (1 - k) * lin((p.px[i] >> (16 - 8 * j) & 255) / 255.0);
				}
				double e = away(c, f.px[i]);
				sum += e, count++, most = fmax(most, e);
				CHECK(e < 3, "round %d, pixel %d, %d: %.1f away, %.4f from the front, %.4f to the side", round, i % f.w, i / f.w, e, a, b);
			}
			free(px);
		}
		fl_free(&p);
		printf("against what they show: %.3f on average, %.1f at most (of 255)\n", sum / count, most);
	}

	begin("flat: surroundings, every pixel of the picture");
	{
		most = sum = 0, count = 0;
		int w = 512, h = 256;
		uint32_t *px = scenery(w, h, true);
		for (int round = 0; round < 40; round++) {
			struct su_view v = {px, w, h, rnd(-4, 4), SU_PI, 0, 1};
			fl_size(&f, 300, round & 1 ? 90 : 240); // the lower one has more than one row of the picture in a pixel
			bool pole = round % 4 < 2;
			turn(pole ? v.yaw + (round & 1) * SU_PI + rnd(-0.1, 0.1) : rnd(-4, 4), pole ? rnd(-0.1, 0.1) : rnd(-1.5, 1.5), eye.q);
			fl_look(&f, &eye);
			fl_surround(&f, &v);
			fl_frame(&f, NULL, 0);
			for (int i = 0; i < f.w * f.h; i++) {
				double r[3], d[3], a, b, c[3], n = 0;
				fl_ray(&f, i % f.w + 0.5, i / f.w + 0.5, d);
				angles(&v, d, &a, &b, c);
				for (int j = 0; j < 3; j++) { // fl_ray() gives a unit vector, the pixels lie in a plane
					r[j] = -f.back[j];
					n += r[j] * d[j];
				}
				double wide = fmin(fmax(w / (2 * M_PI * f.f * fmax(sin(a) / n, 1e-6)), 1), w), high = fmax(h / (M_PI * f.f), 1);
				texels(&v, (b + M_PI) / (2 * M_PI) * w, a / M_PI * h, wide, high, c);
				double e = away(c, f.px[i]);
				sum += e, count++, most = fmax(most, e);
				CHECK(e < 3, "round %d, pixel %d, %d: %.1f away, %.4f from the front, %.4f to the side", round, i % f.w, i / f.w, e, a, b);
			}
		}
		free(px);
		printf("against the slow way: %.3f on average, %.1f at most (of 255)\n", sum / count, most);
	}

	begin("flat: surroundings are drawn when they change");
	{
		uint32_t *px = scenery(256, 128, false), *other = scenery(256, 128, true);
		const struct su_view none = {0}, all = {px, 256, 128, 0.5, SU_PI, 0, 1};
		struct su_view v = all;
		struct fl p = {0};
		size_t size = (size_t)(400 * 260) * 4;
		uint32_t *keep = malloc(size);
		fl_size(&f, 400, 260), fl_size(&p, 400, 260);
		turn(0.3, -0.2, eye.q);
		fl_look(&f, &eye), fl_look(&p, &eye);
		fl_surround(&f, &none);
		fl_frame(&f, NULL, 0), fl_frame(&p, NULL, 0);
		memcpy(keep, f.px, size);
		// Of these nothing is seen
		v.a = 0;
		fl_surround(&f, &v);
		struct fl_rect r = fl_frame(&f, NULL, 0);
		CHECK(r.x0 >= r.x1 && !memcmp(keep, f.px, size), "drawn for one without opacity");
		v = all, v.half = 0;
		fl_surround(&f, &v);
		r = fl_frame(&f, NULL, 0);
		CHECK(r.x0 >= r.x1 && !memcmp(keep, f.px, size), "drawn for one that is not open");
		// Each change is seen at once, after it nothing is drawn, and it is the same as drawn for the first time
		for (int k = 0; k < 7; k++) {
			switch (k) {
			case 0: v = all; break;
			case 1: v.half = 1, v.edge = 0.2; break;
			case 2: v.yaw = 0.7; break;
			case 3: v.a = 0.6; break;
			case 4: v.px = other; break;
			case 5: eye.p[0] += 0.1; break;
			case 6: v = none; break;
			}
			fl_look(&f, &eye);
			fl_surround(&f, &v);
			r = fl_frame(&f, NULL, 0);
			CHECK(r.x0 == 0 && r.y0 == 0 && r.x1 == 400 && r.y1 == 260 && memcmp(keep, f.px, size), "change %d is not seen", k);
			memcpy(keep, f.px, size);
			fl_look(&f, &eye);
			fl_surround(&f, &v);
			r = fl_frame(&f, NULL, 0);
			CHECK(r.x0 >= r.x1, "change %d: drawn although nothing has changed", k);
			fl_free(&p);
			fl_surround(&p, &v), fl_look(&p, &eye), fl_size(&p, 400, 260); // in another order
			fl_frame(&p, NULL, 0);
			CHECK(!memcmp(keep, p.px, size), "change %d is not the same as from the beginning", k);
		}
		// Rectangles are in front of them, and what is beside them stays
		struct fl_image i = image(64, 64, false);
		struct fl_quad q = {&i, 64, 64, {eye.p[0], 1.4, -1}, {0, 0, 0, 1}, 0.3, 0.3, 0};
		fl_surround(&f, &all);
		fl_frame(&f, NULL, 0);
		memcpy(keep, f.px, size);
		r = fl_frame(&f, &q, 1);
		double x = 0, y = 0;
		CHECK(r.x1 - r.x0 < 120 && fl_point(&f, q.p, &x, &y), "more has changed than where it is");
		CHECK(f.px[(int)y * 400 + (int)x] != keep[(int)y * 400 + (int)x], "it is not in front");
		r = fl_frame(&f, NULL, 0);
		CHECK(r.x1 - r.x0 < 120 && !memcmp(keep, f.px, size), "they are not as before");
		fl_surround(&f, &none);
		free(i.px), free(px), free(other), free(keep);
		fl_free(&p);
	}

	begin("flat: two at the same time");
	{
		uint32_t *px = scenery(512, 256, true);
		struct fl_image i = image(200, 100, true), k = image(300, 80, true);
		static struct job j[2]; // [0] is drawn here, [1] in another thread
		pthread_t t;
		for (int round = 0; round < 2; round++) { // with the threads and what is around the user; many rectangles in small views
			memset(j, 0, sizeof(j));
			for (int n = 0; n < 2; n++) {
				if (round == 0) {
					j[n].v[0] = (struct su_view){px, 512, 256, 0.5 + n, SU_PI, 0, 1};
					j[n].v[1] = (struct su_view){px, 512, 256, 1.5 - n, 1 + n, 0.2, 1 - 0.5 * n};
				}
				j[n].nq = round ? 40 : 2;
				j[n].frames = round ? 3000 : 40;
				for (int m = 0; m < j[n].nq; m++) {
					double wide = round ? 0.1 : 1 + n, x = round ? 0.02 * m - 0.4 : 0;
					j[n].q[m] = (struct fl_quad){n ? &k : &i, n ? 300 : 200, n ? 80 : 100, {x, 1.5, -1}, {0, 0, 0, 1}, wide, wide / 2, 0.2 * n};
				}
				CHECK(fl_size(&j[n].f, round ? 64 + 16 * n : 700 - 100 * n, round ? 48 : 500), "no memory");
				fl_look(&j[n].f, &eye);
			}
			CHECK(pthread_create(&t, NULL, draw, &j[1]) == 0, "no thread");
			draw(&j[0]);
			pthread_join(t, NULL);
			CHECK(!j[0].wrong && !j[1].wrong, "round %d: %d and %d pictures are wrong", round, j[0].wrong, j[1].wrong);
			finish(&j[0]), finish(&j[1]);
		}
		free(i.px), free(k.px), free(px);
	}

	begin("flat: a picture does not wait for another one");
	{
		uint32_t *px = scenery(512, 256, true);
		const struct su_view v[2] = {{px, 512, 256, 0, SU_PI, 0, 1}, {px, 512, 256, 1, SU_PI, 0, 1}};
		// So wide a view that every pixel is the mean of a whole column of the picture: it takes long
		static struct job slow = {.frames = 1};
		struct fl_eye wide = eye;
		wide.up = wide.down = 750;
		pthread_t t;
		CHECK(fl_size(&slow.f, 1000, 800) && fl_size(&f, 300, 200), "no memory");
		fl_look(&slow.f, &wide), fl_look(&f, &eye);
		slow.v[0] = v[1];
		double t0 = now(), most = 0;
		fl_surround(&slow.f, &v[0]);
		fl_frame(&slow.f, NULL, 0);
		double alone = now() - t0;
		CHECK(pthread_create(&t, NULL, draw, &slow) == 0, "no thread");
		for (int n = 0; !atomic_load(&slow.done); n++) {
			t0 = now();
			fl_surround(&f, &v[n & 1]);
			fl_frame(&f, NULL, 0);
			most = fmax(most, now() - t0);
		}
		pthread_join(t, NULL);
		CHECK(most < alone / 2, "it took %.1f ms beside one of %.1f ms", 1000 * most, 1000 * alone);
		printf("a small picture %.1f ms at most beside a slow one of %.0f ms\n", 1000 * most, 1000 * alone);
		fl_surround(&f, &(struct su_view){0});
		finish(&slow);
		free(px);
	}

	begin("flat: speed");
	{
		CHECK(fl_size(&f, 2560, 1600), "no memory");
		uint32_t *px = scenery(1024, 512, false);
		struct su_view around = {px, 1024, 512, 0, SU_PI / 2, 0.2, 1};
		turn(0, 0, eye.q);
		eye.p[0] = 0, eye.p[1] = 1.6, eye.p[2] = 0.001;
		double t = now();
		fl_look(&f, &eye);
		fl_frame(&f, NULL, 0);
		printf("room %.1f ms", 1000 * (now() - t));
		t = now();
		fl_surround(&f, &around);
		fl_frame(&f, NULL, 0);
		printf(", with something around %.1f ms\n", 1000 * (now() - t));
		struct fl_image win = image(1280, 800, false), panel = image(740, 520, true), dock = image(700, 148, true);
		struct fl_quad q[5] = {
		    {&win, 1280, 800, {0, 1.6, -1.75}, {0, 0, 0, 1}, 1.83, 1.14, 0},
		    {&win, 1280, 800, {-1.6, 1.6, -0.9}, {0, 0.479, 0, 0.878}, 1.83, 1.14, 0},
		    {&win, 1280, 800, {1.6, 1.6, -0.9}, {0, -0.479, 0, 0.878}, 1.83, 1.14, 0},
		    {&panel, 740, 520, {0, 1.55, -1.5}, {0, 0, 0, 1}, 0.98, 0.69, 0},
		    {&dock, 700, 148, {0, 0.69, -1.51}, {-0.267, 0, 0, 0.964}, 1, 0.21, 0},
		};
		double t0 = now();
		int n = 0;
		for (; n < 60; n++) {
			f.all = true;
			fl_frame(&f, q, 5);
		}
		printf("whole picture %.1f ms\n", 1000 * (now() - t0) / n);
		t0 = now();
		for (n = 0; n < 60; n++) { // a panel comes up while the windows are seen through
			q[3].fade = 1 - n / 60.0, q[0].fade = q[1].fade = q[2].fade = 0.5;
			fl_frame(&f, q, 5);
		}
		printf("while it fades %.1f ms\n", 1000 * (now() - t0) / n);
		q[0].fade = q[1].fade = q[2].fade = q[3].fade = 0;
		f.all = true;
		fl_frame(&f, q, 5);
		t0 = now();
		for (n = 0; n < 200; n++) {
			win.serial++;
			win.change = (struct fl_rect){100, 100, 700, 130};
			fl_frame(&f, q, 5);
		}
		printf("a line of text %.2f ms\n", 1000 * (now() - t0) / n);
		if (argc > 1 && argv[1][0]) {
			f.all = true;
			fl_frame(&f, q, 5);
			picture(&f, argv[1]);
		}
		free(win.px), free(panel.px), free(dock.px), free(px);
	}
	fl_free(&f);
	begin(NULL);
	return bad != 0;
}
