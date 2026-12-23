// SPDX-License-Identifier: BSL-1.0
/*
 * shell_core.c - the rules of the spatial shell, see shell_core.h. The numbers in the comments are
 * sections of desktop/docs/05-shell.md. Distances are in metres, angles in degrees, times in seconds.
 *
 * What is visible is decided in one place, refresh(). What is held ends in one place, press_finish(),
 * and refresh() calls it before the node goes away, so that no index is left behind.
 */
#include "shell_core.h"

#include <math.h>
#include <string.h>

#define PI 3.14159265358979323846
#define DEG(rad) ((rad) * (180 / PI))
#define RAD(deg) ((deg) * (PI / 180))
#define COUNT(a) ((int)(sizeof(a) / sizeof((a)[0])))
#define EPS 1e-9    // times and sizes that are equal up to rounding
#define NEVER (-1e9) // a time long ago

#define LOST 0.1        // so long a hand or controller may be out of sight (5.3)
#define UNSEEN 0.5      // after so long without data something else points (4.1)
#define LOOK_UP 20      // from here on the head is raised: panels go by its direction, not by the horizon
#define DOCK_DIST 1.765 // 3.5
#define DOCK_TURN 30    // what is opened from the dock comes up so much above it
#define PANEL_DIST 1.5  // 3.4

#define DARK_FROM 0.52   // 6.7: with more of it the user does not see where he goes
#define CIRCLE 0.5       // metres from its middle: from here on the room comes back
#define CIRCLE_BACK 0.45 // the user is back
#define CIRCLE_END 1.5   // nothing hides the room any more
#define CIRCLE_TIME 0.3  // seconds from everything to nothing, at least

// 5.5, all in metres in front of the surface
#define NEAR_IN 0.045     // a hand is close from here on,
#define NEAR_OUT 0.050    // and no longer from here on
#define NEAR_ANGLE 35     // degrees off the line of sight
#define TOUCH_IN 0.004    // the finger touches
#define TOUCH_EARLY 0.025 // the same when it comes straight on and fast
#define TOUCH_OUT 0.0056  // it has let go when it has gone back so far
#define TOUCH_FAST 0.2    // m/s
#define TOUCH_STRAIGHT 30 // degrees off the perpendicular
#define TOUCH_PINCH 0.6   // seconds after a pinch in which the finger does not touch
#define TOUCH_AGAIN 0.3   // seconds after a touch in which nothing else points

// What a ray meets.
struct hit
{
	int node, region, corner; // as sc_pick() gives them
	double x, y;              // dp in the node
	double dist;              // along the ray
};

// What has happened to hands and controllers in this frame.
struct edges
{
	bool pinch[2];   // the hand has closed
	bool gone[2];    // the hand has been out of sight for longer than LOST
	bool trigger[2]; // the trigger has been pulled
	bool seen[2];    // the controller has come into sight
	bool ctrl_gone;  // the controller that points has been out of sight for longer than LOST
	struct hit touch[2]; // what the finger has come down on; node -1: it has not
	struct hit grab[2];  // what the hand has taken hold of; node -1: it has not
};

static bool eyes_count(const struct sc *c);
static bool same_target(const struct hit *h, int node, int region, int corner);
static void press_finish(struct sc *c, bool lost);
static void step_in_front(struct sc *c, int i);
static void palm_off(struct sc *c);

/*
 * Names.
 */

static const char *const kind_names[SC_KINDS] = {
    "window", "bar",    "menu",  "tip",   "corner", "cursor",    "library", "control", "tasks",    "notes",
    "dock",   "dialog", "power", "toast", "volume", "immersion", "popup",   "palm",    "keyboard",
};
static const char *const region_kind_names[SC_R_KINDS] = {"button", "move", "slider", "scroll", "area"};
static const char *const key_names[SC_KEYS] = {"crown", "function", "volume_up", "volume_down"};
static const char *const phase_names[] = {"begin", "move", "end", "cancel"};
static const char *const source_names[] = {
    "none", "eyes", "head", "ctrl_left", "ctrl_right", "touch_left", "touch_right", "palm", "key", "program",
};
static const char *const event_names[] = {
    "hover", "point", "down",   "long",  "drag",  "up",        "click",
    "move",  "resize", "zoom",   "locked", "shown", "focus",   "immersion", "action", "safety",
};
static const char *const reason_names[] = {
    "asked", "home", "replaced", "window", "outside", "away", "parent", "only", "room", "empty", "hand",
};
static const char *const action_names[] = {
    "home", "control", "recenter", "room_on", "room_off", "pointing", "screenshot", "volume_up", "volume_down",
};

static const char *
name_of(const char *const names[], int count, int i)
{
	return i >= 0 && i < count ? names[i] : "?";
}

static int
number_of(const char *const names[], int count, const char *name)
{
	for (int i = 0; name && i < count; i++) {
		if (!strcmp(names[i], name)) {
			return i;
		}
	}
	return -1;
}

const char *
sc_kind_name(enum sc_kind kind)
{
	return name_of(kind_names, COUNT(kind_names), (int)kind);
}

int
sc_kind_from_name(const char *name)
{
	return number_of(kind_names, COUNT(kind_names), name);
}

const char *
sc_region_kind_name(enum sc_region_kind kind)
{
	return name_of(region_kind_names, COUNT(region_kind_names), (int)kind);
}

int
sc_region_kind_from_name(const char *name)
{
	return number_of(region_kind_names, COUNT(region_kind_names), name);
}

int
sc_key_from_name(const char *name)
{
	return number_of(key_names, COUNT(key_names), name);
}

const char *
sc_phase_name(enum sc_phase phase)
{
	return name_of(phase_names, COUNT(phase_names), (int)phase);
}

const char *
sc_source_name(enum sc_source source)
{
	return name_of(source_names, COUNT(source_names), (int)source);
}

const char *
sc_event_name(enum sc_event_type type)
{
	return name_of(event_names, COUNT(event_names), (int)type);
}

const char *
sc_reason_name(enum sc_reason reason)
{
	return name_of(reason_names, COUNT(reason_names), (int)reason);
}

const char *
sc_action_name(enum sc_action action)
{
	return name_of(action_names, COUNT(action_names), (int)action);
}

bool
sc_kind_exclusive(enum sc_kind kind)
{
	return kind == SC_LIBRARY || kind == SC_CONTROL || kind == SC_TASKS || kind == SC_NOTES;
}

bool
sc_kind_attached(enum sc_kind kind)
{
	return kind == SC_BAR || kind == SC_MENU || kind == SC_TIP;
}

bool
sc_kind_headed(enum sc_kind kind)
{
	return kind == SC_DIALOG || kind == SC_POWER || kind == SC_TOAST || kind == SC_VOLUME || kind == SC_IMMERSION ||
	       kind == SC_POPUP;
}

bool
sc_kind_modal(enum sc_kind kind)
{
	return kind == SC_DIALOG || kind == SC_POWER;
}

/*
 * Vectors and rotations.
 */

static double
dot(const double a[3], const double b[3])
{
	return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

static double
len(const double v[3])
{
	return sqrt(dot(v, v));
}

static void
sub(const double a[3], const double b[3], double out[3])
{
	for (int i = 0; i < 3; i++) {
		out[i] = a[i] - b[i];
	}
}

// out = p + s d
static void
along(const double p[3], const double d[3], double s, double out[3])
{
	for (int i = 0; i < 3; i++) {
		out[i] = p[i] + s * d[i];
	}
}

static void
cross(const double a[3], const double b[3], double out[3])
{
	double r[3] = {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]};
	memcpy(out, r, sizeof(r));
}

static double
distance(const double a[3], const double b[3])
{
	double v[3];
	sub(a, b, v);
	return len(v);
}

static bool
unit(double v[3]) // false: too short to have a direction
{
	double n = len(v);
	if (!(n > 1e-9)) {
		return false;
	}
	for (int i = 0; i < 3; i++) {
		v[i] /= n;
	}
	return true;
}

static double
angle(const double a[3], const double b[3]) // degrees
{
	double v[3];
	cross(a, b, v);
	return DEG(atan2(len(v), dot(a, b)));
}

static double
clamp(double v, double lo, double hi)
{
	return v < lo ? lo : v > hi ? hi : v;
}

static double
turn(double from, double to) // the way from one yaw to another, at most 180 degrees
{
	return fabs(remainder(to - from, 360));
}

// The place of a finger or a head cannot be so far away; larger numbers would spoil all others.
static bool
sane(const double *v, int count)
{
	for (int i = 0; i < count; i++) {
		if (!isfinite(v[i]) || fabs(v[i]) > 1e4) {
			return false;
		}
	}
	return true;
}

void
sc_qmul(const double a[4], const double b[4], double out[4])
{
	double r[4] = {
	    a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
	    a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
	    a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
	    a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
	};
	memcpy(out, r, sizeof(r));
}

void
sc_qrot(const double q[4], const double v[3], double out[3])
{
	double a[3], b[3];
	cross(q, v, a);
	along(a, v, q[3], a);
	cross(q, a, b);
	along(v, b, 2, out);
}

void
sc_qnorm(double q[4])
{
	double n = sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
	if (!(n > 1e-9)) {
		q[0] = q[1] = q[2] = 0;
		q[3] = n = 1;
	}
	for (int i = 0; i < 4; i++) {
		q[i] /= n;
	}
}

void
sc_pose_mul(const struct sc_pose *a, const struct sc_pose *b, struct sc_pose *out)
{
	struct sc_pose r;
	sc_qrot(a->q, b->p, r.p);
	along(r.p, a->p, 1, r.p);
	sc_qmul(a->q, b->q, r.q);
	sc_qnorm(r.q);
	*out = r;
}

void
sc_pose_inv(const struct sc_pose *a, struct sc_pose *out)
{
	struct sc_pose r = {.q = {-a->q[0], -a->q[1], -a->q[2], a->q[3]}};
	const double back[3] = {-a->p[0], -a->p[1], -a->p[2]};
	sc_qrot(r.q, back, r.p);
	*out = r;
}

// The point local of a node, given in metres from its centre, in the room.
static void
to_room(const struct sc_pose *pose, double x, double y, double z, double out[3])
{
	const double local[3] = {x, y, z};
	double r[3];
	sc_qrot(pose->q, local, r);
	along(r, pose->p, 1, out);
}

static void
axis(const double q[4], int i, double out[3]) // 0: +X, 1: +Y, 2: +Z of the rotated frame
{
	const double v[3] = {i == 0, i == 1, i == 2};
	sc_qrot(q, v, out);
}

static void
forward(const double q[4], double out[3]) // where a head or a controller looks
{
	const double v[3] = {0, 0, -1};
	sc_qrot(q, v, out);
}

static void
yaw_pitch(double yaw, double pitch, double out[4]) // first the pitch about X, then the yaw about Y
{
	double cy = cos(RAD(yaw) / 2), sy = sin(RAD(yaw) / 2), cp = cos(RAD(pitch) / 2), sp = sin(RAD(pitch) / 2);
	out[0] = cy * sp;
	out[1] = sy * cp;
	out[2] = -sy * sp;
	out[3] = cy * cp;
}

/*
 * Geometry of the shell (2).
 */

double
sc_law(double d, double k)
{
	return SC_DP_M * (0.8 * fmax(d, 0.4) + 0.1) / k;
}

double
sc_kind_k(const struct sc *c, enum sc_kind kind)
{
	if (kind == SC_WINDOW && c->cfg.window_k > 0) {
		return c->cfg.window_k;
	}
	return sc_kind_exclusive(kind) ? 0.79 : 0.839;
}

double
sc_ease(double x)
{
	if (!(x > 0)) {
		return 0;
	}
	if (x >= 1) {
		return 1;
	}
	// The Bezier curve (0.3, 0, 0.2, 1): look for the place s on it that belongs to x.
	double lo = 0, hi = 1, s = 0;
	for (int i = 0; i < 40; i++) {
		s = (lo + hi) / 2;
		if (0.9 * (1 - s) * (1 - s) * s + 0.6 * (1 - s) * s * s + s * s * s < x) {
			lo = s;
		} else {
			hi = s;
		}
	}
	return 3 * (1 - s) * s * s + s * s * s;
}

double
sc_ease_back(double v)
{
	double lo = 0, hi = 1;
	for (int i = 0; i < 24; i++) {
		double x = (lo + hi) / 2;
		*(sc_ease(x) < v ? &lo : &hi) = x;
	}
	return v <= 0 ? 0 : v >= 1 ? 1 : (lo + hi) / 2;
}

void
sc_neck(const struct sc_pose *head, double out[3])
{
	to_room(head, 0, -0.08, 0.08, out);
}

double
sc_yaw_deg(const double q[4])
{
	double f[3];
	forward(q, f);
	if (hypot(f[0], f[2]) < 0.05) {
		return DEG(2 * atan2(q[1], q[3])); // straight up or down: the part of the rotation about Y
	}
	return DEG(atan2(-f[0], -f[2]));
}

double
sc_pitch_deg(const double q[4])
{
	double f[3];
	forward(q, f);
	return DEG(asin(clamp(f[1], -1, 1)));
}

static double
yaw_to(const double from[3], const double to[3])
{
	return DEG(atan2(from[0] - to[0], from[2] - to[2]));
}

static double
elevation(const double from[3], const double to[3])
{
	return DEG(atan2(to[1] - from[1], hypot(to[0] - from[0], to[2] - from[2])));
}

void
sc_direction(const double head_p[3], double yaw_deg, double elev_deg, double d, double out[3])
{
	double e = RAD(elev_deg), y = RAD(yaw_deg);
	const double v[3] = {-sin(y) * cos(e), sin(e), -cos(y) * cos(e)};
	along(head_p, v, d, out);
}

void
sc_facing(const double head_p[3], const double p[3], bool panel, double out_q[4])
{
	double e = elevation(head_p, p), pitch = 0;
	if (panel) {
		pitch = e < -10 || e > 14 ? e : 0;
	} else if (e < -30 || e > 30) {
		pitch = e;
	} else if (e > 15) {
		pitch = e * (e - 15) / 15;
	} else if (e < -10) {
		pitch = e * (-10 - e) / 20;
	}
	yaw_pitch(yaw_to(head_p, p), pitch, out_q);
}

static void
face_fully(const double head_p[3], const double p[3], double out_q[4])
{
	yaw_pitch(yaw_to(head_p, p), elevation(head_p, p), out_q);
}

static bool
seen_from_front(const double p[3], const struct sc_pose *node)
{
	double n[3], v[3];
	axis(node->q, 2, n);
	sub(p, node->p, v);
	return dot(n, v) > 0;
}

bool
sc_in_view(const struct sc_pose *head, const struct sc_pose *node)
{
	struct sc_pose inv, v;
	sc_pose_inv(head, &inv);
	sc_pose_mul(&inv, node, &v);
	return v.p[2] < 0 && DEG(atan2(fabs(v.p[0]), -v.p[2])) <= 40 + EPS && DEG(atan2(fabs(v.p[1]), -v.p[2])) <= 30 + EPS &&
	       seen_from_front(head->p, node);
}

double
sc_ray(const double o[3], const double d[3], const struct sc_pose *pose, double mpdp, double w_dp, double h_dp,
       double *x, double *y)
{
	double n[3], rel[3];
	axis(pose->q, 2, n);
	double den = dot(d, n);
	if (!(den < -1e-6) || !(mpdp > 0)) {
		return -1; // along the plane, or from behind
	}
	sub(pose->p, o, rel);
	double t = dot(rel, n) / den;
	if (!(t > 0)) {
		return -1;
	}
	double at[3], right[3], up[3];
	along(o, d, t, at);
	sub(at, pose->p, at);
	axis(pose->q, 0, right);
	axis(pose->q, 1, up);
	*x = w_dp / 2 + dot(at, right) / mpdp;
	*y = h_dp / 2 - dot(at, up) / mpdp;
	return t;
}

/*
 * Events.
 */

static void
emit(struct sc *c, struct sc_event e)
{
	if (c->ev_count == SC_MAX_EVENTS) {
		c->ev_lost++;
		return;
	}
	e.t = c->t;
	if (e.type != SC_EV_HOVER && e.type != SC_EV_WINDOW_RESIZE) {
		e.corner = -1;
	}
	c->events[(c->ev_head + c->ev_count++) % SC_MAX_EVENTS] = e;
}

