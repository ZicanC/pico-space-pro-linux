// SPDX-License-Identifier: BSL-1.0
/*
 * test_surround.c - tests of what is seen around the user (surround.c) against desktop/docs/05-shell.md 6.5 to 6.7 and 8.4;
 * run.sh builds and starts them. The pictures are small ones. The part of the runtime is played by looked_at(), which reads
 * the two layers as the OpenXR specification says.
 */
#include "../../src/psl-spaced/environment.h"
#include "../../src/psl-spaced/shell_core.h"
#include "../../src/psl-spaced/surround.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#if defined(__SANITIZE_ADDRESS__) || defined(__has_feature)
#if defined(__SANITIZE_ADDRESS__) || __has_feature(address_sanitizer)
#include <sanitizer/asan_interface.h>
#define FREED(p) __asan_address_is_poisoned(p)
#endif
#endif
#ifndef FREED
#define FREED(p) ((void)(p), true)
#endif

#define FRAME (1.0 / 72)
#define COUNT(a) ((int)(sizeof(a) / sizeof((a)[0])))
#define DEG(r) ((r) * 180 / SU_PI)
#define RAD(d) ((d) * SU_PI / 180)

static const char *group;
static int checks, failures;

static void
ok(bool good, int line, const char *format, ...)
{
	checks++;
	if (good || ++failures > 30) {
		return;
	}
	va_list ap;
	printf("  %s, line %d: ", group, line);
	va_start(ap, format);
	vprintf(format, ap);
	va_end(ap);
	printf("\n");
}

#define OK(cond) ok(cond, __LINE__, "%s", #cond)
#define NEAR(got, want, tolerance) \
	ok(fabs((got) - (want)) <= (tolerance), __LINE__, "%s is %.6f, not %.6f", #got, (double)(got), (double)(want))

/*
 * Somebody who looks at it.
 */

static struct su s;
static struct su_want w;
static int lake, clouds, night, studio;

static void
begin(int width)
{
	su_init(&s, width);
	w = (struct su_want){.t = 100, .moves = true, .scenery = -1};
	su_step(&s, &w);
}

static void
step(double dt)
{
	w.t += dt;
	su_step(&s, &w);
}

static void
after(double seconds)
{
	for (int n = (int)ceil(seconds / FRAME - 1e-6); n > 0; n--) {
		step(FRAME);
	}
}

// Waits until the next picture has been computed.
static const uint32_t *
computed(void)
{
	unsigned number;
	for (int i = 0; i < 20000; i++) {
		const uint32_t *px = su_fresh(&s, &number);
		if (px) {
			return px;
		}
		nanosleep(&(struct timespec){.tv_nsec = 1000000}, NULL);
	}
	OK(!"the picture is computed within 20 s");
	return NULL;
}

static void
loaded(void)
{
	unsigned number;
	computed();
	su_loaded(&s);
	OK(!su_fresh(&s, &number)); // once is enough
}

// One of them is there, as if it had been chosen long ago.
static void
shown(int scenery, double v, double yaw)
{
	w.scenery = scenery;
	w.v = v;
	w.yaw = yaw;
	step(FRAME);
	loaded();
	after(1);
}

static const uint32_t *
whole(int scenery, int width) // of all of them, one size at a time
{
	static uint32_t *all[8];
	static int size;
	if (size != width) {
		size = width;
		for (int i = 0; i < env_count(); i++) {
			all[i] = realloc(all[i], (size_t)width * (size_t)width / 2 * 4);
			env_rows(i, ENV_POLE_AHEAD, all[i], width, width / 2, 0, width / 2);
		}
	}
	return all[scenery];
}

static int
which(const struct su_view *v) // -1: nothing, -2: not one of them, or not complete
{
	size_t size = (size_t)v->w * (size_t)v->h * 4;
	for (int i = 0; v->px && i < env_count(); i++) {
		if (!memcmp(v->px, whole(i, v->w), size)) {
			return i;
		}
	}
	return v->px ? -2 : -1;
}

/*
 * How far it is open.
 */

static double
open_deg(double v) // the text of 6.6
{
	return v >= 1 ? 180 : v <= 0.9 ? 99 * v : 89.1 + (180 - 89.1) * (v - 0.9) / 0.1;
}

static void
test_opening(void)
{
	begin(1024);
	shown(studio, 0.5, 0);
	w.moves = false;
	double row = 180.0 / s.h, last = 0;
	for (int i = 0; i <= 1000; i++) {
		w.v = i / 1000.0;
		step(FRAME);
		const struct su_view *v = &s.view;
		OK(s.veil == 0);
		if (w.v < 0.02) {
			OK(!v->px);
			continue;
		}
		OK(v->px && v->w == 1024 && v->h == 512 && v->a == 1);
		NEAR(DEG(v->half), open_deg(w.v), row / 2 + 1e-9);
		NEAR(remainder(DEG(v->half), row), 0, 1e-9); // whole rows
		OK(v->half >= last);
		last = v->half;
		double half = DEG(v->half);
		for (int k = 0; k <= 180; k++) {
			double x = fmin(fmax((half - k) / 12, 0), 1), want = w.v >= 1 ? 1 : x * x * (3 - 2 * x);
			NEAR(su_opacity(v, RAD(k)), want, 0.01); // 12 degrees are not a whole number of rows
		}
	}
	// Nothing jumps where one rule takes the place of the other one, and at 1 it is all around.
	w.v = 0.9;
	step(FRAME);
	NEAR(DEG(s.view.half), 89.1, row);
	w.v = 0.95;
	step(FRAME);
	NEAR(DEG(s.view.half), 134.55, row);
	w.v = 1;
	step(FRAME);
	OK(s.view.half == SU_PI && s.view.edge == 0 && su_opacity(&s.view, SU_PI) == 1);
	su_free(&s);
}

/*
 * The two layers.
 */

struct light
{
	double r, g, b, a; // linear; colours are multiplied with a
};

static double
decode(double c)
{
	return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4);
}

