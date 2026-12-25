// SPDX-License-Identifier: BSL-1.0
/*
 * floats.c - the dialogs of the applications (05-shell.md 10.3). They float in the window they belong to, and sway makes them
 * as big as they ask to be, however small that window is. Here they get a size that fits, and the middle of the window.
 *
 * sway asks a dialog that comes up not to be larger than floating_maximum_size, one for all windows: it is always that of the
 * window with the keyboard, where dialogs come up. Then the tree shows what the dialog has made of it. Later it does not: a
 * dialog that stays as it is when it is asked to be smaller has the size in the tree that it was asked for, and sway cuts off
 * the rest of it. So nothing is asked for that is not needed: one that fits, though not with the space around it, is left alone.
 */
#define _GNU_SOURCE
#include "sway.h"

#include <math.h>
#include <string.h>

#define SPACE 16     // dp between a dialog and the edges of its window
#define ANSWERED 0.3 // s: by then a program has drawn its dialog in the size it was asked for, or in one of its own
#define AGAIN 1.0    // s: a dialog has another size of its own, or has answered late, and sway tells nobody

static struct known // a dialog that has been looked at. Width and height, one after the other
{
	long id;         // 0: free
	bool there;      // it is in the tree
	double room[2];  // the size of its window when it was looked at
	double is[2];    // its own then
	double wish[2];  // what its program wants
	double asked[2]; // what it was asked to be, at first by sway
	double due;      // it has been asked here, and has answered by then; 0: this has been looked at
	double least[2]; // it does not get smaller than this, 0: nobody knows
} knowns[MAX_CONS];
static double limit[2]; // floating_maximum_size, 0: sway has not been told
static bool looked;     // a dialog that is new now has come up just now
static int look_timer;

static struct known *
known_find(long id)
{
	for (int i = 0; i < MAX_CONS; i++) {
		if (knowns[i].id == id) {
			return &knowns[i];
		}
	}
	return NULL;
}

// The window of its program itself: for sway every window with a fixed size is a dialog.
static bool
alone(const struct sway_con *c)
{
	for (int i = 0; i < sway_ncons; i++) {
		const struct sway_con *o = &sway_cons[i];
		if (!strcmp(o->desk, c->desk) && (!o->dialog || o->id < c->id)) {
			return false;
		}
	}
	return true;
}

static void
look(void *data)
{
	(void)data;
	look_timer = 0;
	sway_refresh();
}

static void
look_in(double seconds)
{
	ui_timer_stop(&look_timer);
	look_timer = ui_timer(seconds, look, NULL);
}

static double
most(double room, double space)
{
	return fmax(room - 2 * space, 1);
}

// It has another size than when it was looked at last. What does the program want?
static void
understand(struct known *k, int a, double is)
{
	if (is > k->asked[a] && (k->due > 0 || is < k->wish[a])) { // it does not get so small as it was asked to be
		k->least[a] = is;
	} else if (is > k->wish[a]) { // it has grown by itself
		k->least[a] = 0;
	} else if (is < k->asked[a]) { // it has made itself smaller
		k->least[a] = fmin(k->least[a], is);
		k->wish[a] = is;
	}
	k->wish[a] = fmax(k->wish[a], is);
	k->is[a] = k->asked[a] = is;
}

