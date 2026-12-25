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

#define DARK_FROM 0.52   // 6.7: with more of it the user does not see where they go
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

#define GROUP_GAP 5.0      // degrees between the edges of two windows of a group (3.13)
#define JOIN_W (150 / 21.0) // degrees: so near to the bar of another window
#define JOIN_H (100 / 21.0)
#define JOIN_TIME 0.75     // seconds
#define JOIN_SAME 5.0      // degrees: two windows in the same direction
#define CENTRE_S 0.15      // seconds: what is moved turns to the user, and its group is arranged around them
#define GLIDE_FROM 2.0     // m/s: what is let go so fast goes on (3.2)
#define GLIDE_MOST 20.0
#define GLIDE_S 0.158      // seconds: for so long, as fast as it was
#define SWAY 0.1           // m: whoever has moved no farther sits still (3.13)
#define MOVED_ON 0.5       // m
#define CROWN_STEP 0.05    // turns from one choice to the next (6.8)
#define VOLUME_STEPS 20    // from silence to the loudest: no key for the volume repeats more often, should its release get lost

// 4.6
#define DOT_FROM 0.40 // seconds before the fingers closed
#define DOT_TO 0.10
#define DOT_REST 2.5  // degrees
#define DOT_HEAD 15   // degrees per second
#define DOT_FAR 15    // degrees
#define DOT_WORST 3.0 // degrees
#define EYES_GONE 3   // seconds
#define EYES_PAUSE 1  // seconds between two frames: the headset was off, nobody has looked for the eyes meanwhile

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
static bool bring(struct sc *c, int i, int from);
static void uncover(struct sc *c, int i);
static void into_view(struct sc *c, int i);
static void palm_off(struct sc *c);
static void join_off(struct sc *c);
static void dot_taken(struct sc *c);
static void into_sight(struct sc *c, double before);

/*
 * Names.
 */

static const char *const kind_names[SC_KINDS] = {
    "window", "bar",    "menu",  "tip", "corner", "cursor", "library", "control",   "tasks", "notes",  "spaces",
    "dock",   "dialog", "power", "pin", "setup",  "toast",  "volume",  "immersion", "popup", "lesson", "palm",   "keyboard",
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
    "join",  "dot",    "eyes",
};
static const char *const reason_names[] = {
    "asked", "home", "replaced", "window", "outside", "away", "parent", "only", "room", "empty", "hand", "space", "group", "mode",
};
static const char *const action_names[] = {
    "home",      "control",     "recenter", "room_on",  "room_off", "pointing", "screenshot",
    "volume_up", "volume_down", "next",     "previous", "choose",
};
static const char *const dot_names[] = {"ok", "lost", "moving", "head", "far"};
static const char *const mode_names[SC_MODES] = {"open", "shut", "setup"};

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

const char *
sc_dot_name(enum sc_dot dot)
{
	return name_of(dot_names, COUNT(dot_names), (int)dot);
}

const char *
sc_mode_name(enum sc_mode mode)
{
	return name_of(mode_names, COUNT(mode_names), (int)mode);
}

int
sc_mode_from_name(const char *name)
{
	return number_of(mode_names, COUNT(mode_names), name);
}

bool
sc_kind_exclusive(enum sc_kind kind)
{
	return kind == SC_LIBRARY || kind == SC_CONTROL || kind == SC_TASKS || kind == SC_NOTES || kind == SC_SPACES;
}

bool
sc_kind_attached(enum sc_kind kind)
{
	return kind == SC_BAR || kind == SC_MENU || kind == SC_TIP;
}

bool
sc_kind_headed(enum sc_kind kind)
{
	return kind == SC_DIALOG || kind == SC_POWER || kind == SC_PIN || kind == SC_SETUP || kind == SC_TOAST || kind == SC_VOLUME ||
	       kind == SC_IMMERSION || kind == SC_POPUP || kind == SC_LESSON;
}

bool
sc_kind_modal(enum sc_kind kind)
{
	return kind == SC_DIALOG || kind == SC_POWER || kind == SC_PIN;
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

static bool
follows_setting(enum sc_kind kind) // it is as large as the user wants the windows to be
{
	return kind == SC_WINDOW || kind == SC_DOCK || kind == SC_LIBRARY;
}

double
sc_kind_k(const struct sc *c, enum sc_kind kind)
{
	double chosen = follows_setting(kind) && c->cfg.window_k > 0 ? c->cfg.window_k : 0.839;
	return sc_kind_exclusive(kind) ? 0.79 * chosen / 0.839 : chosen;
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
	double ahead = DEG(atan2(-f[0], -f[2])), turned = DEG(2 * atan2(q[1], q[3]));
	// 2.1: within 10 degrees of straight up or down, and a little past that, the part of the rotation about Y. From 20 on to there
	// it goes from one to the other.
	return ahead + remainder(turned - ahead, 360) * clamp((0.34 - hypot(f[0], f[2])) / 0.17, 0, 1);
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
		pitch = e < -10 - EPS || e > 14 + EPS ? e : 0; // some belong exactly there (3.7)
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

// No further than so many degrees to a side and up or down for the head, and not from behind (3.1).
static bool
in_view(const struct sc_pose *head, const struct sc_pose *node, double side, double up)
{
	struct sc_pose inv, v;
	sc_pose_inv(head, &inv);
	sc_pose_mul(&inv, node, &v);
	return v.p[2] < 0 && DEG(atan2(fabs(v.p[0]), -v.p[2])) <= side + EPS && DEG(atan2(fabs(v.p[1]), -v.p[2])) <= up + EPS &&
	       seen_from_front(head->p, node);
}

bool
sc_in_view(const struct sc_pose *head, const struct sc_pose *window)
{
	return in_view(head, window, 47, 44);
}

#define PANEL_SIDE 55 // degrees: how far off a panel still counts as in view,
#define PANEL_UP 48   // up or down: it stands 2 degrees below the horizon, and a head raised by 45 still has it in view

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

// Whether a region can be pointed at (4.3). Most light up then. The content of a window (-1) does not, nor does the plate of a bar:
// that one tells the shell that the user looks at the bar.
static bool
lights_up(const struct sc_node *n, int region)
{
	enum sc_region_kind kind = region >= 0 ? n->regions[region].kind : SC_R_BUTTON;
	return kind != SC_R_SCROLL && (kind != SC_R_AREA || n->kind == SC_BAR);
}

static int
visible_of(const struct sc *c, enum sc_kind kind) // -1: none
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c->nodes[i].visible && c->nodes[i].kind == kind) {
			return i;
		}
	}
	return -1;
}

static bool
kind_visible(const struct sc *c, enum sc_kind kind)
{
	return visible_of(c, kind) >= 0;
}

// What is drawn also while the user looks at the room (6.3).
static bool
in_room_view(enum sc_kind kind)
{
	return kind == SC_TOAST || kind == SC_PALM;
}

// What is drawn while the headset is locked or being set up (6.8).
static bool
in_mode(const struct sc *c, const struct sc_node *n)
{
	switch (n->kind) {
	case SC_POWER:
	case SC_VOLUME:
	case SC_IMMERSION:
	case SC_CURSOR: return true;
	case SC_TOAST: return n->always || c->mode != SC_MODE_SHUT; // it may be from before psl-shell knew of the lock
	case SC_PIN: return c->mode != SC_MODE_SETUP;
	case SC_SETUP: return c->mode == SC_MODE_SETUP;
	default: return c->mode == SC_MODE_OPEN;
	}
}

/*
 * Groups (3.13).
 */

bool
sc_together(const struct sc *c, int a, int b)
{
	return a == b || (is_kind(c, a, SC_WINDOW) && is_kind(c, b, SC_WINDOW) && c->nodes[a].host >= 0 && c->nodes[a].host == c->nodes[b].host);
}

int
sc_members(const struct sc *c, int i, int out[SC_GROUP])
{
	int n = 0;
	for (int seat = -1; seat <= 1; seat++) {
		for (int k = 0; k < SC_MAX_NODES && n < SC_GROUP; k++) {
			if (sc_together(c, i, k) && (k == i || c->nodes[k].used) && c->nodes[k].seat == seat) {
				out[n++] = k;
				break;
			}
		}
	}
	if (n == 2 && c->nodes[i].stacked && c->nodes[out[0]].host == out[0]) { // a single one is always above: the dock is below
		int host = out[0];
		out[0] = out[1];
		out[1] = host;
	}
	return n;
}

int
sc_seat(const struct sc *c, int i)
{
	int all[SC_GROUP], n = sc_members(c, i, all);
	bool above = n == 2 && all[0] == i && c->nodes[i].stacked; // sc_node.seat still says on which side it was in the row
	return above ? -1 : c->nodes[i].seat;
}

// Whether a node is visible, as far as section 3 says it; the room view (6.3) and the mode (6.8) come on top of that.
static bool
shows(const struct sc *c, int i)
{
	const struct sc_node *n = &c->nodes[i];
	if (!n->used || !n->wanted || !n->placed) {
		return false;
	}
	switch (n->kind) {
	case SC_WINDOW: return !n->min && n->space == c->space && (c->only < 0 || sc_together(c, c->only, i));
	case SC_DOCK: return c->only < 0;
	case SC_BAR: // 3.13: only the one of the main window; there is room for it between two that stand one above the other
		return n->parent >= 0 && shows(c, n->parent) && (c->nodes[n->parent].host < 0 || c->nodes[n->parent].host == n->parent);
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

// The corner that is held, or else the one that is looked at, and its window; -1: none.
static int
corner_shown(const struct sc *c, int *node)
{
	bool held = c->press.active && c->press.corner >= 0;
	*node = held ? c->press.node : c->hover_node;
	return held ? c->press.corner : c->hover_corner;
}

// Windows and the dock step back while a panel is open (3.4).
static bool
steps_back(const struct sc_node *n)
{
	return n->kind == SC_WINDOW || n->kind == SC_DOCK;
}

// How far one of them has done so by now.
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
	if (steps_back(n)) {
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
	*mpdp = m;
	double x = (n->ax - to->w_dp / 2) * m, y = (to->h_dp / 2 - n->ay) * m;
	if (n->kind == SC_CORNER) {
		// Drawn for the lower right one: its upper left corner is on that of the window. For the others it is turned around that point.
		static const double turned[4] = {180, 90, -90, 0};
		int window, corner = corner_shown(c, &window) & 3;
		double right, up, a = RAD(turned[corner]);
		corner_signs(corner, &right, &up);
		x = (right * to->w_dp + cos(a) * n->w_dp + sin(a) * n->h_dp) / 2 * m;
		y = (up * to->h_dp + sin(a) * n->w_dp - cos(a) * n->h_dp) / 2 * m;
		to_room(&at, x, y, n->lift * m, pose->p);
		sc_qmul(at.q, (const double[4]){0, 0, sin(a / 2), cos(a / 2)}, pose->q);
		return;
	} else if (n->kind == SC_BAR) {
		x = 0;
		y = -(to->h_dp + n->h_dp) / 2 * m;
	} else {
		y += (n->align == SC_ABOVE ? 0.5 : -0.5) * n->h_dp * m;
	}
	to_room(&at, x, y, n->lift * m, pose->p);
	memcpy(pose->q, at.q, sizeof(at.q));
}

// The place of a kind in the drawing order; windows with their bars and corners come before all of these.
static int
layer(enum sc_kind kind)
{
	static const int layers[SC_KINDS] = {
	    [SC_DOCK] = 1,     [SC_LIBRARY] = 2, [SC_CONTROL] = 2, [SC_TASKS] = 2,  [SC_NOTES] = 2,      [SC_SPACES] = 2,
	    [SC_MENU] = 3,     [SC_TIP] = 4,     [SC_KEYBOARD] = 5, [SC_DIALOG] = 6, [SC_POWER] = 6,     [SC_PIN] = 6,
	    [SC_SETUP] = 6,    [SC_POPUP] = 7,   [SC_LESSON] = 7,  [SC_TOAST] = 8,  [SC_VOLUME] = 9,     [SC_IMMERSION] = 10,
	    [SC_PALM] = 11,    [SC_CURSOR] = 12,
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
		for (int pass = 0; pass < 2; pass++) { // the bar, then the drop beside the corner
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

// The resize zone of 3.3, all of it outside of the window: a square at each corner and an arm along both edges there. -1: x, y is in none
static int
corner_at(const struct sc_node *n, double x, double y)
{
	bool right = x > n->w_dp / 2, bottom = y > n->h_dp / 2;
	double a = right ? x - n->w_dp : -x, b = bottom ? y - n->h_dp : -y; // outwards
	bool square = a > 0 && b > 0 && a <= 50 && b <= 50, arm = a > 0 ? b <= 0 && b >= -74 && a <= 48 : b > 0 && a >= -74 && b <= 48;
	return (square || arm) && !n->one_size ? (bottom ? 2 : 0) + (right ? 1 : 0) : -1;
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
	return kind_visible(c, SC_DIALOG) || kind_visible(c, SC_POWER) || kind_visible(c, SC_PIN);
}

// The user is asked to look at points (4.6), and nothing has come up in front of them. The panel with the point may not be
// there yet: until then nobody can look at it, and what is done means what it always does.
static bool
taking_dots(const struct sc *c)
{
	return c->measuring && !modal_open(c) && (c->dot_node < 0 || c->nodes[c->dot_node].visible);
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
	bool modal = modal_open(c), covered = false; // covered: what is empty in an exclusive panel still hides the windows from the ray
	while (n-- > 0) {
		struct hit h = {.node = list[n], .region = -1, .corner = -1};
		const struct sc_node *m = &c->nodes[h.node];
		if (!can_be_hit(c, h.node, modal) || (covered && is_kind(c, root_of(c, h.node), SC_WINDOW))) {
			continue;
		}
		if (meets(c, o, d, &h)) {
			return h;
		}
		covered = covered || (sc_kind_exclusive(m->kind) && h.dist >= 0 && inside(h.x, h.y, 0, 0, m->w_dp, m->h_dp));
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

// 2.3: high above the user (or far below) the horizon no longer says which way up something is for them. To somebody who lies on the
// back it would lie on its side there or stand on its head. So its top is where the top of their head is, all of it from 80 degrees on.
// When they look up that steeply themselves, that holds for everything: what is upright in the room just past the point straight above
// them is upside down for them.
static void
right_way_up(const struct sc *c, const double from[3], const double p[3], double q[4])
{
	double steep = fmax(fabs(elevation(from, p)), fabs(sc_pitch_deg(c->head.q)));
	double part = clamp((steep - 60) / 20, 0, 1), top[3];
	const double back[4] = {-q[0], -q[1], -q[2], q[3]};
	if (part <= 0) {
		return;
	}
	axis(c->head.q, 1, top);
	for (int i = 0; i < 3; i++) {
		top[i] = part * top[i] + (1 - part) * (i == 1);
	}
	sc_qrot(back, top, top);
	double half = atan2(-top[0], top[1]) / 2;
	const double roll[4] = {0, 0, sin(half), cos(half)};
	sc_qmul(q, roll, q);
}

static void
face(const struct sc *c, struct sc_node *n) // 2.3; the dock (3.5) and the pad for the PIN (3.7) always face the head fully
{
	if (n->kind == SC_DOCK || n->kind == SC_PIN) {
		face_fully(c->head.p, n->pose.p, n->pose.q);
	} else {
		sc_facing(c->head.p, n->pose.p, n->kind != SC_WINDOW, n->pose.q);
	}
	right_way_up(c, c->head.p, n->pose.p, n->pose.q);
}

// Puts a panel in a direction from the head.
static void
put(struct sc *c, struct sc_node *n, double yaw, double elev, double d)
{
	sc_direction(c->head.p, yaw, elev, d, n->pose.p);
	face(c, n);
	n->k = sc_kind_k(c, n->kind);
	n->mpdp = sc_law(d, n->k);
	n->placed = true;
}

static struct sc_pose
standing_place(const struct sc *c) // the position and the yaw of the head
{
	struct sc_pose at = c->head;
	yaw_pitch(sc_yaw_deg(c->head.q), 0, at.q);
	return at;
}

// The windows of a space are arranged for where the user is now.
static void
stand_at(const struct sc *c, struct sc_stand *s)
{
	s->origin = standing_place(c);
	s->front = sc_yaw_deg(c->head.q);
	s->known = true;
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
	bool next = dock && turn(sc_yaw_deg(c->head.q), yaw) <= PANEL_SIDE;
	if (!n->placed || (!next && !in_view(&c->head, &n->pose, PANEL_SIDE, PANEL_UP))) {
		double pitch = sc_pitch_deg(c->head.q);
		put(c, n, sc_yaw_deg(c->head.q), pitch >= LOOK_UP ? pitch - 2 : -2, PANEL_DIST);
	}
}

// 3.7: how far away, and at which elevation for the head as it is now.
static void
headed_place(const struct sc *c, enum sc_kind kind, double *d, double *elev)
{
	double pitch = sc_pitch_deg(c->head.q), up;
	switch (kind) {
	case SC_DIALOG: *d = 1.1, up = 0; break;
	case SC_POWER: *d = 1.0, up = 8; break;
	case SC_PIN: *d = 0.45, up = -10; break;
	case SC_SETUP: *d = 1.2, up = 0; break;
	case SC_TOAST: *d = 1.0, up = 12.6; break;
	case SC_VOLUME: *d = 1.0, up = 16.5; break;
	case SC_IMMERSION: *d = 1.0, up = 21.1; break;
	// Whoever points with the head raises it to click there: so low that it does not count as out of the way before.
	default: *d = 1.2, up = eyes_count(c) ? 25.5 : 14; break; // popup, lesson
	}
	*elev = clamp(pitch + up, -80, 80);
}

static void
place_headed(struct sc *c, struct sc_node *n)
{
	double d, elev;
	headed_place(c, n->kind, &d, &elev);
	put(c, n, sc_yaw_deg(c->head.q), elev, d);
}

#define KEYS_UNDER 13.2 // degrees from the lower edge of a bar to the middle of the keys (3.8)
#define BAR_H 104.0     // dp, of a bar that the shell has not made yet (9.6)

// 3.8: how far below the eyes the keyboard is: less when the head is raised, and less when it is farther away.
static double
keys_below(double pitch, double d)
{
	return 30 - fmax(clamp((pitch - 30) / 2, 0, 15), clamp((d - 0.5) * 30, 0, 15));
}

// 3.8: the direction 13.2 degrees below the lower edge of a window or of its bar, which is so far below its middle (m), for whoever goes
// on from the middle to there. Right above the user that has a yaw, the middle has none.
static void
further_down(const struct sc *c, const struct sc_node *window, double down, double out[3])
{
	double edge[3], up[3];
	to_room(&window->pose, 0, -down, 0, edge);
	sub(edge, c->head.p, edge);
	unit(edge);
	sub(window->pose.p, c->head.p, up);
	along(up, edge, -dot(up, edge), up);
	if (!unit(up)) { // seen from the side
		axis(window->pose.q, 1, up);
	}
	for (int i = 0; i < 3; i++) {
		out[i] = cos(RAD(KEYS_UNDER)) * edge[i] - sin(RAD(KEYS_UNDER)) * up[i];
	}
}

// 3.8: the direction in which the keyboard belongs now, when it is d away.
static void
keyboard_place(const struct sc *c, double d, double *yaw, double *elev)
{
	double pitch = sc_pitch_deg(c->head.q);
	bool raised = pitch > LOOK_UP;
	double level = raised ? pitch : 0;
	*yaw = sc_yaw_deg(c->head.q);
	*elev = level - keys_below(level, d);
	int dialog = visible_of(c, SC_DIALOG), below = dialog >= 0 ? dialog : c->focus; // something is to be typed there
	if (below < 0) {
		return;
	}
	// Below the window and below its bar, which is that of its group (3.13). A window that has just come, and every one after the shell
	// has started anew, gets its bar a moment later, and that is seen when it has been drawn: the keyboard leaves the room for it.
	double under = 90, own = 90, to = yaw_to(c->head.p, c->nodes[below].pose.p), edge[3];
	int waits = dialog >= 0 ? -1 : c->nodes[below].host >= 0 ? c->nodes[below].host : below;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_BAR) && c->nodes[i].parent == waits && c->nodes[i].wanted) {
			waits = -1;
		}
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *b = &c->nodes[i];
		bool bar = b->visible && b->kind == SC_BAR && sc_together(c, b->parent, below);
		if (!bar && i != waits && i != below) {
			continue;
		}
		const struct sc_node *w = bar ? &c->nodes[b->parent] : b;
		double down = (w->h_dp / 2 + (bar ? b->h_dp : i == waits ? BAR_H : 0)) * w->mpdp, low;
		if (raised && dialog < 0) {
			further_down(c, w, down, edge);
			low = DEG(atan2(edge[1], hypot(edge[0], edge[2])));
			if (w == &c->nodes[below] && low < own) {
				own = low;
				to = DEG(atan2(-edge[0], -edge[2]));
			}
		} else {
			to_room(&w->pose, 0, -down, 0, edge);
			low = elevation(c->head.p, edge) - KEYS_UNDER;
		}
		under = fmin(under, low);
	}
	if (dialog >= 0) {
		*yaw = to;
		*elev = clamp(under, -45, level - 30);
		return;
	}
	// Whoever looks up from lying does not have to look down for the keys because a window is far below.
	bool fits = !raised || under >= pitch - 30;
	if (fits) {
		*elev = raised ? under : fmax(under, clamp((d - 0.5) * 60, 0, 30) - 45);
	}
	// It goes with the face and a little towards the window, and all the way to one that is high up.
	double aside = remainder(to - *yaw, 360);
	*yaw += fits && under > -30 && fabs(aside) <= 40 ? aside : aside / 4.5;
}

// That is the place of the keys. The row of words above them does not move them.
#define KEYS_H 400.0 // dp
#define WORDS_H 64.0 // of the row above them for the words, which is there in Chinese only (9.8)

static void
keys_middle(const struct sc_node *n, double out[3])
{
	to_room(&n->pose, 0, (KEYS_H - n->h_dp) / 2 * n->mpdp, 0, out);
}

// What counts as the middle of a node.
static void
middle_of(const struct sc_node *n, double out[3])
{
	if (n->kind == SC_KEYBOARD) {
		keys_middle(n, out);
	} else {
		memcpy(out, n->pose.p, sizeof(n->pose.p));
	}
}

// Puts it there. How large it is and how it is turned is known already.
static void
stand(struct sc_node *n, const double p[3])
{
	memcpy(n->pose.p, p, sizeof(n->pose.p));
	if (n->kind == SC_KEYBOARD) {
		to_room(&n->pose, 0, (n->h_dp - KEYS_H) / 2 * n->mpdp, 0, n->pose.p);
	}
}

static void
place_keyboard(struct sc *c, struct sc_node *n)
{
	double yaw, elev;
	keyboard_place(c, n->user_d, &yaw, &elev);
	put(c, n, yaw, elev, n->user_d);
	stand(n, (const double[3]){n->pose.p[0], n->pose.p[1], n->pose.p[2]});
}

// To where it belongs now. Called when a dialog has its place already: what is typed is for that.
static void
keyboard_again(struct sc *c)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_KEYBOARD) && c->nodes[i].wanted) {
			place_keyboard(c, &c->nodes[i]);
		}
	}
}