bool
sc_event_next(struct sc *c, struct sc_event *e)
{
	if (c->ev_count == 0) {
		return false;
	}
	*e = c->events[c->ev_head];
	c->ev_head = (c->ev_head + 1) % SC_MAX_EVENTS;
	c->ev_count--;
	return true;
}

static void
emit_action(struct sc *c, enum sc_action action, enum sc_source by)
{
	emit(c, (struct sc_event){.type = SC_EV_ACTION, .node = -1, .region = -1, .action = action, .by = by});
}

/*
 * Nodes.
 */

static bool
valid(const struct sc *c, int i)
{
	return i >= 0 && i < SC_MAX_NODES && c->nodes[i].used;
}

static bool
is_kind(const struct sc *c, int i, enum sc_kind kind)
{
	return valid(c, i) && c->nodes[i].kind == kind;
}

int
sc_node_find(const struct sc *c, const char *id)
{
	for (int i = 0; id && i < SC_MAX_NODES; i++) {
		if (c->nodes[i].used && !strcmp(c->nodes[i].id, id)) {
			return i;
		}
	}
	return -1;
}

int
sc_node_kind(const struct sc *c, enum sc_kind kind)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c->nodes[i].used && c->nodes[i].kind == kind) {
			return i;
		}
	}
	return -1;
}

// What something attached belongs to in the end: a window, the dock, a panel.
static int
root_of(const struct sc *c, int i)
{
	while (valid(c, i) && sc_kind_attached(c->nodes[i].kind)) {
		i = c->nodes[i].parent;
	}
	return valid(c, i) ? i : -1;
}

// The window that a press on this node is about: the window, or the one the bar belongs to. -1: none
static int
window_of(const struct sc *c, int i)
{
	if (is_kind(c, i, SC_BAR)) {
		i = c->nodes[i].parent;
	}
	return is_kind(c, i, SC_WINDOW) ? i : -1;
}

// The exclusive panel that is open, or -1.
static int
open_panel(const struct sc *c)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c->nodes[i].used && c->nodes[i].wanted && sc_kind_exclusive(c->nodes[i].kind)) {
			return i;
		}
	}
	return -1;
}

// Whether a region lights up when it is pointed at (4.3). -1: the content of a window, which counts as something, too
static bool
lights_up(const struct sc_node *n, int region)
{
	return region < 0 || (n->regions[region].kind != SC_R_SCROLL && n->regions[region].kind != SC_R_AREA);
}

static bool
kind_visible(const struct sc *c, enum sc_kind kind)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c->nodes[i].visible && c->nodes[i].kind == kind) {
			return true;
		}
	}
	return false;
}

// What is drawn also while the user looks at the room (6.3).
static bool
in_room_view(enum sc_kind kind)
{
	return kind == SC_TOAST || kind == SC_PALM;
}

// Whether a node is visible, as far as section 3 says it; the room view (6.3) comes on top of that.
static bool
shows(const struct sc *c, int i)
{
	const struct sc_node *n = &c->nodes[i];
	if (!n->used || !n->wanted || !n->placed) {
		return false;
	}
	switch (n->kind) {
	case SC_WINDOW: return !n->min && (c->only < 0 || c->only == i);
	case SC_DOCK: return c->only < 0;
	case SC_BAR:
	case SC_MENU:
	case SC_TIP:
	case SC_CORNER: return n->parent >= 0 && shows(c, n->parent);
	default: return true;
	}
}

/*
 * Where nodes are drawn, and what a ray meets (3.3, 3.6, 3.10).
 */

// A corner of a window, seen from its middle: which way is outwards.
static void
corner_signs(int corner, double *right, double *up)
{
	*right = corner & 1 ? 1 : -1;
	*up = corner & 2 ? -1 : 1;
}

// How far a window has stepped back by now (3.4).
static double
stepped(const struct sc *c, const struct sc_node *n)
{
	return n->back0 + (n->back - n->back0) * c->shift;
}

void
sc_node_drawn(const struct sc *c, int i, struct sc_pose *pose, double *mpdp)
{
	const struct sc_node *n = &c->nodes[i];
	*pose = n->pose;
	*mpdp = n->mpdp;
	if (n->kind == SC_WINDOW) {
		to_room(&n->pose, 0, 0, -stepped(c, n), pose->p);
		return;
	}
	if ((!sc_kind_attached(n->kind) && n->kind != SC_CORNER) || !valid(c, n->parent)) {
		return;
	}
	const struct sc_node *to = &c->nodes[n->parent];
	struct sc_pose at;
	double m;
	sc_node_drawn(c, n->parent, &at, &m);
	double own = to->kind == SC_WINDOW ? to->law : m;
	double x = (n->ax - to->w_dp / 2) * m, y = (to->h_dp / 2 - n->ay) * m;
	if (n->kind == SC_CORNER) {
		double right, up;
		corner_signs(c->hover_corner, &right, &up);
		x = right * (to->w_dp / 2 * m + 12 * own);
		y = up * (to->h_dp / 2 * m + 12 * own);
	} else if (n->kind == SC_BAR) {
		x = 0;
		y = -to->h_dp / 2 * m - n->h_dp / 2 * own;
	} else {
		y += (n->align == SC_ABOVE ? 0.5 : -0.5) * n->h_dp * own;
	}
	to_room(&at, x, y, n->lift * own, pose->p);
	memcpy(pose->q, at.q, sizeof(at.q));
	*mpdp = own;
}

// The place of a kind in the drawing order; windows with their bars and corners come before all of these.
static int
layer(enum sc_kind kind)
{
	static const int layers[SC_KINDS] = {
	    [SC_DOCK] = 1,     [SC_LIBRARY] = 2, [SC_CONTROL] = 2, [SC_TASKS] = 2,  [SC_NOTES] = 2,      [SC_MENU] = 3,
	    [SC_TIP] = 4,      [SC_KEYBOARD] = 5, [SC_DIALOG] = 6, [SC_POWER] = 6,  [SC_POPUP] = 7,      [SC_TOAST] = 8,
	    [SC_VOLUME] = 9,   [SC_IMMERSION] = 10, [SC_PALM] = 11, [SC_CURSOR] = 12,
	};
	return layers[kind];
}

// Whether a is drawn after b, both of the same layer. Windows: the nearer one, at the same distance the one shown later.
static bool
drawn_after(const struct sc *c, int a, int b)
{
	const struct sc_node *na = &c->nodes[a], *nb = &c->nodes[b];
	if (na->kind == SC_WINDOW && fabs(na->order_d - nb->order_d) > EPS) {
		return na->order_d < nb->order_d;
	}
	if (na->since != nb->since) {
		return na->since > nb->since;
	}
	return na->used_n != nb->used_n ? na->used_n > nb->used_n : a > b;
}

// Measures how far away the windows are, for the order above. at_once: one of them has been put somewhere. Otherwise only
// when a distance has changed by 3 cm: with new ones in every frame, two windows that overlap at nearly the same distance
// would change places again and again while the head sways. The step back of 3.4 does not count, for the same reason.
static void
measure(struct sc *c, bool at_once)
{
	double now[SC_MAX_NODES];
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c->nodes[i];
		now[i] = is_kind(c, i, SC_WINDOW) && n->placed ? distance(c->head.p, n->pose.p) : -1;
		at_once = at_once || (now[i] >= 0 && fabs(now[i] - n->order_d) > 0.03);
	}
	for (int i = 0; at_once && i < SC_MAX_NODES; i++) {
		if (now[i] >= 0) {
			c->nodes[i].order_d = now[i];
		}
	}
}

// Adds a node to a sorted list.
static void
insert(const struct sc *c, int list[], int *count, int i)
{
	int k = (*count)++;
	for (; k > 0; k--) {
		int la = layer(c->nodes[list[k - 1]].kind), lb = layer(c->nodes[i].kind);
		if (la < lb || (la == lb && drawn_after(c, i, list[k - 1]))) {
			break;
		}
		list[k] = list[k - 1];
	}
	list[k] = i;
}

// The visible nodes in the order they are drawn (3.10).
static int
drawing_order(const struct sc *c, int out[SC_MAX_NODES])
{
	int windows[SC_MAX_NODES], parts[SC_MAX_NODES], others[SC_MAX_NODES];
	int nwindows = 0, nparts = 0, nothers = 0, n = 0;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *e = &c->nodes[i];
		if (!e->visible) {
			continue;
		}
		if (e->kind == SC_WINDOW) {
			insert(c, windows, &nwindows, i);
		} else if (e->kind == SC_BAR || e->kind == SC_CORNER) {
			parts[nparts++] = i;
		} else {
			insert(c, others, &nothers, i);
		}
	}
	for (int k = 0; k < nwindows; k++) {
		out[n++] = windows[k];
		for (int pass = 0; pass < 2; pass++) { // the bar, then the dot at the corner
			for (int j = 0; j < nparts; j++) {
				const struct sc_node *e = &c->nodes[parts[j]];
				if (e->parent == windows[k] && e->kind == (pass ? SC_CORNER : SC_BAR)) {
					out[n++] = parts[j];
				}
			}
		}
	}
	memcpy(out + n, others, (size_t)nothers * sizeof(others[0]));
	return n + nothers;
}

int
sc_draw_list(const struct sc *c, struct sc_draw *out, int max)
{
	int list[SC_MAX_NODES], n = drawing_order(c, list);
	n = n < max ? n : max;
	for (int k = 0; k < n; k++) {
		double mpdp;
		out[k].node = list[k];
		sc_node_drawn(c, list[k], &out[k].pose, &mpdp);
		out[k].w_m = c->nodes[list[k]].w_dp * mpdp;
		out[k].h_m = c->nodes[list[k]].h_dp * mpdp;
	}
	return n;
}

static bool
inside(double x, double y, double left, double top, double w, double h)
{
	return x >= left && x <= left + w && y >= top && y <= top + h;
}

// The resize zone of 3.3: an L around each corner, measured in dp of the size rule. -1: x, y is in none
static int
corner_at(const struct sc_node *n, double x, double y)
{
	bool right = x > n->w_dp / 2, bottom = y > n->h_dp / 2;
	double scale = n->mpdp / n->law;
	double a = (right ? x - n->w_dp : -x) * scale, b = (bottom ? y - n->h_dp : -y) * scale; // outwards
	bool zone = a <= 28 && b <= 28 && ((a >= -94 && b >= -20) || (a >= -20 && b >= -94));
	return zone ? (bottom ? 2 : 0) + (right ? 1 : 0) : -1;
}

static bool
can_be_hit(const struct sc *c, int i, bool modal)
{
	const struct sc_node *n = &c->nodes[i];
	switch (n->kind) {
	case SC_TIP:
	case SC_CORNER:
	case SC_CURSOR:
	case SC_TOAST:
	case SC_IMMERSION:
	case SC_PALM: return false;
	case SC_KEYBOARD: return true;
	default: return !modal || sc_kind_modal(c->nodes[root_of(c, i)].kind);
	}
}

static bool
modal_open(const struct sc *c)
{
	return kind_visible(c, SC_DIALOG) || kind_visible(c, SC_POWER);
}

static bool
meets(const struct sc *c, const double o[3], const double d[3], struct hit *h)
{
	const struct sc_node *n = &c->nodes[h->node];
	struct sc_pose pose;
	double mpdp;
	sc_node_drawn(c, h->node, &pose, &mpdp);
	h->dist = sc_ray(o, d, &pose, mpdp, n->w_dp, n->h_dp, &h->x, &h->y);
	if (h->dist < 0) {
		return false;
	}
	if (n->kind == SC_WINDOW) {
		h->corner = corner_at(n, h->x, h->y);
		return h->corner >= 0 || inside(h->x, h->y, 0, 0, n->w_dp, n->h_dp);
	}
	for (int r = n->nregions - 1; r >= 0; r--) {
		const struct sc_region *e = &n->regions[r];
		if (inside(h->x, h->y, e->x, e->y, e->w, e->h)) {
			h->region = r;
			return true;
		}
	}
	return false;
}

static struct hit
pick(const struct sc *c, const double o[3], const double d[3])
{
	int list[SC_MAX_NODES], n = drawing_order(c, list);
	bool modal = modal_open(c);
	while (n-- > 0) {
		struct hit h = {.node = list[n], .region = -1, .corner = -1};
		if (can_be_hit(c, h.node, modal) && meets(c, o, d, &h)) {
			return h;
		}
	}
	return (struct hit){.node = -1, .region = -1, .corner = -1};
}

int
sc_pick(const struct sc *c, const double o[3], const double d[3], int *region, int *corner, double *x, double *y)
{
	struct hit h = pick(c, o, d);
	*region = h.region;
	*corner = h.corner;
	*x = h.x;
	*y = h.y;
	return h.node;
}

/*
 * Where things come up.
 */

static void
face(const struct sc *c, struct sc_node *n) // 2.3; the dock always faces the head fully (3.5)
{
	if (n->kind == SC_DOCK) {
		face_fully(c->head.p, n->pose.p, n->pose.q);
	} else {
		sc_facing(c->head.p, n->pose.p, n->kind != SC_WINDOW, n->pose.q);
	}
}

// Puts a panel in a direction from the head.
static void
put(struct sc *c, struct sc_node *n, double yaw, double elev, double d)
{
	sc_direction(c->head.p, yaw, elev, d, n->pose.p);
	face(c, n);
	n->mpdp = sc_law(d, sc_kind_k(c, n->kind));
	n->placed = true;
}

static struct sc_pose
standing_place(const struct sc *c) // the position and the yaw of the head
{
	struct sc_pose at = c->head;
	yaw_pitch(sc_yaw_deg(c->head.q), 0, at.q);
	return at;
}

static void
place_dock(struct sc *c, struct sc_node *n)
{
	double pitch = sc_pitch_deg(c->head.q);
	bool raised = pitch > LOOK_UP;
	double elev = (raised ? pitch : 0) + (n->upper ? 25 : raised ? -37 : -31);
	put(c, n, sc_yaw_deg(c->head.q), fmin(elev, 85), DOCK_DIST);
}

// The direction above the dock, or below it when it hangs above the horizon (3.1, 3.4).
static void
beside_dock(const struct sc *c, const struct sc_node *dock, double *yaw, double *elev)
{
	*yaw = yaw_to(c->head.p, dock->pose.p);
	*elev = elevation(c->head.p, dock->pose.p);
	// Whoever lies on the back has it above the horizon, but still below the line of sight, or looks just at it (3.5).
	bool below = !dock->upper && *elev < sc_pitch_deg(c->head.q) + 5;
	*elev += *elev > 0 && !below ? -DOCK_TURN : DOCK_TURN;
}

// 3.4. from: what the user acted on; open: the exclusive panel this one replaces, or -1.
static void
place_panel(struct sc *c, struct sc_node *n, int from, int open)
{
	double yaw, elev;
	from = root_of(c, from);
	bool dock = is_kind(c, from, SC_DOCK) && c->nodes[from].placed;
	if (dock) {
		beside_dock(c, &c->nodes[from], &yaw, &elev);
		put(c, n, yaw, elev, PANEL_DIST);
	} else {
		bool panel = from >= 0 && sc_kind_exclusive(c->nodes[from].kind) && c->nodes[from].placed;
		const struct sc_node *old = panel ? &c->nodes[from] : open >= 0 ? &c->nodes[open] : NULL;
		if (old && old != n) {
			put(c, n, yaw_to(c->head.p, old->pose.p), elevation(c->head.p, old->pose.p), PANEL_DIST);
		} else {
			n->placed = false;
		}
	}
	// Above the dock is where the user looks next, also when the head is bent down to it so far that it is just out of view.
	bool next = dock && turn(sc_yaw_deg(c->head.q), yaw) <= 40;
	if (!n->placed || (!next && !sc_in_view(&c->head, &n->pose))) {
		double pitch = sc_pitch_deg(c->head.q);
		put(c, n, sc_yaw_deg(c->head.q), pitch >= LOOK_UP ? pitch - 2 : -2, PANEL_DIST);
	}
}

// 3.7: distance and height above the direction of the head.
static void
headed_place(enum sc_kind kind, double *d, double *up)
{
	switch (kind) {
	case SC_DIALOG: *d = 1.1, *up = 0; break;
	case SC_POWER: *d = 1.0, *up = 8; break;
	case SC_TOAST: *d = 1.0, *up = 12.6; break;
	case SC_VOLUME: *d = 1.0, *up = 16.5; break;
	case SC_IMMERSION: *d = 1.0, *up = 21.1; break;
	default: *d = 1.2, *up = 25.5; break; // popup
	}
}

