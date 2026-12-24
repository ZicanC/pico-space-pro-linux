// SPDX-License-Identifier: BSL-1.0
#define _GNU_SOURCE
#include "surround.h"
#include "environment.h"
#include "shell_core.h"

#include <stdatomic.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <unistd.h>

#define OUT 0.30 // seconds, as everything else (3.11): something goes, there is nothing for a moment, something comes
#define NONE 0.30
#define IN 0.48
#define NOTHING 0.004 // less than one step of 255: not drawn

static const struct su_fade full = {.in = true, .x = 1, .len = IN, .v = 1};

/*
 * The pictures. One belongs to all who hold it, the last one to let go frees it. It is computed row by row; the threads stand
 * back behind everything else that runs.
 */

struct su_pic
{
	atomic_int hands;
	unsigned number;
	int scenery, w, h;
	double wanted;   // the last time that it was
	int next;        // under the lock: the first row that nobody has begun with
	atomic_int done; // so many rows are there
	uint32_t px[];
};

static struct su_pic *
pic_of(const uint32_t *px)
{
	return (struct su_pic *)(void *)((char *)(uintptr_t)px - offsetof(struct su_pic, px));
}

void
su_keep(const uint32_t *px)
{
	atomic_fetch_add(&pic_of(px)->hands, 1);
}

void
su_drop(const uint32_t *px)
{
	struct su_pic *p = pic_of(px);
	if (atomic_fetch_sub(&p->hands, 1) == 1) {
		free(p);
	}
}

static void *
work(void *arg)
{
	struct su *s = arg;
#ifdef __linux__
	setpriority(PRIO_PROCESS, 0, 10); // of this thread only
#endif
	pthread_mutex_lock(&s->lock);
	while (!s->over) {
		struct su_pic *p = s->job;
		if (!p) {
			pthread_cond_wait(&s->wake, &s->lock);
			continue;
		}
		int y = p->next++;
		s->job = p->next < p->h ? p : NULL;
		su_keep(p->px);
		pthread_mutex_unlock(&s->lock);
		env_rows(p->scenery, ENV_POLE_AHEAD, p->px + (size_t)y * (size_t)p->w, p->w, p->h, y, y + 1);
		atomic_fetch_add(&p->done, 1);
		su_drop(p->px);
		pthread_mutex_lock(&s->lock);
	}
	pthread_mutex_unlock(&s->lock);
	return NULL;
}

// The threads begin with another picture, or with none (NULL): nothing more is done for the one before.
static void
give(struct su *s, struct su_pic *p)
{
	long cpus = sysconf(_SC_NPROCESSORS_ONLN);
	while (p && s->nthreads < SU_THREADS && (s->nthreads == 0 || s->nthreads < cpus - 1) &&
	       pthread_create(&s->threads[s->nthreads], NULL, work, s) == 0) {
		s->nthreads++;
	}
	pthread_mutex_lock(&s->lock);
	s->job = p;
	pthread_cond_broadcast(&s->wake);
	pthread_mutex_unlock(&s->lock);
}

// The one that is not shown.
static void
forget(struct su *s)
{
	if (s->next) {
		give(s, NULL);
		su_drop(s->next->px);
		s->next = NULL;
	}
	s->loaded = false;
}

// Sees to it that the picture that is to take the place of the one that is shown is computed.
static void
fetch(struct su *s, int scenery)
{
	if (scenery < 0 || (s->shown && s->shown->scenery == scenery) || (s->next && s->next->scenery == scenery)) {
		return;
	}
	forget(s);
	struct su_pic *p = malloc(sizeof(*p) + (size_t)s->w * (size_t)s->h * 4);
	if (p) {
		*p = (struct su_pic){.hands = 1, .number = ++s->count, .scenery = scenery, .w = s->w, .h = s->h};
		s->next = p;
		give(s, p);
	}
}

const uint32_t *
su_fresh(const struct su *s, unsigned *number)
{
	const struct su_pic *p = s->next;
	if (!p || s->loaded || atomic_load(&p->done) < p->h) {
		return NULL;
	}
	*number = p->number;
	return p->px;
}

void
su_loaded(struct su *s)
{
	s->loaded = s->next != NULL;
}