// Whether the keyboard is between the eyes and the middle of the bar that belongs to the window with the focus. The row for the words
// counts also when it is not there: it comes when the user goes over to Chinese, and the keys stay where they are.
static bool
hides_bar(const struct sc *c, const struct sc_node *keyboard)
{
	for (int i = 0; i < SC_MAX_NODES && c->focus >= 0 && visible_of(c, SC_DIALOG) < 0; i++) {
		const struct sc_node *b = &c->nodes[i];
		if (b->visible && b->kind == SC_BAR && sc_together(c, b->parent, c->focus)) {
			const struct sc_node *w = &c->nodes[b->parent];
			double to[3], x, y;
			to_room(&w->pose, 0, -(w->h_dp + b->h_dp) / 2 * w->mpdp, 0, to);
			sub(to, c->head.p, to);
			double part = sc_ray(c->head.p, to, &keyboard->pose, keyboard->mpdp, keyboard->w_dp, keyboard->h_dp, &x, &y);
			return part >= 0 && part < 1 && inside(x, y, 0, keyboard->h_dp - KEYS_H - WORDS_H, keyboard->w_dp, KEYS_H + WORDS_H);
		}
	}
	return false;
}

// Called when another window has the focus or the one with the focus has moved. A little way is not worth it: whoever types knows
// where the keys are. But a window that has just been put down can be taken again.
static void
keyboard_follow(struct sc *c)
{
	int i = sc_node_kind(c, SC_KEYBOARD);
	if (i < 0 || !c->nodes[i].visible || !c->have_head || (c->press.active && c->press.node == i)) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	double yaw, elev, to[3], now[3];
	keyboard_place(c, n->user_d, &yaw, &elev);
	sc_direction(c->head.p, yaw, elev, n->user_d, to);
	keys_middle(n, now);
	double up = to[1] - now[1];
	if (up < -0.03 || up > 0.10 || turn(yaw_to(c->head.p, now), yaw) > 20 || (up < -EPS && hides_bar(c, n))) {
		place_keyboard(c, n);
	}
}

// The same when all of a group have moved.
static void
keyboard_along(struct sc *c, int i)
{
	if (c->focus >= 0 && sc_together(c, c->focus, i)) {
		keyboard_follow(c);
	}
}

// Whether something that is asked for again can stay where it is. The dock and the keyboard have their place below the
// field that 3.1 calls visible; for them the rule at the end of 3.5 is used.
static bool
at_hand(const struct sc *c, const struct sc_node *n)
{
	if (n->kind != SC_DOCK && n->kind != SC_KEYBOARD) {
		return in_view(&c->head, &n->pose, PANEL_SIDE, PANEL_UP);
	}
	double d = distance(c->head.p, n->pose.p);
	bool near = n->kind == SC_DOCK ? d >= 1.2 && d <= 2.4 : d >= 0.2 && d <= fmax(1.2, n->user_d + 0.3);
	return near && turn(sc_yaw_deg(c->head.q), yaw_to(c->head.p, n->pose.p)) <= 40 && seen_from_front(c->head.p, &n->pose);
}

// 3.4: how far something goes back that is so far away when a panel comes up.
static double
step_of(double d)
{
	return fmax(0.05, 1.5 * 0.01 / 0.45 * (d - 0.45));
}

// 3.4: how far the windows and the dock step back while this panel is open. When the panel takes the place of another one, they go
// on from where they are. A window that would be nearer than the panel goes behind it. The dock does not: its buttons are used while
// the panel is open, also by a finger when it has been pulled close.
static void
step_back(struct sc *c, const struct sc_node *panel)
{
	double to[3];
	sub(panel->pose.p, c->head.p, to);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!n->used || !steps_back(n) || !n->placed) {
			continue;
		}
		double v[3], normal[3];
		sub(n->pose.p, c->head.p, v);
		axis(n->pose.q, 2, normal);
		double d = len(v), b = step_of(d), in = dot(v, normal);
		double after = d * d - 2 * b * in + b * b, behind = len(to) + 0.05; // after: squared
		if (n->kind == SC_WINDOW && in < 0 && angle(v, to) < 45 && after < dot(to, to)) {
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
	struct sc_stand *s = &c->stand[c->space];
	int place = 0;
	bool same = s->row_valid && angle(dir, s->row_dir) <= 15 && distance(c->head.p, s->row_pos) <= 0.5;
	for (int k = 0; k < SC_MAX_NODES; k++) {
		struct sc_node *n = &c->nodes[k];
		if (!same) {
			n->row = n->space == c->space ? -1 : n->row;
		} else if (k != i && n->kind == SC_WINDOW && n->row >= place && shows(c, k)) {
			place = n->row + 1;
		}
	}
	if (place == 0) {
		memcpy(s->row_dir, dir, sizeof(s->row_dir));
		memcpy(s->row_pos, c->head.p, sizeof(s->row_pos));
		s->row_valid = true;
	}
	return place;
}

// 3.1: a little in front of a window that is so far away, or behind it. Windows are never put nearer than 0.45 m; whoever has one
// as near as that, or stands even closer to it, gets the other one in front of it all the same.
static double
step_nearer(double d)
{
	return d > 0.451 ? 0.45 + (d - 0.45) * 0.95 : 0.95 * d;
}

static double
step_farther(double d)
{
	return d > 0.451 ? 0.45 + (d - 0.45) / 0.95 : d / 0.95;
}

// From where a window is looked at. One in another space, or while nobody knows where the user is: from the place that its space
// is arranged for (3.12).
static const double *
viewpoint(const struct sc *c, const struct sc_node *n)
{
	const struct sc_stand *s = &c->stand[n->space];
	return (n->space == c->space && c->have_head) || !s->known ? c->head.p : s->origin.p;
}

// 2.2: how large something is (metres per dp) after it has been taken from one distance to another. law0, law: what the rule says
// there and here. It looks as large as before. Only what looks too large already, because the user has walked up to it, does not
// become larger until it is right, and what looks too small does not become smaller. Otherwise that would build up.
static double
taken(double mpdp, double law0, double law)
{
	double same = mpdp * law / law0;
	return mpdp > law0 ? fmin(same, fmax(mpdp, law)) : fmax(same, fmin(mpdp, law));
}

static void
as_large(struct sc *c, int i, double mpdp) // a window, and what stands together with it (3.13)
{
	int all[SC_GROUP], n = sc_members(c, i, all);
	for (int k = 0; k < n; k++) {
		c->nodes[all[k]].mpdp = mpdp;
	}
}

// 3.13: puts the others of a group next to this one, which stays where it is. They are turned about the centre of the group and
// with it, so all of them are parts of one bent wall, wherever that one has been moved to.
static void
lay_out(struct sc *c, int i)
{
	int all[SC_GROUP], n = sc_members(c, i, all), at = 0;
	const struct sc_node *to = &c->nodes[i];
	if (n < 2 || !to->placed) {
		return;
	}
	double about[3], from[3], d = distance(to->centre, to->pose.p);
	axis(to->pose.q, to->stacked ? 0 : 1, about);
	sub(to->pose.p, to->centre, from);
	while (all[at] != i) {
		at++;
	}
	for (int way = -1; way <= 1; way += 2) {
		double last = to->stacked ? to->h_dp : to->w_dp, off = 0;
		last = DEG(atan2(last * to->mpdp / 2, d));
		for (int k = at + way; k >= 0 && k < n; k += way) {
			struct sc_node *m = &c->nodes[all[k]];
			double half = DEG(atan2((to->stacked ? m->h_dp : m->w_dp) * m->mpdp / 2, d));
			off += last + GROUP_GAP + half;
			last = half;
			double a = RAD(-way * off) / 2, q[4] = {about[0] * sin(a), about[1] * sin(a), about[2] * sin(a), cos(a)}, p[3];
			sc_qrot(q, from, p);
			along(to->centre, p, 1, m->pose.p);
			sc_qmul(q, to->pose.q, m->pose.q);
			sc_qnorm(m->pose.q);
			memcpy(m->centre, to->centre, sizeof(m->centre));
			m->row = -1;
			m->placed = true;
		}
	}
}

// How near and how far something can be moved, and over which distance it gives way beyond that; nearer it is always 5 cm (3.2, 3.8).
static void
limits(enum sc_kind kind, double *lo, double *hi, double *soft)
{
	*lo = kind == SC_KEYBOARD ? 0.30 : 0.45;
	*hi = kind == SC_KEYBOARD ? 1.5 : 11.0;
	*soft = kind == SC_KEYBOARD ? 0.1 : 0.5;
}

// 3.2: a window that has been let go, and its group: how long their pictures take for the rest of the way.
static void
settles(struct sc *c, int i, double time)
{
	int all[SC_GROUP], n = sc_members(c, i, all);
	for (int k = 0; k < n; k++) {
		c->nodes[all[k]].settle = time;
	}
}

// A group is arranged around the user as they stand now. The main window stays where it is and turns to them; only when it
// is nearer or further away than anything can be moved, it comes to where that begins.
static void
around_me(struct sc *c, int host)
{
	struct sc_node *n = &c->nodes[host];
	double lo, hi, soft, way[3], d = distance(c->head.p, n->pose.p);
	limits(n->kind, &lo, &hi, &soft);
	if (clamp(d, lo, hi) != d) {
		sub(n->pose.p, c->head.p, way);
		if (!unit(way)) {
			forward(c->head.q, way); // the head is right in the middle of it
		}
		d = clamp(d, lo, hi);
		along(c->head.p, way, d, n->pose.p);
	}
	memcpy(n->centre, c->head.p, sizeof(n->centre));
	face(c, n);
	as_large(c, host, sc_law(d, n->k));
	lay_out(c, host);
}

// The one of a group that stays where it is when the others make room: the one the user holds, or the main window.
static int
anchor(const struct sc *c, int i)
{
	const struct sc_press *p = &c->press;
	int held = !p->active ? -1 : p->is_move ? p->target : p->is_resize ? p->node : -1;
	return held >= 0 && sc_together(c, held, i) ? held : c->nodes[i].host >= 0 ? c->nodes[i].host : i;
}

// What a window comes up from, if that says where it goes (3.1): the dock, a panel, another window. NULL: it goes by the head
static const struct sc_node *
goes_by(const struct sc *c, int i, int from)
{
	from = root_of(c, from);
	const struct sc_node *f = from >= 0 && from != i && c->nodes[from].placed ? &c->nodes[from] : NULL;
	return f && (f->kind == SC_DOCK || f->kind == SC_WINDOW || sc_kind_exclusive(f->kind)) ? f : NULL;
}

