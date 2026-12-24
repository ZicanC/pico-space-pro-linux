// SPDX-License-Identifier: BSL-1.0
/*
 * shell_motion - how things come, go and move over (05-shell.md 3.11). The rules in shell_core.c put a node somewhere from
 * one frame to the next, and what is hit goes by them at once. This file looks at their picture of every frame and makes
 * the one that is drawn: new nodes fade in from a little below, old ones stay for a moment while they fade out, and a node
 * that a rule has put somewhere else slides there.
 *
 * Nothing here has an effect on the rules, on events or on what a pinch meets. Switched off, the picture is the one of
 * sc_draw_list(). Times come from sc.t, so a replayed recording gives the same pictures. While a recording stands no time
 * passes: what is under way stays as it is, and what changes then is there, or gone, at once.
 */
#ifndef PSL_SHELL_MOTION_H
#define PSL_SHELL_MOTION_H

#include "shell_core.h"

#define MO_GHOSTS 8 // nodes that are gone and still fade out: a window, its bar and its menu are three
#define MO_ITEMS (SC_MAX_NODES + MO_GHOSTS)

struct mo_draw
{
	int node;  // index into sc.nodes; -1: a ghost
	int ghost; // 0 ... MO_GHOSTS - 1; -1: a node
	struct sc_pose pose;
	double w_m, h_m;
	double a;   // how much of it is seen, 0 ... 1
	double dim; // its colours are multiplied with this in linear light, 0 ... 1
};

enum mo_way
{
	MO_FADE,
	MO_RISE,  // from below, nearer, leaning back
	MO_GROW,  // from a smaller size, its middle stays where it is
	MO_HANG,  // the same, the edge at its anchor stays where it is
};

struct mo_item
{
	bool used;
	bool there; // it is in the picture of the rules
	char id[SC_NAME];
	enum sc_kind kind;
	enum sc_align align;
	int parent; // attached nodes: an item, or -1

	// where the rules have it, or had it last
	struct sc_pose pose;
	double w_m, h_m, mpdp;
	struct sc_pose on; // attached nodes: the same, as seen from what it is attached to, and how large that was then
	double on_mpdp;

	// coming and going
	enum mo_way way;
	double x, len; // how much of the time has passed, 0 ... 1; how long it takes
	double v;      // how much of it is there
	bool follows;  // it goes together with what it is attached to
	double away;   // panels: less when the user is too near, too far or too far at the side

	// sliding
	double s; // 0 ... 1: there
	struct sc_pose from;
	double from_mpdp;

	double held; // windows: 0 ... 1, in the hand

	// what was drawn last
	struct sc_pose at;
	double at_w, at_h, a, dim, scale;
	bool drawn;

	// when everything is put in front of the user again: what there was
	bool old;
	struct sc_pose old_pose;
	double old_w, old_h, old_a, old_dim;
};

struct mo
{
	bool on;
	bool still; // no time passes
	double t;
	struct mo_item items[MO_ITEMS]; // the first ones belong to the nodes with the same number, the others are ghosts
	int order[MO_ITEMS], count;     // as drawn
	bool room;
	double dark;  // 0 ... 1: an open library darkens the windows
	double cut_t; // when everything was put in front of the user again, or -1
	bool cut;     // it happens in this step
	bool begun;   // there has been a step, so these three are known:
	unsigned long brought;
	enum sc_mode mode;
};

void mo_init(struct mo *m, bool on);
void mo_switch(struct mo *m, bool on); // what is under way is over at once

// After sc_step(), and after its events have been read. still: there was none, no time passes. When the windows were brought
// to where the user is now (sc.brought), everything fades out where it was, and then fades in where it belongs. When the
// headset is locked, nothing is left of what was there, from this very picture on.
void mo_step(struct mo *m, const struct sc *c, bool still);

// Before sc_node_remove(). What is seen of the node goes on as a ghost: returns its number, and the caller keeps its picture
// until mo_ghost() says that it is over, or this gives the same number to another one. -1: there is nothing to keep.
int mo_keep(struct mo *m, int node);
bool mo_ghost(const struct mo *m, int ghost);

// Whether a node that is not visible any more is still drawn.
bool mo_leaving(const struct mo *m, int node);

// How much of a node was seen in the last frame, 0 ... 1.
double mo_seen(const struct mo *m, const struct sc *c, int node);

// What to draw, first to last. Returns the number of entries.
int mo_draw_list(const struct mo *m, const struct sc *c, struct mo_draw *out, int max);

#endif