static void
place_headed(struct sc *c, struct sc_node *n)
{
	double d, up;
	headed_place(n->kind, &d, &up);
	put(c, n, sc_yaw_deg(c->head.q), clamp(sc_pitch_deg(c->head.q) + up, -80, 80), d);
}

// 3.8: the direction in which the keyboard belongs now.
static void
keyboard_place(const struct sc *c, double *yaw, double *elev)
{
	double pitch = sc_pitch_deg(c->head.q), level = pitch > LOOK_UP ? pitch : 0;
	*yaw = sc_yaw_deg(c->head.q);
	*elev = level - 30;
	const struct sc_node *w = c->focus >= 0 ? &c->nodes[c->focus] : NULL;
	if (!w || turn(*yaw, yaw_to(c->head.p, w->pose.p)) > 40) {
		return; // the user does not look towards the window: nobody would see the keyboard there
	}
	// Below the bar of the window, or below the window while it has none.
	double low = -w->h_dp / 2 * w->mpdp, edge[3];
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *b = &c->nodes[i];
		if (b->visible && b->kind == SC_BAR && b->parent == c->focus) {
			low -= b->h_dp * w->law;
		}
	}
	to_room(&w->pose, 0, low, 0, edge);
	*yaw = yaw_to(c->head.p, w->pose.p);
	*elev = clamp(elevation(c->head.p, edge) - 13.2, -45, level - 30);
}

// That is the place of the keys. The row of words above them does not move them.
#define KEYS_H 400.0 // dp

static void
keys_middle(const struct sc_node *n, double out[3])
{
	to_room(&n->pose, 0, (KEYS_H - n->h_dp) / 2 * n->mpdp, 0, out);
}

static void
place_keyboard(struct sc *c, struct sc_node *n)
{
	double yaw, elev, p[3];
	keyboard_place(c, &yaw, &elev);
	put(c, n, yaw, elev, n->user_d);
	to_room(&n->pose, 0, (n->h_dp - KEYS_H) / 2 * n->mpdp, 0, p);
	memcpy(n->pose.p, p, sizeof(p));
}

// Called when another window has the focus or the one with the focus has moved.
static void
keyboard_follow(struct sc *c)
{
	int i = sc_node_kind(c, SC_KEYBOARD);
	if (i < 0 || !c->nodes[i].visible || !c->have_head || (c->press.active && c->press.node == i)) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	double yaw, elev, to[3], now[3];
	keyboard_place(c, &yaw, &elev);
	sc_direction(c->head.p, yaw, elev, 1, to);
	sub(to, c->head.p, to);
	keys_middle(n, now);
	sub(now, c->head.p, now);
	if (angle(now, to) > 10) {
		place_keyboard(c, n);
	}
}

// Whether something that is asked for again can stay where it is. The dock and the keyboard have their place below the
// field that 3.1 calls visible; for them the rule at the end of 3.5 is used.
static bool
at_hand(const struct sc *c, const struct sc_node *n)
{
	if (n->kind != SC_DOCK && n->kind != SC_KEYBOARD) {
		return sc_in_view(&c->head, &n->pose);
	}
	double d = distance(c->head.p, n->pose.p);
	bool near = n->kind == SC_DOCK ? d >= 1.2 && d <= 2.4 : d >= 0.2 && d <= 1.2;
	return near && turn(sc_yaw_deg(c->head.q), yaw_to(c->head.p, n->pose.p)) <= 40 && seen_from_front(c->head.p, &n->pose);
}

// 3.4: how far each window steps back while this panel is open. When the panel takes the place of another one, they go on
// from where they are.
static void
step_back(struct sc *c, const struct sc_node *panel)
{
	double to[3];
	sub(panel->pose.p, c->head.p, to);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!n->used || n->kind != SC_WINDOW || !n->placed) {
			continue;
		}
		double v[3], normal[3];
		sub(n->pose.p, c->head.p, v);
		axis(n->pose.q, 2, normal);
		double d = len(v), b = fmax(0.05, 1.5 * 0.01 / 0.45 * (d - 0.45)), in = dot(v, normal);
		double after = d * d - 2 * b * in + b * b, behind = len(to) + 0.05; // after: squared
		if (in < 0 && angle(v, to) < 45 && after < dot(to, to)) {
			b = in + sqrt(in * in - d * d + behind * behind);
		}
		n->back0 = stepped(c, n);
		n->back = b;
	}
	c->shift = 0;
	c->shift_on = true;
	c->shift_t = c->t;
}

// Which place in the row of 3.1 a window gets that comes up in this direction. Starts a new row when the direction or
// the user is somewhere else, or nothing is left of the old one.
static int
place_in_row(struct sc *c, int i, const double dir[3])
{
	int place = 0;
	bool same = c->row_valid && angle(dir, c->row_dir) <= 15 && distance(c->head.p, c->row_pos) <= 0.5;
	for (int k = 0; k < SC_MAX_NODES; k++) {
		struct sc_node *n = &c->nodes[k];
		if (!same) {
			n->row = -1;
		} else if (k != i && n->kind == SC_WINDOW && n->row >= place && shows(c, k)) {
			place = n->row + 1;
		}
	}
	if (place == 0) {
		memcpy(c->row_dir, dir, sizeof(c->row_dir));
		memcpy(c->row_pos, c->head.p, sizeof(c->row_pos));
		c->row_valid = true;
	}
	return place;
}

// 3.1: a little in front of a window that is so far away. Whoever stands closer to that one than windows are ever put gets
// the new one in front of it all the same.
static double
step_nearer(double d)
{
	return d > 0.45 ? 0.45 + (d - 0.45) * 0.95 : 0.95 * d;
}

// 3.1: where a new window goes. from: what the user acted on, or -1.
static void
place_window(struct sc *c, int i, int from)
{
	struct sc_node *n = &c->nodes[i];
	double dir[3], d;
	from = root_of(c, from);
	const struct sc_node *f = from >= 0 && from != i && c->nodes[from].placed ? &c->nodes[from] : NULL;
	bool beside_window = f && f->kind == SC_WINDOW;
	if (f && f->kind == SC_DOCK) {
		double yaw, elev;
		beside_dock(c, f, &yaw, &elev);
		sc_direction(c->head.p, yaw, elev, 1, dir);
		sub(dir, c->head.p, dir);
	} else if (f && (beside_window || sc_kind_exclusive(f->kind))) {
		sub(f->pose.p, c->head.p, dir);
	} else {
		forward(c->head.q, dir);
	}
	d = len(dir);
	if (!unit(dir)) {
		forward(c->head.q, dir);
	}
	n->row = -1;
	if (beside_window) {
		d = step_nearer(d);
	} else {
		n->row = place_in_row(c, i, dir);
		d = 0.45 + 1.30 * pow(0.95, n->row);
	}
	along(c->head.p, dir, d, n->pose.p);
	if (beside_window) {
		memcpy(n->pose.q, f->pose.q, sizeof(n->pose.q));
	} else {
		face(c, n);
	}
	n->k = sc_kind_k(c, SC_WINDOW);
	n->mpdp = n->law = sc_law(d, n->k);
	n->back = n->back0 = 0;
	n->placed = true;
	measure(c, true);
	// 6.4: the windows are arranged for another place now.
	if (distance(c->head.p, c->origin.p) > 0.5 || turn(sc_yaw_deg(c->origin.q), yaw_to(c->head.p, n->pose.p)) > 45) {
		c->origin = standing_place(c);
	}
}

/*
 * What is visible, and who has the focus.
 */

static void
no_candidate(struct sc *c)
{
	c->cand_node = -1;
	c->cand_t = -1;
}

static void
hover_set(struct sc *c, const struct hit *h)
{
	c->hover_node = h->node;
	c->hover_region = h->region;
	c->hover_corner = h->corner;
	c->hover_x = h->x;
	c->hover_y = h->y;
	no_candidate(c);
	emit(c, (struct sc_event){.type = SC_EV_HOVER, .node = h->node, .region = h->region, .corner = h->corner, .x = h->x,
	                          .y = h->y, .by = c->pointer});
}

static void
hover_nothing(struct sc *c)
{
	if (c->hover_node >= 0) {
		hover_set(c, &(struct hit){.node = -1, .region = -1, .corner = -1});
	}
}

static void
set_focus(struct sc *c, int i)
{
	if (i == c->focus) {
		return;
	}
	c->focus = i;
	if (i >= 0) {
		c->nodes[i].used_n = ++c->used_n;
	}
	emit(c, (struct sc_event){.type = SC_EV_FOCUS, .node = i, .region = -1});
	keyboard_follow(c);
}

// The visible window that was used last, or -1.
static int
used_last(const struct sc *c)
{
	int best = -1;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c->nodes[i];
		if (n->visible && n->kind == SC_WINDOW && (best < 0 || n->used_n > c->nodes[best].used_n)) {
			best = i;
		}
	}
	return best;
}

// The only place where a node becomes visible or not. Called after every change that may matter; why: what has caused it.
static void
refresh(struct sc *c, enum sc_reason why)
{
	bool was[SC_MAX_NODES], now[SC_MAX_NODES], changed = false;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if ((n->kind == SC_MENU || n->kind == SC_TIP) && (n->parent < 0 || !shows(c, n->parent))) {
			n->wanted = false; // a menu or a name does not come back by itself, also when the room view has hidden it meanwhile
		}
		was[i] = c->nodes[i].visible;
		now[i] = shows(c, i) && (!c->room || in_room_view(c->nodes[i].kind));
		changed = changed || was[i] != now[i];
	}
	if (!changed) {
		return;
	}
	const struct sc_press *p = &c->press;
	if (p->active && (!now[p->node] || (p->target >= 0 && !now[p->target]))) {
		press_finish(c, true);
	}
	if (c->hover_node >= 0 && !now[c->hover_node]) {
		hover_nothing(c);
	}
	if (c->cand_node >= 0 && !now[c->cand_node]) {
		no_candidate(c);
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (was[i] == now[i]) {
			continue;
		}
		bool parent = why != SC_WHY_ROOM && n->parent >= 0 && was[n->parent] != now[n->parent];
		n->visible = now[i];
		n->since = c->t;
		if (parent && !now[i] && n->kind != SC_BAR) {
			n->wanted = false; // a menu or a name does not come back by itself
		}
		emit(c, (struct sc_event){.type = SC_EV_SHOWN, .node = i, .region = -1, .flag = now[i],
		                          .reason = parent ? SC_WHY_PARENT : why});
	}
	if (modal_open(c) && !c->press.active && c->hover_node >= 0 && !can_be_hit(c, c->hover_node, true)) {
		hover_nothing(c); // a dialog has come up: what was lit is out of reach
	}
	if (c->focus < 0 || !c->nodes[c->focus].visible) {
		set_focus(c, used_last(c));
	}
}

/*
 * Showing and hiding.
 */

static void
hide_kind(struct sc *c, enum sc_kind kind, enum sc_reason why)
{
	bool any = false;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c->nodes[i].used && c->nodes[i].kind == kind && c->nodes[i].wanted) {
			c->nodes[i].wanted = false;
			any = true;
		}
	}
	if (any) {
		refresh(c, why);
	}
}

static void
close_panel(struct sc *c, enum sc_reason why)
{
	int i = open_panel(c);
	if (i >= 0) {
		c->nodes[i].wanted = false;
		refresh(c, why);
	}
}

// Opens an exclusive panel in place of the one that is open (3.4).
static void
show_panel(struct sc *c, int i, int from, enum sc_reason why)
{
	struct sc_node *n = &c->nodes[i];
	int open = open_panel(c);
	if (open == i && (!c->have_head || at_hand(c, n))) {
		return;
	}
	if (c->have_head) {
		place_panel(c, n, from, open);
	} else {
		n->from = from;
	}
	if (open >= 0 && open != i) {
		c->nodes[open].wanted = false;
		refresh(c, SC_WHY_REPLACED);
	}
	n->wanted = true;
	if (!c->have_head) {
		return;
	}
	refresh(c, why);
	step_back(c, n);
	int dock = sc_node_kind(c, SC_DOCK);
	if (dock >= 0 && root_of(c, from) != dock && c->nodes[dock].placed && !at_hand(c, &c->nodes[dock])) {
		place_dock(c, &c->nodes[dock]);
	}
}

static void
place(struct sc *c, struct sc_node *n)
{
	if (n->kind == SC_DOCK) {
		place_dock(c, n);
	} else if (n->kind == SC_KEYBOARD) {
		place_keyboard(c, n);
	} else {
		place_headed(c, n);
	}
}

void
sc_show(struct sc *c, int i, int from)
{
	if (!valid(c, i)) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	from = valid(c, from) ? from : -1;
	switch (n->kind) {
	case SC_WINDOW:
	case SC_CORNER:
	case SC_CURSOR:
	case SC_PALM: return;
	case SC_BAR:
	case SC_MENU:
	case SC_TIP: break;
	default:
		if (sc_kind_exclusive(n->kind)) {
			show_panel(c, i, from, SC_WHY_ASKED);
			return;
		}
		if (c->have_head && !(n->wanted && n->placed && at_hand(c, n)) && !(c->press.active && c->press.node == i)) {
			place(c, n);
		}
	}
	n->wanted = true;
	refresh(c, SC_WHY_ASKED);
}

void
sc_hide(struct sc *c, int i)
{
	if (!valid(c, i)) {
		return;
	}
	enum sc_kind kind = c->nodes[i].kind;
	if (kind == SC_WINDOW || kind == SC_CORNER || kind == SC_CURSOR || kind == SC_PALM) {
		return;
	}
	c->nodes[i].wanted = false;
	refresh(c, SC_WHY_ASKED);
}

/*
 * Windows.
 */

static void
end_only(struct sc *c)
{
	if (c->only >= 0) {
		c->only = -1;
		refresh(c, SC_WHY_ONLY);
	}
}

// Whatever would hide or cover a window that comes up goes away (3.4, 3.9).
static void
make_way(struct sc *c, int i)
{
	close_panel(c, SC_WHY_WINDOW);
	if (c->only != i) {
		end_only(c);
	}
}

static void
let_go(struct sc *c, int i) // the node is moved by somebody else now
{
	if (c->press.active && (c->press.node == i || c->press.target == i)) {
		press_finish(c, true);
	}
}

static void
come_up(struct sc *c, int i)
{
	c->nodes[i].used_n = ++c->used_n; // also when it is not visible yet: the focus is for it then
	refresh(c, SC_WHY_ASKED);
	if (c->nodes[i].visible) {
		set_focus(c, i);
	}
}

void
sc_window_place(struct sc *c, int i, int from)
{
	if (!is_kind(c, i, SC_WINDOW)) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	from = valid(c, from) ? from : -1;
	let_go(c, i);
	make_way(c, i);
	n->min = false;
	n->wanted = true;
	if (!c->have_head) {
		n->from = from;
		n->placed = false;
		n->used_n = ++c->used_n;
		refresh(c, SC_WHY_ASKED);
		return;
	}
	place_window(c, i, from);
	step_in_front(c, i);
	come_up(c, i);
	keyboard_follow(c);
}

void
sc_window_set(struct sc *c, int i, const struct sc_pose *pose, double width_m)
{
	struct sc_pose to = *pose;
	if (!is_kind(c, i, SC_WINDOW) || !sane(to.p, 3) || !sane(to.q, 4) || !sane(&width_m, 1) || width_m <= 0) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	bool first = !n->wanted || !n->placed;
	let_go(c, i);
	if (first) {
		make_way(c, i);
	}
	sc_qnorm(to.q);
	n->pose = to;
	n->k = sc_kind_k(c, SC_WINDOW);
	n->law = sc_law(c->have_head ? distance(c->head.p, to.p) : 1.75, n->k);
	n->mpdp = n->w_dp > 0 ? width_m / n->w_dp : n->law;
	n->row = -1;
	n->back = n->back0 = 0;
	n->placed = n->wanted = true;
	measure(c, true);
	if (first) {
		come_up(c, i);
	} else if (c->focus == i) {
		keyboard_follow(c);
	}
}

void
sc_set_origin(struct sc *c, const double p[3], double yaw)
{
	if (sane(p, 3) && isfinite(yaw)) {
		memcpy(c->origin.p, p, sizeof(c->origin.p));
		yaw_pitch(yaw, 0, c->origin.q);
		c->origin_known = true;
	}
}