// 3.1: where a new window goes. from: what the user acted on, or -1.
static void
place_window(struct sc *c, int i, int from)
{
	struct sc_node *n = &c->nodes[i];
	double dir[3], d;
	const struct sc_node *f = goes_by(c, i, from);
	bool beside_window = f && f->kind == SC_WINDOW;
	if (f && f->kind == SC_DOCK) {
		double yaw, elev;
		beside_dock(c, f, &yaw, &elev);
		sc_direction(c->head.p, yaw, elev, 1, dir);
		sub(dir, c->head.p, dir);
	} else if (f) {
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
	int all[SC_GROUP], count = sc_members(c, i, all);
	for (int k = 0; k < count; k++) {
		c->nodes[all[k]].k = sc_kind_k(c, SC_WINDOW);
	}
	as_large(c, i, sc_law(d, n->k));
	n->back = n->back0 = 0;
	n->placed = true;
	memcpy(n->centre, c->head.p, sizeof(n->centre));
	lay_out(c, i);
	measure(c, true);
	// 6.4: the windows are arranged for another place now.
	struct sc_pose *origin = &c->stand[c->space].origin;
	if (distance(c->head.p, origin->p) > 0.5 || turn(sc_yaw_deg(origin->q), yaw_to(c->head.p, n->pose.p)) > 45) {
		*origin = standing_place(c);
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

// The rules close a panel; refresh() has to follow. The shell takes one that is out of sight at the moment for open still
// (8.3), so it is told as well.
static void
closed(struct sc *c, int i, enum sc_reason why)
{
	struct sc_node *n = &c->nodes[i];
	if (n->wanted && !n->visible) {
		emit(c, (struct sc_event){.type = SC_EV_SHOWN, .node = i, .region = -1, .reason = why});
	}
	n->wanted = false;
}

// The only place where a node becomes visible or not. Called after every change that may matter; why: what has caused it.
static void
refresh(struct sc *c, enum sc_reason why)
{
	bool was[SC_MAX_NODES], now[SC_MAX_NODES], changed = false;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if ((n->kind == SC_MENU || n->kind == SC_TIP) && (n->parent < 0 || !shows(c, n->parent))) {
			closed(c, i, SC_WHY_PARENT); // it does not come back by itself, also when the room view has hidden it meanwhile
		}
		int root = root_of(c, i);
		was[i] = c->nodes[i].visible;
		now[i] = root >= 0 && shows(c, i) && (!c->room || in_room_view(n->kind)) && in_mode(c, &c->nodes[root]);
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
	int keys = visible_of(c, SC_KEYBOARD);
	bool typed = false; // for something else from now on
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (was[i] == now[i]) {
			continue;
		}
		// The keyboard comes to a dialog (3.8), and when it was there before, it goes back to the window.
		typed = typed || (n->kind == SC_DIALOG && keys >= 0 && (now[i] || c->nodes[keys].since < n->since));
		bool parent = why != SC_WHY_ROOM && why != SC_WHY_MODE && n->parent >= 0 && was[n->parent] != now[n->parent];
		n->visible = now[i];
		n->at_once = n->at_once && !now[i];
		n->since = c->t;
		if (n->parent >= 0 && !now[i] && why != SC_WHY_ROOM && n->kind != SC_BAR) {
			n->wanted = false; // a menu or a name does not come back by itself
		}
		emit(c, (struct sc_event){.type = SC_EV_SHOWN, .node = i, .region = -1, .flag = now[i],
		                          .reason = parent ? SC_WHY_PARENT : why});
	}
	if (c->dot_node >= 0 && was[c->dot_node] && !now[c->dot_node]) {
		sc_dots_end(c); // the panel with the points is gone: a pinch means again what it always means
	}
	if (modal_open(c) && !c->press.active && c->hover_node >= 0 && !can_be_hit(c, c->hover_node, true)) {
		hover_nothing(c); // a dialog has come up: what was lit is out of reach
	}
	if (c->focus < 0 || !c->nodes[c->focus].visible) {
		set_focus(c, used_last(c));
	}
	if (typed) {
		keyboard_follow(c);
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
			closed(c, i, why);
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
		closed(c, i, why);
		refresh(c, why);
	}
}

// 3.4: the keyboard makes room for a panel at once. One that is fading already goes as well.
static void
keyboard_away(struct sc *c)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_KEYBOARD)) {
			c->nodes[i].at_once = true;
		}
	}
	hide_kind(c, SC_KEYBOARD, SC_WHY_REPLACED);
}

// 3.6: a menu would be drawn in front of the exclusive panel that comes up, and could not be reached behind a modal one. One that
// belongs to `open` stays, or goes with that.
static void
menus_away(struct sc *c, int open)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_MENU) && c->nodes[i].wanted && root_of(c, i) != open) {
			closed(c, i, SC_WHY_REPLACED);
			refresh(c, SC_WHY_REPLACED);
		}
	}
}

// Opens an exclusive panel in place of the one that is open (3.4).
static void
show_panel(struct sc *c, int i, int from, enum sc_reason why)
{
	struct sc_node *n = &c->nodes[i];
	int open = open_panel(c);
	if (why == SC_WHY_ASKED && c->mode == SC_MODE_OPEN) { // 3.7: behind these it could not be reached
		hide_kind(c, SC_POWER, SC_WHY_REPLACED);
		hide_kind(c, SC_PIN, SC_WHY_REPLACED);
	}
	if (open == i && (!c->have_head || at_hand(c, n))) {
		return;
	}
	if (c->have_head) {
		place_panel(c, n, from, open);
	} else {
		n->from = from;
	}
	menus_away(c, open);
	keyboard_away(c);
	if (open >= 0 && open != i) {
		closed(c, open, SC_WHY_REPLACED);
		refresh(c, SC_WHY_REPLACED);
	}
	n->wanted = true;
	if (!c->have_head) {
		return;
	}
	refresh(c, why);
	int dock = sc_node_kind(c, SC_DOCK);
	bool held = c->press.active && c->press.node == dock; // it goes where the hand goes
	if (dock >= 0 && root_of(c, from) != dock && c->nodes[dock].placed && !held && !at_hand(c, &c->nodes[dock])) {
		place_dock(c, &c->nodes[dock]);
	}
	step_back(c, n);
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
		if (n->kind == SC_DOCK && c->mode != SC_MODE_OPEN) {
			break; // the headset may lie on a table: it is placed when the user is there (3.5)
		}
		if (n->kind == SC_KEYBOARD && !n->wanted) {
			n->user_d = clamp(c->cfg.keyboard_d, 0.30, 1.0);
		}
		if (c->have_head && !(n->wanted && n->placed && at_hand(c, n)) && !(c->press.active && c->press.node == i)) {
			place(c, n);
		}
	}
	if (sc_kind_modal(n->kind)) {
		menus_away(c, i);
	}
	n->wanted = true;
	refresh(c, SC_WHY_ASKED);
}

// Not a window, and not what the rules alone show and hide.
static bool
can_be_hidden(const struct sc *c, int i)
{
	enum sc_kind kind = valid(c, i) ? c->nodes[i].kind : SC_WINDOW;
	return kind != SC_WINDOW && kind != SC_CORNER && kind != SC_CURSOR && kind != SC_PALM;
}

void
sc_hide(struct sc *c, int i)
{
	if (can_be_hidden(c, i)) {
		c->nodes[i].wanted = false;
		refresh(c, SC_WHY_ASKED);
	}
}

void
sc_hide_now(struct sc *c, int i)
{
	if (can_be_hidden(c, i)) {
		sc_hide(c, i);
		c->nodes[i].at_once = true; // also when it had been hidden before, and is fading
	}
}

void
sc_toast_always(struct sc *c, int i, bool always)
{
	if (is_kind(c, i, SC_TOAST)) {
		if (!always && c->nodes[i].always && c->mode == SC_MODE_SHUT) {
			closed(c, i, SC_WHY_ASKED); // the next message is not for everybody
		}
		c->nodes[i].always = always;
		refresh(c, SC_WHY_ASKED);
	}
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
	if (c->only >= 0 && !sc_together(c, c->only, i)) {
		end_only(c);
	}
}

static void
let_go(struct sc *c, int i) // the node is moved by somebody else now, and its group with it
{
	const struct sc_press *p = &c->press;
	if (p->active && (sc_together(c, p->node, i) || (p->target >= 0 && sc_together(c, p->target, i)))) {
		press_finish(c, true);
		settles(c, i, 0);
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

// Where a window comes up goes by what it was opened from only as long as that can still be seen.
static int
still_there(const struct sc *c, int from)
{
	int root = root_of(c, from);
	return root >= 0 && shows(c, root) ? from : -1;
}

// 3.1: one that comes from nowhere goes above the dock, as if it came from there, when the dock is there, nothing else stands in front of
// the user and that place can be seen. -1: it does not
static int
above_dock(const struct sc *c, int i)
{
	int dock = sc_node_kind(c, SC_DOCK);
	if (dock < 0 || !shows(c, dock) || c->room) {
		return -1;
	}
	for (int k = 0; k < SC_MAX_NODES; k++) {
		if (is_kind(c, k, SC_WINDOW) && shows(c, k) && !sc_together(c, i, k) && sc_in_view(&c->head, &c->nodes[k].pose)) {
			return -1;
		}
	}
	struct sc_pose there;
	double yaw, elev;
	beside_dock(c, &c->nodes[dock], &yaw, &elev);
	sc_direction(c->head.p, yaw, elev, 1, there.p);
	sc_facing(c->head.p, there.p, false, there.q);
	return sc_in_view(&c->head, &there) ? dock : -1;
}

// Where a new window goes that comes up where the user is, or an old one that cannot be seen there.
static void
place_here(struct sc *c, int i, int from)
{
	place_window(c, i, goes_by(c, i, from) ? from : above_dock(c, i));
}

// 3.12: a window comes up in another space than the one the user is in: as if they stood where that one is arranged for and
// looked straight ahead. They may look somewhere else when they come there: then it is called to the front, unless it has come up
// next to another one that is not called itself. from: a window of that space, or -1.
static void
place_elsewhere(struct sc *c, int i, int from)
{
	struct sc_node *n = &c->nodes[i];
	struct sc_stand *s = &c->stand[n->space];
	const struct sc_pose head = c->head;
	int space = c->space, only = c->only;
	if (!s->known) {
		stand_at(c, s);
	}
	c->head = s->origin;
	c->space = n->space;
	c->only = -1;
	from = still_there(c, from);
	place_window(c, i, from);
	step_in_front(c, i);
	n->called = from < 0;
	int all[SC_GROUP], count = from >= 0 ? sc_members(c, root_of(c, from), all) : 0;
	for (int k = 0; k < count; k++) {
		n->called = n->called || c->nodes[all[k]].called; // a group comes together
	}
	c->head = head;
	c->space = space;
	c->only = only;
	n->used_n = ++c->used_n; // it has the focus when the user comes there
	measure(c, true);
}

// While nobody knows where the user is, or while the headset is locked and perhaps lies on a table, nothing is given a place.
static bool
can_place(const struct sc *c)
{
	return c->have_head && c->mode == SC_MODE_OPEN;
}

// The next one that has come up meanwhile, or was called: the one that was used first. -1: none
static int
next_waiting(const struct sc *c)
{
	int next = -1;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c->nodes[i];
		bool waits = is_kind(c, i, SC_WINDOW) && n->wanted && (!n->placed || (n->called && n->space == c->space));
		if (waits && (next < 0 || n->used_n < c->nodes[next].used_n)) {
			next = i;
		}
	}
	return next;
}

// The window that will have the focus here, or -1.
static int
last_here(const struct sc *c)
{
	int last = -1;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_WINDOW) && shows(c, i) && (last < 0 || c->nodes[i].used_n > c->nodes[last].used_n)) {
			last = i;
		}
	}
	return last;
}

// What a window comes up from counts only when it is in the same space. Panels are where the user is.
static int
same_space(const struct sc *c, int i, int from)
{
	int root = root_of(c, from);
	return root >= 0 && (is_kind(c, root, SC_WINDOW) ? c->nodes[root].space : c->space) == c->nodes[i].space ? from : -1;
}

// 3.1: one after the other, as they have come up or were called, so the last one is in front. That may be one that has its place
// already: it has come up or was called after those, from another space. brought: the user is somewhere else now and they have
// all come along; then the last one can be seen as well (3.12).
static void
place_waiting(struct sc *c, bool brought)
{
	bool any = false;
	for (int i = next_waiting(c); i >= 0; i = next_waiting(c)) {
		struct sc_node *n = &c->nodes[i];
		n->called = false;
		if (n->placed) {
			if (shows(c, i)) {
				bring(c, i, -1);
			}
		} else if (n->space != c->space) {
			unsigned long used_n = n->used_n;
			place_elsewhere(c, i, same_space(c, i, n->from));
			n->used_n = used_n; // the order in which they were used stays
		} else {
			place_here(c, i, still_there(c, n->from));
			step_in_front(c, i);
		}
		any = any || shows(c, i); // not one that is minimised
	}
	int last = last_here(c);
	if (any && last >= 0) {
		uncover(c, last); // a group turns round the user with that (3.13)
	}
	if (brought && last >= 0) {
		into_view(c, last);
	}
}

void
sc_window_place(struct sc *c, int i, int from)
{
	if (!is_kind(c, i, SC_WINDOW)) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	bool here = n->space == c->space;
	from = same_space(c, i, from);
	let_go(c, i);
	if (here) {
		make_way(c, i);
	}
	int all[SC_GROUP], count = sc_members(c, i, all);
	for (int k = 0; k < count; k++) {
		c->nodes[all[k]].min = false;
	}
	n->wanted = true;
	n->called = false;
	if (!can_place(c)) {
		n->from = from;
		n->placed = false;
		n->used_n = ++c->used_n;
		refresh(c, SC_WHY_ASKED);
		return;
	}
	if (!here) {
		place_elsewhere(c, i, from);
		return;
	}
	place_here(c, i, from);
	step_in_front(c, i);
	come_up(c, i);
	keyboard_follow(c);
}

void
sc_window_set(struct sc *c, int i, const struct sc_pose *pose, double width_m)
{
	struct sc_pose to = *pose;
	if (!is_kind(c, i, SC_WINDOW) || !(c->nodes[i].w_dp > 0) || !sane(to.p, 3) || !sane(to.q, 4) || !sane(&width_m, 1) || width_m <= 0) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	bool first = !n->wanted || !n->placed, here = n->space == c->space;
	let_go(c, i);
	if (first && here) {
		make_way(c, i);
	}
	sc_qnorm(to.q);
	n->pose = to;
	n->k = sc_kind_k(c, SC_WINDOW);
	as_large(c, i, width_m / n->w_dp);
	n->row = -1;
	n->back = n->back0 = 0;
	n->placed = n->wanted = true;
	memcpy(n->centre, viewpoint(c, n), sizeof(n->centre));
	lay_out(c, i);
	measure(c, true);
	if (first && !here) {
		n->used_n = ++c->used_n;
	} else if (first) {
		come_up(c, i);
	} else {
		keyboard_along(c, i);
	}
}

static bool
is_space(int space)
{
	return space >= 1 && space <= SC_MAX_SPACE;
}

void
sc_set_stand(struct sc *c, int space, const double p[3], double yaw, double front, const double left[4])
{
	if (is_space(space) && sane(p, 3) && isfinite(yaw) && isfinite(front)) {
		struct sc_stand *s = &c->stand[space];
		*s = (struct sc_stand){.known = true, .front = front, .left = left && sane(left, 3) && isfinite(left[3])};
		memcpy(s->origin.p, p, sizeof(s->origin.p));
		yaw_pitch(yaw, 0, s->origin.q);
		if (s->left) {
			memcpy(s->left_p, left, sizeof(s->left_p));
			s->left_yaw = left[3];
		}
		c->front = space == c->space ? front : c->front;
	}
}

static bool
as_far(const struct sc *c, int a, int b) // windows
{
	return fabs(c->nodes[a].order_d - c->nodes[b].order_d) <= EPS;
}

// The window that hides the middle of this one from the user, the topmost if there are several, or -1. comes_up: this one is not
// there yet, and what is as far away hides it as well, whichever of them is drawn on top.
static int
hidden_by(const struct sc *c, int i, bool comes_up)
{
	const struct sc_node *n = &c->nodes[i];
	double to[3], x, y;
	int best = -1;
	sub(n->pose.p, c->head.p, to);
	for (int k = 0; k < SC_MAX_NODES; k++) {
		const struct sc_node *o = &c->nodes[k];
		if (sc_together(c, i, k) || !o->used || o->kind != SC_WINDOW || !shows(c, k)) {
			continue;
		}
		if ((drawn_after(c, k, i) || (comes_up && as_far(c, k, i))) && (best < 0 || drawn_after(c, k, best)) &&
		    sc_ray(c->head.p, to, &o->pose, o->mpdp, o->w_dp, o->h_dp, &x, &y) >= 0 && inside(x, y, 0, 0, o->w_dp, o->h_dp)) {
			best = k;
		}
	}
	return best;
}

