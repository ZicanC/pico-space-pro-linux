// SPDX-License-Identifier: BSL-1.0
// Tests of photo.c. Usage: test_photo FOLDER (the pictures are written into a new folder in it, which is taken away again)
#define _GNU_SOURCE
#include "../../src/psl-spaced/photo.h"

#include <dirent.h>
#include <errno.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define COUNT(a) ((int)(sizeof(a) / sizeof((a)[0])))
#define BYTES (PHOTO_W * PHOTO_H * 3)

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

static unsigned seed = 11;
static double
rnd(double a, double b)
{
	seed = seed * 1103515245u + 12345u;
	return a + (b - a) * ((seed >> 8 & 0xffff) / 65535.0);
}

static double
now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec * 1e-9;
}

static void
turn(double yaw, double pitch, double roll, double q[4]) // roll: the head to its left shoulder
{
	double cy = cos(yaw / 2), sy = sin(yaw / 2), cp = cos(pitch / 2), sp = sin(pitch / 2), w = cos(roll / 2), z = sin(roll / 2);
	const double t[4] = {cy * sp, sy * cp, -sy * sp, cy * cp};
	q[0] = t[0] * w + t[1] * z, q[1] = t[1] * w - t[0] * z, q[2] = t[2] * w + t[3] * z, q[3] = t[3] * w - t[2] * z;
}

static void
rotate(const double q[4], double x, double y, double z, double o[3])
{
	const double t[3] = {2 * (q[1] * z - q[2] * y), 2 * (q[2] * x - q[0] * z), 2 * (q[0] * y - q[1] * x)};
	o[0] = x + q[3] * t[0] + q[1] * t[2] - q[2] * t[1];
	o[1] = y + q[3] * t[1] + q[2] * t[0] - q[0] * t[2];
	o[2] = z + q[3] * t[2] + q[0] * t[1] - q[1] * t[0];
}

// One more rectangle of this colour, w x h pixels, so many metres in this direction from the head, facing it
static void
add(struct photo *o, uint32_t colour, int w, int h, const double d[3], double far, double wide)
{
	struct fl_image i = {.px = malloc((size_t)(w * h) * 4), .w = w, .h = h};
	for (int k = 0; k < w * h; k++) {
		i.px[k] = colour;
	}
	o->images[o->n] = i;
	struct fl_quad *q = &o->quads[o->n++];
	*q = (struct fl_quad){.tw = w, .th = h, .w = wide, .h = wide * h / w};
	for (int k = 0; k < 3; k++) {
		q->p[k] = o->p[k] + far * d[k];
	}
	turn(atan2(-d[0], -d[2]), asin(fmin(fmax(d[1], -1), 1)), 0, q->q);
}

static uint8_t *
load(const char *file) // the pixels; NULL: it is not there, or not whole
{
	static const char head[] = "P6\n2048 1536\n255\n";
	char got[sizeof(head)] = "";
	uint8_t *px = malloc(BYTES + 1);
	FILE *f = fopen(file, "rb");
	bool ok = f && fread(got, 1, sizeof(head) - 1, f) == sizeof(head) - 1 && !strcmp(got, head) && fread(px, 1, BYTES + 1, f) == BYTES;
	if (f) {
		fclose(f);
	}
	if (!ok) {
		free(px);
		px = NULL;
	}
	return px;
}

static uint8_t *
take(const struct photo *o, const char *file)
{
	const char *told, *why;
	CHECK(photo_start(file, o), "it does not start");
	CHECK(photo_done(true, &told, &why) && !why && !strcmp(told, file), "it ends with %s", why);
	uint8_t *px = load(file);
	CHECK(px, "there is no picture");
	unlink(file);
	return px;
}

static bool
is(const uint8_t *px, double x, double y, uint32_t colour) // the pixel around this place
{
	const uint8_t *p = px + 3 * ((int)y * PHOTO_W + (int)x);
	return x >= 0 && y >= 0 && x < PHOTO_W && y < PHOTO_H &&
	       ((uint32_t)p[0] << 16 | (uint32_t)p[1] << 8 | p[2]) == (colour & 0xffffff);
}

static int
files(const char *folder) // in it, whatever they are called
{
	int n = 0;
	DIR *d = opendir(folder);
	for (struct dirent *e = d ? readdir(d) : NULL; e; e = readdir(d)) {
		n += e->d_name[0] != '.';
	}
	if (d) {
		closedir(d);
	}
	return n;
}

// In the place of surround.c: whoever is the last one to drop a picture frees it. The number of hands is in front of it
static atomic_int *
hands(const uint32_t *px)
{
	return (atomic_int *)(void *)(uintptr_t)(px - 4);
}

