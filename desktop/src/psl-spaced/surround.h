// SPDX-License-Identifier: BSL-1.0
/*
 * surround - what is seen of the picture around the user: which one, where its front is, how far it is open
 * (docs/05-shell.md 6.5 to 6.7). A few threads in the background compute the pictures. It knows nothing of OpenXR:
 * shell.h makes layers of it, flat.c draws it.
 */
#ifndef PSL_SURROUND_H
#define PSL_SURROUND_H

#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>

#define SU_PI 3.14159265358979323846
#define SU_THREADS 4
#define SU_SOFT 137 // so many rows of the largest picture, 4096 x 2048, are the 12 degrees in which the opening fades out

struct su_view // in this frame
{
	const uint32_t *px; // as env_rows() makes it with ENV_POLE_AHEAD; NULL: there is nothing around the user
	int w, h;
	double yaw;  // its front, radians to the left of -Z
	double half; // half angle of the opening, radians; SU_PI: it is all around
	double edge; // so far inside of the opening it begins to fade out, radians; 0: it does not
	double a;    // how much of it is seen: less than 1 while one picture takes the place of another one
};

// How much is seen at an angle from its front, 0 ... 1.
static inline double
su_opacity(const struct su_view *v, double angle)
{
	if (angle >= v->half) {
		return v->half >= SU_PI ? v->a : 0;
	}
	double s = v->edge > 0 ? fmin((v->half - angle) / v->edge, 1) : 1;
	return v->a * s * s * (3 - 2 * s);
}

// The pixels of a view are there until the next su_step(). Whoever needs them longer, in another thread for instance, keeps
// them before that and drops them afterwards. Any thread may drop them.
void su_keep(const uint32_t *px);
void su_drop(const uint32_t *px);

struct su_want // what the rules and the settings say in this frame
{
	double t;    // sc.t
	bool still;  // no time passes: what is under way stays, what changes is at its end at once (3.11)
	bool moves;  // one thing fades out before the next one fades in
	int scenery; // as env_find() says; -1: none
	double v;    // the immersion that is drawn (6.5, 6.7)
	double yaw;  // of the front, radians
	bool room;   // the user looks at the room (6.3)
	double keep; // so many seconds a picture stays when nobody wants it any more
};

struct su_fade // how much of something is seen
{
	bool in;
	double x, len; // how much of the time has passed, 0 ... 1; how long it takes
	double v;
};

struct su_pic;

struct su
{
	int w, h; // of the pictures
	struct su_view view;
	double veil; // how black the room is, 0 ... 1: that is what immersion does without a picture (6.5)

	double t, v, front;          // in the last frame: time, immersion, front
	struct su_pic *shown, *next; // next: it is computed, it waits for its turn, or it has had it. NULL: none
	bool loaded;                 // next can be drawn
	unsigned count;              // of all pictures until now
	double yaw;                  // the front of the one that is shown
	double hold;                 // nothing fades in before this time
	double taken;                // when the last one took the place of another one
	struct su_fade pic, room;    // of what is shown; of all of it (6.3)

	uint8_t alpha[SU_SOFT], soft[SU_SOFT][256]; // from the edge inwards: opacity, and colours multiplied with it (8.4)
	int edge;                                   // rows of them

	pthread_t threads[SU_THREADS];
	int nthreads;
	pthread_mutex_t lock;
	pthread_cond_t wake;
	struct su_pic *job; // under the lock: the picture that has rows nobody has begun with
	bool over;          // under the lock
};

void su_init(struct su *s, int w); // of the pictures: a power of two up to 4096; they are half as high
void su_step(struct su *s, const struct su_want *w);
void su_free(struct su *s); // also while a picture is computed
bool su_ready(const struct su *s, int scenery); // its picture is there, or it needs none

// A picture that has been computed and has to be loaded before it can be shown: its pixels, or NULL. Every picture has another
// number; when a new one comes in between, the old one is not needed any more.
const uint32_t *su_fresh(const struct su *s, unsigned *number);
void su_loaded(struct su *s);
unsigned su_number(const struct su *s); // of the one that is shown; 0: none
unsigned su_next(const struct su *s);   // of the other one, that comes next or was shown last; 0: none

/*
 * The same as two layers (8.4): an opaque inside and a soft ring around it. The pole of a layer is the front of the picture,
 * a row of its image is one of the picture. Both show whole rows, so they meet without a gap. The columns run the other way
 * round than in the picture. All around an image is a rim of one pixel, for the filter of the runtime.
 */
struct su_part
{
	int y0, y1;          // rows of the picture; none when they are the same
	double upper, lower; // the angles of their edges: pi / 2 is the front, -pi / 2 behind the user
};

void su_parts(const struct su_view *v, struct su_part *inside, struct su_part *ring);
void su_turn(double yaw, double q[4]); // how both are turned

// Row y of an image without its rim, with one more pixel at both ends: w + 2. open: so many rows are seen of the picture, the
// last ones fade out; 0: all of it is opaque. y may be one row outside of the picture, or outside of what is open.
void su_row(const struct su *s, const uint32_t *px, int y, int open, uint32_t *out);

#endif