static struct light
texel(const uint32_t *px, int stride, int x, int y)
{
	uint32_t p = px[y * stride + x];
	return (struct light){decode((p >> 16 & 255) / 255.0), decode((p >> 8 & 255) / 255.0), decode((p & 255) / 255.0),
	                      (p >> 24) / 255.0};
}

static struct light
mix(struct light a, struct light b, double k)
{
	return (struct light){a.r + (b.r - a.r) * k, a.g + (b.g - a.g) * k, a.b + (b.b - a.b) * k, a.a + (b.a - a.a) * k};
}

static struct light
filtered(const uint32_t *px, int stride, int rows, double x, double y) // x, y: 0 is the edge of the first pixel
{
	int ix = (int)floor(x - 0.5), iy = (int)floor(y - 0.5);
	double kx = x - 0.5 - ix, ky = y - 0.5 - iy;
	OK(ix >= 0 && iy >= 0 && ix + 1 < stride && iy + 1 < rows); // the rim is wide enough
	return mix(mix(texel(px, stride, ix, iy), texel(px, stride, ix + 1, iy), kx),
	           mix(texel(px, stride, ix, iy + 1), texel(px, stride, ix + 1, iy + 1), kx), ky);
}

static void
turned_back(const double q[4], const double d[3], double out[3]) // by the inverse of q
{
	const double x = -q[0], y = -q[1], z = -q[2];
	const double t[3] = {2 * (y * d[2] - z * d[1]), 2 * (z * d[0] - x * d[2]), 2 * (x * d[1] - y * d[0])};
	out[0] = d[0] + q[3] * t[0] + y * t[2] - z * t[1];
	out[1] = d[1] + q[3] * t[1] + z * t[0] - x * t[2];
	out[2] = d[2] + q[3] * t[2] + x * t[1] - y * t[0];
}

static uint32_t *inside_px, *ring_px; // the images

static void
images(const struct su_view *v)
{
	struct su_part inside, ring;
	int stride = v->w + 2, open = (int)lround(v->half / SU_PI * v->h);
	su_parts(v, &inside, &ring);
	inside_px = realloc(inside_px, (size_t)stride * (size_t)(v->h + 2) * 4);
	ring_px = realloc(ring_px, (size_t)stride * (size_t)(s.edge + 2) * 4);
	for (int y = -1; y <= v->h; y++) {
		su_row(&s, v->px, y, 0, inside_px + (y + 1) * stride);
	}
	for (int y = ring.y0 - 1; ring.y1 > ring.y0 && y <= ring.y1; y++) {
		su_row(&s, v->px, y, open, ring_px + (y - ring.y0 + 1) * stride);
	}
}

// What the runtime shows in a direction of the room: the pole of a layer is its +y, the middle of its image is at -z, to the
// right of that is +x. The layer has its angles in 32 bits.
static struct light
looked_at(const struct su_view *v, const double d[3])
{
	struct su_part part[2];
	struct light out = {0, 0, 0, 0};
	double q[4], to[3];
	su_parts(v, &part[0], &part[1]);
	su_turn(v->yaw, q);
	turned_back(q, d, to);
	double lon = atan2(to[0], -to[2]) / (2 * SU_PI) + 0.5, lat = atan2(hypot(to[0], to[2]), to[1]) / SU_PI;
	for (int i = 0; i < 2; i++) {
		const struct su_part *l = &part[i];
		double up = 0.5 - (double)(float)l->upper / SU_PI, low = 0.5 - (double)(float)l->lower / SU_PI;
		if (l->y0 == l->y1 || lat < up || lat > low) {
			continue;
		}
		double x = 1 + lon * v->w, y = 1 + (lat - up) / (low - up) * (l->y1 - l->y0);
		struct light c = filtered(i ? ring_px : inside_px, v->w + 2, i ? s.edge + 2 : v->h + 2, x, y);
		OK(i || c.a == 1);
		out = (struct light){c.r + out.r * (1 - c.a), c.g + out.g * (1 - c.a), c.b + out.b * (1 - c.a), c.a + out.a * (1 - c.a)};
	}
	return out;
}

// The same from the picture itself: an angle from the front is a row, a turn from below over left, up and right a column.
static struct light
expected(const struct su_view *v, const double d[3])
{
	double side = d[0] * cos(v->yaw) - d[2] * sin(v->yaw), ahead = -d[0] * sin(v->yaw) - d[2] * cos(v->yaw); // d[1] is up
	double angle = atan2(hypot(side, d[1]), ahead), y = angle / SU_PI * v->h - 0.5;
	double x = (atan2(side, d[1]) / (2 * SU_PI) + 0.5) * v->w - 0.5;
	int ix = (int)floor(x), iy = (int)floor(y);
	struct light c[2][2];
	for (int k = 0; k < 4; k++) {
		int r = iy + k / 2, past = r < 0 || r >= v->h;
		c[k / 2][k % 2] = texel(v->px, v->w, (ix + k % 2 + v->w + past * v->w / 2) % v->w, r < 0 ? 0 : past ? v->h - 1 : r);
	}
	struct light m = mix(mix(c[0][0], c[0][1], x - ix), mix(c[1][0], c[1][1], x - ix), y - iy);
	double a = su_opacity(v, angle);
	return (struct light){m.r * a, m.g * a, m.b * a, a};
}