void
su_keep(const uint32_t *px)
{
	atomic_fetch_add(hands(px), 1);
}

void
su_drop(const uint32_t *px)
{
	if (atomic_fetch_sub(hands(px), 1) == 1) {
		free(hands(px));
	}
}

static uint32_t *
scenery(int w, int h) // every pixel another colour than the one beside it
{
	uint32_t *px = (uint32_t *)malloc((size_t)(w * h) * 4 + 16) + 4;
	atomic_init(hands(px), 1);
	for (int k = 0; k < w * h; k++) {
		px[k] = 0xff000000u | (uint32_t)rnd(0, 0xffffff);
	}
	return px;
}

// What a photo of it has to be like: the same drawn here by way of flat.c; e: from where. The eye stands where the plain room
// behind it all is right.
static bool
same(const struct photo *o, const struct fl_eye *e, const uint8_t *px)
{
	struct photo mine = *o;
	struct fl f = {.dark = o->dark};
	struct fl_eye there = {.p = {0, 1.6, 0}, .up = e->up, .down = e->down};
	int wrong = 0;
	memcpy(there.q, e->q, sizeof(there.q));
	for (int i = 0; i < mine.n; i++) {
		mine.quads[i].img = &mine.images[i];
		for (int k = 0; k < 3; k++) {
			mine.quads[i].p[k] += there.p[k] - e->p[k];
		}
	}
	fl_size(&f, PHOTO_W, PHOTO_H);
	fl_look(&f, &there);
	fl_surround(&f, &o->around);
	fl_frame(&f, mine.quads, mine.n);
	for (int k = 0; k < PHOTO_W * PHOTO_H; k++) {
		wrong += ((uint32_t)px[3 * k] << 16 | (uint32_t)px[3 * k + 1] << 8 | px[3 * k + 2]) != (f.px[k] & 0xffffff);
	}
	fl_free(&f);
	return wrong == 0;
}

static struct photo
again(const struct photo *o) // with pictures of its own: those of o are freed by the photo
{
	struct photo n = *o;
	for (int i = 0; i < o->n; i++) {
		size_t size = (size_t)(o->images[i].w * o->images[i].h) * 4;
		n.images[i].px = malloc(size);
		memcpy(n.images[i].px, o->images[i].px, size);
	}
	return n;
}

static void
drop(struct photo *o)
{
	for (int i = 0; i < o->n; i++) {
		free(o->images[i].px);
	}
}