// The window that hides the middle of this one from the user, the topmost if there are several, or -1.
static int
hidden_by(const struct sc *c, int i)
{
	const struct sc_node *n = &c->nodes[i];
	double to[3], x, y;
	int best = -1;
	sub(n->pose.p, c->head.p, to);
	for (int k = 0; k < SC_MAX_NODES; k++) {
		const struct sc_node *o = &c->nodes[k];
		if (k != i && o->used && o->kind == SC_WINDOW && shows(c, k) && drawn_after(c, k, i) &&
		    (best < 0 || drawn_after(c, k, best)) && sc_ray(c->head.p, to, &o->pose, o->mpdp, o->w_dp, o->h_dp, &x, &y) >= 0 &&
		    inside(x, y, 0, 0, o->w_dp, o->h_dp)) {
			best = k;
		}
	}
	return best;
}

// Puts a window at another distance in the same direction, where it looks as large as before.
static void
set_distance(struct sc *c, struct sc_node *n, double d)
{
	double dir[3], was = distance(c->head.p, n->pose.p);
	sub(n->pose.p, c->head.p, dir);
	if (unit(dir)) {
		along(c->head.p, dir, d, n->pose.p);
		n->mpdp *= sc_law(d, n->k) / sc_law(was, n->k);
		n->law = sc_law(d, n->k);
	}
}

// 3.1: what stands nearer already does not hide a window that comes up. That one goes a step in front of it, and the others stay
// where the user has them.
static void
step_in_front(struct sc *c, int i)
{
	for (int k = 0, over = hidden_by(c, i); k < SC_MAX_NODES && over >= 0; k++, over = hidden_by(c, i)) {
		set_distance(c, &c->nodes[i], step_nearer(distance(c->head.p, c->nodes[over].pose.p)));
		measure(c, true);
	}
}

// 3.1: windows that were opened one after the other often stand right behind each other. The one that is called and the one
// that hides it change their distances from the head: both stay where the user sees them, and none comes nearer every time.
// What is fixed in the room stays there, and the other one makes way.
static void
come_forward(struct sc *c, int i, int over)
{
	struct sc_node *n = &c->nodes[i], *o = &c->nodes[over];
	double far = distance(c->head.p, n->pose.p), near = distance(c->head.p, o->pose.p);
	if (n->locked && !o->locked) {
		set_distance(c, o, far > 0.45 ? 0.45 + (far - 0.45) / 0.95 : far / 0.95);
	} else if (o->locked || near >= far - EPS) {
		set_distance(c, n, step_nearer(near));
	} else {
		int row = n->row;
		n->row = o->row;
		o->row = row;
		set_distance(c, n, near);
		set_distance(c, o, far);
	}
	measure(c, true);
}

// Whether a window that is called is where the user can see it (3.1). Whoever has bent the head down to the dock for that
// looks up again: what is in view from there, where a new window would come up, counts as well.
static bool
can_be_seen(const struct sc *c, const struct sc_node *n, int from)
{
	if (sc_in_view(&c->head, &n->pose)) {
		return true;
	}
	from = root_of(c, from);
	if (!is_kind(c, from, SC_DOCK) || !c->nodes[from].placed) {
		return false;
	}
	struct sc_pose up = c->head;
	double yaw, elev;
	beside_dock(c, &c->nodes[from], &yaw, &elev);
	yaw_pitch(yaw, elev, up.q);
	return sc_in_view(&up, &n->pose);
}

void
sc_window_raise(struct sc *c, int i, int from)
{
	if (!is_kind(c, i, SC_WINDOW) || !c->nodes[i].wanted) {
		return; // no picture yet
	}
	struct sc_node *n = &c->nodes[i];
	make_way(c, i);
	n->min = false;
	if (!n->placed) {
		n->used_n = ++c->used_n;
		return; // waits for the head
	}
	bool away = c->have_head && !can_be_seen(c, n, from);
	if (away) {
		let_go(c, i);
		place_window(c, i, valid(c, from) ? from : -1);
	}
	int over = c->have_head ? hidden_by(c, i) : -1;
	for (int k = 0; k < SC_MAX_NODES && over >= 0; k++) {
		let_go(c, i);
		let_go(c, over);
		come_forward(c, i, over);
		over = hidden_by(c, i);
	}
	come_up(c, i);
	if (away) {
		keyboard_follow(c);
	}
}

// The last visible window is gone: the library comes up when there is nothing else to go on from (3.4).
static void
nothing_left(struct sc *c)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c->nodes[i].used && c->nodes[i].kind == SC_WINDOW && shows(c, i)) {
			return;
		}
	}
	int dock = sc_node_kind(c, SC_DOCK), library = sc_node_kind(c, SC_LIBRARY);
	if (library >= 0 && open_panel(c) < 0 && (dock < 0 || !shows(c, dock))) {
		show_panel(c, library, -1, SC_WHY_EMPTY);
	}
}

void
sc_window_min(struct sc *c, int i, bool min)
{
	if (!min) {
		sc_window_raise(c, i, -1);
		return;
	}
	if (!is_kind(c, i, SC_WINDOW) || c->nodes[i].min) {
		return;
	}
	bool was = shows(c, i);
	if (c->only == i) {
		end_only(c); // first, so that the focus has somewhere to go
	}
	c->nodes[i].min = true;
	refresh(c, SC_WHY_ASKED);
	if (was) {
		nothing_left(c);
	}
}

void
sc_window_lock(struct sc *c, int i, bool locked)
{
	if (is_kind(c, i, SC_WINDOW) && c->nodes[i].locked != locked) {
		c->nodes[i].locked = locked;
		emit(c, (struct sc_event){.type = SC_EV_LOCKED, .node = i, .region = -1, .flag = locked});
	}
}

void
sc_window_only(struct sc *c, int i)
{
	if (i < 0) {
		end_only(c);
		return;
	}
	if (!is_kind(c, i, SC_WINDOW) || !c->nodes[i].wanted || !c->nodes[i].placed || c->only == i) {
		return;
	}
	sc_window_raise(c, i, -1);
	c->only = i;
	refresh(c, SC_WHY_ONLY);
}

/*
 * Nodes come and go.
 */

int
sc_node_add(struct sc *c, const char *id, enum sc_kind kind)
{
	bool one = kind == SC_CORNER || kind == SC_CURSOR || kind == SC_PALM; // there is only one of each
	if (!id || !id[0] || strlen(id) >= SC_NAME || (int)kind < 0 || kind >= SC_KINDS || sc_node_find(c, id) >= 0 ||
	    (one && sc_node_kind(c, kind) >= 0)) {
		return -1;
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (n->used) {
			continue;
		}
		if (kind == SC_PALM) {
			palm_off(c); // what has begun without a picture does not go on with one
		}
		*n = (struct sc_node){.used = true, .kind = kind, .parent = -1, .row = -1, .from = -1, .calm_t = -1};
		n->pose.q[3] = 1;
		memcpy(n->id, id, strlen(id) + 1);
		if (kind == SC_KEYBOARD) {
			n->user_d = 0.45;
		}
		return i;
	}
	return -1;
}

void
sc_node_remove(struct sc *c, int i)
{
	if (!valid(c, i)) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	bool window = n->kind == SC_WINDOW && shows(c, i);
	if (c->only == i) {
		end_only(c);
	}
	if (n->kind == SC_PALM) {
		palm_off(c);
	}
	n->wanted = false;
	refresh(c, SC_WHY_ASKED);
	for (int k = 0; k < SC_MAX_NODES; k++) {
		if (c->nodes[k].parent == i) {
			c->nodes[k].parent = -1;
		}
		if (c->nodes[k].from == i) {
			c->nodes[k].from = -1;
		}
	}
	for (int k = 0; k < COUNT(c->seen); k++) {
		if (c->seen[k].node == i) {
			c->seen[k].node = -1;
		}
	}
	n->used = false; // its name stays readable for those who look at the last events
	if (window) {
		nothing_left(c);
	}
}

void
sc_node_size(struct sc *c, int i, double w_dp, double h_dp)
{
	if (!valid(c, i) || !(w_dp > 0) || !(h_dp > 0) || w_dp > 1e5 || h_dp > 1e5) {
		return;
	}
	if (c->press.active && c->press.is_resize && c->press.node == i) {
		return; // the user is changing it; this is the echo of a size from a moment ago
	}
	c->nodes[i].w_dp = w_dp;
	c->nodes[i].h_dp = h_dp;
}

static int
region_find(const struct sc_node *n, const char *name)
{
	for (int r = 0; r < n->nregions; r++) {
		if (!strcmp(n->regions[r].name, name)) {
			return r;
		}
	}
	return -1;
}

bool
sc_node_regions(struct sc *c, int i, const struct sc_region *r, int count)
{
	if (!valid(c, i) || c->nodes[i].kind == SC_WINDOW || count < 0 || count > SC_MAX_REGIONS) {
		return false;
	}
	for (int k = 0; k < count; k++) {
		if ((int)r[k].kind < 0 || r[k].kind >= SC_R_KINDS || !isfinite(r[k].x) || !isfinite(r[k].y) || !isfinite(r[k].w) ||
		    !isfinite(r[k].h)) {
			return false;
		}
	}
	// Whatever is pointed at or held goes on when the new table has a region of the same name.
	struct sc_node *n = &c->nodes[i];
	struct sc_press *p = &c->press;
	bool held = p->active && p->node == i;
	int *const index[] = {c->hover_node == i ? &c->hover_region : NULL, c->cand_node == i ? &c->cand_region : NULL,
	                      held ? &p->region : NULL, held ? &p->scroll : NULL};
	char name[COUNT(index)][SC_NAME] = {{0}};
	bool had[COUNT(index)] = {false};
	for (int k = 0; k < COUNT(index); k++) {
		had[k] = index[k] && *index[k] >= 0;
		if (had[k]) {
			memcpy(name[k], n->regions[*index[k]].name, SC_NAME);
		}
	}
	if (count > 0) {
		memmove(n->regions, r, (size_t)count * sizeof(*r));
	}
	n->nregions = count;
	for (int k = 0; k < count; k++) {
		n->regions[k].name[SC_NAME - 1] = 0;
	}
	for (int k = 0; k < COUNT(index); k++) {
		if (had[k]) {
			*index[k] = region_find(n, name[k]);
		}
	}
	if (had[0] && (c->hover_region < 0 || !lights_up(n, c->hover_region))) {
		hover_nothing(c);
	}
	if (had[1] && c->cand_region < 0) {
		no_candidate(c);
	}
	// A list that is pulled goes on when the button it is held at has moved out of sight.
	bool gone = p->is_drag && had[3] ? p->scroll < 0 : had[2] && p->region < 0 && !p->is_move && !p->dead;
	if (held && gone) {
		press_finish(c, true);
	}
	return true;
}

void
sc_node_attach(struct sc *c, int i, int parent, double ax, double ay, enum sc_align align, double lift)
{
	if (!valid(c, i) || !sc_kind_attached(c->nodes[i].kind) || !isfinite(ax) || !isfinite(ay) || !isfinite(lift)) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	if (!valid(c, parent) || (n->kind == SC_BAR && c->nodes[parent].kind != SC_WINDOW)) {
		parent = -1;
	}
	for (int k = parent; k >= 0; k = c->nodes[k].parent) {
		if (k == i) {
			return; // it would hang on itself
		}
	}
	n->parent = parent;
	n->ax = ax;
	n->ay = ay;
	n->align = align;
	n->lift = lift;
	n->placed = true;
	refresh(c, SC_WHY_ASKED);
}

/*
 * Pressing (4.4): what a hand or a controller holds, from closing to opening.
 */

static bool
by_controller(enum sc_source by)
{
	return by == SC_BY_CTRL_LEFT || by == SC_BY_CTRL_RIGHT;
}

static bool
by_touch(enum sc_source by)
{
	return by == SC_BY_TOUCH_LEFT || by == SC_BY_TOUCH_RIGHT;
}

static double
long_time(const struct sc_press *p) // 4.4: from here on holding still means something
{
	return by_controller(p->by) || p->finger ? 0.45 : 0.75;
}

// How near and how far something can be moved, and over which distance it gives way beyond that (3.2, 3.8).
static void
limits(enum sc_kind kind, double *lo, double *hi, double *soft)
{
	*lo = kind == SC_KEYBOARD ? 0.30 : 0.45;
	*hi = kind == SC_KEYBOARD ? 1.0 : 6.0;
	*soft = kind == SC_KEYBOARD ? 0.05 : 0.5;
}

static double
rubber(double d, double lo, double hi, double soft)
{
	if (d < lo) {
		return lo - 0.05 * (1 - exp((d - lo) / 0.05));
	}
	return d > hi ? hi + soft * (1 - exp((hi - d) / soft)) : d;
}

// A movement begins when the hand has already gone a little way. What it holds catches up within a tenth of a second
// instead of jumping there. 0 ... 1
static double
caught_up(const struct sc *c)
{
	return sc_ease((c->t - c->press.sent_t) / 0.1);
}

static void
send_press(struct sc *c, enum sc_event_type type, bool flag)
{
	const struct sc_press *p = &c->press;
	emit(c, (struct sc_event){.type = type, .node = p->node, .region = p->region, .x = p->x0, .y = p->y0, .flag = flag,
	                          .by = p->by});
}

// part: how much of the way the point has gone already.
static void
send_drag(struct sc *c, enum sc_phase phase, double part)
{
	const struct sc_press *p = &c->press;
	double dx = (p->x - p->x0) * part, dy = (p->y - p->y0) * part;
	emit(c, (struct sc_event){.type = SC_EV_DRAG, .node = p->node, .region = p->scroll >= 0 ? p->scroll : p->region,
	                          .x = p->x0 + dx, .y = p->y0 + dy, .dx = dx, .dy = dy, .held = p->is_long, .phase = phase,
	                          .by = p->by});
}

static void
send_move(struct sc *c, enum sc_phase phase)
{
	emit(c, (struct sc_event){.type = SC_EV_WINDOW_MOVE, .node = c->press.target, .region = -1, .phase = phase,
	                          .by = c->press.by});
}

static void
send_resize(struct sc *c, enum sc_phase phase)
{
	const struct sc_node *n = &c->nodes[c->press.node];
	emit(c, (struct sc_event){.type = SC_EV_WINDOW_RESIZE, .node = c->press.node, .region = -1, .corner = c->press.corner,
	                          .w_dp = n->w_dp, .h_dp = n->h_dp, .phase = phase, .by = c->press.by});
}

static void
send_zoom(struct sc *c, enum sc_phase phase)
{
	const struct sc_press *p = &c->press;
	emit(c, (struct sc_event){.type = SC_EV_ZOOM, .node = p->node, .region = -1, .x = p->x0, .y = p->y0, .value = p->zoom,
	                          .phase = phase, .by = p->by});
}

// Puts what is being moved at a distance from the head; dir: unit vector.
static void
carry(struct sc *c, const double dir[3], double d)
{
	const struct sc_press *p = &c->press;
	struct sc_node *n = &c->nodes[p->target];
	double law = sc_law(d, sc_kind_k(c, n->kind));
	along(c->head.p, dir, d, n->pose.p);
	face(c, n);
	n->mpdp = p->mpdp0 * law / p->law0;
	if (n->kind == SC_WINDOW) {
		n->law = law;
	}
}

// by: how far the held point has gone since the press began.
static void
move_on(struct sc *c, const double by[3])
{
	struct sc_press *p = &c->press;
	const struct sc_node *n = &c->nodes[p->target];
	double raw[3], v[3], last[3], kept[3], lo, hi, soft;
	limits(n->kind, &lo, &hi, &soft);
	along(p->pose0.p, by, caught_up(c), raw);
	sub(raw, c->head.p, v);
	sub(n->pose.p, c->head.p, last);
	double d = len(v);
	if (!unit(v) || (d < lo && dot(v, last) <= 0)) {
		memcpy(v, last, sizeof(v)); // pulled past the head: it stays in front
		d = 0;
		if (!unit(v)) {
			forward(c->head.q, v);
		}
	}
	// How far the hand goes on after a limit has been reached is forgotten. Otherwise nothing would move until it has
	// come back all the way, and close to the head the direction would be left to chance.
	d = clamp(d, lo - 0.1, hi + 3 * soft);
	along(c->head.p, v, d, kept);
	sub(kept, raw, kept);
	along(p->pose0.p, kept, 1, p->pose0.p);
	carry(c, v, rubber(d, lo, hi, soft));
}