static double
apart(struct light a, struct light b)
{
	return fmax(fmax(fabs(a.r - b.r), fabs(a.g - b.g)), fmax(fabs(a.b - b.b), fabs(a.a - b.a)));
}

static void
direction(double yaw, double angle, double turn, double d[3]) // angle: from the front; turn: from above to the right
{
	double side = sin(angle) * sin(turn), up = sin(angle) * cos(turn), ahead = cos(angle);
	d[0] = side * cos(yaw) - ahead * sin(yaw);
	d[1] = up;
	d[2] = -side * sin(yaw) - ahead * cos(yaw);
}

static double
dice(double lo, double hi)
{
	static uint64_t n = 20261222;
	uint64_t z = n += 0x9e3779b97f4a7c15u;
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9u;
	z = (z ^ (z >> 27)) * 0x94d049bb133111ebu;
	return lo + (hi - lo) * (double)((z ^ (z >> 31)) >> 11) / 9007199254740992.0;
}

static void
test_layers(void)
{
	static const double much[] = {0.02, 0.05, 0.1, 0.1213, 0.13, 0.3, 0.5, 0.77, 0.9, 0.93, 0.98, 0.9999, 1};
	static uint32_t noise[1024 * 512]; // no two pixels are the same: it shows when something is one of them off
	double worst = 0;
	for (int i = 0; i < COUNT(noise); i++) {
		noise[i] = 0xff000000 | (uint32_t)dice(0, 1 << 24);
	}
	begin(1024);
	shown(night, 0.5, 0);
	w.moves = false;
	for (int i = 0; i < COUNT(much); i++) {
		w.v = much[i];
		w.yaw = RAD(-170 + 41 * i);
		step(FRAME);
		struct su_view it = s.view, *v = &it;
		it.px = noise;
		struct su_part in, ring;
		su_parts(v, &in, &ring);
		int open = (int)lround(DEG(v->half) / 180 * v->h);
		OK(in.y0 == 0 && in.upper == SU_PI / 2 && in.y1 == (open == v->h ? open : open > s.edge ? open - s.edge : 0));
		OK(ring.y0 == in.y1 && ring.y1 == open && (float)ring.upper == (float)in.lower);
		OK((ring.y0 == ring.y1) == (open == v->h));
		NEAR(ring.lower, SU_PI / 2 - v->half, 1e-12);
		images(v);
		for (int k = 0; k < 4000; k++) {
			double d[3], angle = acos(dice(-1, 1)), turn = dice(-SU_PI, SU_PI);
			if (k % 2) { // most of it happens at the edges of the two
				angle = dice(0, 1) < 0.5 ? v->half : v->half - v->edge;
				angle += dice(-3, 3) * SU_PI / v->h;
			}
			if (k % 7 == 0) {
				angle = dice(0, 1) < 0.5 ? dice(0, 0.03) : SU_PI - dice(0, 0.03); // the poles
			}
			angle = fmin(fmax(angle, 1e-6), SU_PI - 1e-6); // there is no turn there
			turn = k % 5 == 0 ? dice(-0.02, 0.02) : turn; // the line where the image closes
			direction(v->yaw, angle, turn, d);
			struct light got = looked_at(v, d), want = expected(v, d);
			double off = apart(got, want);
			worst = fmax(worst, off);
			// Between two rows the opacity is a straight line there, and it is a curve here; most of all at the very front.
			ok(off < (angle < SU_PI / v->h ? 0.022 : 0.012), __LINE__,
			   "v %.4f, %.3f degrees from the front (open: %.3f), turn %.3f: %.3f %.3f %.3f %.3f, not %.3f %.3f %.3f %.3f", w.v,
			   DEG(angle), DEG(v->half), DEG(turn), got.r, got.g, got.b, got.a, want.r, want.g, want.b, want.a);
		}
	}
	su_free(&s);
	printf("  at most %.4f apart\n", worst);
}

// The world is the right way round: what lies in a direction is what env_look() sees there.
static void
test_turned(void)
{
	begin(1024);
	for (int i = 0; i < 2; i++) {
		int scenery = i ? lake : clouds;
		w.moves = false;
		shown(scenery, 1, RAD(i ? 0 : 130));
		images(&s.view);
		double sum = 0, wrong[3] = {0};
		for (int k = 0; k < 1500; k++) {
			double yaw = dice(-SU_PI, SU_PI), pitch = asin(dice(-1, 1)), d[3];
			uint32_t px[9];
			env_look(scenery, (float)yaw, (float)pitch, (float)RAD(0.35 * 3), px, 3, 3); // yaw: from its front
			struct light want = {0, 0, 0, 1};
			for (int n = 0; n < 9; n++) {
				struct light t = texel(px, 3, n % 3, n / 3);
				want.r += t.r / 9, want.g += t.g / 9, want.b += t.b / 9;
			}
			for (int n = 0; n < 4; n++) { // the right way, left for right, upside down, turned to the other side
				double y = w.yaw + (n == 1 ? -yaw : n == 3 ? yaw + SU_PI : yaw), p = n == 2 ? -pitch : pitch;
				d[0] = -sin(y) * cos(p);
				d[1] = sin(p);
				d[2] = -cos(y) * cos(p);
				*(n ? &wrong[n - 1] : &sum) += apart(looked_at(&s.view, d), want) / 1500;
			}
		}
		OK(sum < 0.012);
		OK(wrong[0] > 3 * sum && wrong[1] > 3 * sum && wrong[2] > 3 * sum);
		printf("  %s: %.4f apart, wrong ways %.3f %.3f %.3f\n", env_info(scenery)->id, sum, wrong[0], wrong[1], wrong[2]);
	}
	su_free(&s);
}