int
main(int argc, char **argv)
{
	const double pi = SU_PI;
	const uint32_t red = 0xffe02010, green = 0xff20c030, blue = 0xff2040d0, white = 0xffffffff;
	char dir[512], file[600];
	snprintf(dir, sizeof(dir), "%s/pictures.XXXXXX", argc > 1 ? argv[1] : ".");
	if (!mkdtemp(dir)) {
		perror(dir);
		return 1;
	}
	snprintf(file, sizeof(file), "%s/view.ppm", dir);
	begin("photo: from between the eyes, upright, 90 degrees");
	for (int round = 0; round < 14; round++) {
		struct photo o = {.p = {rnd(-1, 1), rnd(0.8, 1.9), rnd(-1, 1)}};
		double yaw = rnd(-pi, pi), pitch = rnd(-1.2, 1.2), roll = round % 7 ? rnd(-1.7, 1.7) : 0, level[4], d[3];
		turn(yaw, pitch, roll, o.q);
		turn(yaw, pitch, 0, level);
		static const double at[][2] = {{0, 0}, {0, 0.6}, {0.9, 0}, {-0.95, -0.7}}; // tangents: to the right, upwards
		const uint32_t colour[] = {white, red, green, blue};
		for (int k = 0; k < COUNT(at); k++) {
			double n = sqrt(1 + at[k][0] * at[k][0] + at[k][1] * at[k][1]);
			rotate(level, at[k][0] / n, at[k][1] / n, -1 / n, d);
			add(&o, colour[k], 8, 8, d, 1 + k * 0.3, 0.02);
		}
		uint8_t *px = take(&o, file);
		for (int k = 0; px && k < COUNT(at); k++) {
			CHECK(is(px, PHOTO_W * (0.5 + at[k][0] / 2), PHOTO_H / 2 - at[k][1] * PHOTO_W / 2, colour[k]),
			      "round %d (%.2f %.2f %.2f): %d is somewhere else", round, yaw, pitch, roll, k);
		}
		free(px);
	}

	begin("photo: almost straight up or down it is turned like the head");
	for (int round = 0; round < 8; round++) {
		struct photo o = {.p = {0, 1.6, 0}};
		double d[3], pitch = (round & 1 ? -1 : 1) * (pi / 2 + (round / 2 - 1) * 0.1); // before it, in it, beyond it
		turn(rnd(-pi, pi), pitch, 0.3, o.q);
		rotate(o.q, 0, 0, -1, d);
		add(&o, white, 8, 8, d, 1, 0.02);
		rotate(o.q, 0, sqrt(0.2), -sqrt(0.8), d); // above it
		add(&o, red, 8, 8, d, 1.2, 0.02);
		uint8_t *px = take(&o, file);
		CHECK(px && is(px, PHOTO_W / 2, PHOTO_H / 2, white) && is(px, PHOTO_W / 2, PHOTO_H / 2 - PHOTO_W / 4, red), "pitch %.2f", pitch);
		free(px);
	}

	uint32_t *around = scenery(256, 128);
	struct photo scene = {.p = {0.1, 1.5, 0.2}, .around = {around, 256, 128, 0.4, 0.9, 0.2, 1}, .dark = 0.3};
	struct fl_eye eye = {.p = {0.1, 1.5, 0.2}, .up = 0.75, .down = 0.75};
	turn(0.3, -0.2, 0.5, scene.q);
	turn(0.3, -0.2, 0, eye.q);
	for (int k = 0; k < 5; k++) { // one over the other
		double d[3];
		rotate(eye.q, k * 0.15 - 0.3, 0.1, -0.95, d);
		add(&scene, (uint32_t[]){red, green, 0x80402010, blue, 0x40101010}[k], 300, 200, d, 1.6 - 0.1 * k, 0.5);
		scene.quads[k].fade = k == 3 ? 0.6 : 0;
		scene.quads[k].shade = k == 1 ? 0.55 : 0;
	}

	begin("photo: like the same drawn here");
	{
		struct photo o = again(&scene);
		uint8_t *px = take(&o, file);
		CHECK(px && same(&scene, &eye, px), "it is something else");
		// without anything, in the empty room and in the dark
		struct photo none = {.p = {0, 1.6, 0}, .q = {0, 0, 0, 1}}, dark = {.p = {0, 1.6, 0}, .q = {0, 0, 0, 1}, .dark = 1};
		const struct fl_eye ahead = {.p = {0, 1.6, 0}, .q = {0, 0, 0, 1}, .up = 0.75, .down = 0.75};
		uint8_t *empty = take(&none, file), *black = take(&dark, file);
		CHECK(empty && same(&none, &ahead, empty) && !is(empty, 100, 100, 0), "the empty room is something else");
		CHECK(black && is(black, 100, 100, 0) && is(black, 1024, 768, 0) && !memcmp(black, black + 3, BYTES - 3), "it is not dark");
		free(px), free(empty), free(black);
	}

	begin("photo: the room behind it goes along with the head");
	{
		static const double at[][3] = {{0, 1.6, 0}, {3, 1.6, 2}, {0, 3, 0}, {0, -0.05, 0}, {-40, 1.2, 7}};
		uint8_t *first = NULL;
		for (int k = 0; k < COUNT(at); k++) {
			struct photo o = {.p = {at[k][0], at[k][1], at[k][2]}}, moved = {.p = {at[k][0], at[k][1], at[k][2]}};
			const double ahead[3] = {0, 0, -1};
			turn(0.4, -0.3, 0, o.q);
			memcpy(moved.q, o.q, sizeof(moved.q));
			uint8_t *px = take(&o, file);
			CHECK(px && (!first || !memcmp(first, px, BYTES)), "from %g %g %g it is another one", at[k][0], at[k][1], at[k][2]);
			first = first ? first : px;
			add(&moved, red, 8, 8, ahead, 1.5, 0.5);
			uint8_t *with = take(&moved, file);
			int reds = 0, others = 0;
			for (int i = 0; px && with && i < PHOTO_W * PHOTO_H; i++) {
				bool one = is(with, i % PHOTO_W, i / PHOTO_W, red);
				reds += one;
				others += !one && memcmp(px + 3 * i, with + 3 * i, 3) != 0;
			}
			CHECK(reds > 40000 && others < 4000, "from %g %g %g: %d are red, %d are something else", at[k][0], at[k][1], at[k][2], reds, others);
			free(with);
			if (px != first) {
				free(px);
			}
		}
		free(first);
	}

	begin("photo: one at a time");
	{
		const char *told, *why;
		char other[600];
		struct photo a = again(&scene), b = again(&scene), c = again(&scene);
		snprintf(other, sizeof(other), "%s/other.ppm", dir);
		CHECK(!photo_busy() && !photo_done(false, &told, &why) && !photo_done(true, &told, &why), "there is one already");
		CHECK(photo_start(file, &a) && photo_busy(), "it does not start");
		CHECK(!photo_start(other, &b), "there are two");
		// The file is not there until it is whole
		struct stat st;
		double end = now() + 60;
		int early = 0, loops = 0;
		while (!photo_done(false, &told, &why) && now() < end) {
			CHECK(photo_busy(), "it is not finished and not busy");
			early += stat(file, &st) == 0 && st.st_size != BYTES + 17;
			loops++;
		}
		CHECK(loops > 0 && early == 0, "%d times of %d it was there and not whole", early, loops);
		CHECK(!photo_busy() && !why && !strcmp(told, file), "it ends with %s for %s", why, told);
		CHECK(!photo_done(true, &told, &why), "it ends twice");
		CHECK(files(dir) == 1, "%d files", files(dir));
		CHECK(photo_start(file, &c) && photo_done(true, &told, &why) && !why, "no second one after it"); // in the place of the first one
		CHECK(files(dir) == 1, "%d files", files(dir));
		unlink(file);
	}

	begin("photo: a file that cannot be written");
	{
		const char *told, *why;
		char nowhere[600];
		struct photo a = again(&scene), b = again(&scene);
		snprintf(nowhere, sizeof(nowhere), "%s/no/such.ppm", dir);
		CHECK(photo_start(nowhere, &a) && photo_done(true, &told, &why) && why, "it has been written");
		CHECK(errno == ENOENT && !strcmp(why, "write") && !strcmp(told, nowhere), "%s, %s: %s", told, why, strerror(errno));
		mkdir(file, 0700); // a folder has this name
		CHECK(photo_start(file, &b) && photo_done(true, &told, &why) && why && !strcmp(why, "write"), "it has been written over a folder");
		CHECK(files(dir) == 1, "%d files", files(dir));
		rmdir(file);
	}

	begin("photo: what is around the user is there until it is drawn");
	{
		const char *told, *why;
		struct photo a = again(&scene), b = again(&scene);
		uint32_t *px = scenery(256, 128);
		memcpy(px, around, 256 * 128 * 4);
		a.around.px = px;
		CHECK(photo_start(file, &a), "it does not start");
		su_drop(px); // the user has chosen another one
		CHECK(photo_done(true, &told, &why) && !why, "it ends with %s", why);
		uint8_t *got = load(file);
		CHECK(got && same(&scene, &eye, got), "it is something else");
		free(got);
		// the program ends while one is made
		CHECK(photo_start(file, &b), "it does not start");
		photo_stop();
		CHECK(!photo_busy() && files(dir) == 1, "it has not waited, %d files", files(dir));
		got = load(file);
		CHECK(got, "the last one is not whole");
		free(got);
		unlink(file);
		photo_stop();
	}

	begin("photo: while somebody else draws");
	{
		const char *told, *why;
		struct fl f = {0};
		struct photo mine = scene;
		struct su_view v = scene.around;
		uint32_t *want[2] = {malloc(500 * 400 * 4), malloc(500 * 400 * 4)};
		int wrong = 0, frames = 0;
		for (int i = 0; i < mine.n; i++) {
			mine.quads[i].img = &mine.images[i];
		}
		fl_size(&f, 500, 400);
		fl_look(&f, &eye);
		for (int k = 0; k < 2; k++) {
			v.half = 1 + k;
			fl_surround(&f, &v);
			fl_frame(&f, mine.quads, 3 + k);
			memcpy(want[k], f.px, 500 * 400 * 4);
		}
		struct photo o = again(&scene);
		CHECK(photo_start(file, &o), "it does not start");
		double t = now(), most = 0;
		bool done = false;
		for (; !done && now() < t + 60; frames++) {
			double t0 = now();
			v.half = 1 + (frames & 1);
			fl_surround(&f, &v);
			fl_frame(&f, mine.quads, 3 + (frames & 1));
			wrong += memcmp(want[frames & 1], f.px, 500 * 400 * 4) != 0;
			most = fmax(most, now() - t0);
			done = photo_done(false, &told, &why);
		}
		CHECK(done && !why, "it does not end");
		CHECK(frames > 1 && wrong == 0, "%d of %d pictures are wrong", wrong, frames);
		uint8_t *px = load(file);
		CHECK(px && same(&scene, &eye, px), "the photo is wrong");
		printf("a photo took %.0f ms, %d pictures of another view meanwhile, %.1f ms at most\n", 1000 * (now() - t), frames, 1000 * most);
		unlink(file);
		fl_free(&f);
		free(px), free(want[0]), free(want[1]);
	}
	drop(&scene);
	CHECK(atomic_load(hands(around)) == 1, "%d others still have what is around the user", atomic_load(hands(around)) - 1);
	su_drop(around);
	CHECK(files(dir) == 0, "%d files are left", files(dir));
	rmdir(dir);
	begin(NULL);
	return bad != 0;
}
