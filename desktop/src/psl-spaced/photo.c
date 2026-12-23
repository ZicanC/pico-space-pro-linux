// SPDX-License-Identifier: BSL-1.0
#define _GNU_SOURCE
#include "photo.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define STEEP 0.26 // the sine of 15 degrees

static struct
{
	struct photo of;
	char *file;
	const char *why;
	int error;
	pthread_t thread;
	bool running;     // it has been started, and photo_done() has not told its end yet
	atomic_bool done; // the thread needs nothing any more
} job;

// Looks where the head looks, but upright. So near to straight up or down nothing says what is upright: there it is turned as
// the head is, and is not upside down when the head has gone a little beyond.
static struct fl_eye
eye_of(const double p[3], const double q[4])
{
	const double tall = (double)PHOTO_H / PHOTO_W;
	struct fl_eye e = {.p = {p[0], p[1], p[2]}, .q = {q[0], q[1], q[2], q[3]}, .up = tall, .down = tall};
	const double back[3] = {2 * (q[0] * q[2] + q[1] * q[3]), 2 * (q[1] * q[2] - q[0] * q[3]), 1 - 2 * (q[0] * q[0] + q[1] * q[1])};
	double level = hypot(back[0], back[2]);
	if (level > STEEP) {
		double yaw = atan2(back[0], back[2]) / 2, pitch = -atan2(back[1], level) / 2;
		e.q[0] = cos(yaw) * sin(pitch);
		e.q[1] = sin(yaw) * cos(pitch);
		e.q[2] = -sin(yaw) * sin(pitch);
		e.q[3] = cos(yaw) * cos(pitch);
	}
	return e;
}

// Under another name at first: whoever waits for the file finds all of it or nothing.
static bool
save(const struct fl *f, const char *file)
{
	static uint8_t row[PHOTO_W * 3];
	char *part = NULL;
	if (asprintf(&part, "%s.XXXXXX", file) < 0) {
		return false;
	}
	int fd = mkostemp(part, O_CLOEXEC);
	FILE *o = fd >= 0 ? fdopen(fd, "wb") : NULL;
	bool ok = o && fprintf(o, "P6\n%d %d\n255\n", f->w, f->h) > 0;
	for (int y = 0; ok && y < f->h; y++) {
		const uint32_t *px = f->px + (size_t)y * (size_t)f->w;
		for (int x = 0; x < f->w; x++) {
			row[3 * x] = (uint8_t)(px[x] >> 16);
			row[3 * x + 1] = (uint8_t)(px[x] >> 8);
			row[3 * x + 2] = (uint8_t)px[x];
		}
		ok = fwrite(row, 3, (size_t)f->w, o) == (size_t)f->w;
	}
	if (o) {
		ok = fclose(o) == 0 && ok;
	} else if (fd >= 0) {
		close(fd);
	}
	ok = ok && rename(part, file) == 0;
	int error = errno;
	if (!ok && fd >= 0) {
		unlink(part);
	}
	free(part);
	errno = error;
	return ok;
}

static void
drop(const struct photo *o) // all that is to be seen
{
	for (int i = 0; i < o->n; i++) {
		free(o->images[i].px);
	}
	if (o->around.px) {
		su_drop(o->around.px);
	}
}

static void *
work(void *arg)
{
	struct photo *o = &job.of;
	struct fl_eye eye = eye_of(o->p, o->q);
	struct fl f = {.dark = o->dark};
	const double way[3] = {-o->p[0], FL_EYES - o->p[1], -o->p[2]};
	for (int k = 0; k < 3; k++) { // the head may be anywhere, but the plain room is only right around this place
		eye.p[k] += way[k];
		for (int i = 0; i < o->n; i++) {
			o->quads[i].p[k] += way[k];
		}
	}
	bool room = fl_size(&f, PHOTO_W, PHOTO_H);
	if (room) {
		fl_look(&f, &eye);
		fl_surround(&f, &o->around);
		fl_frame(&f, o->quads, o->n);
	}
	drop(o);
	job.why = !room ? "memory" : save(&f, job.file) ? NULL : "write";
	job.error = errno;
	fl_free(&f);
	atomic_store(&job.done, true);
	return arg;
}

bool
photo_busy(void)
{
	return job.running;
}

bool
photo_start(const char *file, const struct photo *of)
{
	int error = EBUSY;
	if (of->around.px) {
		su_keep(of->around.px);
	}
	if (!job.running) {
		job.of = *of;
		for (int i = 0; i < of->n; i++) {
			job.of.quads[i].img = &job.of.images[i];
		}
		free(job.file);
		job.file = strdup(file);
		atomic_store(&job.done, false);
		error = job.file ? pthread_create(&job.thread, NULL, work, NULL) : ENOMEM;
		job.running = error == 0;
	}
	if (error) {
		drop(of);
		errno = error;
	}
	return !error;
}

bool
photo_done(bool wait, const char **file, const char **why)
{
	if (!job.running || (!wait && !atomic_load(&job.done))) {
		return false;
	}
	pthread_join(job.thread, NULL);
	job.running = false;
	*file = job.file;
	*why = job.why;
	errno = job.error;
	return true;
}

void
photo_stop(void)
{
	const char *file, *why;
	photo_done(true, &file, &why);
	free(job.file);
	job.file = NULL;
}