/*
 * One in place of another one.
 */

static void
test_change(void)
{
	begin(64);
	shown(lake, 0.5, 0.3);
	OK(which(&s.view) == lake && s.view.a == 1 && su_ready(&s, w.scenery));
	OK(!s.next); // and nothing more is computed
	const uint32_t *old = s.view.px;
	w.scenery = clouds;
	step(FRAME);
	OK(!su_ready(&s, w.scenery));
	const uint32_t *fresh = computed();
	after(1);
	OK(s.view.px == old && s.view.a == 1 && !su_ready(&s, w.scenery)); // it has not been loaded yet
	su_loaded(&s);
	OK(su_ready(&s, clouds) && su_ready(&s, lake) && su_ready(&s, -1) && !su_ready(&s, night));
	double t0 = w.t;
	for (int i = 1; i <= 24; i++) {
		step(0.0125);
		NEAR(s.view.a, i == 24 ? 0 : 1 - sc_ease((w.t - t0) / 0.30), 0.005);
		OK(s.view.px == (s.view.a > 0 ? old : NULL) && su_ready(&s, w.scenery) && s.veil == 0);
	}
	OK(FREED(old));
	t0 = w.t;
	for (int i = 1; i <= 48; i++) {
		step(0.01);
		NEAR(s.view.a, sc_ease((w.t - t0) / 0.48), 0.005);
		OK(s.view.a > 0 ? s.view.px == fresh && s.view.yaw == 0.3 : !s.view.px);
	}
	OK(s.view.a == 1 && which(&s.view) == clouds);
	// Gone again: 0.30 s, and then the room becomes darker instead (6.5).
	w.scenery = -1;
	step(0.15);
	NEAR(s.view.a, 1 - sc_ease(0.1 / 0.3), 1e-9); // after a pause it goes on where it was
	step(0.1);
	OK(s.view.px && s.veil == 0);
	step(0.1);
	OK(!s.view.px && s.veil == 0 && FREED(fresh));
	t0 = w.t;
	for (int i = 1; i <= 6; i++) {
		step(0.08);
		NEAR(s.veil, 0.5 * sc_ease((w.t - t0) / 0.48), 0.003);
	}
	NEAR(s.veil, 0.5, 1e-9);
	w.v = 0.8;
	step(FRAME);
	NEAR(s.veil, 0.8, 1e-9);
	// With a scenery the immersion is changed, too: it is taken back when there is to be none (6.6). What goes keeps its
	// opening until it is gone, what comes has the new one.
	for (int k = 0; k < 2; k++) {
		w.scenery = -1;
		after(1);
		shown(lake, 0.5, 0.3);
		double half = s.view.half;
		w.scenery = k ? clouds : -1;
		if (k) {
			step(FRAME);
			loaded();
		}
		w.v = k ? 0.3 : 0;
		t0 = w.t;
		for (int i = 1; i < 24; i++) {
			step(0.0125);
			NEAR(s.view.a, 1 - sc_ease((w.t - t0) / 0.30), 0.005);
			OK((s.view.px ? s.view.half == half : i > 20) && s.veil == 0);
		}
		step(0.0125);
		OK(!s.view.px && s.veil == 0);
		after(1);
		OK(which(&s.view) == (k ? clouds : -1) && s.veil == 0 && (!k || s.view.half < half));
	}
	su_free(&s);
}

// The room looks as before until the first picture is there: psl-shell has set the immersion to 0.5 by then (6.6).
static void
test_first(void)
{
	for (int k = 0; k < 4; k++) {
		begin(64);
		w.moves = k % 2 == 0;
		w.v = k < 2 ? 0 : 0.3;
		after(0.1);
		double dark = s.veil;
		NEAR(dark, w.v, 1e-9);
		w.scenery = night;
		step(FRAME);
		w.v = 0.5;
		after(1);
		NEAR(s.veil, dark, 1e-9);
		OK(!s.view.px && !su_ready(&s, w.scenery));
		w.v = 0.9;
		after(0.1);
		NEAR(s.veil, dark, 1e-9);
		w.v = 0.45;
		after(0.1);
		NEAR(s.veil, dark / 2, 1e-9); // it may become brighter
		w.v = 0.5;
		after(0.1);
		NEAR(s.veil, dark / 2, 1e-9);
		if (k == 2) { // somebody has thought better of it
			w.scenery = -1;
			double last = s.veil;
			for (int i = 0; i < 40; i++) {
				step(FRAME);
				OK(s.veil >= last && s.veil < last + 0.08);
				last = s.veil;
			}
			NEAR(s.veil, 0.5, 1e-9);
			w.scenery = night;
			step(FRAME);
		}
		loaded();
		if (!w.moves) {
			step(FRAME);
			OK(s.view.a == 1 && s.veil == 0 && which(&s.view) == night);
		} else {
			double last = s.veil;
			for (int i = 0; i < 60; i++) {
				step(FRAME);
				OK(s.veil <= last && s.veil * s.view.a == 0);
				last = s.veil;
			}
			OK(s.view.a == 1 && s.veil == 0 && which(&s.view) == night);
		}
		su_free(&s);
	}
}