static void
move_end(struct sc *c)
{
	struct sc_node *n = &c->nodes[c->press.target];
	double v[3], lo, hi, soft;
	limits(n->kind, &lo, &hi, &soft);
	sub(n->pose.p, c->head.p, v);
	double d = clamp(len(v), lo, hi);
	if (unit(v)) {
		carry(c, v, d);
	}
	measure(c, true);
	if (n->kind == SC_DOCK) {
		n->upper = elevation(c->head.p, n->pose.p) > sc_pitch_deg(c->head.q);
	} else if (n->kind == SC_KEYBOARD) {
		n->user_d = d;
	}
	send_move(c, SC_END);
}

static double
even(double v)
{
	return 2 * floor(v / 2 + 0.5);
}

// 3.3: the size that goes with where the corner is held now. last: it has been let go.
static bool
resize_on(struct sc *c, bool last)
{
	const struct sc_press *p = &c->press;
	struct sc_node *n = &c->nodes[p->node];
	double right, up, under = last ? 1 : 0.8, over = last ? 1 : 1.3;
	corner_signs(p->corner, &right, &up);
	double w = p->w0 + 2 * right * (p->x - p->x0), h = p->h0 - 2 * up * (p->y - p->y0);
	w = even(clamp(w, c->cfg.min_w * under, c->cfg.max_w * over));
	h = even(clamp(h, c->cfg.min_h * under, c->cfg.max_h * over));
	if (!last && fabs(w - n->w_dp) < 2 && fabs(h - n->h_dp) < 2) {
		return false;
	}
	n->w_dp = w;
	n->h_dp = h;
	return true;
}

// The only way a press ends. lost: the hand is out of sight, or what it holds goes away.
static void
press_finish(struct sc *c, bool lost)
{
	const struct sc_press *p = &c->press;
	bool moved = p->is_move || p->is_resize, still = !lost && !moved && !p->is_drag && !p->dead;
	c->press.active = false;
	if (p->is_zoom) {
		send_zoom(c, SC_END);
		return;
	}
	if (p->is_move) {
		move_end(c);
	} else if (p->is_resize) {
		resize_on(c, true);
		send_resize(c, SC_END);
	} else if (p->is_drag) {
		send_drag(c, lost ? SC_CANCEL : SC_END, 1);
	}
	if (p->corner < 0) {
		send_press(c, still && !p->is_long ? SC_EV_CLICK : SC_EV_UP, still && p->is_long);
	} else if (still && p->held < long_time(p) - EPS &&
	           inside(p->x0, p->y0, 0, 0, c->nodes[p->node].w_dp, c->nodes[p->node].h_dp)) {
		// 3.3: nobody has pulled at it, so it was about what lies under the corner.
		send_press(c, SC_EV_DOWN, false);
		send_press(c, SC_EV_CLICK, false);
	}
	if (moved && c->focus >= 0 && c->focus == (p->is_move ? p->target : p->node)) {
		keyboard_follow(c);
	}
}

// 4.2: the point of a window that was looked at a moment ago. When the fingers close, the eyes are often off to the next
// thing already.
static void
look_back(const struct sc *c, struct hit *at)
{
	const struct sc_seen *found = NULL;
	for (int k = 0; k < c->seen_n; k++) {
		const struct sc_seen *s = &c->seen[(c->seen_head + k) % COUNT(c->seen)];
		if (s->node == at->node && (!found || s->t <= c->t - 0.1 + EPS)) {
			found = s;
		}
	}
	if (found) {
		at->x = found->x;
		at->y = found->y;
	}
}

// 3.6: while a menu is open, a pinch anywhere else closes it and does nothing more. true: that is what has happened
static bool
menu_left(struct sc *c, const struct hit *under)
{
	if (!kind_visible(c, SC_MENU) || is_kind(c, c->hover_node, SC_MENU)) {
		return false;
	}
	if (is_kind(c, under->node, SC_MENU)) {
		return c->hover_node >= 0; // the eyes have only just come to the menu, something else is still lit
	}
	hide_kind(c, SC_MENU, SC_WHY_OUTSIDE);
	return true;
}

static int
scroll_at(const struct sc_node *n, double x, double y)
{
	for (int r = n->nregions - 1; r >= 0; r--) {
		const struct sc_region *e = &n->regions[r];
		if (e->kind == SC_R_SCROLL && inside(x, y, e->x, e->y, e->w, e->h)) {
			return r;
		}
	}
	return -1;
}

// What moves when this region is held and pulled, or -1.
static int
moved_by(const struct sc *c, int node, enum sc_region_kind kind)
{
	const struct sc_node *n = &c->nodes[node];
	if (kind != SC_R_MOVE) {
		return -1;
	}
	return n->kind == SC_DOCK || n->kind == SC_KEYBOARD ? node : window_of(c, node);
}

// A hand or a controller closes, or a finger touches. under: what the ray or the finger meets now; it counts only where
// nothing is lit. finger: it touches
static void
press_begin(struct sc *c, const struct sc_input *in, const struct hit *under, int hand, bool finger)
{
	struct hit at = {.node = c->hover_node, .region = c->hover_region, .corner = c->hover_corner, .x = c->hover_x,
	                 .y = c->hover_y};
	if (menu_left(c, under)) {
		return;
	}
	if (at.node < 0) {
		if (under->region < 0 || c->nodes[under->node].regions[under->region].kind != SC_R_SCROLL) {
			return;
		}
		at = *under; // a list can be pulled between its buttons as well
	}
	const struct sc_node *n = &c->nodes[at.node];
	enum sc_region_kind kind = at.region >= 0 ? n->regions[at.region].kind : SC_R_AREA;
	if (n->kind == SC_WINDOW && at.corner < 0 && c->pointer == SC_BY_EYES) {
		look_back(c, &at);
	}
	struct sc_press *p = &c->press;
	*p = (struct sc_press){.active = true, .by = c->pointer, .hand = hand, .finger = finger, .node = at.node,
	                       .region = at.region, .corner = at.corner, .scroll = -1, .target = moved_by(c, at.node, kind), .t0 = c->t,
	                       .x0 = at.x, .y0 = at.y, .x = at.x, .y = at.y, .w0 = n->w_dp, .h0 = n->h_dp};
	if (p->target < 0 && kind != SC_R_SLIDER) {
		p->scroll = scroll_at(n, at.x, at.y);
	}
	sc_node_drawn(c, at.node, &p->pose0, &p->mpdp0);
	to_room(&p->pose0, (at.x - n->w_dp / 2) * p->mpdp0, (n->h_dp / 2 - at.y) * p->mpdp0, 0, p->point0);
	sc_neck(&c->head, p->neck0);
	double d = distance(c->head.p, p->point0);
	if (by_controller(p->by)) {
		p->ray_len = distance(c->ray_o, p->point0);
	} else if (by_touch(p->by)) {
		memcpy(p->hand0, finger ? in->hand[hand].tip : in->hand[hand].pinch_p, sizeof(p->hand0));
		p->gain = 1;
	} else {
		const double *q = in->hand[hand].pinch_p;
		sub(q, p->neck0, p->hand0);
		p->gain = p->corner >= 0 || p->target >= 0 ? fmax(1, d / fmax(distance(c->head.p, q), 0.2)) : 0.84 * (1 + 2 * d);
	}
	if (p->target >= 0) {
		const struct sc_node *m = &c->nodes[p->target];
		p->pose0 = m->pose; // where it stands, not where it has stepped back to
		p->mpdp0 = m->mpdp;
		p->law0 = sc_law(distance(c->head.p, m->pose.p), sc_kind_k(c, m->kind));
	}
	if (p->corner < 0) {
		send_press(c, SC_EV_DOWN, false);
	}
	int window = window_of(c, at.node);
	if (window >= 0) {
		set_focus(c, window);
		close_panel(c, SC_WHY_WINDOW);
	}
}

// The way of the held point since the press began. false: not far enough to be more than a trembling hand
static bool
held_way(struct sc *c, const struct sc_input *in, double dt, double by[3])
{
	struct sc_press *p = &c->press;
	if (by_controller(p->by)) {
		double held[3], lo, hi, soft, y = in->ctrl[p->hand].stick_y;
		if (p->target >= 0 && fabs(y) > 0.2) {
			// The stick pushes it away and pulls it near, but not beyond the limits.
			const struct sc_node *n = &c->nodes[p->target];
			double d = distance(c->head.p, n->pose.p);
			limits(n->kind, &lo, &hi, &soft);
			dt = fmin(dt, 0.1); // one long frame is not a long push
			p->ray_len *= y > 0 ? (d < hi ? exp(1.2 * y * dt) : 1) : (d > lo && p->ray_len > 0.10 ? exp(1.2 * y * dt) : 1);
		}
		along(c->ray_o, c->ray_d, p->ray_len, held);
		sub(held, p->point0, by);
		return len(by) > 0.01 * fmax(1, p->ray_len);
	}
	if (by_touch(p->by)) {
		// What a hand has got hold of goes exactly where the hand goes.
		const struct sc_node *n = &c->nodes[p->node];
		sub(p->finger ? in->hand[p->hand].tip : in->hand[p->hand].pinch_p, p->hand0, by);
		if (!p->finger) {
			return len(by) > 0.015;
		}
		// A finger pushes along the surface; how deep it is in there means nothing.
		double out[3];
		axis(p->pose0.q, 2, out);
		along(by, out, -dot(by, out), by);
		bool inner = p->corner < 0 && (p->region < 0 || p->scroll >= 0 || n->regions[p->region].kind == SC_R_SLIDER);
		return len(by) > (inner ? 0.012 : 0.03);
	}
	double neck[3];
	sc_neck(&c->head, neck);
	sub(in->hand[p->hand].pinch_p, neck, by);
	sub(by, p->hand0, by);
	bool far = len(by) > 0.015;
	for (int i = 0; i < 3; i++) {
		by[i] = neck[i] - p->neck0[i] + p->gain * by[i];
	}
	return far;
}

// Where the held point is on the plane of the node now.
static void
held_point(struct sc *c, const double by[3])
{
	struct sc_press *p = &c->press;
	if (by_controller(p->by)) {
		double x, y;
		if (sc_ray(c->ray_o, c->ray_d, &p->pose0, p->mpdp0, p->w0, p->h0, &x, &y) >= 0) {
			p->x = x;
			p->y = y;
		} // else it points past the plane: the last point counts
		return;
	}
	double right[3], up[3];
	axis(p->pose0.q, 0, right);
	axis(p->pose0.q, 1, up);
	p->x = p->x0 + dot(by, right) / p->mpdp0;
	p->y = p->y0 - dot(by, up) / p->mpdp0;
}

// The hand has gone far enough: what becomes of the press.
static void
press_moves(struct sc *c)
{
	struct sc_press *p = &c->press;
	p->sent_t = c->t;
	if (p->corner >= 0) {
		p->is_resize = true;
		send_resize(c, SC_BEGIN);
	} else if (p->target >= 0) {
		p->is_move = true;
		sc_window_lock(c, p->target, false);
		send_move(c, SC_BEGIN);
	} else if (p->region < 0 || p->scroll >= 0 || c->nodes[p->node].regions[p->region].kind == SC_R_SLIDER) {
		p->is_drag = true;
		send_drag(c, SC_BEGIN, 0);
	} else {
		p->dead = true;
	}
}

// The hand is still closed, and where it is is known.
static void
press_holds(struct sc *c, const struct sc_input *in, double dt)
{
	struct sc_press *p = &c->press;
	double by[3], x = p->x, y = p->y;
	bool far = held_way(c, in, dt, by), begins = !p->is_move && !p->is_drag && !p->is_resize;
	if (p->dead || (begins && !far)) {
		return;
	}
	if (begins) {
		press_moves(c);
	}
	if (p->is_move) {
		struct sc_pose was = c->nodes[p->target].pose;
		move_on(c, by);
		if (!begins && memcmp(&was, &c->nodes[p->target].pose, sizeof(was)) != 0) {
			send_move(c, SC_MOVE);
		}
		return;
	}
	held_point(c, by);
	if (begins) {
		return;
	}
	if (p->is_drag) {
		if (p->x != x || p->y != y || c->t - dt - p->sent_t < 0.1) {
			send_drag(c, SC_MOVE, caught_up(c));
		}
	} else if (c->t - p->sent_t >= 0.2 - EPS && resize_on(c, false)) {
		p->sent_t = c->t;
		send_resize(c, SC_MOVE);
	}
}

// gone: the hand or the controller has been out of sight for too long (5.3).
/*
 * Two hands (5.6).
 */

static double
hands_apart(const struct sc_input *in)
{
	return clamp(distance(in->hand[0].pinch_p, in->hand[1].pinch_p), 0.1, 2);
}

// One hand holds the content of a window. Has the other one closed for the same content, soon enough?
static bool
second_hand(const struct sc *c, const struct edges *e)
{
	const struct sc_press *p = &c->press;
	if (!p->active || p->is_zoom || p->finger || by_controller(p->by) || p->corner >= 0 || p->target >= 0 ||
	    c->nodes[p->node].kind != SC_WINDOW || !c->hand_closed[p->hand] || c->t - p->t0 > 0.5 + EPS) {
		return false;
	}
	int h = 1 - p->hand;
	struct hit at = e->grab[h];
	if (e->pinch[h]) {
		double look[3];
		forward(c->head.q, look);
		at = eyes_count(c) ? pick(c, c->gaze_o, c->gaze_d) : pick(c, c->head.p, look);
	}
	return at.node == p->node && at.corner < 0;
}

static void
zoom_begin(struct sc *c, const struct sc_input *in)
{
	struct sc_press p = c->press;
	press_finish(c, true); // what the first hand has begun is taken back: no click, and what was scrolled ends
	p.is_long = p.is_drag = p.dead = false;
	p.is_zoom = true;
	p.apart0 = hands_apart(in);
	p.zoom = 1;
	c->press = p;
	send_zoom(c, SC_BEGIN);
}

static void
zoom_step(struct sc *c, const struct sc_input *in, const struct edges *e)
{
	bool open = false;
	for (int h = 0; h < 2; h++) {
		open = open || e->gone[h] || (in->hand[h].tracked && !c->hand_closed[h]);
	}
	if (open) {
		press_finish(c, false); // the hand that is still closed does nothing until it has been open
		return;
	}
	double zoom = hands_apart(in) / c->press.apart0;
	if (in->hand[0].tracked && in->hand[1].tracked && fabs(zoom / c->press.zoom - 1) >= 0.005) {
		c->press.zoom = zoom;
		send_zoom(c, SC_MOVE);
	}
}

static void
press_step(struct sc *c, const struct sc_input *in, double dt, bool gone)
{
	struct sc_press *p = &c->press;
	bool ctrl = by_controller(p->by);
	bool tracked = ctrl ? in->ctrl[p->hand].tracked : in->hand[p->hand].tracked;
	bool closed = ctrl ? c->trig_down[p->hand] : p->finger ? c->near[p->hand].down : c->hand_closed[p->hand];
	if (gone) {
		press_finish(c, true);
		return;
	}
	// When the fingers have opened, the point between them has moved with them. That is not where the user wants it.
	if (tracked && closed) {
		press_holds(c, in, dt);
		p->held = c->t - p->t0; // so one long frame in which it opens again does not make a click a long press
	}
	bool still = !p->is_move && !p->is_drag && !p->is_resize && !p->dead;
	// Holding still means nothing where something can be moved: whoever thinks for a second can still move it.
	if (still && !p->is_long && p->corner < 0 && p->target < 0 && p->held >= long_time(p) - EPS) {
		p->is_long = true;
		send_press(c, SC_EV_LONG, false);
	}
	if (tracked && !closed) {
		press_finish(c, false);
	}
}

/*
 * The palm button (5.4).
 */

static void
palm_event(struct sc *c, enum sc_event_type type)
{
	int i = sc_node_kind(c, SC_PALM);
	if (i < 0) {
		return;
	}
	const struct sc_node *n = &c->nodes[i];
	struct sc_region whole = {.w = n->w_dp, .h = n->h_dp};
	const struct sc_region *r = n->nregions > 0 ? &n->regions[0] : &whole;
	emit(c, (struct sc_event){.type = type, .node = i, .region = n->nregions > 0 ? 0 : -1, .x = r->x + r->w / 2,
	                          .y = r->y + r->h / 2, .by = SC_BY_PALM});
}

