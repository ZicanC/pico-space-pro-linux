// SPDX-License-Identifier: BSL-1.0
/*
 * shell_motion - how things come, go and move over (05-shell.md 3.11). The rules in shell_core.c put a node somewhere from
 * one frame to the next, and what is hit goes by them at once. This file looks at their picture of every frame and makes
 * the one that is drawn: new nodes fade in from a little below, old ones stay for a moment while they fade out, and a node
 * that a rule has put somewhere else slides there. Behind a panel the windows and the dock are seen through.
 *
 * Nothing here has an effect on the rules, on events or on what a pinch meets. Switched off, the picture is the one of
 * sc_draw_list(), and what is behind a panel is seen through at once. Times come from sc.t, so a replayed recording gives the
 * same pictures. While a recording stands no time passes: what is under way stays as it is, and what changes then is there, or
 * gone, at once.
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
	double a; // how much of it is seen, 0 ... 1
};

enum mo_way
{
	MO_FADE,
	MO_RISE,  // from below, nearer, leaning back
	MO_GROW,  // from a smaller size, its middle stays where it is
	MO_HANG,  // the same, the edge at its anchor stays where it is
};

enum mo_hop
{
	MO_STAYS,
	MO_GOES,  // it fades out where it was
	MO_COMES, // it fades in where it is
};

// How much is seen of something for one reason. It goes from one value to another one.
struct mo_pale
{
	double was, to;
	double x; // how much of the time has passed, 0 ... 1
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
	bool waits;    // it comes when the panel that is on its way out has gone
	bool follows;  // it goes together with what it is attached to
	double away;   // the library: less when the user is too near, too far or too far at the side

	// sliding
	double s; // 0 ... 1: there
	double tau; // it has been let go: what is left of the way gets smaller by this time constant (3.2); 0: it goes by the curve
	struct sc_pose from;
	double from_mpdp;
	bool carried; // it was moved by the user in the last frame, or something it is joined with
	unsigned jumps; // sc_node.jumps in the last frame

	// jumping: a panel that has its place in front of the head does not slide (3.7)
	enum mo_hop hop;
	double hop_x; // how much of the time has passed, 0 ... 1
	struct sc_pose left; // where it was
	double left_mpdp;

	// why it is seen through
	double held;           // windows: 0 ... 1, in the hand
	struct mo_pale behind; // windows, dock: behind a panel; exclusive panels: behind a question (3.4)
	struct mo_pale under;  // dock: under the menu of a bar (3.6)

	// what was drawn last
	struct sc_pose at, base; // base: without what coming in still adds to it
	double at_w, at_h, a, scale, base_mpdp;
	double seen, pale; // a is the product: how much of it has come, together with what it is attached to; how much it is seen through
	bool drawn;

	// when everything is put in front of the user again: what there was
	bool old;
	struct sc_pose old_pose;
	double old_w, old_h, old_a;
};

struct mo
{
	bool on;
	bool opaque; // the runtime cannot let anything be seen through. Then it has to be switched off as well
	bool still;  // no time passes
	double t;
	struct mo_item items[MO_ITEMS]; // the first ones belong to the nodes with the same number, the others are ghosts
	int order[MO_ITEMS], count;     // as drawn
	double cut_t; // when everything was put in front of the user again, or -1
	bool cut;     // it happens in this step
	bool other;   // in this step the user has got something else altogether to look at: the room, another space, another mode
	bool begun;   // there has been a step, so these are known, as they were in the last one:
	unsigned long brought;
	enum sc_mode mode;
	int space;
	bool room;
	bool min[SC_MAX_NODES]; // windows: minimised
};

void mo_init(struct mo *m, bool on);
void mo_switch(struct mo *m, bool on); // what is under way is over at once

// After sc_step(), and after its events have been read. still: there was none, no time passes. When the windows were brought
// to where the user is now (sc.brought), everything fades out where it was, and then fades in where it belongs. When the
// headset is locked, nothing is left of what was there, from this very picture on.
void mo_step(struct mo *m, const struct sc *c, bool still);

// Before sc_node_remove(). What is seen of the node goes on as a ghost: returns its number, and the caller keeps its picture
// until mo_ghost() says that it is over, or this gives the same number to another one. -1: there is nothing to keep, or it had to
// be gone at once (sc_node.at_once).
int mo_keep(struct mo *m, const struct sc *c, int node);
bool mo_ghost(const struct mo *m, int ghost);

// Whether a node that is not visible any more is still drawn.
bool mo_leaving(const struct mo *m, int node);

// How much of a node was seen in the last frame, 0 ... 1.
double mo_seen(const struct mo *m, const struct sc *c, int node);

// What to draw, first to last. Returns the number of entries.
int mo_draw_list(const struct mo *m, const struct sc *c, struct mo_draw *out, int max);

#endif