static void
test_taken_back(void)
{
	begin(64);
	shown(lake, 0.5, 0);
	const uint32_t *old = s.view.px;
	// Before the other one is there: nothing happens at all.
	w.scenery = studio;
	step(FRAME);
	const uint32_t *next = computed();
	w.scenery = lake;
	step(FRAME);
	unsigned number;
	OK(s.view.px == old && s.view.a == 1 && su_ready(&s, w.scenery) && !su_fresh(&s, &number) && FREED(next));
	su_loaded(&s); // that came too late
	after(1);
	OK(s.view.px == old && s.view.a == 1);
	// On its way out it turns round where it is.
	w.scenery = studio;
	step(FRAME);
	loaded();
	step(0.1);
	step(0.05);
	double a = s.view.a;
	OK(a > 0.1 && a < 0.9);
	w.scenery = lake;
	step(0.001);
	NEAR(s.view.a, a, 0.01);
	step(0.05);
	OK(s.view.a > a && s.view.px == old);
	after(0.5);
	OK(s.view.a == 1 && s.view.px == old);
	// Something third instead: the first one stays until that is there.
	w.scenery = studio;
	step(FRAME);
	loaded();
	step(0.1);
	w.scenery = clouds;
	after(0.6);
	OK(s.view.a == 1 && s.view.px == old && !su_ready(&s, w.scenery));
	loaded();
	after(1);
	OK(s.view.a == 1 && which(&s.view) == clouds);
	su_free(&s);
}

// 6.4: its front is put where the user looks now, in step with everything else (3.11).
static void
test_recentered(void)
{
	begin(64);
	shown(lake, 0.6, 0.1);
	const uint32_t *px = s.view.px;
	w.yaw = 1.2;
	double t0 = w.t + 0.01; // the frame in which it happens
	for (int i = 1; i <= 120; i++) {
		step(0.01);
		double x = w.t - t0, a = x < 0.285 ? 1 - sc_ease((x + 0.01) / 0.30) : x < 0.605 ? 0 : sc_ease((x - 0.60) / 0.48);
		NEAR(s.view.a, a, 0.005);
		OK(!s.view.px || (s.view.px == px && s.view.yaw == (x < 0.5 ? 0.1 : 1.2)));
	}
	OK(s.view.a == 1);
	// Once more before it is over: the time begins again.
	w.yaw = 2;
	after(0.4);
	w.yaw = 3;
	t0 = w.t;
	step(FRAME);
	for (; w.t - t0 < 0.60;) {
		OK(!s.view.px);
		step(FRAME);
	}
	after(0.5);
	OK(s.view.a == 1 && s.view.yaw == 3);
	// The next picture gets there while the old one goes: it comes at the new place, at the same time as the windows.
	w.scenery = night;
	step(FRAME);
	computed();
	w.yaw = -1;
	t0 = w.t;
	step(0.1);
	su_loaded(&s);
	for (; w.t - t0 < 0.60;) {
		OK(!s.view.px || (s.view.px == px && s.view.yaw == 3));
		step(FRAME);
	}
	after(0.6);
	OK(s.view.a == 1 && s.view.yaw == -1 && which(&s.view) == night);
	// And when it is still computed: the old one comes back, at the new place.
	px = s.view.px;
	w.scenery = lake;
	step(FRAME);
	w.yaw = 0.5;
	after(1.1);
	OK(s.view.px == px && s.view.a == 1 && s.view.yaw == 0.5 && !su_ready(&s, w.scenery));
	// Nothing is seen: it is simply somewhere else.
	w.v = 0.01;
	after(0.1);
	w.v = 0.5; // what came into sight has its front where the user looks (6.6)
	w.yaw = -2;
	step(FRAME);
	OK(s.view.px == px && s.view.a == 1 && s.view.yaw == -2);
	// Without a picture there is no front: the darkness stays.
	w.scenery = -1;
	after(1);
	w.yaw = 1;
	for (int i = 0; i < 60; i++) {
		step(FRAME);
		NEAR(s.veil, 0.5, 1e-9);
	}
	su_free(&s);
}

// 6.3
static void
test_room(void)
{
	for (int k = 0; k < 2; k++) { // with a picture, with a dark room
		begin(64);
		shown(lake, 0.5, 0);
		if (k) {
			w.scenery = -1;
			after(1);
		}
		w.room = true;
		double t0 = w.t;
		for (int i = 1; i <= 30; i++) {
			step(0.01);
			NEAR(k ? s.veil / 0.5 : s.view.a, i == 30 ? 0 : 1 - sc_ease((w.t - t0) / 0.30), 0.005);
		}
		after(1);
		OK(!s.view.px && s.veil == 0);
		w.room = false;
		t0 = w.t;
		for (int i = 1; i <= 48; i++) {
			step(0.01);
			NEAR(k ? s.veil / 0.5 : s.view.a, sc_ease((w.t - t0) / 0.48), 0.005);
		}
		// Meanwhile somebody chooses another one: it is there when the user is back.
		w.room = true;
		after(0.5);
		w.scenery = night;
		w.yaw = 0.7;
		step(FRAME);
		loaded();
		after(0.05);
		w.room = false;
		after(0.5);
		OK(s.view.a == 1 && s.view.yaw == 0.7 && which(&s.view) == night);
		su_free(&s);
	}
}