// The button goes, and comes back only after the hand has come to rest again.
static void
palm_off(struct sc *c)
{
	if (c->palm_hand < 0) {
		return;
	}
	if (c->palm_down) {
		c->palm_down = false;
		palm_event(c, SC_EV_UP);
	}
	c->palm_t[c->palm_hand] = -1;
	c->palm_hand = -1;
	int i = sc_node_kind(c, SC_PALM);
	if (i >= 0) {
		c->nodes[i].wanted = false;
		refresh(c, SC_WHY_HAND);
	}
}

static bool
eyes_count(const struct sc *c) // 4.1: they are to point, and it is known where they look
{
	return c->cfg.pointing == SC_POINT_EYES && c->gaze_ok && c->t - c->gaze_t <= UNSEEN + EPS;
}

static void
palm_place(const struct sc_hand_in *s, int hand, double out[3])
{
	double thumb[3]; // the side where the thumb is
	if (hand == 0) {
		cross(s->palm_n, s->palm_f, thumb);
	} else {
		cross(s->palm_f, s->palm_n, thumb);
	}
	unit(thumb);
	along(s->palm_p, thumb, 0.078, out);
	along(out, s->palm_f, 0.058, out);
	along(out, s->palm_n, 0.052, out);
}

// The conditions of 5.4 that hold for appearing and, with other limits, for staying. off: how far the ray passes by.
static bool
palm_shown(const struct sc *c, const struct sc_hand_in *s, int hand, bool stay, double *off)
{
	double button[3], to[3], look[3], head[3], palm[3];
	palm_place(s, hand, button);
	forward(c->head.q, look);
	sub(c->head.p, s->palm_p, head);
	sub(s->palm_p, c->head.p, palm);
	// Without the eyes the middle of the view counts, also when a controller points.
	bool eyes = c->pointer == SC_BY_EYES || (by_touch(c->pointer) && eyes_count(c));
	const double *o = eyes ? c->gaze_o : c->head.p, *d = eyes ? c->gaze_d : look;
	for (int i = 0; i < 3; i++) {
		to[i] = 0.75 * button[i] + 0.25 * s->palm_p[i] - o[i];
	}
	along(to, d, -fmax(dot(to, d), 0), to);
	*off = len(to);
	return *off <= (eyes ? 0.10 : 0.15) + (stay ? 0.05 : 0) && angle(s->palm_n, head) <= (stay ? 60 : 45) &&
	       angle(look, palm) <= (stay ? 40 : 32) && len(palm) >= (stay ? 0.20 : 0.26);
}

// Which hand asks for the button now, or -1.
static int
palm_raised(const struct sc *c, const struct sc_input *in)
{
	int best = -1;
	double nearest = 0;
	for (int h = 0; h < 2; h++) {
		const struct sc_hand_in *s = &in->hand[h];
		double off;
		bool rests = c->palm_t[h] >= 0 && c->t - c->palm_t[h] >= 0.5 - EPS;
		if (rests && c->hand_open[h] && s->open >= 0.7 && palm_shown(c, s, h, false, &off) && (best < 0 || off < nearest)) {
			best = h;
			nearest = off;
		}
	}
	return best;
}

static void
palm_step(struct sc *c, const struct sc_input *in)
{
	for (int h = 0; h < 2; h++) {
		const struct sc_hand_in *s = &in->hand[h];
		if (!s->tracked || !s->palm_valid) {
			c->palm_t[h] = -1;
		} else if (c->palm_t[h] < 0 || distance(s->palm_p, c->palm_p[h]) > 0.005) {
			memcpy(c->palm_p[h], s->palm_p, sizeof(s->palm_p));
			c->palm_t[h] = c->t;
		}
	}
	if (!c->cfg.palm || !c->head_ok) {
		palm_off(c);
		return;
	}
	if (c->palm_hand < 0 && !c->press.active) {
		c->palm_hand = palm_raised(c, in);
	}
	if (c->palm_hand < 0) {
		return;
	}
	const struct sc_hand_in *s = &in->hand[c->palm_hand];
	bool seen = s->tracked && s->palm_valid;
	double off;
	if (seen && palm_shown(c, s, c->palm_hand, true, &off)) {
		c->palm_bad_t = -1;
	} else if (c->palm_bad_t < 0) {
		c->palm_bad_t = c->t;
	}
	if (!c->palm_down && c->palm_bad_t >= 0 && c->t - c->palm_bad_t >= 0.2 - EPS) {
		palm_off(c);
		return;
	}
	int i = sc_node_kind(c, SC_PALM);
	if (i >= 0 && seen) {
		struct sc_node *n = &c->nodes[i];
		palm_place(s, c->palm_hand, n->pose.p);
		face_fully(c->head.p, n->pose.p, n->pose.q);
		n->mpdp = SC_DP_M;
		n->placed = n->wanted = true;
		refresh(c, SC_WHY_HAND);
	}
}

// The hand with the button closes, holds and opens. What it does belongs to the button alone: nothing else is pressed
// while palm_down is set.
static void
palm_press(struct sc *c, const struct sc_input *in, const struct edges *e)
{
	int h = c->palm_hand;
	if (h < 0) {
		return;
	}
	double at[3];
	sc_neck(&c->head, at);
	sub(in->hand[h].pinch_p, at, at);
	if (e->pinch[h] && !c->press.active) {
		c->palm_down = true;
		c->palm_spent = false;
		c->palm_t0 = c->t;
		memcpy(c->palm_p0, at, sizeof(at));
		palm_event(c, SC_EV_DOWN);
	}
	if (!c->palm_down) {
		return;
	}
	if (e->gone[h]) {
		palm_off(c);
		return;
	}
	if (c->hand_closed[h] && in->hand[h].tracked && distance(at, c->palm_p0) > 0.2) {
		c->palm_spent = true; // taken away from the button: the user has thought better of it
	}
	// Not in the frame in which it is open again: that may have been a long one.
	if (!c->palm_spent && c->hand_closed[h] && in->hand[h].tracked && c->t - c->palm_t0 > 0.6 + EPS) {
		c->palm_spent = true;
		if (c->room) {
			sc_room(c, false, SC_BY_PALM); // whatever is pressed then does nothing else
		} else {
			emit_action(c, SC_ACT_CONTROL, SC_BY_PALM);
		}
	}
	if (!c->hand_closed[h]) {
		bool pressed = !c->palm_spent;
		palm_off(c);
		if (pressed) {
			sc_home(c, SC_BY_PALM);
		}
	}
}

/*
 * Actions (6).
 */

void
sc_room(struct sc *c, bool on, enum sc_source by)
{
	if (c->room == on) {
		return;
	}
	c->room = on;
	emit_action(c, on ? SC_ACT_ROOM_ON : SC_ACT_ROOM_OFF, by);
	if (on) {
		palm_off(c);
	}
	for (int i = 0; !on && c->have_head && i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (n->used && n->wanted && !n->visible && sc_kind_headed(n->kind)) {
			place_headed(c, n); // they belong in front of the head, which has turned meanwhile
		}
	}
	refresh(c, SC_WHY_ROOM);
}

void
sc_home(struct sc *c, enum sc_source by) // 6.1
{
	if (c->room) {
		sc_room(c, false, by);
		return;
	}
	emit_action(c, SC_ACT_HOME, by);
	hide_kind(c, SC_MENU, SC_WHY_HOME);
	hide_kind(c, SC_POWER, SC_WHY_HOME);
	if (kind_visible(c, SC_DIALOG)) {
		return;
	}
	int open = open_panel(c), library = sc_node_kind(c, SC_LIBRARY);
	bool here = open >= 0 && (!c->have_head || at_hand(c, &c->nodes[open]));
	close_panel(c, SC_WHY_HOME);
	if (!here && library >= 0) {
		show_panel(c, library, -1, SC_WHY_HOME);
	}
}

// The safety circle and the front of other surroundings go by where the user is now (6.6, 6.7).
static void
stand_here(struct sc *c)
{
	memcpy(c->circle, c->head.p, sizeof(c->circle));
	c->front = sc_yaw_deg(c->head.q);
}

static void
move_with(const struct sc_pose *by, struct sc_pose *pose)
{
	sc_pose_mul(by, pose, pose);
}

void
sc_recenter(struct sc *c, enum sc_source by) // 6.4
{
	if (!c->have_head) {
		return;
	}
	if (c->press.active) {
		press_finish(c, true);
	}
	emit_action(c, SC_ACT_RECENTER, by);
	struct sc_pose now = standing_place(c), way;
	sc_pose_inv(&c->origin, &way);
	sc_pose_mul(&now, &way, &way); // from the old place to the new one
	c->origin = now;
	stand_here(c);
	sc_qrot(way.q, c->row_dir, c->row_dir);
	to_room(&way, c->row_pos[0], c->row_pos[1], c->row_pos[2], c->row_pos);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!n->used || !n->placed) {
			continue;
		}
		if (n->kind == SC_WINDOW && n->locked) {
			n->row = -1;
		} else if (n->kind == SC_WINDOW) {
			move_with(&way, &n->pose);
		} else if (n->kind == SC_DOCK) {
			place_dock(c, n);
		}
	}
	measure(c, true);
	if (c->focus >= 0 && !sc_in_view(&c->head, &c->nodes[c->focus].pose)) {
		place_window(c, c->focus, -1);
		step_in_front(c, c->focus);
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!n->used || !n->wanted) {
			continue;
		}
		if (sc_kind_exclusive(n->kind)) {
			place_panel(c, n, -1, -1);
			step_back(c, n);
		} else if (n->kind == SC_KEYBOARD) {
			place_keyboard(c, n);
		} else if (sc_kind_headed(n->kind)) {
			place_headed(c, n);
		}
	}
}

double
sc_immersion_drawn(const struct sc *c)
{
	return c->immersion * c->safety;
}

// 6.6: the front of other surroundings is where the user looks when they come into sight. before: what was drawn until now
static void
into_sight(struct sc *c, double before)
{
	if (before < SC_SEEN && sc_immersion_drawn(c) >= SC_SEEN) {
		c->front = sc_yaw_deg(c->head.q);
	}
}

void
sc_set_scenery(struct sc *c, bool on)
{
	if (on && !c->scenery) {
		c->front = sc_yaw_deg(c->head.q);
	}
	c->scenery = on;
}

static void
immersion_to(struct sc *c, double value, double t)
{
	double before = sc_immersion_drawn(c);
	value = value < 1e-6 ? 0 : value > 1 - 1e-6 ? 1 : value; // as many steps back as forwards leave 1e-17
	if (value == c->immersion) {
		return;
	}
	c->immersion = value;
	c->immersion_t = fmax(t, 0);
	into_sight(c, before);
	emit(c, (struct sc_event){.type = SC_EV_IMMERSION, .node = -1, .region = -1, .value = value, .phase = SC_MOVE});
}

void
sc_set_immersion(struct sc *c, double value)
{
	if (isfinite(value)) {
		immersion_to(c, value, c->t);
	}
}

/*
 * Keys (6.2).
 */

static void
clicked(struct sc *c, enum sc_key key, int times)
{
	if (key == SC_KEY_CROWN && times == 1) {
		sc_home(c, SC_BY_KEY);
	} else if (key == SC_KEY_CROWN && times == 2) {
		sc_room(c, !c->room, SC_BY_KEY);
	} else if (key == SC_KEY_FUNCTION && times == 1) {
		emit_action(c, SC_ACT_CONTROL, SC_BY_KEY);
	} else if (key == SC_KEY_FUNCTION && times == 4) {
		emit_action(c, SC_ACT_POINTING, SC_BY_KEY);
	}
}

// Does what has become due until t.
static void
keys_until(struct sc *c, double t)
{
	static const enum sc_key counted[] = {SC_KEY_CROWN, SC_KEY_FUNCTION};
	struct sc_keystate *crown = &c->keys[SC_KEY_CROWN];
	if (crown->down && !crown->spent && t - crown->t_down >= 0.5 - EPS) {
		crown->spent = true;
		crown->count = 0;
		sc_recenter(c, SC_BY_KEY);
	}
	for (int i = 0; i < COUNT(counted); i++) {
		struct sc_keystate *k = &c->keys[counted[i]];
		if (!k->down && k->count != 0 && t - k->t_up >= 0.3 - EPS) {
			int times = k->count;
			k->count = 0;
			clicked(c, counted[i], times);
		}
	}
}

static void
volume_key(struct sc *c, enum sc_key key)
{
	struct sc_keystate *function = &c->keys[SC_KEY_FUNCTION];
	if (key == SC_KEY_VOLUME_UP && function->down) {
		function->spent = true;
		function->count = 0;
		emit_action(c, SC_ACT_SCREENSHOT, SC_BY_KEY);
	} else {
		emit_action(c, key == SC_KEY_VOLUME_UP ? SC_ACT_VOLUME_UP : SC_ACT_VOLUME_DOWN, SC_BY_KEY);
	}
}

static void
key_changed(struct sc *c, enum sc_key key, bool down, double t)
{
	struct sc_keystate *k = &c->keys[key];
	k->down = down;
	if (key == SC_KEY_VOLUME_UP || key == SC_KEY_VOLUME_DOWN) {
		if (down) {
			volume_key(c, key);
		}
		return;
	}
	if (!down) {
		k->t_up = t;
		k->count += k->spent ? 0 : 1;
		return;
	}
	k->t_down = t;
	// Whoever ends the room view with the double click that has started it means one thing, not two: the second press is
	// left out as well. count -1 stands for that.
	k->spent = c->room || k->count < 0;
	if (c->room) {
		k->count = -1;
		sc_room(c, false, SC_BY_KEY);
	}
}

void
sc_key(struct sc *c, enum sc_key key, bool down, double t)
{
	if ((int)key < 0 || key >= SC_KEYS) {
		return;
	}
	t = isfinite(t) ? t : c->t;
	keys_until(c, down ? t : fmin(t, c->t)); // let go, it may have been so since the last frame: a long one is no long press
	struct sc_keystate *k = &c->keys[key];
	if (k->down == down) {
		// A key that repeats, or a release without its press. Every event comes through a process of its own (sway starts
		// psl-spacectl), so a release can overtake its press: then both count when the press is there.
		k->early = !down;
		k->t_early = t;
		return;
	}
	bool both = down && k->early && t - k->t_early < 0.1;
	k->early = false;
	key_changed(c, key, down, t);
	if (both) {
		key_changed(c, key, false, t);
	}
}

void
sc_crown_turn(struct sc *c, double turns, double t)
{
	if (!isfinite(turns)) {
		return;
	}
	t = isfinite(t) ? t : c->t;
	keys_until(c, t);
	struct sc_keystate *k = &c->keys[SC_KEY_CROWN];
	if (k->down && !k->spent) {
		k->spent = true;
		k->count = 0;
	}
	immersion_to(c, c->immersion + turns, t);
}

/*
 * Head, eyes, hands and controllers (4.1, 5).
 */

static bool
sane_pose(struct sc_pose *pose)
{
	const double *q = pose->q;
	if (!sane(pose->p, 3) || !sane(q, 4) || !(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3] > 1e-12)) {
		return false;
	}
	sc_qnorm(pose->q);
	return true;
}

// Whatever has a number in it that cannot be used counts as not tracked.
static void
clean(struct sc_input *in)
{
	in->head_valid = in->head_valid && sane_pose(&in->head);
	in->gaze_valid = in->gaze_valid && sane(in->gaze_o, 3) && sane(in->gaze_d, 3) && unit(in->gaze_d);
	for (int i = 0; i < 2; i++) {
		struct sc_hand_in *h = &in->hand[i];
		struct sc_ctrl_in *s = &in->ctrl[i];
		h->tracked = h->tracked && isfinite(h->pinch_m) && sane(h->pinch_p, 3);
		h->tip_valid = h->tip_valid && h->tracked && sane(h->tip, 3);
		h->palm_valid = h->palm_valid && sane(h->palm_p, 3) && sane(h->palm_n, 3) && sane(h->palm_f, 3) && unit(h->palm_n) &&
		                unit(h->palm_f) && isfinite(h->open);
		s->tracked = s->tracked && isfinite(s->trigger) && isfinite(s->stick_y) && sane_pose(&s->aim);
		s->stick_y = clamp(s->stick_y, -1, 1);
	}
}