static void
place(const struct sway_con *c, const struct sway_desk *d)
{
	const double is[2] = {c->w, c->h}, space = alone(c) ? 0 : SPACE;
	double to[2], at[2], here[2];
	struct known *k = known_find(c->id);
	bool fresh = !k, move = fresh && looked, ask = false;
	k = k ? k : known_find(0);
	if (!k) {
		return;
	}
	k->id = c->id;
	k->there = true;
	k->due = fresh ? 0 : k->due;
	for (int a = 0; a < 2; a++) {
		double room = (double)d->size[a], fits = most(room, space);
		bool other = !fresh && room != k->room[a];
		if (fresh) {
			k->is[a] = k->wish[a] = fmax(c->own[a], 1);
			k->asked[a] = limit[a] > 0 ? limit[a] : fits; // while it came up
			k->least[a] = 0;
		}
		if (is[a] != k->is[a]) {
			move = move || !fresh;
			understand(k, a, is[a]);
		}
		if (!other && is[a] <= room && is[a] >= fmin(k->wish[a], fits)) {
			to[a] = is[a];
		} else {
			to[a] = k->wish[a] <= room ? k->wish[a] : fmin(fmax(fits, k->least[a]), k->wish[a]);
		}
		k->room[a] = room;
		here[a] = c->at[a] - (double)d->corner[a];
		at[a] = floor(fmax(room - to[a], 0) / 2);
		// One that was there before this program: the user may have put it where it is, as long as all of it can be seen.
		move = move || other || (fresh && (here[a] < 0 || here[a] + to[a] > room));
		ask = ask || to[a] != is[a];
	}
	if (ask) {
		if (to[0] > limit[0] || to[1] > limit[1]) { // the limit for another window holds for this command as well
			limit[0] = limit[1] = 0;
			sway_command("floating_maximum_size -1 x -1");
		}
		sway_command("[con_id=%ld] resize set %.0f px %.0f px; [con_id=%ld] move position %.0f px %.0f px", c->id, to[0], to[1], c->id,
		             at[0], at[1]);
		k->due = ui_now() + ANSWERED;
		for (int a = 0; a < 2; a++) {
			k->is[a] = k->asked[a] = to[a];
		}
	} else {
		k->due = ui_now() < k->due ? k->due : 0;
		if (move && (here[0] != at[0] || here[1] != at[1])) {
			sway_command("[con_id=%ld] move position %.0f px %.0f px", c->id, at[0], at[1]);
		}
	}
	if (ask || (fresh && looked)) {
		look_in(ANSWERED);
	}
}

void
floats_tree(void)
{
	for (int i = 0; i < MAX_CONS; i++) {
		knowns[i].there = false;
	}
	for (int i = 0; i < sway_ncons; i++) {
		const struct sway_con *c = &sway_cons[i];
		const struct sway_desk *d = c->dialog ? sway_desk_find(c->desk) : NULL;
		struct known *k = known_find(c->id);
		if (k) {
			k->there = true;
		}
		// Not while it fills the screen, and not on the headset's own screen, where it does not stay.
		if (d && !d->lost && !c->full && d->size[0] > 0 && d->size[1] > 0 && c->w > 0 && c->h > 0) {
			place(c, d);
		}
	}
	for (int i = 0; i < MAX_CONS; i++) {
		if (!knowns[i].there) {
			knowns[i].id = 0;
		} else if (knowns[i].id && !look_timer) {
			look_in(AGAIN);
		}
	}
	looked = true;
	floats_focus();
}

void
floats_focus(void)
{
	const struct sway_desk *d = sway_on() ? sway_desk_find(sway_focus) : NULL;
	double w = d ? most((double)d->size[0], SPACE) : 0, h = d ? most((double)d->size[1], SPACE) : 0;
	if (d && d->size[0] > 0 && d->size[1] > 0 && (w != limit[0] || h != limit[1])) {
		limit[0] = w;
		limit[1] = h;
		sway_command("floating_maximum_size %.0f x %.0f", w, h);
	}
}

void
floats_again(bool other)
{
	limit[0] = limit[1] = 0;
	if (other) {
		memset(knowns, 0, sizeof(knowns));
		looked = false;
		ui_timer_stop(&look_timer);
	}
}

void
floats_wish(const struct sway_con *c, double size[2])
{
	const struct known *k = known_find(c->id);
	const double is[2] = {c->w, c->h};
	for (int a = 0; a < 2; a++) {
		// It was asked to be no larger than the window with the keyboard allows.
		bool held = limit[a] > 0 && is[a] >= limit[a] && is[a] < c->own[a];
		size[a] = k ? k->wish[a] : held ? c->own[a] : is[a];
	}
}