// 3.11: while a recording stands no time passes. What is under way stays, what changes is at its end at once.
static void
test_still(void)
{
	begin(64);
	shown(lake, 0.5, 0);
	w.scenery = night;
	step(FRAME);
	loaded();
	step(0.1);
	double a = s.view.a;
	OK(a > 0 && a < 1);
	w.still = true;
	for (int i = 0; i < 10; i++) {
		step(i * 0.01);
	}
	OK(s.view.a == a);
	w.scenery = lake; // it may stay after all
	su_step(&s, &w);
	OK(s.view.a == 1 && which(&s.view) == lake);
	w.yaw = 1;
	su_step(&s, &w);
	OK(s.view.a == 1 && s.view.yaw == 1);
	w.scenery = clouds;
	su_step(&s, &w);
	OK(s.view.a == 1 && which(&s.view) == lake && !su_ready(&s, w.scenery));
	loaded();
	su_step(&s, &w);
	OK(s.view.a == 1 && which(&s.view) == clouds && su_ready(&s, w.scenery));
	w.room = true;
	su_step(&s, &w);
	OK(!s.view.px);
	w.room = false;
	su_step(&s, &w);
	OK(s.view.a == 1);
	w.scenery = -1;
	su_step(&s, &w);
	OK(!s.view.px && s.veil == 0.5);
	w.scenery = night;
	w.v = 0.9;
	su_step(&s, &w);
	NEAR(s.veil, 0.5, 1e-9);
	w.still = false;
	step(0.05);
	loaded();
	after(0.35);
	w.still = true;
	a = s.view.a;
	su_step(&s, &w);
	OK(a > 0 && a < 1 && s.view.a == a);
	w.moves = false; // the setting goes further than that
	su_step(&s, &w);
	OK(s.view.a == 1);
	su_free(&s);
}

static void
test_without_motion(void)
{
	begin(64);
	w.moves = false;
	w.v = 0.4;
	step(FRAME);
	OK(s.veil == 0.4);
	w.scenery = lake;
	step(FRAME);
	loaded();
	step(FRAME);
	OK(s.view.a == 1 && s.veil == 0 && which(&s.view) == lake);
	w.yaw = 2;
	step(FRAME);
	OK(s.view.a == 1 && s.view.yaw == 2);
	w.scenery = studio;
	step(FRAME);
	OK(which(&s.view) == lake);
	loaded();
	step(FRAME);
	OK(s.view.a == 1 && which(&s.view) == studio);
	w.room = true;
	step(FRAME);
	OK(!s.view.px && s.veil == 0);
	w.room = false;
	step(FRAME);
	OK(s.view.a == 1);
	w.scenery = -1;
	step(FRAME);
	OK(!s.view.px && s.veil == 0.4);
	// Switched off while something is under way
	w.moves = true;
	shown(lake, 0.4, 0);
	w.yaw = 1;
	step(0.1);
	OK(s.view.a < 1);
	w.moves = false;
	step(FRAME);
	OK(s.view.a == 1 && s.view.yaw == 1);
	su_free(&s);
}

/*
 * The pictures and those who hold them.
 */

static void
test_quick_choices(void)
{
	const int all[] = {lake, clouds, night, studio};
	begin(512);
	w.v = 0.5;
	for (int i = 0; i < 200; i++) { // much faster than they can be computed
		w.scenery = all[i % 4];
		step(0.001);
	}
	unsigned number, last = 0;
	const uint32_t *px = computed();
	OK(su_fresh(&s, &number) == px && number == 200);
	su_loaded(&s);
	after(1);
	OK(which(&s.view) == studio && su_number(&s) == number); // no row is one of the others
	for (int i = 0; i < 12; i++) { // some of them are complete, but nobody has loaded them
		w.scenery = all[i % 3];
		step(FRAME);
		if (i % 2) {
			px = computed();
			OK(su_fresh(&s, &number) && number != last && number != su_number(&s));
			OK(s.view.px && s.view.px != px);
			last = number;
		}
	}
	w.scenery = studio;
	step(FRAME);
	OK(FREED(px) && which(&s.view) == studio);
	w.scenery = -1;
	px = s.view.px;
	after(1);
	OK(FREED(px) && su_number(&s) == 0);
	su_free(&s);
	// It ends while a large picture is computed, with one that is shown, before anything was chosen.
	for (int i = 0; i < 12; i++) {
		begin(i % 3 ? 1024 : 64);
		if (i % 3 != 1) {
			shown(clouds, 1, 0);
		}
		w.scenery = i % 4 == 3 ? -1 : lake;
		step(FRAME);
		nanosleep(&(struct timespec){.tv_nsec = 300000 * i}, NULL);
		su_free(&s);
	}
	begin(64);
	su_free(&s);
}