// Everything that was asked for before anybody knew where the user is.
static void
head_found(struct sc *c)
{
	if (!c->origin_known) {
		c->origin = standing_place(c);
	}
	stand_here(c);
	int panel = open_panel(c);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_DOCK) && c->nodes[i].wanted) {
			place_dock(c, &c->nodes[i]); // first: others go by its direction
		}
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!is_kind(c, i, SC_WINDOW) || !n->wanted) {
			continue;
		}
		if (n->placed) {
			n->law = sc_law(distance(c->head.p, n->pose.p), n->k);
		} else {
			place_window(c, i, n->from);
			step_in_front(c, i);
		}
	}
	measure(c, true);
	if (panel >= 0) {
		place_panel(c, &c->nodes[panel], c->nodes[panel].from, -1);
		step_back(c, &c->nodes[panel]);
	}
	refresh(c, SC_WHY_ASKED);
	set_focus(c, used_last(c));
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (n->used && n->wanted && (n->kind == SC_KEYBOARD || sc_kind_headed(n->kind))) {
			place(c, n);
		}
	}
	refresh(c, SC_WHY_ASKED);
}

static void
head_step(struct sc *c, const struct sc_input *in, double dt)
{
	c->head_ok = in->head_valid;
	if (!c->head_ok) {
		if (c->press.active) {
			press_finish(c, true);
		}
		palm_off(c);
		return;
	}
	if (c->have_head && dt > 0) {
		double part = 1 - exp(-dt / 0.1), r[4];
		const double back[4] = {-c->head.q[0], -c->head.q[1], -c->head.q[2], c->head.q[3]};
		sc_qmul(in->head.q, back, r);
		c->head_v += (distance(in->head.p, c->head.p) / dt - c->head_v) * part;
		c->head_w += (DEG(2 * atan2(len(r), fabs(r[3]))) / dt - c->head_w) * part;
	}
	c->head = in->head;
	if (!c->have_head) {
		c->have_head = true;
		head_found(c);
	}
}

// 4.1: small movements of the eyes are smoothed, jumps are followed at once.
static void
gaze_step(struct sc *c, const struct sc_input *in)
{
	double gap = c->t - c->gaze_t;
	if (!in->gaze_valid || (c->gaze_ok && gap <= 0)) {
		return;
	}
	double part = 1;
	if (c->gaze_ok && gap <= 0.05 + EPS) {
		double speed = RAD(angle(in->gaze_d, c->gaze_d)) / gap, tau = c->cfg.gaze_s * clamp((1.0 - speed) / (1.0 - 0.4), 0, 1);
		part = tau > 0 ? 1 - exp(-gap / tau) : 1;
	}
	double way[3];
	sub(in->gaze_d, c->gaze_d, way);
	along(c->gaze_d, way, part, c->gaze_d);
	unit(c->gaze_d);
	memcpy(c->gaze_o, in->gaze_o, sizeof(c->gaze_o));
	c->gaze_t = c->t;
	c->gaze_ok = true;
}

// 5.3: whether something that cannot be seen in this frame is lost. seen: when it was seen last; before: the time of the
// last step. A long frame alone does not lose anything.
static bool
lost(const struct sc *c, bool tracked, double seen, double before)
{
	return !tracked && seen < before && c->t - seen > LOST + EPS;
}

// 5.7: both hands lie on a keyboard: at the same height, the palms down.
static bool
typing_pose(const struct sc_input *in)
{
	const struct sc_hand_in *l = &in->hand[0], *r = &in->hand[1];
	double down = -cos(RAD(65)) + EPS;
	return l->tracked && r->tracked && l->palm_valid && r->palm_valid && l->palm_n[1] <= down && r->palm_n[1] <= down &&
	       fabs(l->palm_p[1] - r->palm_p[1]) <= 0.06 + EPS;
}

static void
hands_step(struct sc *c, const struct sc_input *in, double before, struct edges *e)
{
	bool typing = c->cfg.typing && typing_pose(in);
	for (int i = 0; i < 2; i++) {
		const struct sc_hand_in *s = &in->hand[i];
		e->gone[i] = lost(c, s->tracked, c->hand_t[i], before);
		if (e->gone[i]) {
			c->hand_open[i] = c->hand_closed[i] = false; // it has to be seen open before it can close
		}
		if (!s->tracked) {
			continue;
		}
		c->hand_t[i] = c->t;
		if (s->pinch_m > c->cfg.pinch_open_m) {
			c->hand_open[i] = true;
			c->hand_closed[i] = false;
		} else if (s->pinch_m < c->cfg.pinch_close_m && c->hand_open[i]) {
			c->hand_open[i] = false;
			c->hand_closed[i] = true;
			e->pinch[i] = !typing; // it has to open and close again to count, wherever it goes
		}
	}
}

/*
 * Fingers that touch, hands that take hold (5.5).
 */

// How far a point is in front of a node (negative: behind it), and what is under it there. INFINITY: nothing is
static double
in_front(const struct sc *c, int i, const double p[3], struct hit *h)
{
	struct sc_pose pose;
	double mpdp, o[3], d[3];
	*h = (struct hit){.node = i, .region = -1, .corner = -1};
	sc_node_drawn(c, i, &pose, &mpdp);
	axis(pose.q, 2, d);
	along(p, d, 1, o); // from a metre in front of it straight at it
	for (int k = 0; k < 3; k++) {
		d[k] = -d[k];
	}
	return meets(c, o, d, h) ? h->dist - 1 : INFINITY;
}

// How far a point is from the nearest point of a node, and what is there.
static double
apart(const struct sc *c, int i, const double p[3], struct hit *h)
{
	const struct sc_node *n = &c->nodes[i];
	struct sc_pose pose;
	double mpdp, v[3], a[3][3];
	sc_node_drawn(c, i, &pose, &mpdp);
	sub(p, pose.p, v);
	for (int k = 0; k < 3; k++) {
		axis(pose.q, k, a[k]);
	}
	double x = n->w_dp / 2 + dot(v, a[0]) / mpdp, y = n->h_dp / 2 - dot(v, a[1]) / mpdp;
	*h = (struct hit){.node = i, .region = -1, .corner = -1, .x = clamp(x, 0, n->w_dp), .y = clamp(y, 0, n->h_dp)};
	double beside = hypot(x - h->x, y - h->y) * mpdp;
	if (n->kind == SC_WINDOW) {
		h->corner = corner_at(n, x, y);
		if (h->corner >= 0) {
			h->x = x;
			h->y = y;
		}
	}
	for (int r = n->nregions - 1; n->kind != SC_WINDOW && r >= 0 && h->region < 0; r--) {
		const struct sc_region *e = &n->regions[r];
		if (inside(h->x, h->y, e->x, e->y, e->w, e->h)) {
			h->region = r;
		}
	}
	return hypot(beside, dot(v, a[2]));
}

static bool
within_reach(const struct sc *c, int i, bool modal)
{
	return c->nodes[i].visible && can_be_hit(c, i, modal);
}

// Whether a point is where the user looks.
static bool
looked_at(const struct sc *c, const double p[3])
{
	bool eyes = eyes_count(c);
	double look[3], to[3];
	forward(c->head.q, look);
	sub(p, eyes ? c->gaze_o : c->head.p, to);
	return angle(eyes ? c->gaze_d : look, to) <= NEAR_ANGLE + EPS;
}

static bool
hand_near(const struct sc *c, const struct sc_hand_in *s, bool was)
{
	const double *p[2] = {s->pinch_p, s->tip};
	bool modal = modal_open(c);
	for (int k = 0; k < (s->tip_valid ? 2 : 1); k++) {
		if (!was && !looked_at(c, p[k])) {
			continue;
		}
		for (int i = 0; i < SC_MAX_NODES; i++) {
			struct hit h;
			if (within_reach(c, i, modal) && apart(c, i, p[k], &h) <= (was ? NEAR_OUT : NEAR_IN) + EPS) {
				return true;
			}
		}
	}
	return false;
}

// What two fingers that close at a point take hold of. What is drawn on top counts before what is a little nearer.
static struct hit
grabbed(const struct sc *c, const double p[3])
{
	int list[SC_MAX_NODES], n = drawing_order(c, list);
	bool modal = modal_open(c);
	struct hit best = {.node = -1, .region = -1, .corner = -1};
	double least = NEAR_OUT + EPS;
	while (n-- > 0) {
		struct hit h;
		if (!can_be_hit(c, list[n], modal)) {
			continue;
		}
		double d = apart(c, list[n], p, &h);
		const struct sc_node *m = &c->nodes[h.node];
		if (d > least || (m->kind != SC_WINDOW && h.region < 0)) {
			continue;
		}
		if (lights_up(m, h.region) || m->regions[h.region].kind == SC_R_SCROLL) {
			best = h;
			least = d - 0.01;
		}
	}
	return best;
}

// Which finger points: the one that is closer to what it is in front of. One that has just touched something is still
// about it, though it may not have come out of the surface yet. -1: none
static int
finger_points(const struct sc *c)
{
	const struct sc_near *l = &c->near[0], *r = &c->near[1];
	if (l->node < 0 && r->node < 0) {
		int last = l->up_t > r->up_t ? 0 : 1;
		return c->t - c->near[last].up_t <= TOUCH_AGAIN + EPS ? last : -1;
	}
	return r->node < 0 || (l->node >= 0 && l->depth < r->depth) ? 0 : 1;
}

// How the finger moves towards the surface: counts the frames in which it does so fast and straight.
static void
finger_speed(struct sc_near *f, const double tip[3], const double out[3], double gap)
{
	double v[3], towards[3] = {-out[0], -out[1], -out[2]};
	sub(tip, f->tip, v);
	bool fast = f->t >= 0 && gap <= 0.05 + EPS && len(v) > 0;
	f->on = fast && -dot(v, out) >= TOUCH_FAST * gap && angle(v, towards) <= TOUCH_STRAIGHT ? f->on + 1 : 0;
	f->back = fast && dot(v, out) >= TOUCH_FAST * gap && angle(v, out) <= TOUCH_STRAIGHT ? f->back + 1 : 0;
}

// The finger has touched something: until it is taken back it touches nothing else.
static void
finger_down(struct sc_near *f, const struct sc_hand_in *s, double gap)
{
	double v[3];
	finger_speed(f, s->tip, f->n0, gap);
	sub(s->tip, f->p0, v);
	double depth = dot(v, f->n0);
	f->low = fmin(f->low, fmax(depth, 0));
	if (depth >= f->low + TOUCH_OUT - EPS || f->back >= 2) {
		f->down = false;
	}
}

// What the finger is in front of now. It has to have been in front of something before it can touch it: a finger that
// comes from behind or from the side does not.
static void
finger_ahead(const struct sc *c, struct sc_near *f, const double tip[3])
{
	bool modal = modal_open(c);
	struct hit h;
	if (f->node >= 0) {
		f->depth = within_reach(c, f->node, modal) ? in_front(c, f->node, tip, &h) : INFINITY;
		if (f->depth > NEAR_OUT + EPS) {
			f->node = -1;
		}
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		double d = i != f->node && within_reach(c, i, modal) ? in_front(c, i, tip, &h) : INFINITY;
		if (d >= TOUCH_OUT && d <= NEAR_OUT + EPS && (f->node < 0 || d < f->depth)) {
			f->node = i;
			f->depth = d;
			f->on = 0;
		}
	}
}

// Whether the finger comes down on what it is in front of.
static bool
finger_lands(const struct sc *c, struct sc_near *f, const struct sc_hand_in *s, double gap)
{
	struct sc_pose pose;
	double mpdp, out[3];
	sc_node_drawn(c, f->node, &pose, &mpdp);
	axis(pose.q, 2, out);
	finger_speed(f, s->tip, out, gap);
	if (f->depth > TOUCH_IN + EPS && !(f->on >= 2 && f->depth <= TOUCH_EARLY + EPS)) {
		return false;
	}
	memcpy(f->n0, out, sizeof(out));
	along(s->tip, out, -f->depth, f->p0);
	f->low = fmax(f->depth, 0);
	f->back = 0;
	return true;
}

static void
near_step(struct sc *c, const struct sc_input *in, struct edges *e)
{
	for (int h = 0; h < 2; h++) {
		const struct sc_hand_in *s = &in->hand[h];
		struct sc_near *f = &c->near[h];
		const struct sc_press *p = &c->press;
		bool holds = p->active && p->hand == h && !by_controller(p->by);
		if (e->gone[h] || !c->head_ok || !c->cfg.touch || c->palm_hand == h || (holds && !by_touch(p->by))) {
			if (holds && by_touch(p->by)) {
				press_finish(c, true);
			}
			f->near = f->down = false;
			f->node = f->t = -1;
			f->up_t = NEVER;
			continue;
		}
		if (!s->tracked) {
			f->t = -1; // out of sight for a moment: everything stays as it is
			continue;
		}
		if (c->hand_closed[h]) {
			f->pinch_t = c->t;
		}
		double gap = c->t - f->t;
		if (f->t >= 0 && gap <= 0) {
			continue;
		}
		f->near = f->down || holds || hand_near(c, s, f->near);
		if (e->pinch[h] && f->near && (f->down || looked_at(c, s->pinch_p))) {
			// The finger was only on its way to a pinch.
			if (holds) {
				press_finish(c, true);
			}
			e->pinch[h] = f->down = false;
			f->node = -1;
			e->grab[h] = grabbed(c, s->pinch_p);
		} else if (!s->tip_valid || !f->near) {
			if (holds && p->finger) {
				press_finish(c, true);
			}
			f->down = false;
			f->node = -1;
		} else if (f->down) {
			finger_down(f, s, gap);
			f->up_t = c->t;
			if (!f->down) {
				finger_ahead(c, f, s->tip); // it may come back at once
			}
		} else {
			bool ahead = f->node >= 0;
			finger_ahead(c, f, s->tip);
			if (f->node >= 0 && ahead && finger_lands(c, f, s, gap)) {
				if (s->pinch_m >= c->cfg.pinch_open_m && c->t - f->pinch_t > TOUCH_PINCH) {
					in_front(c, f->node, s->tip, &e->touch[h]);
					f->down = true;
				}
				f->node = -1;
			}
		}
		memcpy(f->tip, s->tip, sizeof(f->tip));
		f->t = s->tip_valid ? c->t : -1;
	}
}

// A finger has touched something, or two have taken hold of it.
static void
touch_begin(struct sc *c, const struct sc_input *in, const struct hit *at, int hand, bool finger)
{
	const struct hit nothing = {.node = -1, .region = -1, .corner = -1};
	if (c->palm_down || (c->press.active && !c->press.finger)) {
		return; // something is being held: what the other hand brushes against meanwhile does not count
	}
	if (c->press.active) {
		press_finish(c, false); // the next key is pressed before the last one was released
	}
	if (!within_reach(c, at->node, modal_open(c))) {
		return; // that has just made it go away
	}
	c->pointer = hand == 0 ? SC_BY_TOUCH_LEFT : SC_BY_TOUCH_RIGHT;
	struct hit lit = lights_up(&c->nodes[at->node], at->region) ? *at : nothing;
	if (!same_target(&lit, c->hover_node, c->hover_region, c->hover_corner)) {
		hover_set(c, &lit);
	}
	c->hover_x = lit.x;
	c->hover_y = lit.y;
	press_begin(c, in, at, hand, finger);
}

static void
controllers_step(struct sc *c, const struct sc_input *in, double before, struct edges *e)
{
	for (int i = 0; i < 2; i++) {
		const struct sc_ctrl_in *s = &in->ctrl[i];
		if (c->ctrl_on && i == c->ctrl) {
			e->ctrl_gone = lost(c, s->tracked, c->ctrl_seen[i], before);
		}
		e->seen[i] = s->tracked && !c->ctrl_was[i] && c->t - c->ctrl_seen[i] > LOST + EPS;
		c->ctrl_was[i] = s->tracked;
		if (!s->tracked) {
			continue;
		}
		c->ctrl_seen[i] = c->t;
		if (e->seen[i]) {
			c->trig_down[i] = s->trigger > 0.2; // held already when it came into sight: not a pull
		} else if (s->trigger >= 0.8 && !c->trig_down[i]) {
			c->trig_down[i] = e->trigger[i] = true;
		} else if (s->trigger <= 0.2) {
			c->trig_down[i] = false;
		}
		if (s->trigger > 0.2 || fabs(s->stick_y) > 0.2) {
			c->ctrl_t = c->t;
		}
	}
}