unsigned
su_number(const struct su *s)
{
	return s->shown ? s->shown->number : 0;
}

unsigned
su_next(const struct su *s)
{
	return s->next ? s->next->number : 0;
}

static double
decode(double c)
{
	return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4);
}

static double
encode(double c)
{
	return c <= 0.0031308 ? 12.92 * c : 1.055 * pow(c, 1 / 2.4) - 0.055;
}

void
su_init(struct su *s, int w)
{
	memset(s, 0, sizeof(*s));
	s->w = w;
	s->h = w / 2;
	s->pic = s->room = full;
	s->taken = -1;
	s->edge = (int)lround(12.0 / 180 * s->h);
	for (int k = 0; k < s->edge; k++) {
		double x = (k + 0.5) / s->edge;
		s->alpha[k] = (uint8_t)lround(255 * x * x * (3 - 2 * x));
		for (int c = 0; c < 256; c++) {
			s->soft[k][c] = (uint8_t)lround(255 * encode(decode(c / 255.0) * s->alpha[k] / 255));
		}
	}
	pthread_mutex_init(&s->lock, NULL);
	pthread_cond_init(&s->wake, NULL);
}

void
su_free(struct su *s)
{
	pthread_mutex_lock(&s->lock);
	s->over = true;
	pthread_cond_broadcast(&s->wake);
	pthread_mutex_unlock(&s->lock);
	for (int i = 0; i < s->nthreads; i++) {
		pthread_join(s->threads[i], NULL);
	}
	if (s->next) {
		su_drop(s->next->px);
	}
	if (s->shown) {
		su_drop(s->shown->px);
	}
	pthread_cond_destroy(&s->wake);
	pthread_mutex_destroy(&s->lock);
	memset(s, 0, sizeof(*s));
}

/*
 * One frame.
 */

// Turns round where it is: how much is seen does not jump.
static void
turn(struct su_fade *f, bool in)
{
	f->in = in;
	f->len = in ? IN : OUT;
	f->x = sc_ease_back(in ? f->v : 1 - f->v);
}

static void
advance(struct su_fade *f, double dt)
{
	f->x = fmin(1, f->x + dt / f->len);
	f->v = f->in ? sc_ease(f->x) : 1 - sc_ease(f->x);
}

// 6.6: so many rows of the picture are open.
static int
rows_open(double v, int h)
{
	double half = v <= 0.9 ? 99 * v : 89.1 + (v - 0.9) / 0.1 * 90.9;
	return (int)lround(half / 180 * h);
}

// The next picture takes the place of the one that is shown, or nothing does. The one that was wanted last stays, also when it
// is still being computed: whoever changes their mind does not wait for it.
static void
replace(struct su *s, bool nothing)
{
	struct su_pic *old = s->shown;
	s->shown = NULL;
	if (!nothing) {
		s->shown = s->next;
		s->next = NULL;
		s->loaded = false;
	}
	if (old && s->next && s->next->wanted >= old->wanted) {
		su_drop(old->px);
	} else if (old) {
		forget(s);
		s->next = old;
		s->loaded = true;
	}
}

bool
su_ready(const struct su *s, int scenery)
{
	return scenery < 0 || (s->shown && s->shown->scenery == scenery) || (s->loaded && s->next->scenery == scenery);
}