static void
test_back_again(void)
{
	begin(64);
	w.keep = 60;
	shown(lake, 0.5, 0);
	for (int late = 0; late < 4; late++) { // psl-shell sends the immersion after the scenery: it comes with it, or some frames later
		w.scenery = -1;
		w.v = 0;
		after(1);
		OK(!s.view.px && s.veil == 0 && su_ready(&s, lake));
		w.scenery = lake;
		for (int i = 0; i < late; i++) {
			step(FRAME);
			OK(!s.view.px && su_number(&s));
		}
		w.v = 0.5;
		double before = 0;
		int between = 0;
		for (int i = 0; i < 40; i++, before = s.view.a) {
			step(FRAME);
			OK(s.view.a >= before && s.view.a - before < 0.1);
			between += s.view.a > 0 && s.view.a < 1;
		}
		OK(s.view.a == 1 && between > 20);
	}
	w.v = 0; // the crown: it was there all the time
	after(1);
	w.v = 0.5;
	step(FRAME);
	OK(s.view.a == 1);
	w.v = 0; // the dark room comes in the same way, with an immersion of its own
	after(1);
	w.scenery = -1;
	w.v = 0.6;
	for (double before = 0, i = 0; i < 40; i++, before = s.veil) {
		step(FRAME);
		OK(s.veil >= before && s.veil - before < 0.1);
	}
	OK(fabs(s.veil - 0.6) < 1e-9);
	for (int how = 0; how < 2; how++) { // nothing moves, or no time passes
		w.scenery = -1;
		w.v = 0;
		after(1);
		w.moves = how;
		w.still = how;
		w.scenery = lake;
		step(FRAME);
		w.v = 0.5;
		step(FRAME);
		OK(s.view.a == 1 && which(&s.view) == lake);
		w.moves = true;
		w.still = false;
		after(1);
		OK(s.view.a == 1);
	}
	su_free(&s);
}

// Whoever changes their mind does not wait: the last one stays for a while, and one that is being computed is not given up.
static void
test_last_one(void)
{
	begin(64);
	w.keep = 60;
	shown(lake, 0.5, 0);
	const unsigned first = su_number(&s);
	const uint32_t *px = s.view.px;
	for (int i = 0; i < 3; i++) {
		w.scenery = -1;
		after(i * 20 + 1);
		OK(!s.view.px && su_number(&s) == 0 && su_next(&s) == first && s.loaded);
		w.scenery = lake;
		step(FRAME);
		OK(su_ready(&s, lake));
		after(1);
		OK(s.view.px == px && s.view.a == 1 && su_number(&s) == first && su_next(&s) == 0);
	}
	w.scenery = night;
	step(FRAME);
	loaded();
	after(1);
	const unsigned second = su_number(&s);
	unsigned number;
	OK(which(&s.view) == night && su_next(&s) == first);
	w.scenery = lake; // and back, all the time
	step(FRAME);
	after(100);
	OK(s.view.px == px && which(&s.view) == lake && su_number(&s) == first && su_next(&s) == 0); // the night was over a minute later
	w.scenery = night;
	step(FRAME);
	OK(!su_ready(&s, night) && su_next(&s) > second);
	loaded();
	after(1);
	w.scenery = clouds; // there is only room for one of them
	step(FRAME);
	OK(FREED(px) && which(&s.view) == night && su_next(&s) > first);
	loaded();
	after(1);
	px = s.view.px;
	number = su_number(&s);
	w.scenery = -1; // the night was wanted before the clouds
	after(59.5);
	OK(su_next(&s) == number);
	after(1);
	OK(su_next(&s) == 0 && FREED(px));
	su_free(&s);
	// Before it is complete
	begin(512);
	w.keep = 60;
	w.v = 0.5;
	w.scenery = lake;
	step(FRAME);
	number = su_next(&s);
	for (int i = 0; i < 6; i++) {
		w.scenery = i % 2 ? lake : -1;
		step(FRAME);
		OK(su_next(&s) == number && !s.view.px);
	}
	loaded();
	after(1);
	OK(which(&s.view) == lake && su_number(&s) == number);
	const unsigned old = number;
	w.scenery = night;
	step(FRAME);
	OK(su_next(&s) == ++number);
	w.scenery = lake; // it was all right after all, and then it was not
	step(FRAME);
	OK(su_next(&s) == number && s.view.a == 1);
	w.scenery = -1;
	after(1);
	OK(su_number(&s) == 0 && su_next(&s) == old && su_ready(&s, lake));
	w.scenery = lake;
	after(1);
	w.scenery = night;
	step(FRAME);
	number = su_next(&s);
	w.scenery = -1; // the night was chosen last, and nobody has seen it yet
	after(1);
	OK(su_number(&s) == 0 && su_next(&s) == number);
	w.scenery = night;
	step(FRAME);
	loaded();
	after(1);
	OK(which(&s.view) == night && su_number(&s) == number && su_next(&s) == 0);
	// Without a wish to keep anything
	w.scenery = -1;
	w.moves = false;
	w.keep = 0;
	step(FRAME);
	OK(su_number(&s) == 0 && su_next(&s) == 0);
	su_free(&s);
}

static void *
reader(void *arg)
{
	const uint32_t *px = arg;
	bool *right = malloc(sizeof(*right));
	*right = true;
	for (int i = 0; i < 20; i++) {
		nanosleep(&(struct timespec){.tv_nsec = 2000000}, NULL);
		*right = *right && !memcmp(px, whole(lake, 64), 64 * 32 * 4);
	}
	su_drop(px);
	return right;
}

static void
test_kept(void) // by somebody who draws them in another thread (8.8)
{
	begin(64);
	shown(lake, 0.5, 0);
	const uint32_t *px = s.view.px;
	pthread_t t;
	void *right;
	OK(which(&s.view) == lake); // all of them are there before the other thread looks for them
	su_keep(px);
	OK(pthread_create(&t, NULL, reader, (void *)(uintptr_t)px) == 0);
	w.scenery = -1;
	after(0.5);
	OK(!s.view.px);
	su_free(&s);
	pthread_join(t, &right);
	OK(*(bool *)right && FREED(px));
	free(right);
}