static void
point_with(struct sc *c, int ctrl)
{
	c->ctrl_on = true;
	c->ctrl = ctrl;
}

// 4.1: what points from now on. Never called while something is pressed.
static void
choose_pointer(struct sc *c, const struct sc_input *in, struct edges *e)
{
	bool seen[2] = {in->ctrl[0].tracked, in->ctrl[1].tracked};
	if (c->ctrl_on && e->trigger[c->ctrl]) {
		return;
	}
	for (int k = 0; k < 2; k++) {
		int i = k ? !c->ctrl : c->ctrl; // when both do something at once: the one that has pointed last, or the right one
		// A controller that comes into sight does not take over from one that is in use.
		if (e->trigger[i] || (e->seen[i] && !(c->ctrl_on && seen[c->ctrl]))) {
			point_with(c, i);
			e->trigger[i] = false; // this pull has only changed what points
			return;
		}
	}
	int other = seen[c->ctrl] ? c->ctrl : seen[!c->ctrl] ? !c->ctrl : -1;
	if (!c->ctrl_on) {
		if (other >= 0 && c->t - fmax(c->hand_t[0], c->hand_t[1]) > UNSEEN + EPS) {
			point_with(c, other);
		}
		return;
	}
	bool used = e->pinch[0] || e->pinch[1] || e->grab[0].node >= 0 || e->grab[1].node >= 0 || e->touch[0].node >= 0 ||
	            e->touch[1].node >= 0;
	if (used && c->t - c->ctrl_t >= 1.5 - EPS) {
		c->ctrl_on = false;
	} else if (c->t - c->ctrl_seen[c->ctrl] > UNSEEN + EPS) {
		c->ctrl_on = false;
		if (other >= 0) {
			point_with(c, other);
		}
	}
}

// Returns whether something else points than in the last frame.
static bool
pointer_step(struct sc *c, const struct sc_input *in, struct edges *e)
{
	enum sc_source was = c->pointer;
	bool busy = c->press.active || c->palm_down;
	if (!busy) {
		choose_pointer(c, in, e);
	}
	bool elsewhere = e->pinch[0] || e->pinch[1] || (c->ctrl_on && e->trigger[c->ctrl]);
	int finger = busy || elsewhere ? -1 : finger_points(c);
	if (!c->head_ok) {
		c->pointer = SC_BY_NONE;
	} else if (finger >= 0) {
		c->pointer = finger == 0 ? SC_BY_TOUCH_LEFT : SC_BY_TOUCH_RIGHT;
	} else if (busy && by_touch(c->press.by)) {
		c->pointer = c->press.by;
	} else if (c->ctrl_on) {
		const struct sc_ctrl_in *s = &in->ctrl[c->ctrl];
		c->pointer = c->ctrl == 0 ? SC_BY_CTRL_LEFT : SC_BY_CTRL_RIGHT;
		if (s->tracked) {
			memcpy(c->ray_o, s->aim.p, sizeof(c->ray_o));
			forward(s->aim.q, c->ray_d);
		} else if (e->ctrl_gone) {
			c->pointer = SC_BY_NONE;
		}
	} else if (!busy) {
		c->pointer = eyes_count(c) ? SC_BY_EYES : SC_BY_HEAD;
	}
	if (c->pointer == SC_BY_EYES) {
		memcpy(c->ray_o, c->gaze_o, sizeof(c->ray_o));
		memcpy(c->ray_d, c->gaze_d, sizeof(c->ray_d));
	} else if (c->pointer == SC_BY_HEAD) {
		memcpy(c->ray_o, c->head.p, sizeof(c->ray_o));
		forward(c->head.q, c->ray_d);
	}
	return c->pointer != was;
}

/*
 * What is lit (4.3).
 */

static bool
same_target(const struct hit *h, int node, int region, int corner)
{
	return h->node == node && h->region == region && h->corner == corner;
}

// Remembers which points of a window have been looked at (4.2), as long as the eyes do not leave its content for good.
static void
remember(struct sc *c, const struct hit *under)
{
	const int max = COUNT(c->seen);
	for (int k = 0; k < max; k++) {
		int node = c->seen[k].node;
		if ((node != c->hover_node || c->hover_corner >= 0) && (node != c->cand_node || c->cand_corner >= 0)) {
			c->seen[k].node = -1;
		}
	}
	if (c->pointer != SC_BY_EYES || under->node < 0 || c->nodes[under->node].kind != SC_WINDOW || under->corner >= 0) {
		return;
	}
	if (c->seen_n == max) {
		c->seen_head = (c->seen_head + 1) % max;
		c->seen_n--;
	}
	c->seen[(c->seen_head + c->seen_n++) % max] = (struct sc_seen){c->t, under->node, under->x, under->y};
}

// at_once: do not wait until the user has settled on something else. Returns what the ray meets, lit or not.
static struct hit
look(struct sc *c, bool at_once)
{
	const struct hit nothing = {.node = -1, .region = -1, .corner = -1};
	struct hit under = nothing, to;
	if (by_touch(c->pointer)) {
		const struct sc_near *f = &c->near[c->pointer == SC_BY_TOUCH_LEFT ? 0 : 1];
		struct hit h;
		// What it was in front of may have moved or gone in this very step.
		if (f->node >= 0 && within_reach(c, f->node, modal_open(c)) && isfinite(in_front(c, f->node, f->tip, &h))) {
			under = h;
		}
	} else if (c->pointer != SC_BY_NONE) {
		under = pick(c, c->ray_o, c->ray_d);
	}
	to = under;
	if (to.node >= 0 && !lights_up(&c->nodes[to.node], to.region)) {
		to = nothing;
	}
	if (same_target(&to, c->hover_node, c->hover_region, c->hover_corner)) {
		no_candidate(c);
		if (to.node >= 0) {
			c->hover_x = to.x;
			c->hover_y = to.y;
		}
	} else {
		if (c->cand_t < 0 || !same_target(&to, c->cand_node, c->cand_region, c->cand_corner)) {
			c->cand_node = to.node;
			c->cand_region = to.region;
			c->cand_corner = to.corner;
			c->cand_t = c->t;
		}
		if (!c->press.active && (at_once || c->hover_node < 0 || c->t - c->cand_t >= 0.09 - EPS)) {
			hover_set(c, &to);
		}
	}
	remember(c, &under);
	return under;
}

// The dot at the corner that is lit (3.3). It stays while the corner is held, as nothing else is lit then.
static void
corner_step(struct sc *c)
{
	int i = sc_node_kind(c, SC_CORNER);
	if (i < 0) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	n->parent = c->hover_corner >= 0 ? c->hover_node : -1;
	n->placed = true;
	n->wanted = n->parent >= 0;
	refresh(c, SC_WHY_HAND);
}

// The dot where the head or a controller points (4.1).
static void
cursor_step(struct sc *c, const struct hit *under)
{
	if (under->node >= 0) {
		c->reach = under->dist;
	}
	int i = sc_node_kind(c, SC_CURSOR);
	if (i < 0) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	n->wanted = c->pointer == SC_BY_HEAD || by_controller(c->pointer);
	if (n->wanted) {
		along(c->ray_o, c->ray_d, c->reach, n->pose.p);
		if (under->node >= 0) {
			struct sc_pose on;
			double mpdp;
			sc_node_drawn(c, under->node, &on, &mpdp);
			memcpy(n->pose.q, on.q, sizeof(on.q));
			to_room(&n->pose, 0, 0, 0.003, n->pose.p);
		} else {
			face_fully(c->ray_o, n->pose.p, n->pose.q);
		}
		n->mpdp = sc_law(distance(c->head.p, n->pose.p), sc_kind_k(c, SC_CURSOR));
		n->placed = true;
	}
	refresh(c, SC_WHY_HAND);
}

/*
 * What goes on by itself.
 */

// 3.7: a panel that has got out of the middle comes after the head once it is calm.
static void
follow_head(struct sc *c, int i)
{
	struct sc_node *n = &c->nodes[i];
	double d, up, view[3], normal[3];
	headed_place(n->kind, &d, &up);
	double now = distance(c->head.p, n->pose.p), elev = clamp(sc_pitch_deg(c->head.q) + up, -80, 80);
	double half_w = DEG(atan2(n->w_dp * n->mpdp / 2, now)), half_h = DEG(atan2(n->h_dp * n->mpdp / 2, now));
	sub(c->head.p, n->pose.p, view);
	axis(n->pose.q, 2, normal);
	bool away = turn(yaw_to(c->head.p, n->pose.p), sc_yaw_deg(c->head.q)) > 15 + half_w ||
	            fabs(elevation(c->head.p, n->pose.p) - elev) > 15 + half_h || now < 0.1 || now > d + 0.5 ||
	            angle(view, normal) > 70;
	if (!away || c->head_v >= 0.2 || c->head_w >= 5) {
		n->calm_t = -1;
	} else if (n->calm_t < 0) {
		n->calm_t = c->t;
	} else if (c->t - n->calm_t >= 0.18 - EPS) {
		place_headed(c, n);
	}
}

// 3.4: the panel closes when the user walks away from it.
static void
leave_panel(struct sc *c)
{
	int i = open_panel(c);
	if (i < 0 || !c->nodes[i].visible) {
		return;
	}
	double view[3], normal[3];
	sub(c->head.p, c->nodes[i].pose.p, view);
	axis(c->nodes[i].pose.q, 2, normal);
	double from = dot(view, normal);
	if (from < 0.64 || from > 2.3 || angle(view, normal) > 22) {
		close_panel(c, SC_WHY_AWAY);
	}
}

// 3.4: windows step back while a panel is open, and come forward again from wherever they are when it closes.
static void
shift_step(struct sc *c)
{
	bool on = open_panel(c) >= 0;
	if (on != c->shift_on) {
		c->shift_on = on;
		c->shift_t = c->t;
		for (int i = 0; !on && i < SC_MAX_NODES; i++) {
			struct sc_node *n = &c->nodes[i];
			if (n->kind == SC_WINDOW) {
				n->back = stepped(c, n);
				n->back0 = 0;
			}
		}
	}
	double way = sc_ease((c->t - c->shift_t) / (on ? 0.54 : 0.30));
	c->shift = on ? way : 1 - way;
}

// 6.7: whoever walks away sees the room again, and is told so once. The middle of the circle is where he was when the room
// was covered, or when he had looked at it last (6.3): until then he has seen where he goes.
static void
circle_step(struct sc *c, double dt)
{
	bool covered = c->cfg.mr && c->immersion > DARK_FROM, counts = covered && !c->room;
	if (counts && !c->counts) {
		memcpy(c->circle, c->head.p, sizeof(c->circle));
	}
	c->counts = counts;
	double before = sc_immersion_drawn(c), d = hypot(c->head.p[0] - c->circle[0], c->head.p[2] - c->circle[2]);
	double to = counts ? clamp((CIRCLE_END - d) / (CIRCLE_END - CIRCLE), 0, 1) : covered ? c->safety : 1;
	c->safety += clamp(to - c->safety, -dt / CIRCLE_TIME, dt / CIRCLE_TIME);
	into_sight(c, before);
	bool far = counts && d > (c->far ? CIRCLE_BACK : CIRCLE);
	if (far != c->far) {
		c->far = far;
		emit(c, (struct sc_event){.type = SC_EV_SAFETY, .node = -1, .region = -1, .flag = far});
	}
}

// 2.2: another window size was chosen.
static void
window_sizes(struct sc *c)
{
	double k = sc_kind_k(c, SC_WINDOW);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (n->used && n->kind == SC_WINDOW && n->placed && n->k != k) {
			n->mpdp *= n->k / k;
			n->law *= n->k / k;
			n->k = k;
		}
	}
}

void
sc_set_window_k(struct sc *c, double k)
{
	c->cfg.window_k = k;
	window_sizes(c);
}

void
sc_step(struct sc *c, const struct sc_input *raw)
{
	struct sc_input in = *raw;
	const struct hit nothing = {.node = -1, .region = -1, .corner = -1};
	struct edges e = {.touch = {nothing, nothing}, .grab = {nothing, nothing}};
	double before = c->t;
	clean(&in);
	if (isfinite(in.t) && in.t > c->t) {
		c->t = in.t;
	}
	double dt = c->t - before;
	keys_until(c, c->t);
	head_step(c, &in, dt);
	gaze_step(c, &in);
	hands_step(c, &in, before, &e);
	palm_press(c, &in, &e);
	near_step(c, &in, &e);
	controllers_step(c, &in, before, &e);
	bool other = pointer_step(c, &in, &e);

	window_sizes(c);
	leave_panel(c);
	shift_step(c);
	for (int i = 0; c->head_ok && i < SC_MAX_NODES; i++) {
		if (c->nodes[i].visible && sc_kind_headed(c->nodes[i].kind) && !(c->press.active && c->press.node == i)) {
			follow_head(c, i);
		}
	}
	palm_step(c, &in);
	for (int h = 0; h < 2; h++) {
		if (e.touch[h].node >= 0) {
			touch_begin(c, &in, &e.touch[h], h, true);
		} else if (e.grab[h].node >= 0) {
			touch_begin(c, &in, &e.grab[h], h, false);
		}
	}

	double x = c->hover_x, y = c->hover_y;
	int lit = c->hover_node;
	struct hit under = look(c, other || c->pointer != SC_BY_EYES);
	bool content = c->hover_node >= 0 && c->nodes[c->hover_node].kind == SC_WINDOW && c->hover_corner < 0;
	if (content && by_controller(c->pointer) && !c->press.active &&
	    (lit != c->hover_node || x != c->hover_x || y != c->hover_y)) {
		emit(c, (struct sc_event){.type = SC_EV_POINT, .node = c->hover_node, .region = -1, .x = c->hover_x, .y = c->hover_y,
		                          .by = c->pointer});
	}
	if (c->press.active && c->press.is_zoom) {
		zoom_step(c, &in, &e);
	} else if (c->press.active) {
		press_step(c, &in, dt, by_controller(c->press.by) ? e.ctrl_gone : e.gone[c->press.hand]);
	} else if (!c->palm_down && c->pointer != SC_BY_NONE && !by_touch(c->pointer)) {
		const bool *closed = c->ctrl_on ? e.trigger : e.pinch;
		int hand = c->ctrl_on ? c->ctrl : closed[0] ? 0 : 1;
		if (closed[hand]) {
			press_begin(c, &in, &under, hand, false);
		}
	}
	if (second_hand(c, &e)) {
		zoom_begin(c, &in);
	}
	corner_step(c);
	cursor_step(c, &under);
	measure(c, false);
	circle_step(c, dt);
	if (c->immersion_t >= 0 && c->t - c->immersion_t >= 1 - EPS) {
		c->immersion_t = -1;
		emit(c, (struct sc_event){.type = SC_EV_IMMERSION, .node = -1, .region = -1, .value = c->immersion, .phase = SC_END});
	}
}

void
sc_init(struct sc *c)
{
	memset(c, 0, sizeof(*c));
	c->cfg = (struct sc_config){
	    .pointing = SC_POINT_EYES,
	    .gaze_s = 0.2,
	    .pinch_close_m = 0.015,
	    .pinch_open_m = 0.030,
	    .window_k = 0.839,
	    .min_w = 320,
	    .min_h = 180,
	    .max_w = 2048,
	    .max_h = 1536,
	    .palm = true,
	    .touch = true,
	};
	c->head.q[3] = c->origin.q[3] = 1;
	c->gaze_t = c->hand_t[0] = c->hand_t[1] = c->ctrl_t = NEVER;
	c->ctrl = 1;
	c->hover_node = c->hover_region = c->hover_corner = -1;
	c->cand_node = c->cand_region = c->cand_corner = -1;
	c->cand_t = -1;
	c->reach = 1.75;
	c->ctrl_seen[0] = c->ctrl_seen[1] = NEVER;
	c->focus = c->only = -1;
	c->palm_hand = -1;
	c->palm_t[0] = c->palm_t[1] = c->palm_bad_t = -1;
	for (int h = 0; h < 2; h++) {
		c->near[h] = (struct sc_near){.node = -1, .t = -1, .up_t = NEVER, .pinch_t = NEVER};
	}
	c->immersion_t = -1;
	c->safety = 1;
}