// Only so much of a turn.
static void
some_of(const double q[4], double part, double out[4])
{
	double same = q[3] < 0 ? -part : part;
	for (int i = 0; i < 4; i++) {
		out[i] = same * q[i] + (i == 3 ? 1 - part : 0);
	}
	sc_qnorm(out);
}

// How a window is turned otherwise than 2.3 says, for example beside the main one of a wall that is tilted. part: only so much of it
static void
own_turn(const struct sc *c, const struct sc_node *n, double part, double out[4])
{
	double q[4];
	sc_facing(n->centre, n->pose.p, false, q);
	right_way_up(c, n->centre, n->pose.p, q);
	const double back[4] = {-q[0], -q[1], -q[2], q[3]};
	sc_qmul(back, n->pose.q, out);
	some_of(out, part, out);
}

// 3.13: a window of a group comes to this place, in the same direction, and gets this size. The group is arranged around where the
// user is now, as if they put it there: the main one is turned as 2.3 says for where it comes to stand beside this one. High up there
// may be no such wall; then it is this one that is turned like that. What was turned otherwise before stays so while they sit still,
// and goes with the first half metre. They have not moved as long as they are no farther away than the point behind the head that a
// hand turns a group around (3.2).
static void
regroup(struct sc *c, int i, const double to[3], double mpdp)
{
	struct sc_node *n = &c->nodes[i], *host = &c->nodes[n->host];
	double hosts[4], way = distance(c->head.p, n->centre) - SWAY, stay = 1 - clamp(way / 0.5, 0, 1);
	own_turn(c, host, stay, hosts);
	memcpy(n->pose.p, to, sizeof(n->pose.p));
	as_large(c, i, mpdp);
	if (way <= 0) {
		lay_out(c, i);
		return;
	}
	memcpy(n->centre, c->head.p, sizeof(n->centre));
	face(c, n);
	for (int k = 0; k < 100; k++) {
		lay_out(c, i);
		const double q[4] = {n->pose.q[0], n->pose.q[1], n->pose.q[2], n->pose.q[3]};
		const double back[4] = {-host->pose.q[0], -host->pose.q[1], -host->pose.q[2], host->pose.q[3]};
		double by[4];
		face(c, host);
		sc_qmul(host->pose.q, hosts, host->pose.q);
		sc_qmul(host->pose.q, back, by);
		sc_qmul(by, q, n->pose.q);
		sc_qnorm(n->pose.q);
		if (len(by) < 1e-9) {
			lay_out(c, i);
			return;
		}
	}
	face(c, n);
	lay_out(c, i);
}

// Puts a window at another distance in the same direction, where it looks as large as before (2.2); its group comes along.
static void
set_distance(struct sc *c, int i, double d)
{
	struct sc_node *n = &c->nodes[i];
	double dir[3], to[3], mpdp = taken(n->mpdp, sc_law(distance(c->head.p, n->pose.p), n->k), sc_law(d, n->k));
	sub(n->pose.p, c->head.p, dir);
	if (!unit(dir)) {
		return;
	}
	along(c->head.p, dir, d, to);
	if (n->host >= 0) {
		regroup(c, i, to, mpdp);
	} else {
		memcpy(n->pose.p, to, sizeof(to));
		n->mpdp = mpdp;
	}
}

// 3.1: what stands nearer already does not hide a window that comes up. That one goes a step in front of it, and the others stay
// where the user has them.
static void
step_in_front(struct sc *c, int i)
{
	int over = hidden_by(c, i, true);
	for (int k = 0; k < SC_MAX_NODES && over >= 0; k++) {
		set_distance(c, i, step_nearer(distance(c->head.p, c->nodes[over].pose.p)));
		measure(c, true);
		over = hidden_by(c, i, true);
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
		set_distance(c, over, step_farther(far));
	} else if (o->locked || near >= far - EPS) {
		set_distance(c, i, step_nearer(near));
	} else {
		int row = n->row;
		n->row = o->row;
		o->row = row;
		set_distance(c, i, near);
		set_distance(c, over, far);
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

// 3.1: until nothing hides the middle of this one any more.
static void
uncover(struct sc *c, int i)
{
	int over = hidden_by(c, i, false);
	for (int k = 0; k < SC_MAX_NODES && over >= 0; k++) {
		let_go(c, i);
		let_go(c, over);
		come_forward(c, i, over);
		over = hidden_by(c, i, false);
	}
}

// 3.1: a window that is called can be seen afterwards. true: it stands somewhere else, not only at another distance
static bool
bring(struct sc *c, int i, int from)
{
	bool away = !can_be_seen(c, &c->nodes[i], from);
	if (away) {
		let_go(c, i);
		place_here(c, i, from);
		int all[SC_GROUP], n = sc_members(c, i, all);
		for (int k = 0; k < n; k++) {
			c->nodes[all[k]].jumps++;
		}
	}
	uncover(c, i);
	return away;
}

void
sc_window_raise(struct sc *c, int i, int from)
{
	if (!is_kind(c, i, SC_WINDOW) || !c->nodes[i].wanted) {
		return; // no picture yet
	}
	struct sc_node *n = &c->nodes[i];
	int all[SC_GROUP], count = sc_members(c, i, all);
	bool here = n->space == c->space, now = here && can_place(c);
	if (here) {
		make_way(c, i);
	}
	for (int k = 0; k < count; k++) {
		struct sc_node *m = &c->nodes[all[k]];
		m->min = false;
		m->called = m->called && !now; // that is over: it comes along
	}
	n->called = n->called || (here && !now && n->placed); // where it can be seen is known when they are there to look
	if (!n->placed || !here || c->mode != SC_MODE_OPEN) {
		n->used_n = ++c->used_n;
		return; // waits for the head, or for the user to come to its space or to unlock the headset
	}
	bool away = now && bring(c, i, same_space(c, i, from));
	come_up(c, i);
	if (away) {
		keyboard_follow(c);
	}
}

// The last visible window has been closed: the library comes up when there is nothing else to go on from (3.4).
static void
nothing_left(struct sc *c)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c->nodes[i].used && c->nodes[i].kind == SC_WINDOW && shows(c, i)) {
			return;
		}
	}
	int dock = sc_node_kind(c, SC_DOCK), library = sc_node_kind(c, SC_LIBRARY);
	if (c->mode == SC_MODE_OPEN && library >= 0 && open_panel(c) < 0 && (dock < 0 || !shows(c, dock))) {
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
	int all[SC_GROUP], n = sc_members(c, i, all);
	if (c->only >= 0 && sc_together(c, c->only, i)) {
		end_only(c); // first, so that the focus has somewhere to go
	}
	for (int k = 0; k < n; k++) {
		c->nodes[all[k]].min = true;
	}
	refresh(c, SC_WHY_ASKED);
}

void
sc_window_lock(struct sc *c, int i, bool locked)
{
	if (is_kind(c, i, SC_WINDOW) && c->nodes[i].locked != locked && !(locked && c->nodes[i].host >= 0)) {
		c->nodes[i].locked = locked;
		emit(c, (struct sc_event){.type = SC_EV_LOCKED, .node = i, .region = -1, .flag = locked});
	}
}

void
sc_window_one_size(struct sc *c, int i)
{
	if (!is_kind(c, i, SC_WINDOW)) {
		return;
	}
	c->nodes[i].one_size = true;
	if (c->press.active && c->press.node == i && c->press.corner >= 0) {
		press_finish(c, true);
	}
	if (c->hover_node == i && c->hover_corner >= 0) {
		hover_nothing(c);
	}
}

void
sc_window_only(struct sc *c, int i)
{
	if (i < 0) {
		end_only(c);
		return;
	}
	if (!is_kind(c, i, SC_WINDOW) || !c->nodes[i].wanted || !c->nodes[i].placed || c->nodes[i].space != c->space || c->only == i) {
		return;
	}
	sc_window_raise(c, c->focus >= 0 && sc_together(c, c->focus, i) ? c->focus : i, -1); // 3.13: as when their bar is pinched
	c->only = i;
	refresh(c, SC_WHY_ONLY);
}

/*
 * Groups come and go (3.13).
 */

bool
sc_can_join(const struct sc *c, int i, int with)
{
	int all[SC_GROUP];
	if (!is_kind(c, i, SC_WINDOW) || !is_kind(c, with, SC_WINDOW) || i == with || c->nodes[i].host >= 0 || !c->have_head ||
	    !shows(c, i) || !shows(c, with) || c->nodes[i].locked || c->nodes[with].locked) {
		return false;
	}
	return sc_members(c, with, all) < SC_GROUP;
}

static void
seat(struct sc *c, int i, int host, int at, bool stacked)
{
	struct sc_node *n = &c->nodes[i];
	n->host = host;
	n->seat = at;
	n->stacked = stacked;
}

// at: where the window came from; that is the side it gets, unless there is one already.
static void
join(struct sc *c, int i, int with, const double at[3])
{
	int host = c->nodes[with].host >= 0 ? c->nodes[with].host : with, all[SC_GROUP], n = sc_members(c, host, all);
	bool stacked = c->nodes[host].stacked;
	double off = remainder(yaw_to(c->head.p, c->nodes[host].pose.p) - yaw_to(c->head.p, at), 360);
	int side = off < -JOIN_SAME ? -1 : 1; // on the right when both were in the same direction
	for (int k = 0; k < n; k++) {
		struct sc_node *other = &c->nodes[all[k]];
		if (all[k] != host) {
			other->seat = stacked ? -1 : other->seat; // it stands above
			side = -other->seat;
		}
	}
	seat(c, host, host, 0, stacked);
	seat(c, i, host, side, stacked);
	settles(c, host, 0); // they go to their places as anything else does
	around_me(c, host);
	measure(c, true);
	refresh(c, SC_WHY_GROUP);
	keyboard_along(c, host);
}

void
sc_window_join(struct sc *c, int i, int with)
{
	if (sc_can_join(c, i, with)) {
		let_go(c, i);
		let_go(c, with);
		join(c, i, with, c->nodes[i].pose.p);
	}
}

void
sc_window_split(struct sc *c, int i)
{
	int all[SC_GROUP], n = is_kind(c, i, SC_WINDOW) ? sc_members(c, i, all) : 0;
	if (n < 2) {
		return;
	}
	let_go(c, i);
	bool seen = c->only < 0 || !sc_together(c, c->only, i);
	for (int k = 0; k < n; k++) {
		seat(c, all[k], -1, 0, false);
	}
	if (!seen) {
		c->only = -1; // 3.9: otherwise all but one of them would vanish
	}
	refresh(c, seen ? SC_WHY_GROUP : SC_WHY_ONLY);
}

void
sc_window_stack(struct sc *c, int i, bool stacked)
{
	int all[SC_GROUP], n = is_kind(c, i, SC_WINDOW) ? sc_members(c, i, all) : 0;
	if (n < 2 || c->nodes[i].stacked == stacked || !shows(c, i) || !c->have_head) {
		return;
	}
	let_go(c, i);
	for (int k = 0; k < n; k++) {
		c->nodes[all[k]].stacked = stacked;
	}
	around_me(c, c->nodes[i].host);
	measure(c, true);
	refresh(c, SC_WHY_GROUP);
	keyboard_follow(c);
}

void
sc_window_seat(struct sc *c, int i, int host, int at, bool stacked, const double centre[3])
{
	int all[SC_GROUP];
	if (!is_kind(c, i, SC_WINDOW) || !is_kind(c, host, SC_WINDOW) || i == host || (at != -1 && at != 1) || c->nodes[i].host >= 0 ||
	    (c->nodes[host].host >= 0 && c->nodes[host].host != host) || c->nodes[i].space != c->nodes[host].space || c->nodes[i].locked ||
	    c->nodes[host].locked || !c->nodes[i].placed || !c->nodes[host].placed) {
		return;
	}
	for (int k = 0, n = sc_members(c, host, all); k < n; k++) {
		if (all[k] != host && c->nodes[all[k]].seat == at) {
			return;
		}
	}
	stacked = c->nodes[host].host >= 0 ? c->nodes[host].stacked : stacked; // what the first two have said counts
	seat(c, host, host, 0, stacked);
	seat(c, i, host, at, stacked);
	struct sc_node *n = &c->nodes[host];
	bool known = centre && sane(centre, 3) && distance(centre, n->pose.p) >= 0.1;
	memcpy(n->centre, known ? centre : viewpoint(c, n), sizeof(n->centre));
	as_large(c, host, n->mpdp);
	lay_out(c, host); // when all are back they stand like that already; else one of them has left a hole (8.9)
	measure(c, true);
	c->nodes[i].min = c->nodes[host].min;
	if (c->only == i && c->nodes[i].min) {
		c->only = -1;
	}
	refresh(c, SC_WHY_GROUP);
}