void
su_step(struct su *s, const struct su_want *w)
{
	double dt = w->still ? 0 : fmin(fmax(w->t - s->t, 0), 0.1); // after a pause everything goes on where it was
	bool hidden = s->v < SC_SEEN || s->room.v <= 0, seen = !hidden && s->pic.v > 0; // in the last frame

	// What is shown goes when something else can take its place, and when its front is somewhere else now.
	fetch(s, w->scenery);
	bool ready = su_ready(s, w->scenery), other = ready && w->scenery != (s->shown ? s->shown->scenery : -1);
	bool go = other || (s->shown && w->yaw != s->yaw);
	bool turns = go == s->pic.in, at_once = !w->moves || (w->still && turns);
	if (s->shown && w->yaw != s->front && !at_once && (seen || w->t < s->hold)) {
		s->hold = w->t + OUT + NONE; // a reset of the view: in step with everything else
	}
	if (turns) {
		turn(&s->pic, !go);
	}
	bool awaited = !s->shown && !ready;
	if (awaited) {
		// The room is as it was until the first picture is there. It may become brighter, but not darker.
		s->pic.v *= w->v > s->v ? s->v / w->v : 1;
		turn(&s->pic, true);
	} else {
		advance(&s->pic, s->pic.in ? fmin(dt, fmax(w->t - s->hold, 0)) : dt);
	}

	if (s->room.in == w->room) {
		turn(&s->room, !w->room);
		s->room.x = w->still ? 1 : s->room.x;
	}
	s->room.x = w->moves ? s->room.x : 1;
	advance(&s->room, dt);

	double v = w->v;
	if (go && (at_once || !seen || s->pic.v <= 0)) {
		if (other) {
			replace(s, w->scenery < 0);
			s->taken = w->t;
		}
		s->yaw = w->yaw;
	} else if (go && s->shown) {
		v = fmax(v, s->v); // it keeps its opening: with the scenery psl-shell takes back the immersion, too (6.6)
	}
	if ((at_once || hidden) && !awaited) {
		// There is nothing to fade in, except what has just taken its place: the immersion may come a frame later (6.6).
		s->pic = at_once || w->still || s->t - s->taken >= 0.1 ? full : (struct su_fade){.in = true, .len = IN};
	}
	struct su_pic *both[] = {s->shown, s->next};
	for (int i = 0; i < 2; i++) {
		if (both[i] && both[i]->scenery == w->scenery) {
			both[i]->wanted = w->t;
		}
	}
	if (s->next && s->next->scenery != w->scenery && w->t - s->next->wanted >= w->keep) {
		forget(s);
	}

	double a = s->pic.v * s->room.v;
	a = a <= NOTHING ? 0 : a >= 1 - NOTHING ? 1 : a;
	s->view = (struct su_view){0};
	if (s->shown && v >= SC_SEEN && a > 0) {
		int n = rows_open(v, s->h);
		double row = SU_PI / s->h;
		s->view = (struct su_view){.px = s->shown->px, .w = s->w, .h = s->h, .yaw = s->yaw, .a = a,
		                           .half = n < s->h ? n * row : SU_PI, .edge = n < s->h ? s->edge * row : 0};
	}
	s->veil = s->shown ? 0 : a * v;
	s->t = w->t;
	s->v = v;
	s->front = w->yaw;
}

/*
 * As layers.
 */

void
su_parts(const struct su_view *v, struct su_part *inside, struct su_part *ring)
{
	const double row = SU_PI / v->h;
	int open = (int)lround(v->half / row), soft = (int)lround(v->edge / row), at = open > soft ? open - soft : 0;
	*inside = (struct su_part){0, at, SU_PI / 2, SU_PI / 2 - at * row};
	*ring = (struct su_part){at, open, inside->lower, SU_PI / 2 - open * row};
}

void
su_turn(double yaw, double q[4])
{
	const double s = sin(yaw / 2) * sqrt(0.5), c = cos(yaw / 2) * sqrt(0.5); // by -90 degrees about x, then by yaw about y
	q[0] = -c;
	q[1] = s;
	q[2] = s;
	q[3] = c;
}

void
su_row(const struct su *s, const uint32_t *px, int y, int open, uint32_t *out)
{
	bool past = y < 0 || y >= s->h; // beyond the pole the same row goes on, half a turn further
	int in = y < 0 ? 0 : past ? s->h - 1 : y, k = open > 0 ? open - 1 - in : s->edge;
	k = k < 0 ? 0 : k; // the rim is as good as nothing, like the last row
	px += (size_t)in * (size_t)s->w;
	int x = s->w / 2 + (past ? s->w / 2 : 0); // the column at the left end, the one before the first
	for (int i = 0; i < s->w + 2; i++, x--) {
		uint32_t p = px[x & (s->w - 1)];
		if (k < s->edge) {
			const uint8_t *t = s->soft[k];
			p = (uint32_t)s->alpha[k] << 24 | (uint32_t)t[p >> 16 & 255] << 16 | (uint32_t)t[p >> 8 & 255] << 8 | t[p & 255];
		}
		out[i] = p;
	}
}