/*
 * Somebody who cannot make up their mind.
 */

static void
test_walk(void)
{
	double steepest = 0;
	int changes = 0, waits = 0, turns = 0;
	for (int i = 0; i < 1000; i++) {
		steepest = fmax(steepest, (sc_ease((i + 1) / 1000.0) - sc_ease(i / 1000.0)) * 1000);
	}
	begin(64);
	for (long n = 0; n < 100000 && failures < 20; n++) {
		struct su_view was = s.view;
		double veil = s.veil, dark = w.v, room = s.room.v;
		bool calm = n % 1000 > 850, sudden = false, chosen = false;
		if (!calm && dice(0, 1) < 0.02) {
			w.scenery = (int)floor(dice(-1, 4));
			chosen = true;
		}
		if (!calm && dice(0, 1) < 0.02) {
			w.v = dice(-0.3, 1.3);
			w.v = fmin(fmax(w.v, 0), 1);
			w.yaw = dice(0, 1) < 0.5 && dark < SC_SEEN && w.v >= SC_SEEN ? dice(-3, 3) : w.yaw; // into sight
		}
		if (!calm && dice(0, 1) < 0.005) {
			w.yaw = dice(-3, 3);
			turns++;
		}
		w.room = calm ? n % 7000 > 6000 : dice(0, 1) < 0.01 ? !w.room : w.room;
		w.moves = calm ? n % 3000 < 2000 : dice(0, 1) < 0.005 ? !w.moves : w.moves;
		w.still = !calm && (dice(0, 1) < 0.01 ? !w.still : w.still);
		w.keep = n / 1000 % 3 * 0.8;
		unsigned number;
		if (s.next && !s.loaded && dice(0, 1) < (calm ? 0.3 : 0.05)) {
			computed();
			OK(su_fresh(&s, &number));
			su_loaded(&s);
		}
		double dt = w.still ? 0 : dice(0, 1) < 0.01 ? dice(0, 3) : FRAME;
		step(dt);
		sudden = !w.moves || w.still;
		const struct su_view *v = &s.view;
		double way = steepest * fmin(dt, 0.1) / 0.30 + 0.01;
		// Whatever is seen goes and comes, and is not somewhere else all of a sudden.
		OK((v->px ? v->a > 1 / 255.0 && (v->a < 1 - 1 / 255.0 || v->a == 1) : v->a == 0));
		OK(s.veil >= 0 && s.veil <= w.v + 1e-12 && (!v->px || s.veil == 0));
		if (was.px && v->px && !sudden) {
			OK(v->px == was.px && v->yaw == was.yaw && fabs(v->a - was.a) < 2 * way);
		} else if (was.px && !v->px && !sudden) {
			OK(was.a < 2 * way || w.v < SC_SEEN);
		} else if (!was.px && v->px && !sudden) {
			OK(v->a < 2 * way || dark < SC_SEEN);
			changes++;
		}
		// While the first picture is awaited the room does not become darker, but for the way back from looking at it.
		if (!s.shown && !su_ready(&s, w.scenery)) {
			OK(s.veil <= veil + 1e-12 || s.room.v > room);
			waits++;
		}
		OK(!chosen || su_ready(&s, w.scenery) || s.next);
		if (n % 1000 == 999) { // about two seconds after the last change it is as it was wanted
			if (w.scenery >= 0) {
				OK(su_ready(&s, w.scenery) && s.veil == 0);
				OK(which(v) == (w.room || w.v < SC_SEEN ? -1 : w.scenery));
				OK(!v->px || (v->a == 1 && v->yaw == w.yaw));
			} else {
				OK(!v->px && fabs(s.veil - (w.room || w.v < 0.004 ? 0 : w.v)) < 0.01);
			}
		}
	}
	su_free(&s);
	OK(changes > 100 && waits > 100 && turns > 100);
	printf("  %d times something has come, %d frames before the first picture, %d times the view was recentered\n", changes, waits,
	       turns);
}

int
main(int argc, char *argv[])
{
	static const struct
	{
		const char *name;
		void (*run)(void);
	} groups[] = {
	    {"6.6 how far it is open", test_opening},
	    {"8.4 the two layers", test_layers},
	    {"6.6 the right way round", test_turned},
	    {"6.6 one in place of another one", test_change},
	    {"6.6 before the first one is there", test_first},
	    {"6.6 taken back", test_taken_back},
	    {"6.4 the view is recentered", test_recentered},
	    {"6.3 looking at the room", test_room},
	    {"3.11 while a recording stands", test_still},
	    {"3.11 without motion", test_without_motion},
	    {"6.6 quick choices, and the end", test_quick_choices},
	    {"6.6 the last one stays for a while", test_last_one},
	    {"6.6 and fades in when it comes back", test_back_again},
	    {"8.8 pictures that are kept", test_kept},
	    {"6.6 a random walk", test_walk},
	};
	int bad = 0;
	lake = env_find("lake"), clouds = env_find("clouds"), night = env_find("night"), studio = env_find("studio");
	for (unsigned i = 0; i < sizeof(groups) / sizeof(groups[0]); i++) {
		if (argc > 1 && argv[1][0] && !strstr(groups[i].name, argv[1])) {
			continue;
		}
		group = groups[i].name;
		checks = failures = 0;
		groups[i].run();
		printf("%s: surroundings %s, %d checks\n", failures ? "FAIL" : "PASS", group, checks);
		bad += failures > 0;
	}
	return bad > 0;
}