// One window of a group goes. The others stay together (3.13).
static void
leave_group(struct sc *c, int i)
{
	int all[SC_GROUP], n = sc_members(c, i, all), host = c->nodes[i].host;
	if (host < 0) {
		return;
	}
	bool stacked = c->nodes[i].stacked;
	seat(c, i, -1, 0, false);
	// When the main window goes, the others move up to where it was: the left one stays, or the lowest one.
	int last = stacked ? n - 1 : 0, next = host != i ? host : all[last] != i ? all[last] : all[1 - last];
	for (int k = 0; k < n; k++) {
		if (all[k] != i) {
			seat(c, all[k], n > 2 ? next : -1, all[k] == next ? 0 : c->nodes[all[k]].seat, n > 2 && stacked);
		}
	}
	lay_out(c, anchor(c, next));
	measure(c, true);
	refresh(c, SC_WHY_GROUP);
	keyboard_along(c, next);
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
		c->press.apart[i] = false; // that was about another one
		*n = (struct sc_node){.used = true, .kind = kind, .parent = -1, .row = -1, .from = -1, .calm_t = -1, .space = c->space, .host = -1};
		n->pose.q[3] = 1;
		memcpy(n->id, id, strlen(id) + 1);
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
		int all[SC_GROUP], count = sc_members(c, i, all);
		if (count > 1) {
			c->only = all[0] == i ? all[1] : all[0]; // the others of its group go on
		} else {
			end_only(c);
		}
	}
	if (n->kind == SC_PALM) {
		palm_off(c);
	}
	n->wanted = false;
	refresh(c, SC_WHY_ASKED);
	if (n->kind == SC_WINDOW) {
		leave_group(c, i);
	}
	if (c->join_with == i) {
		join_off(c);
	}
	if (c->dot_node == i) {
		sc_dots_end(c);
	}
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
	for (int h = 0; h < 2; h++) {
		if (c->near[h].node == i) {
			c->near[h].node = -1; // what gets its place in the table has not had a finger in front of it yet (5.5)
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
	bool same = c->nodes[i].w_dp == w_dp && c->nodes[i].h_dp == h_dp;
	c->nodes[i].w_dp = w_dp;
	c->nodes[i].h_dp = h_dp;
	if (c->nodes[i].host >= 0 && !same) {
		lay_out(c, anchor(c, i));
		measure(c, true);
		keyboard_along(c, i);
	}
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

static double
rubber(double d, double lo, double hi, double soft)
{
	if (d < lo) {
		return lo - 0.05 * (1 - exp((d - lo) / 0.05));
	}
	return d > hi ? hi + soft * (1 - exp((hi - d) / soft)) : d;
}

static void
send_press(struct sc *c, enum sc_event_type type, bool flag)
{
	const struct sc_press *p = &c->press;
	emit(c, (struct sc_event){.type = type, .node = p->node, .region = p->region, .x = p->x0, .y = p->y0, .flag = flag,
	                          .by = p->by});
}

static void
send_drag(struct sc *c, enum sc_phase phase)
{
	const struct sc_press *p = &c->press;
	emit(c, (struct sc_event){.type = SC_EV_DRAG, .node = p->node, .region = p->scroll >= 0 ? p->scroll : p->region,
	                          .x = p->x, .y = p->y, .dx = p->x - p->x1, .dy = p->y - p->y1, .held = p->is_long, .phase = phase,
	                          .by = p->by});
}

static void
send_move(struct sc *c, enum sc_phase phase)
{
	emit(c, (struct sc_event){.type = SC_EV_WINDOW_MOVE, .node = c->press.target, .region = -1, .phase = phase,
	                          .value = c->nodes[c->press.target].user_d, .by = c->press.by});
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

// A hand that points from afar: by looking at the thing, not with a ray and not by touch.
static bool
from_afar(const struct sc_press *p)
{
	return !by_controller(p->by) && !by_touch(p->by);
}

// What such a hand and the thing it holds turn around: a point a little behind the middle of the head. Whatever is moved otherwise is
// turned to the head.
static void
pivot(const struct sc *c, double out[3])
{
	bool afar = from_afar(&c->press);
	to_room(&c->head, 0, afar ? -0.02 : 0, afar ? 0.08 : 0, out);
}

// How large what is being moved is at a distance from the head (metres per dp).
static double
held_size(const struct sc *c, double d)
{
	const struct sc_press *p = &c->press;
	return taken(p->mpdp0, p->law0, sc_law(d, sc_kind_k(c, c->nodes[p->target].kind)));
}

// How a window that is being moved is turned when its middle is at p: as 2.3 says, and a little of how it was turned before.
static void
held_turn(const struct sc *c, const double p[3], double q[4])
{
	const double *centre = c->nodes[c->press.target].centre;
	double own[4];
	sc_facing(centre, p, false, q);
	right_way_up(c, centre, p, q);
	some_of(c->press.own, c->press.left, own);
	sc_qmul(q, own, q);
}

// Where the held point is then.
static void
held_spot(const struct sc *c, const double p[3], double out[3])
{
	const double *spot = c->press.spot;
	const struct sc_node *n = &c->nodes[c->press.target];
	struct sc_pose pose;
	double own = held_size(c, distance(c->head.p, p)), low = n->kind == SC_WINDOW ? -n->h_dp / 2 : 0;
	memcpy(pose.p, p, sizeof(pose.p));
	if (n->kind == SC_WINDOW) {
		held_turn(c, p, pose.q);
	} else {
		// The keyboard stands upright at the height of the eyes. That it tilts all at once above and below that moves this point by less
		// than a degree, and must not make the keyboard go to and fro.
		face_fully(c->head.p, p, pose.q);
		right_way_up(c, c->head.p, p, pose.q);
	}
	to_room(&pose, spot[0] * own, (low + spot[1]) * own, spot[2] * own, out);
}

// Puts the middle of what is being moved there.
static void
carry(struct sc *c, const double p[3])
{
	const struct sc_press *press = &c->press;
	struct sc_node *n = &c->nodes[press->target];
	double mpdp = held_size(c, distance(c->head.p, p));
	memcpy(n->pose.p, p, sizeof(n->pose.p));
	if (n->kind == SC_WINDOW) {
		held_turn(c, p, n->pose.q);
		as_large(c, press->target, mpdp);
		lay_out(c, press->target);
	} else {
		face(c, n);
		n->mpdp = mpdp;
	}
	stand(n, p);
}

// A window faces the pivot while it is moved. When that was another point until now, it changes within a moment. false: it is the same
// point as in the frame before
static bool
face_on(struct sc *c, double dt)
{
	struct sc_press *p = &c->press;
	double *centre = c->nodes[p->target].centre, at[3], was[3];
	memcpy(was, centre, sizeof(was));
	pivot(c, at);
	p->left *= exp(-dt / CENTRE_S);
	p->left = p->left > 1e-3 ? p->left : 0;
	along(at, p->off, p->left, centre);
	return memcmp(was, centre, sizeof(was)) != 0;
}

// What is up for a hand: the top of the room; for whoever looks up or down steeply it becomes the top of their head.
static void
hand_up(const struct sc *c, double up[3])
{
	double part = clamp((fabs(sc_pitch_deg(c->head.q)) - 30) / 40, 0, 1);
	part *= part * (3 - 2 * part);
	axis(c->head.q, 1, up);
	for (int i = 0; i < 3; i++) {
		up[i] = part * up[i] + (1 - part) * (i == 1);
	}
	unit(up);
}

// The frame of a hand that is on the other side of the pivot than back: to the right, up, back.
static void
hand_frame(const struct sc *c, const double back[3], double m[3][3])
{
	double up[3];
	hand_up(c, up);
	cross(up, back, m[0]);
	for (int k = 0; !unit(m[0]); k++) { // right above the pivot, or below it: to the right of the head
		axis(c->head.q, k, up);
		along(up, back, -dot(up, back), m[0]);
	}
	cross(back, m[0], m[1]);
	memcpy(m[2], back, sizeof(m[2]));
}

static void
into_frame(const double m[3][3], const double v[3], double out[3])
{
	const double r[3] = {dot(m[0], v), dot(m[1], v), dot(m[2], v)};
	memcpy(out, r, sizeof(r));
}

static void
out_of_frame(const double m[3][3], const double v[3], double out[3])
{
	double r[3];
	for (int i = 0; i < 3; i++) {
		r[i] = m[0][i] * v[0] + m[1][i] * v[1] + m[2][i] * v[2];
	}
	memcpy(out, r, sizeof(r));
}

// Everything that is moved goes on from where it is now, and from where the hand is.
static void
hold_on(struct sc *c, const struct sc_input *in)
{
	struct sc_press *p = &c->press;
	const struct sc_node *n = &c->nodes[p->target];
	double at[3], v[3], m[3][3];
	pivot(c, at);
	p->pose0 = n->pose;
	middle_of(n, p->pose0.p);
	p->mpdp0 = n->mpdp;
	p->law0 = sc_law(distance(c->head.p, p->pose0.p), sc_kind_k(c, n->kind));
	memcpy(p->to, p->pose0.p, sizeof(p->to));
	memset(p->speed, 0, sizeof(p->speed));
	sub(n->centre, at, p->off);
	own_turn(c, n, 1, p->own);
	p->left = n->kind == SC_WINDOW;
	if (!from_afar(p)) {
		return;
	}
	memcpy(p->at, in->hand[p->hand].pinch_p, sizeof(p->at));
	sub(at, p->at, v);
	p->reach = len(v);
	if (!unit(v)) {
		axis(c->head.q, 2, v);
	}
	hand_frame(c, v, m);
	sub(p->to, at, v);
	if (!unit(v)) {
		forward(c->head.q, v);
	}
	into_frame(m, v, p->dir);
	held_spot(c, p->to, v);
	sub(v, at, v);
	p->far = len(v);
	if (!unit(v)) {
		forward(c->head.q, v);
	}
	into_frame(m, v, p->aim);
}

// How far one goes from p in the direction v until the head is at the distance d; p is nearer to it than that.
static double
until(const struct sc *c, const double p[3], const double v[3], double d)
{
	double from[3];
	sub(p, c->head.p, from);
	double in = dot(from, v);
	return sqrt(fmax(in * in - dot(from, from) + d * d, 0)) - in;
}

// How far away something goes when the hand reaches out: 1 + 4 d becomes e^(this x the way of the hand) times as much (3.2).
static double
reach_k(enum sc_kind kind)
{
	return 4 * (kind == SC_KEYBOARD ? 1.0 : 1.9);
}

// 3.2: what a hand holds from afar goes round the pivot with it, and the held point is the farther away the farther the hand reaches out.
static void
go_round(struct sc *c, double dt)
{
	struct sc_press *p = &c->press;
	const struct sc_node *n = &c->nodes[p->target];
	double at[3], v[3], m[3][3], dir[3], want[3], now[3], next[3], lo, hi, soft;
	limits(n->kind, &lo, &hi, &soft);
	pivot(c, at);
	double middle = distance(at, p->to);
	sub(at, p->at, v);
	double reach = len(v);
	if (!unit(v)) {
		return;
	}
	bool turns = face_on(c, dt);
	hand_frame(c, v, m);
	double far = fmax(((1 + 4 * p->far) * exp(reach_k(n->kind) * (reach - p->reach)) - 1) / 4, 0);
	p->reach = reach;
	out_of_frame(m, p->dir, dir);
	out_of_frame(m, p->aim, want);
	// The held point stays in the direction of the hand, and it is so far away. Where the middle is then goes by the distance and by how
	// a window is turned there, so it is found in steps; in shorter ones where a window turns quickly, high above the user.
	double step = 0.85, before = 1e9;
	for (int k = 0; k < 40; k++) {
		const double nearest = until(c, at, dir, lo - 0.05), farthest = until(c, at, dir, hi + soft);
		middle = clamp(middle, nearest, farthest);
		along(at, dir, middle, p->to);
		held_spot(c, p->to, v);
		sub(v, at, v);
		double is = len(v), off = unit(v) ? distance(v, want) : 0, there = middle + far - is; // where the middle would have to be
		double more = clamp(there, nearest, farthest) - middle;
		p->far = there > nearest && there < farthest ? far : is; // what the hand goes beyond that is forgotten
		if (off < 1e-10 && fabs(more) < 1e-10) {
			break;
		}
		off += fabs(more) / middle;
		step *= off < before ? 1 : 0.5;
		before = off;
		middle += step * more;
		sub(want, v, v);
		along(dir, v, step, dir);
		unit(dir);
	}
	into_frame(m, dir, p->dir);
	middle_of(n, now);
	sub(p->to, now, v);
	if (len(v) < 1e-6 && !turns) {
		memset(p->speed, 0, sizeof(p->speed));
		return; // it is there
	}
	along(now, v, 1 - pow(0.7, 60 * dt), next);
	sub(next, c->head.p, v);
	double last = distance(now, c->head.p);
	double d = clamp(len(v), fmin(lo - 0.05, last), fmax(hi + soft, last)); // the short way may lead through the head
	if (unit(v)) {
		along(c->head.p, v, d, next);
	}
	carry(c, next);
	for (int i = 0; dt > 0 && i < 3; i++) {
		p->speed[i] = (next[i] - now[i]) / dt;
	}
}

// The other way round: the back axis of the hand in whose frame aim is in the direction v. There may be none when that is far beside
// the hand; then the one that comes nearest. It never points quite straight up or down, where no side is left to turn to.
static void
hand_behind(const struct sc *c, const double aim[3], const double v[3], double back[3])
{
	double up[3], flat[3], side[3], m[3][3], now[3];
	hand_up(c, up);
	axis(c->head.q, 2, flat);
	along(flat, up, -dot(flat, up), flat);
	unit(flat);
	cross(up, flat, side);
	// First how high it is: aim is as high as v then.
	double high = atan2(aim[1], -aim[2]), to = asin(clamp(dot(v, up) / fmax(hypot(aim[1], aim[2]), 1e-9), -1, 1));
	double lift = remainder(high - to, 2 * PI), other = remainder(high + to - PI, 2 * PI);
	lift = clamp(fabs(other) < fabs(lift) ? other : lift, -PI / 2 + 0.001, PI / 2 - 0.001);
	for (int i = 0; i < 3; i++) {
		back[i] = cos(lift) * flat[i] + sin(lift) * up[i];
	}
	// Then around up, by as much as aim is beside v.
	hand_frame(c, back, m);
	out_of_frame(m, aim, now);
	double turn = atan2(dot(v, side), dot(v, flat)) - atan2(dot(now, side), dot(now, flat));
	for (int i = 0; i < 3; i++) {
		back[i] = cos(lift) * (cos(turn) * flat[i] + sin(turn) * side[i]) + sin(lift) * up[i];
	}
}

void
sc_hand_to(const struct sc *c, double at[3], double hand[3])
{
	const struct sc_press *p = &c->press;
	double around[3], ray[3], v[3], back[3], m[3][3], now[3], from[3], far, lo, hi, soft;
	limits(c->nodes[p->target].kind, &lo, &hi, &soft);
	pivot(c, around);
	sub(c->head.p, around, from);
	sub(at, c->head.p, ray);
	if (!unit(ray)) {
		forward(c->head.q, ray);
	}
	for (int k = 0;; k++) {
		sub(at, around, v);
		far = len(v);
		if (!unit(v)) {
			forward(c->head.q, v);
		}
		hand_behind(c, p->aim, v, back);
		hand_frame(c, back, m);
		out_of_frame(m, p->dir, now);
		double part = distance(p->to, around) / fmax(p->far, 0.01), middle = far * part; // it is so many times as far away
		double comes = clamp(middle, until(c, around, now, lo - 0.05), until(c, around, now, hi + soft));
		if (k == 4 || fabs(comes - middle) < 1e-9) {
			break;
		}
		// The point of the ray that is so far away from the pivot. From there it is in another direction.
		double in = dot(from, ray), d = comes / part;
		along(c->head.p, ray, sqrt(fmax(in * in - dot(from, from) + d * d, 0)) - in, at);
	}
	double reach = p->reach + log((1 + 4 * far) / (1 + 4 * p->far)) / reach_k(c->nodes[p->target].kind);
	along(around, back, -fmax(reach, 0.05), hand);
}

// by: how far the held point has gone since the movement began.
static void
move_on(struct sc *c, const double by[3])
{
	struct sc_press *p = &c->press;
	const struct sc_node *n = &c->nodes[p->target];
	double raw[3], v[3], last[3], kept[3], lo, hi, soft;
	limits(n->kind, &lo, &hi, &soft);
	along(p->pose0.p, by, 1, raw);
	sub(raw, c->head.p, v);
	middle_of(n, last);
	sub(last, c->head.p, last);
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
	along(c->head.p, v, rubber(d, lo, hi, soft), raw);
	carry(c, raw);
}

// It has been let go: it is at its last place at once, and its picture follows (3.2). glides: when it was flung it goes on a little
static void
move_end(struct sc *c, bool glides)
{
	struct sc_press *p = &c->press;
	struct sc_node *n = &c->nodes[p->target];
	double at[3], v[3], way[3], lo, hi, soft, speed = len(p->speed), settle = 0.047;
	limits(n->kind, &lo, &hi, &soft);
	middle_of(n, at);
	sub(from_afar(p) ? p->to : at, c->head.p, v);
	double d = len(v), rest = p->left * fmax(atan2(len(p->off), d), 2 * acos(fmin(fabs(p->own[3]), 1)));
	if (!unit(v)) {
		forward(c->head.q, v);
	}
	if (d < lo || d > hi) {
		settle = 0.087;
	}
	d = clamp(d, lo, hi);
	along(c->head.p, v, d, at);
	if (glides && n->kind == SC_WINDOW && speed > GLIDE_FROM) {
		settle = GLIDE_S;
		along((const double[3]){0}, p->speed, GLIDE_S * fmin(1, GLIDE_MOST / speed), way);
		// Flung at the user it stops in front of them, flung past them it stops beside them. It never gets behind them.
		double in = d * dot(v, way), part = in * in - dot(way, way) * (d * d - lo * lo);
		if (in < 0) {
			part = part > 0 ? fmax((-in - sqrt(part)) / dot(way, way), 0) : d * d / -in;
			along((const double[3]){0}, way, fmin(part, 1), way);
		}
		along(at, way, 1, at);
		sub(at, c->head.p, v);
		d = clamp(len(v), lo, hi);
		unit(v);
		along(c->head.p, v, d, at);
	}
	p->left = 0;
	face_on(c, 0); // 3.13: the others come round to them, also when it was over soon
	carry(c, at);
	measure(c, true);
	if (n->kind == SC_DOCK) {
		n->upper = elevation(c->head.p, n->pose.p) > sc_pitch_deg(c->head.q);
	} else if (n->kind == SC_KEYBOARD) {
		n->user_d = c->cfg.keyboard_d = d;
	}
	settles(c, p->target, rest > RAD(0.5) ? fmax(settle, CENTRE_S) : settle);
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
	double w = p->w0 + 2 * right * (p->x - p->x1), h = p->h0 - 2 * up * (p->y - p->y1);
	w = even(clamp(w, c->cfg.min_w * under, c->cfg.max_w * over));
	h = even(clamp(h, c->cfg.min_h * under, c->cfg.max_h * over));
	if (!last && fabs(w - n->w_dp) < 2 && fabs(h - n->h_dp) < 2) {
		return false;
	}
	n->w_dp = w;
	n->h_dp = h;
	lay_out(c, p->node);
	return true;
}

/*
 * Moving a window to another one joins them (3.13).
 */

static void
say_join(struct sc *c, bool on)
{
	c->join_on = on;
	emit(c, (struct sc_event){.type = SC_EV_JOIN, .node = c->press.target, .region = -1, .other = c->join_with, .flag = on, .by = c->press.by});
}

static void
join_off(struct sc *c)
{
	if (c->join_on) {
		say_join(c, false);
	}
	c->join_with = -1;
}

// Called while a window is being moved: its bar may be next to the one of another window. Those of one row cover each other
// from the start, so only a bar counts that it has been away from.
static void
join_step(struct sc *c)
{
	struct sc_press *p = &c->press;
	struct sc_pose own, at;
	double m, least = 1;
	int near = -1;
	sc_node_drawn(c, p->node, &own, &m);
	for (int i = 0; is_kind(c, p->node, SC_BAR) && i < SC_MAX_NODES; i++) {
		const struct sc_node *b = &c->nodes[i];
		if (!b->visible || b->kind != SC_BAR || !sc_can_join(c, p->target, b->parent)) {
			continue;
		}
		sc_node_drawn(c, i, &at, &m);
		double up = elevation(c->head.p, at.p);
		double y = fabs(up - elevation(c->head.p, own.p)) / JOIN_H;
		double x = turn(yaw_to(c->head.p, at.p), yaw_to(c->head.p, own.p)) * cos(RAD(up)) / JOIN_W;
		p->apart[i] = p->apart[i] || fmax(x, y) > 1;
		if (p->apart[i] && fmax(x, y) <= least) {
			least = fmax(x, y);
			near = b->parent;
		}
	}
	if (near != c->join_with) {
		join_off(c);
		c->join_with = near;
		c->join_t = c->t;
	} else if (near >= 0 && !c->join_on && c->t - c->join_t >= JOIN_TIME - EPS) {
		say_join(c, true);
	}
}

// The only way a press ends. lost: the hand is out of sight, or what it holds goes away.
static void
press_finish(struct sc *c, bool lost)
{
	const struct sc_press *p = &c->press;
	bool moved = p->is_move || p->is_resize, still = !lost && !moved && !p->is_drag && !p->dead;
	int with = c->join_on && !lost ? c->join_with : -1;
	join_off(c);
	c->press.active = false;
	if (p->quiet) {
		return;
	}
	if (p->is_zoom) {
		send_zoom(c, SC_END);
		return;
	}
	if (p->is_move) {
		move_end(c, !lost && !(with >= 0 && sc_can_join(c, p->target, with)));
	} else if (p->is_resize) {
		resize_on(c, true);
		send_resize(c, SC_END);
	} else if (p->is_drag) {
		send_drag(c, lost ? SC_CANCEL : SC_END);
	}
	if (p->corner < 0) {
		send_press(c, still && !p->is_long ? SC_EV_CLICK : SC_EV_UP, still && p->is_long);
	}
	if (moved) {
		keyboard_along(c, p->is_move ? p->target : p->node);
	}
	if (with >= 0 && sc_can_join(c, p->target, with)) {
		join(c, p->target, with, p->start);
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

// 3.6: while a menu is open, a pinch anywhere else closes it first, then does what it always does. true: nothing at all happens,
// because the eyes have only just come to the menu and something else is still lit
static bool
menu_left(struct sc *c, const struct hit *under)
{
	if (!kind_visible(c, SC_MENU) || is_kind(c, c->hover_node, SC_MENU)) {
		return false;
	}
	if (is_kind(c, under->node, SC_MENU)) {
		return c->hover_node >= 0;
	}
	hide_kind(c, SC_MENU, SC_WHY_OUTSIDE);
	return false;
}

// 3.4: a pinch on nothing closes the panel that is open, when the user looks past it. An empty place between its buttons is not
// beside it. What is behind a dialog is out of reach.
static void
nothing_pinched(struct sc *c)
{
	int i = open_panel(c);
	if (i < 0 || !c->nodes[i].visible || modal_open(c)) {
		return;
	}
	const struct sc_node *n = &c->nodes[i];
	struct sc_pose pose;
	double mpdp, x, y;
	sc_node_drawn(c, i, &pose, &mpdp);
	if (sc_ray(c->ray_o, c->ray_d, &pose, mpdp, n->w_dp, n->h_dp, &x, &y) < 0 || !inside(x, y, 0, 0, n->w_dp, n->h_dp)) {
		close_panel(c, SC_WHY_OUTSIDE);
	}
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

// Where the held point is on what it moves (sc_press.spot).
static void
held_where(const struct sc *c, double out[3])
{
	const struct sc_press *p = &c->press;
	const struct sc_node *n = &c->nodes[p->target];
	struct sc_pose at;
	double mpdp;
	sc_node_drawn(c, p->target, &at, &mpdp);
	sc_pose_inv(&at, &at);
	to_room(&at, p->point0[0], p->point0[1], p->point0[2], out);
	for (int i = 0; i < 3; i++) {
		out[i] /= mpdp;
	}
	out[1] += n->kind == SC_WINDOW ? n->h_dp / 2 : n->kind == SC_KEYBOARD ? (n->h_dp - KEYS_H) / 2 : 0;
}

// 4.4: how much farther than the hand something goes that it pulls and that is so far from the head.
static double
pull_gain(double d)
{
	return 0.84 * (1 + 2 * d);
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
	if (at.node < 0 && under->node < 0) {
		nothing_pinched(c);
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
	int window = window_of(c, at.node);
	bool first = window >= 0 && open_panel(c) >= 0; // 3.4: it closes the panel, and that is all
	if (n->kind == SC_WINDOW && at.corner < 0 && c->pointer == SC_BY_EYES) {
		look_back(c, &at);
	}
	struct sc_press *p = &c->press;
	*p = (struct sc_press){.active = true, .by = c->pointer, .hand = hand, .finger = finger, .node = at.node,
	                       .region = at.region, .corner = at.corner, .scroll = -1, .target = moved_by(c, at.node, kind), .t0 = c->t,
	                       .x0 = at.x, .y0 = at.y, .x = at.x, .y = at.y, .w0 = n->w_dp, .h0 = n->h_dp, .spent = first,
	                       .quiet = first || (at.region >= 0 && kind == SC_R_AREA)};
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
		p->gain = p->target >= 0 ? 1 : p->corner >= 0 ? fmax(1, d / fmax(distance(c->head.p, q), 0.2)) : pull_gain(d);
	}
	if (p->target >= 0) {
		memcpy(p->start, c->nodes[p->target].pose.p, sizeof(p->start));
		held_where(c, p->spot);
		hold_on(c, in); // the middle where it stands, not where it has stepped back to
	}
	if (p->corner < 0 && !p->quiet) {
		send_press(c, SC_EV_DOWN, false);
	}
	if (window >= 0) {
		if (window != at.node && c->nodes[window].host >= 0) { // the bar belongs to all of them
			window = c->focus >= 0 && sc_together(c, c->focus, window) ? c->focus : c->nodes[window].host;
		}
		set_focus(c, window);
		close_panel(c, SC_WHY_WINDOW);
	}
}

// The way of the held point since the press began; for a hand from afar since it began to move, when it does that. false: not far
// enough to be more than a trembling hand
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

// 4.4: the hand has gone far enough. What it holds goes along from now on; the way until here is not made up.
static void
count_from_here(struct sc *c, const struct sc_input *in, double by[3])
{
	struct sc_press *p = &c->press;
	if (from_afar(p)) {
		sc_neck(&c->head, p->neck0);
		sub(in->hand[p->hand].pinch_p, p->neck0, p->hand0);
		memset(by, 0, 3 * sizeof(*by));
		if (p->target < 0 && p->corner < 0) {
			p->gain = pull_gain(distance(c->head.p, p->point0)); // the user may have come nearer since then
		}
	}
	if (p->target >= 0) {
		memcpy(p->by0, by, sizeof(p->by0));
		hold_on(c, in);
		return;
	}
	held_point(c, by); // a ray and a finger are where they are
	p->x1 = p->is_long ? p->x0 : p->x;
	p->y1 = p->is_long ? p->y0 : p->y;
}

// What becomes of the press then. While something is moved or resized, nothing is pointed at (4.3).
static void
press_moves(struct sc *c)
{
	struct sc_press *p = &c->press;
	p->sent_t = c->t;
	if (p->corner >= 0) {
		p->is_resize = true;
		send_resize(c, SC_BEGIN);
		hover_nothing(c);
	} else if (p->target >= 0) {
		p->is_move = true;
		sc_window_lock(c, p->target, false);
		send_move(c, SC_BEGIN);
		hover_nothing(c);
	} else if (p->region < 0 || p->scroll >= 0 || c->nodes[p->node].regions[p->region].kind == SC_R_SLIDER) {
		p->is_drag = true;
		send_drag(c, SC_BEGIN);
	} else {
		p->dead = true;
	}
}

// 4.4: a finger on a key of the keyboard. Wherever it slides, it means the key that it has touched first.
static bool
types(const struct sc *c)
{
	const struct sc_press *p = &c->press;
	const struct sc_node *n = &c->nodes[p->node];
	return p->finger && n->kind == SC_KEYBOARD && p->scroll < 0 && p->region >= 0 && n->regions[p->region].kind == SC_R_BUTTON;
}

// What is held has gone on, or it stands still.
static void
moved(struct sc *c, const struct sc_pose *was)
{
	if (memcmp(was, &c->nodes[c->press.target].pose, sizeof(*was)) != 0) {
		send_move(c, SC_MOVE);
	}
	join_step(c);
}

// The hand is still closed, and where it is is known.
static void
press_holds(struct sc *c, const struct sc_input *in, double dt)
{
	struct sc_press *p = &c->press;
	double by[3], x = p->x, y = p->y;
	bool far = held_way(c, in, dt, by), begins = !p->is_move && !p->is_drag && !p->is_resize;
	if (p->dead || (begins && (!far || types(c)))) {
		return;
	}
	if (begins) {
		count_from_here(c, in, by);
		press_moves(c);
	}
	if (p->is_move) {
		struct sc_pose was = c->nodes[p->target].pose;
		if (!begins && from_afar(p)) {
			memcpy(p->at, in->hand[p->hand].pinch_p, sizeof(p->at));
			go_round(c, dt);
		} else if (!begins) {
			face_on(c, dt);
			sub(by, p->by0, by);
			move_on(c, by);
		}
		moved(c, &was);
		return;
	}
	held_point(c, by);
	if (begins) {
		return;
	}
	if (p->is_drag) {
		if (p->x != x || p->y != y) {
			send_drag(c, SC_MOVE);
		}
	} else if (c->t - p->sent_t >= 0.2 - EPS && resize_on(c, false)) {
		p->sent_t = c->t;
		send_resize(c, SC_MOVE);
	}
}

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
	if (!p->active || p->is_zoom || p->quiet || p->finger || by_controller(p->by) || p->corner >= 0 || p->target >= 0 ||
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

// gone: the hand or the controller has been out of sight for too long (5.3).
static void
press_step(struct sc *c, const struct sc_input *in, double dt, bool gone)
{
	struct sc_press *p = &c->press;
	bool ctrl = by_controller(p->by);
	bool tracked = ctrl ? in->ctrl[p->hand].tracked : in->hand[p->hand].tracked && (!p->finger || in->hand[p->hand].tip_valid);
	bool closed = ctrl ? c->trig_down[p->hand] : p->finger ? c->near[p->hand].down : c->hand_closed[p->hand];
	if (gone) {
		press_finish(c, true);
		return;
	}
	// When the fingers have opened, the point between them has moved with them. That is not where the user wants it.
	// A quiet press has no way and no time: nothing comes of it.
	if (tracked && closed && !p->quiet) {
		press_holds(c, in, dt);
		p->held = c->t - p->t0; // so one long frame in which it opens again does not make a click a long press
	} else if (!tracked && p->is_move && from_afar(p)) {
		// Out of sight for a moment (5.3): what comes after the hand does not stop because of that, and need not leap afterwards.
		struct sc_pose was = c->nodes[p->target].pose;
		go_round(c, dt);
		moved(c, &was);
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
		bool rests = c->palm_t[h] >= 0 && c->t - c->palm_t[h] >= 0.3 - EPS;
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
	if (!c->cfg.palm || !c->head_ok || c->mode != SC_MODE_OPEN || modal_open(c)) {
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
		right_way_up(c, c->head.p, n->pose.p, n->pose.q);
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

// Panels that come into sight again belong in front of the head, which has turned meanwhile.
static void
headed_back(struct sc *c)
{
	for (int i = 0; c->have_head && i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (n->used && n->wanted && !n->visible && sc_kind_headed(n->kind)) {
			place_headed(c, n);
		}
	}
}

void
sc_room(struct sc *c, bool on, enum sc_source by)
{
	if (c->room == on || (on && c->mode == SC_MODE_SETUP)) {
		return;
	}
	if (on) {
		palm_off(c); // before it is on: all the rest goes because of the room, and comes back
	}
	c->room = on;
	emit_action(c, on ? SC_ACT_ROOM_ON : SC_ACT_ROOM_OFF, by);
	if (!on) {
		headed_back(c);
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
	if (c->mode != SC_MODE_OPEN) {
		return;
	}
	emit_action(c, SC_ACT_HOME, by);
	hide_kind(c, SC_MENU, SC_WHY_HOME);
	hide_kind(c, SC_POWER, SC_WHY_HOME);
	hide_kind(c, SC_PIN, SC_WHY_HOME);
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
move_with(const struct sc_pose *by, struct sc_node *window)
{
	sc_pose_mul(by, &window->pose, &window->pose);
	to_room(by, window->centre[0], window->centre[1], window->centre[2], window->centre);
}

// The windows of this space come along to where the user is now, except for those that are fixed, and it is arranged for that
// place from now on.
static void
come_along(struct sc *c)
{
	struct sc_stand *s = &c->stand[c->space];
	struct sc_pose now = standing_place(c), way;
	sc_pose_inv(&s->origin, &way);
	sc_pose_mul(&now, &way, &way); // from the old place to the new one
	s->origin = now;
	c->brought++;
	stand_here(c);
	sc_qrot(way.q, s->row_dir, s->row_dir);
	to_room(&way, s->row_pos[0], s->row_pos[1], s->row_pos[2], s->row_pos);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!n->used || !n->placed) {
			continue;
		}
		if (n->kind == SC_WINDOW && n->space == c->space && n->locked) {
			n->row = -1;
		} else if (n->kind == SC_WINDOW && n->space == c->space) {
			move_with(&way, n);
		} else if (n->kind == SC_DOCK) {
			place_dock(c, n);
		}
	}
	measure(c, true);
}

// Whether the user can see this window, or another one of its group.
static bool
group_in_view(const struct sc *c, int i)
{
	int all[SC_GROUP], n = sc_members(c, i, all);
	bool any = false;
	for (int k = 0; k < n; k++) {
		any = any || sc_in_view(&c->head, &c->nodes[all[k]].pose);
	}
	return any;
}

// 6.4: the window with the focus can be seen afterwards, wherever the user has put it. One that they have fixed stays there (3.2).
static void
into_view(struct sc *c, int i)
{
	if (!c->nodes[i].locked && !group_in_view(c, i)) {
		place_here(c, i, -1);
		step_in_front(c, i);
	}
}

void
sc_recenter(struct sc *c, enum sc_source by) // 6.4
{
	if (!c->have_head || c->mode != SC_MODE_OPEN) {
		return;
	}
	if (c->press.active) {
		press_finish(c, true);
	}
	emit_action(c, SC_ACT_RECENTER, by);
	come_along(c);
	if (c->focus >= 0) {
		into_view(c, c->focus);
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!n->used || !n->wanted) {
			continue;
		}
		if (sc_kind_exclusive(n->kind)) {
			place_panel(c, n, -1, -1);
			step_back(c, n);
		} else if (sc_kind_headed(n->kind)) {
			place_headed(c, n);
		}
	}
	keyboard_again(c);
}

// 3.5: in front of the user again, as when it was there for the first time. Not while it is hidden for a reason of its own.
void
sc_dock(struct sc *c)
{
	int i = sc_node_kind(c, SC_DOCK);
	if (i >= 0 && c->nodes[i].visible && c->have_head) {
		struct sc_node *n = &c->nodes[i];
		let_go(c, i);
		n->upper = false;
		place_dock(c, n);
		if (open_panel(c) >= 0) {
			n->back = step_of(distance(c->head.p, n->pose.p)); // 3.4: from there, not from where it was
		}
	}
}

/*
 * Spaces (3.12) and modes (6.8).
 */

// The user goes to another space, or nothing of this one is to be seen from now on.
static void
leave(struct sc *c)
{
	struct sc_stand *s = &c->stand[c->space];
	s->front = c->front;
	if (c->mode == SC_MODE_OPEN) { // else they have left it before, and since then the headset may lie on a table
		s->left = c->have_head;
		memcpy(s->left_p, c->head.p, sizeof(s->left_p));
		s->left_yaw = sc_yaw_deg(c->head.q);
	}
}

// Whether the user is somewhere else than when looking at the windows of this space last: has walked on, or has turned away from
// all of them. Whoever reads the window beside the first one has only turned the head, and whoever has gone up to one before
// leaving finds it as near as it was. (When the headset is locked it may lie on a table by then, so that place
// alone does not count.) A window that is fixed in the room says nothing about where the user is. It counts like the others when
// they look about the same way as when they left: they have not turned away from anything then.
static bool
moved_on(const struct sc *c)
{
	const struct sc_stand *s = &c->stand[c->space];
	double yaw = sc_yaw_deg(c->head.q);
	bool turned = !s->left || turn(s->left_yaw, yaw) > 40 + EPS, any = false;
	if (distance(c->head.p, s->origin.p) > MOVED_ON && !(s->left && distance(c->head.p, s->left_p) <= MOVED_ON)) {
		return true;
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c->nodes[i];
		if (!is_kind(c, i, SC_WINDOW) || !shows(c, i) || (n->locked && turned)) {
			continue;
		}
		if (turn(yaw_to(c->head.p, n->pose.p), yaw) <= 40 + EPS) {
			return false;
		}
		any = any || !n->locked;
	}
	return any;
}

// The user comes to windows not seen for a while. They stand where they were left; when the user has gone somewhere else
// meanwhile, they come along.
static void
arrive(struct sc *c)
{
	struct sc_stand *s = &c->stand[c->space];
	if (!c->have_head) {
		return;
	}
	if (!s->known) {
		stand_at(c, s);
		c->front = s->front;
	}
	bool moved = moved_on(c);
	if (moved) {
		come_along(c);
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_DOCK) && c->nodes[i].wanted && !(c->nodes[i].placed && at_hand(c, &c->nodes[i]))) {
			place_dock(c, &c->nodes[i]); // first: others go by its direction
		}
	}
	place_waiting(c, moved);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (!n->used || !n->wanted || !n->placed || at_hand(c, n)) {
			continue;
		}
		if (sc_kind_exclusive(n->kind)) {
			place_panel(c, n, -1, -1);
			step_back(c, n);
		} else if (n->kind == SC_KEYBOARD) {
			place_keyboard(c, n);
		}
	}
	headed_back(c);
}

// 6.4: the headset is opened in a space where nobody has been. Until now it may have lain on a table, so where it was then does
// not count. Surroundings that are in front of the user already stay as they are.
static void
first_here(struct sc *c)
{
	struct sc_stand *s = &c->stand[c->space];
	double front = c->front;
	if (!c->have_head || s->known) {
		return;
	}
	stand_at(c, s);
	stand_here(c);
	if (turn(front, c->front) <= 40 + EPS) {
		c->front = s->front = front;
	}
}

// What is about the desktop as it is now, and goes with it.
static bool
lies_over(enum sc_kind kind)
{
	return kind == SC_MENU || kind == SC_TIP || sc_kind_exclusive(kind);
}

void
sc_space(struct sc *c, int space)
{
	if (!is_space(space) || space == c->space) {
		return;
	}
	if (c->press.active) {
		press_finish(c, true);
	}
	leave(c);
	c->only = -1;
	c->space = space;
	c->front = c->stand[space].known ? c->stand[space].front : c->front;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		if (lies_over(n->kind)) {
			closed(c, i, SC_WHY_SPACE);
		}
		n->back = n->back0 = 0;
	}
	c->shift_on = false;
	c->shift = 0;
	if (c->mode == SC_MODE_OPEN) {
		arrive(c);
	}
	measure(c, true);
	refresh(c, SC_WHY_SPACE);
}

// Until somebody says which space it is, the user is in one without a number. It is the same one afterwards.
void
sc_space_name(struct sc *c, int space)
{
	int old = c->space;
	if (is_space(space) && c->mode != SC_MODE_OPEN && last_here(c) < 0) {
		c->stand[old].known = false; // the session begins, and nobody has been here: only the headset has, perhaps on a table
	}
	if (!is_space(space) || space == old) {
		return;
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		n->space = n->space == old ? space : n->space;
	}
	c->stand[space] = c->stand[old];
	c->stand[old] = (struct sc_stand){0};
	c->space = space;
	measure(c, true);
	refresh(c, SC_WHY_SPACE); // nothing changes, as long as no window has had that number before
}

static void
to_space(struct sc *c, int i, int space, int asked) // asked: from where, as for sc_window_raise()
{
	if (!is_kind(c, i, SC_WINDOW) || !is_space(space) || c->nodes[i].space == space) {
		return;
	}
	if (!c->nodes[i].wanted) { // it has not come up yet: it does so there
		c->nodes[i].space = space;
		return;
	}
	int all[SC_GROUP], n = sc_members(c, i, all);
	const struct sc_stand *from = &c->stand[c->nodes[i].space];
	struct sc_stand *to = &c->stand[space];
	struct sc_pose way;
	let_go(c, i);
	if (c->only >= 0 && sc_together(c, c->only, i)) {
		end_only(c);
	}
	if (!to->known) {
		to->known = from->known;
		to->origin = from->origin;
		to->front = c->nodes[i].space == c->space ? c->front : from->front;
	}
	sc_pose_inv(&from->origin, &way);
	sc_pose_mul(&to->origin, &way, &way);
	for (int k = 0; k < n; k++) {
		struct sc_node *w = &c->nodes[all[k]];
		if (w->placed && !w->locked) { // what is fixed in the room stays there (3.2)
			move_with(&way, w);
		}
		w->space = space;
		w->row = -1;
		w->back = w->back0 = 0;
	}
	measure(c, true);
	refresh(c, SC_WHY_SPACE);
	if (space == c->space) {
		sc_window_raise(c, i, asked);
	}
}

void
sc_window_space(struct sc *c, int i, int space)
{
	to_space(c, i, space, -1);
}

void
sc_window_fetch(struct sc *c, int i, int from)
{
	to_space(c, i, c->space, from);
}

void
sc_set_mode(struct sc *c, enum sc_mode mode)
{
	if (mode == c->mode || (int)mode < 0 || mode >= SC_MODES) {
		return;
	}
	bool leaves = c->mode == SC_MODE_OPEN;
	double before = sc_immersion_drawn(c);
	if (c->press.active) {
		press_finish(c, true);
	}
	if (leaves) {
		leave(c);
	}
	palm_off(c);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		bool over = leaves && (lies_over(n->kind) || n->kind == SC_POWER);
		// What stands there may be the name of a file or of an application.
		bool says = mode == SC_MODE_SHUT && (n->kind == SC_TOAST || n->kind == SC_VOLUME || n->kind == SC_IMMERSION);
		if (over || says) {
			closed(c, i, SC_WHY_MODE);
		}
	}
	c->mode = mode;
	into_sight(c, before);
	for (int i = 0; i < SC_KEYS; i++) { // what has begun before means nothing now
		c->keys[i].spent = c->keys[i].down;
		c->keys[i].count = 0;
		c->keys[i].done = false;
	}
	c->turned = 0;
	sc_dots_end(c);
	if (mode == SC_MODE_OPEN) {
		first_here(c);
		arrive(c);
	}
	refresh(c, SC_WHY_MODE);
	if (leaves || mode == SC_MODE_SETUP) {
		sc_room(c, false, SC_BY_PROGRAM); // after it: what is closed now is closed because of the mode
	}
}

static double
immersion_now(const struct sc *c)
{
	return c->mode == SC_MODE_SETUP ? 0 : c->immersion; // 6.8: nothing covers the room then
}

double
sc_immersion_drawn(const struct sc *c)
{
	return immersion_now(c) * c->safety;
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
volume(struct sc *c, enum sc_key key)
{
	emit_action(c, key == SC_KEY_VOLUME_UP ? SC_ACT_VOLUME_UP : SC_ACT_VOLUME_DOWN, SC_BY_KEY);
}

static void
clicked(struct sc *c, enum sc_key key, int times)
{
	if (key == SC_KEY_CROWN && times == 1 && c->mode == SC_MODE_SHUT) {
		emit_action(c, SC_ACT_CHOOSE, SC_BY_KEY); // the key that is lit: nobody is locked out whose hands are not seen
	} else if (key == SC_KEY_CROWN && times == 1) {
		sc_home(c, SC_BY_KEY);
	} else if (key == SC_KEY_CROWN && times == 2) {
		sc_room(c, !c->room, SC_BY_KEY);
	} else if (key == SC_KEY_FUNCTION && times == 1 && c->mode == SC_MODE_OPEN) {
		emit_action(c, SC_ACT_CONTROL, SC_BY_KEY);
	} else if (key == SC_KEY_FUNCTION && times == 4) {
		emit_action(c, SC_ACT_POINTING, SC_BY_KEY);
	}
}

// Does what has become due until t.
static void
keys_until(struct sc *c, double t)
{
	static const enum sc_key counted[] = {SC_KEY_CROWN, SC_KEY_FUNCTION}, repeated[] = {SC_KEY_VOLUME_UP, SC_KEY_VOLUME_DOWN};
	struct sc_keystate *crown = &c->keys[SC_KEY_CROWN];
	if (crown->down && !crown->spent && t - crown->t_down >= 0.5 - EPS) {
		crown->spent = true;
		crown->count = 0;
		sc_recenter(c, SC_BY_KEY);
	}
	for (int i = 0; i < COUNT(counted); i++) {
		struct sc_keystate *k = &c->keys[counted[i]];
		if (!k->down && k->count != 0 && t - k->t_up >= 0.3 - EPS) {
			int times = k->done ? 0 : k->count; // done: the library is there already
			k->count = 0;
			k->done = false;
			clicked(c, counted[i], times);
		}
	}
	for (int i = 0; i < COUNT(repeated); i++) {
		struct sc_keystate *k = &c->keys[repeated[i]];
		if (k->down && !k->spent && k->count < VOLUME_STEPS && t >= k->t_next - EPS) {
			k->count++;
			k->t_next = t - k->t_next < 0.2 ? k->t_next + 0.2 : t + 0.2; // after a long frame once, not all that it has missed
			volume(c, repeated[i]);
		}
	}
}

// 6.2: whoever presses the crown with nothing open gets the library before it is certain that they do not press it twice. When they
// do, key_changed() takes it back. The keyboard would not come back with that, so it counts as open. Called once per frame, not for a
// key: two clicks may arrive together after a long frame.
static void
home_early(struct sc *c)
{
	struct sc_keystate *k = &c->keys[SC_KEY_CROWN];
	bool nothing = c->mode == SC_MODE_OPEN && !c->room && open_panel(c) < 0 && !kind_visible(c, SC_MENU) && !kind_visible(c, SC_KEYBOARD) &&
	               !modal_open(c);
	if (nothing && !k->down && k->count == 1 && !k->done && c->t - k->t_up >= 0.05 - EPS) {
		k->done = true;
		sc_home(c, SC_BY_KEY);
	}
}

static void
volume_key(struct sc *c, enum sc_key key, double t)
{
	struct sc_keystate *k = &c->keys[key], *function = &c->keys[SC_KEY_FUNCTION];
	k->spent = key == SC_KEY_VOLUME_UP && function->down && c->mode == SC_MODE_OPEN;
	k->count = 0;
	k->t_next = t + 0.5;
	if (k->spent) {
		function->spent = true;
		function->count = 0;
		emit_action(c, SC_ACT_SCREENSHOT, SC_BY_KEY);
	} else {
		volume(c, key);
	}
}

static void
key_changed(struct sc *c, enum sc_key key, bool down, double t)
{
	struct sc_keystate *k = &c->keys[key];
	k->down = down;
	if (key == SC_KEY_VOLUME_UP || key == SC_KEY_VOLUME_DOWN) {
		if (down) {
			volume_key(c, key, t);
		}
		return;
	}
	if (!down && key == SC_KEY_CROWN && c->mode == SC_MODE_SETUP) {
		if (!k->spent) {
			emit_action(c, SC_ACT_CHOOSE, SC_BY_KEY); // at once: twice means nothing else there
		}
		return;
	}
	if (!down) {
		k->t_up = t;
		k->count += k->spent ? 0 : 1;
		return;
	}
	k->t_down = t;
	if (k->done) { // the first of these clicks has opened the library too soon
		k->done = false;
		if (is_kind(c, open_panel(c), SC_LIBRARY)) {
			close_panel(c, SC_WHY_HOME);
		}
	}
	if (key == SC_KEY_CROWN && taking_dots(c)) {
		k->spent = true;
		dot_taken(c);
		return;
	}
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
	if (c->mode != SC_MODE_SETUP) {
		immersion_to(c, c->immersion + turns, t);
		return;
	}
	c->turned = clamp(c->turned + turns, -1, 1);
	for (; fabs(c->turned) >= CROWN_STEP - EPS; c->turned -= copysign(CROWN_STEP, c->turned)) {
		emit_action(c, c->turned > 0 ? SC_ACT_NEXT : SC_ACT_PREVIOUS, SC_BY_KEY);
	}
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

// Everything that was asked for before anybody knew where the user is. While the headset is locked or in its first use nothing is
// arranged for this place, it may lie on a table: first_here() and arrive() do that when it is opened.
static void
head_found(struct sc *c)
{
	struct sc_stand *s = &c->stand[c->space];
	bool open = c->mode == SC_MODE_OPEN;
	if (!s->known && open) {
		stand_at(c, s);
	}
	stand_here(c);
	c->front = s->known ? s->front : c->front; // after a restart what is around the user stands as it did
	int panel = open_panel(c);
	for (int i = 0; i < SC_MAX_NODES; i++) { // before anything else comes: a window that somebody has put somewhere may have one open
		if (c->nodes[i].used && c->nodes[i].wanted && (i == panel || sc_kind_modal(c->nodes[i].kind))) {
			menus_away(c, i);
		}
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (is_kind(c, i, SC_DOCK) && c->nodes[i].wanted && open) {
			place_dock(c, &c->nodes[i]); // first: others go by its direction
		}
	}
	if (open) {
		place_waiting(c, false);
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
		if (n->used && n->wanted && sc_kind_headed(n->kind)) {
			place_headed(c, n);
		}
	}
	refresh(c, SC_WHY_ASKED);
	keyboard_again(c);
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

/*
 * Eyes that look a little beside what they are on (4.6).
 */

// A direction in the room, seen from the head.
static void
from_head(const double head_q[4], const double d[3], double *yaw, double *pitch)
{
	const double back[4] = {-head_q[0], -head_q[1], -head_q[2], head_q[3]};
	double v[3];
	sc_qrot(back, d, v);
	unit(v);
	*yaw = DEG(atan2(-v[0], -v[2]));
	*pitch = DEG(asin(clamp(v[1], -1, 1)));
}

static void
corrected(const double p[6], double yaw, double pitch, double *to_yaw, double *to_pitch)
{
	*to_yaw = yaw + p[0] + p[1] * yaw + p[2] * pitch;
	*to_pitch = pitch + p[3] + p[4] * yaw + p[5] * pitch;
}

void
sc_correct(const double by[6], const double head_q[4], const double d[3], double out[3])
{
	const double nowhere[3] = {0};
	double yaw, pitch, ahead[3];
	from_head(head_q, d, &yaw, &pitch);
	corrected(by, yaw, pitch, &yaw, &pitch);
	sc_direction(nowhere, yaw, clamp(pitch, -89, 89), 1, ahead);
	sc_qrot(head_q, ahead, out);
}

void
sc_dots_begin(struct sc *c)
{
	if (c->press.active) {
		press_finish(c, true);
	}
	c->measuring = true;
	c->dot_waits = false;
	c->dot_node = -1;
	memset(c->dot_ok, 0, sizeof(c->dot_ok));
}

void
sc_dots_end(struct sc *c)
{
	c->measuring = c->dot_waits = false;
	c->dot_node = -1;
}

void
sc_dot(struct sc *c, int which, int i, double x, double y)
{
	if (c->measuring && which >= 0 && which < SC_DOTS && valid(c, i) && isfinite(x) && isfinite(y)) {
		c->dot = which;
		c->dot_ok[which] = false; // whatever it was before
		c->dot_node = i;
		c->dot_waits = true;
		c->dot_x = x;
		c->dot_y = y;
		c->glance_n = 0;
	}
}

// Notes what the eyes do while the user looks for the point and then rests on it.
static void
glance_step(struct sc *c, const struct sc_input *in)
{
	if (!c->dot_waits || !taking_dots(c) || !c->head_ok) {
		return;
	}
	const int max = COUNT(c->glance);
	const struct sc_node *n = &c->nodes[c->dot_node];
	struct sc_glance g = {.t = c->t, .seen = in->gaze_valid, .head_w = c->head_w};
	struct sc_pose pose;
	double mpdp, to[3];
	sc_node_drawn(c, c->dot_node, &pose, &mpdp);
	to_room(&pose, (c->dot_x - n->w_dp / 2) * mpdp, (n->h_dp / 2 - c->dot_y) * mpdp, 0, to);
	sub(to, in->gaze_valid ? in->gaze_o : c->head.p, to);
	from_head(c->head.q, to, &g.to_yaw, &g.to_pitch);
	if (g.seen) {
		from_head(c->head.q, in->gaze_d, &g.yaw, &g.pitch);
	}
	if (c->glance_n == max) {
		c->glance_head = (c->glance_head + 1) % max;
		c->glance_n--;
	}
	c->glance[(c->glance_head + c->glance_n++) % max] = g;
}

static double
middle(double v[], int n) // the median
{
	for (int i = 1; i < n; i++) {
		double x = v[i];
		int k = i;
		for (; k > 0 && v[k - 1] > x; k--) {
			v[k] = v[k - 1];
		}
		v[k] = x;
	}
	return n % 2 ? v[n / 2] : (v[n / 2 - 1] + v[n / 2]) / 2;
}

// What the eyes were on a moment ago: when the fingers close, they are often off to the next thing already.
static enum sc_dot
dot_seen(const struct sc *c, struct sc_glance *out)
{
	const struct sc_glance *g[COUNT(c->glance)];
	double yaw[COUNT(c->glance)], pitch[COUNT(c->glance)];
	int all = 0, seen = 0, rest = 0;
	bool turning = false;
	for (int k = 0; k < c->glance_n; k++) {
		const struct sc_glance *at = &c->glance[(c->glance_head + k) % COUNT(c->glance)];
		if (at->t < c->t - DOT_FROM - EPS || at->t > c->t - DOT_TO + EPS) {
			continue;
		}
		all++;
		turning = turning || at->head_w > DOT_HEAD;
		if (at->seen) {
			yaw[seen] = at->yaw;
			pitch[seen] = at->pitch;
			g[seen++] = at;
		}
	}
	if (seen < 3 || 2 * seen < all) {
		return SC_DOT_LOST;
	}
	if (turning) {
		return SC_DOT_HEAD;
	}
	// Single frames may be far off, so what counts is close to the middle one.
	double mid_yaw = middle(yaw, seen), mid_pitch = middle(pitch, seen);
	for (int k = 0; k < seen; k++) {
		if (hypot(g[k]->yaw - mid_yaw, g[k]->pitch - mid_pitch) <= DOT_REST) {
			rest++;
			out->yaw += g[k]->yaw;
			out->pitch += g[k]->pitch;
			out->to_yaw += g[k]->to_yaw;
			out->to_pitch += g[k]->to_pitch;
		}
	}
	if (rest < 0.7 * seen) {
		return SC_DOT_MOVING;
	}
	out->yaw /= rest;
	out->pitch /= rest;
	out->to_yaw /= rest;
	out->to_pitch /= rest;
	return hypot(out->yaw - out->to_yaw, out->pitch - out->to_pitch) > DOT_FAR ? SC_DOT_FAR : SC_DOT_OK;
}

// The user says that they look at the point.
static void
dot_taken(struct sc *c)
{
	if (!c->dot_waits) {
		return;
	}
	struct sc_glance mean = {0};
	enum sc_dot dot = dot_seen(c, &mean);
	if (dot == SC_DOT_OK) {
		c->dots[c->dot] = mean;
		c->dot_ok[c->dot] = true;
		c->dot_waits = false;
	}
	emit(c, (struct sc_event){.type = SC_EV_DOT, .node = -1, .region = -1, .dot = dot});
}

// m x = v for three unknowns. false: there is no single answer
static bool
solve(const double m[3][3], const double v[3], double x[3])
{
	double c0[3], c1[3], c2[3];
	cross(m[1], m[2], c0);
	cross(m[2], m[0], c1);
	cross(m[0], m[1], c2);
	double det = dot(m[0], c0);
	for (int i = 0; i < 3; i++) {
		x[i] = (c0[i] * v[0] + c1[i] * v[1] + c2[i] * v[2]) / det;
	}
	return fabs(det) > 1e-9 && sane(x, 3);
}

// The correction that goes with the points, but for one of them; without: -1 for all.
static bool
dots_say(const struct sc *c, int without, double out[6])
{
	double m[3][3] = {{0}}, v[2][3] = {{0}};
	m[1][1] = m[2][2] = 10; // what the points do not say is as little as possible
	for (int k = 0; k < SC_DOTS; k++) {
		if (k == without) {
			continue;
		}
		const struct sc_glance *g = &c->dots[k];
		const double row[3] = {1, g->yaw, g->pitch}, off[2] = {g->to_yaw - g->yaw, g->to_pitch - g->pitch};
		for (int i = 0; i < 3; i++) {
			for (int j = 0; j < 3; j++) {
				m[i][j] += row[i] * row[j];
			}
			v[0][i] += row[i] * off[0];
			v[1][i] += row[i] * off[1];
		}
	}
	return solve(m, v[0], out) && solve(m, v[1], out + 3);
}

// A point where the user looked beside it bends the whole correction, so little of its error is left in the end. The one without
// which the other four go together best is compared with what those say.
bool
sc_dots_fit(struct sc *c, double out[6], double *worst, int *which)
{
	double least = INFINITY;
	*worst = 0;
	*which = -1;
	for (int k = 0; k < SC_DOTS; k++) {
		if (!c->dot_ok[k]) {
			return false;
		}
	}
	for (int k = 0; k < SC_DOTS; k++) {
		double off[SC_DOTS], left = 0;
		if (!dots_say(c, k, out)) {
			return false;
		}
		for (int i = 0; i < SC_DOTS; i++) {
			const struct sc_glance *g = &c->dots[i];
			double yaw, pitch;
			corrected(out, g->yaw, g->pitch, &yaw, &pitch);
			off[i] = hypot(yaw - g->to_yaw, pitch - g->to_pitch);
			left += i == k ? 0 : off[i] * off[i];
		}
		if (left < least) {
			least = left;
			*worst = off[k];
			*which = k;
		}
	}
	if (*worst > DOT_WORST || !dots_say(c, -1, out)) {
		return false;
	}
	*which = -1;
	return fabs(out[0]) <= 15 && fabs(out[3]) <= 15 && fabs(out[1]) <= 0.35 && fabs(out[2]) <= 0.35 && fabs(out[4]) <= 0.35 &&
	       fabs(out[5]) <= 0.35;
}

// Whoever wants to point with the eyes is told when they have not been seen for a while. The setup, where they are to be
// measured, has to know it in any case.
static void
eyes_step(struct sc *c, const struct sc_input *in, double dt)
{
	c->gaze_had = c->gaze_had || in->gaze_valid;
	bool meant = c->mode == SC_MODE_OPEN && c->cfg.pointing == SC_POINT_EYES && !c->ctrl_on && c->gaze_had;
	bool wanted = meant || c->mode == SC_MODE_SETUP;
	if (in->gaze_valid || !c->head_ok || !wanted || dt > EYES_PAUSE) {
		c->blind_t = c->t;
	}
	bool gone = c->gaze_gone ? !in->gaze_valid && wanted : c->t - c->blind_t >= EYES_GONE - EPS;
	if (gone != c->gaze_gone) {
		c->gaze_gone = gone;
		emit(c, (struct sc_event){.type = SC_EV_EYES, .node = -1, .region = -1, .flag = gone});
	}
}

// 4.1: small movements of the eyes are smoothed, jumps are followed at once.
static void
gaze_step(struct sc *c, const struct sc_input *in)
{
	double gap = c->t - c->gaze_t, to[3];
	if (!in->gaze_valid || (c->gaze_ok && gap <= 0)) {
		return;
	}
	sc_correct(c->cfg.eyes, c->head.q, in->gaze_d, to);
	double part = 1;
	if (c->gaze_ok && gap <= 0.05 + EPS) {
		double speed = RAD(angle(to, c->gaze_d)) / gap, tau = c->cfg.gaze_s * clamp((1.0 - speed) / (1.0 - 0.4), 0, 1);
		part = tau > 0 ? 1 - exp(-gap / tau) : 1;
	}
	double way[3];
	sub(to, c->gaze_d, way);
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

// Whether this point beside a window is on something of its bar. That is not on top of the window, but it counts first (3.3).
static bool
on_bar(const struct sc *c, int window, double x, double y)
{
	const struct sc_node *n = &c->nodes[window];
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *bar = &c->nodes[i];
		double a = x - n->w_dp / 2 + bar->w_dp / 2, b = y - n->h_dp;
		for (int r = 0; bar->visible && bar->kind == SC_BAR && bar->parent == window && r < bar->nregions; r++) {
			const struct sc_region *e = &bar->regions[r];
			if (inside(a, b, e->x, e->y, e->w, e->h)) {
				return true;
			}
		}
	}
	return false;
}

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
	return meets(c, o, d, h) && !(h->corner >= 0 && on_bar(c, i, h->x, h->y)) ? h->dist - 1 : INFINITY;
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

// What the finger is in front of now: the nearest, and of what is as near the one that is drawn on top. It has to have been in front of
// something before it can touch it: a finger that comes from behind or from the side does not.
static void
finger_ahead(const struct sc *c, struct sc_near *f, const double tip[3])
{
	int list[SC_MAX_NODES], n = drawing_order(c, list), was = f->node;
	bool modal = modal_open(c);
	f->node = -1;
	for (int k = 0; k < n; k++) {
		struct hit h;
		double d = can_be_hit(c, list[k], modal) ? in_front(c, list[k], tip, &h) : INFINITY;
		if (d <= NEAR_OUT + EPS && (d >= TOUCH_OUT || list[k] == was) && (f->node < 0 || d <= f->depth + EPS)) {
			f->node = list[k];
			f->depth = d;
		}
	}
	f->on = f->node == was ? f->on : 0;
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
			// The finger was only on its way to a pinch. When it has closed a panel already, both do nothing else (3.4).
			bool spent = holds && p->spent;
			if (holds) {
				press_finish(c, true);
			}
			e->pinch[h] = f->down = false;
			f->node = -1;
			if (!spent) {
				e->grab[h] = grabbed(c, s->pinch_p);
			}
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
	if (!c->head_ok || taking_dots(c)) {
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
		bool plate = c->hover_region >= 0 && c->nodes[c->hover_node].regions[c->hover_region].kind == SC_R_AREA; // it does not light up
		bool unlit = c->hover_node < 0 || (plate && to.node >= 0);
		if (!c->press.active && (at_once || unlit || c->t - c->cand_t >= 0.09 - EPS)) {
			hover_set(c, &to);
		}
	}
	remember(c, &under);
	return under;
}

// The drop beside the corner that is looked at, or held (3.3).
static void
corner_step(struct sc *c)
{
	int i = sc_node_kind(c, SC_CORNER), window;
	if (i < 0) {
		return;
	}
	struct sc_node *n = &c->nodes[i];
	n->parent = corner_shown(c, &window) >= 0 ? window : -1;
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

// Whether the head is turned to a panel, or misses it by so many degrees.
static bool
turned_to(const struct sc *c, const struct sc_node *n, double by)
{
	double ahead[3], x, y, at[3];
	forward(c->head.q, ahead);
	if (sc_ray(c->head.p, ahead, &n->pose, n->mpdp, n->w_dp, n->h_dp, &x, &y) < 0) {
		return false;
	}
	x = clamp(x, 0, n->w_dp) - n->w_dp / 2;
	y = n->h_dp / 2 - clamp(y, 0, n->h_dp);
	to_room(&n->pose, x * n->mpdp, y * n->mpdp, 0, at);
	sub(at, c->head.p, at);
	return angle(ahead, at) <= by;
}

// 3.7: a panel that has got out of the middle comes after the head once it is calm.
static void
follow_head(struct sc *c, int i)
{
	struct sc_node *n = &c->nodes[i];
	double d, elev, view[3], normal[3];
	headed_place(c, n->kind, &d, &elev);
	double now = distance(c->head.p, n->pose.p);
	double half_w = DEG(atan2(n->w_dp * n->mpdp / 2, now)), half_h = DEG(atan2(n->h_dp * n->mpdp / 2, now));
	sub(c->head.p, n->pose.p, view);
	axis(n->pose.q, 2, normal);
	bool aside = turn(yaw_to(c->head.p, n->pose.p), sc_yaw_deg(c->head.q)) > 15 + half_w ||
	             fabs(elevation(c->head.p, n->pose.p) - elev) > 15 + half_h;
	// Whoever types into a dialog looks down to the keys, with the head when that is what points. It stays above them.
	int keys = n->kind == SC_DIALOG ? visible_of(c, SC_KEYBOARD) : -1;
	bool held = keys >= 0 && c->press.active && c->press.node == keys;
	bool away = (aside && !(keys >= 0 && turned_to(c, &c->nodes[keys], 15))) || now < 0.1 || now > d + 0.5 || angle(view, normal) > 70;
	if (!away || held || c->head_v >= 0.2 || c->head_w >= 5) {
		n->calm_t = -1;
	} else if (n->calm_t < 0) {
		n->calm_t = c->t;
	} else if (c->t - n->calm_t >= 0.18 - EPS) {
		place_headed(c, n);
		if (keys >= 0) {
			keyboard_follow(c); // what is typed is for it (3.8)
		}
	}
}

// 3.4: the library closes when the user walks away from it. The other panels stay where they are.
static void
leave_library(struct sc *c)
{
	int i = open_panel(c);
	if (!is_kind(c, i, SC_LIBRARY) || !c->nodes[i].visible) {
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

// 3.4: windows and the dock step back while a panel is open, and come forward again from wherever they are when it closes.
static void
shift_step(struct sc *c)
{
	bool on = open_panel(c) >= 0;
	if (on != c->shift_on) {
		c->shift_on = on;
		c->shift_t = c->t;
		for (int i = 0; !on && i < SC_MAX_NODES; i++) {
			struct sc_node *n = &c->nodes[i];
			if (steps_back(n)) {
				n->back = stepped(c, n);
				n->back0 = 0;
			}
		}
	}
	double way = sc_ease((c->t - c->shift_t) / (on ? 0.54 : 0.30));
	c->shift = on ? way : 1 - way;
}

// 6.7: whoever walks away sees the room again, and is told so once. The middle of the circle is where they were when the room
// was covered, or when they had looked at it last (6.3): until then they have seen where they go.
static void
circle_step(struct sc *c, double dt)
{
	bool covered = c->cfg.mr && immersion_now(c) > DARK_FROM, counts = covered && !c->room;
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
	bool other = false, group[SC_MAX_NODES] = {false};
	for (int i = 0; i < SC_MAX_NODES; i++) {
		struct sc_node *n = &c->nodes[i];
		double k = sc_kind_k(c, n->kind);
		if (n->used && follows_setting(n->kind) && n->mpdp > 0 && n->k != k) { // also one that waits for its place in a group
			n->mpdp *= n->k / k;
			if (c->press.active && c->press.target == i) { // it goes on from there in the hand
				c->press.mpdp0 *= n->k / k;
				c->press.law0 *= n->k / k;
			}
			n->k = k;
			other = true;
			group[n->host >= 0 ? n->host : i] = n->host >= 0;
		}
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		int all[SC_GROUP], n = group[i] ? sc_members(c, i, all) : 0, stand = 0;
		for (int k = 0; k < n; k++) {
			stand += c->nodes[all[k]].placed;
		}
		if (n > 0 && stand == n) { // else one waits for its place, and then all of them get theirs (3.1)
			lay_out(c, anchor(c, i));
		}
	}
	if (other) {
		measure(c, true);
		keyboard_follow(c);
	}
}

void
sc_set_window_k(struct sc *c, double k)
{
	c->cfg.window_k = k;
	window_sizes(c);
}

// What is pointed at from now on; and where a controller points in the contents of a window (4.5). Returns what the ray meets.
static struct hit
pointed_at(struct sc *c, bool at_once)
{
	double x = c->hover_x, y = c->hover_y;
	int was = c->hover_node;
	struct hit under = look(c, at_once);
	bool content = c->hover_node >= 0 && c->nodes[c->hover_node].kind == SC_WINDOW && c->hover_corner < 0;
	if (content && by_controller(c->pointer) && !c->press.active &&
	    (was != c->hover_node || x != c->hover_x || y != c->hover_y)) {
		emit(c, (struct sc_event){.type = SC_EV_POINT, .node = c->hover_node, .region = -1, .x = c->hover_x, .y = c->hover_y,
		                          .by = c->pointer});
	}
	return under;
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
	home_early(c);
	head_step(c, &in, dt);
	eyes_step(c, &in, dt);
	gaze_step(c, &in);
	glance_step(c, &in);
	hands_step(c, &in, before, &e);
	palm_press(c, &in, &e);
	bool pinched = e.pinch[0] || e.pinch[1]; // also next to a panel, where there may be nothing to take hold of
	near_step(c, &in, &e);
	controllers_step(c, &in, before, &e);
	if (taking_dots(c)) { // all of it means one thing
		if (c->press.active) {
			press_finish(c, true); // it began while something else was in front
		}
		if (pinched || e.trigger[0] || e.trigger[1]) {
			dot_taken(c);
		}
		e.pinch[0] = e.pinch[1] = e.trigger[0] = e.trigger[1] = false;
		e.touch[0] = e.touch[1] = e.grab[0] = e.grab[1] = nothing;
	}
	bool other = pointer_step(c, &in, &e);

	window_sizes(c);
	leave_library(c);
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

	struct hit under = pointed_at(c, other || c->pointer != SC_BY_EYES);
	bool pulled = c->press.active && (c->press.is_move || c->press.is_resize);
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
	if (pulled && !c->press.active) {
		under = pointed_at(c, true); // it has been let go: what the user looks at counts again, in this very frame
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
	    .max_w = 2700,
	    .max_h = 1800,
	    .keyboard_d = 0.45,
	    .palm = true,
	    .touch = true,
	};
	c->head.q[3] = 1;
	c->space = 1;
	for (int i = 0; i <= SC_MAX_SPACE; i++) {
		c->stand[i].origin.q[3] = 1;
	}
	c->join_with = c->dot_node = -1;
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
