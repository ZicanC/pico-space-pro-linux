// SPDX-License-Identifier: BSL-1.0
/*
 * test_core.c - tests of the rules engine (shell_core.c) against desktop/docs/05-shell.md; run.sh builds and starts them. A
 * user made of numbers, with a head, eyes, two hands and two controllers, goes through every rule; then a random walk
 * looks for states that must not exist. The expected numbers come from the document, worked out by hand or with the
 * arithmetic in this file, never with the functions under test.
 */
#include "../../src/psl-spaced/shell_core.h"

#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define PI 3.14159265358979323846
#define FRAME (1.0 / 72)
#define COUNT(a) ((int)(sizeof(a) / sizeof((a)[0])))

/*
 * Checks.
 */

static const char *group;
static int first; // which node scene() puts into the table first: nothing may depend on that. 0: the dock
static char note[400]; // what else the line of a group should say
static int checks, failures;

static void
fail(int line, const char *format, ...)
{
	va_list ap;
	if (++failures > 30) {
		return;
	}
	printf("  %s, line %d, order %d: ", group, line, first);
	va_start(ap, format);
	vprintf(format, ap);
	va_end(ap);
	printf("\n");
}

static void
ok(bool good, const char *what, int line)
{
	checks++;
	if (!good) {
		fail(line, "%s", what);
	}
}

static void
near(double got, double want, double tolerance, const char *what, int line)
{
	checks++;
	if (!(fabs(got - want) <= tolerance)) {
		fail(line, "%s is %.6f, not %.6f", what, got, want);
	}
}

static void
near3(const double got[3], const double want[3], double tolerance, const char *what, int line)
{
	checks++;
	if (!(hypot(hypot(got[0] - want[0], got[1] - want[1]), got[2] - want[2]) <= tolerance)) {
		fail(line, "%s is (%.5f %.5f %.5f), not (%.5f %.5f %.5f)", what, got[0], got[1], got[2], want[0], want[1], want[2]);
	}
}

#define OK(cond) ok(cond, #cond, __LINE__)
#define NEAR(got, want, tolerance) near(got, want, tolerance, #got, __LINE__)
#define NEAR3(got, want, tolerance) near3(got, want, tolerance, #got, __LINE__)

/*
 * Arithmetic of its own.
 */

static double
rad(double deg)
{
	return deg * PI / 180;
}

static double
deg(double r)
{
	return r * 180 / PI;
}

// The matrix of a quaternion applied to a vector.
static void
rotate(const double q[4], const double v[3], double out[3])
{
	double x = q[0], y = q[1], z = q[2], w = q[3];
	double m[3][3] = {
	    {1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)},
	    {2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)},
	    {2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)},
	};
	double r[3];
	for (int i = 0; i < 3; i++) {
		r[i] = m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2];
	}
	memcpy(out, r, sizeof(r));
}

static void
direction(double yaw, double elev, double out[3]) // unit vector, yaw to the left, elevation upwards
{
	out[0] = -sin(rad(yaw)) * cos(rad(elev));
	out[1] = sin(rad(elev));
	out[2] = -cos(rad(yaw)) * cos(rad(elev));
}

static void
turned(double yaw, double pitch, double q[4]) // of a head that looks in the direction (yaw, pitch)
{
	double cy = cos(rad(yaw / 2)), sy = sin(rad(yaw / 2)), cp = cos(rad(pitch / 2)), sp = sin(rad(pitch / 2));
	q[0] = cy * sp;
	q[1] = sy * cp;
	q[2] = -sy * sp;
	q[3] = cy * cp;
}

static double
dist(const double a[3], const double b[3])
{
	return sqrt((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]) + (a[2] - b[2]) * (a[2] - b[2]));
}

static double
law(double d, double k) // 2.2
{
	return 0.0008 * (0.8 * (d > 0.4 ? d : 0.4) + 0.1) / k;
}

// The curve of 3.4: a cubic Bezier through (0,0) and (1,1) with the control points (0.3, 0) and (0.2, 1).
static double
bezier(double x)
{
	double best = 0, error = 9;
	for (int i = 0; i <= 200000; i++) {
		double s = i / 200000.0, u = 1 - s, e = fabs(3 * u * u * s * 0.3 + 3 * u * s * s * 0.2 + s * s * s - x);
		if (e < error) {
			error = e;
			best = 3 * u * s * s + s * s * s;
		}
	}
	return best;
}

/*
 * The user.
 */

static struct sc c;
static struct sc_input in;
static double now;
static bool eyes_rest;     // on a point of the room; otherwise they look straight ahead
static double eyes_at[3];
static double eyes_off[3]; // from where they look, from the middle of the head on

static struct sc_event ev[4096]; // since the last clear()
static int nev;

static void
clear(void)
{
	nev = 0;
}

static void
take(void)
{
	struct sc_event e;
	while (sc_event_next(&c, &e)) {
		if (nev < COUNT(ev)) {
			ev[nev++] = e;
		}
	}
}

#define DO(call) \
	do { \
		call; \
		take(); \
	} while (0)

static void
frame_at(double t)
{
	const double ahead[3] = {0, 0, -1};
	now = in.t = t;
	for (int i = 0; i < 3; i++) {
		in.gaze_o[i] = in.head.p[i] + eyes_off[i];
	}
	if (eyes_rest) {
		for (int i = 0; i < 3; i++) {
			in.gaze_d[i] = eyes_at[i] - in.gaze_o[i];
		}
	} else {
		rotate(in.head.q, ahead, in.gaze_d);
	}
	sc_step(&c, &in);
	take();
}

static void
frames(int n)
{
	while (n-- > 0) {
		frame_at(now + FRAME);
	}
}

static void
rest(double seconds)
{
	double begin = now;
	int n = (int)ceil(seconds / FRAME - 1e-6);
	for (int i = 1; i < n; i++) {
		frame_at(begin + i * FRAME);
	}
	frame_at(begin + seconds);
}

static void
head(double x, double y, double z, double yaw, double pitch)
{
	in.head.p[0] = x;
	in.head.p[1] = y;
	in.head.p[2] = z;
	turned(yaw, pitch, in.head.q);
}

static void
neck(double out[3]) // 4.4
{
	const double v[3] = {0, -0.08, 0.08};
	rotate(in.head.q, v, out);
	for (int i = 0; i < 3; i++) {
		out[i] += in.head.p[i];
	}
}

// Turns the head on the neck.
static void
nod(double yaw, double pitch)
{
	const double v[3] = {0, 0.08, -0.08};
	double n[3], up[3];
	neck(n);
	turned(yaw, pitch, in.head.q);
	rotate(in.head.q, v, up);
	for (int i = 0; i < 3; i++) {
		in.head.p[i] = n[i] + up[i];
	}
}

// The filter of the eyes starts anew after a gap, so the ray is exactly where it is meant to be.
static void
blink(void)
{
	in.gaze_valid = false;
	frames(4);
	in.gaze_valid = true;
}

static void
look_at(const double p[3])
{
	eyes_rest = true;
	memcpy(eyes_at, p, sizeof(eyes_at));
	blink();
	rest(0.12);
}

static void
look_to(double yaw, double elev)
{
	double p[3];
	direction(yaw, elev, p);
	for (int i = 0; i < 3; i++) {
		p[i] = in.head.p[i] + 10 * p[i];
	}
	look_at(p);
}

// The place in the room of a point of a node (dp).
static void
point(int node, double x, double y, double out[3])
{
	struct sc_pose pose;
	double m;
	sc_node_drawn(&c, node, &pose, &m);
	const double v[3] = {(x - c.nodes[node].w_dp / 2) * m, (c.nodes[node].h_dp / 2 - y) * m, 0};
	rotate(pose.q, v, out);
	for (int i = 0; i < 3; i++) {
		out[i] += pose.p[i];
	}
}

static void
look(int node, double x, double y)
{
	double p[3];
	point(node, x, y, p);
	look_at(p);
}

static int
region_of(int node, const char *name)
{
	for (int i = 0; i < c.nodes[node].nregions; i++) {
		if (!strcmp(c.nodes[node].regions[i].name, name)) {
			return i;
		}
	}
	return -1;
}

static void
look_region(int node, const char *name)
{
	const struct sc_region *r = &c.nodes[node].regions[region_of(node, name)];
	look(node, r->x + r->w / 2, r->y + r->h / 2);
}

static void
pinch(int hand, bool closed)
{
	in.hand[hand].pinch_m = closed ? 0.005 : 0.06;
}

static void
hand_at(int hand, double x, double y, double z)
{
	in.hand[hand].tracked = true;
	in.hand[hand].pinch_p[0] = x;
	in.hand[hand].pinch_p[1] = y;
	in.hand[hand].pinch_p[2] = z;
}

static void
hand_by(int hand, double dx, double dy, double dz)
{
	double *p = in.hand[hand].pinch_p;
	hand_at(hand, p[0] + dx, p[1] + dy, p[2] + dz);
}

// In small steps, as a hand moves.
static void
carry(int hand, double dx, double dy, double dz, int n)
{
	for (int i = 0; i < n; i++) {
		hand_by(hand, dx / n, dy / n, dz / n);
		frames(1);
	}
}

static void
click(void)
{
	pinch(1, true);
	frames(4);
	pinch(1, false);
	frames(2);
}

// The ray of a controller leaves from p towards a point.
static void
aim(int hand, const double p[3], const double at[3])
{
	double v[3] = {at[0] - p[0], at[1] - p[1], at[2] - p[2]};
	struct sc_ctrl_in *s = &in.ctrl[hand];
	s->tracked = true;
	memcpy(s->aim.p, p, sizeof(s->aim.p));
	turned(deg(atan2(-v[0], -v[2])), deg(atan2(v[1], hypot(v[0], v[2]))), s->aim.q);
}

/*
 * What has happened.
 */

static int
count(enum sc_event_type type)
{
	int n = 0;
	for (int i = 0; i < nev; i++) {
		n += ev[i].type == type;
	}
	return n;
}

static const struct sc_event *
event(enum sc_event_type type, int k) // k: 0 the first; -1 the last. Never NULL
{
	static const struct sc_event none = {.node = -9, .region = -9};
	const struct sc_event *found = &none;
	for (int i = 0; i < nev; i++) {
		if (ev[i].type == type) {
			found = &ev[i];
			if (k-- == 0) {
				return found;
			}
		}
	}
	return k < 0 ? found : &none;
}

static int
action(enum sc_action a, enum sc_source by)
{
	int n = 0;
	for (int i = 0; i < nev; i++) {
		n += ev[i].type == SC_EV_ACTION && ev[i].action == a && ev[i].by == by;
	}
	return n;
}

// Whether a node has become visible (or not) exactly once, for this reason.
static bool
shown(int node, bool on, enum sc_reason why)
{
	int n = 0;
	for (int i = 0; i < nev; i++) {
		if (ev[i].type == SC_EV_SHOWN && ev[i].node == node && ev[i].flag == on) {
			n += ev[i].reason == why ? 1 : 100;
		}
	}
	return n == 1;
}

// The events of presses in a row, such as "down drag(begin) drag(move) drag(end) up"; repeated moves count once.
static const char *
story(void)
{
	static char text[1024];
	char word[64], last[64] = "";
	text[0] = 0;
	for (int i = 0; i < nev; i++) {
		const struct sc_event *e = &ev[i];
		switch (e->type) {
		case SC_EV_DOWN:
		case SC_EV_LONG:
		case SC_EV_CLICK: snprintf(word, sizeof(word), "%s", sc_event_name(e->type)); break;
		case SC_EV_UP: snprintf(word, sizeof(word), "up%s", e->flag ? "!" : ""); break;
		case SC_EV_DRAG:
		case SC_EV_WINDOW_MOVE:
		case SC_EV_WINDOW_RESIZE:
		case SC_EV_ZOOM:
			snprintf(word, sizeof(word), "%s(%s)", sc_event_name(e->type), sc_phase_name(e->phase));
			break;
		default: continue;
		}
		if (e->phase == SC_MOVE && !strcmp(word, last)) {
			continue;
		}
		snprintf(last, sizeof(last), "%s", word);
		size_t n = strlen(text);
		snprintf(text + n, sizeof(text) - n, "%s%s", n ? " " : "", word);
	}
	return text;
}

static void
says(const char *want, int line)
{
	const char *got = story();
	checks++;
	if (strcmp(got, want) != 0) {
		fail(line, "the press gave \"%s\", not \"%s\"", got, want);
	}
}

#define SAYS(want) says(want, __LINE__)

/*
 * Where something stands and how it is turned.
 */

static void
faces(const struct sc_pose *pose, double yaw, double pitch, int line)
{
	const double z[3] = {0, 0, 1}, y[3] = {0, 1, 0};
	double cy = cos(rad(yaw)), sy = sin(rad(yaw)), cp = cos(rad(pitch)), sp = sin(rad(pitch));
	const double normal[3] = {cp * sy, -sp, cp * cy}, up[3] = {sp * sy, cp, sp * cy};
	double got[3];
	rotate(pose->q, z, got);
	near3(got, normal, 1e-6, "the front", line);
	rotate(pose->q, y, got);
	near3(got, up, 1e-6, "the upper side", line);
}

// A node stands in a direction from the head at a distance, its front turned to the head and tilted by pitch.
static void
stands(int node, double yaw, double elev, double d, double pitch, int line)
{
	double p[3];
	direction(yaw, elev, p);
	for (int i = 0; i < 3; i++) {
		p[i] = in.head.p[i] + d * p[i];
	}
	near3(c.nodes[node].pose.p, p, 1e-6, c.nodes[node].id, line);
	faces(&c.nodes[node].pose, yaw, pitch, line);
}

static bool
drawn_before(int a, int b)
{
	struct sc_draw d[SC_MAX_NODES];
	int n = sc_draw_list(&c, d, SC_MAX_NODES), at_a = -1, at_b = -1;
	for (int i = 0; i < n; i++) {
		at_a = d[i].node == a ? i : at_a;
		at_b = d[i].node == b ? i : at_b;
	}
	OK(at_a >= 0 && at_b >= 0);
	return at_a < at_b;
}

#define FACES(pose, yaw, pitch) faces(pose, yaw, pitch, __LINE__)
#define STANDS(node, yaw, elev, d, pitch) stands(node, yaw, elev, d, pitch, __LINE__)

/*
 * A shell.
 */

static int dock, library, control, win, bar;

static int
add(const char *id, enum sc_kind kind, double w, double h)
{
	int n = sc_node_add(&c, id, kind);
	sc_node_size(&c, n, w, h);
	return n;
}

static void
region(int node, const char *name, enum sc_region_kind kind, double x, double y, double w, double h)
{
	struct sc_region r[SC_MAX_REGIONS];
	int n = c.nodes[node].nregions;
	memcpy(r, c.nodes[node].regions, sizeof(r));
	memset(&r[n], 0, sizeof(r[n]));
	snprintf(r[n].name, sizeof(r[n].name), "%s", name);
	r[n].kind = kind;
	r[n].x = x;
	r[n].y = y;
	r[n].w = w;
	r[n].h = h;
	OK(sc_node_regions(&c, node, r, n + 1));
}

static int
add_window(const char *id) // with its bar; not placed yet
{
	char name[SC_NAME];
	int w = add(id, SC_WINDOW, 1280, 800);
	snprintf(name, sizeof(name), "bar:%s", id);
	int b = add(name, SC_BAR, 300, 104);
	region(b, "move", SC_R_MOVE, 102, 24, 96, 56);
	region(b, "close", SC_R_BUTTON, 0, 24, 102, 56);
	region(b, "min", SC_R_BUTTON, 198, 24, 102, 56);
	DO(sc_node_attach(&c, b, w, 0, 0, SC_BELOW, 0));
	DO(sc_show(&c, b, -1));
	return w;
}

static int
bar_of(int window)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c.nodes[i].used && c.nodes[i].kind == SC_BAR && c.nodes[i].parent == window) {
			return i;
		}
	}
	return -1;
}

static int
menu_on(int parent, double x, double y, enum sc_align align) // 240 x 128, two rows
{
	int m = sc_node_find(&c, "menu");
	if (m < 0) {
		m = add("menu", SC_MENU, 240, 128);
		region(m, "plate", SC_R_AREA, 0, 0, 240, 128);
		region(m, "item:0", SC_R_BUTTON, 8, 8, 224, 56);
		region(m, "item:1", SC_R_BUTTON, 8, 64, 224, 56);
	}
	DO(sc_node_attach(&c, m, parent, x, y, align, 20));
	DO(sc_show(&c, m, parent));
	return m;
}

// The user stands at (0, 1.6, 0) and looks along -Z, the right hand open in front of the hip. Nobody holds a controller.
static void
start(double t)
{
	sc_init(&c);
	memset(&in, 0, sizeof(in));
	now = t;
	eyes_rest = false;
	in.head_valid = in.gaze_valid = true;
	head(0, 1.6, 0, 0, 0);
	hand_at(1, 0.2, 1.25, -0.35);
	pinch(0, false);
	pinch(1, false);
	in.ctrl[0].aim.q[3] = in.ctrl[1].aim.q[3] = 1;
	clear();
}

static void
add_panels(bool with_window)
{
	for (int i = 0; i < 4; i++) {
		switch ((first + i) % 4) {
		case 0: dock = add("dock", SC_DOCK, 572, 148); break;
		case 1: library = add("library", SC_LIBRARY, 1128, 880); break;
		case 2: control = add("control", SC_CONTROL, 740, 520); break;
		default: win = with_window ? add_window("w") : -1;
		}
	}
	bar = bar_of(win);
	region(dock, "plate", SC_R_MOVE, 0, 4, 572, 88);
	region(dock, "library", SC_R_BUTTON, 20, 10, 76, 76);
	region(dock, "app:0", SC_R_BUTTON, 116, 10, 76, 76);
	region(dock, "status", SC_R_BUTTON, 206, 96, 160, 48);
	region(library, "grid", SC_R_SCROLL, 168, 229, 792, 440);
	region(library, "app:0", SC_R_BUTTON, 168, 229, 120, 134);
	region(library, "app:1", SC_R_BUTTON, 336, 229, 120, 134);
	region(library, "close", SC_R_BUTTON, 532, 716, 64, 64);
	region(control, "plate", SC_R_AREA, 0, 0, 740, 388);
	region(control, "volume", SC_R_SLIDER, 344, 116, 164, 56);
	region(control, "wifi", SC_R_BUTTON, 72, 116, 128, 56);
	region(control, "close", SC_R_BUTTON, 338, 448, 64, 56);
}

// The same with a dock, a library, a control centre and, if wanted, a window with a bar.
static void
scene(bool with_window)
{
	start(100);
	add_panels(with_window);
	DO(sc_show(&c, dock, -1));
	frames(1);
	DO(sc_window_place(&c, win, -1));
	frames(2);
	clear();
}

/*
 * Names, defaults, arithmetic (2).
 */

static void
test_names(void)
{
	static const char *const kinds[] = {"window", "bar", "menu", "tip", "corner", "cursor", "library", "control", "tasks",
	                                    "notes", "spaces", "dock", "dialog", "power", "pin", "setup", "toast", "volume",
	                                    "immersion", "popup", "lesson", "palm", "keyboard"};
	static const char *const regions[] = {"button", "move", "slider", "scroll", "area"};
	static const char *const keys[] = {"crown", "function", "volume_up", "volume_down"};
	OK(COUNT(kinds) == SC_KINDS && COUNT(regions) == SC_R_KINDS && COUNT(keys) == SC_KEYS);
	for (int i = 0; i < SC_KINDS; i++) {
		OK(!strcmp(sc_kind_name((enum sc_kind)i), kinds[i]) && sc_kind_from_name(kinds[i]) == i);
		OK(sc_kind_exclusive((enum sc_kind)i) == (i >= SC_LIBRARY && i <= SC_SPACES));
		OK(sc_kind_attached((enum sc_kind)i) == (i >= SC_BAR && i <= SC_TIP));
		OK(sc_kind_headed((enum sc_kind)i) == (i >= SC_DIALOG && i <= SC_LESSON));
		OK(sc_kind_modal((enum sc_kind)i) == (i == SC_DIALOG || i == SC_POWER || i == SC_PIN));
	}
	for (int i = 0; i < SC_R_KINDS; i++) {
		OK(!strcmp(sc_region_kind_name((enum sc_region_kind)i), regions[i]) && sc_region_kind_from_name(regions[i]) == i);
	}
	for (int i = 0; i < SC_KEYS; i++) {
		OK(sc_key_from_name(keys[i]) == i);
	}
	OK(sc_kind_from_name("Window") == -1 && sc_kind_from_name("") == -1 && sc_kind_from_name(NULL) == -1);
	OK(sc_region_kind_from_name("knob") == -1 && sc_key_from_name("power") == -1);
	OK(!strcmp(sc_phase_name(SC_BEGIN), "begin") && !strcmp(sc_phase_name(SC_MOVE), "move"));
	OK(!strcmp(sc_phase_name(SC_END), "end") && !strcmp(sc_phase_name(SC_CANCEL), "cancel"));
	static const char *const sources[] = {"none", "eyes", "head", "ctrl_left", "ctrl_right", "touch_left", "touch_right",
	                                      "palm", "key", "program"};
	static const char *const events[] = {"hover", "point", "down", "long", "drag", "up", "click", "move", "resize", "zoom", "locked",
	                                     "shown", "focus", "immersion", "action", "safety", "join", "dot", "eyes"};
	static const char *const reasons[] = {"asked", "home", "replaced", "window", "outside", "away", "parent", "only", "room",
	                                      "empty", "hand", "space", "group", "mode"};
	static const char *const actions[] = {"home", "control", "recenter", "room_on", "room_off", "pointing", "screenshot",
	                                      "volume_up", "volume_down", "next", "previous", "choose"};
	static const char *const dots[] = {"ok", "lost", "moving", "head", "far"}, *const modes[] = {"open", "shut", "setup"};
	OK(COUNT(sources) == SC_BY_PROGRAM + 1 && COUNT(events) == SC_EV_EYES + 1);
	OK(COUNT(reasons) == SC_WHY_MODE + 1 && COUNT(actions) == SC_ACT_CHOOSE + 1);
	OK(COUNT(dots) == SC_DOT_FAR + 1 && COUNT(modes) == SC_MODES);
	for (int i = 0; i < COUNT(events); i++) {
		OK(!strcmp(sc_event_name((enum sc_event_type)i), events[i]));
		OK(i >= COUNT(sources) || !strcmp(sc_source_name((enum sc_source)i), sources[i]));
		OK(i >= COUNT(reasons) || !strcmp(sc_reason_name((enum sc_reason)i), reasons[i]));
		OK(i >= COUNT(actions) || !strcmp(sc_action_name((enum sc_action)i), actions[i]));
		OK(i >= COUNT(dots) || !strcmp(sc_dot_name((enum sc_dot)i), dots[i]));
		OK(i >= COUNT(modes) || (!strcmp(sc_mode_name((enum sc_mode)i), modes[i]) && sc_mode_from_name(modes[i]) == i));
	}
	OK(sc_kind_name((enum sc_kind)99) != NULL && sc_event_name((enum sc_event_type)99) != NULL);
	OK(sc_mode_from_name("closed") == -1 && sc_mode_from_name(NULL) == -1);
}

static void
test_arithmetic(void)
{
	start(0);
	// 2.2, worked out by hand: 0.0008 x 1.5 / 0.839 and so on. Nearer than 0.4 m it does not get smaller.
	NEAR(sc_law(1.75, 0.839), 0.00143027414, 1e-11);
	NEAR(sc_law(1.5, 0.79), 0.00131645570, 1e-11);
	NEAR(sc_law(0.4, 1), 0.000336, 1e-12);
	NEAR(sc_law(0.1, 1), 0.000336, 1e-12);
	NEAR(sc_law(6, 1), 0.00392, 1e-12);
	NEAR(sc_kind_k(&c, SC_WINDOW), 0.839, 0);
	c.cfg.window_k = 1.0;
	NEAR(sc_kind_k(&c, SC_WINDOW), 1.0, 0);
	NEAR(sc_kind_k(&c, SC_LIBRARY), 0.79, 0);
	NEAR(sc_kind_k(&c, SC_CONTROL), 0.79, 0);
	NEAR(sc_kind_k(&c, SC_TASKS), 0.79, 0);
	NEAR(sc_kind_k(&c, SC_NOTES), 0.79, 0);
	NEAR(sc_kind_k(&c, SC_SPACES), 0.79, 0);
	NEAR(sc_kind_k(&c, SC_PIN), 0.839, 0);
	NEAR(sc_kind_k(&c, SC_DOCK), 0.839, 0);
	NEAR(sc_kind_k(&c, SC_KEYBOARD), 0.839, 0);
	// The curve of 3.4
	for (int i = 0; i <= 20; i++) {
		NEAR(sc_ease(i / 20.0), bezier(i / 20.0), 1e-4);
	}
	OK(sc_ease(-1) == 0 && sc_ease(0) == 0 && sc_ease(1) == 1 && sc_ease(7) == 1);
	// Directions
	double p[3], q[4];
	const double o[3] = {1, 2, 3}, left_up[3] = {1 - 2 * cos(rad(30)), 2 + 1, 3};
	sc_direction(o, 90, 30, 2, p);
	NEAR3(p, left_up, 1e-9);
	for (int yaw = -170; yaw < 180; yaw += 34) {
		for (int pitch = -80; pitch <= 80; pitch += 20) {
			turned(yaw, pitch, q);
			NEAR(sc_yaw_deg(q), yaw, 1e-9);
			NEAR(sc_pitch_deg(q), pitch, 1e-6);
		}
	}
	turned(35, 90, q); // straight up there is no direction to look in, but the head has still turned
	NEAR(sc_yaw_deg(q), 35, 1e-6);
	// The neck is 8 cm below and 8 cm behind; when the head looks straight down, "below" is behind it and "behind" above
	struct sc_pose h = {.p = {0, 1.6, 0}};
	turned(0, 0, h.q);
	sc_neck(&h, p);
	NEAR3(p, ((const double[3]){0, 1.52, 0.08}), 1e-12);
	turned(0, -90, h.q);
	sc_neck(&h, p);
	NEAR3(p, ((const double[3]){0, 1.68, 0.08}), 1e-12);
}

static void
test_poses(void)
{
	struct sc_pose a = {.p = {1, 2, 3}}, b = {.p = {-0.5, 0.25, 4}}, ab, i;
	turned(40, 10, a.q);
	turned(-25, 70, b.q);
	const double v[3] = {0.3, -0.7, 1.1};
	double w1[3], w2[3], r[3];
	// A point through both frames one after the other, and through the product.
	rotate(b.q, v, w1);
	for (int k = 0; k < 3; k++) {
		w1[k] += b.p[k];
	}
	rotate(a.q, w1, w1);
	for (int k = 0; k < 3; k++) {
		w1[k] += a.p[k];
	}
	sc_pose_mul(&a, &b, &ab);
	rotate(ab.q, v, w2);
	for (int k = 0; k < 3; k++) {
		w2[k] += ab.p[k];
	}
	NEAR3(w2, w1, 1e-12);
	sc_pose_inv(&a, &i);
	sc_pose_mul(&i, &a, &ab);
	NEAR3(ab.p, ((const double[3]){0, 0, 0}), 1e-12);
	NEAR(fabs(ab.q[3]), 1, 1e-12);
	sc_qrot(a.q, v, r);
	rotate(a.q, v, w1);
	NEAR3(r, w1, 1e-12);
	double zero[4] = {1e-12, 0, 0, 0}, big[4] = {0, 3, 0, 4};
	sc_qnorm(zero);
	OK(zero[3] == 1 && zero[0] == 0);
	sc_qnorm(big);
	NEAR(big[1], 0.6, 1e-12);
	NEAR(big[3], 0.8, 1e-12);
	sc_pose_mul(&a, &b, &ab);
	sc_pose_mul(&a, &b, &a); // the result may be one of the arguments
	NEAR3(a.p, ab.p, 0);
}

static void
test_facing(void)
{
	// 2.3: elevation, tilt of a window, tilt of a panel. By hand: 20 x 5 / 15, 25 x 10 / 15, -15 x 5 / 20 ...
	static const double t[][3] = {{0, 0, 0}, {14.9, 0, 14.9}, {13.9, 0, 0}, {15.1, 0.1 * 15.1 / 15, 15.1}, {20, 20.0 / 3, 20},
	                              {25, 50.0 / 3, 25}, {29.99, 29.97, 29.99}, {30.5, 30.5, 30.5}, {60, 60, 60}, {-9.9, 0, 0},
	                              {-10.1, -10.1 * 0.1 / 20, -10.1}, {-15, -3.75, -15}, {-20, -10, -20}, {-25, -18.75, -25},
	                              {-30.5, -30.5, -30.5}, {-75, -75, -75}};
	const double o[3] = {0.5, 1.4, -2};
	for (int i = 0; i < COUNT(t); i++) {
		for (int yaw = -150; yaw <= 150; yaw += 75) {
			struct sc_pose pose;
			direction(yaw, t[i][0], pose.p);
			for (int k = 0; k < 3; k++) {
				pose.p[k] = o[k] + 2.2 * pose.p[k];
			}
			sc_facing(o, pose.p, false, pose.q);
			FACES(&pose, yaw, t[i][1]);
			sc_facing(o, pose.p, true, pose.q);
			FACES(&pose, yaw, t[i][2]);
		}
	}
}

static void
test_ray(void)
{
	// A rectangle of 200 x 100 dp, 1 cm per dp, turned by 90 degrees to the left: it faces +X, its right side is at -Z.
	struct sc_pose pose = {.p = {-3, 1, 0}};
	turned(90, 0, pose.q);
	double x, y;
	const double o[3] = {0, 1, 0}, d[3] = {-1, 0, 0}, behind[3] = {-5, 1, 0}, back[3] = {1, 0, 0}, along[3] = {0, 0, 1};
	NEAR(sc_ray(o, d, &pose, 0.01, 200, 100, &x, &y), 3, 1e-9);
	NEAR(x, 100, 1e-9);
	NEAR(y, 50, 1e-9);
	const double o2[3] = {0, 1.2, -0.3};
	NEAR(sc_ray(o2, d, &pose, 0.01, 200, 100, &x, &y), 3, 1e-9);
	NEAR(x, 130, 1e-9);
	NEAR(y, 30, 1e-9);
	OK(sc_ray(behind, back, &pose, 0.01, 200, 100, &x, &y) == -1); // from behind
	OK(sc_ray(o, back, &pose, 0.01, 200, 100, &x, &y) == -1);      // away from it
	OK(sc_ray(behind, d, &pose, 0.01, 200, 100, &x, &y) == -1);    // it is behind the ray
	OK(sc_ray(o, along, &pose, 0.01, 200, 100, &x, &y) == -1);     // beside it
}

static void
test_view(void)
{
	// 3.1: 40 degrees to each side, 30 up and down, in the frame of the head, and from the front.
	struct sc_pose h = {.p = {1, 1.6, 2}}, n;
	static const double t[][3] = {{0, 0, 1}, {39.9, 0, 1}, {40.1, 0, 0}, {-39.9, 0, 1}, {-40.1, 0, 0},
	                              {0, 29.9, 1}, {0, 30.1, 0}, {0, -29.9, 1}, {0, -30.1, 0}, {180, 0, 0}};
	for (int i = 0; i < COUNT(t); i++) {
		for (int yaw = -90; yaw <= 90; yaw += 45) {
			const double ahead[3] = {-sin(rad(t[i][0])) * cos(rad(t[i][1])), sin(rad(t[i][1])), -cos(rad(t[i][0])) * cos(rad(t[i][1]))};
			turned(yaw, 0, h.q);
			rotate(h.q, ahead, n.p);
			for (int k = 0; k < 3; k++) {
				n.p[k] = h.p[k] + 1.5 * n.p[k];
			}
			turned(yaw + t[i][0], 0, n.q);
			OK(sc_in_view(&h, &n) == (t[i][2] > 0));
			turned(yaw + t[i][0] + 180, 0, n.q);
			OK(!sc_in_view(&h, &n)); // seen from behind
		}
	}
	// Right in front of the nose.
	turned(0, 0, h.q);
	n = (struct sc_pose){.p = {1, 1.6, 1.9}, .q = {0, 0, 0, 1}};
	OK(sc_in_view(&h, &n));
	// A head that looks down sees what is below it.
	turned(0, -40, h.q);
	direction(0, -65, n.p);
	for (int k = 0; k < 3; k++) {
		n.p[k] = h.p[k] + 1.5 * n.p[k];
	}
	turned(0, -65, n.q);
	OK(sc_in_view(&h, &n));
}

static void
test_defaults(void)
{
	start(0);
	OK(c.cfg.pointing == SC_POINT_EYES && c.cfg.palm);
	NEAR(c.cfg.gaze_s, 0.2, 0);
	NEAR(c.cfg.pinch_close_m, 0.015, 0);
	NEAR(c.cfg.pinch_open_m, 0.030, 0);
	NEAR(c.cfg.window_k, 0.839, 0);
	OK(c.cfg.min_w == 320 && c.cfg.min_h == 180 && c.cfg.max_w == 2048 && c.cfg.max_h == 1536);
	OK(c.focus == -1 && c.only == -1 && c.hover_node == -1 && !c.press.active && c.immersion == 0 && !c.room);
	struct sc_draw d[4];
	OK(sc_draw_list(&c, d, 4) == 0);
	struct sc_event e;
	OK(!sc_event_next(&c, &e));
}

static void
test_nodes(void)
{
	start(0);
	int a = sc_node_add(&c, "a", SC_WINDOW);
	OK(a >= 0 && sc_node_find(&c, "a") == a && sc_node_kind(&c, SC_WINDOW) == a);
	OK(sc_node_add(&c, "a", SC_DOCK) == -1);                                   // exists
	OK(sc_node_add(&c, "", SC_DOCK) == -1 && sc_node_add(&c, NULL, SC_DOCK) == -1);
	OK(sc_node_add(&c, "x", SC_KINDS) == -1 && sc_node_add(&c, "x", (enum sc_kind)-1) == -1);
	OK(sc_node_add(&c, "1234567890123456789012345678901", SC_DOCK) >= 0);      // 31 characters fit
	OK(sc_node_add(&c, "12345678901234567890123456789012", SC_DOCK) == -1);
	OK(sc_node_add(&c, "palm", SC_PALM) >= 0 && sc_node_add(&c, "palm2", SC_PALM) == -1); // there is only one of these
	OK(sc_node_add(&c, "corner", SC_CORNER) >= 0 && sc_node_add(&c, "corner2", SC_CORNER) == -1);
	OK(sc_node_add(&c, "cursor", SC_CURSOR) >= 0 && sc_node_add(&c, "cursor2", SC_CURSOR) == -1);
	OK(sc_node_find(&c, "nothing") == -1 && sc_node_find(&c, NULL) == -1 && sc_node_kind(&c, SC_TOAST) == -1);
	int n = 5;
	char id[16];
	for (int i = 0; i < 100; i++) {
		snprintf(id, sizeof(id), "n%d", i);
		n += sc_node_add(&c, id, SC_MENU) >= 0;
	}
	OK(n == SC_MAX_NODES && sc_node_add(&c, "one more", SC_MENU) == -1);
	OK(!sc_node_regions(&c, a, NULL, 0)); // windows have none
	sc_node_remove(&c, a);
	OK(sc_node_find(&c, "a") == -1 && sc_node_add(&c, "b", SC_TOAST) == a); // its place is free again
	OK(!c.nodes[a].wanted && !c.nodes[a].placed && c.nodes[a].nregions == 0);
	// Regions
	static struct sc_region r[SC_MAX_REGIONS + 1];
	OK(sc_node_regions(&c, a, r, SC_MAX_REGIONS) && c.nodes[a].nregions == SC_MAX_REGIONS);
	OK(!sc_node_regions(&c, a, r, SC_MAX_REGIONS + 1) && c.nodes[a].nregions == SC_MAX_REGIONS);
	OK(sc_node_regions(&c, a, NULL, 0) && c.nodes[a].nregions == 0);
	OK(!sc_node_regions(&c, a, r, -1) && !sc_node_regions(&c, -1, r, 0) && !sc_node_regions(&c, SC_MAX_NODES, r, 0));
	for (int i = 0; i < 6; i++) {
		struct sc_region bad = {"x", SC_R_BUTTON, 0, 0, 10, 10};
		*(i == 0 ? &bad.x : i == 1 ? &bad.y : i == 2 ? &bad.w : &bad.h) = i < 4 ? NAN : 10;
		bad.kind = i == 4 ? SC_R_KINDS : i == 5 ? (enum sc_region_kind)-1 : SC_R_BUTTON;
		OK(!sc_node_regions(&c, a, &bad, 1) && c.nodes[a].nregions == 0);
	}
	memset(r[0].name, 'x', sizeof(r[0].name)); // a name without an end gets one
	OK(sc_node_regions(&c, a, r, 1) && strlen(c.nodes[a].regions[0].name) == SC_NAME - 1);
	// Nothing happens for nodes that do not exist.
	sc_node_remove(&c, -1);
	sc_node_remove(&c, SC_MAX_NODES);
	sc_node_size(&c, -1, 1, 1);
	sc_show(&c, -1, -1);
	sc_hide(&c, 99);
	sc_window_place(&c, -1, -1);
	sc_window_raise(&c, -1, -1);
	sc_window_min(&c, 1000, true);
	sc_window_lock(&c, -5, true);
	sc_window_only(&c, 1000);
	sc_node_attach(&c, -1, -1, 0, 0, SC_BELOW, 0);
	sc_node_size(&c, a, 10, 20);
	sc_node_size(&c, a, NAN, 20);
	sc_node_size(&c, a, -1, 0);
	sc_node_size(&c, a, 0, 20);
	sc_node_size(&c, a, 10, 0);
	sc_node_size(&c, a, 1e6, 20);
	sc_node_size(&c, a, 10, 1e6);
	OK(c.nodes[a].w_dp == 10 && c.nodes[a].h_dp == 20);
	// Some come and go with what the user does, others by their own functions.
	int w = sc_node_find(&c, "corner");
	sc_show(&c, w, -1);
	sc_show(&c, sc_node_find(&c, "cursor"), -1);
	sc_show(&c, sc_node_find(&c, "palm"), -1);
	OK(!c.nodes[w].wanted && !c.nodes[sc_node_find(&c, "cursor")].wanted && !c.nodes[sc_node_find(&c, "palm")].wanted);
	sc_node_remove(&c, w);
	w = sc_node_add(&c, "w", SC_WINDOW);
	sc_show(&c, w, -1);
	OK(!c.nodes[w].wanted);
	scene(true);
	DO(sc_hide(&c, win));
	OK(c.nodes[win].visible && nev == 0);
	OK(c.ev_lost == 0);
}

/*
 * Windows (3.1).
 */

static void
test_new_window(void)
{
	scene(false);
	int w = add_window("w");
	frames(1);
	OK(!c.nodes[w].visible && nev == 0); // it has no picture yet
	head(0.3, 1.5, 0.2, 30, -12);
	frames(1);
	DO(sc_window_place(&c, w, -1));
	// Straight ahead with the pitch of the head; -12 degrees give a tilt of -12 x 2 / 20.
	STANDS(w, 30, -12, 1.75, -1.2);
	NEAR(c.nodes[w].mpdp, law(1.75, 0.839), 1e-12);
	NEAR(c.nodes[w].law, law(1.75, 0.839), 1e-12);
	OK(shown(w, true, SC_WHY_ASKED) && shown(bar_of(w), true, SC_WHY_PARENT));
	OK(count(SC_EV_FOCUS) == 1 && event(SC_EV_FOCUS, 0)->node == w && c.focus == w);
	struct sc_draw d[SC_MAX_NODES];
	OK(sc_draw_list(&c, d, SC_MAX_NODES) == 3 && d[0].node == w && d[1].node == bar_of(w) && d[2].node == dock);
	NEAR(d[0].w_m, 1280 * 0.00143027414, 1e-6);
	NEAR(d[0].h_m, 800 * 0.00143027414, 1e-6);
	// It stays where it is when the user goes on.
	struct sc_pose was = c.nodes[w].pose;
	head(0.5, 1.5, 0.2, 10, 5);
	frames(20);
	NEAR3(c.nodes[w].pose.p, was.p, 0);
}

static void
test_row(void)
{
	scene(true);
	NEAR(dist(in.head.p, c.nodes[win].pose.p), 1.75, 1e-9);
	int a = add_window("a"), b = add_window("b"), d = add_window("d"), e = add_window("e"), f = add_window("f");
	DO(sc_window_place(&c, a, -1));
	STANDS(a, 0, 0, 1.685, 0); // 0.45 + 1.30 x 0.95
	DO(sc_window_place(&c, b, -1));
	STANDS(b, 0, 0, 1.62325, 0); // 0.45 + 1.30 x 0.9025
	NEAR(c.nodes[b].mpdp, law(1.62325, 0.839), 1e-12);
	// A gap is not filled: the next place is after the last one that is still visible.
	DO(sc_window_min(&c, a, true));
	DO(sc_window_place(&c, d, -1));
	STANDS(d, 0, 0, 0.45 + 1.30 * 0.857375, 0);
	DO(sc_node_remove(&c, d));
	DO(sc_window_min(&c, b, true));
	DO(sc_window_place(&c, e, -1));
	STANDS(e, 0, 0, 1.685, 0);
	// Nothing visible is left: the row begins again.
	DO(sc_window_min(&c, e, true));
	DO(sc_window_min(&c, win, true));
	DO(sc_window_place(&c, f, -1));
	STANDS(f, 0, 0, 1.75, 0);
	// Whatever is put somewhere from outside, or beside another window, is not in the row any more.
	struct sc_pose pose = c.nodes[f].pose;
	DO(sc_window_set(&c, f, &pose, 1));
	DO(sc_window_raise(&c, a, -1));
	DO(sc_window_place(&c, b, -1));
	STANDS(b, 0, 0, 1.62325, 0); // after a, which has the place at 1.685 m
	DO(sc_window_place(&c, a, f));
	DO(sc_window_min(&c, b, true));
	DO(sc_window_place(&c, e, -1));
	STANDS(e, 0, 0, 0.45 + 1.30 * 0.81450625, 0); // the first of a row, but a stands there: one step in front of it
}

static void
test_new_row(void)
{
	static const struct {
		double x, yaw;
		bool same;
		double a, b; // 15.1 degrees aside the first window would still hide the middle of a
	} t[] = {{0, 14.9, true, 1.685, 1.62325},     {0, 15.1, false, 1.685, 1.62325}, {0, -14.9, true, 1.685, 1.62325},
	         {0.49, 0, true, 1.685, 1.62325},     {0.51, 0, false, 1.75, 1.685},    {-0.2, -16, false, 1.75, 1.685}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		int a = add_window("a"), b = add_window("b");
		head(t[i].x, 1.6, 0, t[i].yaw, 0);
		frames(1);
		DO(sc_window_place(&c, a, -1));
		STANDS(a, t[i].yaw, 0, t[i].a, 0);
		OK(c.nodes[win].row == (t[i].same ? 0 : -1));
		DO(sc_window_place(&c, b, -1));
		STANDS(b, t[i].yaw, 0, t[i].b, 0);
	}
}

static void
test_window_from(void)
{
	scene(false);
	int a = add_window("a"), b = add_window("b"), d = add_window("d");
	// From the dock: 30 degrees above it, also when the head looks somewhere else.
	head(0, 1.6, 0, 25, -20);
	frames(1);
	DO(sc_window_place(&c, a, dock));
	STANDS(a, 0, -1, 1.75, 0);
	// From the menu of an item of the dock: the same.
	int m = menu_on(dock, 154, 0, SC_ABOVE);
	DO(sc_window_place(&c, b, m));
	STANDS(b, 0, -1, 1.685, 0);
	// From a window, its bar, or the menu on its bar: in front of it, turned like it, and not in the row.
	head(0.4, 1.7, 0.1, 25, 3);
	frames(1);
	double v[3], want[3], far = dist(in.head.p, c.nodes[b].pose.p);
	for (int i = 0; i < 3; i++) {
		v[i] = (c.nodes[b].pose.p[i] - in.head.p[i]) / far;
	}
	for (int i = 0; i < 3; i++) {
		want[i] = in.head.p[i] + v[i] * (0.45 + (far - 0.45) * 0.95);
	}
	menu_on(bar_of(b), 150, 80, SC_BELOW);
	const int from[] = {b, bar_of(b), m};
	for (int i = 0; i < 3; i++) {
		DO(sc_window_place(&c, d, from[i]));
		NEAR3(c.nodes[d].pose.p, want, 1e-9);
		OK(!memcmp(c.nodes[d].pose.q, c.nodes[b].pose.q, sizeof(double) * 4));
		OK(c.nodes[d].row == -1 && c.nodes[b].row == 1);
		NEAR(c.nodes[d].mpdp, law(0.45 + (far - 0.45) * 0.95, 0.839), 1e-12);
	}
	// Somebody stands right in front of a window: the new one still comes up before it.
	head(c.nodes[b].pose.p[0], c.nodes[b].pose.p[1], c.nodes[b].pose.p[2] + 0.3, 0, 0);
	frames(1);
	DO(sc_window_place(&c, d, b));
	NEAR(dist(in.head.p, c.nodes[d].pose.p), 0.285, 1e-9);
	// Up to 0.45 m the distance is that of any other window, 0.45 + 0.02 x 0.95.
	head(c.nodes[b].pose.p[0], c.nodes[b].pose.p[1], c.nodes[b].pose.p[2] + 0.47, 0, 0);
	frames(1);
	DO(sc_window_place(&c, d, b));
	NEAR(dist(in.head.p, c.nodes[d].pose.p), 0.469, 1e-9);
	// It is drawn in front of the other one, although that is only 1 mm away and it was 1 cm behind it a moment ago.
	head(c.nodes[b].pose.p[0], c.nodes[b].pose.p[1], c.nodes[b].pose.p[2] + 0.47, 0, 0);
	struct sc_pose pose = c.nodes[b].pose;
	pose.p[2] -= 0.01;
	DO(sc_window_set(&c, d, &pose, 1));
	frames(1);
	OK(drawn_before(d, b));
	DO(sc_window_place(&c, d, b));
	frames(1);
	OK(drawn_before(b, d));
	// Its own bar says nothing about where a window belongs.
	head(0, 1.6, 0, -60, 0);
	frames(1);
	DO(sc_window_place(&c, a, bar_of(a)));
	STANDS(a, -60, 0, 1.75, 0);
}

static void
test_window_from_panel(void)
{
	scene(false);
	int a = add_window("a");
	head(0, 1.6, 0, 20, 0);
	frames(1);
	DO(sc_show(&c, library, -1));
	head(0, 1.6, 0, 0, 10);
	frames(1);
	clear();
	DO(sc_window_place(&c, a, library));
	STANDS(a, 20, -2, 1.75, 0);
	OK(shown(library, false, SC_WHY_WINDOW)); // it goes away for the window
	// Somebody has walked right into the panel: there is no direction then but the one of the head.
	const double *p = c.nodes[library].pose.p;
	head(p[0], p[1], p[2], -100, 0);
	frames(1);
	DO(sc_window_place(&c, a, library));
	STANDS(a, -100, 0, 1.75, 0);
}

static void
test_dock_above(void)
{
	scene(false);
	int a = add_window("a");
	c.nodes[dock].upper = true; // as if it had been put up there
	DO(sc_hide(&c, dock));
	DO(sc_show(&c, dock, -1));
	STANDS(dock, 0, 25, 1.765, 25);
	DO(sc_window_place(&c, a, dock));
	STANDS(a, 0, -5, 1.75, 0); // 30 degrees below it
	DO(sc_show(&c, control, dock));
	STANDS(control, 0, -5, 1.5, 0);
	// Not beyond the zenith when the user lies on the back.
	head(0, 1.6, 0, 0, 70);
	frames(1);
	DO(sc_hide(&c, dock));
	DO(sc_show(&c, dock, -1));
	STANDS(dock, 0, 85, 1.765, 85);
}

static void set_window(int window, double yaw, double elev, double d);
static double elevation_of(int node);

static void
test_raise(void)
{
	static const struct {
		double yaw, pitch;
		bool stays;
	} t[] = {{39.5, 0, true}, {40.5, 0, false}, {-39.5, 0, true}, {0, 29.5, true}, {0, 30.5, false}, {0, -30.5, false}, {170, 0, false}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		int other = add_window("other");
		struct sc_pose aside = {.p = {1.5, 1.6, 0}, .q = {0, -sqrt(0.5), 0, sqrt(0.5)}}; // to the right, in front of nothing
		DO(sc_window_set(&c, other, &aside, 1));
		OK(c.focus == other);
		struct sc_pose was = c.nodes[win].pose;
		head(0, 1.6, 0, t[i].yaw, t[i].pitch);
		frames(1);
		clear();
		DO(sc_window_raise(&c, win, -1));
		OK(count(SC_EV_FOCUS) == 1 && c.focus == win && count(SC_EV_SHOWN) == 0);
		if (t[i].stays) {
			NEAR3(c.nodes[win].pose.p, was.p, 0);
		} else {
			// Like a new one: 40 degrees or 30 degrees away the row is another one.
			double tilt = t[i].pitch == 30.5 || t[i].pitch == -30.5 ? t[i].pitch : 0;
			STANDS(win, t[i].yaw, t[i].pitch, 1.75, tilt);
		}
	}
	// A minimised window comes back to its place.
	scene(true);
	struct sc_pose was = c.nodes[win].pose;
	DO(sc_window_min(&c, win, true));
	OK(shown(win, false, SC_WHY_ASKED) && shown(bar, false, SC_WHY_PARENT) && c.focus == -1 && c.nodes[win].min);
	clear();
	DO(sc_window_min(&c, win, false));
	OK(shown(win, true, SC_WHY_ASKED) && shown(bar, true, SC_WHY_PARENT) && c.focus == win && !c.nodes[win].min);
	NEAR3(c.nodes[win].pose.p, was.p, 0);
	// Placed anew it comes back as well.
	DO(sc_window_min(&c, win, true));
	DO(sc_window_place(&c, win, -1));
	OK(c.nodes[win].visible && !c.nodes[win].min);
	// One that has no picture yet does not come up.
	int a = add_window("a");
	clear();
	DO(sc_window_raise(&c, a, -1));
	DO(sc_window_min(&c, a, false));
	OK(nev == 0);
	// Out of view it comes to where the user has asked for it, as a new one does.
	scene(true);
	set_window(win, -60, 0, 1.75);
	head(0, 1.6, 0, 60, -20);
	frames(1);
	DO(sc_window_raise(&c, win, dock));
	STANDS(win, 0, -1, 1.75, 0);
	// So does one that is fixed (3.2), and it is fixed there from then on.
	scene(true);
	DO(sc_window_lock(&c, win, true));
	head(0, 1.6, 0, 100, 0);
	frames(1);
	clear();
	DO(sc_window_raise(&c, win, -1));
	STANDS(win, 100, 0, 1.75, 0);
	OK(c.nodes[win].locked && count(SC_EV_LOCKED) == 0);
	head(0, 1.6, 0, 160, 0);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	NEAR3(c.nodes[win].pose.p, ((const double[3]){-1.75 * sin(rad(100)), 1.6, -1.75 * cos(rad(100))}), 1e-9);
}

// The head is bent down to the dock when a window is called from there. What is in view when it looks up again stays (3.1).
static void
test_called_from_dock(void)
{
	static const double at[][2] = {{0, 0}, {0, 20}, {25, 4}, {-38, 0}};
	for (int i = 0; i < COUNT(at); i++) {
		scene(true);
		set_window(win, at[i][0], at[i][1], 1.2);
		struct sc_pose was = c.nodes[win].pose;
		head(0, 1.6, 0, 0, -32);
		frames(1);
		DO(sc_window_raise(&c, win, dock));
		NEAR3(c.nodes[win].pose.p, was.p, 0);
		DO(sc_window_raise(&c, win, -1)); // from somewhere else it has to be in view now
		STANDS(win, 0, -32, 1.75, -32);
	}
	// Two that are called in turn change their distances, and none comes nearer every time.
	scene(true);
	int a = add_window("a");
	DO(sc_window_place(&c, a, -1));
	head(0, 1.6, 0, 0, -32);
	frames(1);
	for (int i = 0; i < 10; i++) {
		DO(sc_window_raise(&c, i & 1 ? a : win, dock));
		STANDS(i & 1 ? a : win, 0, 0, 1.685, 0);
		STANDS(i & 1 ? win : a, 0, 0, 1.75, 0);
	}
}

// Whatever stands nearer already does not hide a window that comes up (3.1).
static void
test_new_in_front(void)
{
	// One was opened aside meanwhile, and the row begins again: the two in front of the user are still there.
	scene(true);
	int a = add_window("a"), b = add_window("b"), d = add_window("d");
	DO(sc_window_place(&c, a, -1));
	head(0, 1.6, 0, 60, 0);
	frames(1);
	DO(sc_window_place(&c, b, -1));
	STANDS(b, 60, 0, 1.75, 0);
	head(0, 1.6, 0, 0, 0);
	frames(1);
	DO(sc_window_place(&c, d, -1));
	STANDS(d, 0, 0, 1.62325, 0);
	// One that is out of view when it is called is placed again and then changes its distance with the one in front.
	DO(sc_window_raise(&c, b, dock));
	STANDS(b, 0, -1, 1.62325, 0);
	STANDS(d, 0, 0, 1.685, 0);
	OK(c.focus == b && drawn_before(d, b));
	// So none comes nearer every time, however often the user takes the one at the back along and brings it back.
	scene(true);
	a = add_window("a");
	DO(sc_window_place(&c, a, -1));
	for (int i = 0; i < 20; i++) {
		int back = i & 1 ? a : win;
		for (int k = 0; k < 2; k++) {
			head(0, 1.6, 0, k ? 0 : 60, 0);
			frames(1);
			DO(sc_window_raise(&c, back, -1));
		}
		STANDS(back, 0, 0, 1.685, 0);
		STANDS(i & 1 ? win : a, 0, 0, 1.75, 0);
	}
	// The user has pulled one near.
	scene(true);
	a = add_window("a");
	set_window(win, 0, 0, 1);
	DO(sc_window_place(&c, a, -1));
	STANDS(a, 0, 0, 0.45 + 0.55 * 0.95, 0);
	// The one with the focus is out of view after a reset, and has to be placed as well.
	scene(true);
	a = add_window("a");
	set_window(a, 0, 0, 1);
	set_window(win, 45, 0, 1.75);
	look(win, 640, 400);
	click();
	OK(c.focus == win);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(win, 0, 0, 0.45 + 0.55 * 0.95, 0);
}

static double
elevation_of(int node)
{
	const double *p = c.nodes[node].pose.p;
	return deg(atan2(p[1] - in.head.p[1], hypot(p[0] - in.head.p[0], p[2] - in.head.p[2])));
}

// The user lies on the back: the dock is above the horizon, but below the line of sight. What is opened from it comes up over
// it all the same, whether the head has been turned to it for that or only the eyes; and the keyboard is under the window.
static void
test_lying(void)
{
	static const double up[] = {21, 25, 38, 45, 60, 85};
	for (int i = 0; i < COUNT(up); i++) {
		for (int k = 0; k < 4; k++) {
			scene(false);
			int a = add_window("a"), keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
			head(0, 1.6, 0, 0, up[i]);
			frames(1);
			DO(sc_recenter(&c, SC_BY_PROGRAM));
			NEAR(elevation_of(dock), up[i] - 37, 1e-6);
			DO(sc_show(&c, keyboard, -1));
			NEAR(elevation_of(keyboard), up[i] - 30, 1e-6);
			head(0, 1.6, 0, 0, k == 3 ? up[i] : up[i] - 37 + 3 * (k - 1)); // looks at the dock, from its lower to its upper edge
			frames(1);
			DO(sc_window_place(&c, a, dock));
			NEAR(elevation_of(a), up[i] - 7, 1e-6);
			struct sc_pose was = c.nodes[a].pose;
			DO(sc_window_raise(&c, a, dock));
			NEAR3(c.nodes[a].pose.p, was.p, 0);
			head(0, 1.6, 0, 0, up[i]);
			frames(1);
			OK(sc_in_view(&in.head, &c.nodes[a].pose));
			DO(sc_hide(&c, keyboard));
			DO(sc_show(&c, keyboard, -1));
			double under = elevation_of(a) - elevation_of(keyboard);
			OK(under > 33 && under < 38); // under its bar
			set_window(a, 0, up[i] - 20, 1.75); // 1 m wide, lower than the head points: the keyboard still does not cover it
			DO(sc_hide(&c, keyboard));
			DO(sc_show(&c, keyboard, -1));
			under = elevation_of(a) - elevation_of(keyboard);
			OK(under > 26.5 && under < 30);
			head(0, 1.6, 0, 0, k == 3 ? up[i] : up[i] - 37 + 3 * (k - 1));
			frames(1);
			DO(sc_show(&c, library, dock));
			NEAR(elevation_of(library), up[i] - 7, 1e-6);
		}
	}
}

// Three windows that were opened one after the other: at 1.75, 1.685 and 1.62325 m, right behind each other.
static void
one_behind_the_other(int *a, int *b)
{
	scene(true);
	*a = add_window("a");
	*b = add_window("b");
	DO(sc_window_place(&c, *a, -1));
	DO(sc_window_place(&c, *b, -1));
	clear();
}

static void
test_hidden_window(void)
{
	int a, b;
	one_behind_the_other(&a, &b);
	// The one at the back changes its distance with the one in front, the third one stays.
	DO(sc_window_raise(&c, win, dock));
	STANDS(win, 0, 0, 1.62325, 0);
	STANDS(a, 0, 0, 1.685, 0);
	STANDS(b, 0, 0, 1.75, 0);
	NEAR(c.nodes[win].mpdp, law(1.62325, 0.839), 1e-12);
	NEAR(c.nodes[win].law, law(1.62325, 0.839), 1e-12);
	NEAR(c.nodes[b].mpdp, law(1.75, 0.839), 1e-12);
	OK(c.focus == win && drawn_before(b, a) && drawn_before(a, win) && count(SC_EV_SHOWN) == 0);
	// However often that is done, none comes nearer, and the next window has its place in front of all.
	const int turn[] = {b, a, win, b, win, a, b, a, b, win, a, b};
	for (int i = 0; i < COUNT(turn); i++) {
		DO(sc_window_raise(&c, turn[i], -1));
		STANDS(turn[i], 0, 0, 1.62325, 0);
		OK(c.focus == turn[i]);
		NEAR(dist(in.head.p, c.nodes[win].pose.p) + dist(in.head.p, c.nodes[a].pose.p) + dist(in.head.p, c.nodes[b].pose.p),
		     1.75 + 1.685 + 1.62325, 1e-9);
	}
	int d = add_window("d");
	DO(sc_window_place(&c, d, -1));
	STANDS(d, 0, 0, 0.45 + 1.30 * 0.857375, 0);
	// A minimised one that comes back behind another one, and one that gets the focus view.
	one_behind_the_other(&a, &b);
	DO(sc_window_min(&c, a, true));
	DO(sc_window_min(&c, a, false));
	STANDS(a, 0, 0, 1.62325, 0);
	STANDS(b, 0, 0, 1.685, 0);
	// They keep their directions and the size the user has given them. The one in front is 10 degrees to the left.
	scene(true);
	a = add_window("a");
	double p[3], m = law(1.2, 0.839);
	direction(10, 0, p);
	struct sc_pose left = {.p = {1.2 * p[0], 1.6, 1.2 * p[2]}};
	turned(10, 0, left.q);
	DO(sc_window_set(&c, a, &left, 1280 * m * 1.5));
	DO(sc_window_raise(&c, win, -1));
	STANDS(win, 0, 0, 1.2, 0);
	STANDS(a, 10, 0, 1.75, 0);
	NEAR(c.nodes[a].mpdp, 1.5 * law(1.75, 0.839), 1e-12);
	// What does not hide the middle does not matter: the same window 40 degrees to the left, or behind.
	for (int i = 0; i < 2; i++) {
		scene(true);
		a = add_window("a");
		direction(i ? 0 : 40, 0, p);
		struct sc_pose at = {.p = {(i ? 2.5 : 1.2) * p[0], 1.6, (i ? 2.5 : 1.2) * p[2]}};
		turned(i ? 0 : 40, 0, at.q);
		DO(sc_window_set(&c, a, &at, 1));
		DO(sc_window_raise(&c, win, -1));
		STANDS(win, 0, 0, 1.75, 0);
		NEAR3(c.nodes[a].pose.p, at.p, 1e-12);
	}
	// What is fixed in the room stays there. Both are: the one that is called comes.
	for (int i = 1; i < 4; i++) {
		scene(true);
		a = add_window("a");
		DO(sc_window_place(&c, a, -1));
		DO(sc_window_lock(&c, win, i & 1));
		DO(sc_window_lock(&c, a, i & 2));
		DO(sc_window_raise(&c, win, -1));
		STANDS(win, 0, 0, i == 1 ? 1.75 : 0.45 + 1.235 * 0.95, 0);
		STANDS(a, 0, 0, i == 1 ? 0.45 + 1.30 / 0.95 : 1.685, 0);
		OK(drawn_before(a, win) && c.nodes[win].locked == (i & 1) && c.nodes[a].locked == !!(i & 2));
	}
	// At the same distance the one shown last hides the other one.
	scene(true);
	a = add_window("a");
	struct sc_pose same = c.nodes[win].pose;
	DO(sc_window_set(&c, a, &same, 1));
	DO(sc_window_raise(&c, win, -1));
	STANDS(win, 0, 0, 1.685, 0);
	STANDS(a, 0, 0, 1.75, 0);
	// Both have been pulled as near as they come. Up to rounding, which is different in every direction, there is no way left.
	for (int i = 0; i < 50; i++) {
		scene(true);
		a = add_window("a");
		head(0, 1.6, 0, 2 * i - 50, 0);
		frames(1);
		set_window(win, 2 * i - 50, 0, 0.45);
		set_window(a, 2 * i - 50, 0, 0.45);
		DO(sc_window_raise(&c, win, -1));
		OK(drawn_before(a, win) && c.focus == win);
		NEAR(dist(c.nodes[win].pose.p, in.head.p), 0.4275, 1e-6);
		DO(sc_window_raise(&c, a, -1));
		OK(drawn_before(win, a));
		NEAR(dist(c.nodes[win].pose.p, in.head.p), 0.45, 1e-6); // they have changed places
		DO(sc_window_lock(&c, win, true));
		DO(sc_window_raise(&c, win, -1));
		OK(drawn_before(a, win));
		NEAR(dist(c.nodes[a].pose.p, in.head.p), 0.45 / 0.95, 1e-6);
	}
	// Somebody holds the one in front: it is put down first.
	one_behind_the_other(&a, &b);
	look_region(bar_of(b), "move");
	pinch(1, true);
	frames(2);
	carry(1, 0.03, 0, 0, 5);
	OK(c.press.is_move);
	DO(sc_window_raise(&c, win, -1));
	OK(!c.press.active && event(SC_EV_WINDOW_MOVE, -1)->phase == SC_END);
	NEAR(dist(in.head.p, c.nodes[win].pose.p), 1.62325, 0.01);
	pinch(1, false);
	frames(2);
	SAYS("down move(begin) move(move) move(end) up");
}

static void
test_focus(void)
{
	scene(true);
	int a = add_window("a"), b = add_window("b");
	DO(sc_window_place(&c, a, -1));
	DO(sc_window_place(&c, b, -1));
	DO(sc_window_raise(&c, win, -1));
	DO(sc_window_raise(&c, a, -1));
	OK(c.focus == a); // used in this order: b, win, a
	clear();
	DO(sc_node_remove(&c, a));
	OK(c.focus == win && count(SC_EV_FOCUS) == 1);
	DO(sc_window_min(&c, win, true));
	OK(c.focus == b);
	DO(sc_window_min(&c, b, true));
	OK(c.focus == -1 && event(SC_EV_FOCUS, -1)->node == -1);
	DO(sc_window_min(&c, win, false));
	OK(c.focus == win);
}

static void
test_window_set(void)
{
	scene(false);
	int a = add_window("a");
	struct sc_pose pose = {.p = {0.4, 1.3, -2}, .q = {0, 0.3, 0, 0.9}};
	DO(sc_show(&c, library, -1));
	clear();
	DO(sc_window_set(&c, a, &pose, 2.0));
	OK(c.nodes[a].visible && c.focus == a && shown(library, false, SC_WHY_WINDOW));
	NEAR3(c.nodes[a].pose.p, pose.p, 0);
	NEAR(c.nodes[a].mpdp, 2.0 / 1280, 1e-12);
	NEAR(c.nodes[a].law, law(sqrt(0.16 + 0.09 + 4), 0.839), 1e-12); // for its bar: the width does not count
	NEAR(c.nodes[a].pose.q[1], 0.3 / sqrt(0.9), 1e-12);
	pose.p[0] = NAN;
	DO(sc_window_set(&c, a, &pose, 2.0));
	pose.p[0] = 0;
	DO(sc_window_set(&c, a, &pose, 0));
	DO(sc_window_set(&c, dock, &pose, 1));
	pose.q[1] = INFINITY;
	DO(sc_window_set(&c, a, &pose, 2.0));
	OK(c.nodes[a].pose.p[0] == 0.4);
	// One that is there already is only moved: no panel closes, the focus stays.
	int b = add_window("b");
	DO(sc_window_place(&c, b, -1));
	DO(sc_show(&c, library, -1));
	clear();
	pose = (struct sc_pose){.p = {-1, 1.3, -2}, .q = {0, 0, 0, 1}};
	DO(sc_window_set(&c, a, &pose, 2.0));
	NEAR3(c.nodes[a].pose.p, pose.p, 0);
	OK(nev == 0 && c.focus == b && c.nodes[library].visible);
}

static void
test_window_k(void)
{
	scene(true);
	struct sc_pose pose = {.p = {1, 1.6, -2}, .q = {0, 0, 0, 1}};
	int a = add_window("a");
	DO(sc_window_set(&c, a, &pose, 1.28)); // 1 mm per dp
	c.cfg.window_k = 0.943;
	frames(1);
	NEAR(c.nodes[win].mpdp, law(1.75, 0.943), 1e-12);
	NEAR(c.nodes[win].law, law(1.75, 0.943), 1e-12);
	NEAR(c.nodes[a].mpdp, 0.001 * 0.839 / 0.943, 1e-12);
	c.cfg.window_k = 1.0;
	frames(1);
	c.cfg.window_k = 0.839;
	frames(5);
	NEAR(c.nodes[win].mpdp, law(1.75, 0.839), 1e-12);
	NEAR(c.nodes[a].mpdp, 0.001, 1e-12);
	c.cfg.window_k = 1.0;
	// The new size counts at once, and only once.
	int b = add_window("b"), g = add_window("g");
	DO(sc_window_place(&c, b, -1));
	NEAR(c.nodes[b].mpdp, law(1.685, 1.0), 1e-12);
	DO(sc_window_set(&c, g, &pose, 1.28));
	frames(1);
	NEAR(c.nodes[g].mpdp, 0.001, 1e-12); // as wide as somebody wants it, whatever the setting was a moment ago
	c.cfg.window_k = 0.839;
	int e = add_window("e");
	DO(sc_window_place(&c, a, -1));
	DO(sc_window_set(&c, e, &pose, 1.28));
	c.cfg.window_k = 1.0;
	int f = add_window("f");
	DO(sc_window_place(&c, f, -1));
	frames(2);
	NEAR(c.nodes[b].mpdp, law(1.685, 1.0), 1e-12);
	NEAR(c.nodes[a].mpdp, law(1.62325, 1.0), 1e-12);
	NEAR(c.nodes[e].mpdp, 0.001 * 0.839, 1e-12);
	NEAR(c.nodes[e].law, law(sqrt(1 + 4), 1.0), 1e-12);
	NEAR(c.nodes[f].mpdp, c.nodes[f].law, 1e-12);
	// The setting does not wait for the next frame: in a replay that stands still there is none.
	sc_set_window_k(&c, 0.839);
	NEAR(c.nodes[b].mpdp, law(1.685, 0.839), 1e-12);
	NEAR(c.nodes[e].mpdp, 0.001, 1e-12);
	frames(2);
	NEAR(c.nodes[b].mpdp, law(1.685, 0.839), 1e-12);
}

/*
 * Panels (3.4 to 3.10).
 */

static void
test_panel_places(void)
{
	// Asked for with a key: at eye level, a little below the horizon, whatever the pitch up to 20 degrees.
	static const double t[][4] = {{0, 0, -2, 0}, {70, 15, -2, 0}, {-120, -35, -2, 0}, {10, 19.9, -2, 0}, {10, 20.1, 18.1, 18.1},
	                              {-30, 50, 48, 48}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(false);
		head(0.2, 1.7, -0.4, t[i][0], t[i][1]);
		frames(1);
		clear();
		DO(sc_show(&c, library, -1));
		STANDS(library, t[i][0], t[i][2], 1.5, t[i][3]);
		NEAR(c.nodes[library].mpdp, law(1.5, 0.79), 1e-12);
		OK(shown(library, true, SC_WHY_ASKED));
	}
	// From the dock: above it ...
	scene(false);
	head(0, 1.6, 0, 25, 0);
	frames(1);
	DO(sc_show(&c, library, dock));
	STANDS(library, 0, -1, 1.5, 0);
	// ... also from the menu of one of its icons ...
	scene(false);
	head(0, 1.6, 0, 25, 0);
	frames(1);
	DO(sc_show(&c, library, menu_on(dock, 154, 0, SC_ABOVE)));
	STANDS(library, 0, -1, 1.5, 0);
	// ... but not from a window, whose bar and menus have nothing to do with where panels are ...
	scene(true);
	head(0, 1.6, 0, 25, 0);
	frames(1);
	DO(sc_show(&c, library, bar));
	STANDS(library, 25, -2, 1.5, 0);
	// ... unless nobody would see it there.
	scene(false);
	head(0, 1.6, 0, 45, 0);
	frames(1);
	DO(sc_show(&c, library, dock));
	STANDS(library, 45, -2, 1.5, 0);
}

static void
test_panel_replaced(void)
{
	scene(false);
	DO(sc_show(&c, library, dock));
	head(0, 1.6, 0, 20, 0);
	frames(1);
	clear();
	DO(sc_show(&c, control, library)); // a button of the library
	STANDS(control, 0, -1, 1.5, 0);
	OK(shown(library, false, SC_WHY_REPLACED) && shown(control, true, SC_WHY_ASKED));
	DO(sc_show(&c, library, -1)); // a key: one is open, so the same place again
	STANDS(library, 0, -1, 1.5, 0);
	DO(sc_hide(&c, library));
	DO(sc_show(&c, control, library)); // the one it was asked for in has just gone
	STANDS(control, 0, -1, 1.5, 0);
	DO(sc_hide(&c, control));
	DO(sc_show(&c, library, control));
	STANDS(library, 0, -1, 1.5, 0);
	// Asked for again: it stays while it is in view.
	head(0.1, 1.6, -0.1, 20, 5);
	frames(1);
	struct sc_pose was = c.nodes[library].pose;
	clear();
	DO(sc_show(&c, library, -1));
	OK(nev == 0);
	NEAR3(c.nodes[library].pose.p, was.p, 0);
	head(0.1, 1.6, -0.1, 60, 0);
	frames(1);
	DO(sc_show(&c, library, -1));
	STANDS(library, 60, -2, 1.5, 0);
	// The direction of an open one that is out of view is not used either.
	head(0.1, 1.6, -0.1, 0, 0);
	frames(1);
	DO(sc_show(&c, control, -1));
	STANDS(control, 0, -2, 1.5, 0);
	OK(!c.nodes[library].visible);
}

static void
test_panel_closes(void)
{
	// When a window is pressed, its bar, or its corner ...
	static const struct {
		const char *what;
		double x, y;
	} t[] = {{"w", 100, 300}, {"bar:w", 150, 52}, {"w", -10, -10}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		frames(1);
		DO(sc_show(&c, control, -1)); // 740 x 520 before 1280 x 800: the window looks out at the sides
		rest(0.6);
		c.nodes[control].w_dp = 300; // and at the bottom
		c.nodes[control].h_dp = 200;
		look(sc_node_find(&c, t[i].what), t[i].x, t[i].y);
		clear();
		pinch(1, true);
		frames(1);
		OK(shown(control, false, SC_WHY_WINDOW));
	}
	// ... when a window is called to the front, but not when one goes away, or when the dock is pressed.
	scene(true);
	int a = add_window("a");
	DO(sc_window_place(&c, a, -1));
	DO(sc_show(&c, library, -1));
	DO(sc_window_min(&c, a, true));
	look_region(dock, "app:0");
	click();
	OK(c.nodes[library].visible && count(SC_EV_CLICK) == 1);
	clear();
	DO(sc_window_raise(&c, win, -1));
	OK(shown(library, false, SC_WHY_WINDOW));
	// Its own button is the business of the shell.
	DO(sc_show(&c, library, -1));
	clear();
	DO(sc_hide(&c, library));
	OK(shown(library, false, SC_WHY_ASKED) && nev == 1);
}

static void
test_panel_away(void)
{
	// The panel stands at 1.5 m, 2 degrees below the eyes, upright. Its plane is 1.49909 m away, its middle 0.05235 m lower.
	static const struct {
		double x, z;
		bool stays;
	} t[] = {{0, 0.80, true}, {0, 0.802, false}, {0, -0.858, true}, {0, -0.861, false}, {0.602, 0, true}, {0.605, 0, false},
	         {-0.602, 0, true}, {-0.605, 0, false}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(false);
		DO(sc_show(&c, library, -1));
		head(t[i].x, 1.6, t[i].z, 0, 0);
		clear();
		frames(1);
		OK(c.nodes[library].visible == t[i].stays);
		OK(t[i].stays || shown(library, false, SC_WHY_AWAY));
	}
	// Turning the head away is not walking away.
	scene(false);
	DO(sc_show(&c, library, -1));
	head(0, 1.6, 0, 170, 0);
	rest(3);
	OK(c.nodes[library].visible);
}

// A window that somebody has put in this direction, facing the head.
static void
set_window(int window, double yaw, double elev, double d)
{
	struct sc_pose pose;
	direction(yaw, elev, pose.p);
	for (int i = 0; i < 3; i++) {
		pose.p[i] = in.head.p[i] + d * pose.p[i];
	}
	turned(yaw, elev, pose.q);
	DO(sc_window_set(&c, window, &pose, 1));
}

// How far a window has stepped back from where it stands, along its normal.
static double
stepped(int window)
{
	const double z[3] = {0, 0, 1};
	struct sc_pose pose;
	double m, n[3];
	sc_node_drawn(&c, window, &pose, &m);
	rotate(c.nodes[window].pose.q, z, n);
	double s = 0;
	for (int i = 0; i < 3; i++) {
		s += (c.nodes[window].pose.p[i] - pose.p[i]) * n[i];
	}
	NEAR(dist(c.nodes[window].pose.p, pose.p), fabs(s), 1e-9);
	return s;
}

static void
test_step_back(void)
{
	scene(true);
	int far = add_window("far"), close = add_window("close"), aside = add_window("aside");
	int before = add_window("before"), behind = add_window("behind"), in44 = add_window("in44"), out46 = add_window("out46");
	int round = add_window("round");
	struct sc_pose pose = {.p = {1.5, 1.6, -2.7}, .q = {0, 0, 0, 1}};
	DO(sc_window_set(&c, far, &pose, 2));
	pose = (struct sc_pose){.p = {0.1, 1.5, -0.9}, .q = {0, 0, 0, 1}};
	DO(sc_window_set(&c, close, &pose, 0.4));
	set_window(aside, 69.44, 0, 0.854);
	set_window(before, 0, -2, 1.449); // 1.499 m after a normal step: still nearer than the panel
	set_window(behind, 0, -2, 1.451); // 1.501 m: behind it
	set_window(in44, 44, -2, 1);
	set_window(out46, 46, -2, 1);
	pose = (struct sc_pose){.p = {-0.2, 1.6, -0.8}, .q = {0, 1, 0, 0}}; // it shows its back: there is no way behind the panel
	DO(sc_window_set(&c, round, &pose, 0.4));
	DO(sc_show(&c, library, -1));
	STANDS(library, 0, -2, 1.5, 0);
	double t0 = now, part = bezier(0.2 / 0.54), d_far = sqrt(1.5 * 1.5 + 2.7 * 2.7);
	NEAR(stepped(win), 0, 1e-9);
	frame_at(t0 + 0.2);
	NEAR(stepped(win), 0.05 * part, 1e-5);                          // 1.5 x 0.01 / 0.45 x 1.3 = 0.0433 is less than 0.05
	NEAR(stepped(far), (1.5 * 0.01 / 0.45) * (d_far - 0.45) * part, 1e-5);
	frame_at(t0 + 0.54);
	NEAR(stepped(win), 0.05, 1e-9);
	NEAR(stepped(far), 0.0879563, 1e-6);
	NEAR(stepped(aside), 0.05, 1e-9); // 69 degrees beside the panel
	NEAR(stepped(before), 1.55 - 1.449, 1e-9);
	NEAR(stepped(round), 0.05, 1e-9);
	NEAR(stepped(behind), 0.05, 1e-9);
	NEAR(stepped(in44), 1.55 - 1, 1e-9);
	NEAR(stepped(out46), 0.05, 1e-9);
	// The one that would stand before the panel goes straight back until it is behind it.
	double m;
	sc_node_drawn(&c, close, &pose, &m);
	NEAR3(pose.p, ((const double[3]){0.1, 1.5, -sqrt(1.55 * 1.55 - 0.1 * 0.1 - 0.1 * 0.1)}), 1e-6);
	rest(1);
	NEAR(stepped(win), 0.05, 1e-9);
	DO(sc_hide(&c, library));
	t0 = now;
	frame_at(t0 + 0.0001);
	double t1 = now; // it sets off here
	NEAR(stepped(win), 0.05, 1e-6);
	frame_at(t1 + 0.1);
	NEAR(stepped(win), 0.05 * (1 - bezier(0.1 / 0.30)), 1e-5);
	frame_at(t1 + 0.30);
	NEAR(stepped(win), 0, 1e-9);
}

// The largest way one of two windows goes from one frame to the next.
static double
hops(int a, int b, double seconds)
{
	double most = 0, end = now + seconds;
	while (now < end) {
		double was_a = stepped(a), was_b = stepped(b);
		frames(1);
		most = fmax(most, fmax(fabs(stepped(a) - was_a), fabs(stepped(b) - was_b)));
	}
	return most;
}

// Whatever opens and closes in a row, the windows never jump.
static void
test_step_back_smooth(void)
{
	scene(false);
	int left = add_window("left"), right = add_window("right");
	set_window(left, 20, 0, 0.9);
	set_window(right, -55, 0, 0.9);
	// The user looks to the right and opens the library there, then the control centre with the dock, which is straight ahead.
	head(0, 1.6, 0, -35, 0);
	rest(0.5);
	DO(sc_show(&c, library, -1));
	STANDS(library, -35, -2, 1.5, 0);
	NEAR(hops(left, right, 0.6), 0.6 * 2.6 / 0.54 * FRAME, 0.02); // the curve is steepest at its beginning: 2.6 times
	NEAR(stepped(left), 0.05, 1e-9);
	NEAR(stepped(right), 0.65, 1e-9);
	DO(sc_show(&c, control, dock));
	STANDS(control, 0, -1, 1.5, 0);
	NEAR(stepped(left), 0.05, 1e-9);
	NEAR(stepped(right), 0.65, 1e-9);
	OK(hops(left, right, 0.6) < 0.05);
	NEAR(stepped(left), 0.65, 1e-9);
	NEAR(stepped(right), 0.05, 1e-9);
	DO(sc_hide(&c, control));
	OK(hops(left, right, 0.15) < 0.09);
	OK(stepped(left) > 0.05 && stepped(left) < 0.6); // on their way back
	DO(sc_show(&c, library, -1));
	OK(hops(left, right, 0.1) < 0.05);
	DO(sc_hide(&c, library)); // and once more before they have arrived
	OK(hops(left, right, 0.1) < 0.09);
	DO(sc_show(&c, library, -1));
	OK(hops(left, right, 0.6) < 0.05);
	NEAR(stepped(right), 0.65, 1e-9);
	// One takes the place of the other and closes before anything has been drawn.
	DO(sc_show(&c, control, dock));
	DO(sc_hide(&c, control));
	OK(hops(left, right, 0.4) < 0.09);
	NEAR(stepped(left), 0, 1e-9);
	NEAR(stepped(right), 0, 1e-9);
	// A window that is put somewhere stands there, whatever is on its way.
	DO(sc_show(&c, library, -1));
	rest(1);
	set_window(right, -40, 0, 1);
	NEAR(stepped(right), 0, 0);
	OK(c.nodes[library].visible && stepped(left) > 0.01);
	DO(sc_window_place(&c, left, -1));
	NEAR(stepped(left), 0, 0);
	frames(1);
	NEAR(stepped(left), 0, 0);
	DO(sc_show(&c, library, -1));
	int fresh = add_window("fresh");
	DO(sc_window_place(&c, fresh, -1));
	NEAR(stepped(fresh), 0, 0);
	frames(1);
	NEAR(stepped(fresh), 0, 0);
	OK(!c.nodes[library].visible);
}

static void
test_nothing_left(void)
{
	// With a dock the last window goes and that is all.
	scene(true);
	DO(sc_window_min(&c, win, true));
	OK(!c.nodes[library].visible);
	// Without one the library comes up, whether the window is minimised or gone.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int a = add_window("a");
		DO(sc_window_place(&c, a, -1));
		DO(sc_hide(&c, dock));
		clear();
		DO(sc_window_min(&c, a, true));
		OK(!c.nodes[library].visible); // there is another one
		if (i == 0) {
			DO(sc_window_min(&c, win, true));
		} else {
			DO(sc_node_remove(&c, win));
		}
		OK(shown(library, true, SC_WHY_EMPTY));
		STANDS(library, 0, -2, 1.5, 0);
	}
	// Not when another panel is open already.
	scene(true);
	DO(sc_hide(&c, dock));
	DO(sc_show(&c, control, -1));
	DO(sc_window_min(&c, win, true));
	OK(!c.nodes[library].visible && c.nodes[control].visible);
	// Nor while there is a window, be it one without a bar, nor when something else goes.
	scene(true);
	int plain = add("plain", SC_WINDOW, 400, 300), toast = add("toast", SC_TOAST, 300, 60);
	DO(sc_window_place(&c, plain, -1));
	DO(sc_hide(&c, dock));
	DO(sc_window_min(&c, win, true));
	OK(!c.nodes[library].visible);
	DO(sc_window_min(&c, plain, true));
	OK(c.nodes[library].visible);
	DO(sc_hide(&c, library));
	DO(sc_show(&c, toast, -1));
	DO(sc_node_remove(&c, toast));
	OK(!c.nodes[library].visible);
}

static void
test_dock(void)
{
	static const double t[][3] = {{0, 0, -31}, {-60, 19.9, -31}, {60, -70, -31}, {15, 20.1, -16.9}, {0, 60, 23}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(false);
		DO(sc_hide(&c, dock));
		head(-0.3, 1.1, 0.4, t[i][0], t[i][1]);
		frames(1);
		DO(sc_show(&c, dock, -1));
		STANDS(dock, t[i][0], t[i][2], 1.765, t[i][2]); // always fully towards the head
		NEAR(c.nodes[dock].mpdp, law(1.765, 0.839), 1e-12);
	}
	// It comes along when a panel is opened with a key and it is not at hand: 40 degrees aside, 1.2 to 2.4 m.
	static const struct {
		double z, yaw;
		bool stays;
	} m[] = {{0, 39, true}, {0, 41, false}, {-0.7, 0, true}, {-0.85, 0, false}, {0.65, 0, true}, {0.75, 0, false}};
	for (int i = 0; i < COUNT(m); i++) {
		scene(false);
		struct sc_pose was = c.nodes[dock].pose;
		head(0, 1.6, m[i].z, m[i].yaw, 0);
		frames(1);
		DO(sc_show(&c, library, -1));
		if (m[i].stays) {
			NEAR3(c.nodes[dock].pose.p, was.p, 0);
		} else {
			STANDS(dock, m[i].yaw, -31, 1.765, -31);
		}
	}
	// The user faces backwards: from 170 degrees to -150.5 it is not far.
	for (int i = 0; i < 2; i++) {
		scene(false);
		head(0, 1.6, 0, 170, 0);
		frames(1);
		DO(sc_recenter(&c, SC_BY_PROGRAM));
		struct sc_pose was = c.nodes[dock].pose;
		head(0, 1.6, 0, i ? -149.5 : -150.5, 0);
		frames(1);
		DO(sc_show(&c, library, -1));
		OK((dist(c.nodes[dock].pose.p, was.p) > 0.1) == (i == 1));
		STANDS(dock, i ? -149.5 : 170, -31, 1.765, -31);
	}
	// Somebody stands behind it and looks at its back.
	scene(false);
	head(0, 1.6, -3.2, 180, 0);
	frames(1);
	DO(sc_show(&c, library, -1));
	STANDS(dock, 180, -31, 1.765, -31);
	// Not when the panel is opened from it.
	scene(false);
	struct sc_pose was = c.nodes[dock].pose;
	head(0, 1.6, 0, 45, 0);
	frames(1);
	DO(sc_show(&c, library, dock));
	NEAR3(c.nodes[dock].pose.p, was.p, 0);
}

static void
test_attached(void)
{
	scene(false);
	// A window that was made 1.5 times as large by hand, so that its dp and those of its bar are different.
	int w = add_window("w"), b = bar_of(w);
	struct sc_pose pose = {.p = {0, 1.6, -1.75}}, drawn;
	turned(0, 0, pose.q);
	double l = law(1.75, 0.839), m = 1.5 * l, got;
	DO(sc_window_set(&c, w, &pose, 1280 * m));
	sc_node_drawn(&c, b, &drawn, &got);
	NEAR(got, l, 1e-12);
	NEAR3(drawn.p, ((const double[3]){0, 1.6 - 400 * m - 52 * l, -1.75}), 1e-9);
	FACES(&drawn, 0, 0);
	// Its menu hangs below the button and stands out by 20 dp.
	int menu = menu_on(b, 150, 80, SC_BELOW);
	sc_node_drawn(&c, menu, &drawn, &got);
	NEAR(got, l, 1e-12);
	NEAR3(drawn.p, ((const double[3]){0, 1.6 - 400 * m - 80 * l - 64 * l, -1.75 + 20 * l}), 1e-9);
	menu_on(b, 50, 24, SC_ABOVE);
	sc_node_drawn(&c, menu, &drawn, &got);
	NEAR3(drawn.p, ((const double[3]){-100 * l, 1.6 - 400 * m - 24 * l + 64 * l, -1.75 + 20 * l}), 1e-9);
	// A menu at the content of the window: the anchor counts in dp of the window, the size of the menu in those of its bar.
	menu_on(w, 640, 700, SC_BELOW);
	sc_node_drawn(&c, menu, &drawn, &got);
	NEAR(got, l, 1e-12);
	NEAR3(drawn.p, ((const double[3]){0, 1.6 - 300 * m - 64 * l, -1.75 + 20 * l}), 1e-9);
	// At the dock everything is measured in its dp; the plane is tilted by -31 degrees.
	menu_on(dock, 154, 10, SC_ABOVE);
	sc_node_drawn(&c, menu, &drawn, &got);
	double d = law(1.765, 0.839), x = (154 - 286) * d, y = (74 - 10 + 64) * d, z = 20 * d;
	NEAR(got, d, 1e-12);
	double mid[3];
	direction(0, -31, mid);
	const double want[3] = {x, 1.6 + 1.765 * mid[1] + y * cos(rad(31)) + z * sin(rad(31)),
	                        1.765 * mid[2] - y * sin(rad(31)) + z * cos(rad(31))};
	NEAR3(drawn.p, want, 1e-9);
	FACES(&drawn, 0, -31);
	// The dot is outside of the corner that is looked at, 12 dp in both directions.
	int dot = add("corner", SC_CORNER, 32, 32);
	static const double at[4][2] = {{0, 0}, {1280, 0}, {0, 800}, {1280, 800}};
	for (int k = 0; k < 4; k++) {
		look(w, at[k][0], at[k][1]);
		OK(c.nodes[dot].visible && c.hover_corner == k);
		sc_node_drawn(&c, dot, &drawn, &got);
		NEAR(got, l, 1e-12);
		double sx = k & 1 ? 1 : -1, sy = k & 2 ? -1 : 1;
		NEAR3(drawn.p, ((const double[3]){sx * (640 * m + 12 * l), 1.6 + sy * (400 * m + 12 * l), -1.75}), 1e-9);
	}
	clear();
	look(w, 640, 400);
	OK(shown(dot, false, SC_WHY_HAND));
	// What cannot be attached.
	int other = add("other", SC_MENU, 10, 10);
	DO(sc_node_attach(&c, other, menu, 0, 0, SC_BELOW, 0));
	DO(sc_node_attach(&c, menu, other, 0, 0, SC_BELOW, 0));
	OK(c.nodes[menu].parent == dock); // not in a circle
	DO(sc_node_attach(&c, b, dock, 0, 0, SC_BELOW, 0));
	OK(c.nodes[b].parent == -1 && !c.nodes[b].visible); // bars belong to windows
	sc_node_drawn(&c, b, &drawn, &got); // it stands nowhere, but somebody may ask
	OK(got == 0 && drawn.p[0] == 0 && drawn.q[3] == 1);
	DO(sc_node_attach(&c, w, dock, 0, 0, SC_BELOW, 0));
	OK(c.nodes[w].parent == -1 && c.nodes[w].visible);
	for (int i = 0; i < 3; i++) {
		DO(sc_node_attach(&c, menu, w, i == 0 ? NAN : 0, i == 1 ? NAN : 0, SC_BELOW, i == 2 ? NAN : 0));
		OK(c.nodes[menu].parent == dock);
	}
}

static void
test_menu(void)
{
	scene(true);
	int menu = menu_on(bar, 150, 80, SC_BELOW);
	OK(c.nodes[menu].visible);
	look_region(menu, "item:1");
	clear();
	click();
	SAYS("down click");
	OK(event(SC_EV_CLICK, 0)->node == menu && event(SC_EV_CLICK, 0)->region == region_of(menu, "item:1") && c.nodes[menu].visible);
	// The edge of the menu is not outside, and nothing to press.
	look(menu, 3, 3);
	clear();
	click();
	OK(nev == 0 && c.nodes[menu].visible);
	// Outside: on the window, on a button of the dock, on nothing. It only closes.
	for (int i = 0; i < 3; i++) {
		menu_on(bar, 150, 80, SC_BELOW);
		if (i == 0) {
			look(win, 300, 300);
		} else if (i == 1) {
			look_region(dock, "library");
		} else {
			look_to(0, 60);
		}
		clear();
		pinch(1, true);
		rest(0.3);
		hand_by(1, 0.1, 0, 0);
		frames(5);
		pinch(1, false);
		frames(2);
		SAYS("");
		OK(shown(menu, false, SC_WHY_OUTSIDE) && nev == 1);
	}
	clear();
	look_region(dock, "library");
	click();
	SAYS("down click"); // the next one counts again
	// It opens while something else is lit. The eyes have only just come to it: the pinch is not for what they have left.
	menu_on(bar, 150, 80, SC_BELOW);
	point(menu, 120, 92, eyes_at);
	frames(3);
	OK(c.hover_node == dock);
	clear();
	pinch(1, true);
	frames(1);
	OK(nev == 0 && c.nodes[menu].visible && c.hover_node == dock);
	pinch(1, false);
	rest(0.1);
	SAYS("");
	click();
	SAYS("down click");
	OK(event(SC_EV_CLICK, 0)->region == region_of(menu, "item:1"));
	// It goes with what it belongs to and does not come back by itself; the bar does.
	menu_on(bar, 150, 80, SC_BELOW);
	clear();
	DO(sc_window_min(&c, win, true));
	OK(shown(menu, false, SC_WHY_PARENT) && shown(bar, false, SC_WHY_PARENT));
	clear();
	DO(sc_window_min(&c, win, false));
	OK(!c.nodes[menu].visible && shown(bar, true, SC_WHY_PARENT));
}

static void
test_headed(void)
{
	static const struct {
		enum sc_kind kind;
		double d, up;
	} t[] = {{SC_DIALOG, 1.1, 0}, {SC_POWER, 1.0, 8}, {SC_TOAST, 1.0, 12.6}, {SC_VOLUME, 1.0, 16.5}, {SC_IMMERSION, 1.0, 21.1},
	         {SC_POPUP, 1.2, 25.5}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(false);
		int n = add("n", t[i].kind, 306, 160);
		head(0.1, 1.5, 0.2, 33, -5);
		frames(1);
		DO(sc_show(&c, n, -1));
		double e = -5 + t[i].up;
		STANDS(n, 33, e, t[i].d, e > 14 ? e : 0);
		NEAR(c.nodes[n].mpdp, law(t[i].d, 0.839), 1e-12);
		// Not above 80 degrees and not below -80.
		DO(sc_hide(&c, n));
		head(0.1, 1.5, 0.2, 33, 75);
		frames(1);
		DO(sc_show(&c, n, -1));
		e = fmin(75 + t[i].up, 80);
		STANDS(n, 33, e, t[i].d, e);
		DO(sc_hide(&c, n));
		head(0.1, 1.5, 0.2, 33, -89);
		frames(1);
		DO(sc_show(&c, n, -1));
		e = fmax(-89 + t[i].up, -80);
		STANDS(n, 33, e, t[i].d, e);
	}
}

static void
test_headed_follow(void)
{
	// A volume slider, 242 x 56, at 1 m and 16.5 degrees up. Half of its width is seen under 7.39 degrees, half of its
	// height under 1.72: it comes along from 22.39 degrees to the side and 16.72 up or down.
	double half_w = deg(atan(121 * law(1, 0.839))), half_h = deg(atan(28 * law(1, 0.839)));
	NEAR(half_w, 5.93, 0.01);
	static const struct {
		double yaw, pitch;
		bool stays;
	} t[] = {{0, 0, true}, {1, 0, true}, {-1, 0, false}, {0, 1, true}, {0, -1, false}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(false);
		int n = add("volume", SC_VOLUME, 242, 56);
		DO(sc_show(&c, n, -1));
		rest(1);
		STANDS(n, 0, 16.5, 1, 16.5);
		// 1: just before the limit, -1: just behind it
		double yaw = t[i].yaw ? 15 + half_w - 0.1 * t[i].yaw : 0, pitch = t[i].pitch ? -(15 + half_h - 0.1 * t[i].pitch) : 0;
		head(0, 1.6, 0, yaw, pitch);
		rest(2);
		STANDS(n, t[i].stays ? 0 : yaw, t[i].stays ? 16.5 : pitch + 16.5, 1, t[i].stays ? 16.5 : pitch + 16.5 > 14 ? pitch + 16.5 : 0);
	}
	// Nearer than 0.1 m, farther than its distance + 0.5 m, or more than 70 degrees off its front, always looking at it.
	static const struct {
		double d, off;
		bool stays;
	} from[] = {{0.11, 0, true}, {0.09, 0, false}, {1.49, 0, true}, {1.51, 0, false}, {0.9, 69, true}, {0.9, 71, false},
	            {0.9, -69, true}, {0.9, -71, false}};
	for (int i = 0; i < COUNT(from); i++) {
		scene(false);
		int n = add("volume", SC_VOLUME, 242, 56);
		DO(sc_show(&c, n, -1));
		struct sc_pose was = c.nodes[n].pose;
		const double a = rad(from[i].off), e = rad(16.5), v[3] = {sin(a), -cos(a) * sin(e), cos(a) * cos(e)};
		head(was.p[0] + from[i].d * v[0], was.p[1] + from[i].d * v[1], was.p[2] + from[i].d * v[2], deg(atan2(v[0], v[2])),
		     deg(asin(-v[1])) - 16.5);
		rest(2);
		NEAR(dist(c.nodes[n].pose.p, in.head.p), from[i].stays ? from[i].d : 1, 1e-9);
		OK((dist(c.nodes[n].pose.p, was.p) == 0) == from[i].stays);
	}
	// Not while the user walks: 0.2 m/s.
	for (int i = 0; i < 2; i++) {
		scene(false);
		int n = add("volume", SC_VOLUME, 242, 56);
		DO(sc_show(&c, n, -1));
		for (int k = 1; k <= 200; k++) {
			head((i ? 0.19 : 0.21) * k * FRAME, 1.6, 0, 50, 0);
			frames(1);
		}
		OK((sc_yaw_deg(c.nodes[n].pose.q) > 45) == (i == 1));
	}
	// Whoever moves again before the time is over starts it anew. The smoothed speed has to fall below 5 degrees/s first.
	scene(false);
	int moved = add("volume", SC_VOLUME, 242, 56);
	DO(sc_show(&c, moved, -1));
	head(0, 1.6, 0, 40, 0);
	frames(1);
	double part = 1 - exp(-FRAME / 0.1), speed = 40 / FRAME * part;
	rest(0.1 * log(speed / 5) + 0.1);
	STANDS(moved, 0, 16.5, 1, 16.5);
	speed = 5 * exp(-1);
	head(0, 1.6, 0, 41, 0);
	frames(1);
	speed += (1 / FRAME - speed) * part;
	rest(0.1 * log(speed / 5) + 0.17);
	STANDS(moved, 0, 16.5, 1, 16.5);
	rest(0.05);
	STANDS(moved, 41, 16.5, 1, 16.5);
	// After a jerk of 40 degrees it takes so long until the head counts as calm.
	scene(false);
	int late = add("volume", SC_VOLUME, 242, 56);
	DO(sc_show(&c, late, -1));
	head(0, 1.6, 0, 40, 0);
	frames(1);
	double t1 = now, wait = 0.1 * log(40 / FRAME * part / 5) + 0.18;
	while (c.nodes[late].pose.p[0] == 0 && now < t1 + 2) {
		frames(1);
	}
	OK(now - t1 >= wait - 1e-9 && now - t1 <= wait + 2 * FRAME);
	// Held at its slider it stays where it is, whatever the head does and whoever asks for it; others come along.
	scene(false);
	int volume = add("volume", SC_VOLUME, 242, 56), toast = add("toast", SC_TOAST, 300, 60);
	region(volume, "level", SC_R_SLIDER, 49, 0, 193, 56);
	DO(sc_show(&c, volume, -1));
	DO(sc_show(&c, toast, -1));
	look_region(volume, "level");
	pinch(1, true);
	frames(2);
	struct sc_pose was = c.nodes[volume].pose;
	head(0, 1.6, 0, 60, 0);
	frames(1);
	DO(sc_show(&c, volume, -1));
	rest(1);
	NEAR3(c.nodes[volume].pose.p, was.p, 0);
	STANDS(toast, 60, 12.6, 1, 0);
	OK(c.press.active);
	pinch(1, false);
	rest(0.3);
	STANDS(volume, 60, 16.5, 1, 16.5);
	// Only a calm head: it turns at 6 degrees per second for a long time, then stops.
	scene(false);
	int n = add("dialog", SC_DIALOG, 480, 200);
	DO(sc_show(&c, n, -1));
	double yaw = 0;
	while (yaw < 40) {
		yaw += 6 * FRAME;
		head(0, 1.6, 0, yaw, 0);
		frames(1);
	}
	STANDS(n, 0, 0, 1.1, 0);
	double t0 = now, slow = 0.1 * log(6 / 5.0); // the smoothed speed falls from 6 below 5
	while (c.nodes[n].pose.p[0] == 0 && now < t0 + 2) {
		frames(1);
	}
	STANDS(n, yaw, 0, 1.1, 0);
	OK(now - t0 >= slow + 0.18 && now - t0 <= slow + 0.18 + 3 * FRAME);
	// 4 degrees per second are calm.
	while (yaw < 90) {
		yaw += 4 * FRAME;
		head(0, 1.6, 0, yaw, 0);
		frames(1);
	}
	OK(fabs(sc_yaw_deg(c.nodes[n].pose.q)) > 45);
}

static void
test_modal(void)
{
	scene(true);
	int dialog = add("dialog", SC_DIALOG, 480, 200), keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
	region(dialog, "plate", SC_R_AREA, 0, 0, 480, 200);
	region(dialog, "yes", SC_R_BUTTON, 200, 120, 80, 56);
	region(keyboard, "a", SC_R_BUTTON, 0, 0, 744, 400);
	look(win, 100, 100);
	OK(c.hover_node == win);
	clear();
	DO(sc_show(&c, dialog, -1));
	OK(c.hover_node == -1 && event(SC_EV_HOVER, 0)->node == -1); // at once: a pinch now must not reach the window
	frames(20);
	click();
	OK(c.hover_node == -1 && count(SC_EV_DOWN) == 0);
	look_region(dock, "library");
	OK(c.hover_node == -1);
	look_region(dialog, "yes");
	OK(c.hover_node == dialog);
	int menu = menu_on(dialog, 240, 176, SC_BELOW);
	look_region(menu, "item:0");
	OK(c.hover_node == menu);
	DO(sc_hide(&c, menu));
	DO(sc_show(&c, keyboard, -1));
	look(keyboard, 372, 200);
	OK(c.hover_node == keyboard);
	DO(sc_hide(&c, dialog));
	look(win, 100, 100);
	OK(c.hover_node == win);
}

static void
test_keyboard(void)
{
	scene(false);
	int k = add("keyboard", SC_KEYBOARD, 744, 400);
	region(k, "a", SC_R_BUTTON, 0, 0, 744, 320);
	region(k, "move", SC_R_MOVE, 300, 340, 144, 56);
	head(0, 1.6, 0, 20, 10);
	frames(1);
	DO(sc_show(&c, k, -1)); // no window
	STANDS(k, 20, -30, 0.45, -30);
	NEAR(c.nodes[k].mpdp, law(0.45, 0.839), 1e-12);
	DO(sc_hide(&c, k));
	// Under a window at 1.75 m, straight ahead: the lower edge of its bar is 504 dp below its middle, 22.387 degrees; that
	// makes 35.587.
	head(0, 1.6, 0, 0, 0);
	frames(1);
	int w = add_window("w");
	DO(sc_window_place(&c, w, -1));
	double e = -deg(atan(504 * law(1.75, 0.839) / 1.75)) - 13.2;
	NEAR(e, -35.588, 0.001);
	head(0, 1.6, 0, 30, 0);
	frames(1);
	DO(sc_show(&c, k, -1));
	STANDS(k, 0, e, 0.45, e);
	// The next window is 5 degrees aside: near enough. 12 degrees: it comes along.
	int a = add_window("a"), b = add_window("b"), d = add_window("d");
	struct sc_pose was = c.nodes[k].pose;
	head(0, 1.6, 0, 5, 0);
	frames(1);
	DO(sc_window_place(&c, a, -1));
	NEAR3(c.nodes[k].pose.p, was.p, 0);
	head(0, 1.6, 0, 13, 0);
	frames(1);
	DO(sc_window_place(&c, b, -1));
	OK(c.focus == b);
	double low = -deg(atan(504 * law(1.62325, 0.839) / 1.62325)) - 13.2;
	STANDS(k, 13, low, 0.45, low);
	// Never lower than 45 degrees.
	head(0, 1.6, 0, 60, -20);
	frames(1);
	DO(sc_window_place(&c, d, -1));
	STANDS(k, 60, -45, 0.45, -45);
	// Never higher than 30.
	head(0, 1.6, 0, 100, 19);
	frames(1);
	DO(sc_window_place(&c, d, -1));
	STANDS(k, 100, -30, 0.45, -30);
	// A window more than 40 degrees aside is no reason to put the keyboard there.
	for (int i = 0; i < 2; i++) {
		DO(sc_hide(&c, k));
		head(0, 1.6, 0, 100 - (i ? 40.5 : 39.5), 0);
		frames(1);
		DO(sc_show(&c, k, -1));
		if (i) {
			STANDS(k, 59.5, -30, 0.45, -30);
		} else {
			NEAR(sc_yaw_deg(c.nodes[k].pose.q), 100, 1e-6);
		}
	}
}

// When the keyboard comes along and when it stays.
static void
test_keyboard_follows(void)
{
	// Asked for again it stays while it is at hand: 0.2 to 1.2 m, 40 degrees to the side.
	static const struct {
		double d, yaw;
		bool stays;
	} t[] = {{0.21, 0, true}, {0.19, 0, false}, {1.19, 0, true}, {1.21, 0, false}, {0.45, 39, true}, {0.45, -41, false}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(false);
		int k = add("keyboard", SC_KEYBOARD, 744, 400);
		DO(sc_show(&c, k, -1));
		struct sc_pose was = c.nodes[k].pose;
		double to[3];
		direction(0, -30, to);
		head(was.p[0], was.p[1] - t[i].d * to[1], was.p[2] - t[i].d * to[2], t[i].yaw, 0);
		frames(1);
		DO(sc_show(&c, k, -1));
		if (t[i].stays) {
			NEAR3(c.nodes[k].pose.p, was.p, 0);
		} else {
			STANDS(k, t[i].yaw, -30, 0.45, -30);
		}
	}
	// Two windows side by side. Where the focus goes, whatever has brought it there, the keyboard goes.
	scene(true);
	int k = add("keyboard", SC_KEYBOARD, 744, 400), a = add_window("a");
	region(k, "a", SC_R_BUTTON, 0, 0, 744, 400);
	set_window(win, 25, 0, 1.75);
	set_window(a, -25, 0, 1.75);
	DO(sc_show(&c, k, -1));
#define KEYBOARD_AT(yaw) NEAR(sc_yaw_deg(c.nodes[k].pose.q), yaw, 1e-6)
	KEYBOARD_AT(-25);
	look(win, 640, 200);
	pinch(1, true);
	frames(1);
	KEYBOARD_AT(25);
	pinch(1, false);
	frames(1);
	set_window(win, 5, 0, 1.75); // the one with the focus
	KEYBOARD_AT(5);
	set_window(a, -30, 0, 1.75); // the other one
	KEYBOARD_AT(5);
	DO(sc_window_raise(&c, a, -1));
	KEYBOARD_AT(-30);
	// The user turns, goes to the side and works on: nothing happens before the focus or its window changes.
	head(0.8, 1.6, 0, -10, 0);
	look(a, 640, 200);
	click();
	OK(c.focus == a);
	KEYBOARD_AT(-30);
	set_window(a, -30, 0, 1.75);
	STANDS(k, -30, -30, 0.45, -30);
	// The focus window is called back from behind the user.
	head(0, 1.6, 0, 80, 0);
	frames(1);
	DO(sc_window_raise(&c, a, -1));
	KEYBOARD_AT(80);
	// It does not slip away under the finger.
	int b = add_window("b");
	look(k, 300, 200);
	pinch(1, true);
	frames(1);
	OK(c.press.active && c.press.node == k);
	head(0, 1.6, 0, 40, 0);
	frames(1);
	DO(sc_window_place(&c, b, -1));
	OK(c.focus == b && c.press.active);
	KEYBOARD_AT(80);
#undef KEYBOARD_AT
}

// The row of words above the keys (9.8) is no reason for the keys to be somewhere else.
static void
test_keyboard_words(void)
{
	double at[2][3], corner[2][3], moved[2][3];
	for (int i = 0; i < 2; i++) {
		double h = i ? 464 : 400;
		scene(true);
		int k = add("keyboard", SC_KEYBOARD, 744, h);
		set_window(win, 0, 6, 1.75);
		DO(sc_show(&c, k, -1));
		point(k, 372, h - 200, at[i]);
		point(k, 0, h, corner[i]);
		struct sc_pose was = c.nodes[k].pose;
		set_window(win, 0, -11, 1.75); // it belongs 9 degrees lower now: that is near enough
		NEAR3(c.nodes[k].pose.p, was.p, 0);
		set_window(win, 0, -13, 1.75);
		point(k, 372, h - 200, moved[i]);
	}
	NEAR3(at[1], at[0], 1e-9);
	NEAR3(corner[1], corner[0], 1e-9);
	NEAR3(moved[1], moved[0], 1e-9);
	OK(dist(moved[0], at[0]) > 0.07);
}

// Something is typed into a dialog (9.7): it stays above the keys, and they stay below it.
static void
test_keyboard_dialog(void)
{
	double half = deg(atan(125 * law(1.1, 0.839) / 1.1)), key[3];
	NEAR(half, 6.1, 0.1);
	// Whoever points with the head turns it to the keys, up to the last one in every corner, and misses them a little.
	static const double at[][2] = {{372, 40}, {372, 200}, {372, 398}, {20, 398}, {724, 398}, {372, 430}, {40, 20}};
	for (int i = 0; i < 2 * COUNT(at); i++) {
		scene(true);
		c.cfg.pointing = i < COUNT(at) ? SC_POINT_HEAD : SC_POINT_EYES;
		int dialog = add("dialog", SC_DIALOG, 480, 250), keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
		region(dialog, "field", SC_R_BUTTON, 32, 76, 416, 56);
		region(keyboard, "keys", SC_R_BUTTON, 0, 0, 744, 400);
		DO(sc_show(&c, dialog, -1));
		DO(sc_show(&c, keyboard, -1));
		STANDS(dialog, 0, 0, 1.1, 0);
		STANDS(keyboard, 0, -30, 0.45, -30);
		struct sc_pose was = c.nodes[dialog].pose, keys = c.nodes[keyboard].pose;
		const double *k = at[i % COUNT(at)];
		point(keyboard, k[0], k[1], key);
		double to[3] = {key[0] - in.head.p[0], key[1] - in.head.p[1], key[2] - in.head.p[2]};
		head(0, 1.6, 0, deg(atan2(-to[0], -to[2])), deg(atan2(to[1], hypot(to[0], to[2]))));
		rest(1);
		NEAR3(c.nodes[dialog].pose.p, was.p, 0);
		NEAR3(c.nodes[keyboard].pose.p, keys.p, 0);
		OK(c.hover_node == (k[1] < 400 ? keyboard : -1));
		// The user turns away from both: they come along, and the keyboard is below it again.
		head(0, 1.6, 0, 70, 5);
		rest(1);
		STANDS(dialog, 70, 5, 1.1, 0);
		STANDS(keyboard, 70, -30, 0.45, -30);
		// So they do when the user walks on, though looking at the keys.
		head(0, 1.6, 0.7, 70, -20);
		rest(1);
		STANDS(dialog, 70, -20, 1.1, -20);
	}
	// It comes up where the head is bent down to already. The keyboard goes below it, but not lower than 45 degrees.
	static const double low[] = {-10, -14, -20, -40};
	for (int i = 0; i < COUNT(low); i++) {
		scene(true);
		int dialog = add("dialog", SC_DIALOG, 480, 250), keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
		head(0, 1.6, 0, 0, low[i]);
		frames(1);
		DO(sc_show(&c, dialog, -1));
		DO(sc_show(&c, keyboard, -1));
		STANDS(dialog, 0, low[i], 1.1, low[i]);
		double lower[3], e;
		point(dialog, 240, 250, lower);
		e = fmax(fmin(-30, deg(asin((lower[1] - 1.6) / dist(lower, in.head.p))) - 13.2), -45);
		OK(i == 0 ? e == -30 : e < -30);
		STANDS(keyboard, 0, e, 0.45, e);
	}
	// While a key is held neither of them moves.
	scene(true);
	int dialog = add("dialog", SC_DIALOG, 480, 250), keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
	region(keyboard, "keys", SC_R_BUTTON, 0, 0, 744, 400);
	DO(sc_show(&c, dialog, -1));
	DO(sc_show(&c, keyboard, -1));
	look(keyboard, 372, 200);
	pinch(1, true);
	frames(2);
	head(0, 1.6, 0, 60, 0);
	rest(1);
	STANDS(dialog, 0, 0, 1.1, 0);
	pinch(1, false);
	rest(1);
	STANDS(dialog, 60, 0, 1.1, 0);
	STANDS(keyboard, 60, -30, 0.45, -30);
	// The keyboard was there before, at a window on the other side: it comes to the dialog, and goes back when that one goes.
	scene(true);
	dialog = add("dialog", SC_DIALOG, 480, 250);
	keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
	set_window(win, 35, 0, 1.75);
	DO(sc_show(&c, keyboard, -1));
	NEAR(sc_yaw_deg(c.nodes[keyboard].pose.q), 35, 1e-6);
	head(0, 1.6, 0, -30, 0);
	rest(1);
	NEAR(sc_yaw_deg(c.nodes[keyboard].pose.q), 35, 1e-6);
	DO(sc_show(&c, dialog, -1));
	STANDS(keyboard, -30, -30, 0.45, -30);
	head(0, 1.6, 0, 0, 0);
	rest(1);
	DO(sc_hide(&c, dialog));
	NEAR(sc_yaw_deg(c.nodes[keyboard].pose.q), 35, 1e-6);
	// It came for the dialog: when that one goes, it goes as well, and does not jump before.
	DO(sc_hide(&c, keyboard));
	head(0, 1.6, 0, -30, 0);
	rest(1);
	DO(sc_show(&c, dialog, -1));
	rest(0.1);
	DO(sc_show(&c, keyboard, -1));
	DO(sc_hide(&c, dialog));
	STANDS(keyboard, -30, -30, 0.45, -30);
}

static void
test_only(void)
{
	scene(true);
	int a = add_window("a"), b = add_window("b"), menu = menu_on(bar, 150, 80, SC_BELOW);
	DO(sc_window_only(&c, b)); // has no picture yet
	OK(c.only == -1 && c.nodes[win].visible);
	DO(sc_window_place(&c, a, -1));
	DO(sc_window_only(&c, win));
	OK(c.only == win && c.focus == win && c.nodes[win].visible && c.nodes[bar].visible && c.nodes[menu].visible);
	OK(shown(a, false, SC_WHY_ONLY) && shown(bar_of(a), false, SC_WHY_PARENT) && shown(dock, false, SC_WHY_ONLY));
	DO(sc_show(&c, library, -1));
	OK(c.nodes[library].visible); // panels still open
	DO(sc_hide(&c, library));
	clear();
	DO(sc_window_only(&c, -1)); // chosen again
	OK(c.only == -1 && shown(a, true, SC_WHY_ONLY) && shown(dock, true, SC_WHY_ONLY));
	// It ends when another window comes, is called to the front, or when it goes away itself.
	for (int i = 0; i < 4; i++) {
		DO(sc_window_only(&c, win));
		OK(!c.nodes[dock].visible);
		clear();
		if (i == 0) {
			DO(sc_window_place(&c, b, win));
		} else if (i == 1) {
			DO(sc_window_raise(&c, a, -1));
		} else if (i == 2) {
			DO(sc_window_min(&c, win, true));
			OK(!c.nodes[library].visible); // the dock is back
			OK(c.focus >= 0 && c.nodes[c.focus].visible);
		} else {
			DO(sc_node_remove(&c, win));
		}
		OK(c.only == -1 && c.nodes[dock].visible && c.nodes[a].visible);
		OK(i == 3 || i == 2 || c.nodes[win].visible);
	}
	// Another one takes over.
	DO(sc_window_only(&c, a));
	DO(sc_window_only(&c, b));
	OK(c.only == b && !c.nodes[a].visible && c.nodes[b].visible && !c.nodes[dock].visible);
}

static void
test_room(void)
{
	scene(true);
	int volume = add("volume", SC_VOLUME, 242, 56), menu = menu_on(bar, 150, 80, SC_BELOW), a = add_window("a");
	int toast = add("toast", SC_TOAST, 240, 48);
	DO(sc_show(&c, volume, -1));
	DO(sc_show(&c, toast, -1));
	struct sc_node was[] = {c.nodes[win], c.nodes[dock]};
	look(win, 100, 100);
	clear();
	DO(sc_room(&c, true, SC_BY_PROGRAM));
	struct sc_draw d[SC_MAX_NODES];
	OK(c.room && action(SC_ACT_ROOM_ON, SC_BY_PROGRAM) == 1);
	OK(sc_draw_list(&c, d, SC_MAX_NODES) == 1 && d[0].node == toast); // it says how to come back
	OK(shown(win, false, SC_WHY_ROOM) && shown(bar, false, SC_WHY_ROOM) && shown(menu, false, SC_WHY_ROOM));
	OK(shown(dock, false, SC_WHY_ROOM) && shown(volume, false, SC_WHY_ROOM));
	OK(c.hover_node == -1 && c.focus == -1);
	click();
	SAYS("");
	DO(sc_room(&c, true, SC_BY_PROGRAM));
	OK(action(SC_ACT_ROOM_ON, SC_BY_PROGRAM) == 1); // it is on
	// A window that opens meanwhile waits, too. Its place comes after that of the one that cannot be seen now.
	DO(sc_window_place(&c, a, -1));
	OK(!c.nodes[a].visible);
	STANDS(a, 0, 0, 1.685, 0);
	head(0, 1.6, 0, 80, 0);
	frames(1);
	rest(0.9);
	STANDS(toast, 80, 12.6, 1, 0);
	head(0, 1.6, 0, 85, 0);
	frames(1);
	clear();
	DO(sc_room(&c, false, SC_BY_PROGRAM));
	OK(action(SC_ACT_ROOM_OFF, SC_BY_PROGRAM) == 1);
	OK(c.nodes[toast].visible && !shown(toast, true, SC_WHY_ROOM));
	OK(shown(win, true, SC_WHY_ROOM) && shown(menu, true, SC_WHY_ROOM) && shown(dock, true, SC_WHY_ROOM));
	OK(c.nodes[a].visible && c.focus == a); // the new window
	STANDS(volume, 85, 16.5, 1, 16.5);      // in front of the head, not where it was before
	NEAR3(c.nodes[win].pose.p, was[0].pose.p, 0);
	NEAR3(c.nodes[dock].pose.p, was[1].pose.p, 0);
	// What is closed meanwhile does not come back: the shell is told, which has taken it for open so far (8.3).
	for (int i = 0; i < 4; i++) {
		DO(sc_window_raise(&c, win, -1));
		DO(sc_show(&c, library, -1));
		DO(sc_node_attach(&c, menu, library, 150, 80, SC_BELOW, 0));
		DO(sc_show(&c, menu, -1));
		DO(sc_room(&c, true, SC_BY_PROGRAM));
		OK(!c.nodes[library].visible && c.nodes[library].wanted && !c.nodes[menu].visible && c.nodes[menu].wanted);
		clear();
		switch (i) {
		case 0: DO(sc_window_raise(&c, a, -1)); break;
		case 1: DO(sc_show(&c, control, -1)); break;
		case 2: DO(sc_space(&c, 2)); break;
		default: DO(sc_set_mode(&c, SC_MODE_SHUT)); break;
		}
		static const enum sc_reason why[] = {SC_WHY_WINDOW, SC_WHY_REPLACED, SC_WHY_SPACE, SC_WHY_MODE};
		OK(shown(library, false, why[i]) && shown(menu, false, i < 2 ? SC_WHY_PARENT : why[i]));
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		DO(sc_space(&c, 1));
		DO(sc_room(&c, false, SC_BY_PROGRAM));
		OK(!c.nodes[library].visible && !c.nodes[menu].visible && c.nodes[control].visible == (i == 1));
	}
}

static void
test_order(void)
{
	scene(false);
	int a = add_window("a"), b = add_window("b"), e = add_window("e");
	struct sc_pose pose = {.p = {0, 1.6, -2}, .q = {0, 0, 0, 1}};
	DO(sc_window_set(&c, a, &pose, 1));
	frames(1);
	DO(sc_window_set(&c, b, &pose, 1)); // as far away as a, but shown later
	pose.p[2] = -3;
	frames(1);
	DO(sc_window_set(&c, e, &pose, 1)); // farther away
	int corner = add("corner", SC_CORNER, 32, 32), cursor = add("cursor", SC_CURSOR, 16, 16), palm = add("palm", SC_PALM, 96, 72);
	int tip = add("tip", SC_TIP, 100, 32), menu = menu_on(dock, 154, 10, SC_ABOVE), keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
	int dialog = add("dialog", SC_DIALOG, 480, 200), power = add("power", SC_POWER, 306, 160);
	int popup = add("popup", SC_POPUP, 400, 96), toast = add("toast", SC_TOAST, 300, 60);
	int volume = add("volume", SC_VOLUME, 242, 56), immersion = add("immersion", SC_IMMERSION, 168, 96);
	DO(sc_node_attach(&c, tip, dock, 58, 90, SC_BELOW, 10));
	const int others[] = {immersion, volume, toast, popup, power, keyboard, tip, menu, library, dialog};
	for (int i = 0; i < COUNT(others); i++) {
		DO(sc_show(&c, others[i], -1));
		frames(1);
	}
	// The palm button of the left hand and the dot of the head, all in one frame.
	c.cfg.pointing = SC_POINT_HEAD;
	in.hand[0] = (struct sc_hand_in){.tracked = true, .pinch_m = 0.06, .palm_valid = true, .palm_p = {0.05, 1.55, -0.4},
	                                 .palm_n = {0, 0, 1}, .palm_f = {0, 1, 0}, .open = 1};
	rest(0.6);
	struct sc_draw d[SC_MAX_NODES];
	int want[] = {e, bar_of(e), a, bar_of(a), b, bar_of(b), dock, library, menu, tip, keyboard, power, dialog,
	              popup, toast, volume, immersion, palm, cursor};
	int n = sc_draw_list(&c, d, SC_MAX_NODES);
	OK(n == COUNT(want));
	for (int i = 0; i < COUNT(want) && i < n; i++) {
		checks++;
		if (d[i].node != want[i]) {
			fail(__LINE__, "place %d: %s, not %s", i, c.nodes[d[i].node].id, c.nodes[want[i]].id);
		}
	}
	OK(sc_draw_list(&c, d, 5) == 5 && d[4].node == b); // no more than there is room for
	OK(!c.nodes[corner].visible);
	// The dot comes right after the bar of the window it belongs to.
	c.cfg.pointing = SC_POINT_EYES;
	DO(sc_hide(&c, dialog));
	DO(sc_hide(&c, power));
	DO(sc_hide(&c, library));
	DO(sc_hide(&c, menu));
	in.hand[0].palm_valid = false;
	rest(0.5);
	look(b, 1280, 0);
	OK(c.hover_node == b && c.hover_corner == 1);
	n = sc_draw_list(&c, d, SC_MAX_NODES);
	OK(n > 6 && d[4].node == b && d[5].node == bar_of(b) && d[6].node == corner);
}

// The head has only been turned. Then both windows are 1.75 m away, whatever their last digits say.
static void
test_same_distance(void)
{
	for (int yaw = 29; yaw <= 55; yaw++) {
		scene(true);
		int a = add_window("a");
		head(0, 1.6, 0, yaw, 0);
		frames(1);
		DO(sc_window_place(&c, a, -1));
		STANDS(a, yaw, 0, 1.75, 0);
		OK(drawn_before(win, a)); // shown later
	}
	// Such a digit does not keep the one that is called behind the other one either.
	for (int i = 0; i < 1000; i++) {
		scene(true);
		int a = add_window("a");
		head(0.001 * i, 1.63, -0.2, 7.3 * i, 0);
		frames(1);
		set_window(win, 7.3 * i, 0, 1.75);
		set_window(a, 7.3 * i + 9, 3, 1.75);
		OK(drawn_before(win, a));
		DO(sc_window_raise(&c, win, -1));
		OK(drawn_before(a, win));
		DO(sc_window_raise(&c, a, -1));
		OK(drawn_before(win, a));
	}
}

static void
test_pick(void)
{
	scene(true);
	const double *o = in.head.p;
	double x, y, to[3], v[3];
	int r, corner;
#define PICK(node, px, py) \
	(point(node, px, py, to), v[0] = to[0] - o[0], v[1] = to[1] - o[1], v[2] = to[2] - o[2], sc_pick(&c, o, v, &r, &corner, &x, &y))
	OK(PICK(win, 640, 400) == win && r == -1 && corner == -1);
	NEAR(x, 640, 1e-6);
	NEAR(y, 400, 1e-6);
	// The corners (3.3): 28 out and 20 in, and along the edges 94 in.
	static const struct {
		double x, y; // from the corner, outwards is positive
		bool zone;
	} t[] = {{0, 0, true}, {27, 27, true}, {29, 0, false}, {0, 29, false}, {-19, -19, true}, {-21, -21, false}, {-93, 0, true},
	         {-95, 5, false}, {0, -93, true}, {5, -95, false}, {-60, 27, true}, {-60, -19, true}, {-60, -21, false},
	         {27, -60, true}, {-21, -60, false}, {-19, -60, true}};
	for (int k = 0; k < 4; k++) {
		for (int i = 0; i < COUNT(t); i++) {
			double px = k & 1 ? 1280 + t[i].x : -t[i].x, py = k & 2 ? 800 + t[i].y : -t[i].y;
			bool inside = t[i].x <= 0 && t[i].y <= 0;
			int got = PICK(win, px, py);
			OK(got == (t[i].zone || inside ? win : -1));
			OK(corner == (t[i].zone ? k : -1));
		}
	}
	// Panels are hit in their regions only; a later region is on top.
	OK(PICK(bar, 150, 52) == bar && r == region_of(bar, "move"));
	OK(PICK(bar, 150, 10) == -1);
	OK(PICK(dock, 58, 48) == dock && r == region_of(dock, "library"));
	OK(PICK(dock, 5, 10) == dock && r == region_of(dock, "plate"));
	OK(PICK(dock, 5, 120) == -1);
	// Before the window, the library; between its icons its list, beside the list the window.
	DO(sc_show(&c, library, -1));
	OK(PICK(library, 228, 273) == library && r == region_of(library, "app:0"));
	OK(PICK(library, 320, 273) == library && r == region_of(library, "grid"));
	OK(PICK(library, 564, 200) == win);
	// Only from the front.
	const double behind[3] = {0, 1.6, -5}, ahead[3] = {0, 0, 1};
	OK(sc_pick(&c, behind, ahead, &r, &corner, &x, &y) == -1 && r == -1 && corner == -1);
	// Things that are never hit.
	DO(sc_hide(&c, library));
	static const enum sc_kind never[] = {SC_TOAST, SC_IMMERSION};
	for (int i = 0; i < COUNT(never); i++) {
		int n = add(i ? "i" : "t", never[i], 400, 400);
		region(n, "all", SC_R_BUTTON, 0, 0, 400, 400);
		DO(sc_show(&c, n, -1));
		OK(c.nodes[n].visible && PICK(n, 200, 300) != n);
	}
	int tip = add("tip", SC_TIP, 200, 200);
	region(tip, "all", SC_R_BUTTON, 0, 0, 200, 200);
	DO(sc_node_attach(&c, tip, win, 640, 300, SC_BELOW, 10));
	DO(sc_show(&c, tip, -1));
	OK(c.nodes[tip].visible && PICK(tip, 100, 100) == win);
	int popup = add("popup", SC_POPUP, 400, 96);
	region(popup, "all", SC_R_BUTTON, 0, 0, 400, 96);
	DO(sc_show(&c, popup, -1));
	OK(PICK(popup, 100, 50) == popup);
#undef PICK
}

/*
 * Pointing (4.1 to 4.3).
 */

static void
test_pointer(void)
{
	scene(true);
	int cursor = add("cursor", SC_CURSOR, 16, 16);
	frames(1);
	OK(c.pointer == SC_BY_EYES && !c.nodes[cursor].visible);
	// The eyes are closed: half a second the last ray stays, then the head takes over, until they open again.
	look(win, 200, 200);
	double x = c.hover_x;
	in.gaze_valid = false;
	double t0 = now;
	head(0, 1.6, 0, 10, 0);
	frame_at(t0 + 0.49);
	OK(c.pointer == SC_BY_EYES && c.hover_node == win && fabs(c.hover_x - x) < 1e-6);
	frame_at(t0 + 0.51);
	OK(c.pointer == SC_BY_HEAD && c.nodes[cursor].visible);
	OK(fabs(c.hover_x - (640 - 1.75 * tan(rad(10)) / law(1.75, 0.839))) < 1e-6);
	in.gaze_valid = true;
	frames(1);
	OK(c.pointer == SC_BY_EYES && !c.nodes[cursor].visible);
	// The setting: the head, although the eyes are there.
	c.cfg.pointing = SC_POINT_HEAD;
	frames(1);
	OK(c.pointer == SC_BY_HEAD);
	// The head is lost: nothing points.
	in.head_valid = false;
	clear();
	frames(1);
	OK(c.pointer == SC_BY_NONE && c.hover_node == -1 && count(SC_EV_HOVER) == 1 && !c.nodes[cursor].visible);
	in.head_valid = true;
	frames(1);
	OK(c.pointer == SC_BY_HEAD && c.hover_node == win);
	// Its ray leaves from where the head is.
	head(0.1, 1.55, 0, 0, 0);
	frames(1);
	NEAR(c.hover_x, 640 + 0.1 / law(1.75, 0.839), 1e-6);
	NEAR(c.hover_y, 400 + 0.05 / law(1.75, 0.839), 1e-6);
	// Eyes that close while something is held change nothing before it is let go.
	c.cfg.pointing = SC_POINT_EYES;
	head(0, 1.6, 0, 0, 0);
	look(win, 200, 200);
	clear();
	pinch(1, true);
	frames(1);
	in.gaze_valid = false;
	rest(0.7);
	OK(c.pointer == SC_BY_EYES);
	pinch(1, false);
	frames(1);
	SAYS("down click");
	OK(event(SC_EV_CLICK, 0)->by == SC_BY_EYES);
	frames(1);
	OK(c.pointer == SC_BY_HEAD);
}

static const double right_hand[3] = {0.25, 1.2, -0.2}, left_hand[3] = {-0.25, 1.2, -0.2};

static void
test_controllers(void)
{
	scene(true);
	double at[3];
	point(win, 900, 300, at);
	look(win, 200, 200);
	// One comes into sight: it points at once.
	aim(1, right_hand, at);
	clear();
	frames(1);
	OK(c.pointer == SC_BY_CTRL_RIGHT && fabs(c.hover_x - 900) < 1e-6 && fabs(c.hover_y - 300) < 1e-6);
	OK(count(SC_EV_POINT) == 1 && event(SC_EV_POINT, 0)->node == win && event(SC_EV_POINT, 0)->by == SC_BY_CTRL_RIGHT);
	frames(5);
	OK(count(SC_EV_POINT) == 1); // it rests
	for (int i = 0; i < 2; i++) { // to the side; down
		point(win, 950, i ? 350 : 300, at);
		aim(1, right_hand, at);
		frames(1);
		OK(count(SC_EV_POINT) == 2 + i);
		NEAR(event(SC_EV_POINT, -1)->x, 950, 1e-6);
		NEAR(event(SC_EV_POINT, -1)->y, i ? 350 : 300, 1e-6);
	}
	for (int k = 0; k < 4; k++) { // the corners are none of the application's business
		point(win, k & 1 ? 1280 : 0, k & 2 ? 800 : 0, at);
		aim(1, right_hand, at);
		frames(1);
		OK(c.hover_corner == k && count(SC_EV_POINT) == 3);
	}
	point(win, 900, 300, at);
	aim(1, right_hand, at);
	frames(1);
	// It points somewhere else and its trigger is pulled in the same frame: where it points now counts.
	point(win, 500, 250, at);
	aim(1, right_hand, at);
	in.ctrl[1].trigger = 1;
	frames(1);
	NEAR(event(SC_EV_DOWN, 0)->x, 500, 1e-6);
	NEAR(event(SC_EV_DOWN, 0)->y, 250, 1e-6);
	in.ctrl[1].trigger = 0;
	frames(1);
	point(dock, 150, 40, at); // the same with a button that has not been lit before
	aim(1, right_hand, at);
	in.ctrl[1].trigger = 1;
	frames(1);
	OK(event(SC_EV_DOWN, -1)->node == dock);
	NEAR(event(SC_EV_DOWN, -1)->x, 150, 1e-6);
	NEAR(event(SC_EV_DOWN, -1)->y, 40, 1e-6);
	in.ctrl[1].trigger = 0;
	frames(1);
	point(win, 900, 300, at);
	aim(1, right_hand, at);
	frames(1);
	// The other one does not take over by coming into sight, but by its trigger; that pull is no click.
	aim(0, left_hand, at);
	frames(3);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	clear();
	in.ctrl[0].trigger = 1;
	frames(3);
	in.ctrl[0].trigger = 0;
	frames(2);
	OK(c.pointer == SC_BY_CTRL_LEFT);
	SAYS("");
	in.ctrl[0].trigger = 0.79; // 5.2
	frames(2);
	SAYS("");
	in.ctrl[0].trigger = 0.81;
	frames(2);
	SAYS("down");
	in.ctrl[0].trigger = 0.21;
	frames(2);
	SAYS("down");
	in.ctrl[0].trigger = 0.19;
	frames(1);
	SAYS("down click");
	OK(event(SC_EV_CLICK, 0)->by == SC_BY_CTRL_LEFT);
	NEAR(event(SC_EV_CLICK, 0)->x, 900, 1e-6);
	// A pinch takes over when the controllers have not been used for 1.5 s, and counts. Before that it does nothing.
	look(win, 200, 200);
	frame_at(now + 1.2);
	clear();
	click();
	SAYS("");
	OK(c.pointer == SC_BY_CTRL_LEFT);
	rest(1.0);
	in.ctrl[1].stick_y = 0.3; // the stick counts as use
	frames(1);
	in.ctrl[1].stick_y = 0;
	double used = now;
	pinch(1, true);
	frame_at(used + 1.49);
	pinch(1, false);
	frames(1);
	SAYS("");
	frame_at(used + 1.6);
	pinch(1, true);
	frames(1);
	SAYS("down");
	OK(c.pointer == SC_BY_EYES && event(SC_EV_DOWN, 0)->by == SC_BY_EYES);
	NEAR(event(SC_EV_DOWN, 0)->x, 200, 1e-6);
	pinch(1, false);
	frames(1);
	// Both go out of sight.
	in.ctrl[1].trigger = 1;
	frames(1);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	in.ctrl[0].tracked = in.ctrl[1].tracked = false;
	double t0 = now;
	frame_at(t0 + 0.09);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	frame_at(t0 + 0.11);
	OK(c.pointer == SC_BY_NONE && c.hover_node == -1);
	frame_at(t0 + 0.49);
	OK(c.pointer == SC_BY_NONE);
	frame_at(t0 + 0.51);
	OK(c.pointer == SC_BY_EYES);
}

static void
test_controller_appears(void)
{
	double at[3];
	// Somebody takes it into the hand with the trigger pulled: that is no pull.
	scene(true);
	point(win, 900, 300, at);
	aim(1, right_hand, at);
	in.ctrl[1].trigger = 1;
	frames(5);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	SAYS("");
	in.ctrl[1].trigger = 0;
	frames(1);
	in.ctrl[1].trigger = 1;
	frames(1);
	SAYS("down");
	in.ctrl[1].trigger = 0;
	frames(1);
	// The eyes hold something: its trigger does nothing, now or later.
	rest(2);
	look(win, 300, 200);
	clear();
	pinch(1, true);
	frames(2);
	OK(c.pointer == SC_BY_EYES);
	in.ctrl[1].trigger = 1;
	frames(2);
	OK(c.pointer == SC_BY_EYES && c.press.active);
	pinch(1, false);
	frames(3);
	OK(c.pointer == SC_BY_EYES);
	SAYS("down click");
	in.ctrl[1].trigger = 0;
	frames(1);
	in.ctrl[1].trigger = 1;
	frames(1);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	SAYS("down click");
	// Both in the same frame: the right one, later the one that has pointed last.
	scene(true);
	point(win, 900, 300, at);
	aim(0, left_hand, at);
	aim(1, right_hand, at);
	frames(1);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	in.ctrl[0].trigger = 1;
	frames(1);
	OK(c.pointer == SC_BY_CTRL_LEFT);
	in.ctrl[0].trigger = 0;
	in.ctrl[0].tracked = in.ctrl[1].tracked = false;
	rest(0.6);
	OK(c.pointer == SC_BY_EYES);
	in.ctrl[0].tracked = in.ctrl[1].tracked = true;
	frames(1);
	OK(c.pointer == SC_BY_CTRL_LEFT);
	rest(2);
	click();
	OK(c.pointer == SC_BY_EYES);
	in.ctrl[0].trigger = in.ctrl[1].trigger = 1;
	frames(1);
	OK(c.pointer == SC_BY_CTRL_LEFT);
	// With its trigger pulled it does not take over from the one that is used, either.
	scene(true);
	aim(1, right_hand, at);
	frames(1);
	aim(0, left_hand, at);
	in.ctrl[0].trigger = 1;
	frames(5);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	SAYS("");
	// Out of sight for a moment it has not gone, so it does not come into sight either.
	for (int i = 0; i < 2; i++) {
		scene(true);
		point(win, 900, 300, at);
		aim(1, right_hand, at);
		frames(1);
		rest(2);
		click();
		OK(c.pointer == SC_BY_EYES);
		in.ctrl[1].tracked = false;
		double t0 = now;
		frames(1);
		in.ctrl[1].tracked = true;
		frame_at(t0 + (i ? 0.101 : 0.1));
		OK(c.pointer == (i ? SC_BY_CTRL_RIGHT : SC_BY_EYES));
	}
	// A pull that has begun meanwhile counts, and one that goes on is still the same.
	scene(true);
	point(win, 900, 300, at);
	aim(1, right_hand, at);
	frames(3);
	for (int i = 0; i < 2; i++) {
		in.ctrl[1].tracked = false;
		frames(4);
		in.ctrl[1].tracked = true;
		in.ctrl[1].trigger = 1;
		frames(3);
		SAYS("down");
	}
	in.ctrl[1].trigger = 0;
	frames(1);
	SAYS("down click");
	// It has never been used: the first pinch takes over, also right after the clock has begun at 0.
	start(0);
	win = add_window("w");
	aim(1, right_hand, in.head.p);
	frames(1);
	DO(sc_window_place(&c, win, -1));
	point(win, 900, 300, at);
	aim(1, right_hand, at);
	rest(0.4);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	pinch(1, true);
	frames(1);
	OK(c.pointer == SC_BY_EYES);
	SAYS("down");
}

static void
test_controller_instead_of_hands(void)
{
	// Only the left one is there.
	scene(true);
	double p[3];
	point(win, 900, 300, p);
	aim(0, left_hand, p);
	frames(1);
	rest(2);
	click();
	OK(c.pointer == SC_BY_EYES);
	in.hand[1].tracked = false;
	rest(0.6);
	OK(c.pointer == SC_BY_CTRL_LEFT);
	// The hands are out of sight for half a second and a controller is there, unused.
	scene(true);
	double at[3];
	point(win, 900, 300, at);
	aim(1, right_hand, at);
	frames(1);
	rest(2);
	pinch(1, true);
	frames(1);
	pinch(1, false);
	frames(1);
	OK(c.pointer == SC_BY_EYES);
	in.hand[1].tracked = false;
	double t0 = now;
	frame_at(t0 + 0.49);
	OK(c.pointer == SC_BY_EYES);
	frame_at(t0 + 0.51);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	// The one that points goes, the other one is still there.
	aim(0, left_hand, at);
	frames(1);
	in.ctrl[1].tracked = false;
	t0 = now;
	frames(1);
	frame_at(t0 + 0.4);
	OK(c.pointer == SC_BY_NONE);
	frame_at(t0 + 0.51);
	OK(c.pointer == SC_BY_CTRL_LEFT);
	// Nothing changes while something is pressed.
	hand_at(1, 0.2, 1.25, -0.35);
	in.ctrl[0].trigger = 1;
	frames(1);
	pinch(1, true);
	aim(1, right_hand, at);
	in.ctrl[1].trigger = 1;
	frames(10);
	OK(c.pointer == SC_BY_CTRL_LEFT && c.press.active && c.press.hand == 0);
	// The other one is not needed for a click.
	scene(true);
	aim(0, left_hand, at);
	frames(1);
	in.ctrl[0].trigger = 1;
	rest(0.3);
	in.ctrl[0].trigger = 0;
	frames(1);
	SAYS("down click");
	// It lies there while the hands are used: it does not take over, though the one that has pointed last is out of sight.
	scene(true);
	aim(0, left_hand, at);
	aim(1, right_hand, at);
	frames(1);
	rest(2);
	click();
	in.ctrl[1].tracked = false;
	rest(1);
	OK(c.pointer == SC_BY_EYES);
	// Neither hands nor controllers: the user still looks at things.
	in.hand[0].tracked = in.hand[1].tracked = in.ctrl[0].tracked = false;
	rest(2);
	look(win, 300, 200);
	OK(c.pointer == SC_BY_EYES && c.hover_node == win);
	NEAR(c.hover_x, 300, 1e-6);
}

static void
test_cursor(void)
{
	start(0);
	int cursor = add("cursor", SC_CURSOR, 16, 16);
	c.cfg.pointing = SC_POINT_HEAD;
	head(0, 1.6, 0, 60, 30);
	frames(1);
	OK(c.nodes[cursor].visible && c.hover_node == -1);
	STANDS(cursor, 60, 30, 1.75, 30); // nothing has been hit yet
	DO(sc_hide(&c, cursor));
	OK(c.nodes[cursor].visible); // that is not for the shell to say
	scene(true);
	cursor = add("cursor", SC_CURSOR, 16, 16);
	c.cfg.pointing = SC_POINT_HEAD;
	head(0, 1.6, 0, 0, -33);
	frames(1);
	OK(c.hover_node == dock);
	// The dock faces the head from 31 degrees below. The ray meets its plane 2 degrees lower.
	double far = 1.765 / cos(rad(2)), want[3];
	const double n[3] = {0, sin(rad(31)), cos(rad(31))};
	direction(0, -33, want);
	for (int i = 0; i < 3; i++) {
		want[i] = in.head.p[i] + far * want[i] + 0.003 * n[i];
	}
	NEAR3(c.nodes[cursor].pose.p, want, 1e-9);
	FACES(&c.nodes[cursor].pose, 0, -31);
	NEAR(c.nodes[cursor].mpdp, law(dist(want, in.head.p), 0.839), 1e-9);
	// In the air it stays as far away as the last thing it was on.
	head(0, 1.6, 0, 60, 30);
	frames(1);
	STANDS(cursor, 60, 30, far, 30);
	// A controller has one, too.
	c.cfg.pointing = SC_POINT_EYES;
	frames(1);
	OK(!c.nodes[cursor].visible);
	point(win, 900, 300, want);
	aim(1, right_hand, want);
	frames(1);
	want[2] += 0.003;
	OK(c.nodes[cursor].visible);
	NEAR3(c.nodes[cursor].pose.p, want, 1e-9);
}

static void
test_gaze_filter(void)
{
	// The eyes move by a small angle. The first step decides: 0.4 rad/s and less are smoothed with 0.2 s, 1 rad/s and
	// more are followed at once.
	static const struct {
		double speed, tau; // rad/s; s
	} t[] = {{0.1, 0.2}, {0.39, 0.2}, {0.7, 0.1}, {0.85, 0.05}, {1.01, 0}, {20, 0}};
	for (int i = 0; i < COUNT(t); i++) {
		start(5);
		look_to(0, 0);
		double off = t[i].speed * FRAME, p[3];
		direction(deg(off), 0, p);
		for (int k = 0; k < 3; k++) {
			eyes_at[k] = in.head.p[k] + 10 * p[k];
		}
		frames(1);
		double part = t[i].tau > 0 ? 1 - exp(-FRAME / t[i].tau) : 1;
		NEAR(atan2(-c.gaze_d[0], -c.gaze_d[2]), off * part, off * 0.01 + 1e-9);
		rest(2);
		NEAR(atan2(-c.gaze_d[0], -c.gaze_d[2]), off, off * 0.001);
	}
	// After a gap of more than 50 ms it starts anew.
	for (int i = 0; i < 2; i++) {
		start(5);
		look_to(0, 0);
		double p[3];
		direction(0.5, 0, p);
		for (int k = 0; k < 3; k++) {
			eyes_at[k] = in.head.p[k] + 10 * p[k];
		}
		frame_at(now + (i ? 0.051 : 0.049));
		double got = deg(atan2(-c.gaze_d[0], -c.gaze_d[2]));
		OK(i ? fabs(got - 0.5) < 1e-9 : got < 0.4);
	}
	// A mouse that stands for the eyes does not tremble (8.7): it is followed at once, however little it moves.
	start(5);
	c.cfg.gaze_s = 0;
	look_to(0, 0);
	for (int i = 1; i <= 3; i++) {
		double p[3];
		direction(0.1 * i, 0, p);
		for (int k = 0; k < 3; k++) {
			eyes_at[k] = in.head.p[k] + 10 * p[k];
		}
		frames(1);
		NEAR(deg(atan2(-c.gaze_d[0], -c.gaze_d[2])), 0.1 * i, 1e-9);
	}
}

static void
test_hover(void)
{
	scene(true);
	double a[3], b[3];
	point(dock, 58, 48, a);
	point(dock, 154, 48, b);
	int first_one = region_of(dock, "library"), second = region_of(dock, "app:0");
	// From nothing to a button at once.
	look_to(0, 60);
	OK(c.hover_node == -1);
	eyes_rest = true;
	memcpy(eyes_at, a, sizeof(a));
	clear();
	frames(1);
	OK(c.hover_node == dock && c.hover_region == first_one && count(SC_EV_HOVER) == 1);
	// To the next one after 90 ms.
	memcpy(eyes_at, b, sizeof(b));
	double t0 = now + FRAME;
	frame_at(t0);
	frame_at(t0 + 0.089);
	OK(c.hover_region == first_one);
	frame_at(t0 + 0.091);
	OK(c.hover_region == second && count(SC_EV_HOVER) == 2);
	// A glance somewhere else in between starts the time again.
	memcpy(eyes_at, a, sizeof(a));
	t0 = now + FRAME;
	frame_at(t0);
	frame_at(t0 + 0.06);
	memcpy(eyes_at, b, sizeof(b));
	frame_at(t0 + 0.07);
	memcpy(eyes_at, a, sizeof(a));
	frame_at(t0 + 0.08);
	frame_at(t0 + 0.16);
	OK(c.hover_region == second);
	frame_at(t0 + 0.171);
	OK(c.hover_region == first_one);
	// So does a third button.
	memcpy(eyes_at, b, sizeof(b));
	t0 = now + FRAME;
	frame_at(t0);
	frame_at(t0 + 0.05);
	point(dock, 286, 120, eyes_at);
	frame_at(t0 + 0.06);
	frame_at(t0 + 0.14);
	OK(c.hover_region == first_one);
	frame_at(t0 + 0.06 + 0.09); // to the letter
	OK(c.hover_region == region_of(dock, "status"));
	memcpy(eyes_at, a, sizeof(a));
	rest(0.2);
	OK(c.hover_region == first_one);
	// A glance past everything, twice: the second one does not go on where the first one has ended.
	for (int i = 0; i < 2; i++) {
		direction(0, 60, eyes_at);
		eyes_at[1] += 1.6;
		frames(4);
		memcpy(eyes_at, a, sizeof(a));
		frames(4);
		OK(c.hover_region == first_one);
	}
	// To nothing also after 90 ms.
	direction(0, 60, eyes_at);
	eyes_at[1] += 1.6;
	t0 = now + FRAME;
	frame_at(t0);
	frame_at(t0 + 0.089);
	OK(c.hover_region == first_one);
	frame_at(t0 + 0.091);
	OK(c.hover_node == -1);
	// The head does not wait.
	c.cfg.pointing = SC_POINT_HEAD;
	head(0, 1.6, 0, 0, -31 + 1.2);
	frames(1);
	OK(c.hover_node == dock && c.hover_region == region_of(dock, "plate"));
	head(0, 1.6, 0, 0, -33);
	frames(1);
	OK(c.hover_region == region_of(dock, "status"));
	// Plates and lists do not light up.
	c.cfg.pointing = SC_POINT_EYES;
	head(0, 1.6, 0, 0, 0);
	DO(sc_show(&c, control, -1));
	look(control, 20, 20);
	OK(c.hover_node == -1);
	DO(sc_show(&c, library, -1));
	look(library, 320, 273);
	OK(c.hover_node == -1);
	look_region(library, "app:1");
	OK(c.hover_node == library);
	// Nothing changes while something is held; afterwards it does not wait any more.
	pinch(1, true);
	frames(1);
	direction(0, 60, eyes_at);
	eyes_at[1] += 1.6;
	clear();
	frames(20);
	OK(c.hover_node == library && count(SC_EV_HOVER) == 0);
	pinch(1, false);
	frames(1);
	OK(count(SC_EV_CLICK) == 1);
	frames(1);
	OK(c.hover_node == -1);
}

// New regions while something is lit or held.
static void
test_regions_change(void)
{
	scene(false);
	DO(sc_show(&c, library, -1));
	look_region(library, "app:1");
	struct sc_region r[SC_MAX_REGIONS];
	int n = c.nodes[library].nregions;
	memcpy(r, c.nodes[library].regions, sizeof(r));
	struct sc_region swapped = r[1];
	r[1] = r[2];
	r[2] = swapped;
	clear();
	DO(sc_node_regions(&c, library, r, n));
	OK(c.hover_node == library && c.hover_region == region_of(library, "app:1") && nev == 0);
	pinch(1, true);
	frames(2);
	DO(sc_node_regions(&c, library, r, 3)); // the close button is gone, what is held is still there
	OK(c.press.active);
	DO(sc_node_regions(&c, library, r, 1)); // now that is gone as well
	SAYS("down up");
	OK(!c.press.active && c.hover_node == -1 && event(SC_EV_UP, 0)->region == -1);
	// A list that is being pulled goes on although the button it is held at has gone out of sight.
	DO(sc_node_regions(&c, library, r, n));
	pinch(1, false);
	look_region(library, "app:0");
	clear();
	pinch(1, true);
	frames(2);
	carry(1, -0.1, 0, 0, 20);
	r[1] = r[0];
	DO(sc_node_regions(&c, library, r, 1));
	OK(c.press.active);
	carry(1, -0.1, 0, 0, 20);
	pinch(1, false);
	frames(1);
	SAYS("down drag(begin) drag(move) drag(end) up");
	// The first place in the table is one like any other.
	for (int i = 0; i < 2; i++) {
		DO(sc_node_regions(&c, library, r, n));
		r[0] = (struct sc_region){"plate", SC_R_AREA, 0, 0, 1128, 880};
		r[1] = (struct sc_region){"app:1", SC_R_BUTTON, 336, 229, 120, 134};
		DO(sc_node_regions(&c, library, r, 2));
		look_region(library, "app:1");
		clear();
		if (i) {
			pinch(1, true);
			frames(1);
		}
		DO(sc_node_regions(&c, library, &r[1], 1));
		OK(c.hover_node == library && c.hover_region == 0 && c.press.active == (i == 1) && count(SC_EV_HOVER) == 0);
		pinch(1, false);
		frames(1);
		SAYS(i ? "down click" : "");
	}
	// What the eyes are moving on to goes on as well, and the time runs.
	DO(sc_node_regions(&c, library, r, 2));
	look_to(0, 60);
	look_region(library, "app:1");
	r[2] = (struct sc_region){"app:2", SC_R_BUTTON, 536, 229, 120, 134};
	DO(sc_node_regions(&c, library, r, 3));
	point(library, 596, 296, eyes_at);
	frames(3);
	OK(c.hover_region == 1);
	r[0] = r[2];
	DO(sc_node_regions(&c, library, r, 2));
	frames(4);
	OK(c.hover_region == 1); // since 83 ms
	frames(1);
	OK(c.hover_region == 0);
	// It has gone: something else has to be looked at for 90 ms again.
	point(library, 396, 296, eyes_at);
	frames(3);
	DO(sc_node_regions(&c, library, r, 1));
	OK(c.hover_node == library && c.cand_node == -1);
}

/*
 * Pressing (4.2, 4.4, 5).
 */

static void
test_click(void)
{
	scene(false);
	look_region(dock, "library");
	clear();
	pinch(1, true);
	frames(1);
	SAYS("down");
	OK(event(SC_EV_DOWN, 0)->node == dock && event(SC_EV_DOWN, 0)->region == region_of(dock, "library"));
	NEAR(event(SC_EV_DOWN, 0)->x, 58, 1e-6);
	NEAR(event(SC_EV_DOWN, 0)->y, 48, 1e-6);
	OK(event(SC_EV_DOWN, 0)->by == SC_BY_EYES);
	rest(0.7);
	pinch(1, false);
	frames(1);
	SAYS("down click");
	const struct sc_event *e = event(SC_EV_CLICK, 0);
	OK(e->node == dock && e->region == region_of(dock, "library") && e->by == SC_BY_EYES);
	NEAR(e->x, 58, 1e-6);
	// Where the eyes are when the fingers open does not matter.
	clear();
	pinch(1, true);
	frames(1);
	look_to(50, 50);
	pinch(1, false);
	frames(1);
	SAYS("down click");
	OK(event(SC_EV_CLICK, 0)->node == dock);
	// What is lit counts, not what is looked at: the eyes have just left.
	look_region(dock, "app:0");
	clear();
	direction(50, 50, eyes_at);
	frames(3);
	click();
	OK(event(SC_EV_CLICK, 0)->node == dock && event(SC_EV_CLICK, 0)->region == region_of(dock, "app:0"));
	// A plate gives nothing.
	DO(sc_show(&c, control, -1));
	look(control, 30, 30);
	clear();
	click();
	SAYS("");
}

static void
test_click_into_window(void)
{
	scene(true);
	double p[3];
	look(win, 300, 200);
	for (int i = 1; i <= 30; i++) { // the eyes wander to the right, 5 dp (0.23 degrees) in each frame
		point(win, 300 + 5 * i, 200, eyes_at);
		in.gaze_valid = false; // without the filter
		frames(4);
		in.gaze_valid = true;
		frames(1);
	}
	// Five frames apart are 69 ms: the point 0.1 s ago is the last but two (139 ms); the one before the last is 69 ms old.
	clear();
	pinch(1, true);
	point(win, 455, 200, p);
	in.gaze_valid = false;
	frames(1);
	in.gaze_valid = true;
	NEAR(event(SC_EV_DOWN, 0)->x, 300 + 5 * 28, 1e-6); // 14 ms after the last: 14, 83, 153 ms
	NEAR(event(SC_EV_DOWN, 0)->y, 200, 1e-6);
	OK(event(SC_EV_DOWN, 0)->region == -1);
	pinch(1, false);
	frames(1);
	SAYS("down click");
	// Just arrived at the window: the first point in it.
	look_to(0, 60);
	eyes_rest = true;
	point(win, 700, 500, eyes_at);
	frames(1);
	point(win, 900, 500, eyes_at);
	frames(3);
	clear();
	click();
	NEAR(event(SC_EV_CLICK, 0)->x, 700, 1e-6);
	// The same coming from a button or from a corner of the window, whose zone is not the content.
	for (int i = -1; i < 4; i++) {
		if (i < 0) {
			look_region(dock, "library");
		} else {
			look(win, i & 1 ? 1275 : 5, i & 2 ? 795 : 5);
		}
		OK(c.hover_corner == i);
		double t = now + FRAME;
		point(win, 700, 500, eyes_at);
		frame_at(t);
		point(win, 800, 500, eyes_at);
		frame_at(t + 0.05);
		point(win, 900, 500, eyes_at);
		pinch(1, true);
		clear();
		frame_at(t + 0.095); // 0.1 s ago they were not there yet
		NEAR(event(SC_EV_DOWN, 0)->x, 700, 1e-6);
		pinch(1, false);
		frames(1);
	}
	// The points of a visit long ago do not count.
	look(win, 100, 100);
	look_region(dock, "library");
	eyes_rest = true;
	point(win, 800, 300, eyes_at);
	rest(0.12);
	clear();
	click();
	NEAR(event(SC_EV_CLICK, 0)->x, 800, 1e-6);
	// Exactly 0.1 s ago counts: 0.24 - 0.1 = 0.14 is the eighth of these steps of 20 ms.
	look(win, 200, 300);
	double t0 = now;
	for (int i = 0; i <= 12; i++) {
		point(win, 300 + 40 * i, 300 + 20 * i, eyes_at); // 110 degrees per second: the filter lets that through
		pinch(1, i == 12);
		clear();
		frame_at(t0 + 0.02 * i);
	}
	NEAR(event(SC_EV_DOWN, 0)->x, 300 + 40 * 7, 1e-6);
	NEAR(event(SC_EV_DOWN, 0)->y, 300 + 20 * 7, 1e-6);
	pinch(1, false);
	// The eyes have been in the window for a long time; only what they have seen last is remembered.
	for (int i = 0; i < 200; i++) {
		point(win, 200 + 40 * (i % 20), 700, eyes_at);
		frame_at(now + 0.02);
	}
	pinch(1, true);
	clear();
	frame_at(now + 0.02);
	NEAR(event(SC_EV_DOWN, 0)->x, 200 + 40 * 15, 1e-6); // 200 - 5 = 195, the sixteenth of the twenty
	pinch(1, false);
	frames(1);
	// Another window in the same place of the table has not been looked at yet.
	look(win, 100, 100);
	int was = win;
	DO(sc_node_remove(&c, win));
	win = add_window("another");
	OK(win == was);
	DO(sc_window_place(&c, win, -1));
	point(win, 800, 300, eyes_at);
	frames(2);
	clear();
	click();
	NEAR(event(SC_EV_CLICK, 0)->x, 800, 1e-6);
	// The head points where it points now.
	c.cfg.pointing = SC_POINT_HEAD;
	head(0, 1.6, 0, 0, 0);
	frames(20);
	head(0, 1.6, 0, 5, 0);
	clear();
	click();
	NEAR(event(SC_EV_CLICK, 0)->x, 640 - 1.75 * tan(rad(5)) / law(1.75, 0.839), 1e-6);
}

static void
test_long(void)
{
	// The hand 0.75 s, a controller 0.45 s.
	for (int i = 0; i < 4; i++) {
		scene(true);
		bool ctrl = i & 1, panel = i & 2;
		int node = panel ? dock : win;
		double at[3], limit = ctrl ? 0.45 : 0.75;
		if (panel) {
			look_region(dock, "library");
		} else {
			look(win, 400, 300);
		}
		point(node, panel ? 58 : 400, panel ? 48 : 300, at);
		if (ctrl) {
			aim(1, right_hand, at);
			frames(2);
		}
		clear();
		double t0 = now + FRAME;
		pinch(1, !ctrl);
		in.ctrl[1].trigger = ctrl;
		frame_at(t0);
		frame_at(t0 + limit - 0.001);
		SAYS("down");
		frame_at(t0 + limit);
		SAYS("down long");
		OK(event(SC_EV_LONG, 0)->node == node);
		NEAR(event(SC_EV_LONG, 0)->x, panel ? 58 : 400, 1e-6);
		rest(2);
		pinch(1, false);
		in.ctrl[1].trigger = 0;
		frames(1);
		SAYS("down long up!");
		// Let go in time.
		clear();
		t0 = now + FRAME;
		pinch(1, !ctrl);
		in.ctrl[1].trigger = ctrl;
		frame_at(t0);
		pinch(1, false);
		in.ctrl[1].trigger = 0;
		frame_at(t0 + limit - 0.001);
		SAYS("down click");
	}
	// Held, then moved. In a window that is a drag with the button down; at a plain button it is nothing any more.
	scene(true);
	look(win, 400, 300);
	clear();
	pinch(1, true);
	rest(0.9);
	carry(1, 0.05, 0, 0, 10);
	pinch(1, false);
	frames(1);
	SAYS("down long drag(begin) drag(move) drag(end) up");
	OK(event(SC_EV_DRAG, 0)->held && event(SC_EV_DRAG, -1)->held && !event(SC_EV_UP, 0)->flag);
	look_region(dock, "library");
	clear();
	pinch(1, true);
	rest(0.9);
	carry(1, 0.05, 0, 0, 10);
	pinch(1, false);
	frames(1);
	SAYS("down long up");
	// The icon in the bar can be held as long as one likes and still be moved, or let go for its menu.
	look_region(bar, "move");
	clear();
	pinch(1, true);
	rest(1.5);
	pinch(1, false);
	frames(1);
	SAYS("down click");
	clear();
	pinch(1, true);
	rest(1.5);
	carry(1, 0.05, 0, 0, 10);
	pinch(1, false);
	frames(1);
	SAYS("down move(begin) move(move) move(end) up");
	// So can the plate of the dock and the keyboard.
	look(dock, 300, 15);
	clear();
	pinch(1, true);
	rest(1.5);
	pinch(1, false);
	frames(1);
	SAYS("down click");
}

static void
test_threshold(void)
{
	// 4.4: 15 mm for the hand, relative to the neck.
	for (int i = 0; i < 2; i++) {
		scene(true);
		look(win, 400, 300);
		clear();
		pinch(1, true);
		frames(1);
		hand_by(1, 0, i ? 0.0151 : 0.0149, 0);
		frames(3);
		OK(count(SC_EV_DRAG) == (i ? 4 - 1 : 0));
		pinch(1, false);
		frames(1);
		SAYS(i ? "down drag(begin) drag(move) drag(end) up" : "down click");
	}
	// The user walks and takes the hand along: nothing has moved.
	scene(true);
	look(win, 400, 300);
	clear();
	pinch(1, true);
	frames(1);
	head(0.1, 1.6, 0.05, 0, 0);
	hand_by(1, 0.1, 0, 0.05);
	frames(3);
	pinch(1, false);
	frames(1);
	SAYS("down click");
	// Controllers: 1 % of the distance to the point, 1.808 m from the hand; nearer than 1 m it is 1 cm.
	for (int i = 0; i < 2; i++) {
		scene(true);
		double at[3], to[3];
		point(win, 640, 400, at);
		const double from[3] = {0, 1.6, 0.05};
		aim(1, from, at);
		frames(2);
		clear();
		in.ctrl[1].trigger = 1;
		frames(1);
		memcpy(to, at, sizeof(to));
		to[0] += i ? 0.0182 : 0.0178;
		aim(1, from, to);
		frames(2);
		OK(count(SC_EV_DRAG) == (i ? 2 : 0));
	}
	for (int i = 0; i < 2; i++) {
		scene(true);
		double at[3], to[3];
		point(win, 640, 400, at);
		const double from[3] = {0, 1.6, at[2] + 0.5};
		aim(1, from, at);
		frames(2);
		clear();
		in.ctrl[1].trigger = 1;
		frames(1);
		memcpy(to, at, sizeof(to));
		to[0] += i ? 0.0102 : 0.0098;
		aim(1, from, to);
		frames(2);
		OK(count(SC_EV_DRAG) == (i ? 2 : 0));
	}
}

static void
test_drag(void)
{
	// From an icon the list is pulled. The held point goes 0.84 x (1 + 2d) times as far as the hand.
	scene(false);
	DO(sc_show(&c, library, -1));
	rest(0.6);
	look_region(library, "app:1");
	double p[3];
	point(library, 396, 296, p);
	double gain = 0.84 * (1 + 2 * dist(p, in.head.p)), m = law(1.5, 0.79);
	clear();
	pinch(1, true);
	frames(3);
	carry(1, -0.08, 0.02, 0.03, 30);
	rest(0.2);
	const struct sc_event *e = event(SC_EV_DRAG, -1);
	OK(e->node == library && e->region == region_of(library, "grid") && e->phase == SC_MOVE && !e->held && e->by == SC_BY_EYES);
	OK(event(SC_EV_DRAG, 0)->phase == SC_BEGIN && event(SC_EV_DRAG, 0)->dx == 0 && event(SC_EV_DRAG, 0)->dy == 0);
	OK(event(SC_EV_DRAG, 0)->x == event(SC_EV_DOWN, 0)->x && event(SC_EV_DRAG, 0)->y == event(SC_EV_DOWN, 0)->y);
	NEAR(e->dx, -0.08 * gain / m, 1e-6);
	NEAR(e->dy, -0.02 * gain / m, 1e-6); // up is less
	NEAR(e->x, 396 - 0.08 * gain / m, 1e-6);
	pinch(1, false);
	hand_by(1, 0.02, 0, 0); // the fingers open, the point between them jumps: that is not where it was let go
	frames(1);
	e = event(SC_EV_DRAG, -1);
	OK(e->phase == SC_END);
	NEAR(e->dx, -0.08 * gain / m, 1e-6);
	SAYS("down drag(begin) drag(move) drag(end) up");
	OK(event(SC_EV_UP, 0)->region == region_of(library, "app:1") && !event(SC_EV_UP, 0)->flag);
	// It is caught up with, not jumped to.
	double last = 0;
	for (int i = 0; i < nev; i++) {
		if (ev[i].type == SC_EV_DRAG) {
			OK(ev[i].dx <= last + 1e-9 && last - ev[i].dx < 45);
			last = ev[i].dx;
		}
	}
	// From the space between the icons.
	look(library, 320, 273);
	clear();
	pinch(1, true);
	frames(3);
	carry(1, 0.05, 0, 0, 10);
	pinch(1, false);
	frames(1);
	SAYS("down drag(begin) drag(move) drag(end) up");
	OK(event(SC_EV_DOWN, 0)->region == region_of(library, "grid"));
	// A plain button that is not in a list: nothing more happens.
	look_region(library, "close");
	clear();
	pinch(1, true);
	frames(3);
	carry(1, 0.05, 0, 0, 10);
	carry(1, -0.05, 0, 0, 10);
	rest(1);
	pinch(1, false);
	frames(1);
	SAYS("down up");
	// It may be the first in its table, and a slider in a list is a slider.
	int popup = add("popup", SC_POPUP, 400, 96);
	region(popup, "all", SC_R_BUTTON, 0, 0, 400, 96);
	DO(sc_show(&c, popup, -1));
	look(popup, 200, 50);
	clear();
	pinch(1, true);
	frames(1);
	carry(1, 0.05, 0, 0, 10);
	pinch(1, false);
	frames(1);
	SAYS("down up");
	OK(event(SC_EV_UP, 0)->node == popup);
	DO(sc_node_regions(&c, popup, NULL, 0));
	region(popup, "list", SC_R_SCROLL, 0, 0, 400, 96);
	region(popup, "slider", SC_R_SLIDER, 100, 20, 200, 56);
	look(popup, 200, 50);
	clear();
	pinch(1, true);
	frames(1);
	carry(1, 0.05, 0, 0, 10);
	OK(event(SC_EV_DRAG, 0)->region == 1 && event(SC_EV_DRAG, -1)->region == 1);
	pinch(1, false);
	frames(1);
	look(popup, 50, 50); // the list is the only thing here
	clear();
	pinch(1, true);
	frames(1);
	carry(1, 0.05, 0, 0, 10);
	OK(event(SC_EV_DOWN, 0)->region == 0 && event(SC_EV_DRAG, -1)->region == 0);
	pinch(1, false);
	frames(1);
	DO(sc_node_regions(&c, popup, NULL, 0)); // nor is there anything else in the table
	region(popup, "list", SC_R_SCROLL, 0, 0, 400, 96);
	look(popup, 50, 50);
	clear();
	pinch(1, true);
	frames(1);
	carry(1, 0.05, 0, 0, 10);
	pinch(1, false);
	frames(1);
	SAYS("down drag(begin) drag(move) drag(end) up");
	DO(sc_hide(&c, popup));
	// A slider.
	DO(sc_show(&c, control, -1));
	look(control, 400, 144);
	clear();
	pinch(1, true);
	frames(3);
	carry(1, 0.04, 0, 0, 10);
	rest(0.2);
	e = event(SC_EV_DRAG, -1);
	point(control, 400, 144, p);
	OK(e->node == control && e->region == region_of(control, "volume"));
	NEAR(e->dx, 0.04 * 0.84 * (1 + 2 * dist(p, in.head.p)) / m, 1e-6);
	pinch(1, false);
	frames(1);
	SAYS("down drag(begin) drag(move) drag(end) up");
	// The content of a window by a controller: where the ray meets the plane, also beyond the edge.
	scene(true);
	double at[3];
	point(win, 600, 400, at);
	aim(1, right_hand, at);
	frames(2);
	clear();
	in.ctrl[1].trigger = 1;
	frames(1);
	point(win, 1500, 350, at);
	aim(1, right_hand, at);
	rest(0.2);
	e = event(SC_EV_DRAG, -1);
	NEAR(e->x, 1500, 1e-6);
	NEAR(e->y, 350, 1e-6);
	NEAR(e->dx, 900, 1e-6);
	NEAR(e->dy, -50, 1e-6);
	// It points away from the plane: the last point counts.
	const double sky[3] = {0, 50, 60};
	aim(1, right_hand, sky);
	frames(2);
	in.ctrl[1].trigger = 0;
	frames(1);
	NEAR(event(SC_EV_DRAG, -1)->x, 1500, 1e-6);
	OK(event(SC_EV_DRAG, -1)->phase == SC_END && count(SC_EV_POINT) == 0);
	// A very short pull counts in full, too.
	scene(true);
	look(win, 640, 400);
	point(win, 640, 400, p);
	clear();
	pinch(1, true);
	frames(1);
	hand_by(1, 0, 0.05, 0);
	frames(1);
	pinch(1, false);
	frames(1);
	e = event(SC_EV_DRAG, -1);
	OK(e->phase == SC_END);
	NEAR(e->dy, -0.05 * 0.84 * (1 + 2 * 1.75) / law(1.75, 0.839), 1e-6);
}

// Which frames of a pull say something: all in the first 0.1 s, then those in which the point has moved.
static void
test_drag_events(void)
{
	for (int i = 0; i < 2; i++) {
		scene(true);
		look(win, 640, 400);
		clear();
		pinch(1, true);
		frames(1);
		hand_by(1, i ? 0 : 0.02, i ? 0.02 : 0, 0);
		frames(1);
		OK(count(SC_EV_DRAG) == 1); // only the beginning
		rest(0.1);
		frames(1); // the last one may still have been on its way
		clear();
		frames(5);
		OK(count(SC_EV_DRAG) == 0); // it rests
		for (int k = 0; k < 5; k++) {
			hand_by(1, i ? 0 : 0.001, i ? 0.001 : 0, 0);
			frames(1);
			OK(count(SC_EV_DRAG) == k + 1 && (i ? ev[k].dx == 0 && ev[k].dy < 0 : ev[k].dx > 0 && ev[k].dy == 0));
		}
		pinch(1, false);
		frames(1);
	}
	// 35 ms between the frames: 0.105 s after the beginning it is there, then it rests.
	scene(true);
	look(win, 640, 400);
	pinch(1, true);
	frames(1);
	hand_by(1, 0.02, 0, 0);
	clear();
	double t0 = now + 0.035;
	for (int i = 0; i < 6; i++) {
		frame_at(t0 + 0.035 * i);
	}
	OK(count(SC_EV_DRAG) == 4);
}

static void
test_focus_by_press(void)
{
	scene(true);
	int a = add_window("a");
	struct sc_pose pose = {.p = {1.2, 1.6, -1.5}, .q = {0, 0, 0, 1}};
	DO(sc_window_set(&c, a, &pose, 0.8));
	OK(c.focus == a);
	look(win, 300, 300);
	clear();
	pinch(1, true);
	frames(1);
	OK(c.focus == win && count(SC_EV_FOCUS) == 1 && event(SC_EV_FOCUS, 0)->node == win);
	pinch(1, false);
	frames(1);
	look_region(bar_of(a), "close");
	click();
	OK(c.focus == a);
	look(win, -5, -5);
	OK(c.hover_corner == 0);
	pinch(1, true);
	frames(1);
	OK(c.focus == win);
	pinch(1, false);
	frames(1);
	look_region(dock, "library");
	click();
	OK(c.focus == win); // panels do not take it
	// When a window goes, the one that was pressed before it comes next, not the one that has come up last.
	int b = add_window("b");
	set_window(win, 30, 0, 1.75);
	set_window(a, 0, 0, 1.75);
	set_window(b, -30, 0, 1.75);
	OK(c.focus == b);
	look(win, 640, 200);
	click();
	look(a, 640, 200);
	click();
	OK(c.focus == a);
	DO(sc_window_min(&c, a, true));
	OK(c.focus == win);
}

// The shell or a program puts a window somewhere or calls it while the user holds something.
static void
test_called_while_held(void)
{
	for (int i = 0; i < 8; i++) {
		scene(true);
		int other = add_window("other"), w = i & 1 ? other : win;
		set_window(other, 35, 0, 1.75);
		look(win, 300, 200);
		clear();
		pinch(1, true);
		frames(2);
		if (i / 2 == 0) {
			DO(sc_window_place(&c, w, -1));
		} else if (i / 2 == 1) {
			set_window(w, 5, 0, 1.75);
		} else if (i / 2 == 2) {
			nod(100, 0); // both are out of view
			frames(1);
			DO(sc_window_raise(&c, w, -1));
			NEAR(dist(c.nodes[w].pose.p, in.head.p), 1.75, 1e-9);
		} else {
			DO(sc_window_raise(&c, w, -1)); // both stay where they are
		}
		bool gone = w == win && i / 2 != 3; // what is held has another place now
		SAYS(gone ? "down up" : "down");
		OK(c.press.active == !gone);
		pinch(1, false);
		frames(1);
		SAYS(gone ? "down up" : "down click");
	}
}

/*
 * Moving windows (3.2).
 */

// Takes hold of the icon in the bar with the right hand.
static void
grab(int window)
{
	look_region(bar_of(window), "move");
	clear();
	pinch(1, true);
	frames(2);
}

static void
let_go(void)
{
	pinch(1, false);
	frames(1);
}

// Two windows that overlap at nearly the same distance do not change places while the head sways.
static void
test_order_steady(void)
{
	scene(false);
	int a = add_window("a"), b = add_window("b");
	set_window(a, 10, 0, 1.700);
	set_window(b, -10, 0, 1.702);
	OK(drawn_before(b, a)); // the nearer one is drawn later
	int turned_round = 0;
	for (int i = 0; i < 300; i++) {
		in.head.p[0] = 0.012 * sin(i * 0.1);
		in.head.p[2] = 0.012 * cos(i * 0.07);
		frames(1);
		turned_round += dist(in.head.p, c.nodes[a].pose.p) > dist(in.head.p, c.nodes[b].pose.p);
		OK(drawn_before(b, a));
	}
	OK(turned_round > 50); // so it would have flickered
	head(0.2, 1.6, 0, 0, 0); // a step to the side: b is 7 cm nearer
	frames(1);
	OK(drawn_before(a, b));
	head(-0.2, 1.6, 0, 0, 0);
	frames(1);
	OK(drawn_before(b, a));
	head(0, 1.6, 0, 0, 0);
	frames(1);
	// Whoever puts a window somewhere finds it in its right place at once.
	set_window(b, -10, 0, 1.695);
	OK(drawn_before(a, b));
	// So does the hand: b ends 7 mm in front of a.
	set_window(b, -10, 0, 1.760);
	OK(drawn_before(b, a));
	grab(b);
	const struct sc_press *p = &c.press;
	double pull[3], way = (1.760 - 1.693) / p->gain;
	direction(-10, 0, pull);
	carry(1, -way * pull[0], -way * pull[1], -way * pull[2], 40);
	rest(0.2);
	let_go();
	NEAR(dist(in.head.p, c.nodes[b].pose.p), 1.693, 1e-3);
	OK(drawn_before(a, b));
	// The same distance, in the same frame: the one that comes later is in front.
	int e = add_window("e"), f = add_window("f");
	set_window(f, 30, 0, 2);
	set_window(e, 30, 0, 2);
	OK(drawn_before(f, e));
	// Panels that let windows step back do not change their order: f would have to go farther than e.
	set_window(e, 0, -2, 1.40);
	set_window(f, 0, -2, 1.45);
	OK(drawn_before(f, e));
	DO(sc_show(&c, library, -1));
	rest(1);
	OK(drawn_before(f, e));
}

static void
test_move_hand(void)
{
	scene(true);
	double held[3], n0[3], centre[3];
	grab(win);
	point(bar, 150, 52, held);
	memcpy(centre, c.nodes[win].pose.p, sizeof(centre));
	neck(n0);
	double gain = dist(held, in.head.p) / dist(in.hand[1].pinch_p, in.head.p);
	OK(gain > 3 && gain < 4);
	carry(1, 0.10, 0.05, -0.02, 20);
	rest(0.2);
	double want[3] = {centre[0] + gain * 0.10, centre[1] + gain * 0.05, centre[2] - gain * 0.02};
	NEAR3(c.nodes[win].pose.p, want, 1e-9);
	// Size and direction go along.
	double d = dist(want, in.head.p);
	NEAR(c.nodes[win].mpdp, law(d, 0.839), 1e-12);
	NEAR(c.nodes[win].law, law(d, 0.839), 1e-12);
	double yaw = deg(atan2(-want[0], -want[2])), e = deg(asin((want[1] - 1.6) / d));
	OK(e < 10);
	FACES(&c.nodes[win].pose, yaw, 0);
	SAYS("down move(begin) move(move)");
	OK(event(SC_EV_WINDOW_MOVE, 0)->node == win && event(SC_EV_WINDOW_MOVE, 0)->by == SC_BY_EYES);
	// The head turns, the hand is still: the window does not move.
	struct sc_pose was = c.nodes[win].pose;
	for (int i = 1; i <= 40; i++) {
		nod(i, -0.5 * i);
		frames(1);
	}
	NEAR3(c.nodes[win].pose.p, was.p, 1e-9);
	// The user walks: it comes along.
	for (int i = 1; i <= 20; i++) {
		in.head.p[0] += 0.02;
		in.head.p[2] -= 0.01;
		hand_by(1, 0.02, 0, -0.01);
		frames(1);
	}
	was.p[0] += 0.4;
	was.p[2] -= 0.2;
	NEAR3(c.nodes[win].pose.p, was.p, 1e-9);
	// Nothing is said while nothing moves.
	clear();
	frames(3);
	OK(nev == 0);
	// The other hand does not matter.
	hand_at(0, -0.2, 1.3, -0.3);
	frames(1);
	pinch(0, true);
	frames(3);
	pinch(0, false);
	frames(3);
	NEAR3(c.nodes[win].pose.p, was.p, 1e-9);
	let_go();
	NEAR3(c.nodes[win].pose.p, was.p, 1e-9);
	SAYS("move(end) up");
	// The frame in which it begins says only that.
	scene(true);
	grab(win);
	hand_by(1, 0.02, 0, 0);
	frames(1);
	OK(count(SC_EV_WINDOW_MOVE) == 1);
	frames(1);
	OK(count(SC_EV_WINDOW_MOVE) == 2);
	let_go();
	// A hand very close to the face counts as 0.2 m away: it does not make the window fly.
	scene(true);
	hand_at(1, 0.05, 1.55, -0.05);
	point(bar, 150, 52, held);
	grab(win);
	carry(1, 0.03, 0, 0, 10);
	rest(0.2);
	NEAR(c.nodes[win].pose.p[0], 0.03 * dist(held, in.head.p) / 0.2, 1e-9);
	let_go();
}

static void
test_move_turns(void)
{
	// The hand is held before the eyes, on the line to the bar, and turns around the head: the window turns by the same angle.
	for (int yaw = 10; yaw <= 40; yaw += 15) {
		scene(true);
		double held[3], at[3];
		point(bar, 150, 52, held);
		double far = dist(held, in.head.p);
		for (int i = 0; i < 3; i++) {
			at[i] = in.head.p[i] + (held[i] - in.head.p[i]) * 0.5 / far;
		}
		hand_at(1, at[0], at[1], at[2]);
		grab(win);
		double r = hypot(at[0], at[2]);
		for (int i = 1; i <= 30; i++) {
			double a = rad(yaw * i / 30.0);
			hand_at(1, -r * sin(a), at[1], -r * cos(a));
			frames(1);
		}
		rest(0.2);
		STANDS(win, yaw, 0, 1.75, 0);
		NEAR(c.nodes[win].mpdp, law(1.75, 0.839), 1e-9);
		let_go();
	}
}

static void
test_move_limits(void)
{
	scene(true);
	double held[3];
	point(bar, 150, 52, held);
	double gain = dist(held, in.head.p) / dist(in.hand[1].pinch_p, in.head.p);
	// 5 cm nearer than 0.45 m: the rubber gives 0.05 x (1 - 1/e).
	grab(win);
	carry(1, 0, 0, (1.75 - 0.40) / gain, 40);
	rest(0.2);
	STANDS(win, 0, 0, 0.45 - 0.05 * (1 - exp(-1)), 0);
	let_go();
	STANDS(win, 0, 0, 0.45, 0);
	NEAR(c.nodes[win].mpdp, law(0.45, 0.839), 1e-12);
	// Pulled into the chest and beyond, then pushed away again: it follows the hand at once.
	scene(true);
	grab(win);
	carry(1, 0, 0, 0.60, 60); // that would be 0.4 m behind the head
	STANDS(win, 0, 0, 0.45 - 0.05 * (1 - exp(-2)), 0);
	carry(1, 0, 0, -0.2 / gain, 20);
	STANDS(win, 0, 0, 0.55, 0);
	let_go();
	// In one frame from before the head to behind it: it stays on its side.
	scene(true);
	grab(win);
	carry(1, -0.05, 0, 0, 10);
	rest(0.2);
	double yaw = deg(atan2(-c.nodes[win].pose.p[0], -c.nodes[win].pose.p[2])), z = -c.nodes[win].pose.p[2];
	OK(yaw > 5);
	carry(1, 0, 0, (z + 0.4) / gain, 1);
	STANDS(win, yaw, 0, 0.45 - 0.05 * (1 - exp(-2)), 0);
	let_go();
	STANDS(win, yaw, 0, 0.45, 0);
	// Pushed away for 12 m, then drawn near by 2 m: what was more than 7.5 m is forgotten.
	scene(true);
	grab(win);
	carry(1, 0, 0, -(12 - 1.75) / gain, 60);
	rest(0.2);
	STANDS(win, 0, 0, 6 + 0.5 * (1 - exp(-3)), 0);
	carry(1, 0, 0, 2 / gain, 20);
	STANDS(win, 0, 0, 5.5, 0);
	let_go();
	// The head comes to where the window stands: there is no side any more, so it goes ahead of the head.
	scene(true);
	double at[3];
	struct sc_pose ctrl;
	point(bar, 150, 52, at);
	aim(1, right_hand, at);
	ctrl = in.ctrl[1].aim;
	frames(2);
	in.ctrl[1].trigger = 1;
	frames(1);
	turned(sc_yaw_deg(ctrl.q) + 2, sc_pitch_deg(ctrl.q), in.ctrl[1].aim.q);
	rest(0.2);
	OK(c.press.is_move);
	in.ctrl[1].aim = ctrl;
	frames(1);
	head(0, 1.6, -1.75, 30, 0);
	NEAR3(c.nodes[win].pose.p, in.head.p, 1e-9);
	frames(1);
	STANDS(win, 30, 0, 0.45 - 0.05 * (1 - exp(-2)), 0);
	in.ctrl[1].trigger = 0;
	frames(1);
	// Half a metre too far.
	scene(true);
	grab(win);
	carry(1, 0, 0, -(6.5 - 1.75) / gain, 60);
	rest(0.2);
	STANDS(win, 0, 0, 6 + 0.5 * (1 - exp(-1)), 0);
	NEAR(c.nodes[win].mpdp, law(6 + 0.5 * (1 - exp(-1)), 0.839), 1e-12);
	let_go();
	STANDS(win, 0, 0, 6, 0);
	// One that is wider by hand keeps its ratio.
	scene(true);
	DO(sc_hide(&c, dock)); // it would be in front of the bar
	struct sc_pose pose = {.p = {0, 1.6, -1.75}, .q = {0, 0, 0, 1}};
	double wide = 1.5 * law(1.75, 0.839);
	DO(sc_window_set(&c, win, &pose, 1280 * wide));
	point(bar, 150, 52, held);
	gain = dist(held, in.head.p) / dist(in.hand[1].pinch_p, in.head.p);
	grab(win);
	carry(1, 0, 0, -1.25 / gain, 40);
	rest(0.2);
	NEAR(c.nodes[win].mpdp, 1.5 * law(3, 0.839), 1e-12);
	NEAR(c.nodes[win].law, law(3, 0.839), 1e-12);
	let_go();
	// Moving ends "fixed".
	DO(sc_window_lock(&c, win, true));
	OK(c.nodes[win].locked && event(SC_EV_LOCKED, -1)->flag);
	grab(win);
	OK(c.nodes[win].locked);
	carry(1, 0.05, 0, 0, 10);
	OK(!c.nodes[win].locked && count(SC_EV_LOCKED) == 1 && !event(SC_EV_LOCKED, 0)->flag && event(SC_EV_LOCKED, 0)->node == win);
	let_go();
	// A program fixes it while the hand has it: it goes on with the hand, and is fixed where it is put down.
	scene(true);
	grab(win);
	carry(1, 0.05, 0, 0, 10);
	DO(sc_window_lock(&c, win, true));
	struct sc_pose then = c.nodes[win].pose;
	carry(1, 0.05, 0, 0, 10);
	OK(c.press.is_move && dist(c.nodes[win].pose.p, then.p) > 0.05);
	let_go();
	then = c.nodes[win].pose;
	head(0, 1.6, 0, 60, 0);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	OK(c.nodes[win].locked && count(SC_EV_LOCKED) == 1);
	NEAR3(c.nodes[win].pose.p, then.p, 1e-9);
}

static void
test_move_begins_softly(void)
{
	// Nothing moves until the hand has gone 15 mm. The window catches up with it within 0.1 s, without a jump.
	scene(true);
	grab(win);
	double last = 0, most = 0;
	for (int i = 0; i < 40; i++) { // 0.3 m/s; the window goes 3.4 times as fast, 14 mm in each frame
		carry(1, 0.3 * FRAME, 0, 0, 1);
		double x = c.nodes[win].pose.p[0];
		most = fmax(most, x - last);
		last = x;
	}
	OK(last > 0.5 && most < 0.035); // a jump would have been 60 mm
	let_go();
	// The way it goes, when the hand makes 5 cm at once and stops.
	scene(true);
	grab(win);
	double held[3], t0 = now + FRAME;
	point(bar, 150, 52, held);
	double way = 0.05 * dist(held, in.head.p) / dist(in.hand[1].pinch_p, in.head.p);
	hand_by(1, 0.05, 0, 0);
	frame_at(t0);
	NEAR(c.nodes[win].pose.p[0], 0, 1e-9);
	frame_at(t0 + 0.03);
	NEAR(c.nodes[win].pose.p[0], bezier(0.3) * way, 1e-5);
	frame_at(t0 + 0.07);
	NEAR(c.nodes[win].pose.p[0], bezier(0.7) * way, 1e-5);
	frame_at(t0 + 0.1);
	NEAR(c.nodes[win].pose.p[0], way, 1e-9);
	let_go();
}

static void
test_move_controller(void)
{
	scene(true);
	double at[3];
	point(bar, 150, 52, at);
	aim(1, right_hand, at);
	frames(2);
	clear();
	in.ctrl[1].trigger = 1;
	frames(2);
	SAYS("down");
	double far = dist(right_hand, at), centre[3], q[4], v[3], to[3];
	memcpy(centre, c.nodes[win].pose.p, sizeof(centre));
	// It turns by 20 degrees to the left: the held point goes along on its circle, the window by the same way.
	memcpy(q, in.ctrl[1].aim.q, sizeof(q));
	double yaw0 = sc_yaw_deg(q), pitch0 = sc_pitch_deg(q);
	for (int i = 1; i <= 20; i++) {
		turned(yaw0 + i, pitch0, in.ctrl[1].aim.q);
		frames(1);
	}
	rest(0.2);
	direction(yaw0 + 20, pitch0, v);
	for (int i = 0; i < 3; i++) {
		to[i] = centre[i] + right_hand[i] + far * v[i] - at[i];
	}
	NEAR3(c.nodes[win].pose.p, to, 1e-9);
	NEAR(c.nodes[win].mpdp, law(dist(to, in.head.p), 0.839), 1e-12);
	// The head may turn as it likes.
	nod(30, 10);
	frames(5);
	NEAR3(c.nodes[win].pose.p, to, 1e-9);
	nod(0, 0);
	// The stick: e^(1.2 x 0.5) times as far after a second at half way.
	in.ctrl[1].stick_y = 0.5;
	rest(1);
	in.ctrl[1].stick_y = 0.15; // not enough
	rest(1);
	double longer = far * exp(0.6);
	for (int i = 0; i < 3; i++) {
		to[i] = centre[i] + right_hand[i] + longer * v[i] - at[i];
	}
	NEAR3(c.nodes[win].pose.p, to, 1e-6);
	// It draws near in the same way.
	in.ctrl[1].stick_y = -0.5;
	rest(0.75);
	in.ctrl[1].stick_y = 0;
	longer = far * exp(0.6 - 0.45);
	for (int i = 0; i < 3; i++) {
		to[i] = centre[i] + right_hand[i] + longer * v[i] - at[i];
	}
	NEAR3(c.nodes[win].pose.p, to, 1e-6);
	// 0.2 is where it begins, and more than 1 is 1.
	in.ctrl[1].stick_y = 0.19;
	frames(10);
	NEAR3(c.nodes[win].pose.p, to, 1e-6);
	in.ctrl[1].stick_y = 0.21;
	frames(10);
	OK(dist(c.nodes[win].pose.p, to) > 0.05);
	longer *= exp(1.2 * 0.21 * 10 * FRAME);
	in.ctrl[1].stick_y = -7;
	rest(0.25);
	in.ctrl[1].stick_y = 0;
	longer *= exp(-1.2 * 0.25);
	for (int i = 0; i < 3; i++) {
		to[i] = centre[i] + right_hand[i] + longer * v[i] - at[i];
	}
	NEAR3(c.nodes[win].pose.p, to, 1e-6);
	// Not farther than the limit, however long it is pushed; and back at once.
	in.ctrl[1].stick_y = 1;
	rest(5);
	double d = dist(c.nodes[win].pose.p, in.head.p);
	OK(d > 6 && d < 6.5);
	in.ctrl[1].stick_y = -1;
	rest(0.5);
	OK(dist(c.nodes[win].pose.p, in.head.p) < d * 0.65);
	in.ctrl[1].stick_y = -1;
	rest(6);
	d = dist(c.nodes[win].pose.p, in.head.p);
	OK(d < 0.45 && d > 0.40);
	in.ctrl[1].trigger = 0;
	frames(1);
	SAYS("down move(begin) move(move) move(end) up");
	NEAR(dist(c.nodes[win].pose.p, in.head.p), 0.45, 1e-9);
	// The stick alone moves it as well.
	scene(true);
	point(bar, 150, 52, at);
	aim(1, right_hand, at);
	frames(2);
	clear();
	in.ctrl[1].trigger = 1;
	frames(2);
	in.ctrl[1].stick_y = 1;
	rest(0.3);
	in.ctrl[1].trigger = 0;
	frames(1);
	SAYS("down move(begin) move(move) move(end) up");
	OK(dist(c.nodes[win].pose.p, in.head.p) > 2.2);
	// At arm's length the controller is farther away than a window can come. Pulled there for long, it goes back at once.
	const double arm[3] = {0.2, 1.3, -0.55};
	scene(true);
	point(bar, 150, 52, at);
	aim(1, arm, at);
	frames(2);
	in.ctrl[1].trigger = 1;
	frames(2);
	in.ctrl[1].stick_y = -1;
	rest(8);
	d = dist(c.nodes[win].pose.p, in.head.p);
	OK(d < 0.8);
	in.ctrl[1].stick_y = 1;
	rest(1);
	OK(dist(c.nodes[win].pose.p, in.head.p) > d + 0.1);
	// One long frame is not a long push.
	d = dist(c.nodes[win].pose.p, in.head.p);
	frame_at(now + 3);
	OK(dist(c.nodes[win].pose.p, in.head.p) < d * 1.2 && c.press.active);
}

static void
test_move_dock(void)
{
	scene(false);
	look(dock, 300, 15); // the plate between the icons
	double p[3];
	point(dock, 300, 15, p);
	double gain = dist(p, in.head.p) / dist(in.hand[1].pinch_p, in.head.p);
	clear();
	pinch(1, true);
	frames(2);
	struct sc_pose was = c.nodes[dock].pose;
	carry(1, 0, 0.1, 0, 20);
	rest(0.2);
	double want[3] = {was.p[0], was.p[1] + gain * 0.1, was.p[2]}, d = dist(want, in.head.p), e = deg(asin((want[1] - 1.6) / d));
	NEAR3(c.nodes[dock].pose.p, want, 1e-9);
	FACES(&c.nodes[dock].pose, 0, e); // always fully towards the head
	NEAR(c.nodes[dock].mpdp, law(d, 0.839), 1e-12);
	let_go();
	SAYS("down move(begin) move(move) move(end) up");
	OK(event(SC_EV_WINDOW_MOVE, 0)->node == dock && !c.nodes[dock].upper);
	// Next time it is below again.
	DO(sc_hide(&c, dock));
	DO(sc_show(&c, dock, -1));
	STANDS(dock, 0, -31, 1.765, -31);
	// Above the direction of the head: it belongs up there from now on.
	for (int i = 0; i < 2; i++) {
		scene(false);
		head(0, 1.6, 0, 0, -20);
		frames(1);
		look(dock, 300, 15);
		point(dock, 300, 15, p);
		gain = dist(p, in.head.p) / dist(in.hand[1].pinch_p, in.head.p);
		pinch(1, true);
		frames(2);
		// Straight up to 21 or 19 degrees below the horizon; the head looks to -20.
		double y = -tan(rad(i ? 19 : 21)) * 1.765 * cos(rad(31)) + 1.765 * sin(rad(31));
		carry(1, 0, y / gain, 0, 40);
		rest(0.2);
		let_go();
		OK(c.nodes[dock].upper == (i == 1));
		head(0, 1.6, 0, 30, 0);
		DO(sc_recenter(&c, SC_BY_PROGRAM));
		OK(i || c.nodes[dock].pose.p[1] < 1.6);
		frames(1);
		DO(sc_recenter(&c, SC_BY_PROGRAM));
		STANDS(dock, 30, i ? 25 : -31, 1.765, i ? 25 : -31);
	}
	// The head is raised: 25 degrees above it.
	head(0, 1.6, 0, 0, 30);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(dock, 0, 55, 1.765, 55);
}

static void
test_move_keyboard(void)
{
	scene(true);
	int k = add("keyboard", SC_KEYBOARD, 744, 400);
	region(k, "a", SC_R_BUTTON, 0, 0, 744, 320);
	region(k, "move", SC_R_MOVE, 300, 340, 144, 56);
	DO(sc_show(&c, k, -1));
	hand_at(1, 0.4, 1.1, -0.3); // not so close to it that it takes hold of what it is at (5.5)
	look_region(k, "move");
	clear();
	pinch(1, true);
	frames(2);
	struct sc_pose was = c.nodes[k].pose;
	double e = deg(asin((was.p[1] - 1.6) / 0.45));
	carry(1, 0, sin(rad(e)) * 0.2, -cos(rad(e)) * 0.2, 20); // away from the head; the hand is farther than the keyboard: 1 to 1
	rest(0.2);
	STANDS(k, 0, e, 0.65, e);
	NEAR(c.nodes[k].mpdp, law(0.65, 0.839), 1e-12);
	let_go();
	OK(event(SC_EV_WINDOW_MOVE, 0)->node == k);
	// It is remembered.
	DO(sc_hide(&c, k));
	DO(sc_show(&c, k, -1));
	STANDS(k, 0, e, 0.65, e);
	// The limits are 0.30 and 1.0 m.
	look_region(k, "move");
	pinch(1, true);
	frames(2);
	carry(1, 0, sin(rad(e)) * 0.6, -cos(rad(e)) * 0.6, 40);
	rest(0.2);
	OK(dist(c.nodes[k].pose.p, in.head.p) > 1.0 && dist(c.nodes[k].pose.p, in.head.p) < 1.06);
	let_go();
	NEAR(dist(c.nodes[k].pose.p, in.head.p), 1.0, 1e-9);
	look_region(k, "move");
	pinch(1, true);
	frames(2);
	carry(1, 0, -sin(rad(e)) * 0.8, cos(rad(e)) * 0.8, 40);
	rest(0.2);
	OK(dist(c.nodes[k].pose.p, in.head.p) < 0.30 && dist(c.nodes[k].pose.p, in.head.p) > 0.25);
	let_go();
	NEAR(dist(c.nodes[k].pose.p, in.head.p), 0.30, 1e-9);
	// The window with the focus goes somewhere else, the keyboard comes after it when it is put down.
	was = c.nodes[k].pose;
	grab(win);
	carry(1, 0.20, 0, 0, 20);
	rest(0.2);
	NEAR3(c.nodes[k].pose.p, was.p, 0);
	let_go();
	double yaw = deg(atan2(-c.nodes[win].pose.p[0], -c.nodes[win].pose.p[2]));
	OK(yaw < -10);
	NEAR(deg(atan2(-c.nodes[k].pose.p[0], -c.nodes[k].pose.p[2])), yaw, 1e-6);
}

/*
 * Changing the size of a window (3.3).
 */

static void
look_corner(int window, int k)
{
	look(window, k & 1 ? c.nodes[window].w_dp : 0, k & 2 ? c.nodes[window].h_dp : 0);
}

static void
test_resize(void)
{
	const double m = law(1.75, 0.839);
	for (int k = 0; k < 4; k++) {
		double right = k & 1 ? 1 : -1, up = k & 2 ? -1 : 1, p[3];
		scene(true);
		look_corner(win, k);
		OK(c.hover_node == win && c.hover_corner == k && event(SC_EV_HOVER, -1)->corner == k);
		point(win, k & 1 ? 1280 : 0, k & 2 ? 800 : 0, p);
		double gain = dist(p, in.head.p) / dist(in.hand[1].pinch_p, in.head.p);
		struct sc_pose was = c.nodes[win].pose;
		clear();
		pinch(1, true);
		rest(1); // held still, it means nothing
		SAYS("");
		carry(1, 0.03 * right, 0.02 * up, 0, 40);
		rest(0.3);
		SAYS("resize(begin) resize(move)");
		DO(sc_node_size(&c, win, 1280, 800)); // the display has only now got the size of a moment ago
		pinch(1, false);
		frames(1);
		SAYS("resize(begin) resize(move) resize(end)");
		// The corner goes along with the hand, the middle stays: the window grows by twice the way.
		double w = 1280 + 2 * 0.03 * gain / m, h = 800 + 2 * 0.02 * gain / m;
		const struct sc_event *e = event(SC_EV_WINDOW_RESIZE, -1);
		OK(e->corner == k && event(SC_EV_WINDOW_RESIZE, 0)->corner == k && event(SC_EV_HOVER, 0)->corner <= 0);
		NEAR(e->w_dp, w, 1 + 1e-6);
		NEAR(e->h_dp, h, 1 + 1e-6);
		OK(e->w_dp == c.nodes[win].w_dp && e->h_dp == c.nodes[win].h_dp && e->node == win && e->phase == SC_END);
		NEAR3(c.nodes[win].pose.p, was.p, 0);
		NEAR(c.nodes[win].mpdp, m, 1e-12);
		// Never more than one change in 0.2 s, only real changes, only even numbers.
		double t = 0, lw = 0, lh = 0;
		for (int i = 0; i < nev; i++) {
			if (ev[i].type == SC_EV_WINDOW_RESIZE && ev[i].phase != SC_END) {
				OK(ev[i].t - t >= 0.2 - 1e-9);
				OK(fabs(ev[i].w_dp - lw) >= 2 || fabs(ev[i].h_dp - lh) >= 2);
				OK(fmod(ev[i].w_dp, 2) == 0 && fmod(ev[i].h_dp, 2) == 0);
				t = ev[i].t;
				lw = ev[i].w_dp;
				lh = ev[i].h_dp;
			}
		}
		// The bar and the dot at the corner go along.
		struct sc_pose drawn;
		double got;
		sc_node_drawn(&c, bar, &drawn, &got);
		NEAR(drawn.p[1], 1.6 - c.nodes[win].h_dp / 2 * m - 52 * m, 1e-9);
	}
}

// Whoever pinches at a corner and does not pull means what lies under it (3.3).
static void
test_corner_click(void)
{
	static const struct {
		double x, y, seconds;
		bool eyes, clicks;
	} t[] = {{12, 10, 0.1, true, true},       {0.5, 799.5, 0.1, true, true}, {-3, 10, 0.1, true, false}, {12, 803, 0.1, true, false},
	         {1270, 60, 0.74, true, true},    {1270, 60, 0.76, true, false}, {60, 790, 0.44, false, true},
	         {60, 790, 0.46, false, false}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		int a = add_window("a");
		struct sc_pose aside = {.p = {1.5, 1.6, 0}, .q = {0, -sqrt(0.5), 0, sqrt(0.5)}};
		DO(sc_window_set(&c, a, &aside, 1));
		DO(sc_show(&c, library, -1));
		DO(sc_hide(&c, library));
		rest(0.4);
		if (t[i].eyes) {
			look(win, t[i].x, t[i].y);
		} else {
			double at[3];
			point(win, t[i].x, t[i].y, at);
			aim(1, right_hand, at);
			frames(2);
		}
		OK(c.hover_node == win && c.hover_corner >= 0);
		clear();
		pinch(1, t[i].eyes);
		in.ctrl[1].trigger = t[i].eyes ? 0 : 1;
		double t0 = now + FRAME;
		frame_at(t0);
		frame_at(t0 + t[i].seconds - 0.001);
		SAYS("");
		OK(c.focus == win);
		pinch(1, false);
		in.ctrl[1].trigger = 0;
		frame_at(t0 + t[i].seconds);
		SAYS(t[i].clicks ? "down click" : "");
		if (t[i].clicks) {
			for (int k = 0; k < 2; k++) {
				const struct sc_event *e = event(k ? SC_EV_CLICK : SC_EV_DOWN, 0);
				OK(e->node == win && e->region == -1 && e->corner == -1 && e->by == (t[i].eyes ? SC_BY_EYES : SC_BY_CTRL_RIGHT));
				NEAR(e->x, t[i].x, 1e-6);
				NEAR(e->y, t[i].y, 1e-6);
			}
		}
		OK(c.nodes[win].w_dp == 1280 && c.nodes[win].h_dp == 800);
	}
	// The hand is lost: nothing.
	scene(true);
	look(win, 12, 10);
	clear();
	pinch(1, true);
	frames(2);
	in.hand[1].tracked = false;
	rest(0.3);
	SAYS("");
	OK(!c.press.active);
}

static void
test_resize_limits(void)
{
	// The held corner goes on: 20 % below the smallest, 30 % above the largest; when it is let go the limits hold.
	static const struct {
		double way, w, h, w_end, h_end;
	} t[] = {{-0.40, 256, 144, 320, 180}, {0.60, 2662, 1996, 2048, 1536}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		look_corner(win, 1);
		pinch(1, true);
		frames(2);
		clear();
		carry(1, t[i].way, t[i].way, 0, 40);
		rest(0.5);
		OK(c.nodes[win].w_dp == t[i].w && c.nodes[win].h_dp == t[i].h);
		pinch(1, false);
		frames(1);
		OK(c.nodes[win].w_dp == t[i].w_end && c.nodes[win].h_dp == t[i].h_end);
		OK(event(SC_EV_WINDOW_RESIZE, -1)->w_dp == t[i].w_end);
	}
	// A controller: the corner stays on the ray, also when the window is larger than it should be for its distance. The
	// zone and the dot are measured by the size rule: 28 dp are 14 of its own here.
	scene(true);
	struct sc_pose pose = {.p = {0, 1.6, -1.75}, .q = {0, 0, 0, 1}};
	double m = 2 * law(1.75, 0.839), at[3], x, y;
	int r, corner;
	DO(sc_hide(&c, dock));
	DO(sc_window_set(&c, win, &pose, 1280 * m));
	for (int i = 0; i < 2; i++) {
		const double p[3] = {(640 + (i ? 14.1 : 13.9)) * m, 1.6 - 400 * m, -1.75};
		const double v[3] = {p[0] - in.head.p[0], p[1] - in.head.p[1], p[2] - in.head.p[2]};
		OK(sc_pick(&c, in.head.p, v, &r, &corner, &x, &y) == (i ? -1 : win) && corner == (i ? -1 : 3));
	}
	point(win, 1285, 805, at);
	aim(1, right_hand, at);
	frames(2);
	OK(c.hover_corner == 3);
	clear();
	in.ctrl[1].trigger = 1;
	frames(1);
	point(win, 1385, 855, at);
	aim(1, right_hand, at);
	rest(0.5);
	in.ctrl[1].trigger = 0;
	frames(1);
	SAYS("resize(begin) resize(move) resize(end)");
	NEAR(c.nodes[win].w_dp, 1480, 1e-9);
	NEAR(c.nodes[win].h_dp, 900, 1e-9);
	OK(event(SC_EV_WINDOW_RESIZE, 0)->by == SC_BY_CTRL_RIGHT);
	// 2 dp are a change, in either direction; less is none. The next one may come after exactly 0.2 s.
	scene(true);
	point(win, 1285, 805, at);
	aim(1, right_hand, at);
	frames(2);
	in.ctrl[1].trigger = 1;
	frames(1);
	static const double step[][4] = {{1335, 855, 1380, 900}, {1336, 855, 1382, 900}, {1336, 856, 1382, 902}, {1336.4, 856.4, 0, 0}};
	double corner_at[COUNT(step)][3];
	for (int i = 0; i < COUNT(step); i++) {
		point(win, step[i][0], step[i][1], corner_at[i]);
	}
	aim(1, right_hand, corner_at[0]);
	clear();
	frames(1);
	OK(nev == 1 && event(SC_EV_WINDOW_RESIZE, 0)->phase == SC_BEGIN);
	for (int i = 0; i < COUNT(step); i++) {
		double begin = now;
		aim(1, right_hand, corner_at[i]);
		frame_at(begin + 0.199);
		OK(nev == 1 + i);
		frame_at(begin + 0.2);
		if (step[i][2] > 0) {
			OK(nev == 2 + i && ev[nev - 1].w_dp == step[i][2] && ev[nev - 1].h_dp == step[i][3]);
		} else {
			OK(nev == 1 + i);
		}
	}
}

/*
 * Out of sight (5.3), and what goes away while it is held.
 */

// The place of the first event of a type after place i, or -1.
static int
after(int i, enum sc_event_type type)
{
	while (++i < nev) {
		if (ev[i].type == type) {
			return i;
		}
	}
	return -1;
}

static void
pull_list(void)
{
	DO(sc_show(&c, library, -1));
	look_region(library, "app:1");
	clear();
	pinch(1, true);
	frames(3);
	carry(1, -0.08, 0, 0, 10);
}

static void
test_hand_lost(void)
{
	scene(true);
	pull_list();
	in.hand[1].tracked = false;
	double t0 = now;
	frame_at(t0 + 0.05);
	frame_at(t0 + 0.099);
	OK(c.press.active);
	in.hand[1].tracked = true;
	carry(1, -0.08, 0, 0, 10);
	OK(c.press.active);
	in.hand[1].tracked = false;
	t0 = now;
	frame_at(t0 + 0.05);
	frame_at(t0 + 0.099);
	SAYS("down drag(begin) drag(move)");
	frame_at(t0 + 0.101);
	SAYS("down drag(begin) drag(move) drag(cancel) up");
	OK(!event(SC_EV_UP, 0)->flag);
	// It comes back closed: it has to be seen open first (5.1).
	in.hand[1].tracked = true;
	clear();
	frames(10);
	SAYS("");
	pinch(1, false);
	frames(1);
	click();
	SAYS("down click");
	// One very long frame loses nothing by itself.
	look_region(library, "app:1");
	clear();
	pinch(1, true);
	frames(1);
	frame_at(now + 0.5);
	pinch(1, false);
	frames(1);
	SAYS("down click");
	// A press, a long press, a window, a corner.
	for (int i = 0; i < 4; i++) {
		scene(true);
		if (i == 3) {
			look_corner(win, 0);
		} else if (i == 2) {
			look_region(bar, "move");
		} else {
			look(win, 300, 300);
		}
		clear();
		pinch(1, true);
		rest(i == 1 ? 0.9 : 0.1);
		if (i >= 2) {
			carry(1, 0.06, 0, 0, 20);
			rest(0.2);
		}
		struct sc_pose was = c.nodes[win].pose;
		in.hand[1].tracked = false;
		hand_by(1, 9, 9, 9);
		in.hand[1].tracked = false;
		rest(0.2);
		static const char *const want[] = {"down up", "down long up", "down move(begin) move(move) move(end) up",
		                                   "resize(begin) resize(move) resize(end)"};
		SAYS(want[i]);
		OK(i >= 2 || !event(SC_EV_UP, 0)->flag);
		NEAR3(c.nodes[win].pose.p, was.p, 1e-9);
	}
	// A controller.
	scene(true);
	double at[3];
	point(win, 600, 400, at);
	aim(1, right_hand, at);
	frames(2);
	clear();
	in.ctrl[1].trigger = 1;
	frames(1);
	point(win, 700, 400, at);
	aim(1, right_hand, at);
	frames(2);
	in.ctrl[1].tracked = false;
	t0 = now;
	frame_at(t0 + 0.05);
	frame_at(t0 + 0.099);
	OK(c.press.active);
	frame_at(t0 + 0.101);
	SAYS("down drag(begin) drag(move) drag(cancel) up");
	// It is found again in time.
	in.ctrl[1].tracked = true;
	in.ctrl[1].trigger = 0;
	frames(2);
	clear();
	in.ctrl[1].trigger = 1;
	frames(1);
	in.ctrl[1].tracked = false;
	frames(4);
	in.ctrl[1].tracked = true;
	frames(1);
	OK(c.press.active);
	in.ctrl[1].trigger = 0;
	frames(1);
	SAYS("down click");
}

static void
test_head_lost(void)
{
	scene(true);
	DO(sc_show(&c, library, -1));
	pull_list();
	in.head_valid = false;
	frames(1);
	SAYS("down drag(begin) drag(move) drag(cancel) up");
	OK(!c.head_ok && c.hover_node == -1 && c.pointer == SC_BY_NONE && c.nodes[library].visible);
	struct sc_pose was = c.head;
	head(5, 5, 5, 90, 0);
	in.head_valid = false;
	rest(1);
	NEAR3(c.head.p, was.p, 0); // the last place it was seen
	pinch(1, false);
	frames(1);
	clear();
	click();
	OK(nev == 0);
	head(0, 1.6, 0, 0, 0);
	in.head_valid = true;
	frames(1);
	OK(c.hover_node == library);
	click();
	SAYS("down click");
}

static void
test_gone_while_held(void)
{
	// The press ends first, then nothing is lit, then the node goes.
	for (int i = 0; i < 4; i++) {
		scene(true);
		pull_list();
		if (i == 0) {
			DO(sc_hide(&c, library));
		} else if (i == 1) {
			DO(sc_node_remove(&c, library));
		} else if (i == 2) {
			DO(sc_show(&c, control, -1));
		} else {
			DO(sc_room(&c, true, SC_BY_KEY));
		}
		SAYS("down drag(begin) drag(move) drag(cancel) up");
		int end = after(-1, SC_EV_UP), dark = after(end, SC_EV_HOVER), off = after(dark, SC_EV_SHOWN);
		OK(end > 0 && dark > end && off > dark && ev[dark].node == -1 && !ev[off].flag);
		OK(ev[end].node == library && !c.press.active && c.hover_node == -1);
		clear();
		rest(1);
		pinch(1, false);
		frames(3);
		SAYS("");
	}
	// The user has the view reset while something is held: that is no click.
	scene(true);
	look(win, 300, 200);
	clear();
	pinch(1, true);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	pinch(1, false);
	frames(1);
	SAYS("down up");
	// The bar is hung on another window; what is being moved goes.
	scene(true);
	int second = add_window("second");
	set_window(second, 35, 0, 1.75);
	grab(win);
	carry(1, 0.05, 0, 0, 10);
	DO(sc_node_attach(&c, bar, second, 0, 0, SC_BELOW, 0));
	DO(sc_hide(&c, dock)); // something else changes
	OK(c.press.active && c.press.target == win && c.nodes[bar].visible);
	DO(sc_node_remove(&c, win));
	SAYS("down move(begin) move(move) move(end) up");
	OK(!c.press.active && c.nodes[bar].visible);
	let_go();
	// A window that is being moved.
	for (int i = 0; i < 6; i++) {
		scene(true);
		int other = add_window("other");
		grab(win);
		carry(1, 0.05, 0, 0, 10);
		if (i == 0) {
			DO(sc_window_min(&c, win, true));
		} else if (i == 1) {
			DO(sc_node_remove(&c, win));
		} else if (i == 2) {
			DO(sc_node_remove(&c, bar));
		} else if (i == 3) {
			DO(sc_window_place(&c, other, -1));
			DO(sc_window_only(&c, other));
		} else if (i == 4) {
			DO(sc_recenter(&c, SC_BY_KEY));
		} else {
			DO(sc_window_place(&c, win, -1));
		}
		SAYS("down move(begin) move(move) move(end) up");
		OK(!c.press.active);
		let_go();
	}
	// A corner.
	scene(true);
	look_corner(win, 0);
	clear();
	pinch(1, true);
	carry(1, 0.05, 0, 0, 10);
	DO(sc_node_remove(&c, win));
	SAYS("resize(begin) resize(end)");
	OK(c.focus == -1 && c.hover_node == -1 && c.nodes[bar].parent == -1 && !c.nodes[bar].visible);
}

/*
 * Hands (5.1).
 */

static void
test_pinch(void)
{
	static const double strength[][2] = {{0.025, 0.040}, {0.015, 0.030}, {0.010, 0.022}};
	for (int i = 0; i < COUNT(strength); i++) {
		double close = strength[i][0], open = strength[i][1];
		scene(false);
		c.cfg.pinch_close_m = close;
		c.cfg.pinch_open_m = open;
		look_region(dock, "library");
		clear();
		in.hand[1].pinch_m = close + 0.0005;
		frames(3);
		SAYS("");
		in.hand[1].pinch_m = close - 0.0005;
		frames(3);
		SAYS("down");
		in.hand[1].pinch_m = open - 0.0005;
		frames(3);
		in.hand[1].pinch_m = close - 0.0005;
		frames(3);
		SAYS("down");
		in.hand[1].pinch_m = open + 0.0005;
		frames(1);
		SAYS("down click");
		// Not wide enough open: the next closing is none.
		in.hand[1].pinch_m = open - 0.0005;
		frames(1);
		in.hand[1].pinch_m = close - 0.0005;
		frames(1);
		SAYS("down click down");
	}
	// Both hands in the same frame: the left one. The other one does not count until it has opened again.
	scene(false);
	look_region(dock, "library");
	hand_at(0, -0.2, 1.25, -0.35);
	frames(2);
	clear();
	pinch(0, true);
	pinch(1, true);
	frames(1);
	OK(c.press.active && c.press.hand == 0);
	pinch(1, false);
	frames(2);
	pinch(1, true);
	frames(2);
	SAYS("down");
	pinch(0, false);
	frames(5);
	SAYS("down click");
	pinch(1, false);
	frames(1);
	click();
	SAYS("down click down click");
	pinch(0, true);
	frames(1);
	pinch(0, false);
	frames(1);
	SAYS("down click down click down click");
	// A hand that comes into sight closed.
	in.hand[1].tracked = false;
	rest(0.3);
	in.hand[1].tracked = true;
	pinch(1, true);
	clear();
	rest(0.5);
	SAYS("");
	pinch(1, false);
	frames(1);
	click();
	SAYS("down click");
}

// The fingers open during one long frame. Nobody knows when: that does not make a long press (4.4).
static void
test_long_frame(void)
{
	for (int i = 0; i < 8; i++) { // a pinch and a trigger, in the middle of a window and at its corner; the last four: lost at the end
		scene(true);
		double at[3], x = i & 2 ? 12 : 640, y = i & 2 ? 10 : 400;
		if (i & 1) {
			point(win, x, y, at);
			aim(1, right_hand, at);
			frames(2);
		} else {
			look(win, x, y);
		}
		clear();
		pinch(1, !(i & 1));
		in.ctrl[1].trigger = i & 1;
		frames(1);
		pinch(1, false);
		in.ctrl[1].trigger = 0;
		bool *seen = i & 1 ? &in.ctrl[1].tracked : &in.hand[1].tracked;
		*seen = i < 4;
		frame_at(now + 1);
		*seen = true;
		frames(1);
		SAYS("down click");
		OK(event(SC_EV_CLICK, 0)->node == win);
	}
}

/*
 * Fingers that touch, hands that take hold (5.5).
 */

static int keys; // the keyboard

// The place in front of a point of a node.
static void
above(int node, double x, double y, double depth, double out[3])
{
	struct sc_pose pose;
	double m;
	sc_node_drawn(&c, node, &pose, &m);
	const double v[3] = {(x - c.nodes[node].w_dp / 2) * m, (c.nodes[node].h_dp / 2 - y) * m, depth};
	rotate(pose.q, v, out);
	for (int i = 0; i < 3; i++) {
		out[i] += pose.p[i];
	}
}

// The tip of the index finger is there, the thumb 6 cm behind it.
static void
tip_at(int hand, int node, double x, double y, double depth)
{
	above(node, x, y, depth, in.hand[hand].tip);
	above(node, x, y, depth + 0.03, in.hand[hand].pinch_p);
	in.hand[hand].tracked = in.hand[hand].tip_valid = true;
}

static struct
{
	double x, y, depth;
} finger[2]; // where they are

static void
put_finger(int hand, int node, double x, double y, double depth)
{
	finger[hand].x = x;
	finger[hand].y = y;
	finger[hand].depth = depth;
	tip_at(hand, node, x, y, depth);
	frames(1);
}

// It goes on to there in a straight line, at this speed (m/s); the last step may be a shorter one.
static void
finger_to(int hand, int node, double x, double y, double depth, double speed)
{
	double m = c.nodes[node].mpdp, dx = x - finger[hand].x, dy = y - finger[hand].y, dz = depth - finger[hand].depth;
	double x0 = finger[hand].x, y0 = finger[hand].y, z0 = finger[hand].depth;
	double steps = hypot(hypot(dx * m, dy * m), dz) / (speed * FRAME);
	for (int i = 1; i < steps + 1 - 1e-6; i++) {
		double part = i < steps ? i / steps : 1;
		put_finger(hand, node, x0 + dx * part, y0 + dy * part, z0 + dz * part);
	}
}

static void
dive(int hand, double depth, double speed) // straight in or out
{
	finger_to(hand, keys, finger[hand].x, finger[hand].y, depth, speed);
}

// A keyboard with two keys, and the eyes on it.
static void
touch_scene(void)
{
	scene(true);
	keys = add("keyboard", SC_KEYBOARD, 744, 400);
	region(keys, "a", SC_R_BUTTON, 0, 0, 370, 320);
	region(keys, "b", SC_R_BUTTON, 374, 0, 370, 320);
	region(keys, "move", SC_R_MOVE, 300, 340, 144, 56);
	region(keys, "plate", SC_R_AREA, 0, 340, 200, 56);
	DO(sc_show(&c, keys, -1));
	hand_at(0, -0.4, 1.0, -0.2);
	hand_at(1, 0.4, 1.0, -0.2);
	look(keys, 372, 160);
	clear();
}

static bool
lit(int node, const char *name)
{
	return c.hover_node == node && c.hover_region == region_of(node, name);
}

static void
test_touch_near(void)
{
	touch_scene();
	OK(c.pointer == SC_BY_EYES);
	put_finger(1, keys, 100, 100, 0.0455);
	frames(5);
	OK(c.pointer == SC_BY_EYES && !c.near[1].near);
	put_finger(1, keys, 100, 100, 0.0445);
	OK(c.pointer == SC_BY_TOUCH_RIGHT && lit(keys, "a")); // in the same frame, and not what the eyes look at
	OK(event(SC_EV_HOVER, -1)->by == SC_BY_TOUCH_RIGHT);
	put_finger(1, keys, 600, 100, 0.03);
	OK(lit(keys, "b"));
	put_finger(1, keys, 600, 100, 0.0495);
	OK(c.pointer == SC_BY_TOUCH_RIGHT && lit(keys, "b"));
	put_finger(1, keys, 600, 100, 0.0505);
	OK(c.pointer == SC_BY_EYES);
	put_finger(1, keys, 600, 100, 0.047);
	OK(c.pointer == SC_BY_EYES);
	SAYS("");
	// The other hand in the same way, and the closer one of two.
	put_finger(0, keys, 100, 100, 0.03);
	OK(c.pointer == SC_BY_TOUCH_LEFT && lit(keys, "a"));
	put_finger(1, keys, 600, 100, 0.02);
	OK(c.pointer == SC_BY_TOUCH_RIGHT && lit(keys, "b"));
	put_finger(0, keys, 100, 100, 0.01);
	OK(c.pointer == SC_BY_TOUCH_LEFT && lit(keys, "a"));
	// Beside the edge a hand is close as well, but its finger is not in front of anything.
	touch_scene();
	put_finger(1, keys, 744 + 0.03 / c.nodes[keys].mpdp, 160, 0.01);
	OK(c.near[1].near && c.pointer == SC_BY_EYES);
	put_finger(1, keys, 744 + 0.06 / c.nodes[keys].mpdp, 160, 0.01);
	OK(!c.near[1].near);
	// It has to be where the user looks: 35 degrees.
	for (int i = 0; i < 2; i++) {
		touch_scene();
		double p[3], v[3];
		tip_at(1, keys, 372, 160, 0.03);
		memcpy(p, in.hand[1].pinch_p, sizeof(p)); // nearer to the head than the tip: the one that counts first is either
		for (int k = 0; k < 3; k++) {
			v[k] = in.hand[1].tip[k] - in.head.p[k];
		}
		hand_at(1, 0.4, 1.0, -0.2);
		in.hand[1].tip_valid = false;
		look_to(i ? 36.5 : 33.5, deg(atan2(v[1], hypot(v[0], v[2])))); // to the side of it
		double side = deg(acos(cos(rad(i ? 36.5 : 33.5)) * pow(cos(atan2(v[1], hypot(v[0], v[2]))), 2) +
		                       pow(sin(atan2(v[1], hypot(v[0], v[2]))), 2)));
		OK(side < 35);
		put_finger(1, keys, 372, 160, 0.03);
		OK(c.near[1].near);
	}
	touch_scene();
	look_to(0, 20); // the keyboard is far below that
	put_finger(1, keys, 300, 160, 0.03);
	OK(!c.near[1].near && c.pointer == SC_BY_EYES);
	look(keys, 372, 160);
	OK(c.near[1].near);
	look_to(0, 20); // once it is close it stays so
	OK(c.near[1].near && c.pointer == SC_BY_TOUCH_RIGHT);
	// Without the eyes the head counts.
	touch_scene();
	in.gaze_valid = false;
	rest(0.6);
	OK(c.pointer == SC_BY_HEAD);
	put_finger(1, keys, 372, 40, 0.03);
	double to[3];
	for (int k = 0; k < 3; k++) {
		to[k] = in.hand[1].tip[k] - in.head.p[k];
	}
	OK(c.near[1].near == (deg(atan2(-to[1], hypot(to[0], to[2]))) <= 35));
	// Switched off.
	touch_scene();
	c.cfg.touch = false;
	put_finger(1, keys, 100, 100, 0.03);
	dive(1, -0.02, 0.1);
	OK(c.pointer == SC_BY_EYES && !c.near[1].near);
	SAYS("");
}

static void
test_touch_press(void)
{
	touch_scene();
	put_finger(1, keys, 100, 100, 0.03);
	clear();
	dive(1, 0.0042, 0.1);
	SAYS("");
	dive(1, 0.0038, 0.1);
	SAYS("down");
	const struct sc_event *e = event(SC_EV_DOWN, 0);
	OK(e->node == keys && e->region == region_of(keys, "a") && e->by == SC_BY_TOUCH_RIGHT);
	NEAR(e->x, 100, 1e-6);
	NEAR(e->y, 100, 1e-6);
	dive(1, -0.015, 0.1); // pushed through it
	dive(1, 0.0054, 0.1);
	SAYS("down");
	dive(1, 0.0058, 0.1);
	SAYS("down click");
	OK(event(SC_EV_CLICK, 0)->by == SC_BY_TOUCH_RIGHT);
	OK(count(SC_EV_HOVER) == 0 && lit(keys, "a")); // nothing flickers
	// Once more, without going far away.
	dive(1, 0.003, 0.1);
	dive(1, 0.010, 0.1);
	SAYS("down click down click");
	// Fast and straight it counts from 25 mm on.
	for (int i = 0; i < 4; i++) {
		touch_scene();
		double speed = i == 1 ? 0.18 : 0.3;
		put_finger(1, keys, 100, 100, 0.045);
		put_finger(1, keys, 100, 100, 0.044);
		clear();
		if (i == 2 || i == 3) { // at an angle
			double aside = tan(rad(i == 2 ? 25 : 35)) * 0.024 / c.nodes[keys].mpdp;
			finger_to(1, keys, 100 + aside, 100, 0.020, speed);
		} else {
			while (finger[1].depth - speed * FRAME > 0.025) {
				put_finger(1, keys, 100, 100, finger[1].depth - speed * FRAME);
			}
			SAYS("");
			put_finger(1, keys, 100, 100, finger[1].depth - speed * FRAME);
			finger[1].depth = 0.020;
			tip_at(1, keys, 100, 100, 0.020);
			frames(1);
		}
		SAYS(i == 0 || i == 2 ? "down" : "");
		// It stops there and comes back: 5.6 mm are enough.
		dive(1, 0.0252, 0.1);
		SAYS(i == 0 || i == 2 ? "down" : "");
		dive(1, 0.0262, 0.1);
		SAYS(i == 0 || i == 2 ? "down click" : "");
	}
	// Taken back fast it has let go before it is out again.
	touch_scene();
	put_finger(1, keys, 100, 100, 0.02);
	clear();
	dive(1, -0.030, 0.15);
	SAYS("down");
	dive(1, -0.020, 0.3);
	SAYS("down click");
	OK(c.pointer == SC_BY_TOUCH_RIGHT); // the eyes do not take over for this moment
	dive(1, -0.030, 0.3);
	dive(1, 0.004, 0.3);
	SAYS("down click"); // and it touches nothing again before it has been in front
	dive(1, 0.020, 0.3);
	dive(1, 0.001, 0.15);
	SAYS("down click down");
	// Taken back slowly it has not.
	touch_scene();
	put_finger(1, keys, 100, 100, 0.02);
	clear();
	dive(1, -0.015, 0.15);
	dive(1, 0.004, 0.15);
	SAYS("down");
}

static void
test_touch_blocked(void)
{
	// From behind, and from the side.
	touch_scene();
	put_finger(1, keys, 100, 100, -0.02);
	clear();
	dive(1, 0.003, 0.1);
	SAYS("");
	dive(1, 0.010, 0.1);
	dive(1, 0.002, 0.1);
	SAYS("down");
	touch_scene();
	put_finger(1, keys, -40, 100, 0.002);
	clear();
	finger_to(1, keys, 100, 100, 0.002, 0.1);
	SAYS("");
	// The area between the buttons takes the finger, and does nothing.
	touch_scene();
	put_finger(1, keys, 100, 368, 0.02);
	clear();
	dive(1, -0.01, 0.1);
	OK(c.near[1].down);
	finger_to(1, keys, 100, 200, -0.01, 0.1); // slides to a key
	SAYS("");
	dive(1, 0.02, 0.1);
	SAYS("");
	dive(1, -0.01, 0.1);
	SAYS("down");
	// Thumb and finger are about to pinch.
	touch_scene();
	put_finger(1, keys, 100, 100, 0.02);
	clear();
	in.hand[1].pinch_m = 0.028;
	dive(1, -0.01, 0.1);
	SAYS("");
	in.hand[1].pinch_m = 0.05;
	frames(2);
	SAYS(""); // it is in there already
	dive(1, 0.02, 0.1);
	dive(1, -0.01, 0.1);
	SAYS("down");
	// 0.6 s after a pinch.
	for (int i = 0; i < 2; i++) {
		touch_scene();
		put_finger(1, keys, 100, 368, 0.02); // over the plate, where nothing can be held
		clear();
		in.hand[1].pinch_m = 0.005;
		frames(3);
		SAYS("");
		in.hand[1].pinch_m = 0.05;
		double open = now;
		put_finger(1, keys, 100, 100, 0.02);
		rest(open + (i ? 0.62 : 0.5) - now);
		dive(1, 0.002, 0.3);
		SAYS(i ? "down" : "");
	}
	// The hand is lost while it touches; when it is back the finger has to come out first.
	touch_scene();
	put_finger(1, keys, 100, 100, 0.02);
	clear();
	dive(1, -0.01, 0.1);
	in.hand[1].tracked = false;
	rest(0.08);
	SAYS("down");
	rest(0.05);
	SAYS("down up");
	in.hand[1].tracked = true;
	frames(3);
	SAYS("down up");
	// The keyboard goes away under the finger. What is behind it is not touched by the same finger.
	touch_scene();
	set_window(win, 0, elevation_of(keys), 0.47);
	put_finger(1, keys, 300, 100, 0.02);
	clear();
	dive(1, 0.001, 0.1);
	SAYS("down");
	double at[3];
	memcpy(at, in.hand[1].tip, sizeof(at));
	DO(sc_hide(&c, keys));
	SAYS("down up");
	for (int i = 0; i < 20; i++) {
		in.hand[1].tip[1] -= 0.003;
		in.hand[1].tip[2] -= 0.004;
		frames(1);
	}
	SAYS("down up");
	// Behind a dialog nothing is touched.
	touch_scene();
	int d = add("dialog", SC_DIALOG, 480, 240);
	region(d, "button:0", SC_R_BUTTON, 0, 0, 480, 240);
	set_window(win, 0, 0, 0.6);
	DO(sc_show(&c, d, -1));
	look(d, 240, 120);
	put_finger(1, win, 100, 100, 0.02);
	clear();
	finger_to(1, win, 100, 100, -0.01, 0.1);
	SAYS("");
}

static void
test_touch_hold(void)
{
	// Held still.
	touch_scene();
	put_finger(1, keys, 100, 100, 0.02);
	clear();
	dive(1, 0.001, 0.1);
	rest(0.39);
	SAYS("down");
	rest(0.07);
	SAYS("down long");
	dive(1, 0.02, 0.1);
	SAYS("down long up!");
	OK(event(SC_EV_UP, 0)->flag);
	// A key that the finger slides on: 3 cm.
	for (int i = 0; i < 2; i++) {
		touch_scene();
		put_finger(1, keys, 100, 100, 0.02);
		clear();
		dive(1, 0.001, 0.1);
		finger_to(1, keys, 100 + (i ? 0.031 : 0.029) / c.nodes[keys].mpdp, 100, 0.001, 0.3);
		finger_to(1, keys, finger[1].x, 100, 0.02, 0.1);
		SAYS(i ? "down up" : "down click");
	}
	// A list: 12 mm, then it goes with the finger.
	touch_scene();
	DO(sc_show(&c, library, -1));
	head(0, 1.6, c.nodes[library].pose.p[2] + 0.75, 0, 0); // the user has gone up to it
	look_region(library, "app:1");
	double m = c.nodes[library].mpdp;
	put_finger(1, library, 390, 290, 0.02);
	clear();
	finger_to(1, library, 390, 290, 0.001, 0.1);
	finger_to(1, library, 390 - 0.011 / m, 290, 0.001, 0.1);
	SAYS("down");
	finger_to(1, library, 390 - 0.10 / m, 290, 0.001, 0.2);
	rest(0.15);
	SAYS("down drag(begin) drag(move)");
	OK(event(SC_EV_DRAG, -1)->region == region_of(library, "grid"));
	NEAR(event(SC_EV_DRAG, -1)->dx, -0.10 / m, 1e-6);
	NEAR(event(SC_EV_DRAG, -1)->x, 390 - 0.10 / m, 1e-6);
	NEAR(event(SC_EV_DRAG, -1)->dy, 0, 1e-6);
	finger_to(1, library, finger[1].x, 290, 0.02, 0.1);
	SAYS("down drag(begin) drag(move) drag(end) up");
	// The content of a window close by: the same, and no point of a moment ago as with the eyes.
	touch_scene();
	set_window(win, 0, 0, 0.55);
	look(win, 640, 400);
	put_finger(1, win, 700, 300, 0.02);
	clear();
	finger_to(1, win, 700, 300, 0.001, 0.1);
	finger_to(1, win, 700, 300, 0.02, 0.1);
	SAYS("down click");
	NEAR(event(SC_EV_CLICK, 0)->x, 700, 1e-6);
	NEAR(event(SC_EV_CLICK, 0)->y, 300, 1e-6);
	OK(c.focus == win && count(SC_EV_POINT) == 0);
}

static void
test_touch_moves(void)
{
	// The bar of a window close by, pushed aside with a finger. How deep it is in there means nothing.
	touch_scene();
	DO(sc_hide(&c, keys));
	set_window(win, 0, 10, 0.55);
	look(win, 640, 700);
	struct sc_pose was = c.nodes[win].pose;
	put_finger(1, bar, 150, 52, 0.02);
	clear();
	double begin[3], moved[3];
	memcpy(begin, in.hand[1].tip, sizeof(begin));
	for (int i = 0; i < 10; i++) { // straight in
		double p[3];
		above(bar, 150, 52, 0.02 - 0.003 * (i + 1), p);
		memcpy(in.hand[1].tip, p, sizeof(p));
		frames(1);
	}
	SAYS("down");
	memcpy(begin, in.hand[1].tip, sizeof(begin));
	for (int i = 0; i < 20; i++) {
		in.hand[1].tip[0] += 0.004;
		in.hand[1].pinch_p[0] += 0.004;
		frames(1);
	}
	rest(0.2);
	SAYS("down move(begin) move(move)");
	OK(event(SC_EV_WINDOW_MOVE, 0)->node == win && event(SC_EV_WINDOW_MOVE, 0)->by == SC_BY_TOUCH_RIGHT);
	for (int k = 0; k < 3; k++) {
		moved[k] = was.p[k] + (k == 0 ? 0.08 : 0);
	}
	NEAR3(c.nodes[win].pose.p, moved, 2e-3); // it keeps to the plane it was in, and turns to the head
	double n[3], out[3] = {0, 0, 1};
	rotate(was.q, out, n);
	for (int i = 0; i < 6; i++) { // deeper
		for (int k = 0; k < 3; k++) {
			in.hand[1].tip[k] -= 0.004 * n[k];
		}
		frames(1);
	}
	NEAR3(c.nodes[win].pose.p, moved, 2e-3);
	for (int i = 0; i < 30; i++) {
		for (int k = 0; k < 3; k++) {
			in.hand[1].tip[k] += 0.004 * n[k];
		}
		frames(1);
	}
	SAYS("down move(begin) move(move) move(end) up");
}

static void
test_touch_two(void)
{
	// Both hands type: the second key goes down before the first one is up.
	touch_scene();
	put_finger(0, keys, 100, 100, 0.02);
	put_finger(1, keys, 600, 100, 0.02);
	clear();
	dive(0, 0.002, 0.1);
	SAYS("down");
	dive(1, 0.002, 0.1);
	SAYS("down click down");
	OK(event(SC_EV_CLICK, 0)->region == region_of(keys, "a") && event(SC_EV_CLICK, 0)->by == SC_BY_TOUCH_LEFT);
	OK(event(SC_EV_DOWN, 1)->region == region_of(keys, "b") && event(SC_EV_DOWN, 1)->by == SC_BY_TOUCH_RIGHT);
	OK(lit(keys, "b"));
	dive(0, 0.02, 0.1);
	SAYS("down click down"); // the first finger has done its work
	dive(1, 0.02, 0.1);
	SAYS("down click down click");
	// In the same frame.
	clear();
	tip_at(0, keys, 100, 100, 0.001);
	tip_at(1, keys, 600, 100, 0.001);
	frames(1);
	SAYS("down click down");
	OK(event(SC_EV_CLICK, 0)->region == region_of(keys, "a"));
	// A pinch from afar with one hand while the finger of the other one is close to the keyboard: what the eyes look at.
	touch_scene();
	set_window(win, 0, 5, 1.5);
	put_finger(0, keys, 100, 100, 0.03);
	look(win, 640, 400);
	OK(c.pointer == SC_BY_TOUCH_LEFT && lit(keys, "a"));
	clear();
	pinch(1, true);
	frames(3);
	SAYS("down");
	OK(event(SC_EV_DOWN, 0)->node == win && event(SC_EV_DOWN, 0)->by == SC_BY_EYES);
	// While that is held the finger does not count.
	dive(0, 0.001, 0.1);
	SAYS("down");
	pinch(1, false);
	frames(1);
	SAYS("down click");
	frames(2);
	SAYS("down click");
	dive(0, 0.02, 0.1);
	dive(0, 0.001, 0.1);
	SAYS("down click down");
}

static void
test_touch_grab(void)
{
	// Right at the bar, while the eyes are somewhere else on the window: it goes wherever the hand goes.
	touch_scene();
	DO(sc_hide(&c, keys));
	set_window(win, 0, 10, 0.60);
	look(win, 640, 600);
	struct sc_pose was = c.nodes[win].pose;
	double p[3];
	above(bar, 150, 52, 0.01, p);
	hand_at(1, p[0], p[1], p[2]);
	in.hand[1].tip_valid = false;
	frames(2);
	OK(c.near[1].near && c.pointer == SC_BY_EYES);
	clear();
	pinch(1, true);
	frames(2);
	SAYS("down");
	OK(event(SC_EV_DOWN, 0)->node == bar && event(SC_EV_DOWN, 0)->by == SC_BY_TOUCH_RIGHT && lit(bar, "move"));
	carry(1, 0.05, 0.02, -0.10, 20);
	rest(0.2);
	double want[3] = {was.p[0] + 0.05, was.p[1] + 0.02, was.p[2] - 0.10};
	NEAR3(c.nodes[win].pose.p, want, 1e-9);
	let_go();
	SAYS("down move(begin) move(move) move(end) up");
	NEAR3(c.nodes[win].pose.p, want, 1e-9);
	// Far away from everything the same hand does what the eyes say, one to more than one.
	hand_at(1, 0.4, 1.0, -0.2);
	look_region(bar, "move");
	clear();
	pinch(1, true);
	frames(2);
	OK(event(SC_EV_DOWN, 0)->by == SC_BY_EYES);
	let_go();
	// Right at the window, but the eyes are not there: they count.
	touch_scene();
	DO(sc_hide(&c, keys));
	set_window(win, -20, 0, 0.60);
	above(win, 100, 400, 0.01, p);
	look(win, 100, 400);
	hand_at(1, p[0], p[1], p[2]);
	frames(2);
	OK(c.near[1].near);
	look_to(70, 0);
	clear();
	pinch(1, true);
	frames(2);
	SAYS("");
	let_go();
	look(win, 200, 400);
	clear();
	pinch(1, true);
	frames(2);
	SAYS("down");
	OK(event(SC_EV_DOWN, 0)->by == SC_BY_TOUCH_RIGHT);
	NEAR(event(SC_EV_DOWN, 0)->x, 100, 1e-6);
	let_go();
	// A corner: the point may be a little outside.
	touch_scene();
	DO(sc_hide(&c, keys));
	set_window(win, 0, 0, 0.60);
	look(win, 1200, 700);
	above(win, 1290, 810, 0.005, p);
	hand_at(1, p[0], p[1], p[2]);
	in.hand[1].tip_valid = false;
	frames(2);
	clear();
	pinch(1, true);
	frames(2);
	double m = c.nodes[win].mpdp;
	carry(1, 0.05, -0.03, 0, 20);
	rest(0.3);
	let_go();
	SAYS("resize(begin) resize(move) resize(end)");
	NEAR(c.nodes[win].w_dp, 2 * floor((1280 + 2 * 0.05 / m) / 2 + 0.5), 2.1);
	NEAR(c.nodes[win].h_dp, 2 * floor((800 + 2 * 0.03 / m) / 2 + 0.5), 2.1);
	// The finger was on a key when the hand closed: the key is not typed, the hand holds what it is at.
	touch_scene();
	put_finger(1, keys, 372, 368, 0.02);
	clear();
	dive(1, 0.001, 0.1);
	SAYS("down");
	pinch(1, true);
	frames(2);
	SAYS("down up down");
	OK(!event(SC_EV_UP, 0)->flag);
}

// 4.1: either hand takes over from a controller that has not been used for a while, whatever it does.
static void
test_touch_and_controller(void)
{
	double at[3];
	for (int i = 0; i < 6; i++) {
		int hand = i % 2;
		touch_scene();
		look(keys, 100, 100);
		point(win, 900, 300, at);
		aim(1, right_hand, at);
		frames(1);
		rest(2);
		OK(c.pointer == SC_BY_CTRL_RIGHT);
		clear();
		if (i < 2) { // it pinches somewhere else
			pinch(hand, true);
		} else if (i < 4) { // it takes hold of a key
			tip_at(hand, keys, 100, 100, -0.02);
			in.hand[hand].tip_valid = false;
			frames(1);
			pinch(hand, true);
		} else { // it touches one
			put_finger(hand, keys, 100, 100, 0.02);
			dive(hand, 0.002, 0.1);
		}
		frames(1);
		SAYS("down");
		OK(event(SC_EV_DOWN, 0)->node == keys && !c.ctrl_on);
		pinch(hand, false);
		hand_at(hand, 0.4, 1.0, -0.2);
		in.hand[hand].tip_valid = false;
		rest(1);
		OK(c.pointer == SC_BY_EYES);
	}
	// While a finger is only close to something, the other hand pinches at what the eyes are on, or pulls a trigger (5.5).
	for (int i = 0; i < 2; i++) {
		touch_scene();
		set_window(win, 0, 5, 1.5);
		point(win, 900, 300, at);
		if (i) {
			aim(0, left_hand, at);
			frames(1);
		}
		put_finger(1, keys, 100, 100, 0.03);
		look(win, 640, 400);
		OK(c.pointer == SC_BY_TOUCH_RIGHT && lit(keys, "a"));
		clear();
		if (i) {
			in.ctrl[0].trigger = 1;
		} else {
			pinch(0, true);
		}
		frames(3);
		SAYS("down");
		OK(event(SC_EV_DOWN, 0)->node == win && event(SC_EV_DOWN, 0)->by == (i ? SC_BY_CTRL_LEFT : SC_BY_EYES));
	}
}

/*
 * Two hands (5.6), hands on a keyboard (5.7).
 */

// Both hands are open in front of the chest, so far apart, and the eyes are on the window.
static void
two_hands(double apart)
{
	scene(true);
	look(win, 400, 300);
	hand_at(0, -apart / 2, 1.2, -0.4);
	hand_at(1, apart / 2, 1.2, -0.4);
	rest(0.2);
	clear();
}

static void
apart(double d)
{
	hand_at(0, -d / 2, 1.2, -0.4);
	hand_at(1, d / 2, 1.2, -0.4);
	frames(1);
}

static void
test_zoom(void)
{
	for (int i = 0; i < 4; i++) { // the right hand first or the left one, or both at once
		two_hands(0.30);
		if (i < 2) {
			pinch(i, true);
			rest(0.3);
			SAYS("down");
		} else {
			pinch(0, true);
			if (i == 3) {
				frames(1);
			}
		}
		pinch(i < 2 ? 1 - i : 1, true);
		frames(1);
		SAYS("down up zoom(begin)");
		const struct sc_event *e = event(SC_EV_ZOOM, 0);
		OK(e->node == win && e->region == -1 && e->value == 1);
		NEAR(e->x, 400, 1e-6);
		NEAR(e->y, 300, 1e-6);
		OK(!event(SC_EV_UP, 0)->flag && c.focus == win);
		for (int k = 1; k <= 30; k++) {
			apart(0.30 + 0.01 * k);
		}
		NEAR(event(SC_EV_ZOOM, -1)->value, 2, 0.011);
		// What the eyes do meanwhile does not matter.
		look_to(30, -20);
		rest(0.3);
		OK(c.hover_node == win && count(SC_EV_HOVER) == 0);
		for (int k = 1; k <= 45; k++) {
			apart(0.60 - 0.01 * k);
		}
		NEAR(event(SC_EV_ZOOM, -1)->value, 0.5, 0.004);
		apart(0.02); // no nearer than 10 cm counts
		NEAR(event(SC_EV_ZOOM, -1)->value, 0.1 / 0.3, 0.004);
		int n = count(SC_EV_ZOOM);
		rest(1.2); // held still: nothing more is said, and it is no long press
		OK(count(SC_EV_ZOOM) == n);
		pinch(i % 2, false);
		frames(1);
		SAYS("down up zoom(begin) zoom(move) zoom(end)");
		// The other one does nothing until it has been open.
		look(win, 400, 300);
		hand_by(1 - i % 2, 0.1, 0, 0);
		rest(1);
		SAYS("down up zoom(begin) zoom(move) zoom(end)");
		pinch(1 - i % 2, false);
		frames(2);
		clear();
		pinch(1 - i % 2, true);
		frames(2);
		pinch(1 - i % 2, false);
		frames(1);
		SAYS("down click");
	}
	// What has been scrolled in the first moment ends.
	two_hands(0.30);
	pinch(1, true);
	frames(2);
	carry(1, 0, 0.05, 0, 8);
	SAYS("down drag(begin) drag(move)");
	pinch(0, true);
	frames(1);
	SAYS("down drag(begin) drag(move) drag(cancel) up zoom(begin)");
	// Too late, not looking at the same thing, not at the content: nothing.
	for (int i = 0; i < 6; i++) {
		two_hands(0.30);
		if (i == 2) {
			look_region(bar, "move");
		} else if (i == 3) {
			look_corner(win, 3);
		} else if (i == 4) {
			DO(sc_show(&c, library, -1));
			look_region(library, "app:0");
		}
		clear();
		pinch(1, true);
		rest(i == 0 ? 0.52 : 0.3);
		if (i == 1) {
			look_region(dock, "library");
		} else if (i == 5) {
			look_to(0, 60);
		}
		pinch(0, true);
		frames(2);
		OK(count(SC_EV_ZOOM) == 0 && c.press.active && c.press.hand == 1);
		pinch(0, false);
		pinch(1, false);
		frames(1);
		SAYS(i == 3 ? "down click" : i == 2 ? "down click" : "down click");
	}
	// A hand is lost, the window goes away, the head is lost.
	for (int i = 0; i < 4; i++) {
		two_hands(0.30);
		pinch(0, true);
		pinch(1, true);
		frames(1);
		apart(0.4);
		SAYS("down up zoom(begin) zoom(move)");
		if (i < 2) {
			in.hand[i].tracked = false;
			rest(0.08);
			SAYS("down up zoom(begin) zoom(move)");
			rest(0.05);
		} else if (i == 2) {
			DO(sc_window_min(&c, win, true));
		} else {
			in.head_valid = false;
			rest(0.2);
		}
		SAYS("down up zoom(begin) zoom(move) zoom(end)");
		OK(!c.press.active);
	}
	// Both hands right at the window.
	touch_scene();
	DO(sc_hide(&c, keys));
	set_window(win, 0, 0, 0.55);
	look(win, 640, 400);
	double p[3];
	for (int h = 0; h < 2; h++) {
		above(win, h ? 760 : 520, 400, 0.01, p);
		hand_at(h, p[0], p[1], p[2]);
		in.hand[h].tip_valid = false;
	}
	frames(2);
	OK(c.near[0].near && c.near[1].near);
	clear();
	pinch(0, true);
	rest(0.1);
	pinch(1, true);
	frames(1);
	SAYS("down up zoom(begin)");
	hand_by(0, -0.05, 0, 0);
	hand_by(1, 0.05, 0, 0);
	frames(1);
	double wide = fmax(240 * c.nodes[win].mpdp, 0.1);
	NEAR(event(SC_EV_ZOOM, -1)->value, (240 * c.nodes[win].mpdp + 0.1) / wide, 0.01);
	// A finger that touches is not a hand that holds.
	touch_scene();
	set_window(win, 0, 0, 0.55);
	DO(sc_hide(&c, keys));
	look(win, 640, 400);
	put_finger(0, win, 500, 400, 0.02);
	finger_to(0, win, 500, 400, 0.001, 0.1);
	hand_at(1, 0.4, 1.0, -0.2);
	clear();
	pinch(1, true);
	frames(2);
	OK(count(SC_EV_ZOOM) == 0);
}

static void
lay_hands(double tilt, double apart) // both palms so far from facing down, one so much higher than the other
{
	for (int h = 0; h < 2; h++) {
		in.hand[h].tracked = in.hand[h].palm_valid = true;
		in.hand[h].palm_p[0] = h ? 0.12 : -0.12;
		in.hand[h].palm_p[1] = 0.9 + (h ? apart : 0);
		in.hand[h].palm_p[2] = -0.35;
		in.hand[h].palm_n[0] = (h ? 1 : -1) * sin(rad(tilt));
		in.hand[h].palm_n[1] = -cos(rad(tilt));
		in.hand[h].palm_n[2] = in.hand[h].palm_f[0] = in.hand[h].palm_f[1] = 0;
		in.hand[h].palm_f[2] = -1;
	}
}

static void
test_typing(void)
{
	static const struct
	{
		double tilt, apart;
		bool keyboard, counts;
	} t[] = {{20, 0.02, true, false}, {64, 0.059, true, false}, {66, 0.02, true, true}, {20, 0.061, true, true},
	         {20, 0.02, false, true}, {180, 0, true, true}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		c.cfg.typing = t[i].keyboard;
		hand_at(0, -0.2, 1.25, -0.35);
		look(win, 400, 300);
		lay_hands(t[i].tilt, t[i].apart);
		frames(2);
		clear();
		for (int h = 0; h < 2; h++) {
			pinch(h, true);
			frames(3);
			pinch(h, false);
			frames(3);
		}
		SAYS(t[i].counts ? "down click down click" : "");
	}
	// A hand that closed on the keyboard has to open first, wherever it goes then.
	scene(true);
	c.cfg.typing = true;
	hand_at(0, -0.2, 1.25, -0.35);
	look(win, 400, 300);
	lay_hands(10, 0);
	clear();
	pinch(1, true);
	frames(3);
	lay_hands(10, 0.2);
	rest(1);
	SAYS("");
	pinch(1, false);
	frames(2);
	pinch(1, true);
	frames(2);
	SAYS("down");
	// What is being held stays held when the hands come to lie like that.
	lay_hands(10, 0);
	rest(0.2);
	SAYS("down");
	pinch(1, false);
	frames(1);
	SAYS("down click");
	// One hand alone does not type.
	lay_hands(10, 0);
	in.hand[0].tracked = false;
	clear();
	pinch(1, true);
	frames(2);
	SAYS("down");
}

/*
 * The palm button (5.4).
 */

static int palm;

// Raises a hand in front of the face: d from the head, by yaw degrees to the left, the palm turned away from the head by
// aside degrees, the fingers upwards. button: where 5.4 puts the button; target: what is to be looked at.
static void
raise_palm(int hand, double d, double yaw, double aside, double button[3], double target[3])
{
	struct sc_hand_in *s = &in.hand[hand];
	double a = rad(yaw), b = rad(yaw + aside);
	*s = (struct sc_hand_in){.tracked = true, .pinch_m = 0.06, .palm_valid = true, .open = 1, .palm_f = {0, 1, 0}};
	s->palm_p[0] = in.head.p[0] - d * sin(a);
	s->palm_p[1] = in.head.p[1];
	s->palm_p[2] = in.head.p[2] - d * cos(a);
	s->palm_n[0] = sin(b); // towards the head when aside is 0
	s->palm_n[2] = cos(b);
	double side = hand == 0 ? -1 : 1; // the thumb of the left hand points to the left now
	const double thumb[3] = {side * cos(b), 0, -side * sin(b)};
	for (int i = 0; i < 3; i++) {
		s->pinch_p[i] = s->palm_p[i] + 0.1 * s->palm_f[i];
		button[i] = s->palm_p[i] + 0.078 * thumb[i] + 0.058 * s->palm_f[i] + 0.052 * s->palm_n[i];
		target[i] = 0.75 * button[i] + 0.25 * s->palm_p[i];
	}
}

// The eyes pass a point at a distance (m), above it.
static void
look_past(const double p[3], double off)
{
	double d = dist(p, in.head.p), at[3], v[3], up[3];
	for (int i = 0; i < 3; i++) {
		v[i] = (p[i] - in.head.p[i]) / d;
	}
	for (int i = 0; i < 3; i++) {
		up[i] = (i == 1) - v[1] * v[i];
	}
	double n = sqrt(up[0] * up[0] + up[1] * up[1] + up[2] * up[2]);
	for (int i = 0; i < 3; i++) {
		at[i] = p[i] + up[i] / n * d * tan(asin(off / d));
	}
	look_at(at);
}

static void
palm_scene(void)
{
	scene(true);
	palm = add("palm", SC_PALM, 96, 72);
	region(palm, "home", SC_R_BUTTON, 0, 0, 72, 72);
	frames(1);
}

static void
test_palm_appears(void)
{
	static const struct {
		double d, yaw, aside, off, open;
		bool shown;
	} t[] = {{0.4, 10, 0, 0, 1, true},      {0.4, 10, 44, 0, 1, true},    {0.4, 10, 46, 0, 1, false},  {0.4, 10, -44, 0, 1, true},
	         {0.4, 10, -46, 0, 1, false},   {0.265, 0, 0, 0, 1, true},    {0.255, 0, 0, 0, 1, false},  {0.4, 31.5, 0, 0, 1, true},
	         {0.4, 32.5, 0, 0, 1, false},   {0.4, 10, 0, 0.099, 1, true}, {0.4, 10, 0, 0.101, 1, false}, {0.4, 10, 0, 0, 0.71, true},
	         {0.4, 10, 0, 0, 0.69, false}, {0.7, -20, 20, 0.05, 1, true}};
	for (int i = 0; i < COUNT(t); i++) {
		for (int hand = 0; hand < 2; hand++) {
			double b[3], to[3], side = hand ? -1 : 1;
			palm_scene();
			raise_palm(hand, t[i].d, side * t[i].yaw, side * t[i].aside, b, to);
			in.hand[hand].open = t[i].open;
			in.hand[hand].palm_valid = false;
			look_past(to, t[i].off);
			in.hand[hand].palm_valid = true;
			clear();
			double t0 = now + FRAME;
			frame_at(t0);
			frame_at(t0 + 0.49);
			OK(!c.nodes[palm].visible);
			frame_at(t0 + 0.51);
			OK(c.nodes[palm].visible == t[i].shown);
			if (!t[i].shown) {
				continue;
			}
			OK(shown(palm, true, SC_WHY_HAND) && c.palm_hand == hand);
			double e = deg(atan2(b[1] - 1.6, hypot(b[0], b[2])));
			NEAR3(c.nodes[palm].pose.p, b, 1e-9);
			FACES(&c.nodes[palm].pose, deg(atan2(-b[0], -b[2])), e);
			NEAR(c.nodes[palm].mpdp, 0.0008, 0);
		}
	}
	// The hand has to rest: 4.9 mm are nothing, with 5.1 mm the half second begins again.
	for (int i = 0; i < 2; i++) {
		double b[3], to[3];
		palm_scene();
		raise_palm(0, 0.4, 10, 0, b, to);
		in.hand[0].palm_valid = false;
		look_past(to, 0);
		in.hand[0].palm_valid = true;
		double t0 = now + FRAME;
		frame_at(t0);
		frame_at(t0 + 0.3);
		in.hand[0].palm_p[1] += i ? 0.0051 : 0.0049;
		frame_at(t0 + 0.32);
		frame_at(t0 + 0.51);
		OK(c.nodes[palm].visible == (i == 0));
		frame_at(t0 + 0.81);
		OK(c.nodes[palm].visible == (i == 0));
		frame_at(t0 + 0.83);
		OK(c.nodes[palm].visible);
	}
	// Whoever takes it away and raises it again rests it anew, for exactly half a second.
	for (int i = 0; i < 2; i++) {
		double b[3], to[3];
		palm_scene();
		raise_palm(0, 0.4, 10, 0, b, to);
		look_past(to, 0);
		rest(0.2);
		*(i ? &in.hand[0].tracked : &in.hand[0].palm_valid) = false;
		frames(1);
		in.hand[0].tracked = in.hand[0].palm_valid = true;
		double t0 = now + FRAME;
		frame_at(t0);
		frame_at(t0 + 0.499);
		OK(!c.nodes[palm].visible);
		frame_at(t0 + 0.5);
		OK(c.nodes[palm].visible);
	}
	// The hand is not flat: the fingers point 60 degrees away from where the palm points.
	{
		double b[3], to[3];
		palm_scene();
		raise_palm(0, 0.4, 0, 0, b, to);
		struct sc_hand_in *s = &in.hand[0];
		s->palm_f[1] = sin(rad(60));
		s->palm_f[2] = cos(rad(60));
		for (int i = 0; i < 3; i++) { // its thumb points to the left all the same
			b[i] = s->palm_p[i] + 0.058 * s->palm_f[i] + 0.052 * s->palm_n[i] - (i == 0 ? 0.078 : 0);
			to[i] = 0.75 * b[i] + 0.25 * s->palm_p[i];
		}
		look_past(to, 0);
		rest(0.6);
		OK(c.nodes[palm].visible);
		NEAR3(c.nodes[palm].pose.p, b, 1e-9);
	}
	// Nor while the hand is closed, something else is held, or it is not wanted.
	for (int i = 0; i < 3; i++) {
		double b[3], to[3];
		palm_scene();
		raise_palm(0, 0.4, 10, 0, b, to);
		in.hand[0].palm_valid = false;
		look_past(to, 0);
		if (i == 0) {
			pinch(0, true);
		} else if (i == 1) {
			look(win, 400, 300);
			pinch(1, true);
			frames(1);
			look_past(to, 0);
		} else {
			c.cfg.palm = false;
		}
		in.hand[0].palm_valid = true;
		clear();
		rest(0.7);
		OK(!c.nodes[palm].visible && c.palm_hand == -1 && count(SC_EV_SHOWN) == 0);
	}
}

static void
test_palm_pointer(void)
{
	// The head points: 15 cm to appear, 20 to stay. The palm is parallel to the face here; the point to look at is 58.5 mm
	// to the left of its middle and 43.5 mm above it.
	static const struct {
		double off;
		bool shown;
	} t[] = {{0.149, true}, {0.151, false}};
	for (int i = 0; i < COUNT(t); i++) {
		palm_scene();
		c.cfg.pointing = SC_POINT_HEAD;
		in.hand[0] = (struct sc_hand_in){.tracked = true, .pinch_m = 0.06, .palm_valid = true, .open = 1,
		                                 .palm_p = {0.0585 + t[i].off, 1.6 - 0.0435, -0.5}, .palm_n = {0, 0, 1},
		                                 .palm_f = {0, 1, 0}, .pinch_p = {0.2, 1.6, -0.5}};
		rest(0.6);
		OK(c.nodes[palm].visible == t[i].shown);
		if (t[i].shown) {
			in.hand[0].palm_p[0] = 0.0585 + 0.199;
			rest(0.5);
			OK(c.nodes[palm].visible);
			in.hand[0].palm_p[0] = 0.0585 + 0.201;
			rest(0.5);
			OK(!c.nodes[palm].visible);
		}
	}
	// Two hands: the one that is closer to the ray. It passes 7.1 cm from one and 8.7 cm from the other; both would do.
	for (int i = 0; i < 2; i++) {
		double b[3], left[3], right[3], at[3];
		palm_scene();
		raise_palm(0, 0.4, 3, 0, b, left);
		raise_palm(1, 0.4, -3, 0, b, right);
		OK(0.55 * dist(left, right) < 0.095);
		in.hand[0].palm_valid = in.hand[1].palm_valid = false;
		for (int k = 0; k < 3; k++) {
			at[k] = (i ? 0.45 : 0.55) * left[k] + (i ? 0.55 : 0.45) * right[k];
		}
		look_at(at);
		in.hand[0].palm_valid = in.hand[1].palm_valid = true;
		rest(0.6);
		OK(c.palm_hand == i);
	}
}

// The button of the left hand is there and looked at.
static void
palm_ready(void)
{
	double b[3], to[3];
	palm_scene();
	raise_palm(0, 0.4, 10, 0, b, to);
	look_past(to, 0);
	rest(0.6);
	OK(c.nodes[palm].visible);
	clear();
}

static void
test_palm_stays(void)
{
	static const struct {
		double d, yaw, aside, off;
		bool stays;
	} t[] = {{0.4, 10, 59, 0, true},     {0.4, 10, 61, 0, false},    {0.4, 39.5, 0, 0, true},     {0.4, 40.5, 0, 0, false},
	         {0.205, 0, 0, 0, true},     {0.195, 0, 0, 0, false},    {0.4, 10, 0, 0.149, true},   {0.4, 10, 0, 0.151, false}};
	for (int i = 0; i < COUNT(t); i++) {
		double b[3], to[3];
		palm_ready();
		raise_palm(0, t[i].d, t[i].yaw, t[i].aside, b, to);
		in.hand[0].open = 0;
		look_past(to, t[i].off);
		rest(0.3);
		OK(c.nodes[palm].visible == t[i].stays);
		OK(t[i].stays || shown(palm, false, SC_WHY_HAND));
	}
	// 0.2 s
	palm_ready();
	in.hand[0].palm_valid = false;
	double t0 = now + FRAME;
	frame_at(t0);
	frame_at(t0 + 0.19);
	OK(c.nodes[palm].visible);
	frame_at(t0 + 0.21);
	OK(!c.nodes[palm].visible);
	// Switched off in the settings it goes at once.
	palm_ready();
	c.cfg.palm = false;
	frames(1);
	OK(!c.nodes[palm].visible && c.palm_hand == -1);
	// While it is held it stays, whatever the eyes do.
	palm_ready();
	pinch(0, true);
	look_to(-40, 30);
	rest(0.2);
	OK(c.nodes[palm].visible && c.palm_down);
}

static void
test_palm_press(void)
{
	double b[3], to[3];
	// One click is the home action, and only that: what is lit does not matter.
	palm_ready();
	OK(c.hover_node == win); // the eyes see the window behind the hand
	pinch(0, true);
	double t0 = now + FRAME;
	frame_at(t0);
	OK(count(SC_EV_DOWN) == 1 && event(SC_EV_DOWN, 0)->node == palm && event(SC_EV_DOWN, 0)->region == 0);
	OK(event(SC_EV_DOWN, 0)->by == SC_BY_PALM && event(SC_EV_DOWN, 0)->x == 36 && event(SC_EV_DOWN, 0)->y == 36);
	pinch(0, false);
	frame_at(t0 + 0.59);
	OK(count(SC_EV_UP) == 1 && event(SC_EV_UP, 0)->node == palm && !event(SC_EV_UP, 0)->flag && count(SC_EV_CLICK) == 0);
	OK(action(SC_ACT_HOME, SC_BY_PALM) == 1 && shown(library, true, SC_WHY_HOME) && shown(palm, false, SC_WHY_HAND));
	OK(c.focus == win && count(SC_EV_FOCUS) == 0);
	// The hand has to rest again before it comes back.
	frame_at(t0 + 1.0);
	OK(!c.nodes[palm].visible);
	rest(0.2);
	OK(c.nodes[palm].visible);
	// One long frame does not make it a long one, also when nobody sees the hand at its end.
	for (int lost = 0; lost < 2; lost++) {
		palm_ready();
		pinch(0, true);
		frames(1);
		pinch(0, false);
		in.hand[0].tracked = !lost;
		frame_at(now + 1);
		in.hand[0].tracked = true;
		frames(1);
		OK(action(SC_ACT_HOME, SC_BY_PALM) == 1 && action(SC_ACT_CONTROL, SC_BY_PALM) == 0);
	}
	// Held: the control centre, and nothing more.
	palm_ready();
	pinch(0, true);
	t0 = now + FRAME;
	frame_at(t0);
	frame_at(t0 + 0.59);
	OK(count(SC_EV_ACTION) == 0);
	frame_at(t0 + 0.61);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_CONTROL, SC_BY_PALM) == 1 && c.nodes[palm].visible);
	rest(2);
	pinch(0, false);
	frames(1);
	OK(count(SC_EV_ACTION) == 1 && count(SC_EV_UP) == 1 && !c.nodes[palm].visible && !c.nodes[library].visible);
	// The next time counts from the beginning.
	rest(0.6);
	OK(c.nodes[palm].visible);
	pinch(0, true);
	frames(3);
	pinch(0, false);
	frames(1);
	OK(action(SC_ACT_HOME, SC_BY_PALM) == 1);
	// Taken away: nothing.
	palm_ready();
	pinch(0, true);
	frames(2);
	carry(0, 0, -0.21, 0, 10);
	pinch(0, false);
	frames(1);
	OK(count(SC_EV_ACTION) == 0 && count(SC_EV_UP) == 1 && !c.palm_down);
	palm_ready();
	pinch(0, true);
	frames(2);
	carry(0, 0, -0.19, 0, 10);
	pinch(0, false);
	frames(1);
	OK(action(SC_ACT_HOME, SC_BY_PALM) == 1);
	// Out of sight: nothing.
	palm_ready();
	pinch(0, true);
	frames(2);
	in.hand[0].tracked = false;
	rest(0.2);
	OK(count(SC_EV_ACTION) == 0 && count(SC_EV_UP) == 1 && !c.nodes[palm].visible);
	// While the room is being looked at it only ends that, however long it is held.
	for (int i = 0; i < 2; i++) {
		palm_scene();
		raise_palm(0, 0.4, 10, 0, b, to);
		look_past(to, 0);
		DO(sc_room(&c, true, SC_BY_KEY));
		rest(0.6);
		OK(c.nodes[palm].visible && !c.nodes[win].visible);
		clear();
		pinch(0, true);
		frames(1);
		rest(i ? 1 : 0.3);
		OK(c.room == (i == 0) && c.nodes[palm].visible);
		pinch(0, false);
		frames(1);
		OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_ROOM_OFF, SC_BY_PALM) == 1 && count(SC_EV_UP) == 1);
		OK(!c.room && c.nodes[win].visible && !c.nodes[library].visible && !c.nodes[palm].visible);
	}
	// It begins while the button is there: whatever goes, goes because of that and is as it was afterwards (8.3).
	palm_ready();
	int menu = menu_on(bar, 150, 80, SC_BELOW);
	clear();
	DO(sc_room(&c, true, SC_BY_KEY));
	OK(shown(win, false, SC_WHY_ROOM) && shown(menu, false, SC_WHY_ROOM) && !c.nodes[palm].visible);
	DO(sc_room(&c, false, SC_BY_KEY));
	OK(c.nodes[win].visible && c.nodes[menu].visible);
	// The other hand still clicks what the eyes are on, but not while the button is held.
	palm_ready();
	click();
	SAYS("down click");
	OK(event(SC_EV_CLICK, 0)->node == win);
	palm_ready();
	pinch(0, true);
	frames(2);
	clear();
	click();
	pinch(0, false);
	frames(1);
	OK(count(SC_EV_DOWN) == 0 && count(SC_EV_CLICK) == 0 && action(SC_ACT_HOME, SC_BY_PALM) == 1);
	// Without a picture everything works all the same.
	scene(true);
	raise_palm(0, 0.4, 10, 0, b, to);
	look_past(to, 0);
	rest(0.6);
	clear();
	pinch(0, true);
	frames(3);
	pinch(0, false);
	frames(1);
	OK(action(SC_ACT_HOME, SC_BY_PALM) == 1 && c.nodes[library].visible && count(SC_EV_DOWN) + count(SC_EV_UP) == 0);
	// The picture comes while the hand is closed: what has begun without it is forgotten.
	rest(0.6);
	clear();
	pinch(0, true);
	frames(3);
	DO(add("palm", SC_PALM, 96, 72));
	pinch(0, false);
	frames(1);
	OK(count(SC_EV_ACTION) + count(SC_EV_DOWN) + count(SC_EV_UP) == 0 && !c.palm_down);
	// The button goes away while it is held.
	for (int i = 0; i < 3; i++) {
		palm_ready();
		pinch(0, true);
		frames(2);
		if (i == 0) {
			DO(sc_node_remove(&c, palm));
		} else if (i == 1) {
			DO(sc_room(&c, true, SC_BY_KEY));
		} else {
			in.head_valid = false;
			pinch(0, false); // in the same frame
			frames(1);
		}
		OK(count(SC_EV_UP) == 1 && !c.palm_down && action(SC_ACT_HOME, SC_BY_PALM) == 0);
	}
	// Two regions: the first one is the button, and its middle is what is pressed.
	palm_ready();
	DO(sc_node_regions(&c, palm, NULL, 0));
	region(palm, "home", SC_R_BUTTON, 8, 4, 60, 56);
	region(palm, "more", SC_R_AREA, 72, 0, 24, 72);
	clear();
	pinch(0, true);
	frames(2);
	OK(event(SC_EV_DOWN, 0)->region == 0 && event(SC_EV_DOWN, 0)->x == 38 && event(SC_EV_DOWN, 0)->y == 32);
	// None at all.
	palm_ready();
	DO(sc_node_regions(&c, palm, NULL, 0));
	pinch(0, true);
	frames(2);
	OK(count(SC_EV_DOWN) == 1 && event(SC_EV_DOWN, 0)->region == -1);
	OK(event(SC_EV_DOWN, 0)->x == 48 && event(SC_EV_DOWN, 0)->y == 36);
}

/*
 * Actions and keys (6).
 */

static void
test_home(void)
{
	// Nothing is open: the library.
	scene(true);
	DO(sc_home(&c, SC_BY_PROGRAM));
	OK(action(SC_ACT_HOME, SC_BY_PROGRAM) == 1 && shown(library, true, SC_WHY_HOME));
	STANDS(library, 0, -2, 1.5, 0);
	// It is open and in view: away with it.
	frames(1);
	clear();
	DO(sc_home(&c, SC_BY_KEY));
	OK(action(SC_ACT_HOME, SC_BY_KEY) == 1 && shown(library, false, SC_WHY_HOME) && !c.nodes[library].visible);
	// Open somewhere else, the library or another panel: the library comes up here.
	for (int i = 0; i < 2; i++) {
		int panel = i ? control : library;
		scene(true);
		DO(sc_show(&c, panel, -1));
		head(0, 1.6, 0, 50, 0);
		frames(1);
		clear();
		DO(sc_home(&c, SC_BY_KEY));
		OK(shown(library, true, SC_WHY_HOME) && shown(panel, false, SC_WHY_HOME));
		STANDS(library, 50, -2, 1.5, 0);
	}
	// Another panel in view: it is closed and that is all.
	scene(true);
	DO(sc_show(&c, control, -1));
	clear();
	DO(sc_home(&c, SC_BY_KEY));
	OK(shown(control, false, SC_WHY_HOME) && !c.nodes[library].visible && count(SC_EV_SHOWN) == 1);
	// Menus and the power panel go, then it goes on.
	scene(true);
	int menu = menu_on(bar, 150, 80, SC_BELOW), power = add("power", SC_POWER, 306, 160);
	DO(sc_show(&c, power, -1));
	clear();
	DO(sc_home(&c, SC_BY_KEY));
	OK(shown(menu, false, SC_WHY_HOME) && shown(power, false, SC_WHY_HOME) && shown(library, true, SC_WHY_HOME));
	// A dialog has to be answered.
	int dialog = add("dialog", SC_DIALOG, 480, 200);
	menu_on(bar, 150, 80, SC_BELOW);
	DO(sc_show(&c, dialog, -1));
	clear();
	DO(sc_home(&c, SC_BY_KEY));
	OK(shown(menu, false, SC_WHY_HOME) && c.nodes[dialog].visible && c.nodes[library].visible && count(SC_EV_SHOWN) == 1);
	DO(sc_hide(&c, library));
	clear();
	DO(sc_home(&c, SC_BY_KEY));
	OK(count(SC_EV_SHOWN) == 0);
	DO(sc_hide(&c, dialog));
	// The room is being looked at: only that ends.
	DO(sc_room(&c, true, SC_BY_KEY));
	clear();
	DO(sc_home(&c, SC_BY_PALM));
	OK(!c.room && action(SC_ACT_ROOM_OFF, SC_BY_PALM) == 1 && !c.nodes[library].visible);
	// There is no library (yet).
	DO(sc_node_remove(&c, library));
	DO(sc_show(&c, control, -1));
	DO(sc_home(&c, SC_BY_KEY));
	OK(!c.nodes[control].visible);
	DO(sc_home(&c, SC_BY_KEY));
}

static void
key(enum sc_key k, bool down)
{
	DO(sc_key(&c, k, down, now));
}

// Presses a key n times: each time 80 ms, 80 ms between them.
static void
tap(enum sc_key k, int n)
{
	for (int i = 0; i < n; i++) {
		if (i > 0) {
			rest(0.08);
		}
		key(k, true);
		rest(0.08);
		key(k, false);
	}
}

static void
test_crown(void)
{
	// Once: home, 0.3 s after it has been let go.
	scene(true);
	tap(SC_KEY_CROWN, 1);
	double t0 = now;
	frame_at(t0 + 0.29);
	OK(nev == 0);
	frame_at(t0 + 0.31);
	OK(action(SC_ACT_HOME, SC_BY_KEY) == 1 && c.nodes[library].visible);
	// Twice: the room, and again twice ends it.
	scene(true);
	key(SC_KEY_CROWN, true);
	rest(0.1);
	key(SC_KEY_CROWN, false);
	t0 = now;
	frame_at(t0 + 0.28);
	DO(sc_key(&c, SC_KEY_CROWN, true, t0 + 0.29));
	frame_at(t0 + 0.4);
	key(SC_KEY_CROWN, false);
	t0 = now;
	frame_at(t0 + 0.29);
	OK(!c.room && count(SC_EV_ACTION) == 0);
	frame_at(t0 + 0.31);
	OK(c.room && count(SC_EV_ACTION) == 1 && action(SC_ACT_ROOM_ON, SC_BY_KEY) == 1);
	rest(1);
	clear();
	key(SC_KEY_CROWN, true);
	OK(!c.room && action(SC_ACT_ROOM_OFF, SC_BY_KEY) == 1); // at once
	rest(0.1);
	key(SC_KEY_CROWN, false);
	rest(0.1);
	tap(SC_KEY_CROWN, 1); // the second one of a double click belongs to it
	rest(1);
	OK(count(SC_EV_ACTION) == 1);
	tap(SC_KEY_CROWN, 1); // the next one counts
	rest(1);
	OK(action(SC_ACT_HOME, SC_BY_KEY) == 1);
	// Held in the room view: nothing but its end.
	DO(sc_room(&c, true, SC_BY_KEY));
	clear();
	key(SC_KEY_CROWN, true);
	rest(1);
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_ROOM_OFF, SC_BY_KEY) == 1);
	// Twice, but slowly: home twice.
	scene(true);
	tap(SC_KEY_CROWN, 1);
	t0 = now;
	frame_at(t0 + 0.28);
	DO(sc_key(&c, SC_KEY_CROWN, true, t0 + 0.31)); // the first one is done before this one
	OK(action(SC_ACT_HOME, SC_BY_KEY) == 1);
	frame_at(t0 + 0.4);
	key(SC_KEY_CROWN, false);
	rest(0.4);
	OK(action(SC_ACT_HOME, SC_BY_KEY) == 2 && !c.room);
	// More often: nothing.
	for (int i = 3; i <= 5; i++) {
		clear();
		tap(SC_KEY_CROWN, i);
		rest(1);
		OK(count(SC_EV_ACTION) == 0);
	}
	// Held for half a second.
	scene(true);
	key(SC_KEY_CROWN, true);
	t0 = now;
	frame_at(t0 + 0.49);
	key(SC_KEY_CROWN, false);
	rest(0.4);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_HOME, SC_BY_KEY) == 1);
	scene(true);
	key(SC_KEY_CROWN, true);
	key(SC_KEY_CROWN, true); // the keyboard driver repeats it
	t0 = now;
	frame_at(t0 + 0.49);
	OK(count(SC_EV_ACTION) == 0);
	frame_at(t0 + 0.51);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_RECENTER, SC_BY_KEY) == 1);
	rest(2);
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1);
	// Pressed, let go, held: the click is forgotten.
	scene(true);
	tap(SC_KEY_CROWN, 1);
	rest(0.1);
	key(SC_KEY_CROWN, true);
	rest(0.6);
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_RECENTER, SC_BY_KEY) == 1);
	// Turned while it is down: no click and no reset.
	scene(true);
	key(SC_KEY_CROWN, true);
	rest(0.1);
	DO(sc_crown_turn(&c, 0.25, now));
	rest(1);
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 0 && c.immersion == 0.25);
	// Nor when it has been clicked just before.
	tap(SC_KEY_CROWN, 1);
	rest(0.1);
	key(SC_KEY_CROWN, true);
	DO(sc_crown_turn(&c, 0.25, now));
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 0 && c.immersion == 0.5);
	// Clicked, then turned: that is one after the other.
	tap(SC_KEY_CROWN, 1);
	rest(0.1);
	DO(sc_crown_turn(&c, 0.25, now));
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_HOME, SC_BY_KEY) == 1);
	// Turned when the half second is over, before the next frame has seen that.
	clear();
	key(SC_KEY_CROWN, true);
	DO(sc_crown_turn(&c, -0.25, now + 0.51));
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_RECENTER, SC_BY_KEY) == 1);
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1);
	clear();
	// A release without a press.
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 0);
}

static void
test_function_key(void)
{
	static const int times[] = {1, 2, 3, 4, 5};
	for (int i = 0; i < COUNT(times); i++) {
		scene(true);
		tap(SC_KEY_FUNCTION, times[i]);
		double t0 = now;
		frame_at(t0 + 0.29);
		OK(count(SC_EV_ACTION) == 0);
		frame_at(t0 + 0.31);
		OK(count(SC_EV_ACTION) == (times[i] == 1 || times[i] == 4));
		OK(action(SC_ACT_CONTROL, SC_BY_KEY) == (times[i] == 1) && action(SC_ACT_POINTING, SC_BY_KEY) == (times[i] == 4));
	}
	OK(!c.nodes[control].visible); // that is the business of the shell
	// With volume up: a picture of what is to be seen.
	scene(true);
	key(SC_KEY_FUNCTION, true);
	rest(0.1);
	tap(SC_KEY_VOLUME_UP, 2);
	OK(action(SC_ACT_SCREENSHOT, SC_BY_KEY) == 2 && action(SC_ACT_VOLUME_UP, SC_BY_KEY) == 0);
	tap(SC_KEY_VOLUME_DOWN, 1);
	OK(action(SC_ACT_SCREENSHOT, SC_BY_KEY) == 2 && action(SC_ACT_VOLUME_DOWN, SC_BY_KEY) == 1);
	key(SC_KEY_FUNCTION, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 3);
	clear();
	tap(SC_KEY_FUNCTION, 1); // the click before belongs to it
	rest(0.1);
	key(SC_KEY_FUNCTION, true);
	tap(SC_KEY_VOLUME_UP, 1);
	key(SC_KEY_FUNCTION, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_SCREENSHOT, SC_BY_KEY) == 1);
	// The volume.
	clear();
	key(SC_KEY_VOLUME_UP, true);
	OK(action(SC_ACT_VOLUME_UP, SC_BY_KEY) == 1); // at once
	key(SC_KEY_VOLUME_UP, false);
	tap(SC_KEY_VOLUME_DOWN, 3);
	OK(action(SC_ACT_VOLUME_DOWN, SC_BY_KEY) == 3 && count(SC_EV_ACTION) == 4);
	// It ends the room view and does nothing else.
	DO(sc_room(&c, true, SC_BY_KEY));
	clear();
	key(SC_KEY_FUNCTION, true);
	OK(!c.room && count(SC_EV_ACTION) == 1);
	rest(0.1);
	key(SC_KEY_FUNCTION, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1);
	// Keys that do not exist.
	DO(sc_key(&c, SC_KEYS, true, now));
	DO(sc_key(&c, (enum sc_key)-1, true, now));
	DO(sc_key(&c, SC_KEY_CROWN, true, NAN));
	DO(sc_key(&c, SC_KEY_CROWN, false, NAN));
	rest(1);
	OK(action(SC_ACT_HOME, SC_BY_KEY) == 1);
}

// Every event of a key comes through a process of its own: a release can be there before its press.
static void
test_keys_overtaken(void)
{
	scene(true);
	key(SC_KEY_CROWN, false);
	rest(0.03);
	key(SC_KEY_CROWN, true);
	OK(!c.keys[SC_KEY_CROWN].down);
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_HOME, SC_BY_KEY) == 1);
	// Only the first press after it; the next one is a press as always.
	clear();
	key(SC_KEY_CROWN, true);
	OK(c.keys[SC_KEY_CROWN].down);
	rest(0.6);
	key(SC_KEY_CROWN, false);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_RECENTER, SC_BY_KEY) == 1);
	// A release long ago has nothing to do with the press.
	scene(true);
	key(SC_KEY_CROWN, false);
	rest(0.12);
	key(SC_KEY_CROWN, true);
	OK(c.keys[SC_KEY_CROWN].down);
	rest(0.6);
	key(SC_KEY_CROWN, false);
	OK(action(SC_ACT_RECENTER, SC_BY_KEY) == 1);
	// The room view ends with the press, and nothing else happens.
	DO(sc_room(&c, true, SC_BY_KEY));
	clear();
	key(SC_KEY_FUNCTION, false);
	key(SC_KEY_FUNCTION, true);
	OK(!c.room && !c.keys[SC_KEY_FUNCTION].down);
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_ROOM_OFF, SC_BY_KEY) == 1);
	// The volume: one step.
	clear();
	key(SC_KEY_VOLUME_UP, false);
	key(SC_KEY_VOLUME_UP, true);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_VOLUME_UP, SC_BY_KEY) == 1 && !c.keys[SC_KEY_VOLUME_UP].down);
}

// Turns a point about the vertical axis through o, then moves it from o to p.
static void
taken_along(const double o[3], double yaw, const double p[3], const double v[3], double out[3])
{
	double a = rad(yaw), x = v[0] - o[0], z = v[2] - o[2];
	out[0] = p[0] + x * cos(a) + z * sin(a);
	out[1] = p[1] + v[1] - o[1];
	out[2] = p[2] - x * sin(a) + z * cos(a);
}

static void
test_recenter(void)
{
	scene(true);
	int fixed = add_window("fixed"), away = add_window("away"), beside = add_window("beside");
	struct sc_pose pose = {.p = {1.2, 1.4, -1.5}};
	turned(-38, 0, pose.q);
	DO(sc_window_set(&c, beside, &pose, 1));
	pose.p[0] = -1.2;
	turned(38, 0, pose.q);
	DO(sc_window_set(&c, fixed, &pose, 1));
	DO(sc_window_place(&c, away, -1));
	DO(sc_window_lock(&c, fixed, true));
	DO(sc_window_min(&c, away, true));
	DO(sc_window_raise(&c, win, -1));
	DO(sc_show(&c, control, -1));
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	const double from[3] = {0, 1.6, 0}, to[3] = {1, 1.5, 0.5};
	head(1, 1.5, 0.5, 75, 12);
	c.nodes[control].wanted = c.nodes[control].visible = true;
	key(SC_KEY_CROWN, true);
	rest(0.51);
	OK(action(SC_ACT_RECENTER, SC_BY_KEY) == 1);
	// Everything has the same place as before, seen from the new one: the pitch of the head does not count.
	const int moved[] = {win, away, beside};
	for (int i = 0; i < COUNT(moved); i++) {
		double want[3], got[3], old[3];
		const double z[3] = {0, 0, 1};
		taken_along(from, 75, to, was[moved[i]].pose.p, want);
		NEAR3(c.nodes[moved[i]].pose.p, want, 1e-9);
		rotate(was[moved[i]].pose.q, z, old);
		taken_along(((const double[3]){0, 0, 0}), 75, ((const double[3]){0, 0, 0}), old, want);
		rotate(c.nodes[moved[i]].pose.q, z, got);
		NEAR3(got, want, 1e-9);
		NEAR(c.nodes[moved[i]].mpdp, was[moved[i]].mpdp, 1e-15);
	}
	NEAR3(c.nodes[fixed].pose.p, was[fixed].pose.p, 0);
	OK(c.nodes[fixed].locked && c.nodes[away].min);
	STANDS(dock, 75, -31, 1.765, -31);
	OK(c.focus == win && sc_in_view(&in.head, &c.nodes[win].pose));
	// Once more from the same place: nothing moves.
	memcpy(was, c.nodes, sizeof(was));
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	NEAR3(c.nodes[win].pose.p, was[win].pose.p, 1e-12);
	NEAR3(c.nodes[beside].pose.p, was[beside].pose.p, 1e-12);
	// The row goes along: the next window takes the next place in it.
	int next = add_window("next");
	head(1, 1.5, 0.5, 75, 0);
	frames(1);
	DO(sc_window_place(&c, next, -1));
	STANDS(next, 75, 0, 1.685, 0);
}

static void
test_recenter_panels(void)
{
	scene(true);
	DO(sc_show(&c, control, -1));
	head(0.3, 1.6, 0.2, 60, 0);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(control, 60, -2, 1.5, 0);
	STANDS(dock, 60, -31, 1.765, -31);
	// The focus window is out of view then. It is put in front of the user, unless they have fixed it where it is (3.2).
	for (int fixed = 0; fixed < 2; fixed++) {
		scene(true);
		head(0, 1.6, 0, -60, 0);
		frames(1);
		DO(sc_recenter(&c, SC_BY_PROGRAM));
		set_window(win, 0, 0, 1.75);
		DO(sc_window_lock(&c, win, fixed));
		head(0, 1.6, 0, 60, 5);
		frames(1);
		clear();
		DO(sc_recenter(&c, SC_BY_PROGRAM));
		if (fixed) {
			NEAR3(c.nodes[win].pose.p, ((const double[3]){0, 1.6, -1.75}), 1e-9);
		} else {
			STANDS(win, 60, 5, 1.75, 0);
		}
		OK(c.nodes[win].locked == fixed && c.focus == win);
	}
	// It is in view: it stays.
	scene(true);
	DO(sc_window_lock(&c, win, true));
	head(0, 1.6, 0, 30, 0);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(dock, 30, -31, 1.765, -31);
	int next = add_window("next");
	DO(sc_window_place(&c, next, -1));
	STANDS(next, 30, 0, 1.75, 0); // the fixed one is not in the row any more
	head(0, 1.6, 0, 0, 0);
	STANDS(win, 0, 0, 1.75, 0);
	// Everything in front of the head comes along at once, and the windows are behind the panel where it stands now.
	scene(true);
	int keyboard = add("keyboard", SC_KEYBOARD, 744, 400), volume = add("volume", SC_VOLUME, 242, 56);
	set_window(win, 0, -2, 1);
	head(0, 1.6, 0, 50, 0);
	frames(1);
	DO(sc_show(&c, control, -1));
	DO(sc_show(&c, keyboard, -1));
	DO(sc_show(&c, volume, -1));
	rest(1);
	NEAR(stepped(win), 0.05, 1e-9);
	head(0, 1.6, 0, 55, 0);
	DO(sc_recenter(&c, SC_BY_PROGRAM)); // the head of the last frame
	double low = -2 - deg(atan(400.0 / 1280 + 104 * law(1, 0.839))) - 13.2; // the window is 1 m wide and 1 m away
	STANDS(keyboard, 50, low, 0.45, low);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(control, 55, -2, 1.5, 0);
	STANDS(volume, 55, 16.5, 1, 16.5);
	STANDS(win, 55, -2, 1, -2);
	rest(0.6);
	NEAR(stepped(win), 0.55, 1e-9);
	// Something is to be typed in a dialog: the keyboard goes to where that is now (3.8), whichever of them was there first.
	for (int i = 0; i < 4; i++) {
		scene(i / 2);
		int dialog = i % 2 ? add("dialog", SC_DIALOG, 640, 300) : -1;
		keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
		dialog = dialog < 0 ? add("dialog", SC_DIALOG, 640, 300) : dialog;
		DO(sc_show(&c, dialog, -1));
		DO(sc_show(&c, keyboard, -1));
		STANDS(keyboard, 0, -30, 0.45, -30);
		head(0, 1.6, 0, 25, 0); // not so far that the dialog comes along by itself
		rest(1);
		STANDS(dialog, 0, 0, 1.1, 0);
		DO(sc_recenter(&c, SC_BY_PROGRAM));
		STANDS(dialog, 25, 0, 1.1, 0);
		STANDS(keyboard, 25, -30, 0.45, -30);
	}
	// Nobody has been seen yet.
	start(0);
	DO(sc_recenter(&c, SC_BY_KEY));
	OK(nev == 0);
}

// 6.4: a window that is opened somewhere else makes that the place everything is arranged for.
static void
test_origin(void)
{
	static const struct {
		double x, yaw;
		bool here;
	} t[] = {{0.49, 0, false}, {0.51, 0, true}, {0, 44, false}, {0, 46, true}, {0, -46, true}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		int a = add_window("a");
		head(t[i].x, 1.6, 0, t[i].yaw, 0);
		frames(1);
		struct sc_pose was = c.nodes[win].pose;
		DO(sc_window_place(&c, a, -1));
		DO(sc_recenter(&c, SC_BY_PROGRAM));
		bool same = dist(c.nodes[win].pose.p, was.p) < 1e-9;
		OK(same == t[i].here);
	}
}

// 3.6: a menu whose panel or window has gone while it was not visible itself does not come back with it.
static void
test_menu_forgotten(void)
{
	scene(true);
	int a = add_window("a");
	DO(sc_show(&c, control, -1));
	int menu = menu_on(control, 150, 80, SC_BELOW);
	OK(c.nodes[menu].visible);
	DO(sc_room(&c, true, SC_BY_KEY));
	DO(sc_room(&c, false, SC_BY_KEY));
	OK(c.nodes[control].visible && c.nodes[menu].visible); // nothing has gone
	DO(sc_room(&c, true, SC_BY_KEY));
	DO(sc_window_place(&c, a, -1)); // that closes the panel
	DO(sc_room(&c, false, SC_BY_KEY));
	OK(!c.nodes[control].visible && !c.nodes[menu].visible);
	DO(sc_show(&c, control, dock));
	OK(c.nodes[control].visible && !c.nodes[menu].visible);
	// It is asked for just after its panel has been closed.
	DO(sc_hide(&c, control));
	DO(sc_show(&c, menu, control));
	DO(sc_show(&c, control, dock));
	OK(c.nodes[control].visible && !c.nodes[menu].visible);
	// The one of a window that is minimised while the room is looked at.
	menu_on(bar_of(a), 150, 80, SC_BELOW);
	OK(c.nodes[menu].visible);
	DO(sc_room(&c, true, SC_BY_KEY));
	DO(sc_window_min(&c, a, true));
	DO(sc_room(&c, false, SC_BY_KEY));
	DO(sc_window_raise(&c, a, -1));
	OK(c.nodes[a].visible && !c.nodes[menu].visible);
}

// After a restart the windows are put back while the user is somewhere else. A reset of the view brings them (6.4).
// The windows of the last run stand where they were, in no row. The next one comes up in front of them all the same (3.1).
static void
test_new_after_last_run(void)
{
	static struct sc last;
	scene(true);
	int a = add_window("a");
	DO(sc_window_place(&c, a, -1));
	frames(1);
	last = c;
	start(200);
	add_panels(true);
	a = add_window("a");
	head(0, 1.6, 0, 0, 0);
	frames(1);
	DO(sc_set_stand(&c, 1, last.stand[1].origin.p, 0, 0, NULL));
	const int back[2] = {win, a};
	for (int i = 0; i < 2; i++) {
		const struct sc_node *n = &last.nodes[sc_node_find(&last, c.nodes[back[i]].id)];
		DO(sc_window_set(&c, back[i], &n->pose, n->w_dp * n->mpdp));
	}
	frames(2);
	STANDS(win, 0, 0, 1.75, 0);
	STANDS(a, 0, 0, 1.685, 0);
	int b = add_window("b");
	DO(sc_window_place(&c, b, -1));
	STANDS(b, 0, 0, 1.62325, 0);
}

static void
test_origin_given(void)
{
	const double desk[3] = {0, 1.6, 0}, none[3] = {0, NAN, 0};
	for (int late = 0; late < 2; late++) { // is the head known before the windows?
		start(100);
		add_panels(true);
		int a = add_window("a");
		head(2, 1.2, 1, 90, 0);
		if (late) {
			frames(2);
		}
		DO(sc_set_stand(&c, 1, desk, 10, 20, NULL));
		DO(sc_set_stand(&c, 1, none, 50, 50, NULL));
		DO(sc_set_stand(&c, 1, desk, NAN, 50, NULL));
		DO(sc_set_stand(&c, 1, desk, 50, NAN, NULL));
		struct sc_pose pose = {.q = {0, 0, 0, 1}};
		for (int i = 0; i < 2; i++) {
			direction(i ? 10 : 70, 0, pose.p);
			for (int k = 0; k < 3; k++) {
				pose.p[k] = desk[k] + 1.5 * pose.p[k];
			}
			DO(sc_window_set(&c, i ? win : a, &pose, 1));
		}
		frames(2);
		NEAR3(c.nodes[win].pose.p, pose.p, 0);
		NEAR(c.front, 20, 0); // what is around the user has not turned to where they look now
		DO(sc_recenter(&c, SC_BY_KEY));
		NEAR(c.front, 90, 1e-9);
		const double yaw[2] = {150, 90};
		for (int i = 0; i < 2; i++) {
			direction(yaw[i], 0, pose.p);
			for (int k = 0; k < 3; k++) {
				pose.p[k] = in.head.p[k] + 1.5 * pose.p[k];
			}
			NEAR3(c.nodes[i ? win : a].pose.p, pose.p, 1e-9);
		}
	}
}

static void
test_immersion(void)
{
	scene(false);
	rest(2);
	OK(c.immersion == 0 && nev == 0);
	DO(sc_crown_turn(&c, 0.25, now));
	double t0 = now;
	OK(nev == 1 && event(SC_EV_IMMERSION, 0)->value == 0.25 && event(SC_EV_IMMERSION, 0)->phase == SC_MOVE);
	frame_at(t0 + 0.9);
	DO(sc_crown_turn(&c, 0.25, now));
	frame_at(t0 + 1.89);
	OK(nev == 2);
	frame_at(t0 + 1.91); // one second after the last change
	OK(nev == 3 && event(SC_EV_IMMERSION, -1)->value == 0.5 && event(SC_EV_IMMERSION, -1)->phase == SC_END);
	rest(3);
	OK(nev == 3);
	clear();
	DO(sc_crown_turn(&c, 2, now));
	OK(c.immersion == 1 && nev == 1);
	DO(sc_crown_turn(&c, 0.1, now)); // it cannot be more
	OK(nev == 1);
	DO(sc_crown_turn(&c, -7, now));
	OK(c.immersion == 0 && nev == 2);
	DO(sc_set_immersion(&c, 0.3));
	DO(sc_set_immersion(&c, 0.3));
	DO(sc_set_immersion(&c, NAN));
	DO(sc_crown_turn(&c, INFINITY, now));
	OK(c.immersion == 0.3 && nev == 3);
	DO(sc_set_immersion(&c, 1.5));
	OK(c.immersion == 1);
	DO(sc_set_immersion(&c, 0));
	for (int i = 0; i < 6; i++) { // as many steps back as forwards: that is nothing, and not 3e-17
		DO(sc_crown_turn(&c, i < 3 ? 0.05 : -0.05, now));
		OK(c.immersion == 0 ? i == 5 : i < 5);
	}
	for (int i = 0; i < 20; i++) {
		OK(c.immersion < 1);
		DO(sc_crown_turn(&c, 0.05, now));
	}
	OK(c.immersion == 1);
	rest(2);
	clear();
	DO(sc_crown_turn(&c, -0.5, NAN)); // then it was now
	rest(0.9);
	OK(nev == 1);
	rest(0.2);
	OK(nev == 2 && event(SC_EV_IMMERSION, -1)->phase == SC_END);
}

static void
faces_to(double yaw, double pitch) // in the next frame
{
	head(in.head.p[0], in.head.p[1], in.head.p[2], yaw, pitch);
	frames(1);
}

// 6.6: where the front of other surroundings is.
static void
test_front(void)
{
	start(100);
	head(0.3, 1.6, 0.2, 25, 10);
	DO(sc_set_scenery(&c, true)); // as it was at the end of the last session: before anybody knows where the user is
	DO(sc_set_immersion(&c, 0.5));
	NEAR(sc_immersion_drawn(&c), 0.5, 0);
	frames(1);
	NEAR(c.front, 25, 1e-9);
	NEAR(sc_immersion_drawn(&c), 0.5, 0);
	faces_to(-40, 0);
	rest(1);
	NEAR(c.front, 25, 1e-9); // it stays where it is while the user looks around
	DO(sc_set_scenery(&c, true)); // another one in place of this one
	DO(sc_set_immersion(&c, 1));
	DO(sc_set_immersion(&c, 0.1));
	NEAR(c.front, 25, 1e-9);
	DO(sc_set_scenery(&c, false));
	NEAR(c.front, 25, 1e-9); // the old one is still seen for a moment
	DO(sc_set_scenery(&c, true));
	NEAR(c.front, -40, 1e-9);
	// From nothing: with the crown, and with a slider that has stopped just above nothing, where nobody sees anything yet.
	DO(sc_crown_turn(&c, -1, now));
	faces_to(70, 80);
	DO(sc_crown_turn(&c, 0.05, now));
	NEAR(c.front, 70, 1e-6);
	DO(sc_set_immersion(&c, 0.01));
	faces_to(-100, -20);
	NEAR(c.front, 70, 1e-6);
	DO(sc_set_immersion(&c, 0.015));
	NEAR(c.front, 70, 1e-6);
	DO(sc_set_immersion(&c, 0.3));
	NEAR(c.front, -100, 1e-9);
	// The room is looked at in between; a window comes up somewhere else (6.4).
	faces_to(110, 0);
	DO(sc_room(&c, true, SC_BY_KEY));
	rest(1);
	DO(sc_room(&c, false, SC_BY_KEY));
	NEAR(c.front, -100, 1e-9);
	win = add_window("w");
	DO(sc_window_place(&c, win, -1));
	NEAR(sc_yaw_deg(c.stand[1].origin.q), 110, 1e-9);
	NEAR(c.front, -100, 1e-9);
	key(SC_KEY_CROWN, true);
	rest(0.51);
	OK(action(SC_ACT_RECENTER, SC_BY_KEY) == 1);
	NEAR(c.front, 110, 1e-9);
	key(SC_KEY_CROWN, false);
	// Without a camera picture there is no circle: whoever walks away keeps all of it.
	head(5, 1.6, 0, 0, 0);
	DO(sc_set_immersion(&c, 1));
	rest(1);
	NEAR(sc_immersion_drawn(&c), 1, 0);
	OK(!c.far && count(SC_EV_SAFETY) == 0);
}

// The user stands so far from the middle of the circle, in some direction, and stays there.
static void
stand_away(double d)
{
	static int way;
	double a = 2.4 * way++;
	head(d * cos(a), way % 2 ? 0.9 : 1.9, d * sin(a), in.head.p[0] > 0 ? 50 : -90, 0); // sitting or on tiptoe
	rest(0.4);
}

// 6.7
static void
test_circle(void)
{
	static const struct {
		double d, drawn;
	} t[] = {{0, 1}, {0.5, 1}, {0.6, 0.9}, {1, 0.5}, {1.4, 0.1}, {1.5, 0}, {1.6, 0}, {4, 0}, {1.25, 0.25}, {0.3, 1}};
	scene(false);
	c.cfg.mr = true;
	for (int k = 0; k < 3; k++) {
		double v = k == 0 ? 1 : k == 1 ? 0.7 : 0.521;
		DO(sc_set_immersion(&c, v));
		for (int i = 0; i < COUNT(t); i++) {
			stand_away(t[i].d);
			NEAR(sc_immersion_drawn(&c), v * t[i].drawn, 1e-9);
			OK(c.immersion == v);
			OK(c.far == (t[i].d > 0.5)); // back at 0.3
		}
	}
	// Whoever sees enough of the room anyway is left alone.
	DO(sc_set_immersion(&c, 0.52));
	clear();
	stand_away(3);
	NEAR(sc_immersion_drawn(&c), 0.52, 0);
	OK(count(SC_EV_SAFETY) == 0);
	// Not faster than in 0.3 s from everything to nothing, and back.
	head(0, 1.6, 0, 0, 0);
	DO(sc_set_immersion(&c, 1));
	rest(1);
	head(3, 1.6, 0, 0, 0);
	double t0 = now;
	frame_at(t0 + 0.03);
	NEAR(sc_immersion_drawn(&c), 0.9, 1e-9);
	frame_at(t0 + 0.24);
	NEAR(sc_immersion_drawn(&c), 0.2, 1e-9);
	frame_at(t0 + 0.24);
	NEAR(sc_immersion_drawn(&c), 0.2, 1e-9);
	frame_at(t0 + 0.32);
	NEAR(sc_immersion_drawn(&c), 0, 0);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	NEAR(sc_immersion_drawn(&c), 0, 0); // it does not close all at once
	frame_at(t0 + 0.38);
	NEAR(sc_immersion_drawn(&c), 0.2, 1e-9);
	frame_at(t0 + 0.61);
	frame_at(t0 + 0.63);
	NEAR(sc_immersion_drawn(&c), 1, 0);
	// Turned down while the user is away: the little that is left of it comes back.
	head(4.6, 1.6, 0, 0, 0);
	rest(0.5);
	NEAR(sc_immersion_drawn(&c), 0, 0);
	DO(sc_set_immersion(&c, 0.4));
	rest(0.15);
	NEAR(sc_immersion_drawn(&c), 0.2, 0.01);
	rest(0.2);
	NEAR(sc_immersion_drawn(&c), 0.4, 0);
	// Nobody has been seen yet: the middle is where the head is found, not where the windows of the last run belong.
	start(100);
	c.cfg.mr = true;
	in.head_valid = false;
	DO(sc_set_stand(&c, 1, ((const double[3]){0, 1.6, 0}), 90, 90, NULL));
	DO(sc_set_immersion(&c, 1));
	head(3, 1.6, 0, 10, 0);
	rest(1);
	NEAR(sc_immersion_drawn(&c), 1, 0);
	in.head_valid = true;
	rest(1);
	NEAR(sc_immersion_drawn(&c), 1, 0);
	OK(count(SC_EV_SAFETY) == 0);
	// The head is lost out there: it stays as it is.
	head(4, 1.6, 0, 10, 0);
	rest(1);
	in.head_valid = false;
	head(3, 1.6, 0, 10, 0);
	rest(1);
	NEAR(sc_immersion_drawn(&c), 0.5, 1e-9);
}

static bool
warned(bool on) // exactly this has been said since the last clear(), once
{
	const struct sc_event *e = event(SC_EV_SAFETY, 0);
	bool yes = count(SC_EV_SAFETY) == 1 && e->flag == on && e->node == -1 && e->region == -1;
	clear();
	return yes;
}

static void
test_circle_events(void)
{
	scene(true);
	c.cfg.mr = true;
	DO(sc_set_immersion(&c, 0.8));
	frames(1);
	head(0.5, 1.6, 0, 0, 0);
	rest(0.2);
	OK(count(SC_EV_SAFETY) == 0);
	head(0.51, 1.6, 0, 0, 0);
	frames(1);
	OK(warned(true));
	head(2, 1.6, 0, 0, 0);
	rest(3);
	head(0.46, 1.6, 0, 0, 0);
	rest(0.5);
	OK(count(SC_EV_SAFETY) == 0); // once, and not over and over again at the edge
	head(0.44, 1.6, 0, 0, 0);
	frames(1);
	OK(warned(false));
	head(0.49, 1.6, 0, 0, 0);
	rest(0.5);
	OK(count(SC_EV_SAFETY) == 0);
	head(0, 1.6, -0.6, 0, 0);
	frames(1);
	OK(warned(true));
	// The setting ends it, too; what is said about the setting is the setting.
	DO(sc_set_immersion(&c, 0.52));
	OK(event(SC_EV_IMMERSION, 0)->value == 0.52);
	frames(1);
	OK(warned(false));
	rest(0.4);
	NEAR(sc_immersion_drawn(&c), 0.52, 0);
	// The user has seen where the way went, and from here on does not: this is the middle now.
	head(-3, 1.6, 2, 0, 0);
	rest(1);
	head(0, 1.6, -0.6, 0, 0);
	rest(1);
	clear();
	DO(sc_set_immersion(&c, 0.6));
	OK(event(SC_EV_IMMERSION, 0)->value == 0.6 && event(SC_EV_IMMERSION, 0)->phase == SC_MOVE);
	frames(1);
	OK(count(SC_EV_SAFETY) == 0);
	clear();
	rest(1);
	OK(event(SC_EV_IMMERSION, 0)->value == 0.6 && event(SC_EV_IMMERSION, 0)->phase == SC_END);
	OK(count(SC_EV_SAFETY) == 0);
	NEAR(sc_immersion_drawn(&c), 0.6, 0);
	head(0, 1.6, 0, 0, 0);
	frames(1);
	OK(warned(true));
	rest(1);
	NEAR(sc_immersion_drawn(&c), 0.6 * 0.9, 1e-9);
	DO(sc_set_immersion(&c, 0.7)); // more of it is not a new beginning
	rest(1);
	NEAR(sc_immersion_drawn(&c), 0.7 * 0.9, 1e-9);
	OK(count(SC_EV_SAFETY) == 0);
	DO(sc_set_immersion(&c, 0.6));
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	frames(1);
	OK(warned(false));
	// A window that is opened out here belongs here (6.4); the circle stays where it was.
	head(0, 1.6, -1, 0, 0);
	rest(0.5);
	OK(warned(true));
	int a = add_window("a");
	DO(sc_window_place(&c, a, -1));
	NEAR3(c.stand[1].origin.p, in.head.p, 1e-12);
	clear();
	rest(0.5);
	NEAR(sc_immersion_drawn(&c), 0.3, 1e-9);
	OK(count(SC_EV_SAFETY) == 0);
	key(SC_KEY_CROWN, true);
	rest(0.51);
	OK(warned(false));
	key(SC_KEY_CROWN, false);
	rest(0.4);
	NEAR(sc_immersion_drawn(&c), 0.6, 0);
	clear();
	head(0, 1.6, 0, 0, 0);
	frames(1);
	OK(warned(true)); // that is away now
	rest(1);
	NEAR(sc_immersion_drawn(&c), 0.3, 1e-9);
	// Whoever looks at the room has understood. What is left of the picture stays as it is while it goes out of sight.
	DO(sc_room(&c, true, SC_BY_KEY));
	frames(1);
	OK(warned(false));
	NEAR(sc_immersion_drawn(&c), 0.3, 1e-9);
	head(0.8, 1.6, 0, 0, 0);
	rest(2);
	OK(count(SC_EV_SAFETY) == 0);
	NEAR(sc_immersion_drawn(&c), 0.3, 1e-9);
	// The user sees where the way goes until that is over, and that is the middle then.
	DO(sc_room(&c, false, SC_BY_KEY));
	double t0 = now;
	frame_at(t0 + 0.06);
	NEAR(sc_immersion_drawn(&c), 0.6 * 0.7, 1e-9);
	rest(1);
	NEAR(sc_immersion_drawn(&c), 0.6, 0);
	OK(count(SC_EV_SAFETY) == 0);
	head(0.8, 1.6, 0.6, 0, 0);
	frames(1);
	OK(warned(true));
	DO(sc_room(&c, true, SC_BY_KEY));
	DO(sc_set_immersion(&c, 0.5)); // with little enough of it there is no circle, whatever they look at
	rest(1);
	OK(warned(false));
	NEAR(sc_immersion_drawn(&c), 0.5, 0);
	DO(sc_room(&c, false, SC_BY_KEY));
	head(0, 1.6, 0, 0, 0);
	DO(sc_set_immersion(&c, 0.6));
	rest(1);
	OK(count(SC_EV_SAFETY) == 0);
	// The user comes back from where nothing was left: the front is where they look then (6.6).
	DO(sc_set_scenery(&c, true));
	NEAR(c.front, 0, 1e-9);
	head(0, 1.6, 2, 120, 0);
	rest(1);
	NEAR(c.front, 0, 1e-9);
	head(0, 1.6, 1.51, 60, 0);
	rest(1);
	NEAR(c.front, 0, 1e-9);
	head(0, 1.6, 1.4, 30, 0);
	rest(1);
	NEAR(c.front, 30, 1e-9);
	head(0, 1.6, 0.6, 0, 0);
	rest(1);
	NEAR(c.front, 30, 1e-9);
	// The camera picture goes away.
	clear();
	c.cfg.mr = false;
	frames(1);
	OK(warned(false));
	rest(0.3);
	NEAR(sc_immersion_drawn(&c), 0.6, 0);
}

/*
 * What holds everything together.
 */

static void
test_ring(void)
{
	scene(false);
	struct sc_event e;
	// Nobody reads: the first 256 stay, the rest is counted.
	for (int i = 0; i < 300; i++) {
		sc_set_immersion(&c, (i + 1) / 1000.0);
	}
	OK(c.ev_lost == 44);
	int n = 0;
	while (sc_event_next(&c, &e)) {
		OK(e.type == SC_EV_IMMERSION && fabs(e.value - ++n / 1000.0) < 1e-12);
	}
	OK(n == 256);
	// Round and round.
	for (int i = 0; i < 1000; i++) {
		sc_set_immersion(&c, (i % 7) / 10.0);
		sc_set_immersion(&c, 0.9);
		OK(sc_event_next(&c, &e) && e.value == (i % 7) / 10.0 && sc_event_next(&c, &e) && e.value == 0.9);
	}
	OK(c.ev_lost == 44 && !sc_event_next(&c, &e));
}

static void
test_bad_input(void)
{
	scene(true);
	double at[3];
	struct sc_input good = in;
	// Lengths do not matter: a direction is a direction.
	look(win, 200, 300);
	double x = c.hover_x;
	for (int i = 0; i < 4; i++) {
		in.head.q[i] *= -3;
	}
	in.t = now += FRAME;
	for (int i = 0; i < 3; i++) {
		in.gaze_d[i] *= 7;
	}
	DO(sc_step(&c, &in));
	OK(c.hover_node == win && fabs(c.hover_x - x) < 1e-9);
	NEAR3(c.head.p, good.head.p, 0);
	NEAR(hypot(hypot(c.head.q[0], c.head.q[1]), hypot(c.head.q[2], c.head.q[3])), 1, 1e-12);
	// The head.
	static const double wrong[] = {NAN, INFINITY, -INFINITY, 1e300};
	for (int i = 0; i < COUNT(wrong) * 2 + 1; i++) {
		in = good;
		frames(1);
		OK(c.head_ok);
		if (i == COUNT(wrong) * 2) {
			memset(in.head.q, 0, sizeof(in.head.q));
		} else if (i & 1) {
			in.head.p[1] = wrong[i / 2];
		} else {
			in.head.q[2] = wrong[i / 2];
		}
		frames(1);
		OK(!c.head_ok && c.pointer == SC_BY_NONE);
	}
	// The eyes, a hand, a controller: as if they were not there.
	in = good;
	blink();
	rest(0.2);
	for (int i = 0; i < 5; i++) {
		in.t = now += FRAME;
		in.gaze_d[0] = i == 0 ? NAN : 0;
		in.gaze_d[1] = 0;
		in.gaze_d[2] = i == 1 ? INFINITY : i == 2 ? 0 : -1;
		in.gaze_o[1] = i == 3 ? NAN : 1.6;
		DO(sc_step(&c, &in));
		OK(i == 4 ? c.gaze_t == now : c.gaze_t < now);
	}
	clear();
	in.hand[1].pinch_m = NAN;
	frames(1);
	in.hand[1].pinch_m = 0.001;
	in.hand[1].pinch_p[2] = NAN;
	frames(1);
	OK(!c.hand_closed[1] && nev == 0);
	point(win, 600, 400, at);
	aim(1, right_hand, at);
	memset(in.ctrl[1].aim.q, 0, sizeof(in.ctrl[1].aim.q));
	frames(1);
	aim(1, right_hand, at);
	in.ctrl[1].trigger = NAN;
	frames(1);
	OK(c.pointer == SC_BY_EYES);
	in.ctrl[1].trigger = 0;
	frames(1);
	OK(c.pointer == SC_BY_CTRL_RIGHT);
	// The clock neither goes back nor stops for ever.
	double t = c.t;
	in.t = NAN;
	DO(sc_step(&c, &in));
	in.t = t - 5;
	DO(sc_step(&c, &in));
	OK(c.t == t);
	frames(1);
	OK(c.t == now);
	// The palm.
	in = good;
	raise_palm(0, 0.4, 0, 0, at, at);
	in.hand[0].palm_n[0] = NAN;
	rest(1);
	in.hand[0].palm_n[0] = 0;
	in.hand[0].palm_n[2] = 0;
	rest(1);
	in.hand[0].palm_n[2] = 1;
	in.hand[0].open = NAN;
	rest(1);
	OK(c.palm_hand == -1);
}

// Everything is asked for before the head is known.
static void
test_before_the_head(void)
{
	for (int t = 0; t <= 10; t += 10) { // time may begin at 0
		start(t);
		in.head_valid = in.gaze_valid = false;
		int d = add("dock", SC_DOCK, 572, 148), l = add("library", SC_LIBRARY, 1128, 880);
		int k = add("keyboard", SC_KEYBOARD, 744, 400), v = add("volume", SC_VOLUME, 242, 56);
		int a = add_window("a"), b = add_window("b"), e = add_window("e"), none = add_window("none");
		struct sc_pose pose = {.p = {1, 1, -1}, .q = {0, 0, 0, 1}};
		DO(sc_window_place(&c, a, -1));
		DO(sc_window_place(&c, b, d));
		DO(sc_window_set(&c, e, &pose, 1.28));
		DO(sc_window_raise(&c, b, -1));
		DO(sc_show(&c, l, d));
		DO(sc_show(&c, k, -1));
		DO(sc_show(&c, v, -1));
		DO(sc_show(&c, d, -1));
		frames(3);
		OK(!c.nodes[d].visible && !c.nodes[l].visible && !c.nodes[a].visible && !c.nodes[k].visible && !c.nodes[v].visible);
		clear();
		head(0.2, 1.5, 0, 30, -8);
		in.head_valid = true;
		frames(1);
		STANDS(d, 30, -31, 1.765, -31);
		STANDS(l, 30, -1, 1.5, 0);
		STANDS(a, 30, -8, 1.75, 0);
		STANDS(b, 30, -1, 1.685, 0);
		STANDS(v, 30, 8.5, 1, 0);
		OK(c.nodes[a].visible && c.nodes[b].visible && c.nodes[k].visible && !c.nodes[none].visible && c.focus == b);
		OK(shown(d, true, SC_WHY_ASKED) && shown(l, true, SC_WHY_ASKED) && shown(a, true, SC_WHY_ASKED));
		NEAR(deg(atan2(-(c.nodes[k].pose.p[0] - 0.2), -c.nodes[k].pose.p[2])), 30, 1e-6); // under the window with the focus
		NEAR3(c.nodes[e].pose.p, pose.p, 0);
		NEAR(c.nodes[e].law, law(sqrt(0.64 + 0.25 + 1), 0.839), 1e-12);
		OK(c.shift_on && c.nodes[a].back > 0);
	}
	// Whoever places a window that somebody has put somewhere means it. The one that is asked for last gets the focus.
	start(0);
	in.head_valid = false;
	int a = add_window("a"), b = add_window("b"), e = add_window("e");
	struct sc_pose pose = {.p = {1, 1, -1}, .q = {0, 0, 0, 1}};
	DO(sc_window_set(&c, a, &pose, 1.28));
	OK(c.nodes[a].visible);
	DO(sc_window_place(&c, b, -1));
	DO(sc_window_place(&c, a, -1));
	OK(!c.nodes[a].visible);
	DO(sc_window_place(&c, e, -1));
	DO(sc_window_only(&c, e));
	OK(c.only == -1 && !c.nodes[e].visible);
	DO(sc_window_set(&c, e, &pose, 1.28)); // now it has a place
	OK(c.nodes[e].visible);
	DO(sc_window_place(&c, b, -1));
	frames(1);
	OK(c.nodes[e].visible && !c.nodes[a].visible && !c.nodes[b].visible);
	head(0.2, 1.5, 0, 30, -8);
	in.head_valid = true;
	frames(1);
	OK(c.nodes[a].visible && c.nodes[b].visible && c.focus == b);
	STANDS(a, 30, -8, 1.75, 0);
	// The place where the head was seen first is where everything has been put, whatever its pitch.
	start(0);
	in.head_valid = false;
	e = add_window("e");
	pose = (struct sc_pose){.p = {-0.6, 1.6, -1.4}, .q = {0, 0, 0, 1}};
	DO(sc_window_set(&c, e, &pose, 1.28));
	head(0.2, 1.5, 0, 30, -8);
	in.head_valid = true;
	frames(1);
	head(0.2, 1.5, 0, 30, 15);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	NEAR3(c.nodes[e].pose.p, pose.p, 1e-12);
	// A key can be pressed as well.
	start(0);
	library = add("library", SC_LIBRARY, 1128, 880);
	in.head_valid = false;
	tap(SC_KEY_CROWN, 1);
	rest(1);
	OK(action(SC_ACT_HOME, SC_BY_KEY) == 1 && !c.nodes[library].visible);
	in.head_valid = true;
	frames(1);
	OK(c.nodes[library].visible);
}

// A session with a bit of everything. Leaves its events in ev[].
static void
session(double t0)
{
	scene(true);
	double way = t0 - 100; // scene() starts at 100
	c.t += way;            // so it is moved, with everything that has a time in it
	c.gaze_t += way;
	c.blind_t += way;
	c.hand_t[1] += way;
	c.shift_t += way;
	now += way;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		c.nodes[i].since += way;
	}
	look_region(dock, "library");
	click();
	DO(sc_show(&c, library, dock));
	look_region(library, "app:1");
	click();
	pinch(1, true);
	carry(1, 0.1, 0, 0, 20);
	pinch(1, false);
	tap(SC_KEY_CROWN, 1);
	rest(0.7);
	look(win, 300, 200);
	pinch(1, true);
	rest(1);
	pinch(1, false);
	frames(2);
	look_region(bar, "move");
	pinch(1, true);
	carry(1, 0.1, 0.05, 0, 30);
	let_go();
	DO(sc_crown_turn(&c, 0.2, now));
	rest(1.5);
}

static void
test_time(void)
{
	// Only the clock of the caller counts, and only its differences.
	static struct sc_event first[COUNT(ev)];
	static const double t0[] = {0.5, 100, 86400 * 365};
	int n = 0;
	for (int i = 0; i < COUNT(t0); i++) {
		session(t0[i]);
		OK(nev > 40);
		for (int k = 0; k < nev; k++) {
			OK(k == 0 || ev[k].t >= ev[k - 1].t);
			ev[k].t -= t0[i];
		}
		if (i == 0) {
			memcpy(first, ev, sizeof(first));
			n = nev;
			continue;
		}
		OK(nev == n);
		for (int k = 0; k < n && k < nev; k++) {
			const struct sc_event *a = &first[k], *b = &ev[k];
			OK(a->type == b->type && a->node == b->node && a->region == b->region && a->phase == b->phase);
			OK(fabs(a->t - b->t) < 1e-5 && fabs(a->x - b->x) < 1e-3 && fabs(a->dx - b->dx) < 1e-3);
		}
	}
}

// 40 nodes with 30 regions each.
static double
speed(void)
{
	struct sc_region r[30];
	char id[SC_NAME];
	start(0);
	for (int i = 0; i < COUNT(r); i++) {
		r[i] = (struct sc_region){.kind = SC_R_BUTTON, .x = 10 + i % 6 * 60, .y = 10 + i / 6 * 60, .w = 56, .h = 56};
		snprintf(r[i].name, sizeof(r[i].name), "r%d", i);
	}
	static const enum sc_kind kinds[] = {SC_DOCK, SC_LIBRARY, SC_KEYBOARD, SC_VOLUME, SC_POPUP, SC_TOAST, SC_CURSOR, SC_CORNER};
	for (int i = 0; i < 40; i++) {
		snprintf(id, sizeof(id), "n%d", i);
		int n = add(id, i < COUNT(kinds) ? kinds[i] : i < 24 ? SC_WINDOW : SC_BAR, 400, 320);
		if (c.nodes[n].kind != SC_WINDOW) {
			OK(sc_node_regions(&c, n, r, COUNT(r)));
		}
		DO(sc_node_attach(&c, n, n - 16, 0, 0, SC_BELOW, 0));
	}
	frames(1);
	for (int i = 0; i < 40; i++) {
		struct sc_pose pose = {.q = {0, 0, 0, 1}};
		direction(i * 4 - 80, i % 5 * 5 - 10, pose.p);
		pose.p[1] += 1.6;
		if (c.nodes[i].kind == SC_WINDOW) {
			DO(sc_window_set(&c, i, &pose, 0.3));
		}
	}
	for (int i = 0; i < 40; i++) {
		DO(sc_show(&c, i, -1));
	}
	const int steps = 4000;
	clock_t before = clock();
	for (int i = 0; i < steps; i++) {
		double a = 0.01 * i;
		in.t = now += FRAME;
		in.gaze_d[0] = 0.7 * sin(a);
		in.gaze_d[1] = 0.5 * sin(1.7 * a);
		in.gaze_d[2] = -1;
		memcpy(in.gaze_o, in.head.p, sizeof(in.gaze_o));
		pinch(1, i / 40 % 2);
		sc_step(&c, &in);
		take();
		clear();
	}
	return (double)(clock() - before) / CLOCKS_PER_SEC / steps;
}

static void
test_speed(void)
{
	double best = 1;
	for (int i = 0; i < 5; i++) {
		best = fmin(best, speed());
	}
	OK(best < 1e-4);
	snprintf(note, sizeof(note), "one step with 40 nodes of 30 regions takes %.1f us of processor time", best * 1e6);
}

/*
 * Spaces (3.12).
 */

static double
tilt(double e) // of a window at this elevation (2.3)
{
	return fabs(e) > 30 ? e : e > 15 ? e * (e - 15) / 15 : e < -10 ? e * (-10 - e) / 20 : 0;
}

static void
test_spaces(void)
{
	scene(true);
	int a = add_window("a"), b = add_window("b");
	OK(c.space == 1 && c.nodes[win].space == 1);
	DO(sc_window_place(&c, a, -1));
	look(a, 100, 100);
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	clear();
	// One that has nothing in it. Nothing opens by itself.
	DO(sc_space(&c, 2));
	OK(c.space == 2 && shown(win, false, SC_WHY_SPACE) && shown(a, false, SC_WHY_SPACE) && shown(bar, false, SC_WHY_PARENT));
	OK(c.focus == -1 && c.hover_node == -1 && count(SC_EV_ACTION) == 0);
	OK(c.nodes[dock].visible && !c.nodes[library].visible && count(SC_EV_SHOWN) == 4);
	NEAR3(c.nodes[dock].pose.p, was[dock].pose.p, 0);
	// What is somewhere else is not in the row here.
	b = add_window("c");
	OK(c.nodes[b].space == 2);
	DO(sc_window_place(&c, b, -1));
	STANDS(b, 0, 0, 1.75, 0);
	OK(c.focus == b);
	struct sc_draw d[SC_MAX_NODES];
	int n = sc_draw_list(&c, d, SC_MAX_NODES);
	OK(n == 3 && d[0].node == b && d[1].node == bar_of(b) && d[2].node == dock);
	look(b, 100, 100);
	OK(c.hover_node == b);
	clear();
	DO(sc_space(&c, 1));
	NEAR3(c.nodes[win].pose.p, was[win].pose.p, 0);
	NEAR3(c.nodes[a].pose.p, was[a].pose.p, 0);
	OK(c.nodes[win].visible && c.nodes[a].visible && !c.nodes[b].visible && c.focus == a && shown(a, true, SC_WHY_SPACE));
	// The rows go on where they were.
	int e = add_window("e");
	DO(sc_window_place(&c, e, -1));
	STANDS(e, 0, 0, 1.62325, 0);
	// There are no others.
	clear();
	static const int none[] = {1, 0, -1, 100, 1000000};
	for (int i = 0; i < COUNT(none); i++) {
		DO(sc_space(&c, none[i]));
		DO(sc_window_space(&c, e, none[i]));
	}
	DO(sc_window_space(&c, dock, 2));
	DO(sc_window_space(&c, -1, 2));
	OK(c.space == 1 && nev == 0 && c.nodes[e].space == 1 && c.nodes[dock].space == 1);
	// Called by a window of another space: that one shows nobody where to look.
	set_window(e, 180, 0, 1.75);
	set_window(b, 120, 0, 1);
	DO(sc_window_raise(&c, e, b));
	STANDS(e, 0, 0, 1.62325, 0); // the row goes on
	DO(sc_space(&c, 99));
	OK(c.space == 99 && c.focus == -1);
}

// The user comes back to a space, and has gone somewhere else meanwhile, or not.
static void
test_space_moved(void)
{
	static const struct {
		double x, y, yaw;
		bool along;
	} t[] = {{0, 1.6, 39.9, false}, {0, 1.6, 40.1, true}, {0, 1.6, -40.1, true}, {0.49, 1.6, 0, false}, {0.51, 1.6, 0, true},
	         {0, 1.12, 0, false}, {0, 1.08, 0, true}, {-1, 1.5, 120, true}, {0, 1.6, 0, false}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		int fixed = add_window("fixed"), away = add_window("away"), there = add_window("there");
		set_window(fixed, 40, 5, 1.5);
		DO(sc_window_lock(&c, fixed, true));
		DO(sc_window_place(&c, away, -1));
		DO(sc_window_min(&c, away, true));
		DO(sc_window_raise(&c, win, -1));
		DO(sc_window_space(&c, there, 7));
		struct sc_node was[SC_MAX_NODES];
		memcpy(was, c.nodes, sizeof(was));
		DO(sc_space(&c, 2));
		head(t[i].x, t[i].y, 0, t[i].yaw, 10);
		frames(1);
		clear();
		DO(sc_space(&c, 1));
		OK(count(SC_EV_ACTION) == 0); // it is not a reset of the view
		const double from[3] = {0, 1.6, 0}, to[3] = {t[i].x, t[i].y, 0};
		const int moved[] = {win, away};
		for (int k = 0; k < COUNT(moved); k++) {
			double want[3];
			taken_along(from, t[i].yaw, to, was[moved[k]].pose.p, want);
			NEAR3(c.nodes[moved[k]].pose.p, t[i].along ? want : was[moved[k]].pose.p, 1e-9);
		}
		NEAR3(c.nodes[fixed].pose.p, was[fixed].pose.p, 0);
		OK(c.nodes[fixed].locked && c.nodes[away].min && c.focus == win);
		if (t[i].along) {
			STANDS(dock, t[i].yaw, -31, 1.765, -31);
		} else {
			NEAR3(c.nodes[dock].pose.p, was[dock].pose.p, 0);
		}
		// They belong to where the user is now, so nothing moves when the view is reset.
		was[win] = c.nodes[win];
		if (t[i].along) {
			DO(sc_recenter(&c, SC_BY_PROGRAM));
			NEAR3(c.nodes[win].pose.p, was[win].pose.p, 1e-12);
		}
	}
	// The user has gone up to a window, or away from it, before leaving: from there it is as it was. From somewhere else, when back
	// again, they come from the place they were arranged for. The space may also change while it is locked and lies on a table.
	for (int i = 0; i < 9; i++) {
		scene(true);
		struct sc_pose stood = c.nodes[win].pose;
		head(0, 1.6, -0.9, 0, 0);
		frames(1);
		if (i % 3) {
			DO(sc_set_mode(&c, SC_MODE_SHUT));
		}
		if (i % 3 == 2) {
			head(3, 0.8, 1, 0, 0);
			frames(1);
		}
		if (i % 3 != 1) {
			DO(sc_space(&c, 2));
		}
		double z = i / 3 == 0 ? -0.9 : i / 3 == 1 ? 0.3 : 2;
		head(0, 1.6, z, 0, 0);
		frames(1);
		clear();
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		DO(sc_space(&c, 1));
		NEAR(c.nodes[win].pose.p[2], stood.p[2] + (i / 3 == 2 ? 2 : 0), 1e-9);
	}
	// Taken off, it lies on a table when it is locked.
	scene(true);
	struct sc_pose stood = c.nodes[win].pose;
	head(1.2, 0.8, -0.6, 130, -20);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	head(0.2, 1.5, 0.1, 5, 0);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	NEAR3(c.nodes[win].pose.p, stood.p, 0);
	// The user reads the window beside: only the head has turned, however far. The dock comes along.
	scene(true);
	int second = add_window("second");
	set_window(second, 60, 0, 1.75);
	DO(sc_window_raise(&c, win, -1));
	struct sc_pose here = c.nodes[win].pose;
	head(0.1, 1.6, 0, 70, 0);
	frames(1);
	DO(sc_space(&c, 2));
	DO(sc_space(&c, 1));
	NEAR3(c.nodes[win].pose.p, here.p, 0);
	OK(c.focus == win);
	STANDS(dock, 70, -31, 1.765, -31);
	// The place of a space is where the user stood when first coming there, and a reset of the view is about one space only.
	scene(true);
	head(0, 1.6, 0, 60, 0);
	frames(1);
	DO(sc_space(&c, 2));
	int a = add_window("a");
	DO(sc_window_place(&c, a, -1));
	struct sc_pose first_one = c.nodes[win].pose, there = c.nodes[a].pose;
	DO(sc_space(&c, 1));
	STANDS(win, 60, 0, 1.75, 0);
	head(0, 1.6, 0, 40, 0);
	frames(1);
	DO(sc_space(&c, 2));
	NEAR3(c.nodes[a].pose.p, there.p, 0);
	first_one = c.nodes[win].pose;
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(a, 40, 0, 1.75, 0);
	NEAR3(c.nodes[win].pose.p, first_one.p, 0);
	// The front of the scenery belongs to the space as well (6.6), and how often they were brought is counted.
	scene(true);
	DO(sc_set_scenery(&c, true));
	DO(sc_set_immersion(&c, 0.5));
	NEAR(c.front, 0, 1e-9);
	unsigned long brought = c.brought;
	head(0, 1.6, 0, 35, 0);
	frames(1);
	DO(sc_space(&c, 2));
	NEAR(c.front, 35, 1e-9);
	head(0, 1.6, 0, 20, 0);
	frames(1);
	DO(sc_space(&c, 1));
	NEAR(c.front, 0, 1e-9);
	DO(sc_space(&c, 2));
	NEAR(c.front, 35, 1e-9);
	OK(c.brought == brought);
	DO(sc_space(&c, 1));
	DO(sc_space(&c, 2));
	head(3, 1.6, 0, -60, 0);
	frames(1);
	DO(sc_space(&c, 1));
	NEAR(c.front, -60, 1e-9);
	OK(c.brought == brought + 1);
	STANDS(win, -60, 0, 1.75, 0);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	OK(c.brought == brought + 2);
	// What comes from the last run: there it is where the windows were arranged for.
	DO(sc_set_stand(&c, 5, in.head.p, 77, 33, NULL));
	NEAR(c.front, -60, 1e-9);
	DO(sc_space(&c, 5));
	NEAR(c.front, 33, 1e-9);
	// As it was when the user left, not as it was before.
	scene(true);
	DO(sc_set_scenery(&c, true));
	head(0, 1.6, 0, 30, 0);
	frames(1);
	DO(sc_set_immersion(&c, 0.5));
	NEAR(c.front, 30, 1e-9);
	DO(sc_space(&c, 2));
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	head(0, 1.6, 0, 10, 0);
	frames(1);
	DO(sc_space(&c, 1));
	NEAR(c.front, 30, 1e-9);
}

// They have been brought to the user, who sees the one with the focus, wherever it had been put (6.4).
static void
test_space_in_view(void)
{
	for (int i = 0; i < 6; i++) {
		bool lock = i % 2;
		// The user has moved it aside and looks ahead again, has gone to another chair, or lies on the back.
		static const struct {
			double at, x, y, yaw, pitch;
		} t[] = {{60, 0, 1.6, 0, 0}, {50, 2, 1.5, 100, 0}, {0, 0, 0.9, 0, 70}};
		scene(true);
		int other = add_window("other");
		DO(sc_window_place(&c, other, -1));
		set_window(other, t[i / 2].at - 10, 0, 1.5);
		DO(sc_window_raise(&c, other, -1));
		set_window(win, t[i / 2].at, 0, 1.75);
		DO(sc_window_raise(&c, win, -1));
		set_window(other, t[i / 2].at - 10, 0, 1.5);
		set_window(win, t[i / 2].at, 0, 1.75);
		struct sc_pose beside = c.nodes[other].pose;
		DO(lock ? sc_set_mode(&c, SC_MODE_SHUT) : sc_space(&c, 2));
		head(t[i / 2].x, t[i / 2].y, 0, t[i / 2].yaw, t[i / 2].pitch);
		frames(1);
		unsigned long brought = c.brought;
		DO(lock ? sc_set_mode(&c, SC_MODE_OPEN) : sc_space(&c, 1));
		OK(c.brought == brought + 1 && c.focus == win);
		stands(win, t[i / 2].yaw, t[i / 2].pitch, 1.75, t[i / 2].pitch, __LINE__);
		// The others have come along, and nothing more.
		double want[3];
		taken_along(((const double[3]){0, 1.6, 0}), t[i / 2].yaw, in.head.p, beside.p, want);
		NEAR3(c.nodes[other].pose.p, want, 1e-9);
	}
	// One that is fixed in the room stays there. One of a group is enough.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int other = add_window("other");
		DO(sc_window_place(&c, other, -1));
		if (i) {
			DO(sc_window_join(&c, other, win));
			set_window(win, 65, 0, 1.75);
		} else {
			set_window(win, 65, 0, 1.75);
			set_window(other, 80, 0, 1.75);
			DO(sc_window_lock(&c, win, true));
		}
		DO(sc_window_raise(&c, win, -1));
		set_window(win, 65, 0, 1.75);
		DO(sc_space(&c, 2));
		head(0.6, 1.6, 0, 0, 0);
		frames(1);
		DO(sc_space(&c, 1));
		OK(c.focus == win);
		if (i) {
			STANDS(win, 65, 0, 1.75, 0);
			OK(sc_in_view(&in.head, &c.nodes[other].pose));
		} else {
			NEAR(c.nodes[win].pose.p[0], -1.75 * sin(rad(65)), 1e-9);
		}
	}
	// In the focus view (3.9) nothing else is to be seen, not even the dock: the others do not count.
	scene(true);
	int alone = add_window("alone");
	DO(sc_window_place(&c, alone, -1));
	DO(sc_window_only(&c, alone));
	set_window(alone, 60, 0, 1.75);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.only == alone && c.focus == alone && !c.nodes[win].visible && !c.nodes[dock].visible);
	STANDS(alone, 0, 0, 1.75, 0);
	// It is the one that is left there, whatever was used after it.
	scene(true);
	int left = add_window("left"), used = add_window("used"), gone = add_window("gone");
	DO(sc_window_place(&c, left, -1));
	DO(sc_window_place(&c, gone, -1));
	DO(sc_window_join(&c, gone, left));
	set_window(left, 60, 0, 1.75);
	DO(sc_window_place(&c, used, -1));
	DO(sc_window_only(&c, gone));
	set_window(left, 60, 0, 1.75);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_node_remove(&c, gone));
	OK(c.only == left && c.nodes[used].used_n > c.nodes[left].used_n);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.only == left && c.focus == left);
	STANDS(left, 0, 0, 1.75, 0);
	// A window has come up meanwhile, or was called: that one is in front, and nothing else is placed anew.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int other = add_window("other");
		DO(sc_window_place(&c, other, -1));
		set_window(other, 80, 0, 1.75);
		set_window(win, 60, 0, 1.75);
		DO(sc_window_raise(&c, win, -1));
		set_window(win, 60, 0, 1.75);
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		int late = i ? other : add_window("late");
		if (i) {
			DO(sc_window_raise(&c, late, -1));
		} else {
			DO(sc_window_place(&c, late, -1));
		}
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		STANDS(late, 0, 0, 1.75, 0);
		STANDS(win, 60, 0, 1.75, 0);
		OK(c.focus == late);
	}
}

// What is fixed in the room stays there, in whatever space it is.
static void
test_space_fixed(void)
{
	scene(true);
	int a = add_window("a");
	set_window(a, 20, 5, 1.5);
	DO(sc_space(&c, 2));
	head(2, 1.6, 0, 50, 0);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	head(0, 1.6, 0, 0, 0);
	frames(1);
	DO(sc_space(&c, 1));
	set_window(win, 0, 0, 1.75);
	set_window(a, 20, 5, 1.5);
	head(0, 1.6, 0, 0, 0);
	frames(1);
	DO(sc_window_lock(&c, a, true));
	struct sc_pose is = c.nodes[a].pose, other = c.nodes[win].pose;
	DO(sc_window_space(&c, a, 2));
	DO(sc_window_space(&c, win, 2));
	NEAR3(c.nodes[a].pose.p, is.p, 0);
	NEAR3(c.nodes[win].pose.p, ((const double[3]){2 - 1.75 * sin(rad(50)), 1.6, -1.75 * cos(rad(50))}), 1e-9); // this one is not
	OK(dist(c.nodes[win].pose.p, other.p) > 0.5);
}

// Such a window does not tell where the user is: they come to it, not it to them. But when they look the same way as when they left,
// they have been looking at it all the time, and then the others are not brought in front of it.
static void
test_space_looked_at(void)
{
	static const struct {
		double fixed, loose, left, back; // yaws: the windows, the head when leaving and when it is back
		bool along;
	} t[] = {{0, -46, 0, 0, false}, {20, -46, 0, 39.9, false}, {20, -46, 0, 40.1, true}, {0, -46, 20, 39.9, false}, {0, -46, 20, 40.1, true},
	         {60, -46, 0, 0, true}, {60, -39.9, 0, 0, false}, {180, 100, 170, -170, false}};
	enum {SPACE, SHUT, TABLE, LAST_RUN, MINIMISED, ONLY, NEVER, NO_YAW, WAYS}; // TABLE: the space changes while it is locked and lies there
	for (int i = 0; i < COUNT(t) * WAYS; i++) {
		int way = i / COUNT(t), k = i % COUNT(t);
		bool counts = way < MINIMISED; // else it is not to be seen there, or nobody knows how the user has looked at it
		scene(true);
		int fixed = add_window("fixed");
		set_window(fixed, 0, 0, 1.6);
		DO(sc_window_raise(&c, fixed, -1));
		set_window(fixed, t[k].fixed, 5, 1.5);
		DO(sc_window_lock(&c, fixed, true));
		if (way == MINIMISED) {
			DO(sc_window_min(&c, fixed, true));
		} else if (way == ONLY) {
			DO(sc_window_only(&c, win));
		}
		set_window(win, t[k].loose, 0, 1.75);
		head(0, 1.6, 0, t[k].left, 0);
		frames(1);
		struct sc_pose is = c.nodes[fixed].pose, other = c.nodes[win].pose;
		unsigned long brought = c.brought;
		bool shut = way == SHUT || way == TABLE || way == ONLY;
		if (shut) {
			DO(sc_set_mode(&c, SC_MODE_SHUT));
		} else {
			DO(sc_space(&c, 2));
		}
		head(0, 1.6, 0, -100, 0); // meanwhile they look somewhere else
		frames(1);
		if (way == TABLE) {
			DO(sc_space(&c, 2));
		}
		const double left[4] = {0, 1.6, 0, way == NO_YAW ? NAN : t[k].left};
		if (way == LAST_RUN || way == NEVER || way == NO_YAW) {
			DO(sc_set_stand(&c, 1, left, 0, 0, way == NEVER ? NULL : left));
		}
		head(0, 1.6, 0, t[k].back, 0);
		frames(1);
		if (shut) {
			DO(sc_set_mode(&c, SC_MODE_OPEN));
		}
		DO(sc_space(&c, 1));
		bool along = counts ? t[k].along : t[k].loose != -39.9;
		OK(c.brought == brought + along);
		NEAR3(c.nodes[fixed].pose.p, is.p, 0);
		if (!along) {
			NEAR3(c.nodes[win].pose.p, other.p, 0);
		} else if (counts) { // the one with the focus is fixed, so nothing more happens to the other
			double want[3];
			taken_along(left, t[k].back, left, other.p, want);
			NEAR3(c.nodes[win].pose.p, want, 1e-9);
		}
	}
}

// What goes away when the space changes, and what does not.
static void
test_space_changes(void)
{
	scene(true);
	int a = add_window("a"), menu = menu_on(bar, 150, 80, SC_BELOW);
	int volume = add("volume", SC_VOLUME, 242, 56), keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
	DO(sc_window_space(&c, a, 2));
	DO(sc_window_place(&c, a, -1));
	DO(sc_window_only(&c, win));
	DO(sc_show(&c, volume, -1));
	DO(sc_show(&c, keyboard, -1));
	menu_on(bar, 150, 80, SC_BELOW);
	OK(c.only == win && !c.nodes[dock].visible);
	clear();
	DO(sc_space(&c, 2));
	OK(c.only == -1 && c.nodes[dock].visible && shown(menu, false, SC_WHY_PARENT));
	OK(c.nodes[a].visible && c.focus == a && c.nodes[volume].visible && c.nodes[keyboard].visible);
	DO(sc_space(&c, 1));
	OK(c.nodes[win].visible && c.nodes[bar].visible && !c.nodes[menu].visible);
	// An open panel, also when nobody can see it, and the name of a button of the dock. The slider for the power stays (3.12).
	int tip = add("tip", SC_TIP, 80, 32), power = add("power", SC_POWER, 306, 160);
	DO(sc_show(&c, library, -1));
	DO(sc_node_attach(&c, tip, dock, 60, 148, SC_ABOVE, 0));
	DO(sc_show(&c, tip, -1));
	DO(sc_show(&c, power, -1));
	OK(c.nodes[tip].visible);
	clear();
	DO(sc_space(&c, 2));
	OK(shown(library, false, SC_WHY_SPACE) && shown(tip, false, SC_WHY_SPACE) && c.nodes[power].visible);
	DO(sc_hide(&c, power));
	DO(sc_space(&c, 1));
	OK(!c.nodes[library].visible && !c.nodes[tip].visible);
	// A window that is held stays where it is, and nothing is held any more.
	grab(win);
	carry(1, 0.05, 0, 0, 10);
	struct sc_pose was = c.nodes[win].pose;
	clear();
	DO(sc_space(&c, 2));
	SAYS("move(end) up");
	OK(!c.press.active);
	NEAR3(c.nodes[win].pose.p, was.p, 1e-9);
	let_go();
	// The room is still looked at.
	DO(sc_room(&c, true, SC_BY_KEY));
	clear();
	DO(sc_space(&c, 1));
	OK(c.room && nev == 0 && !c.nodes[win].visible);
	DO(sc_room(&c, false, SC_BY_KEY));
	OK(c.nodes[win].visible && !c.nodes[a].visible && c.focus == win);
	// Before anybody has been seen.
	start(100);
	add_panels(true);
	in.head_valid = false;
	DO(sc_window_place(&c, win, -1));
	DO(sc_show(&c, dock, -1));
	DO(sc_space(&c, 2));
	a = add_window("a");
	DO(sc_window_place(&c, a, -1));
	frames(1);
	in.head_valid = true;
	head(0.4, 1.5, 0.2, 70, 0);
	frames(1);
	STANDS(a, 70, 0, 1.75, 0);
	STANDS(dock, 70, -31, 1.765, -31);
	OK(c.focus == a && !c.nodes[win].visible);
	DO(sc_space(&c, 1));
	STANDS(win, 70, 0, 1.75, 0);
}

// A window comes up in the space where it was opened, and the user is in another one by now.
static void
test_space_new_window(void)
{
	scene(true);
	const double there[3] = {1, 1.5, -0.5};
	head(there[0], there[1], there[2], 90, 20);
	frames(1);
	DO(sc_space(&c, 2));
	int x = add_window("x");
	DO(sc_window_place(&c, x, -1));
	set_window(x, 140, 0, 1.75); // so that the first place of a row is free
	head(0, 1.6, 0, 0, 0);
	frames(1);
	DO(sc_space(&c, 1));
	DO(sc_show(&c, control, -1));
	rest(0.3);
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	int b = add_window("b");
	DO(sc_window_space(&c, b, 2));
	OK(c.nodes[b].space == 2);
	clear();
	DO(sc_window_place(&c, b, dock));
	OK(nev == 0 && c.nodes[control].visible && c.focus == win); // nobody notices
	double at[3];
	direction(90, 0, at);
	for (int i = 0; i < 3; i++) {
		at[i] = there[i] + 1.75 * at[i]; // the user looked up on coming there; that does not count
	}
	NEAR3(c.nodes[b].pose.p, at, 1e-6);
	FACES(&c.nodes[b].pose, 90, 0);
	NEAR(c.nodes[b].mpdp, law(1.75, 0.839), 1e-12);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		OK(i == b || i == bar_of(b) || !was[i].used || !memcmp(&was[i].pose, &c.nodes[i].pose, sizeof(was[i].pose)));
	}
	// The next one in that row, and one that comes from another window there.
	int e = add_window("e");
	DO(sc_window_space(&c, e, 2));
	DO(sc_window_place(&c, e, -1));
	direction(90, 0, at);
	for (int i = 0; i < 3; i++) {
		at[i] = there[i] + 1.685 * at[i];
	}
	NEAR3(c.nodes[e].pose.p, at, 1e-6);
	// The user goes there: everything is in front, and the last one has the focus.
	head(0, 1.6, 0, 10, 0);
	frames(1);
	DO(sc_space(&c, 2));
	STANDS(b, 10, 0, 1.75, 0);
	STANDS(e, 10, 0, 1.685, 0);
	OK(c.focus == e);
	// They look at a window there, fixed or not, that is not where the new one has come up: it is called to the front, and nothing
	// else moves. One that has come from a window there stays beside that, wherever they look.
	for (int i = 0; i < 4; i++) {
		scene(true);
		int other = add_window("other"), late = add_window("late");
		DO(sc_window_place(&c, other, -1));
		set_window(other, -60, 0, 1.75);
		set_window(win, 60, 0, 1.75);
		DO(sc_window_lock(&c, win, i % 2));
		head(0, 1.6, 0, 60, 0);
		frames(1);
		was[win] = c.nodes[win];
		was[other] = c.nodes[other];
		DO(sc_space(&c, 2));
		DO(sc_window_space(&c, late, 1));
		DO(sc_window_place(&c, late, i < 2 ? dock : bar_of(other)));
		STANDS(late, i < 2 ? 0 : -60, 0, i < 2 ? 1.75 : 1.685, 0);
		unsigned long brought = c.brought;
		DO(sc_space(&c, 1));
		STANDS(late, i < 2 ? 60 : -60, 0, 1.685, 0);
		OK(c.focus == late && c.brought == brought && (i >= 2 || drawn_before(win, late)));
		NEAR3(c.nodes[win].pose.p, was[win].pose.p, 0);
		NEAR3(c.nodes[other].pose.p, was[other].pose.p, 0);
		// That is once only. The user puts it where they do not look, goes and comes back: it stays there.
		set_window(late, 10, 0, 1.75);
		was[late] = c.nodes[late];
		DO(sc_space(&c, 2));
		DO(sc_space(&c, 1));
		NEAR3(c.nodes[late].pose.p, was[late].pose.p, 0);
	}
	// One that has come from another new one is called with it, also when that is gone by then.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int first = add_window("first"), second = add_window("second");
		set_window(win, 60, 0, 1.75);
		head(0, 1.6, 0, 60, 0);
		frames(1);
		DO(sc_space(&c, 2));
		DO(sc_window_space(&c, first, 1));
		DO(sc_window_space(&c, second, 1));
		DO(sc_window_place(&c, first, dock));
		DO(sc_window_place(&c, second, first));
		STANDS(first, 0, 0, 1.75, 0);
		STANDS(second, 0, 0, 1.685, 0);
		if (i) {
			DO(sc_node_remove(&c, first));
		}
		DO(sc_space(&c, 1));
		STANDS(second, 60, 0, 1.685, 0);
		OK(c.focus == second && (i || (sc_in_view(&c.head, &c.nodes[first].pose) && drawn_before(first, second))));
	}
	// ... or from one of a group, when it is another one of the group that was called (3.1).
	scene(true);
	int side = add_window("side"), child = add_window("child");
	set_window(side, 40, 0, 1.75);
	DO(sc_window_join(&c, side, win));
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_raise(&c, side, -1));
	DO(sc_space(&c, 2));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	DO(sc_window_space(&c, child, 1));
	DO(sc_window_place(&c, child, win));
	OK(c.nodes[side].called && !c.nodes[win].called && c.nodes[child].called);
	// The dock is where the user is, so it says nothing about the other space: also when the space has changed before the window was given
	// its place, because it was locked.
	scene(true);
	int late = add_window("late");
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_place(&c, late, dock));
	DO(sc_space(&c, 2));
	head(0, 1.6, 0, 90, 0);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	STANDS(dock, 90, -31, 1.765, -31);
	STANDS(late, 0, 0, 1.685, 0);
	OK(c.nodes[late].called);
	// Nobody has ever been to that one. It is arranged for where the user is now.
	scene(true);
	head(0, 1.6, 0, 10, 0);
	frames(1);
	int f = add_window("f");
	DO(sc_window_space(&c, f, 3));
	DO(sc_window_place(&c, f, win));
	STANDS(f, 10, 0, 1.75, 0);
	was[f] = c.nodes[f];
	DO(sc_space(&c, 3));
	NEAR3(c.nodes[f].pose.p, was[f].pose.p, 0);
	OK(c.focus == f && !c.nodes[win].visible);
	// Something stands nearer there: the new one goes in front of it, as it would here (3.1).
	for (int i = 0; i < 2; i++) {
		scene(true);
		DO(sc_space(&c, 2));
		int near_one = add_window("near");
		set_window(near_one, 0, 0, 0.8);
		DO(sc_space(&c, 1));
		b = add_window("b");
		DO(sc_window_space(&c, b, 2));
		if (i) {
			DO(sc_set_mode(&c, SC_MODE_SHUT)); // it waits
		}
		DO(sc_window_place(&c, b, -1));
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		DO(sc_space(&c, 2));
		STANDS(near_one, 0, 0, 0.8, 0);
		STANDS(b, 0, 0, 0.45 + (0.8 - 0.45) * 0.95, 0);
		OK(c.focus == b && drawn_before(near_one, b));
	}
}

// Windows of other spaces are out of the count.
static void
test_space_counts(void)
{
	scene(true);
	int a = add_window("a"), b = add_window("b"), e = add_window("e");
	DO(sc_window_space(&c, a, 2));
	DO(sc_window_place(&c, a, -1));
	DO(sc_window_place(&c, b, -1));
	STANDS(b, 0, 0, 1.685, 0); // win and b are in the row here
	// Nothing left here: the library comes, whatever there is elsewhere.
	DO(sc_hide(&c, dock));
	DO(sc_window_min(&c, b, true));
	clear();
	DO(sc_window_min(&c, a, true));
	OK(nev == 0 && c.nodes[a].min);
	DO(sc_window_min(&c, win, true));
	OK(shown(library, true, SC_WHY_EMPTY));
	DO(sc_hide(&c, library));
	clear();
	DO(sc_node_remove(&c, a));
	OK(nev == 0 && !c.nodes[library].visible);
	// One that stands in front of it in another space hides nothing.
	scene(true);
	set_window(win, 0, 0, 1.2);
	DO(sc_window_space(&c, win, 2));
	OK(!c.nodes[library].visible); // sent away, not closed
	a = add_window("a");
	set_window(a, 0, 0, 1.75);
	struct sc_pose was = c.nodes[a].pose;
	DO(sc_window_raise(&c, a, -1));
	NEAR3(c.nodes[a].pose.p, was.p, 0);
	// What is called, minimised, made the only one or fixed there.
	e = add_window("e");
	DO(sc_window_space(&c, e, 2));
	DO(sc_window_place(&c, e, -1));
	clear();
	was = c.nodes[win].pose;
	DO(sc_window_only(&c, win));
	OK(c.only == -1);
	DO(sc_window_min(&c, win, true));
	OK(c.nodes[win].min);
	DO(sc_window_raise(&c, win, -1));
	OK(!c.nodes[win].min && nev == 0 && c.focus == a);
	NEAR3(c.nodes[win].pose.p, was.p, 0);
	DO(sc_window_lock(&c, win, true));
	OK(c.nodes[win].locked && count(SC_EV_LOCKED) == 1);
	DO(sc_space(&c, 2));
	OK(c.focus == win); // it was called last
	// Put somewhere from outside: no panel is closed here.
	DO(sc_space(&c, 1));
	DO(sc_show(&c, control, -1));
	int f = add_window("f");
	DO(sc_window_space(&c, f, 2));
	clear();
	set_window(f, 30, 0, 2);
	OK(nev == 0 && c.nodes[control].visible && c.nodes[f].wanted && c.nodes[f].placed);
}

// A window goes from one space to another one.
static void
test_space_take(void)
{
	scene(true);
	int a = add_window("a"), b = add_window("b"), x = add_window("x");
	set_window(a, -30, 4, 1.4);
	set_window(b, 25, -6, 2.5);
	const double from[3] = {0, 1.6, 0}, to[3] = {0.5, 1.4, 1};
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	// To where nobody has been: the same place, and the same front of the surroundings. The focus goes on, and nothing opens though it
	// was the last one.
	c.front = 25; // the user has turned round with everything since coming here
	DO(sc_window_only(&c, a));
	clear();
	DO(sc_window_space(&c, a, 2));
	OK(c.only == -1 && shown(a, false, SC_WHY_SPACE) && c.focus == b);
	NEAR3(c.nodes[a].pose.p, was[a].pose.p, 1e-12);
	DO(sc_space(&c, 2));
	OK(c.nodes[a].visible && c.focus == a);
	NEAR3(c.nodes[a].pose.p, was[a].pose.p, 1e-12);
	NEAR(c.front, 25, 1e-12);
	// To where the user stood somewhere else: the same place seen from there.
	head(to[0], to[1], to[2], 80, 0);
	frames(1);
	DO(sc_space(&c, 3));
	DO(sc_window_space(&c, x, 3));
	DO(sc_window_place(&c, x, -1));
	head(0, 1.6, 0, 0, 0);
	frames(1);
	DO(sc_space(&c, 1));
	DO(sc_window_space(&c, b, 3));
	double want[3], n0[3], n1[3];
	const double z[3] = {0, 0, 1}, none[3] = {0, 0, 0};
	taken_along(from, 80, to, was[b].pose.p, want);
	NEAR3(c.nodes[b].pose.p, want, 1e-9);
	rotate(was[b].pose.q, z, n0);
	taken_along(none, 80, none, n0, n1);
	rotate(c.nodes[b].pose.q, z, n0);
	NEAR3(n0, n1, 1e-9);
	NEAR(c.nodes[b].mpdp, was[b].mpdp, 1e-15);
	OK(!c.nodes[b].min);
	// The last one goes, without a dock: the user has sent it away, and does not want the library now.
	DO(sc_hide(&c, dock));
	clear();
	DO(sc_window_space(&c, win, 3));
	OK(!c.nodes[library].visible && c.focus == -1);
	// Back again, to where the user is: it is called to the front.
	head(0, 1.6, 0, 100, 0);
	frames(1);
	clear();
	DO(sc_window_space(&c, win, 1));
	STANDS(win, 100, 0, 1.75, 0);
	OK(c.nodes[win].visible && c.focus == win);
	// The settings are called from the dock, and the head is bent down to it: they come up above it (3.1), not in its place.
	for (int i = 0; i < 2; i++) {
		scene(true);
		DO(sc_window_space(&c, win, 2));
		head(0, 1.6, 0, 0, -33);
		frames(1);
		DO(sc_window_fetch(&c, win, i ? dock : -1));
		OK(c.nodes[win].space == 1 && c.nodes[win].visible && c.focus == win);
		STANDS(win, 0, i ? 0 : -33, 1.75, i ? 0 : -33);
	}
	// One that is held.
	scene(true);
	grab(win);
	carry(1, 0.05, 0, 0, 10);
	clear();
	DO(sc_window_space(&c, win, 2));
	SAYS("move(end) up");
	OK(!c.press.active && !c.nodes[win].visible);
}

// After a restart the windows are where they were, each in its space.
static void
test_space_restart(void)
{
	start(200);
	add_panels(true);
	int a = add_window("a");
	const double one[3] = {0, 1.6, 0}, two[3] = {1, 1.6, 1};
	in.head_valid = false;
	DO(sc_space_name(&c, 2)); // where the user was
	DO(sc_set_stand(&c, 1, one, 0, 0, NULL));
	DO(sc_set_stand(&c, 2, two, 50, 50, NULL));
	DO(sc_set_stand(&c, 0, two, 50, 50, NULL));
	DO(sc_set_stand(&c, 100, two, 50, 50, NULL));
	DO(sc_window_space(&c, win, 1)); // it has not come up yet
	OK(c.space == 2 && c.nodes[win].space == 1 && c.nodes[a].space == 2 && nev == 0);
	struct sc_pose pose = {.q = {0, 0, 0, 1}};
	direction(50, 0, pose.p);
	for (int i = 0; i < 3; i++) {
		pose.p[i] = two[i] + 1.6 * pose.p[i];
	}
	DO(sc_window_set(&c, a, &pose, 1.5));
	DO(sc_window_set(&c, win, &(struct sc_pose){.p = {0, 1.6, -1.7}, .q = {0, 0, 0, 1}}, 1.5));
	head(1.1, 1.6, 1, 60, 0);
	in.head_valid = true;
	frames(2);
	NEAR3(c.nodes[a].pose.p, pose.p, 0);
	NEAR(c.nodes[a].mpdp, 1.5 / 1280, 0);
	NEAR(c.nodes[win].mpdp, 1.5 / 1280, 0);
	NEAR(c.nodes[a].law, law(dist(pose.p, in.head.p), 0.839), 1e-12);
	NEAR(c.nodes[win].law, law(1.7, 0.839), 1e-12); // seen from where that space is arranged for
	OK(c.focus == a && !c.nodes[win].visible);
	DO(sc_space(&c, 1)); // the user has come somewhere else
	double want[3];
	taken_along(one, 60, in.head.p, ((const double[3]){0, 1.6, -1.7}), want);
	NEAR3(c.nodes[win].pose.p, want, 1e-9);
	// The last run knew where the head was when the user left the space. It is there again, so nothing has to come along.
	for (int left = 0; left < 2; left++) {
		start(200);
		add_panels(true);
		DO(sc_set_stand(&c, 1, one, 0, 0, NULL));
		DO(sc_window_set(&c, win, &(struct sc_pose){.p = {0, 1.6, -1.7}, .q = {0, 0, 0, 1}}, 1.5));
		head(1, 1.6, 0, 30, 0);
		frames(1);
		DO(sc_space(&c, 2));
		DO(sc_set_stand(&c, 1, one, 0, 0, left ? (const double[4]){1, 1.6, 0, 30} : NULL));
		DO(sc_space(&c, 1));
		OK((dist(c.nodes[win].pose.p, ((const double[3]){0, 1.6, -1.7})) < 1e-9) == left);
	}
}

// The first thing that is said about the space the user is in is its number. That changes nothing.
static void
test_space_name(void)
{
	scene(true);
	int a = add_window("a"), b = add_window("b");
	DO(sc_window_place(&c, a, -1));
	head(0.4, 1.6, 0, 10, 0);
	frames(2);
	const struct sc_stand was = c.stand[1];
	struct sc_node nodes[SC_MAX_NODES];
	memcpy(nodes, c.nodes, sizeof(nodes));
	unsigned long brought = c.brought;
	clear();
	static const int none[] = {1, 0, -1, 100};
	for (int i = 0; i < COUNT(none); i++) {
		DO(sc_space_name(&c, none[i]));
	}
	OK(c.space == 1);
	DO(sc_space_name(&c, 7));
	OK(c.space == 7 && nev == 0 && c.brought == brought && !c.stand[1].known && !memcmp(&c.stand[7], &was, sizeof(was)));
	OK(c.nodes[win].space == 7 && c.nodes[a].space == 7 && c.nodes[b].space == 7 && c.nodes[win].visible && c.focus == a);
	NEAR3(c.nodes[win].pose.p, nodes[win].pose.p, 0);
	NEAR3(c.nodes[a].pose.p, nodes[a].pose.p, 0);
	DO(sc_window_place(&c, b, -1));
	OK(c.nodes[b].visible);
	DO(sc_space(&c, 1));
	OK(!c.nodes[a].visible && !c.nodes[b].visible);
	DO(sc_space(&c, 7));
	OK(c.nodes[a].visible && c.nodes[b].visible && c.focus == b);
}

/*
 * Groups (3.13).
 */

// Where the next one of a group belongs. way: -1 to the left or above, 1 to the right or below. centre: what the group is
// arranged around. In the frame of the first one it is a turn about one of its own axes.
static void
beside(int a, int b, int way, bool stacked, const double centre[3], double tolerance, int line)
{
	const struct sc_node *n = &c.nodes[a], *m = &c.nodes[b];
	const double back[4] = {-n->pose.q[0], -n->pose.q[1], -n->pose.q[2], n->pose.q[3]};
	double v[3], want[3], d = dist(n->pose.p, centre);
	double ha = deg(atan((stacked ? n->h_dp : n->w_dp) * n->mpdp / 2 / d)), hb = deg(atan((stacked ? m->h_dp : m->w_dp) * m->mpdp / 2 / d));
	double t = rad(-way * (ha + hb + 5)), co = cos(t), si = sin(t);
	near3(n->centre, centre, 1e-9, "the centre", line);
	near3(m->centre, centre, 1e-9, "the centre", line);
	for (int i = 0; i < 3; i++) {
		v[i] = n->pose.p[i] - centre[i];
	}
	rotate(back, v, v);
	const double about_y[3] = {v[0] * co + v[2] * si, v[1], v[2] * co - v[0] * si}, about_x[3] = {v[0], v[1] * co - v[2] * si, v[1] * si + v[2] * co};
	rotate(n->pose.q, stacked ? about_x : about_y, want);
	for (int i = 0; i < 3; i++) {
		want[i] += centre[i];
	}
	near3(m->pose.p, want, tolerance, m->id, line);
	const double out_y[3] = {si, 0, co}, out_x[3] = {0, -si, co}, up_y[3] = {0, 1, 0}, up_x[3] = {0, co, si};
	const double out[3] = {0, 0, 1}, up[3] = {0, 1, 0};
	double is[3];
	rotate(n->pose.q, stacked ? out_x : out_y, want);
	rotate(m->pose.q, out, is);
	near3(is, want, tolerance, "its front", line);
	rotate(n->pose.q, stacked ? up_x : up_y, want);
	rotate(m->pose.q, up, is);
	near3(is, want, tolerance, "its upper side", line);
}

#define BESIDE_AT(a, b, way, stacked, centre) \
	(beside(a, b, way, stacked, centre, 1e-9, __LINE__), NEAR(c.nodes[b].mpdp, law(dist(c.nodes[b].pose.p, centre), c.cfg.window_k), 1e-12))
#define BESIDE(a, b, way, stacked) \
	(BESIDE_AT(a, b, way, stacked, in.head.p), NEAR(c.nodes[a].mpdp, law(dist(c.nodes[a].pose.p, in.head.p), c.cfg.window_k), 1e-12))

static int left, right; // of win

// Three windows of different sizes in a group, win in the middle.
static void
trio(void)
{
	scene(true);
	left = add_window("left");
	right = add_window("right");
	DO(sc_node_size(&c, left, 800, 600));
	DO(sc_node_size(&c, right, 640, 900));
	DO(sc_window_place(&c, left, -1));
	set_window(left, 50, 0, 1.4);
	DO(sc_window_place(&c, right, -1));
	set_window(right, -50, 0, 2);
	c.nodes[left].mpdp = c.nodes[left].law; // as large as the rule has it
	c.nodes[right].mpdp = c.nodes[right].law;
	DO(sc_window_join(&c, left, win));
	DO(sc_window_join(&c, right, left)); // whichever of them it is
	DO(sc_window_raise(&c, win, -1));
	clear();
}

static void
test_group_places(void)
{
	// Two of 1280 dp at 1.75 m, by hand: 1.8307 m wide, half of it seen under 27.61 degrees, so 60.22 between their middles.
	scene(true);
	int a = add_window("a");
	set_window(a, -40, 10, 2.2);
	c.nodes[a].mpdp = c.nodes[a].law;
	struct sc_pose was = c.nodes[win].pose;
	DO(sc_window_join(&c, a, win));
	NEAR3(c.nodes[win].pose.p, was.p, 0);
	double between = 2 * deg(atan(0.9153754 / 1.75)) + 5;
	NEAR(between, 60.22, 0.01);
	near(dist(c.nodes[a].pose.p, in.head.p), 1.75, 1e-9, "its distance", __LINE__);
	NEAR(deg(atan2(-c.nodes[a].pose.p[0], -c.nodes[a].pose.p[2])), -between, 1e-5);
	BESIDE(win, a, 1, false);
	OK(c.nodes[win].host == win && c.nodes[a].host == win && c.nodes[win].seat == 0 && c.nodes[a].seat == 1 && !c.nodes[win].stacked);
	OK(sc_together(&c, a, win) && !sc_together(&c, a, dock) && sc_together(&c, dock, dock));
	static const double t[][4] = {{0, 1.6, 0, 0}, {0.3, 1.2, 0, 20}, {-0.2, 1.7, 0.1, 29}, {0, 1.6, 0.2, 48}, {0, 1.6, 0, 75}, {0.1, 1.5, 0, -33}};
	for (int i = 0; i < COUNT(t); i++) {
		trio();
		OK(c.nodes[left].seat == -1 && c.nodes[right].seat == 1);
		head(t[i][0], t[i][1], t[i][2], 15, t[i][3]);
		frames(1);
		DO(sc_window_place(&c, win, -1));
		STANDS(win, 15, t[i][3], 1.75, tilt(t[i][3]));
		BESIDE(win, left, -1, false);
		BESIDE(win, right, 1, false);
		was = c.nodes[win].pose;
		clear();
		DO(sc_window_stack(&c, right, true));
		OK(c.nodes[left].stacked && c.nodes[win].stacked && c.nodes[right].stacked);
		NEAR3(c.nodes[win].pose.p, was.p, 0);
		BESIDE(win, left, -1, true);
		BESIDE(win, right, 1, true);
		DO(sc_window_stack(&c, left, false));
		BESIDE(win, left, -1, false);
		BESIDE(win, right, 1, false);
	}
	// The nearest and the farthest distance.
	for (int i = 0; i < 2; i++) {
		trio();
		set_window(win, 0, 0, i ? 6 : 0.45);
		c.nodes[win].mpdp = c.nodes[win].law;
		DO(sc_window_stack(&c, win, true));
		BESIDE(win, left, -1, true);
		BESIDE(win, right, 1, true);
	}
	// One that the user has made larger or smaller keeps that.
	scene(true);
	a = add_window("a");
	set_window(a, -40, 0, 1);
	double of_rule = c.nodes[a].mpdp / law(1, 0.839);
	DO(sc_window_join(&c, a, win));
	NEAR(c.nodes[a].mpdp / law(1.75, 0.839), of_rule, 1e-12);
	NEAR(dist(c.nodes[a].pose.p, in.head.p), 1.75, 1e-9);
	// A new one comes to the right, unless it was more than 5 degrees to the left of the main window.
	static const double side[] = {40, 5.2, 4.8, 0, -4.8, -40};
	for (int i = 0; i < COUNT(side); i++) {
		scene(true);
		a = add_window("a");
		set_window(win, 20, 0, 1.75);
		set_window(a, 20 + side[i], 0, 1.4);
		DO(sc_window_join(&c, a, win));
		OK(sc_seat(&c, a) == (side[i] > 5 ? -1 : 1) && (deg(atan2(-c.nodes[a].pose.p[0], -c.nodes[a].pose.p[2])) > 20) == (side[i] > 5));
	}
}

// Seen from the head, the angle between the middles of two windows.
static double
between(int a, int b)
{
	double u[3], v[3];
	for (int i = 0; i < 3; i++) {
		u[i] = c.nodes[a].pose.p[i] - in.head.p[i];
		v[i] = c.nodes[b].pose.p[i] - in.head.p[i];
	}
	return deg(acos((u[0] * v[0] + u[1] * v[1] + u[2] * v[2]) / dist(c.nodes[a].pose.p, in.head.p) / dist(c.nodes[b].pose.p, in.head.p)));
}

// Wherever a group is moved to, they stand beside each other: also high up, where three of them would meet if each went by
// its own direction, and also for somebody who lies on the back.
static void
test_group_high(void)
{
	for (int e = -41; e <= 88; e += 3) {
		scene(true);
		int a = add_window("a"), b = add_window("b");
		DO(sc_window_place(&c, a, -1));
		DO(sc_window_place(&c, b, -1));
		DO(sc_window_join(&c, a, win));
		DO(sc_window_join(&c, b, win));
		head(0, 1.2, 0, 10, e);
		frames(1);
		DO(sc_window_place(&c, win, -1));
		STANDS(win, 10, e, 1.75, tilt(e));
		const int all[] = {a, win, b};
		for (int i = 0; i < 3; i++) { // 60.2 degrees at the height of the eyes
			for (int k = 0; k < i; k++) {
				double is = between(all[i], all[k]);
				OK(i - k == 1 ? is > 57.5 && is < 60.3 : is > 113 && is < 120.5);
			}
		}
		DO(sc_window_stack(&c, a, true));
		NEAR(between(a, win), 41.207, 0.001);
		NEAR(between(win, b), 41.207, 0.001);
		NEAR(between(a, b), 82.414, 0.002);
		DO(sc_window_stack(&c, a, false));
	}
}

// How far the top of a node is turned from the top of what the user sees, to the left.
static double
askew(int node)
{
	const double top[3] = {0, 1, 0}, back[4] = {-in.head.q[0], -in.head.q[1], -in.head.q[2], in.head.q[3]};
	double v[3];
	rotate(c.nodes[node].pose.q, top, v);
	rotate(back, v, v);
	return deg(atan2(-v[0], v[1]));
}

// Half a metre from the eyes, so many degrees beside the middle of what the user sees.
static void
hand_in_view(double right, double up)
{
	double v[3], p[3];
	direction(-right, up, v);
	rotate(in.head.q, v, p);
	hand_at(1, in.head.p[0] + p[0] / 2, in.head.p[1] + p[1] / 2, in.head.p[2] + p[2] / 2);
}

// 2.3: high above the user "upright" says nothing any more. Whoever lies on the back has things there the right way up, also when
// looking a little past the point straight above.
static void
test_facing_above(void)
{
	for (int up = 40; up <= 98; up += 2) {
		for (int yaw = -150; yaw <= 150; yaw += 75) {
			scene(true);
			int a = add_window("a"), b = add_window("b"), dialog = add("dialog", SC_DIALOG, 640, 300);
			head(0, 0.6, 0, yaw, up);
			frames(1);
			DO(sc_recenter(&c, SC_BY_KEY));
			DO(sc_window_place(&c, a, dock));
			DO(sc_window_place(&c, b, -1));
			DO(sc_show(&c, library, -1));
			DO(sc_show(&c, dialog, -1));
			frames(1);
			const int all[] = {win, dock, a, b, library, dialog};
			for (int i = 0; i < COUNT(all); i++) {
				NEAR(askew(all[i]), 0, 1e-6);
				OK(all[i] == dock || sc_in_view(&in.head, &c.nodes[all[i]].pose));
			}
		}
	}
	// A window that is moved in a circle there does not spin and does not turn over.
	static const double looks[] = {80, 85, 88, 92};
	for (int i = 0; i < COUNT(looks); i++) {
		scene(true);
		head(0, 0.6, 0, 20, looks[i]);
		frames(1);
		DO(sc_recenter(&c, SC_BY_KEY));
		rest(1);
		look_region(bar, "move");
		hand_in_view(0, -20);
		pinch(1, true);
		frames(2);
		double was = askew(win), most = 0;
		for (int k = 0; k <= 240; k++) {
			double r = k < 40 ? k / 4.0 : 10;
			hand_in_view(r * sin(rad(1.5 * k)), -20 + r * cos(rad(1.5 * k)));
			frames(1);
			most = fmax(most, fabs(askew(win) - was));
			OK(fabs(askew(win)) < 25);
			was = askew(win);
		}
		OK(most < 2);
		let_go();
	}
	// A group there, behind another window. The user has moved a little before calling it.
	for (int i = 0; i < COUNT(looks); i++) {
		scene(true);
		int a = add_window("a"), over = add_window("over");
		head(0, 0.6, 0, 20, looks[i]);
		frames(1);
		DO(sc_window_place(&c, win, -1));
		DO(sc_window_place(&c, a, -1));
		DO(sc_window_join(&c, a, win));
		DO(sc_window_place(&c, over, -1));
		double before = dist(c.nodes[win].pose.p, in.head.p);
		head(0.1, 0.6, 0, 20, looks[i]);
		frames(1);
		DO(sc_window_raise(&c, win, -1));
		OK(dist(c.nodes[win].pose.p, in.head.p) < before - 0.05);
		NEAR(askew(win), 0, 1);
		NEAR(between(win, a), 60.2, 0.2);
	}
	// The button at the palm (5.4) of a hand above the face.
	for (int i = 0; i < COUNT(looks); i++) {
		const double at[3] = {0.05, -0.05, -0.4}, to_him[3] = {0, 0, 1}, fingers[3] = {0, 1, 0};
		struct sc_hand_in *s = &in.hand[0];
		scene(true);
		int house = add("palm", SC_PALM, 96, 72);
		head(0, 0.6, 0, 20, looks[i]);
		*s = (struct sc_hand_in){.tracked = true, .pinch_m = 0.06, .palm_valid = true, .open = 1};
		rotate(in.head.q, at, s->palm_p);
		s->palm_p[1] += in.head.p[1];
		rotate(in.head.q, to_him, s->palm_n);
		rotate(in.head.q, fingers, s->palm_f);
		rest(0.7);
		OK(c.nodes[house].visible);
		NEAR(askew(house), 0, 2);
	}
	// The direction that the user faces does not jump when they look up further, however they hold the head.
	for (int roll = -30; roll <= 30; roll += 15) {
		double was = 0;
		for (int up = 0; up <= 995; up++) {
			const double r[4] = {0, 0, sin(rad(roll / 2.0)), cos(rad(roll / 2.0))};
			double q[4];
			turned(20, up / 10.0, q);
			sc_qmul(q, r, q);
			double is = sc_yaw_deg(q);
			OK(up == 0 ? fabs(is - 20) < 1e-9 : fabs(remainder(is - was, 360)) < 1);
			was = is;
		}
	}
	// 2.1: the view counts until 20 degrees are left to straight up. From 10 on it is how the head is turned about the vertical.
	for (int i = 0; i < 2; i++) {
		static const double left[] = {21, 19, 15, 11, 9.5, 4, -4, -9.5};
		double part = 0;
		for (int k = 0; k < COUNT(left); k++) {
			const double r[4] = {0, 0, sin(rad(20)), cos(rad(20))};
			double q[4], p[3];
			turned(20, i ? left[k] - 90 : 90 - left[k], q);
			sc_qmul(q, r, q);
			rotate(q, ((const double[3]){0, 0, -1}), p);
			double ahead = deg(atan2(-p[0], -p[2])), about = deg(2 * atan2(q[1], q[3]));
			double is = remainder(sc_yaw_deg(q) - ahead, 360) / remainder(about - ahead, 360);
			NEAR(is, k == 0 ? 0 : k > 3 ? 1 : is, 1e-9);
			OK(k == 0 || k > 3 || (is > part && is < 1));
			part = is;
		}
	}
	// 2.3: to 60 degrees up a window stands upright in the room, however the head is held. From 80 on its top is where the top of the head is.
	for (int down = 0; down < 2; down++) {
		static const double at[] = {30, 50, 59.5, 62, 70, 78, 80.5, 86};
		double most = 25;
		for (int k = 0; k < COUNT(at); k++) {
			const double r[4] = {0, 0, sin(rad(12.5)), cos(rad(12.5))};
			scene(true);
			head(0, 1.6, 0, 20, down ? -at[k] : at[k]);
			sc_qmul(in.head.q, r, in.head.q);
			frames(1);
			DO(sc_window_place(&c, win, -1));
			double is = fabs(askew(win));
			if (k < 3) {
				double level[3];
				rotate(c.nodes[win].pose.q, ((const double[3]){1, 0, 0}), level);
				NEAR(level[1], 0, 1e-9);
			}
			OK(k < 3 || k > 5 || (is < most - 0.5 && is > 0.5));
			OK(k < 6 || is < 1e-6);
			most = is;
		}
	}
}

// It stands at the height of the eyes or a little beside it, and turned to the user.
#define turned_to_me(n) \
	FACES(&c.nodes[n].pose, deg(atan2(in.head.p[0] - c.nodes[n].pose.p[0], in.head.p[2] - c.nodes[n].pose.p[2])), 0)

// The user walks about. A group stays where it was arranged until it is arranged again.
static void
test_group_centre(void)
{
	const double first_at[3] = {0, 1.6, 0};
	for (int i = 0; i < 7; i++) {
		trio();
		struct sc_node was[SC_MAX_NODES];
		head(0.9, 1.5, -0.4, 20, 0);
		frames(2);
		memcpy(was, c.nodes, sizeof(was));
		clear();
		switch (i) {
		case 0:
			DO(sc_node_remove(&c, left));
			NEAR3(c.nodes[win].pose.p, was[win].pose.p, 0);
			NEAR3(c.nodes[right].pose.p, was[right].pose.p, 1e-9);
			BESIDE_AT(win, right, 1, false, first_at);
			break;
		case 1:
			DO(sc_node_size(&c, right, 700, 900));
			BESIDE_AT(win, left, -1, false, first_at);
			BESIDE_AT(win, right, 1, false, first_at);
			NEAR3(c.nodes[left].pose.p, was[left].pose.p, 1e-9);
			break;
		case 2:
			DO(sc_set_window_k(&c, 0.7));
			BESIDE_AT(win, left, -1, false, first_at);
			BESIDE_AT(win, right, 1, false, first_at);
			break;
		case 3: // arranged anew: the main window stays where it is and turns to the user
			DO(sc_window_stack(&c, left, true));
			NEAR3(c.nodes[win].pose.p, was[win].pose.p, 0);
			turned_to_me(win);
			BESIDE(win, left, -1, true);
			BESIDE(win, right, 1, true);
			break;
		case 4: // a third one
			DO(sc_window_split(&c, win));
			DO(sc_window_join(&c, right, win));
			turned_to_me(win);
			BESIDE(win, right, 1, false);
			break;
		case 5: // held: the others come round to the user while it moves, and none of them jumps
			grab(win);
			for (int k = 0; k < 60; k++) {
				struct sc_pose last = c.nodes[right].pose;
				carry(1, 0.003, 0, 0, 1);
				OK(k == 0 || dist(last.p, c.nodes[right].pose.p) < 0.12);
			}
			for (int k = 0; k < 3; k++) {
				NEAR(c.nodes[win].centre[k], in.head.p[k], 0.01);
			}
			beside(win, left, -1, false, c.nodes[win].centre, 1e-9, __LINE__);
			beside(win, right, 1, false, c.nodes[win].centre, 1e-9, __LINE__);
			NEAR(c.nodes[left].mpdp, c.nodes[win].mpdp, 1e-12);
			NEAR(c.nodes[right].mpdp, c.nodes[win].mpdp, 1e-12);
			let_go();
			break;
		default: // everything comes along, and so does the point
			DO(sc_recenter(&c, SC_BY_PROGRAM));
			STANDS(win, 20, 0, 1.75, 0);
			BESIDE(win, left, -1, false);
			BESIDE(win, right, 1, false);
		}
	}
	// Pressed and let go, it stays as it is.
	trio();
	head(0.9, 1.5, -0.4, 0, 0);
	frames(2);
	struct sc_pose was = c.nodes[right].pose;
	look_region(bar, "move");
	click();
	NEAR3(c.nodes[right].pose.p, was.p, 0);
	// As it was in the last run: around the point, or around the place of the space when nobody knows it.
	for (int i = 0; i < 4; i++) {
		const double at[3] = {0.4, 1.5, 0.3}, bad[3] = {NAN, 0, 0}, near_it[3] = {0.05, 1.6, -1.75}, *const say[] = {at, NULL, bad, near_it};
		start(100);
		add_panels(true);
		int a = add_window("a");
		DO(sc_set_stand(&c, 1, (const double[3]){0.2, 1.4, 0.1}, 30, 30, NULL));
		DO(sc_window_set(&c, win, &(struct sc_pose){{0, 1.6, -1.75}, {0, 0, 0, 1}}, 1280 * law(1.75, 0.839)));
		DO(sc_window_set(&c, a, &(struct sc_pose){{1, 1.6, -1.2}, {0, 0, 0, 1}}, 1280 * law(1.75, 0.839)));
		DO(sc_window_seat(&c, a, win, 1, false, say[i]));
		NEAR3(c.nodes[win].pose.p, ((const double[3]){0, 1.6, -1.75}), 0);
		beside(win, a, 1, false, i ? (const double[3]){0.2, 1.4, 0.1} : at, 1e-9, __LINE__);
		struct sc_pose stood = c.nodes[a].pose;
		frames(2);
		NEAR3(c.nodes[a].pose.p, stood.p, 0);
	}
	// Too near or too far to be moved there: it comes to where that begins, in the same direction.
	static const double far[][2] = {{0, 0.45}, {0.2, 0.45}, {7.5, 6}, {0.45, 0.45}, {6, 6}};
	for (int i = 0; i < COUNT(far); i++) {
		trio();
		DO(sc_window_split(&c, win));
		DO(sc_window_split(&c, left));
		double way[3];
		for (int k = 0; k < 3; k++) {
			way[k] = c.nodes[win].pose.p[k] - in.head.p[k];
		}
		double d = dist(c.nodes[win].pose.p, in.head.p);
		head(c.nodes[win].pose.p[0] - way[0] / d * far[i][0], 1.6, c.nodes[win].pose.p[2] - way[2] / d * far[i][0], 0, 0);
		frames(2);
		DO(sc_window_join(&c, right, win));
		NEAR(dist(c.nodes[win].pose.p, in.head.p), far[i][1], 1e-6);
		NEAR(remainder(sc_yaw_deg(c.nodes[win].pose.q), 360), 0, 1e-6);
		turned_to_me(win);
		BESIDE(win, right, 1, false);
	}
}

// 6.4: the view is reset, and one of the group is in view: they stand as they were arranged, whichever has the focus.
static void
test_group_recenter(void)
{
	trio();
	DO(sc_window_raise(&c, right, -1));
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	OK(c.focus == right);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	NEAR3(c.nodes[win].pose.p, was[win].pose.p, 1e-12);
	NEAR3(c.nodes[right].pose.p, was[right].pose.p, 1e-12);
	OK(c.focus == right);
	// None of them is: the one with the focus comes, and the others with it.
	set_window(win, 150, 0, 1.75);
	c.nodes[win].mpdp = c.nodes[win].law;
	OK(c.focus == right && !sc_in_view(&in.head, &c.nodes[right].pose) && !sc_in_view(&in.head, &c.nodes[win].pose));
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(right, 0, 0, 1.75, 0);
	BESIDE(right, win, -1, false);
	BESIDE(win, left, -1, false);
}

// There is one bar for all of them.
static void
test_group_bar(void)
{
	trio();
	OK(c.nodes[bar].visible && !c.nodes[bar_of(left)].visible && !c.nodes[bar_of(right)].visible);
	int all[SC_GROUP];
	OK(sc_members(&c, right, all) == 3 && all[0] == left && all[1] == win && all[2] == right);
	DO(sc_window_stack(&c, win, true));
	OK(nev == 0 && c.nodes[bar].visible && !c.nodes[bar_of(right)].visible && !c.nodes[bar_of(left)].visible);
	// It has room between the two: 104 dp of the 5 degrees.
	for (int h = 180; h <= 1400; h += 122) {
		DO(sc_node_size(&c, win, 900, h));
		struct sc_pose at;
		double m, v[3], low[3], top[3];
		sc_node_drawn(&c, bar, &at, &m);
		point(bar, 150, 104, low);
		point(right, 320, 0, top);
		for (int i = 0; i < 3; i++) {
			v[i] = low[i] - in.head.p[i];
		}
		double e = deg(atan2(v[1], hypot(v[0], v[2])));
		for (int i = 0; i < 3; i++) {
			v[i] = top[i] - in.head.p[i];
		}
		OK(e > deg(atan2(v[1], hypot(v[0], v[2]))));
	}
	clear();
	DO(sc_window_stack(&c, win, true));
	OK(nev == 0);
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	DO(sc_window_split(&c, left));
	OK(shown(bar_of(right), true, SC_WHY_GROUP) && shown(bar_of(left), true, SC_WHY_GROUP) && c.nodes[bar].visible);
	for (int i = 0; i < 3; i++) { // everybody stays
		int n = i == 0 ? left : i == 1 ? win : right;
		NEAR3(c.nodes[n].pose.p, was[n].pose.p, 0);
		OK(c.nodes[n].host == -1 && !c.nodes[n].stacked && sc_members(&c, n, all) == 1 && all[0] == n);
	}
	clear();
	DO(sc_window_split(&c, left));
	DO(sc_window_stack(&c, left, true));
	OK(nev == 0 && !c.nodes[left].stacked);
	// A menu on the bar that goes away goes with it.
	trio();
	int one = add_window("one");
	set_window(one, 0, 40, 1.75);
	int menu = menu_on(bar_of(one), 150, 80, SC_BELOW);
	DO(sc_window_split(&c, win));
	OK(c.nodes[menu].visible);
	DO(sc_window_join(&c, one, win));
	OK(!c.nodes[menu].visible && !c.nodes[bar_of(one)].visible);
	// The focus: it stays where it is when the bar is pressed, unless it is on something else.
	for (int i = 0; i < 4; i++) {
		trio();
		int other = add_window("other"), had = i == 0 ? left : i == 1 ? win : i == 2 ? right : other;
		set_window(other, 0, 40, 1.75); // it has the focus now
		if (i < 3) {
			DO(sc_window_raise(&c, had, -1));
		}
		OK(c.focus == had);
		look_region(bar, "close");
		click();
		OK(c.focus == (i == 3 ? win : had) && event(SC_EV_CLICK, -1)->node == bar);
	}
	// Where a click goes into a window it takes the focus, as ever.
	trio();
	look(right, 300, 400);
	click();
	OK(c.focus == right);
}

// What they do together.
static void
test_group_together(void)
{
	static const int which[] = {0, 1, 2};
	for (int i = 0; i < COUNT(which); i++) {
		trio();
		int one = i == 0 ? left : i == 1 ? win : right, far = add_window("far");
		set_window(far, 100, 0, 1.75);
		DO(sc_window_raise(&c, one, -1));
		clear();
		DO(sc_window_min(&c, one, true));
		OK(c.nodes[left].min && c.nodes[win].min && c.nodes[right].min && !c.nodes[far].min);
		OK(shown(left, false, SC_WHY_ASKED) && shown(win, false, SC_WHY_ASKED) && shown(right, false, SC_WHY_ASKED));
		clear();
		DO(sc_window_raise(&c, one, -1));
		OK(shown(left, true, SC_WHY_ASKED) && shown(win, true, SC_WHY_ASKED) && shown(right, true, SC_WHY_ASKED));
		OK(c.focus == one && c.nodes[bar].visible);
		// Out of sight: the one that is called stands where a new window would, and the others beside it.
		head(0, 1.6, 0, 170, 0);
		frames(1);
		DO(sc_window_raise(&c, one, -1));
		STANDS(one, 170, 0, 1.75, 0);
		if (one == win) {
			BESIDE(win, left, -1, false);
			BESIDE(win, right, 1, false);
		} else {
			BESIDE(one, win, one == left ? 1 : -1, false);
		}
		// The focus view shows all of them.
		clear();
		DO(sc_window_only(&c, one));
		OK(c.nodes[left].visible && c.nodes[win].visible && c.nodes[right].visible && c.nodes[bar].visible);
		OK(!c.nodes[far].visible && !c.nodes[dock].visible && c.focus == one);
		DO(sc_window_raise(&c, one == win ? right : win, -1));
		OK(!c.nodes[far].visible && c.only == one); // it goes on
		DO(sc_node_remove(&c, one));
		OK(c.only >= 0 && c.only != one && !c.nodes[far].visible);
		DO(sc_window_min(&c, c.only, true));
		OK(c.only == -1 && c.nodes[far].visible && c.nodes[dock].visible && c.focus == far);
	}
	// It is chosen at the bar, which is the one of the main window. The keyboard stays where it is, if that is one of them.
	for (int k = 0; k < 4; k++) {
		trio();
		int far = add_window("far");
		set_window(far, 100, 0, 1.75);
		const int all[4] = {win, left, right, far};
		DO(sc_window_raise(&c, all[k], -1));
		DO(sc_window_only(&c, win));
		OK(c.only == win && c.focus == (k < 3 ? all[k] : win) && c.nodes[left].visible && !c.nodes[far].visible);
	}
	// Taken apart in the focus view, all of them stay where they are, and the focus view is over (3.9).
	for (int k = 0; k < 3; k++) {
		trio();
		const int all[3] = {win, left, right};
		struct sc_pose was[3];
		DO(sc_window_only(&c, right));
		for (int j = 0; j < 3; j++) {
			was[j] = c.nodes[all[j]].pose;
		}
		DO(sc_window_split(&c, all[k]));
		OK(c.only == -1);
		for (int j = 0; j < 3; j++) {
			OK(c.nodes[all[j]].visible && c.nodes[all[j]].host < 0 && c.nodes[bar_of(all[j])].visible);
			NEAR3(c.nodes[all[j]].pose.p, was[j].p, 0);
		}
	}
	// To another space and back.
	trio();
	DO(sc_window_space(&c, left, 2));
	OK(c.nodes[left].space == 2 && c.nodes[win].space == 2 && c.nodes[right].space == 2 && !c.nodes[win].visible && c.focus == -1);
	DO(sc_space(&c, 2));
	OK(c.nodes[left].visible && c.nodes[win].visible && c.nodes[right].visible && c.nodes[bar].visible);
	BESIDE(win, left, -1, false);
	BESIDE(win, right, 1, false);
	// They are fixed together with nothing.
	clear();
	DO(sc_window_lock(&c, left, true));
	OK(!c.nodes[left].locked && nev == 0);
}

// One of them goes.
static void
test_group_gone(void)
{
	struct sc_pose was;
	for (int i = 0; i < 4; i++) {
		trio();
		bool stacked = i == 1 || i == 3;
		if (stacked) {
			DO(sc_window_stack(&c, win, true));
		}
		int gone = i == 2 ? right : i == 3 ? left : win; // one above the other, the lowest one stays when the main window goes
		int next = i >= 2 ? win : i == 1 ? right : left, last = gone == win ? left + right - next : left + right - gone;
		was = c.nodes[next].pose;
		DO(sc_node_remove(&c, gone));
		OK(c.nodes[next].host == next && c.nodes[next].seat == 0 && c.nodes[last].host == next);
		OK(c.nodes[last].seat == (i == 0 || i == 3 ? 1 : -1));
		OK(c.nodes[next].stacked == stacked && c.nodes[last].stacked == stacked);
		NEAR3(c.nodes[next].pose.p, was.p, 1e-9);
		BESIDE(next, last, i == 0 ? 1 : -1, stacked); // a single one is above, whatever its seat
		OK(sc_seat(&c, next) == 0 && sc_seat(&c, last) == (i == 0 ? 1 : -1));
		OK(c.nodes[bar_of(next)].visible && !c.nodes[bar_of(last)].visible);
		// Then there is one left, and that is no group.
		was = c.nodes[last].pose;
		DO(sc_node_remove(&c, next));
		OK(c.nodes[last].host == -1 && !c.nodes[last].stacked && c.nodes[bar_of(last)].visible);
		NEAR3(c.nodes[last].pose.p, was.p, 0);
	}
	// The main window of two: the one on the right takes over.
	scene(true);
	int a = add_window("a");
	set_window(a, -40, 0, 1.75);
	DO(sc_window_join(&c, a, win));
	OK(sc_seat(&c, a) == 1 && sc_seat(&c, win) == 0 && sc_seat(&c, dock) == 0);
	DO(sc_window_stack(&c, a, true));
	OK(sc_seat(&c, a) == -1 && sc_seat(&c, win) == 0); // above
	DO(sc_window_stack(&c, a, false));
	OK(sc_seat(&c, a) == 1);
	DO(sc_window_stack(&c, a, true));
	DO(sc_node_remove(&c, win));
	OK(c.nodes[a].seat == 0);
	scene(true);
	a = add_window("a");
	set_window(a, -40, 0, 1.75);
	DO(sc_window_join(&c, a, win));
	DO(sc_node_remove(&c, win));
	OK(c.nodes[a].host == -1 && c.focus == a && c.nodes[bar_of(a)].visible);
	// While it is held by the common bar.
	trio();
	grab(win);
	carry(1, 0.05, 0, 0, 10);
	clear();
	DO(sc_node_remove(&c, left));
	OK(c.press.active && c.nodes[win].host == win && c.nodes[right].host == win);
	carry(1, 0.05, 0, 0, 10);
	BESIDE(win, right, 1, false);
	DO(sc_node_remove(&c, right));
	OK(c.press.active && c.nodes[win].host == -1);
	let_go();
	// The one that is made larger stays where it is when the main window goes.
	trio();
	look(right, 640, 900);
	pinch(1, true);
	frames(2);
	carry(1, 0.05, 0, 0, 10);
	was = c.nodes[right].pose;
	DO(sc_node_remove(&c, win));
	OK(c.press.active && c.press.is_resize && c.nodes[right].host == left);
	NEAR3(c.nodes[right].pose.p, was.p, 0);
	BESIDE(right, left, -1, false);
	let_go();
	OK(event(SC_EV_WINDOW_RESIZE, -1)->phase == SC_END);
}

static void
test_group_moves(void)
{
	for (int i = 0; i < 2; i++) {
		trio();
		if (i) {
			DO(sc_window_stack(&c, win, true));
		}
		grab(win);
		for (int k = 0; k < 40; k++) {
			carry(1, k < 20 ? 0.004 : -0.002, 0.003, k < 30 ? -0.004 : 0.01, 1);
			BESIDE(win, left, -1, i == 1);
			BESIDE(win, right, 1, i == 1);
		}
		let_go();
		for (int k = 0; k < nev; k++) { // only the one that is held is spoken of
			OK((ev[k].type != SC_EV_WINDOW_MOVE && ev[k].type != SC_EV_WINDOW_RESIZE) || ev[k].node == win);
		}
		OK(event(SC_EV_WINDOW_MOVE, -1)->phase == SC_END);
		OK(c.nodes[win].host == win);
	}
	// The size of one of them, by hand. What it stands beside makes room at every step.
	trio();
	look(right, 640, 900);
	OK(c.hover_node == right && c.hover_corner == 3);
	pinch(1, true);
	frames(2);
	struct sc_pose was = c.nodes[right].pose;
	for (int k = 0; k < 40; k++) {
		carry(1, 0.003, 0, 0, 1);
		NEAR3(c.nodes[right].pose.p, was.p, 0);
		BESIDE(right, win, -1, false);
	}
	OK(c.nodes[right].w_dp > 700);
	let_go();
	BESIDE(right, win, -1, false);
	BESIDE(win, left, -1, false);
	// The picture of an application gets another size: the main window stays.
	trio();
	was = c.nodes[win].pose;
	DO(sc_node_size(&c, left, 1000, 500));
	NEAR3(c.nodes[win].pose.p, was.p, 0);
	BESIDE(win, left, -1, false);
	DO(sc_node_size(&c, win, 900, 500));
	NEAR3(c.nodes[win].pose.p, was.p, 0);
	BESIDE(win, left, -1, false);
	BESIDE(win, right, 1, false);
	// Another size for all windows.
	c.cfg.window_k = 1.2;
	frames(1);
	NEAR3(c.nodes[win].pose.p, was.p, 0);
	BESIDE(win, left, -1, false);
	BESIDE(win, right, 1, false);
	// The one that is called counts (3.1). While it can be seen all of them stay, also when something covers another one.
	trio();
	int over = add_window("over");
	set_window(over, 50, 0, 1.2);
	was = c.nodes[win].pose;
	DO(sc_window_raise(&c, win, -1));
	NEAR3(c.nodes[win].pose.p, was.p, 0);
	NEAR(dist(c.nodes[over].pose.p, in.head.p), 1.2, 1e-9);
	OK(c.focus == win);
	head(0, 1.6, 0, 25, 0);
	frames(1);
	DO(sc_window_raise(&c, left, -1)); // this one is covered: all of them come forward
	NEAR(dist(c.nodes[over].pose.p, in.head.p), 1.75, 1e-9); // they change places
	NEAR(dist(c.nodes[win].pose.p, in.head.p), 1.2, 1e-9);
	NEAR(dist(c.nodes[left].pose.p, in.head.p), 1.2, 1e-9);
	NEAR(dist(c.nodes[right].pose.p, in.head.p), 1.2, 1e-9);
	OK(c.focus == left);
	// A reset of the view.
	trio();
	head(0.2, 1.5, 0.3, 90, 0);
	frames(1);
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	STANDS(win, 90, 0, 1.75, 0);
	BESIDE(win, left, -1, false);
	BESIDE(win, right, 1, false);
}

// However far the user has gone away meanwhile, they stay as large beside each other as they were (2.2).
static void
test_group_sizes(void)
{
	for (int i = 0; i < 3; i++) {
		trio();
		const int all[] = {left, win, right};
		int over = add_window("over");
		head(0, 1.6, 1, 0, 0); // a step back
		frames(2);
		struct sc_node was[SC_MAX_NODES];
		memcpy(was, c.nodes, sizeof(was));
		if (i < 2) { // moved a little, or pulled near
			grab(win);
			carry(1, 0.03, 0, i ? 0.15 : 0, 20);
			let_go();
		} else { // called from behind something
			set_window(over, 0, 0, 1.2);
			DO(sc_window_raise(&c, win, -1));
		}
		double by = law(dist(c.nodes[win].pose.p, in.head.p), 0.839) / law(2.75, 0.839);
		OK(i == 0 ? fabs(by - 1) < 0.02 : by < 0.9);
		for (int k = 0; k < 3; k++) {
			NEAR(c.nodes[all[k]].mpdp / was[all[k]].mpdp, by, 1e-9);
			NEAR(c.nodes[all[k]].law, law(dist(c.nodes[win].pose.p, in.head.p), 0.839), 1e-12);
		}
	}
	// It has been made small, and then it is out of sight when it is called: all of them come up like new ones.
	trio();
	head(0, 1.6, 1, 0, 0);
	frames(2);
	grab(win);
	carry(1, 0, 0, 0.15, 20);
	let_go();
	OK(c.nodes[win].mpdp < 0.7 * c.nodes[win].law);
	head(0, 1.6, 1, 170, 0);
	frames(1);
	DO(sc_window_raise(&c, win, -1));
	BESIDE(win, left, -1, false);
	BESIDE(win, right, 1, false);
	// After a restart the user stands somewhere else than they were arranged for. One of them changes, and the other one does not.
	start(100);
	add_panels(true);
	int a = add_window("a");
	const double centre[3] = {0, 1.6, 0};
	in.head_valid = false;
	DO(sc_set_stand(&c, 1, centre, 0, 0, NULL));
	DO(sc_window_set(&c, win, &(struct sc_pose){{0, 1.6, -1.75}, {0, 0, 0, 1}}, 1.5));
	DO(sc_window_set(&c, a, &(struct sc_pose){{1.75, 1.6, 0}, {0, -sqrt(0.5), 0, sqrt(0.5)}}, 1.5));
	DO(sc_window_seat(&c, a, win, 1, false, centre));
	head(-1.5, 1.6, 0, -20, 0);
	in.head_valid = true;
	frames(2);
	NEAR(c.nodes[a].mpdp, 1.5 / 1280, 1e-12);
	DO(sc_node_size(&c, win, 1200, 800));
	NEAR(c.nodes[a].mpdp, 1.5 / 1280, 1e-12);
	NEAR(c.nodes[win].mpdp, 1.5 / 1280, 1e-12);
}

static double
yaw_of(int node) // from the head
{
	return deg(atan2(in.head.p[0] - c.nodes[node].pose.p[0], in.head.p[2] - c.nodes[node].pose.p[2]));
}

// The windows of the last run are back, those of them that are not -1, while the user stands somewhere else.
static void
come_back(const struct sc_node was[], int one, int two, int three, bool head_first)
{
	const int all[] = {one, two, three};
	const struct sc_node *host = NULL;
	start(100);
	in.head_valid = head_first;
	head(0.4, 1.5, 0.2, 20, 0);
	frames(1);
	for (int i = 0; i < 3; i++) {
		if (all[i] >= 0) {
			const struct sc_node *w = &was[all[i]];
			int n = add_window(w->id);
			DO(sc_node_size(&c, n, w->w_dp, w->h_dp));
			DO(sc_window_set(&c, n, &w->pose, w->w_dp * w->mpdp));
			host = host ? host : w; // the first one is the main window
			if (w != host) {
				DO(sc_window_seat(&c, n, sc_node_find(&c, host->id), w->seat, w->stacked, w->centre));
			}
		}
	}
	in.head_valid = true;
	frames(2);
}

// 8.9: a group stands as it stood in the last run. When one of its windows is missing, the others leave no hole.
static void
test_group_back(void)
{
	for (int i = 0; i < 4; i++) {
		bool stacked = i & 1;
		struct sc_node was[SC_MAX_NODES];
		trio();
		if (stacked) {
			DO(sc_window_stack(&c, win, true));
		}
		memcpy(was, c.nodes, sizeof(was));
		const int l = left, w = win, r = right;
		const double *centre = was[w].centre;
		come_back(was, w, l, r, i < 2);
		int main = sc_node_find(&c, was[w].id), one = sc_node_find(&c, was[l].id), two = sc_node_find(&c, was[r].id);
		const int now[] = {main, one, two}, then[] = {w, l, r};
		for (int k = 0; k < 3; k++) {
			NEAR3(c.nodes[now[k]].pose.p, was[then[k]].pose.p, 1e-9);
			NEAR(c.nodes[now[k]].mpdp, was[then[k]].mpdp, 1e-12);
			NEAR(c.nodes[now[k]].law, was[then[k]].law, 1e-12); // so its bar is as large as before, and the others change with it
			OK(c.nodes[now[k]].host == main && c.nodes[now[k]].seat == was[then[k]].seat);
		}
		// Without the main window: the one that is to stay is the one that would have taken its place.
		int first = stacked ? r : l, last = stacked ? l : r;
		come_back(was, first, last, -1, i < 2);
		one = sc_node_find(&c, was[first].id);
		two = sc_node_find(&c, was[last].id);
		OK(c.nodes[one].host == one && c.nodes[two].host == one && c.nodes[two].stacked == stacked);
		NEAR3(c.nodes[one].pose.p, was[first].pose.p, 0);
		beside(one, two, stacked ? -1 : 1, stacked, centre, 1e-9, __LINE__);
		// Without another one there was no hole.
		come_back(was, w, r, -1, i < 2);
		one = sc_node_find(&c, was[w].id);
		two = sc_node_find(&c, was[r].id);
		NEAR3(c.nodes[one].pose.p, was[w].pose.p, 0);
		beside(one, two, stacked ? -1 : 1, stacked, centre, 1e-9, __LINE__);
	}
}

// The user has gone aside. What is done with a group from there arranges it around the user, and it does not stand turned away.
// How far a window is turned from what 2.3 says for where it stands and where the user is now. Not for what is high above.
static double
off_rule(int node)
{
	const double *p = c.nodes[node].pose.p;
	double up = deg(asin((p[1] - in.head.p[1]) / dist(p, in.head.p))), q[4], in_common = 0;
	turned(yaw_of(node), tilt(up), q);
	for (int i = 0; i < 4; i++) {
		in_common += q[i] * c.nodes[node].pose.q[i];
	}
	return 2 * deg(acos(fmin(1, fabs(in_common))));
}

static void
test_group_aside(void)
{
	// Something hides the one that is called: all of them come as near as that one was.
	for (int i = 0; i < 2; i++) {
		trio();
		int over = add_window("over"), one = i ? left : win;
		head(1, 1.4, 0, i ? 50 : 30, 0);
		frames(2);
		double yaw = yaw_of(one), elev = deg(asin(0.2 / dist(c.nodes[one].pose.p, in.head.p)));
		set_window(over, yaw, elev, 1);
		DO(sc_window_raise(&c, one, -1));
		STANDS(one, yaw, elev, 1, 0);
		beside(win, left, -1, false, in.head.p, 1e-9, __LINE__);
		beside(win, right, 1, false, in.head.p, 1e-9, __LINE__);
		OK(c.focus == one);
	}
	// It hides something that is called: it goes back to where that was, and is no wall that stands askew either.
	trio();
	int one = add_window("one");
	head(1, 1.6, 0, 30, 0);
	frames(2);
	double yaw = yaw_of(win), d = dist(c.nodes[win].pose.p, in.head.p);
	set_window(one, yaw, 0, 3);
	DO(sc_window_raise(&c, one, -1));
	STANDS(one, yaw, 0, d, 0);
	STANDS(win, yaw, 0, 3, 0);
	beside(win, left, -1, false, in.head.p, 1e-9, __LINE__);
	beside(win, right, 1, false, in.head.p, 1e-9, __LINE__);
	// High up the whole wall is tilted. The user has gone nowhere, so the one beside the main window does not turn when it is called.
	trio();
	head(0, 1.2, 0, 0, 40);
	frames(1);
	DO(sc_window_place(&c, win, -1));
	const double *p = c.nodes[left].pose.p;
	double up = deg(asin((p[1] - 1.2) / dist(p, in.head.p)));
	head(0, 1.2, 0, yaw_of(left), up);
	frames(1);
	int over = add_window("over");
	set_window(over, yaw_of(left), up, 1);
	double before[2][3], after[2][3];
	const double front[3] = {0, 0, 1}, above_it[3] = {0, 1, 0};
	rotate(c.nodes[left].pose.q, front, before[0]);
	rotate(c.nodes[left].pose.q, above_it, before[1]);
	DO(sc_window_raise(&c, left, -1));
	NEAR(dist(c.nodes[left].pose.p, in.head.p), 1, 1e-9);
	rotate(c.nodes[left].pose.q, front, after[0]);
	rotate(c.nodes[left].pose.q, above_it, after[1]);
	NEAR3(after[0], before[0], 1e-9);
	NEAR3(after[1], before[1], 1e-9);
	beside(win, left, -1, false, in.head.p, 1e-9, __LINE__);
	// One above the other, the lower one upright before the eyes. The upper one is called from elsewhere, which something hides:
	// the lower one, the main one, does not lean back for that.
	for (int i = 0; i < 6; i++) {
		static const double to[][3] = {{0, 1.6, 0.6}, {1, 1.6, 0}, {0.5, 1.6, 0.8}, {0, 1.75, 0.3}, {0, 1.1, 0}, {-0.6, 1.3, 0.5}};
		scene(true);
		int upper = add_window("upper");
		over = add_window("over");
		DO(sc_node_size(&c, upper, 1000, 500));
		DO(sc_window_place(&c, upper, -1));
		DO(sc_window_join(&c, upper, win));
		DO(sc_window_stack(&c, win, true));
		beside(upper, win, 1, true, in.head.p, 1e-9, __LINE__);
		NEAR(off_rule(win), 0, 1e-6);
		head(to[i][0], to[i][1], to[i][2], 0, 0);
		double was[3], far = dist(c.nodes[upper].pose.p, in.head.p), at = deg(asin((c.nodes[upper].pose.p[1] - in.head.p[1]) / far));
		memcpy(was, c.nodes[upper].pose.p, sizeof(was));
		head(to[i][0], to[i][1], to[i][2], yaw_of(upper), at);
		frames(1);
		set_window(over, yaw_of(upper), at, 0.9 * far);
		DO(sc_window_raise(&c, upper, -1));
		for (int k = 0; k < 3; k++) {
			NEAR(c.nodes[upper].pose.p[k] - in.head.p[k], 0.9 * (was[k] - in.head.p[k]), 1e-9);
		}
		beside(upper, win, 1, true, in.head.p, 1e-9, __LINE__);
		NEAR(off_rule(win), 0, 0.5);
	}
	// Arranged while the user lies on the back, and called again and again: from another chair, standing, lying again. The main one is
	// turned as 2.3 says each time, or the one that is called when that cannot be. Nothing builds up.
	for (int little = 0; little < 2; little++) {
		static const double places[][3] = {{1.2, 1.6, 0.5}, {0, 0.6, 0}, {-0.6, 1.7, 0.4}, {0.3, 1.1, -0.3}};
		trio();
		over = add_window("over");
		head(0, little ? 1.1 : 0.6, 0, 0, 60);
		frames(1);
		DO(sc_window_place(&c, win, -1));
		for (int i = 0; i < 24; i++) {
			const double *at = places[i % 4], part = little ? 0.15 : 1, to_me[3] = {0, 0, 1};
			int calls[] = {right, win, left}, called = calls[i % 3];
			head(part * at[0], little ? 1.1 + part * (at[1] - 1.1) : at[1], part * at[2], 0, 0);
			double to = yaw_of(called), far = dist(c.nodes[called].pose.p, in.head.p), front_of[3];
			up = deg(asin((c.nodes[called].pose.p[1] - in.head.p[1]) / far));
			head(in.head.p[0], in.head.p[1], in.head.p[2], to, up);
			frames(1);
			set_window(over, to, up, 0.9 * far);
			DO(sc_window_raise(&c, called, -1));
			NEAR(dist(c.nodes[called].pose.p, in.head.p), 0.9 * far, 1e-9);
			beside(win, left, -1, false, in.head.p, 1e-9, __LINE__);
			OK(little || fmin(off_rule(win), off_rule(called)) < 2);
			rotate(c.nodes[called].pose.q, to_me, front_of);
			double past = 0;
			for (int k = 0; k < 3; k++) {
				past += front_of[k] * (in.head.p[k] - c.nodes[called].pose.p[k]) / (0.9 * far);
			}
			OK(past > cos(rad(25)));
		}
	}
	// The one on the left was called while the wall was tilted: the main one is turned otherwise than 2.3 says. That stays while the
	// user sits still, and goes with the first half metre.
	for (int i = 0; i < 6; i++) {
		static const double by[] = {0, 0.125, 0.25, 0.375, 0.5, 0.8};
		trio();
		over = add_window("over");
		head(0, 1.2, 0, 0, 35);
		frames(1);
		DO(sc_window_place(&c, left, -1));
		double before_it = off_rule(win);
		OK(before_it > 20);
		head(0, 1.2, by[i], 0, 35);
		up = deg(asin((c.nodes[left].pose.p[1] - 1.2) / dist(c.nodes[left].pose.p, in.head.p)));
		head(0, 1.2, by[i], yaw_of(left), up);
		frames(1);
		set_window(over, yaw_of(left), up, 1);
		DO(sc_window_raise(&c, left, -1));
		NEAR(off_rule(win) / before_it, fmax(1 - by[i] / 0.5, 0), 0.08); // it is nearer now, and the angle between them a little larger
	}
	// Moved a little and let go at once: it is arranged around the user, not around a point on the way.
	for (int i = 0; i < 2; i++) {
		trio();
		head(1, 1.6, 0, 20, 0);
		frames(2);
		grab(win);
		carry(1, 0.03, 0, 0, 2);
		if (i) {
			in.hand[1].tracked = false; // lost
			rest(1);
		} else {
			let_go();
		}
		turned_to_me(win);
		beside(win, left, -1, false, in.head.p, 1e-9, __LINE__);
		beside(win, right, 1, false, in.head.p, 1e-9, __LINE__);
	}
}

// 3.8: the keyboard goes with the window that has the focus, also when that one makes room or moves up.
static void
test_group_keyboard(void)
{
	for (int i = 0; i < 3; i++) {
		trio();
		int keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
		head(0, 1.6, 0, i ? 30 : -20, 0);
		frames(1);
		DO(sc_window_raise(&c, i ? left : right, -1));
		DO(sc_show(&c, keyboard, -1));
		int focus = c.focus;
		double was = yaw_of(focus);
		OK(focus == (i ? left : right));
		NEAR(yaw_of(keyboard), was, 1e-6);
		if (i == 0) {
			DO(sc_node_remove(&c, win)); // the left one stays, and this one comes up to it
		} else if (i == 1) {
			DO(sc_node_size(&c, win, 2048, 800));
		} else {
			DO(sc_node_size(&c, win, 400, 800));
		}
		OK(c.focus == focus && fabs(yaw_of(focus) - was) > 11 && fabs(yaw_of(focus) - sc_yaw_deg(in.head.q)) < 40);
		NEAR(yaw_of(keyboard), yaw_of(focus), 1e-6);
	}
	// One above the other instead of side by side, and back: what is typed into has gone somewhere else, and the main window has not.
	trio();
	int keyboard = add("keyboard", SC_KEYBOARD, 744, 400);
	head(0, 1.6, 0, 30, 0);
	frames(1);
	DO(sc_window_raise(&c, left, -1));
	DO(sc_show(&c, keyboard, -1));
	for (int i = 0; i < 3; i++) {
		OK(c.focus == left && c.nodes[left].stacked == (i == 1) && (fabs(yaw_of(left)) < 1) == (i == 1));
		NEAR(yaw_of(keyboard), yaw_of(left), 1e-6);
		DO(sc_window_stack(&c, win, i == 0));
	}
}

static void
test_group_cannot(void)
{
	trio();
	int a = add_window("a"), b = add_window("b");
	set_window(a, 0, 40, 1.75);
	set_window(b, 0, -40, 1.75);
	clear();
	OK(!sc_can_join(&c, a, win)); // full
	DO(sc_window_join(&c, a, right));
	OK(!sc_can_join(&c, win, a) && !sc_can_join(&c, left, a)); // one that is in a group already
	DO(sc_window_join(&c, left, a));
	OK(!sc_can_join(&c, a, a) && !sc_can_join(&c, a, dock) && !sc_can_join(&c, dock, a) && !sc_can_join(&c, a, -1) && !sc_can_join(&c, 1000, a));
	DO(sc_window_join(&c, a, a));
	DO(sc_window_join(&c, a, dock));
	OK(sc_can_join(&c, a, b) && nev == 0);
	DO(sc_window_lock(&c, b, true));
	OK(!sc_can_join(&c, a, b) && !sc_can_join(&c, b, a));
	DO(sc_window_lock(&c, b, false));
	DO(sc_window_min(&c, b, true));
	OK(!sc_can_join(&c, a, b));
	DO(sc_window_raise(&c, b, -1));
	DO(sc_window_only(&c, b));
	OK(!sc_can_join(&c, a, b) && !sc_can_join(&c, b, a));
	DO(sc_window_only(&c, -1));
	DO(sc_window_space(&c, b, 2));
	OK(!sc_can_join(&c, a, b));
	DO(sc_window_space(&c, b, 1));
	OK(sc_can_join(&c, a, b));
	DO(sc_window_join(&c, a, b));
	OK(c.nodes[a].host == b);
	// After a restart: only what fits together.
	scene(true);
	a = add_window("a");
	b = add_window("b");
	int d = add_window("d"), e = add_window("e");
	const int them[] = {a, b, d, e};
	for (int i = 0; i < 4; i++) {
		set_window(them[i], 30 * i, 0, 1.75);
	}
	DO(sc_window_seat(&c, a, win, -1, true, NULL));
	OK(c.nodes[a].host == win && c.nodes[win].host == win && c.nodes[a].seat == -1 && c.nodes[a].stacked && c.nodes[win].stacked);
	DO(sc_window_seat(&c, b, win, -1, true, NULL)); // taken
	DO(sc_window_seat(&c, b, win, 0, true, NULL));
	DO(sc_window_seat(&c, b, win, 2, true, NULL));
	DO(sc_window_seat(&c, b, a, 1, true, NULL)); // that is not the main window
	DO(sc_window_seat(&c, b, b, 1, true, NULL));
	DO(sc_window_seat(&c, b, dock, 1, true, NULL));
	DO(sc_window_lock(&c, d, true));
	DO(sc_window_seat(&c, d, win, 1, true, NULL));
	OK(c.nodes[b].host == -1 && c.nodes[d].host == -1);
	DO(sc_window_seat(&c, b, win, 1, true, NULL));
	OK(c.nodes[b].host == win && c.nodes[b].seat == 1);
	DO(sc_window_seat(&c, win, e, 1, true, NULL)); // it has its own
	OK(c.nodes[win].host == win && c.nodes[e].host == -1);
	int f = add_window("f"); // nobody knows yet where it will stand
	DO(sc_window_seat(&c, f, e, 1, true, NULL));
	DO(sc_window_seat(&c, e, f, 1, true, NULL));
	OK(c.nodes[f].host == -1 && c.nodes[e].host == -1);
	// It goes where the main window is, and the one the user was looking at alone is then no longer in view.
	DO(sc_window_min(&c, e, true));
	DO(sc_window_only(&c, d));
	DO(sc_window_lock(&c, d, false));
	OK(c.only == d);
	DO(sc_window_seat(&c, d, e, 1, false, NULL));
	OK(c.nodes[d].min && c.only == -1 && !c.nodes[d].visible && c.nodes[a].visible);
}

// Moves the window that is held so that the middle of its bar stands beside the one of another window, seen from the head.
static void
bar_beside(int window, int to, double x_dp, double y_dp, int steps)
{
	struct sc_pose at;
	double m, v[3], p[3];
	for (int k = 0; k < steps; k++) {
		sc_node_drawn(&c, bar_of(to), &at, &m);
		for (int i = 0; i < 3; i++) {
			v[i] = at.p[i] - in.head.p[i];
		}
		double yaw = deg(atan2(-v[0], -v[2])), e = deg(asin(v[1] / dist(at.p, in.head.p)));
		direction(yaw - x_dp / 21 / cos(rad(e)), e + y_dp / 21, p);
		sc_node_drawn(&c, bar_of(window), &at, &m);
		double d = dist(at.p, in.head.p), gain = c.press.gain;
		for (int i = 0; i < 3; i++) {
			p[i] = (in.head.p[i] + d * p[i] - at.p[i]) / gain;
		}
		hand_by(1, p[0], p[1], p[2]);
		frames(1);
	}
}

static void
test_group_drag(void)
{
	// So near, seen from the head: 150 dp to the side, 100 up and down.
	static const struct {
		double x, y;
		bool near;
	} t[] = {{0, 0, true}, {145, 0, true}, {155, 0, false}, {-145, 95, true}, {-155, 0, false}, {0, 95, true}, {0, 105, false}, {100, -95, true}, {0, -105, false}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(true);
		int a = add_window("a");
		set_window(a, 45, 0, 1.75);
		c.nodes[a].mpdp = c.nodes[a].law;
		grab(a);
		bar_beside(a, win, t[i].x, t[i].y, 60);
		rest(1);
		OK(count(SC_EV_JOIN) == t[i].near);
		if (t[i].near) {
			const struct sc_event *e = event(SC_EV_JOIN, 0);
			OK(e->flag && e->node == a && e->other == win && e->region == -1 && e->by == SC_BY_EYES);
			OK(c.nodes[a].host == -1);
		}
		clear();
		let_go();
		if (!t[i].near) {
			OK(c.nodes[a].host == -1 && count(SC_EV_JOIN) == 0);
			continue;
		}
		OK(count(SC_EV_JOIN) == 1 && !event(SC_EV_JOIN, 0)->flag);
		SAYS("move(end) up");
		OK(c.nodes[a].host == win && c.nodes[a].seat == -1); // it came from the left
		STANDS(win, 0, 0, 1.75, 0);
		BESIDE(win, a, -1, false);
	}
	// 0.75 seconds, and all of them there.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int a = add_window("a");
		set_window(a, -45, 0, 1.75);
		grab(a);
		bar_beside(a, win, -170, 0, 60);
		bar_beside(a, win, -130, 0, 1);
		double t0 = now;
		frame_at(t0 + (i ? 0.76 : 0.74));
		OK(count(SC_EV_JOIN) == i);
		let_go();
		OK((c.nodes[a].host == win) == (i == 1) && (i == 0 || c.nodes[a].seat == 1)); // it came from the right
	}
	// Away again; a hand that gets lost only puts it down.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int a = add_window("a");
		set_window(a, 45, 0, 1.75);
		grab(a);
		bar_beside(a, win, 0, 0, 60);
		rest(1);
		clear();
		if (i == 0) {
			bar_beside(a, win, 300, 0, 60);
			OK(count(SC_EV_JOIN) == 1 && !event(SC_EV_JOIN, 0)->flag);
			let_go();
		} else {
			in.hand[1].tracked = false;
			rest(1);
			OK(count(SC_EV_JOIN) == 1 && !event(SC_EV_JOIN, 0)->flag && !c.press.active);
		}
		OK(c.nodes[a].host == -1 && c.nodes[win].host == -1);
	}
	// The windows of a row: their bars are next to each other from the start, and one of them is only pulled nearer.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int a = add_window("a");
		DO(sc_window_place(&c, a, -1));
		look_region(bar_of(a), "move");
		pinch(1, true);
		frames(2);
		carry(1, 0, 0, i ? 0.15 : -0.05, 30);
		rest(2);
		OK(c.press.is_move && c.press.target == a && count(SC_EV_JOIN) == 0);
		if (i) { // away and back again: now it is meant
			bar_beside(a, win, 170, 0, 40);
			bar_beside(a, win, 0, 0, 40);
			rest(1);
			OK(count(SC_EV_JOIN) == 1);
		}
		let_go();
		OK((c.nodes[a].host == win && c.nodes[a].seat == 1) == (i == 1) && (c.nodes[a].host == -1) == (i == 0));
	}
	// To a group: the side that is free, and its arrangement. Then there is no more room.
	scene(true);
	int a = add_window("a"), b = add_window("b"), d = add_window("d");
	set_window(a, 45, 0, 1.75);
	c.nodes[a].mpdp = c.nodes[a].law;
	DO(sc_window_join(&c, a, win));
	DO(sc_window_stack(&c, a, true));
	OK(c.nodes[a].seat == -1);
	BESIDE(win, a, -1, true);
	set_window(b, 0, 60, 1.75); // it comes from above, but there is one already
	grab(b);
	bar_beside(b, win, 0, 0, 60);
	rest(1);
	let_go();
	OK(c.nodes[b].host == win && c.nodes[b].seat == 1 && c.nodes[b].stacked);
	set_window(d, 60, 0, 1.75);
	grab(d);
	clear();
	bar_beside(d, b, 0, 0, 60); // that is where the bar is now
	rest(1);
	let_go();
	OK(count(SC_EV_JOIN) == 0 && c.nodes[d].host == -1);
	// Held by the bar of a group, or fixed: nothing.
	for (int i = 0; i < 2; i++) {
		scene(true);
		a = add_window("a");
		b = add_window("b");
		set_window(a, 45, 0, 1.75);
		set_window(b, -45, 0, 1.75);
		if (i == 0) {
			DO(sc_window_join(&c, b, a));
		} else {
			DO(sc_window_lock(&c, win, true));
		}
		grab(a);
		bar_beside(a, win, 0, 0, 60);
		rest(1);
		let_go();
		OK(count(SC_EV_JOIN) == 0 && c.nodes[win].host == -1);
	}
	// The one it was to join goes away.
	scene(true);
	a = add_window("a");
	set_window(a, 45, 0, 1.75);
	grab(a);
	bar_beside(a, win, 0, 0, 60);
	rest(1);
	OK(c.join_on);
	clear();
	DO(sc_node_remove(&c, win));
	OK(count(SC_EV_JOIN) == 1 && !event(SC_EV_JOIN, 0)->flag && event(SC_EV_JOIN, 0)->other == win);
	let_go();
	OK(c.nodes[a].host == -1);
	// One goes, and another one comes up right where this one is held: it has not been away from that one yet.
	scene(true);
	a = add_window("a");
	b = add_window("b");
	set_window(a, 45, 0, 1.75);
	set_window(b, -45, 0, 1.75);
	grab(a);
	carry(1, 0.01, 0.02, 0, 8);
	int its_bar = bar_of(b);
	DO(sc_node_remove(&c, its_bar));
	DO(sc_node_remove(&c, b));
	d = add_window("d");
	OK(bar_of(d) == its_bar);
	set_window(d, deg(atan2(-c.nodes[a].pose.p[0], -c.nodes[a].pose.p[2])), 0, 1.6);
	rest(1);
	OK(c.press.is_move && !c.join_on);
	let_go();
	OK(c.nodes[a].host == -1);
}

/*
 * Open, locked, being set up (6.8).
 */

static void
test_modes(void)
{
	// What there is: a row for every kind.
	static const struct {
		enum sc_kind kind;
		bool in[SC_MODES];
	} t[] = {{SC_LIBRARY, {true, false, false}}, {SC_CONTROL, {true, false, false}}, {SC_TASKS, {true, false, false}},
	         {SC_NOTES, {true, false, false}}, {SC_SPACES, {true, false, false}}, {SC_DOCK, {true, false, false}},
	         {SC_DIALOG, {true, false, false}}, {SC_POWER, {true, true, true}}, {SC_PIN, {true, true, false}},
	         {SC_SETUP, {false, false, true}}, {SC_TOAST, {true, false, true}}, {SC_VOLUME, {true, true, true}},
	         {SC_IMMERSION, {true, true, true}}, {SC_POPUP, {true, false, false}}, {SC_LESSON, {true, false, false}},
	         {SC_KEYBOARD, {true, false, false}}};
	for (int i = 0; i < COUNT(t); i++) {
		start(100);
		int n = add("n", t[i].kind, 300, 160), tip = add("tip", SC_TIP, 80, 32);
		region(n, "it", SC_R_BUTTON, 0, 0, 300, 160);
		frames(1);
		OK(c.mode == SC_MODE_OPEN);
		DO(sc_show(&c, n, -1));
		DO(sc_node_attach(&c, tip, n, 150, 160, SC_BELOW, 0));
		DO(sc_show(&c, tip, -1));
		OK(c.nodes[n].visible == t[i].in[SC_MODE_OPEN] && c.nodes[tip].visible == t[i].in[SC_MODE_OPEN]);
		for (int m = 1; m <= SC_MODES; m++) {
			bool was = c.nodes[n].visible, leaves = c.mode == SC_MODE_OPEN;
			clear();
			DO(sc_set_mode(&c, (enum sc_mode)(m % SC_MODES)));
			// Exclusive panels and the panel of the power button do not come back when it is open again, nor what could tell
			// somebody else a name.
			bool says = m == SC_MODE_SHUT && (t[i].kind == SC_TOAST || t[i].kind == SC_VOLUME || t[i].kind == SC_IMMERSION);
			bool closed = says || (leaves && (sc_kind_exclusive(t[i].kind) || t[i].kind == SC_POWER)), on = t[i].in[m % SC_MODES] && !closed;
			OK(c.mode == (enum sc_mode)(m % SC_MODES) && c.nodes[n].visible == on && c.nodes[n].wanted == !closed);
			OK(was == on || shown(n, on, SC_WHY_MODE));
			// A name goes with what it belongs to and does not come back with it.
			OK(c.nodes[tip].wanted == (!leaves && (on || !was)));
			OK(!was || c.nodes[tip].wanted || shown(tip, false, SC_WHY_MODE));
			DO(sc_show(&c, n, -1)); // asked for in this mode
			DO(sc_show(&c, tip, -1));
			OK(c.nodes[n].visible == t[i].in[m % SC_MODES] && c.nodes[tip].visible == c.nodes[n].visible);
		}
	}
	// A name that is hung on something out of sight goes, and does not come up with it.
	start(100);
	int panel = add("dock", SC_DOCK, 420, 148), power = add("power", SC_POWER, 560, 420), name = add("tip", SC_TIP, 80, 32);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_show(&c, panel, -1));
	DO(sc_show(&c, power, -1));
	DO(sc_node_attach(&c, name, power, 150, 148, SC_BELOW, 0));
	DO(sc_show(&c, name, -1));
	OK(c.nodes[name].visible && !c.nodes[panel].visible);
	clear();
	DO(sc_node_attach(&c, name, panel, 150, 148, SC_BELOW, 0));
	OK(shown(name, false, SC_WHY_ASKED));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.nodes[panel].visible && !c.nodes[name].visible);
	// A message says so when everybody may read it. Another one is there again when it is open.
	start(100);
	int n = add("n", SC_TOAST, 300, 60);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	for (int i = 0; i < 3; i++) {
		DO(sc_toast_always(&c, n, i % 2));
		DO(sc_show(&c, n, -1));
		OK(c.nodes[n].visible == (i % 2) && (i == 0 || shown(n, i % 2, SC_WHY_ASKED)));
	}
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.nodes[n].visible);
	DO(sc_toast_always(&c, -1, true));
	// There is no fourth one, and the one that it is in is no change.
	static const int none[] = {3, -1, SC_MODE_OPEN};
	for (int i = 0; i < COUNT(none); i++) {
		scene(true);
		look(win, 100, 100);
		clear();
		pinch(1, true);
		frames(1);
		DO(sc_set_mode(&c, (enum sc_mode)none[i]));
		OK(c.mode == SC_MODE_OPEN && c.press.active);
		pinch(1, false);
		frames(1);
		SAYS("down click");
	}
}

static void
test_locked(void)
{
	scene(true);
	int a = add_window("a"), b = add_window("b"), pin = add("pin", SC_PIN, 420, 508), menu = menu_on(bar, 150, 80, SC_BELOW);
	int popup = add("popup", SC_POPUP, 400, 88), dialog = add("dialog", SC_DIALOG, 480, 200);
	int toast = add("toast", SC_TOAST, 320, 48);
	region(pin, "key:1", SC_R_BUTTON, 32, 172, 108, 64);
	DO(sc_show(&c, toast, -1));
	DO(sc_window_place(&c, a, -1));
	set_window(a, 40, 0, 1.75);
	DO(sc_window_raise(&c, win, -1));
	menu_on(bar, 150, 80, SC_BELOW);
	DO(sc_show(&c, dialog, -1));
	DO(sc_room(&c, true, SC_BY_KEY));
	look(win, 100, 100);
	clear();
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	// Nothing of the desktop is left, not even the room view, and nothing has the focus.
	OK(!c.room && action(SC_ACT_ROOM_OFF, SC_BY_PROGRAM) == 1 && c.focus == -1 && c.hover_node == -1);
	OK(shown(toast, false, SC_WHY_MODE) && shown(menu, false, SC_WHY_MODE)); // they do not come back
	struct sc_draw d[SC_MAX_NODES];
	OK(sc_draw_list(&c, d, SC_MAX_NODES) == 0);
	DO(sc_show(&c, pin, -1));
	OK(c.nodes[pin].visible && sc_draw_list(&c, d, SC_MAX_NODES) == 1);
	look(win, 100, 100);
	OK(c.hover_node != win);
	click();
	OK(count(SC_EV_DOWN) == 0 && c.focus == -1);
	look_region(pin, "key:1");
	click();
	OK(event(SC_EV_CLICK, 0)->node == pin && event(SC_EV_CLICK, 0)->region == 0);
	// Windows and panels come and go meanwhile: nobody sees it.
	clear();
	DO(sc_window_place(&c, b, -1));
	DO(sc_window_raise(&c, a, -1));
	DO(sc_window_min(&c, win, true));
	DO(sc_show(&c, popup, -1));
	DO(sc_show(&c, library, -1));
	OK(sc_draw_list(&c, d, SC_MAX_NODES) == 1 && c.focus == -1 && count(SC_EV_FOCUS) == 0 && count(SC_EV_SHOWN) == 0);
	OK(!c.nodes[b].placed); // it gets its place when somebody is there to see it
	// Nothing opens when the last window goes, not even without a dock (3.4).
	DO(sc_hide(&c, library));
	DO(sc_hide(&c, dock));
	DO(sc_window_min(&c, a, true));
	DO(sc_window_min(&c, b, true));
	OK(!c.nodes[library].wanted);
	DO(sc_show(&c, dock, -1));
	DO(sc_window_raise(&c, b, -1));
	DO(sc_window_raise(&c, a, -1));
	// Open again, a little to the side: the windows are where they were, the panels of the head in front of it.
	struct sc_pose was = c.nodes[a].pose;
	head(0, 1.6, 0, 20, 0);
	frames(1);
	DO(sc_hide(&c, pin));
	clear();
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(shown(a, true, SC_WHY_MODE) && shown(b, true, SC_WHY_MODE) && shown(dock, true, SC_WHY_MODE) && !c.nodes[win].visible);
	OK(c.focus == a && !c.nodes[menu].visible && !c.nodes[library].visible && count(SC_EV_ACTION) == 0);
	NEAR3(c.nodes[a].pose.p, was.p, 0);
	STANDS(b, 20, 0, 1.75, 0);
	STANDS(popup, 20, 25.5, 1.2, 25.5);
	STANDS(dialog, 20, 0, 1.1, 0);
	// The user has gone somewhere else meanwhile: they come along, and it is no reset of the view.
	DO(sc_hide(&c, dialog));
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	head(1, 1.6, 0.5, 120, 0);
	frames(1);
	clear();
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	double want[3];
	taken_along(((const double[3]){0, 1.6, 0}), 120, in.head.p, was.p, want);
	NEAR3(c.nodes[a].pose.p, want, 1e-9);
	STANDS(dock, 120, -31, 1.765, -31);
	OK(count(SC_EV_ACTION) == 0 && c.nodes[a].visible);
	// It lies on a table a little to the side when windows come up, in this space and in another one, and when one is called: the
	// place that everything is arranged for stays, and so does the order in which they were used.
	scene(true);
	a = add_window("a");
	b = add_window("b");
	int there = add_window("there");
	DO(sc_window_place(&c, a, -1));
	set_window(a, 100, 0, 1.75);
	DO(sc_window_space(&c, there, 2));
	DO(sc_window_raise(&c, win, -1));
	struct sc_pose stood = c.nodes[win].pose, beside_it = c.nodes[a].pose;
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	head(1.4, 0.8, 0.4, 150, -30);
	frames(1);
	DO(sc_window_place(&c, there, -1));
	DO(sc_window_place(&c, b, win));
	DO(sc_window_raise(&c, a, -1));
	NEAR3(c.nodes[a].pose.p, beside_it.p, 0);
	head(0.1, 1.6, 0, 5, 0);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	NEAR3(c.nodes[win].pose.p, stood.p, 0);
	STANDS(a, 5, 0, 1.685, 0); // it had been called, and beside the user nobody would have seen it
	OK(c.focus == a && c.nodes[b].visible && !c.nodes[there].visible);
	NEAR(dist(c.nodes[b].pose.p, in.head.p), 0.45 + (dist(stood.p, in.head.p) - 0.45) * 0.95, 1e-9); // in front of the one it came from
	NEAR(c.stand[1].origin.p[0], 0, 0);
	OK(sc_in_view(&in.head, &c.nodes[a].pose)); // the one that was called, and stood where it is not seen (3.1)
	// Called, then minimised: it stays where it is. Another one called since, or minimised and then brought back: as above.
	for (int i = 0; i < 3; i++) {
		DO(sc_window_raise(&c, win, -1));
		set_window(a, 100, 0, 1.75);
		if (i == 2) {
			DO(sc_window_min(&c, a, true));
		}
		DO(sc_set_mode(&c, i == 1 ? SC_MODE_SETUP : SC_MODE_SHUT));
		DO(sc_window_raise(&c, a, -1));
		if (i == 0) {
			DO(sc_window_min(&c, a, true));
		} else if (i == 1) {
			DO(sc_window_raise(&c, win, -1));
		} else {
			DO(sc_set_mode(&c, SC_MODE_SETUP)); // it was locked in the middle of that
		}
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		OK(c.focus == (i == 2 ? a : win) && c.nodes[a].visible == (i > 0) && !c.nodes[a].called);
		OK(sc_in_view(&in.head, &c.nodes[a].pose) == (i > 0));
	}
	head(0.1, 1.6, 0, 60, 0);
	frames(1);
	DO(sc_space(&c, 2));
	OK(c.nodes[there].visible && c.focus == there);
	// The head is seen for the first time while it is locked, or the space has not been seen before.
	for (int i = 0; i < 2; i++) {
		start(100);
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		if (i) {
			frames(1);
			DO(sc_space(&c, 3));
		}
		add_panels(true);
		DO(sc_window_place(&c, win, -1));
		head(1.4, 0.8, 0.4, 150, -30);
		frames(2);
		OK(!c.nodes[win].placed && !c.stand[i ? 3 : 1].known);
		head(0.1, 1.6, 0, 5, 0);
		frames(1);
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		STANDS(win, 5, 0, 1.75, 0);
		OK(c.nodes[win].visible && c.focus == win);
		NEAR3(c.stand[i ? 3 : 1].origin.p, in.head.p, 0);
	}
	// What is held is let go, and the panel of the power button does not stay from before.
	scene(true);
	int power = add("power", SC_POWER, 306, 160);
	grab(win);
	carry(1, 0.05, 0, 0, 10);
	clear();
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	SAYS("move(end) up");
	let_go();
	DO(sc_show(&c, power, -1));
	OK(c.nodes[power].visible); // but it can be asked for
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.nodes[power].visible);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	OK(!c.nodes[power].visible);
	// A panel that has been asked for while it was locked comes up in front of the user.
	DO(sc_show(&c, library, -1));
	head(0, 1.6, 0, 100, 0);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.nodes[library].visible);
	STANDS(library, 100, -2, 1.5, 0);
	// Before anybody has been seen.
	start(100);
	add_panels(true);
	in.head_valid = false;
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_place(&c, win, -1));
	DO(sc_show(&c, dock, -1));
	frames(1);
	in.head_valid = true;
	frames(1);
	OK(!c.nodes[win].visible && !c.nodes[dock].visible && c.focus == -1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	STANDS(win, 0, 0, 1.75, 0);
	OK(c.nodes[win].visible && c.nodes[dock].visible && c.focus == win);
}

// 6.4: a session that begins with the lock or with the first use, or psl-shell has started again meanwhile. The headset lies on a
// table: nothing is arranged for that. When it is open the user has the dock and the surroundings in front.
static void
test_on_a_table(void)
{
	static const struct {
		double x, y, z, yaw, pitch;
	} table[] = {{0.2, 1.2, -0.2, 20, 85}, {0.2, 1.2, -0.2, -35, -85}, {0.1, 1.2, 0.1, 100, 0}, {2, 0.8, 1, 150, 0}};
	for (int i = 0; i < 6 * COUNT(table); i++) {
		int k = i / 6, seen = i % 3; // when there is a head: after all of it, before the dock, before psl-shell
		start(100);
		c.cfg.mr = true;
		head(table[k].x, table[k].y, table[k].z, table[k].yaw, table[k].pitch);
		frames(seen == 2 ? 2 : 0);
		DO(sc_set_mode(&c, i % 6 < 3 ? SC_MODE_SHUT : SC_MODE_SETUP));
		DO(sc_space_name(&c, 1));
		DO(sc_set_scenery(&c, true));
		DO(sc_set_immersion(&c, 0.6));
		frames(seen == 1 ? 2 : 0);
		add_panels(true);
		DO(sc_show(&c, dock, -1));
		frames(2);
		head(0, 1.6, 0, 0, 0);
		rest(1);
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		OK(c.nodes[dock].visible);
		STANDS(dock, 0, -31, 1.765, -31);
		// Surroundings that are in front of the user when it opens do not jump. During the first use there are none.
		NEAR(c.front, i % 6 < 3 && fabs(table[k].yaw) <= 40 ? table[k].yaw : 0, 1e-9);
		NEAR3(c.circle, in.head.p, 0);
		NEAR3(c.stand[1].origin.p, in.head.p, 0);
	}
	// What is known of the last run counts for the surroundings, as always (8.9).
	start(100);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_set_scenery(&c, true));
	DO(sc_set_immersion(&c, 0.6));
	DO(sc_set_stand(&c, 1, ((const double[3]){0, 1.6, 0}), 0, 70, NULL));
	add_panels(false);
	DO(sc_show(&c, dock, -1));
	head(0.3, 0.8, -0.2, 20, 85);
	frames(2);
	head(0, 1.6, 0, 0, 0);
	rest(1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	STANDS(dock, 0, -31, 1.765, -31);
	NEAR(c.front, 70, 1e-9);
}

// 3.1: what has come up or was called while it was locked is arranged when it is open again, for where the user is then.
static void
test_unlocked(void)
{
	// The first window, opened from the dock or from a panel that is closed by now. The user has turned round meanwhile.
	for (int i = 0; i < 3; i++) {
		scene(false);
		int a = add_window("a");
		if (i == 1) {
			DO(sc_show(&c, library, dock));
		}
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		DO(sc_window_place(&c, a, i == 0 ? dock : i == 1 ? library : -1));
		head(0, 1.6, 0, 100, 0);
		frames(2);
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		STANDS(dock, 100, -31, 1.765, -31);
		STANDS(a, 100, i ? 0 : -1, 1.75, 0);
		OK(c.focus == a);
	}
	// Three of them: each later one is in front of those before it, whichever has the lower place in the table.
	for (int i = 0; i < 6; i++) {
		scene(false);
		const int three[3] = {add_window("a"), add_window("b"), add_window("c")}, first = i % 3, second = (first + 1 + i / 3) % 3;
		const int all[3] = {three[first], three[second], three[3 - first - second]};
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		for (int k = 0; k < 3; k++) {
			DO(sc_window_place(&c, all[k], -1));
		}
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		STANDS(all[0], 0, 0, 1.75, 0);
		STANDS(all[1], 0, 0, 1.685, 0);
		STANDS(all[2], 0, 0, 1.62325, 0);
		OK(c.focus == all[2]);
	}
	// Called from behind another one, from where the user does not look, or minimised.
	for (int i = 0; i < 4; i++) {
		scene(true);
		int a = add_window("a");
		set_window(a, i == 1 ? 100 : 0, 0, 1.75);
		set_window(win, 0, 0, 1.2);
		DO(sc_window_min(&c, a, i == 2));
		DO(sc_window_raise(&c, win, -1));
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		struct sc_pose stood = c.nodes[a].pose;
		if (i == 3) { // taken off: from the table nobody sees where it stands
			head(1.4, 0.8, 0.4, 150, -30);
			frames(1);
		}
		DO(sc_window_raise(&c, a, dock));
		NEAR3(c.nodes[a].pose.p, stood.p, 0);
		head(0, 1.6, 0, 0, 0);
		frames(1);
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		STANDS(a, 0, 0, 1.2, 0);
		STANDS(win, 0, 0, 1.75, 0);
		OK(c.focus == a);
		// That was once: nothing comes the next time.
		DO(sc_window_raise(&c, win, -1));
		stood = c.nodes[a].pose;
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		NEAR3(c.nodes[a].pose.p, stood.p, 0);
		OK(c.focus == win);
	}
	// Another space is chosen while it lies on a table. The user left the first one when it was locked, sitting there.
	scene(true);
	head(0.7, 1.6, 0, 0, 0);
	frames(1);
	struct sc_pose stood = c.nodes[win].pose;
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	head(2.7, 0.8, 0, 0, 0);
	frames(1);
	DO(sc_space(&c, 2));
	head(0.7, 1.6, 0, 0, 0);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	DO(sc_space(&c, 1));
	NEAR3(c.nodes[win].pose.p, stood.p, 0);
	// Called while it was locked, and once more from another space: it is in front when the user comes to it.
	scene(true);
	int a = add_window("a");
	set_window(a, 100, 0, 1.75);
	DO(sc_window_raise(&c, win, -1));
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_raise(&c, a, -1));
	DO(sc_space(&c, 2));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	DO(sc_window_raise(&c, a, -1));
	DO(sc_space(&c, 1));
	STANDS(a, 0, 0, 1.685, 0);
	OK(c.focus == a);
	// One is called while it is locked, and later, while the user is in another space, a second one comes up there or is called. That is
	// the last one: it has the focus, and it is in front when the user comes, from wherever that is.
	for (int i = 0; i < 4; i++) {
		scene(true);
		int b = add_window("b");
		if (i >= 2) {
			set_window(b, i == 2 ? 0 : 70, 0, 1.2); // hidden by nothing, or where the user does not look
		}
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		DO(sc_window_raise(&c, win, -1));
		DO(sc_space(&c, 2));
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		if (i < 2) {
			DO(sc_window_place(&c, b, -1));
		} else {
			DO(sc_window_raise(&c, b, -1));
		}
		if (i == 1 || i == 3) {
			head(2, 1.6, 0.5, 120, 0);
			frames(1);
		}
		DO(sc_space(&c, 1));
		OK(c.focus == b);
		STANDS(win, i == 1 || i == 3 ? 120 : 0, 0, 1.75, 0);
		STANDS(b, i == 1 || i == 3 ? 120 : 0, 0, i == 2 ? 1.2 : 1.685, 0);
	}
	// One of two that stand together was called while it was locked; the user has the other one come near. With that it is over:
	// what is put in front of it afterwards stays there when the headset is taken off and on again.
	scene(true);
	int b = add_window("b"), front = add_window("f"), last = add_window("l");
	set_window(b, 40, 0, 1.75);
	DO(sc_window_join(&c, b, win));
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_raise(&c, b, -1));
	DO(sc_space(&c, 2));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	DO(sc_window_space(&c, win, 2));
	DO(sc_window_space(&c, front, 2));
	DO(sc_window_space(&c, last, 2));
	double yaw = deg(atan2(-c.nodes[b].pose.p[0], -c.nodes[b].pose.p[2]));
	set_window(front, yaw, 0, 1.2);
	set_window(last, -yaw, 0, 1);
	stood = c.nodes[b].pose;
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	NEAR3(c.nodes[b].pose.p, stood.p, 0);
	OK(c.focus == last);
	// One is called while it is locked, and minimised again. Nothing has come then: what has the focus stays behind the one that was
	// put in front of it.
	set_window(last, 20, 0, 1);
	set_window(front, 20, 0, 0.8);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_raise(&c, win, -1));
	DO(sc_window_min(&c, win, true));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.focus == last && !c.nodes[win].visible);
	STANDS(front, 20, 0, 0.8, 0);
	STANDS(last, 20, 0, 1, 0);
	// One comes up while it is locked, and after that one that was there before is called while another space is chosen: that is the last.
	scene(true);
	int late = add_window("late");
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_place(&c, late, -1));
	DO(sc_space(&c, 2));
	DO(sc_window_raise(&c, win, -1));
	DO(sc_space(&c, 1));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.focus == win);
	STANDS(win, 0, 0, 1.685, 0);
	STANDS(late, 0, 0, 1.75, 0);
	// The last one is fixed: it stays, and what hides it goes behind it, unless that is fixed as well.
	for (int i = 0; i < 2; i++) {
		scene(true);
		int before = add_window("before");
		late = add_window("late");
		set_window(win, 0, 0, 2.5);
		set_window(before, i ? 0 : 60, 0, 1.5);
		DO(sc_window_lock(&c, win, true));
		DO(sc_window_lock(&c, before, true));
		DO(sc_set_mode(&c, SC_MODE_SHUT));
		DO(sc_window_place(&c, late, -1));
		DO(sc_space(&c, 2));
		DO(sc_window_raise(&c, win, -1));
		DO(sc_space(&c, 1));
		DO(sc_set_mode(&c, SC_MODE_OPEN));
		OK(c.focus == win);
		STANDS(win, 0, 0, i ? 0.45 + 1.05 * 0.95 : 2.5, 0);
		STANDS(before, i ? 0 : 60, 0, 1.5, 0);
		STANDS(late, 0, 0, 0.45 + 2.05 / 0.95, 0);
	}
	// The same with one of two that do not stand around the user, who looks at the other one and does not see it. When it comes to the
	// front both turn round the user, and out of sight. That is not where they are left.
	scene(true);
	int side = add_window("side"), over = add_window("over");
	late = add_window("late");
	head(0.72, 1.6, 0.9, 38.4, 0);
	frames(1);
	set_window(win, 38.4, 0, 1.75);
	set_window(side, 80, 0, 1.75);
	DO(sc_window_join(&c, side, win));
	head(0, 1.6, 0, 0, 0);
	frames(1);
	set_window(over, deg(atan2(-c.nodes[side].pose.p[0], -c.nodes[side].pose.p[2])), 0, 1);
	OK(sc_in_view(&c.head, &c.nodes[win].pose) && !sc_in_view(&c.head, &c.nodes[side].pose));
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	DO(sc_window_place(&c, late, -1));
	DO(sc_space(&c, 2));
	DO(sc_window_raise(&c, side, -1));
	DO(sc_space(&c, 1));
	head(3, 1.6, 1, 0, 0);
	frames(1);
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	OK(c.focus == side && (sc_in_view(&c.head, &c.nodes[side].pose) || sc_in_view(&c.head, &c.nodes[win].pose)));
}

// 3.7: the keys of the lock screen are close to the hand. The card of a lesson is above everything that it is about.
static void
test_headed_new(void)
{
	static const double t[][3] = {{0, -10, 25.5}, {12, 2, 37.5}, {-15, -25, 10.5}, {19.9, 9.9, 45.4}, {70, 60, 80}, {-60, -70, -34.5}};
	for (int i = 0; i < COUNT(t); i++) {
		scene(false);
		int pin = add("pin", SC_PIN, 420, 508), lesson = add("lesson", SC_LESSON, 480, 128), setup = add("setup", SC_SETUP, 640, 420);
		head(0.1, 1.5, 0.2, 33, t[i][0]);
		frames(1);
		DO(sc_show(&c, pin, -1));
		DO(sc_show(&c, lesson, -1));
		DO(sc_show(&c, setup, -1));
		STANDS(pin, 33, t[i][1], 0.45, t[i][1]); // it faces the user fully
		STANDS(lesson, 33, t[i][2], 1.2, t[i][2] < -10 || t[i][2] > 14 ? t[i][2] : 0);
		STANDS(setup, 33, t[i][0], 1.2, t[i][0] < -10 || t[i][0] > 14 ? t[i][0] : 0);
		NEAR(c.nodes[pin].mpdp, law(0.45, 0.839), 1e-12);
	}
	// Whoever points with the head has to raise it to them: they stay until it is there, and during the click.
	static const enum sc_kind raised_to[] = {SC_POPUP, SC_LESSON};
	for (int i = 0; i < 4; i++) {
		scene(false);
		in.gaze_valid = i % 2;
		c.cfg.pointing = i % 2 ? SC_POINT_HEAD : SC_POINT_EYES;
		rest(1);
		int card = add("card", raised_to[i / 2], 480, 128);
		region(card, "it", SC_R_BUTTON, 20, 20, 440, 88);
		DO(sc_show(&c, card, -1));
		STANDS(card, 0, 14, 1.2, 0);
		for (int k = 0; k <= 14; k++) {
			faces_to(0, k);
			rest(0.4);
		}
		clear();
		OK(c.hover_node == card);
		click();
		OK(event(SC_EV_CLICK, 0)->node == card);
		STANDS(card, 0, 14, 1.2, 0);
		faces_to(0, 35);
		rest(1);
		STANDS(card, 0, 49, 1.2, 49);
	}
	// The keys take the place of everything else, and home closes them, as long as it is not locked.
	scene(true);
	int pin = add("pin", SC_PIN, 420, 508);
	region(pin, "key:1", SC_R_BUTTON, 32, 172, 108, 64);
	DO(sc_show(&c, pin, -1));
	look(win, 1200, 100);
	OK(c.hover_node == -1);
	look_region(pin, "key:1");
	OK(c.hover_node == pin);
	clear();
	DO(sc_home(&c, SC_BY_KEY));
	OK(shown(pin, false, SC_WHY_HOME) && c.nodes[library].visible);
}

static void
test_mode_keys(void)
{
	// Locked. Pressed once: what is lit. Held, once the function key, with the volume: nothing. Twice: the room.
	scene(true);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	clear();
	tap(SC_KEY_CROWN, 1);
	rest(0.25);
	OK(nev == 0); // it may become two
	rest(0.1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_CHOOSE, SC_BY_KEY) == 1);
	clear();
	key(SC_KEY_CROWN, true);
	rest(1);
	key(SC_KEY_CROWN, false);
	rest(1);
	tap(SC_KEY_FUNCTION, 1);
	rest(1);
	DO(sc_home(&c, SC_BY_PALM));
	DO(sc_recenter(&c, SC_BY_PROGRAM));
	OK(nev == 0 && !c.nodes[library].wanted);
	key(SC_KEY_FUNCTION, true);
	tap(SC_KEY_VOLUME_UP, 1);
	key(SC_KEY_FUNCTION, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_VOLUME_UP, SC_BY_KEY) == 1);
	clear();
	tap(SC_KEY_CROWN, 2);
	rest(1);
	OK(c.room && action(SC_ACT_ROOM_ON, SC_BY_KEY) == 1);
	tap(SC_KEY_CROWN, 1);
	rest(1);
	OK(!c.room && action(SC_ACT_ROOM_OFF, SC_BY_KEY) == 1 && count(SC_EV_ACTION) == 2);
	DO(sc_room(&c, true, SC_BY_PROGRAM));
	DO(sc_home(&c, SC_BY_PROGRAM)); // only out of the room (6.1)
	OK(!c.room && action(SC_ACT_HOME, SC_BY_PROGRAM) == 0 && !c.nodes[library].wanted);
	tap(SC_KEY_FUNCTION, 4);
	rest(1);
	OK(action(SC_ACT_POINTING, SC_BY_KEY) == 1);
	DO(sc_crown_turn(&c, 0.25, now));
	NEAR(c.immersion, 0.25, 1e-12);
	OK(count(SC_EV_IMMERSION) > 0);
	// Being set up: a turn goes from one button to the next, and a press takes it, at once.
	DO(sc_set_mode(&c, SC_MODE_SETUP));
	clear();
	key(SC_KEY_CROWN, true);
	rest(0.1);
	OK(nev == 0);
	key(SC_KEY_CROWN, false);
	OK(action(SC_ACT_CHOOSE, SC_BY_KEY) == 1);
	rest(0.1);
	tap(SC_KEY_CROWN, 1);
	OK(action(SC_ACT_CHOOSE, SC_BY_KEY) == 2);
	rest(1);
	OK(count(SC_EV_ACTION) == 2 && !c.room);
	key(SC_KEY_CROWN, true); // held: nothing
	rest(1);
	key(SC_KEY_CROWN, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 2);
	clear();
	static const struct {
		double turn;
		int next, previous;
	} t[] = {{0.03, 0, 0}, {0.03, 1, 0}, {0.03, 0, 0}, {0.01, 1, 0}, {-0.04, 0, 0}, {-0.01, 0, 1}, {0.16, 3, 0}, {-0.11, 0, 2}};
	for (int i = 0; i < COUNT(t); i++) { // the sum is 0.03 0.06 0.09 0.10 0.06 0.05 0.21 0.10
		DO(sc_crown_turn(&c, t[i].turn, now));
		OK(action(SC_ACT_NEXT, SC_BY_KEY) == t[i].next && action(SC_ACT_PREVIOUS, SC_BY_KEY) == t[i].previous);
		OK(count(SC_EV_IMMERSION) == 0 && count(SC_EV_ACTION) == t[i].next + t[i].previous);
		clear();
	}
	NEAR(c.immersion, 0.25, 0);
	DO(sc_crown_turn(&c, 0.04, now));
	DO(sc_set_mode(&c, SC_MODE_OPEN));
	DO(sc_set_mode(&c, SC_MODE_SETUP));
	clear();
	DO(sc_crown_turn(&c, 0.04, now)); // it begins anew
	OK(count(SC_EV_ACTION) == 0);
	DO(sc_crown_turn(&c, -0.04, now));
	// The function key does nothing by itself, and with the volume it is only the volume. Four times: the pointing.
	tap(SC_KEY_FUNCTION, 1);
	rest(1);
	key(SC_KEY_FUNCTION, true);
	tap(SC_KEY_VOLUME_UP, 1);
	key(SC_KEY_FUNCTION, false);
	rest(1);
	OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_VOLUME_UP, SC_BY_KEY) == 1);
	tap(SC_KEY_FUNCTION, 4);
	rest(1);
	OK(count(SC_EV_ACTION) == 2 && action(SC_ACT_POINTING, SC_BY_KEY) == 1);
	clear();
	// Turned while it is pressed: that was no press.
	key(SC_KEY_CROWN, true);
	DO(sc_crown_turn(&c, 0.06, now));
	key(SC_KEY_CROWN, false);
	OK(action(SC_ACT_CHOOSE, SC_BY_KEY) == 0);
	DO(sc_room(&c, true, SC_BY_PROGRAM));
	OK(!c.room);
	// A key that is down when the mode changes means nothing in the new one.
	for (int i = 0; i < 2; i++) {
		DO(sc_set_mode(&c, i ? SC_MODE_SETUP : SC_MODE_SHUT));
		key(SC_KEY_CROWN, true);
		DO(sc_set_mode(&c, i ? SC_MODE_OPEN : SC_MODE_SETUP));
		clear();
		key(SC_KEY_CROWN, false);
		rest(1);
		OK(count(SC_EV_ACTION) == 0);
	}
	// Nor what has been pressed just before.
	tap(SC_KEY_CROWN, 1);
	DO(sc_set_mode(&c, SC_MODE_SHUT));
	clear();
	tap(SC_KEY_CROWN, 1);
	rest(1);
	OK(!c.room && count(SC_EV_ACTION) == 1 && action(SC_ACT_CHOOSE, SC_BY_KEY) == 1);
	// The room is not looked at any longer when the first use begins: it is all there is.
	tap(SC_KEY_CROWN, 2);
	rest(1);
	OK(c.room);
	DO(sc_set_mode(&c, SC_MODE_SETUP));
	OK(!c.room);
	// A hand that has closed on something that is there in both modes does nothing more, either.
	static const enum sc_mode change[][2] = {{SC_MODE_SHUT, SC_MODE_OPEN}, {SC_MODE_SHUT, SC_MODE_SETUP},
	                                         {SC_MODE_SETUP, SC_MODE_OPEN}, {SC_MODE_SETUP, SC_MODE_SHUT}};
	for (int i = 0; i < COUNT(change); i++) {
		scene(true);
		int power = add("power", SC_POWER, 306, 160);
		region(power, "it", SC_R_BUTTON, 0, 0, 306, 160);
		DO(sc_set_mode(&c, change[i][0]));
		DO(sc_show(&c, power, -1));
		look_region(power, "it");
		clear();
		pinch(1, true);
		frames(3);
		DO(sc_set_mode(&c, change[i][1]));
		SAYS("down up");
		pinch(1, false);
		rest(1);
		SAYS("down up");
		OK(c.nodes[power].visible);
	}
	// And there is no palm button.
	double button[3], to[3];
	for (int i = 0; i < 3; i++) {
		scene(true);
		int palm = add("palm", SC_PALM, 96, 72);
		DO(sc_set_mode(&c, (enum sc_mode)i));
		raise_palm(0, 0.4, 0, 0, button, to);
		look_at(to);
		rest(1.5);
		OK(c.nodes[palm].visible == (i == 0));
		if (i > 0) { // and none that cannot be seen
			clear();
			for (int k = 0; k < 2; k++) {
				pinch(0, true);
				rest(k ? 1 : 0.1);
				pinch(0, false);
				rest(0.5);
			}
			OK(nev == 0);
		}
		DO(sc_set_mode(&c, i == 0 ? SC_MODE_SHUT : SC_MODE_OPEN));
		OK(!c.nodes[palm].visible);
	}
}

/*
 * Eyes that look a little beside what they are on (4.6).
 */

static void
test_eyes_corrected(void)
{
	static const double p[][6] = {{0}, {3, 0, 0, -2, 0, 0}, {-1, 0.1, 0, 2, 0, -0.05}, {0.5, -0.05, 0.02, -1, 0.03, 0.1}};
	for (int i = 0; i < COUNT(p); i++) {
		for (int k = 0; k < 6; k++) {
			start(5);
			memcpy(c.cfg.eyes, p[i], sizeof(c.cfg.eyes));
			double yaw = 12 - 7 * k, pitch = -9 + 4 * k, ahead[3];
			head(0.2, 1.5, 0.1, 40 * k, k % 2 ? 25 : -15);
			direction(yaw, pitch, ahead);
			rotate(in.head.q, ahead, ahead);
			for (int j = 0; j < 3; j++) {
				eyes_at[j] = in.head.p[j] + 2 * ahead[j];
			}
			look_at(eyes_at);
			direction(yaw + p[i][0] + p[i][1] * yaw + p[i][2] * pitch, pitch + p[i][3] + p[i][4] * yaw + p[i][5] * pitch, ahead);
			rotate(in.head.q, ahead, ahead);
			NEAR3(c.gaze_d, ahead, 1e-9);
			OK(c.pointer == SC_BY_EYES);
		}
	}
	// It is only about the eyes.
	scene(true);
	c.cfg.eyes[0] = 10;
	c.cfg.pointing = SC_POINT_HEAD;
	faces_to(5, 0);
	double ahead[3];
	direction(5, 0, ahead);
	NEAR3(c.ray_d, ahead, 1e-9);
	// What a click into a window means goes by the corrected ray as well (4.2).
	scene(true);
	c.cfg.eyes[0] = 2;
	c.cfg.eyes[3] = -1;
	look_to(3, 4);
	click();
	double x = 640 - 1.75 * tan(rad(5)) / law(1.75, 0.839), y = 400 - 1.75 * tan(rad(3)) / cos(rad(5)) / law(1.75, 0.839);
	OK(event(SC_EV_CLICK, 0)->node == win);
	NEAR(event(SC_EV_CLICK, 0)->x, x, 1e-6);
	NEAR(event(SC_EV_CLICK, 0)->y, y, 1e-6);
}

static const double dots[SC_DOTS][2] = {{380, 280}, {95, 92}, {665, 92}, {665, 468}, {95, 468}};
static int plate;

// The panel with the five points (9.13), in the middle of what the user sees.
static void
measure(void)
{
	scene(true);
	plate = add("setup", SC_SETUP, 760, 560);
	region(plate, "back", SC_R_BUTTON, 32, 32, 56, 56);
	DO(sc_set_mode(&c, SC_MODE_SETUP));
	DO(sc_show(&c, plate, -1));
	DO(sc_dots_begin(&c));
	clear();
}

// The eyes look at a point of the plate, and what is seen of them is off by these angles, in the frame of the head.
static void
look_off(int k, double yaw, double pitch)
{
	const double back[4] = {-in.head.q[0], -in.head.q[1], -in.head.q[2], in.head.q[3]};
	double v[3], d = 0;
	point(plate, dots[k][0], dots[k][1], v);
	for (int i = 0; i < 3; i++) {
		v[i] -= in.head.p[i] + eyes_off[i];
		d += v[i] * v[i];
	}
	rotate(back, v, v);
	direction(deg(atan2(-v[0], -v[2])) + yaw, deg(asin(v[1] / sqrt(d))) + pitch, v);
	rotate(in.head.q, v, v);
	eyes_rest = true;
	for (int i = 0; i < 3; i++) {
		eyes_at[i] = in.head.p[i] + eyes_off[i] + v[i];
	}
}

static bool
measured(enum sc_dot want) // the only thing that has been said since the last clear()
{
	bool yes = nev == 1 && ev[0].type == SC_EV_DOT && ev[0].dot == want && ev[0].node == -1 && ev[0].region == -1;
	clear();
	return yes;
}

static void
test_dots(void)
{
	// Where they are: 13.5 degrees to the side, 9 up and down.
	double p[6], worst;
	int which;
	measure();
	double at[3];
	point(plate, dots[1][0], dots[1][1], at);
	NEAR(deg(atan2(-at[0], -at[2])), 13.5, 0.01);
	NEAR(deg(atan2(at[1] - 1.6, -at[2])), 9, 0.01);
	// Everything is off by the same angles. What the eyes were corrected by before makes no difference, and it counts from where
	// they look.
	for (int i = 0; i < 2; i++) {
		measure();
		if (i) {
			memcpy(c.cfg.eyes, ((const double[6]){6, 0.1, 0, -5, 0, -0.1}), sizeof(c.cfg.eyes));
			memcpy(eyes_off, ((const double[3]){0.03, -0.02, -0.01}), sizeof(eyes_off));
		}
		head(0, 1.6, 0, i ? 4 : 0, i ? -3 : 0);
		frames(1);
		OK(!sc_dots_fit(&c, p, &worst, &which));
		for (int k = 0; k < SC_DOTS; k++) {
			DO(sc_dot(&c, k, plate, dots[k][0], dots[k][1]));
			look_off(k, 3, -2);
			rest(0.5);
			OK(nev == 0 && c.hover_node == -1 && c.pointer == SC_BY_NONE); // nothing lights up
			click();
			OK(measured(SC_DOT_OK));
			click(); // it has been measured
			OK(nev == 0);
			OK(sc_dots_fit(&c, p, &worst, &which) == (k == SC_DOTS - 1));
		}
		const double want[6] = {-3, 0, 0, 2, 0, 0};
		for (int k = 0; k < 6; k++) {
			NEAR(p[k], want[k], 1e-9);
		}
		NEAR(worst, 0, 1e-9);
		// With it the direction is that of the point.
		memcpy(c.cfg.eyes, p, sizeof(p));
		DO(sc_dots_end(&c));
		OK(!c.measuring);
		look_off(1, 3, -2);
		blink();
		rest(0.5);
		point(plate, dots[1][0], dots[1][1], at);
		for (int k = 0; k < 3; k++) {
			at[k] -= in.gaze_o[k];
		}
		double l = sqrt(at[0] * at[0] + at[1] * at[1] + at[2] * at[2]);
		NEAR(c.gaze_d[0], at[0] / l, 1e-9);
		NEAR(c.gaze_d[1], at[1] / l, 1e-9);
	}
	memset(eyes_off, 0, sizeof(eyes_off));
	// The slopes are kept small: the sum of the squares of the angles and 10 more is what they are divided by.
	measure();
	for (int k = 0; k < SC_DOTS; k++) {
		double sx = k == 0 ? 0 : k == 1 || k == 4 ? 1 : -1, sy = k == 0 ? 0 : k <= 2 ? 1 : -1;
		DO(sc_dot(&c, k, plate, dots[k][0], dots[k][1]));
		look_off(k, 1.5 * sx, 0.8 * sy);
		rest(0.5);
		click();
	}
	OK(sc_dots_fit(&c, p, &worst, &which));
	double yaw = 13.5 + 1.5, pitch = deg(atan(tan(rad(9)) * cos(rad(13.5)))) + 0.8; // where the corners are seen
	const double slope[6] = {0, -1.5 * 4 * yaw / (4 * yaw * yaw + 10), 0, 0, 0, -0.8 * 4 * pitch / (4 * pitch * pitch + 10)};
	for (int k = 0; k < 6; k++) {
		NEAR(p[k], slope[k], 1e-4);
	}
	// It grows towards the edge as well: the slopes give in a little, so what is left is small, but not nothing.
	measure();
	for (int k = 0; k < SC_DOTS; k++) {
		double sx = k == 0 ? 0 : k == 1 || k == 4 ? 1 : -1, sy = k == 0 ? 0 : k <= 2 ? 1 : -1;
		DO(sc_dot(&c, k, plate, dots[k][0], dots[k][1]));
		look_off(k, 2 + 1.5 * sx, 1 + 0.8 * sy);
		rest(0.5);
		click();
	}
	OK(sc_dots_fit(&c, p, &worst, &which) && worst < 0.5);
	NEAR(p[0], -2, 0.4);
	NEAR(p[3], -1, 0.3);
	OK(p[1] < -0.05 && p[1] > -0.15 && p[5] < -0.03 && p[5] > -0.15 && fabs(p[2]) < 0.02 && fabs(p[4]) < 0.02);
	// Four go together, and the fifth does not: only that one is measured again. How far it is off may be told from the others,
	// whichever it is. (With all five, a corner would show less than a third of it.)
	for (int bad = 0; bad < SC_DOTS; bad++) {
		for (int i = 0; i < 2; i++) {
			double by = i ? 3.2 : 2.8;
			measure();
			for (int k = 0; k < SC_DOTS; k++) {
				DO(sc_dot(&c, k, plate, dots[k][0], dots[k][1]));
				look_off(k, k == bad ? 1 + by * 0.8 : 1, k == bad ? by * 0.6 : 0);
				rest(0.5);
				click();
				OK(measured(SC_DOT_OK));
			}
			OK(sc_dots_fit(&c, p, &worst, &which) == !i && which == (i ? bad : -1));
			NEAR(worst, by, 0.06);
			if (i) {
				DO(sc_dot(&c, bad, plate, dots[bad][0], dots[bad][1]));
				OK(!sc_dots_fit(&c, p, &worst, &which) && which == -1); // what it was before does not count any more
				look_off(bad, 1, 0);
				rest(0.5);
				click();
				OK(measured(SC_DOT_OK) && sc_dots_fit(&c, p, &worst, &which) && which == -1);
				NEAR(p[0], -1, 1e-6);
			}
		}
	}
	// All of them go together, and are far from what eyes can do. Off to the side: everywhere, more on one side, more at the top;
	// and the same up and down. Each time one of the six numbers is too large.
	static const double far[][6] = {{13, -1.9, 0, 0, 0, 0}, {0, 8, 0, 0, 0, 0}, {0, 0, 4, 0, 0, 0},
	                                {0, 0, 0, 13, 0, -1.3}, {0, 0, 0, 0, 5.2, 0}, {0, 0, 0, 0, 0, 5}};
	for (int i = 0; i < COUNT(far); i++) {
		measure();
		for (int k = 0; k < SC_DOTS; k++) {
			double sx = k == 0 ? 0 : k == 1 || k == 4 ? 1 : -1, sy = k == 0 ? 0 : k <= 2 ? 1 : -1;
			DO(sc_dot(&c, k, plate, dots[k][0], dots[k][1]));
			look_off(k, far[i][0] + far[i][1] * sx + far[i][2] * sy, far[i][3] + far[i][4] * sx + far[i][5] * sy);
			rest(0.5);
			click();
			OK(measured(SC_DOT_OK));
		}
		OK(!sc_dots_fit(&c, p, &worst, &which) && which == -1 && worst < 3);
	}
	// It begins anew: nothing counts that has been measured before.
	measure();
	for (int k = 0; k < SC_DOTS; k++) {
		DO(sc_dot(&c, k, plate, dots[k][0], dots[k][1]));
		look_off(k, 1, 0);
		rest(0.5);
		click();
	}
	OK(sc_dots_fit(&c, p, &worst, &which));
	DO(sc_dots_begin(&c));
	OK(!sc_dots_fit(&c, p, &worst, &which));
	DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
	DO(sc_dots_begin(&c));
	OK(c.measuring && c.dot_node == -1 && !c.dot_waits);
}

static void
finger_at_back(void) // the button of the plate
{
	for (int k = 0; k < 6; k++) {
		tip_at(1, plate, 60, 60, k < 3 ? 0.03 - 0.015 * k : -0.015 + 0.015 * (k - 1));
		frames(3);
	}
}

// 4.6: what is wrong is said, and the same point is measured once more.
static void
test_dots_refused(void)
{
	for (int i = 0; i < 9; i++) {
		measure();
		DO(sc_dot(&c, 2, plate, dots[2][0], dots[2][1]));
		look_off(2, 1, 1);
		rest(0.5);
		enum sc_dot want = SC_DOT_OK;
		double t0;
		switch (i) {
		case 0: // not seen at all
			in.gaze_valid = false;
			rest(0.4);
			want = SC_DOT_LOST;
			break;
		case 1: // for less than half of the time
			t0 = now;
			in.gaze_valid = false;
			frame_at(t0 + 0.05);
			rest(0.2);
			in.gaze_valid = true;
			rest(0.18);
			want = SC_DOT_LOST;
			break;
		case 2: // a wink
			in.gaze_valid = false;
			rest(0.1);
			in.gaze_valid = true;
			rest(0.2);
			break;
		case 3: // somewhere else
			look_off(2, 12, 10);
			rest(0.5);
			want = SC_DOT_FAR;
			break;
		case 4: // half of the time there, half of the time here
			look_off(2, 6, 0);
			rest(0.2);
			look_off(2, 1, 1);
			rest(0.2);
			want = SC_DOT_MOVING;
			break;
		case 5: // off again just before the fingers have closed: that is how people do it
			look_off(2, 12, 10);
			rest(0.05);
			break;
		case 6: // a frame that is far off
			look_off(2, -30, 10);
			frames(1);
			look_off(2, 1, 1);
			rest(0.25);
			break;
		case 7: // the head turns
			for (int k = 0; k < 40; k++) {
				nod(k * 0.4, 0);
				look_off(2, 1, 1);
				frames(1);
			}
			want = SC_DOT_HEAD;
			break;
		default: // straight after the point has come up
			DO(sc_dot(&c, 2, plate, dots[2][0], dots[2][1]));
			want = SC_DOT_LOST;
		}
		clear();
		pinch(1, true);
		frames(4);
		pinch(1, false);
		frames(2);
		OK(measured(want));
		if (want != SC_DOT_OK) {
			in.gaze_valid = true;
			head(0, 1.6, 0, 0, 0);
			look_off(2, 1, 1);
			rest(1);
			click();
			OK(measured(SC_DOT_OK) && c.dot_ok[2]);
		}
	}
	// What counts is what was seen from 0.40 to 0.10 seconds before the fingers closed. Eyes that drift show it.
	measure();
	DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
	double begin = now;
	for (int k = 1; k <= 60; k++) {
		look_off(0, 10 * k * FRAME, 0);
		if (k == 60) {
			pinch(1, true);
		}
		frames(1);
	}
	OK(measured(SC_DOT_OK));
	NEAR(c.dots[0].yaw - c.dots[0].to_yaw, 10 * (now - 0.25 - begin), 1e-6);
	pinch(1, false);
	// Of that, what is within 2.5 degrees of the middle one.
	for (int i = 0; i < 2; i++) {
		measure();
		DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
		look_off(0, 1, 0);
		frames(400); // the user takes some time
		look_off(0, i ? 3.6 : 3.4, 0);
		frames(5);
		look_off(0, 1, 0);
		frames(15);
		click();
		OK(measured(SC_DOT_OK));
		NEAR(c.dots[0].yaw - c.dots[0].to_yaw, i ? 1 : 1 + 5 * 2.4 / 21, 1e-6); // 21 frames in 0.3 seconds
	}
	// These have to be seven tenths of all: 15 of the 21 are, 14 are not.
	for (int off = 6; off < 8; off++) {
		measure();
		DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
		look_off(0, 1, 0);
		frames(400);
		look_off(0, 8, 0);
		frames(off);
		look_off(0, 1, 0);
		frames(15);
		click();
		OK(measured(off == 6 ? SC_DOT_OK : SC_DOT_MOVING));
	}
	// The head may turn a little.
	for (int i = 0; i < 2; i++) {
		measure();
		DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
		for (int k = 1; k <= 90; k++) {
			nod((i ? 15.5 : 14.5) * k * FRAME, 0);
			look_off(0, 1, 0);
			if (k == 90) {
				pinch(1, true);
			}
			frames(1);
		}
		OK(measured(i ? SC_DOT_HEAD : SC_DOT_OK));
		pinch(1, false);
	}
	// It has done so, and has come to rest since.
	measure();
	DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
	for (int k = 1; k <= 60; k++) {
		nod(40 * fmin(k, 40) * FRAME, 0);
		look_off(0, 1, 0);
		frames(1);
	}
	OK(c.head_w < 15);
	click();
	OK(measured(SC_DOT_HEAD));
	// A hand that has closed on a button of the page before the point was there: it does nothing more, and it is no answer.
	measure();
	DO(sc_dots_end(&c));
	look_region(plate, "back");
	clear();
	pinch(1, true);
	frames(3);
	DO(sc_dots_begin(&c));
	DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
	frames(3);
	pinch(1, false);
	rest(1);
	SAYS("down up");
	OK(count(SC_EV_DOT) == 0);
	// Fingers that close next to the panel, where there is a button and where there is nothing to take hold of.
	for (int i = 0; i < 2; i++) {
		measure();
		DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
		look_off(0, 1, 1);
		tip_at(1, plate, i ? 500 : 60, i ? 300 : 60, 0.01);
		rest(0.6);
		OK(c.near[1].near);
		clear();
		click();
		OK(measured(SC_DOT_OK));
	}
	// The user of a controller, the crown, a finger that meets the panel.
	for (int i = 0; i < 3; i++) {
		measure();
		if (i == 2) { // which presses what is there, as long as no point is
			DO(sc_dots_end(&c));
			finger_at_back();
			OK(event(SC_EV_CLICK, 0)->node == plate);
			DO(sc_dots_begin(&c));
		}
		DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
		look_off(0, 1, 1);
		double at[3];
		point(plate, dots[1][0], dots[1][1], at);
		if (i == 0) {
			aim(1, ((const double[3]){0.2, 1.2, 0}), at);
		}
		rest(0.6);
		clear();
		if (i == 0) {
			in.ctrl[1].trigger = 1;
			frames(3);
			in.ctrl[1].trigger = 0;
			frames(3);
			OK(measured(SC_DOT_OK));
		} else if (i == 1) {
			tap(SC_KEY_FUNCTION, 4); // that is the way out
			rest(1);
			OK(count(SC_EV_ACTION) == 1 && action(SC_ACT_POINTING, SC_BY_KEY) == 1 && count(SC_EV_DOT) == 0);
			clear();
			tap(SC_KEY_CROWN, 1);
			OK(measured(SC_DOT_OK));
			rest(1);
			OK(nev == 0); // it is no press of a button of the page
		} else {
			finger_at_back();
			OK(nev == 0);
		}
	}
	// The points go with the panel, and with the mode.
	for (int i = 0; i < 3; i++) {
		measure();
		DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
		if (i == 0) {
			DO(sc_node_remove(&c, plate));
		} else {
			DO(sc_set_mode(&c, i == 1 ? SC_MODE_OPEN : SC_MODE_SHUT));
		}
		OK(!c.measuring && c.dot_node == -1 && !c.dot_waits);
		DO(sc_dot(&c, 0, dock, 10, 10));
		OK(c.dot_node == -1);
	}
	measure();
	DO(sc_dot(&c, 0, -1, 10, 10));
	DO(sc_dot(&c, 0, 1000, 10, 10));
	DO(sc_dot(&c, 0, plate, NAN, 10));
	DO(sc_dot(&c, 0, plate, 10, NAN));
	DO(sc_dot(&c, 5, plate, 10, 10));
	DO(sc_dot(&c, -1, plate, 10, 10));
	OK(c.dot_node == -1);
	click();
	tap(SC_KEY_CROWN, 1);
	OK(nev == 0);
	// The power button: its panel can be used, and then it goes on with the same point.
	measure();
	int power = add("power", SC_POWER, 306, 160);
	region(power, "cancel", SC_R_BUTTON, 20, 40, 130, 80);
	DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
	look_off(0, 1, 1);
	rest(0.5);
	DO(sc_show(&c, power, -1));
	clear();
	look_region(power, "cancel");
	OK(c.hover_node == power);
	click();
	OK(count(SC_EV_DOT) == 0 && event(SC_EV_CLICK, 0)->node == power);
	key(SC_KEY_CROWN, true);
	key(SC_KEY_CROWN, false);
	OK(action(SC_ACT_CHOOSE, SC_BY_KEY) == 1 && count(SC_EV_DOT) == 0);
	look_off(0, 1, 1);
	rest(0.5);
	DO(sc_hide(&c, power));
	clear();
	click();
	OK(measured(SC_DOT_LOST)); // what the user has looked at meanwhile does not count
	rest(0.5);
	OK(c.hover_node == -1);
	click();
	OK(measured(SC_DOT_OK));
	// Between two points the panel goes.
	DO(sc_hide(&c, plate));
	OK(!c.measuring);
	// Asked for a point of a panel that is not to be seen: what is done means what it always does, until the panel is there.
	DO(sc_dots_begin(&c));
	DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
	clear();
	click();
	OK(count(SC_EV_DOT) == 0);
	tap(SC_KEY_CROWN, 1);
	OK(action(SC_ACT_CHOOSE, SC_BY_KEY) == 1 && count(SC_EV_DOT) == 0);
	DO(sc_show(&c, plate, -1));
	look_off(0, 1, 1);
	rest(0.5);
	clear();
	click();
	OK(measured(SC_DOT_OK));
	for (int i = 0; i < 2; i++) {
		DO(sc_set_mode(&c, i ? SC_MODE_SHUT : SC_MODE_OPEN));
		DO(sc_dots_begin(&c));
		DO(sc_dot(&c, 0, plate, dots[0][0], dots[0][1]));
		look(win, 640, 400);
		OK(c.hover_node == (i ? -1 : win));
		tap(SC_KEY_CROWN, 2);
		rest(1);
		OK(c.room);
		clear();
		tap(i ? SC_KEY_CROWN : SC_KEY_FUNCTION, 1);
		OK(!c.room && count(SC_EV_DOT) == 0);
		rest(1);
	}
	DO(sc_set_mode(&c, SC_MODE_SETUP)); // which ends it, also when nobody has seen the point
	OK(!c.measuring && c.nodes[plate].visible);
}

static bool
eyes_said(bool gone)
{
	const struct sc_event *e = event(SC_EV_EYES, 0);
	bool yes = count(SC_EV_EYES) == 1 && e->flag == gone && e->node == -1 && e->region == -1;
	clear();
	return yes;
}

static void
test_eyes_lost(void)
{
	// Three seconds.
	scene(true);
	in.gaze_valid = false;
	frames(1);
	double t0 = now - FRAME;
	rest(2.5);
	frame_at(t0 + 2.99);
	OK(count(SC_EV_EYES) == 0 && c.pointer == SC_BY_HEAD);
	frame_at(t0 + 3.01);
	OK(eyes_said(true));
	rest(5);
	OK(count(SC_EV_EYES) == 0);
	in.gaze_valid = true;
	frames(1);
	OK(eyes_said(false) && c.pointer == SC_BY_EYES);
	rest(5);
	OK(count(SC_EV_EYES) == 0);
	// The head is not seen either; somebody who points with the head or with a controller; one who has a wink now and then.
	for (int i = 0; i < 5; i++) {
		scene(true);
		in.gaze_valid = false;
		if (i == 0) {
			in.head_valid = false;
		} else if (i == 1) {
			c.cfg.pointing = SC_POINT_HEAD;
		} else if (i == 2) {
			double at[3];
			point(win, 100, 100, at);
			aim(1, ((const double[3]){0.2, 1.2, 0}), at);
			in.ctrl[1].trigger = 1;
		} else if (i == 3) {
			DO(sc_set_mode(&c, SC_MODE_SHUT));
		} else {
			for (int k = 0; k < 6; k++) {
				in.gaze_valid = false;
				rest(1.5);
				in.gaze_valid = true;
				frames(1);
			}
		}
		rest(5);
		OK(count(SC_EV_EYES) == 0);
	}
	// In the first use it is said whatever the user points with: the eyes are about to be calibrated.
	scene(true);
	c.cfg.pointing = SC_POINT_HEAD;
	DO(sc_set_mode(&c, SC_MODE_SETUP));
	in.gaze_valid = false;
	rest(2.9);
	OK(count(SC_EV_EYES) == 0);
	rest(0.2);
	OK(eyes_said(true));
	// The headset was off, and no picture has been drawn: that time does not count. The eyes are looked for from now on.
	scene(true);
	in.gaze_valid = false;
	rest(1);
	frame_at(now + 60);
	rest(2.9);
	OK(count(SC_EV_EYES) == 0);
	rest(0.2);
	OK(eyes_said(true));
	// The user changes to the head: that is over. And back again: from then on.
	scene(true);
	in.gaze_valid = false;
	rest(4);
	OK(eyes_said(true));
	c.cfg.pointing = SC_POINT_HEAD;
	frames(1);
	OK(eyes_said(false));
	c.cfg.pointing = SC_POINT_EYES;
	rest(2.9);
	OK(count(SC_EV_EYES) == 0);
	rest(0.2);
	OK(eyes_said(true));
	// A headset that has never seen the eyes says nothing: it has none, or nobody has switched them on.
	start(100);
	add_panels(true);
	in.gaze_valid = false;
	rest(10);
	OK(count(SC_EV_EYES) == 0);
}

/*
 * A random walk: somebody who does everything at once, with a shell that shows, hides, adds and removes things in between.
 * After every step and every call the state is compared with what the events have said and with rules that always hold.
 */

static uint64_t dice;

static uint64_t
roll(void) // splitmix64
{
	uint64_t z = dice += 0x9e3779b97f4a7c15u;
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9u;
	z = (z ^ (z >> 27)) * 0x94d049bb133111ebu;
	return z ^ (z >> 31);
}

static int
upto(int n) // 0 ... n - 1
{
	return (int)(roll() % (uint64_t)n);
}

static double
some(double lo, double hi)
{
	return lo + (hi - lo) * ((double)(roll() >> 11) / 9007199254740992.0);
}

static bool
once_in(int n)
{
	return upto(n) == 0;
}

// What the events have said so far.
static struct
{
	bool visible[SC_MAX_NODES], locked[SC_MAX_NODES];
	bool open[SC_MAX_NODES]; // panels: the shell takes it for open (8.3)
	int focus, hover;
	char region[SC_NAME]; // the name of what is lit; numbers change when a panel changes its table
	double t;
	enum { IDLE, DOWN, LONG, DRAG, DRAGGED, MOVE, MOVED, RESIZE, ZOOM } press;
	int node, held; // of the press
	enum sc_source by;
	bool palm;
	bool far;
	double circle[2]; // 6.7: x and z of its middle
	bool counts;      // it did so after the last step
	double safety, drawn, front; // after the last step or call
	int space;                   // the same
	bool known;                  // the user has been there
	unsigned long brought;
	bool dead;   // the press that goes on does nothing any more
	bool joined; // 3.13: what is held would join another window
	bool lost;   // 4.6: the eyes
	bool mixed;  // two spaces have become one, which the shell never does: who was used last, or called, is not known any more
	enum sc_mode mode;          // after the last step or call
	int host[SC_MAX_NODES];     // the same
	double large[SC_MAX_NODES]; // the same: how much larger than the rule has it a window is, 0: it has no place
	double past[SC_MAX_NODES];  // the same: how far one of a group looks past its centre (degrees), -1: it is alone
	double q[SC_MAX_NODES][4];  // the same: which way it was turned
	int in[SC_MAX_NODES];       // the same: the space of a window that has its place, and where that is. -1: it has none
	double stood[SC_MAX_NODES][3];
	double k[SC_MAX_NODES];     // the same: the setting it has its size from (2.2)
	bool fixed[SC_MAX_NODES];   // the same: it is fixed there
	int moving;                 // the same: the node that is held and moved, or -1
	bool pressed;               // the same: something is held
	bool placing;               // the same: windows can be given places, the head is there
	struct sc_pose head;        // the same
	int focused;                // the same: the window with the focus, and where it stands
	double focused_p[3];
	bool called[SC_MAX_NODES];  // 3.1: while nobody could tell whether the user sees it
	bool left[SC_MAX_SPACE + 1]; // 3.12: the user has gone from this space, with the head at left_p, looking towards left_yaw
	double left_p[SC_MAX_SPACE + 1][3], left_yaw[SC_MAX_SPACE + 1];
	int from[SC_MAX_NODES]; // what a window that waits was opened from, or -1
} told;

static struct // how often
{
	int moves, resizes, clicks, drags, longs, palms, homes, panels, touches, grabs, zooms, far;
	int joins, joined, spaces, brought, modes, dots, lost, chosen;
} times;

static long step_no;
static const char *last_call;

static void
walk_ok(bool good, const char *what, int line)
{
	checks++;
	if (!good) {
		fail(line, "step %ld, after %s: %s", step_no, last_call, what);
	}
}
#define HOLDS(cond) walk_ok(cond, #cond, __LINE__)

static void
told_press(const struct sc_event *e)
{
	const struct sc_node *n = &c.nodes[e->node];
	HOLDS(e->region >= -1 && e->region < n->nregions);
	if (e->type == SC_EV_DOWN || e->type == SC_EV_UP) {
		if (n->kind == SC_PALM) {
			HOLDS(told.palm == (e->type == SC_EV_UP) && e->by == SC_BY_PALM);
			told.palm = e->type == SC_EV_DOWN;
			times.palms++;
			return;
		}
	}
	if (e->type == SC_EV_DOWN || e->type == SC_EV_LONG || e->type == SC_EV_CLICK) {
		HOLDS(n->kind == SC_WINDOW ? e->region == -1 : e->region >= 0 && e->region < n->nregions);
	}
	if (told.press != IDLE) {
		HOLDS(e->by == told.by);
		HOLDS(e->node == (e->type == SC_EV_WINDOW_MOVE ? told.held : told.node) || told.held < 0);
	}
	switch (e->type) {
	case SC_EV_DOWN:
		HOLDS(told.press == IDLE && e->by != SC_BY_NONE && e->by != SC_BY_PALM);
		if (e->by == SC_BY_TOUCH_LEFT || e->by == SC_BY_TOUCH_RIGHT) {
			HOLDS(c.press.active || nev > 1); // it may be over already
			*(in.hand[e->by - SC_BY_TOUCH_LEFT].pinch_m < 0.02 ? &times.grabs : &times.touches) += 1;
		}
		told.press = DOWN;
		told.node = e->node;
		told.held = -1;
		told.by = e->by;
		return;
	case SC_EV_LONG:
		HOLDS(told.press == DOWN);
		told.press = LONG;
		times.longs++;
		return;
	case SC_EV_CLICK:
		HOLDS(told.press == DOWN);
		told.press = IDLE;
		times.clicks++;
		return;
	case SC_EV_UP:
		HOLDS(told.press == DOWN || told.press == LONG || told.press == DRAGGED || told.press == MOVED);
		HOLDS(!e->flag || told.press == LONG);
		// The region has just gone, or it has gone before while something was pulled or moved.
		HOLDS(e->region >= 0 || n->kind == SC_WINDOW || !strncmp(last_call, "sc_node_regions", 15) || told.press == DRAGGED ||
		      told.press == MOVED || told.dead || c.press.dead);
		told.press = IDLE;
		return;
	case SC_EV_DRAG:
		HOLDS(isfinite(e->x) && isfinite(e->y) && isfinite(e->dx) && isfinite(e->dy));
		HOLDS(e->region >= 0 || n->kind == SC_WINDOW || (e->phase == SC_CANCEL && !strncmp(last_call, "sc_node_regions", 15)));
		if (e->phase == SC_BEGIN) {
			HOLDS(e->held == (told.press == LONG) && (told.press == LONG || told.press == DOWN));
			told.press = DRAG;
			times.drags++;
		} else {
			HOLDS(told.press == DRAG);
			told.press = e->phase == SC_MOVE ? DRAG : DRAGGED;
		}
		return;
	case SC_EV_WINDOW_MOVE:
		HOLDS(n->kind == SC_WINDOW || n->kind == SC_DOCK || n->kind == SC_KEYBOARD);
		if (e->phase == SC_BEGIN) {
			HOLDS(told.press == DOWN);
			told.press = MOVE;
			told.held = e->node;
			times.moves++;
		} else {
			HOLDS(told.press == MOVE && e->phase != SC_CANCEL);
			told.press = e->phase == SC_MOVE ? MOVE : MOVED;
		}
		return;
	case SC_EV_ZOOM:
		HOLDS(n->kind == SC_WINDOW && e->region == -1 && e->value >= 0.05 && e->value <= 20 && e->phase != SC_CANCEL);
		HOLDS(told.press == (e->phase == SC_BEGIN ? IDLE : ZOOM));
		if (e->phase == SC_BEGIN) {
			HOLDS(e->value == 1);
			told.node = e->node;
			told.held = -1;
			told.by = e->by;
			times.zooms++;
		}
		told.press = e->phase == SC_END ? IDLE : ZOOM;
		return;
	default: // SC_EV_WINDOW_RESIZE
		HOLDS(n->kind == SC_WINDOW);
		if (e->phase == SC_BEGIN) {
			HOLDS(told.press == IDLE);
			told.press = RESIZE;
			told.node = e->node;
			told.held = -1;
			told.by = e->by;
			times.resizes++;
			return;
		}
		HOLDS(told.press == RESIZE && e->phase != SC_CANCEL && fmod(e->w_dp, 2) == 0 && fmod(e->h_dp, 2) == 0);
		HOLDS(e->w_dp >= (e->phase == SC_END ? 320 : 256) && e->w_dp <= (e->phase == SC_END ? 2048 : 2662));
		HOLDS(e->h_dp >= (e->phase == SC_END ? 180 : 144) && e->h_dp <= (e->phase == SC_END ? 1536 : 1996));
		told.press = e->phase == SC_MOVE ? RESIZE : IDLE;
		return;
	}
}

// 8.3: whether something that goes out of sight comes back by itself. The shell goes by the same table.
static bool
for_now(enum sc_kind kind, enum sc_reason why)
{
	bool closed = kind == SC_MENU || kind == SC_TIP || sc_kind_exclusive(kind) || kind == SC_POWER || kind == SC_TOAST ||
	              kind == SC_VOLUME || kind == SC_IMMERSION;
	switch (why) {
	case SC_WHY_PARENT: return kind != SC_MENU && kind != SC_TIP;
	case SC_WHY_ONLY:
	case SC_WHY_ROOM:
	case SC_WHY_HAND:
	case SC_WHY_GROUP: return true;
	case SC_WHY_MODE: return !closed;
	default: return false;
	}
}

static void
told_one(const struct sc_event *e)
{
	bool action = e->type == SC_EV_ACTION || e->type == SC_EV_IMMERSION || e->type == SC_EV_SAFETY || e->type == SC_EV_DOT || e->type == SC_EV_EYES;
	HOLDS(e->t >= told.t && e->t <= c.t);
	told.t = e->t;
	HOLDS(e->node >= -1 && e->node < SC_MAX_NODES && (!action || e->node == -1));
	HOLDS(e->region == -1 || e->type <= SC_EV_CLICK); // the others are about whole nodes, or about none
	HOLDS(e->corner >= -1 && e->corner < 4 && (e->corner == -1 || e->type == SC_EV_HOVER || e->type == SC_EV_WINDOW_RESIZE));
	HOLDS((e->type == SC_EV_WINDOW_RESIZE) <= (e->corner >= 0));
	HOLDS(!e->flag || e->type == SC_EV_UP || e->type == SC_EV_SHOWN || e->type == SC_EV_LOCKED || e->type == SC_EV_SAFETY ||
	      e->type == SC_EV_JOIN || e->type == SC_EV_EYES);
	if (e->node < 0) {
		HOLDS(action || e->type == SC_EV_HOVER || e->type == SC_EV_FOCUS);
	}
	switch (e->type) {
	case SC_EV_SHOWN:
		HOLDS(told.visible[e->node] != e->flag || (!e->flag && told.open[e->node])); // closed while it was out of sight
		told.visible[e->node] = e->flag;
		told.open[e->node] = e->flag || (told.open[e->node] && for_now(c.nodes[e->node].kind, e->reason));
		times.panels += e->flag && sc_kind_exclusive(c.nodes[e->node].kind);
		break;
	case SC_EV_FOCUS:
		HOLDS(told.focus != e->node);
		told.focus = e->node;
		break;
	case SC_EV_HOVER:
		told.hover = e->node;
		snprintf(told.region, sizeof(told.region), "%s", e->node >= 0 && e->region >= 0 ? c.nodes[e->node].regions[e->region].name : "");
		break;
	case SC_EV_LOCKED:
		HOLDS(told.locked[e->node] != e->flag);
		told.locked[e->node] = e->flag;
		break;
	case SC_EV_POINT:
		HOLDS(c.nodes[e->node].kind == SC_WINDOW && (e->by == SC_BY_CTRL_LEFT || e->by == SC_BY_CTRL_RIGHT));
		HOLDS(told.press == IDLE && e->region == -1 && c.hover_corner == -1);
		break;
	case SC_EV_ACTION:
		times.homes += e->action == SC_ACT_HOME;
		times.chosen += e->action == SC_ACT_CHOOSE;
		switch (e->action) { // 6.8
		case SC_ACT_HOME:
		case SC_ACT_CONTROL:
		case SC_ACT_RECENTER:
		case SC_ACT_SCREENSHOT: HOLDS(c.mode == SC_MODE_OPEN); break;
		case SC_ACT_NEXT:
		case SC_ACT_PREVIOUS: HOLDS(c.mode == SC_MODE_SETUP); break;
		case SC_ACT_CHOOSE: HOLDS(c.mode != SC_MODE_OPEN); break;
		case SC_ACT_ROOM_ON: HOLDS(c.mode != SC_MODE_SETUP); break;
		default: break;
		}
		break;
	case SC_EV_JOIN:
		HOLDS(told.joined != e->flag && told.press == MOVE && e->node == told.held);
		HOLDS(e->other >= 0 && e->other < SC_MAX_NODES && e->other != e->node && c.nodes[e->other].kind == SC_WINDOW);
		told.joined = e->flag;
		times.joins += e->flag;
		break;
	case SC_EV_DOT:
		HOLDS(told.press == IDLE);
		times.dots += e->dot == SC_DOT_OK;
		break;
	case SC_EV_EYES:
		HOLDS(told.lost != e->flag);
		told.lost = e->flag;
		times.lost += e->flag;
		break;
	case SC_EV_IMMERSION: HOLDS(e->value >= 0 && e->value <= 1); break;
	case SC_EV_SAFETY:
		HOLDS(told.far != e->flag);
		told.far = e->flag;
		times.far += e->flag;
		break;
	default: told_press(e); break;
	}
}

// Whether every number of a node can be used.
static bool
sound(const struct sc_node *n)
{
	double sum = n->w_dp + n->h_dp + n->ax + n->ay + n->lift + n->mpdp + n->law + n->back + n->since + n->calm_t, q = 0;
	for (int i = 0; i < 3; i++) {
		sum += n->pose.p[i];
	}
	for (int i = 0; i < 4; i++) {
		q += n->pose.q[i] * n->pose.q[i];
	}
	return isfinite(sum) && fabs(q - 1) < 1e-6;
}

static bool
within(const struct sc_region *r, double x, double y)
{
	return x >= r->x && x <= r->x + r->w && y >= r->y && y <= r->y + r->h;
}

// 3.10, bottom to top: the place of everything that is not a window or part of one.
static int
place_of(enum sc_kind kind)
{
	static const enum sc_kind order[][6] = {
	    {SC_DOCK, SC_DOCK, SC_DOCK, SC_DOCK, SC_DOCK, SC_DOCK},
	    {SC_LIBRARY, SC_CONTROL, SC_TASKS, SC_NOTES, SC_SPACES, SC_SPACES},
	    {SC_MENU, SC_MENU, SC_MENU, SC_MENU, SC_MENU, SC_MENU},
	    {SC_TIP, SC_TIP, SC_TIP, SC_TIP, SC_TIP, SC_TIP},
	    {SC_KEYBOARD, SC_KEYBOARD, SC_KEYBOARD, SC_KEYBOARD, SC_KEYBOARD, SC_KEYBOARD},
	    {SC_DIALOG, SC_POWER, SC_PIN, SC_SETUP, SC_SETUP, SC_SETUP},
	    {SC_POPUP, SC_LESSON, SC_TOAST, SC_VOLUME, SC_IMMERSION, SC_IMMERSION},
	    {SC_PALM, SC_PALM, SC_PALM, SC_PALM, SC_PALM, SC_PALM},
	    {SC_CURSOR, SC_CURSOR, SC_CURSOR, SC_CURSOR, SC_CURSOR, SC_CURSOR},
	};
	for (int i = 0; i < COUNT(order); i++) {
		for (int k = 0; k < COUNT(order[i]); k++) {
			if (order[i][k] == kind) {
				return i + 1;
			}
		}
	}
	return 0;
}

static void
check_order(const struct sc_draw *d, int n)
{
	bool seen[SC_MAX_NODES] = {false};
	int window = -1, place = 0;
	double far = INFINITY;
	for (int i = 0; i < n; i++) {
		const struct sc_node *e = &c.nodes[d[i].node];
		HOLDS(!seen[d[i].node] && told.visible[d[i].node]);
		seen[d[i].node] = true;
		int now_at = place_of(e->kind);
		HOLDS(now_at >= place);
		place = now_at;
		if (e->kind == SC_WINDOW) {
			double away = dist(c.head.p, e->pose.p);
			HOLDS(away <= far + 0.06 + 1e-9); // judged when one of them changed by 3 cm for the last time
			far = away;
			window = d[i].node;
		} else if (now_at == 0) {
			HOLDS(e->parent == window && (e->kind == SC_BAR || e->kind == SC_CORNER));
			HOLDS(e->kind == SC_CORNER || c.nodes[d[i - 1].node].kind != SC_CORNER);
		}
		HOLDS(d[i].w_m > 0 && d[i].h_m > 0 && isfinite(d[i].w_m + d[i].h_m + d[i].pose.p[0] + d[i].pose.p[1] + d[i].pose.p[2]));
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		HOLDS(seen[i] == told.visible[i]);
	}
}

// Exactly on a line where something ends: how far outside of the edge, how far from the middle, both in dp.
static bool
on_line(double outside, double middle)
{
	return fabs(outside) < 1e-6 || fabs(outside - 28) < 1e-6 || fabs(outside + 20) < 1e-6 || fabs(outside + 94) < 1e-6 || fabs(middle) < 1e-6;
}

// Finds what a ray meets once more, from what is drawn.
static void
check_pick(const struct sc_draw *d, int n, const double o[3], const double dir[3])
{
	int want = -1, want_region = -1, want_corner = -1, region, corner;
	bool modal = false;
	for (int i = 0; i < n; i++) {
		modal = modal || sc_kind_modal(c.nodes[d[i].node].kind);
	}
	for (int i = n - 1; i >= 0 && want < 0; i--) {
		const struct sc_node *e = &c.nodes[d[i].node];
		const double ex[3] = {1, 0, 0}, ey[3] = {0, 1, 0}, ez[3] = {0, 0, 1};
		double r[3], u[3], f[3], to[3], s = 0, den = 0, x = 0, y = 0;
		int top = d[i].node;
		while (e->kind != SC_WINDOW && c.nodes[top].parent >= 0) {
			top = c.nodes[top].parent;
		}
		bool never = e->kind == SC_TIP || e->kind == SC_CORNER || e->kind == SC_CURSOR || e->kind == SC_TOAST ||
		             e->kind == SC_IMMERSION || e->kind == SC_PALM;
		bool free = !modal || e->kind == SC_KEYBOARD || sc_kind_modal(c.nodes[top].kind);
		rotate(d[i].pose.q, ex, r);
		rotate(d[i].pose.q, ey, u);
		rotate(d[i].pose.q, ez, f);
		for (int k = 0; k < 3; k++) {
			s += (d[i].pose.p[k] - o[k]) * f[k];
			den += dir[k] * f[k];
		}
		if (never || !free || den >= -1e-6 || s >= 0) {
			continue; // from behind, along it, or away from it
		}
		for (int k = 0; k < 3; k++) {
			to[k] = o[k] + s / den * dir[k] - d[i].pose.p[k];
			x += to[k] * r[k];
			y -= to[k] * u[k];
		}
		double m = d[i].w_m / e->w_dp;
		x = x / m + e->w_dp / 2;
		y = y / m + e->h_dp / 2;
		if (e->kind != SC_WINDOW) {
			for (int k = e->nregions - 1; k >= 0 && want < 0; k--) {
				if (within(&e->regions[k], x, y)) {
					want = d[i].node;
					want_region = k;
				}
			}
			continue;
		}
		// The zones at the corners are measured in dp of the size rule.
		double l = m / e->law, cx = fabs(x - e->w_dp / 2) * l - e->w_dp / 2 * l, cy = fabs(y - e->h_dp / 2) * l - e->h_dp / 2 * l;
		if (on_line(cx, x - e->w_dp / 2) || on_line(cy, y - e->h_dp / 2)) {
			return; // it can be either
		}
		if (cx <= 28 && cy <= 28 && ((cx >= -94 && cy >= -20) || (cx >= -20 && cy >= -94))) {
			want = d[i].node;
			want_corner = (x > e->w_dp / 2) + 2 * (y > e->h_dp / 2);
		} else if (cx <= 0 && cy <= 0) {
			want = d[i].node;
		}
	}
	double x, y;
	int got = sc_pick(&c, o, dir, &region, &corner, &x, &y);
	HOLDS(got == want && region == want_region && corner == want_corner);
}

// 6.8: what can be visible at all.
static bool
there_is(int i)
{
	while (c.nodes[i].kind != SC_WINDOW && place_of(c.nodes[i].kind) <= place_of(SC_TIP) && c.nodes[i].parent >= 0) {
		i = c.nodes[i].parent;
	}
	switch (c.nodes[i].kind) {
	case SC_PIN: return c.mode != SC_MODE_SETUP;
	case SC_SETUP: return c.mode == SC_MODE_SETUP;
	case SC_POWER:
	case SC_VOLUME:
	case SC_IMMERSION:
	case SC_CURSOR: return true;
	case SC_TOAST: return c.mode != SC_MODE_SHUT || c.nodes[i].always;
	default: return c.mode == SC_MODE_OPEN;
	}
}

// The direction of a point from the head, in degrees.
static void
seen_at(const double p[3], double *yaw, double *elev)
{
	const double v[3] = {p[0] - c.head.p[0], p[1] - c.head.p[1], p[2] - c.head.p[2]};
	*yaw = deg(atan2(-v[0], -v[2]));
	*elev = deg(atan2(v[1], hypot(v[0], v[2])));
}

// 3.13: how far a window of a group looks past the centre. They are turned about an axis through it, so all of them do by as much.
static double
looks_past(const struct sc_node *n)
{
	const double z[3] = {0, 0, 1};
	double front[3], d = dist(n->centre, n->pose.p), in = 0;
	rotate(n->pose.q, z, front);
	for (int i = 0; i < 3; i++) {
		in += front[i] * (n->centre[i] - n->pose.p[i]) / d;
	}
	return deg(acos(fmax(-1, fmin(in, 1))));
}

// Whether the shell opens and closes this (8.2). Bars go with their windows.
static bool
of_shell(enum sc_kind kind)
{
	return kind != SC_WINDOW && kind != SC_BAR && kind != SC_CORNER && kind != SC_CURSOR && kind != SC_PALM;
}

// 3.13: what always holds for a window in a group.
static void
check_group(int i)
{
	const struct sc_node *n = &c.nodes[i], *h = &c.nodes[n->host];
	int all[SC_GROUP], count = 0, seats = 0;
	bool placed = true;
	HOLDS(n->host < SC_MAX_NODES && h->used && h->kind == SC_WINDOW && h->host == n->host && h->seat == 0);
	HOLDS(n->seat >= -1 && n->seat <= 1 && (n->seat == 0) == (i == n->host));
	HOLDS(n->space == h->space && n->min == h->min && n->stacked == h->stacked && !n->locked && !h->locked);
	for (int k = 0; k < SC_MAX_NODES; k++) {
		if (c.nodes[k].used && c.nodes[k].host == n->host) {
			seats += 1 << (c.nodes[k].seat + 1);
			placed = placed && c.nodes[k].placed;
			count++;
		}
	}
	HOLDS((count == 2 && (seats == 3 || seats == 6)) || (count == 3 && seats == 7));
	HOLDS(sc_members(&c, i, all) == count && sc_seat(&c, n->host) == 0 && !(count == 2 && n->stacked && all[1] != n->host));
	for (int k = 1; k < count && all[0] == i; k++) {
		HOLDS(sc_seat(&c, all[k - 1]) < sc_seat(&c, all[k]));
		if (placed) {
			beside(all[k - 1], all[k], 1, n->stacked, h->centre, 1e-7, __LINE__);
			HOLDS(c.nodes[all[k]].k != n->k || fabs(c.nodes[all[k]].law / n->law - 1) < 1e-9);
		}
	}
	// Beside each other they stay as large as the user has them, unless all of them come up like new ones.
	double large = n->mpdp / n->law, beside_it = h->mpdp / h->law;
	bool as_new = fabs(large - 1) < 1e-9 && fabs(beside_it - 1) < 1e-9;
	if (placed && told.host[i] == n->host && told.large[i] > 0 && told.large[n->host] > 0 && !strstr(last_call, "sc_window_set")) {
		HOLDS(as_new || fabs(large / beside_it * told.large[n->host] / told.large[i] - 1) < 1e-9);
	}
	// They turn to the user when they are arranged (2.3: those that hang upright may look past the user by 15 degrees). A
	// call from outside may have turned one some way; that gets better when they are arranged again, or hardly worse.
	bool held = c.press.active && c.press.is_move && sc_together(&c, i, c.press.target);
	if (placed && !held && !strstr(last_call, "sc_window_set") && !strstr(last_call, "sc_window_seat")) {
		double past = looks_past(n);
		HOLDS(past < 15.001 || (told.past[i] >= 0 && past < told.past[i] + 15));
	}
}

// 3.1: whether another window covers the middle of this one.
static bool
covered(int i)
{
	struct sc_draw d[SC_MAX_NODES];
	double to[3], x, y;
	int n = sc_draw_list(&c, d, SC_MAX_NODES), k = 0;
	for (int j = 0; j < 3; j++) {
		to[j] = c.nodes[i].pose.p[j] - c.head.p[j];
	}
	while (k < n && d[k].node != i) {
		k++;
	}
	for (k++; k < n; k++) {
		const struct sc_node *e = &c.nodes[d[k].node];
		if (e->kind == SC_WINDOW && !sc_together(&c, i, d[k].node) && sc_ray(c.head.p, to, &e->pose, e->mpdp, e->w_dp, e->h_dp, &x, &y) >= 0 &&
		    x >= 0 && x <= e->w_dp && y >= 0 && y <= e->h_dp) {
			return true;
		}
	}
	return false;
}

// The same for a window in another space, seen from where the user would stand there (3.12).
static bool
covered_there(int i)
{
	const struct sc_node *n = &c.nodes[i];
	const double *eye = c.stand[n->space].origin.p;
	const double to[3] = {n->pose.p[0] - eye[0], n->pose.p[1] - eye[1], n->pose.p[2] - eye[2]};
	for (int k = 0; k < SC_MAX_NODES; k++) {
		const struct sc_node *e = &c.nodes[k];
		double x, y;
		if (e->used && e->kind == SC_WINDOW && e->space == n->space && e->wanted && e->placed && !e->min && !sc_together(&c, i, k) &&
		    dist(e->pose.p, eye) < dist(n->pose.p, eye) - 1e-9 && sc_ray(eye, to, &e->pose, e->mpdp, e->w_dp, e->h_dp, &x, &y) >= 0 && x >= 0 &&
		    x <= e->w_dp && y >= 0 && y <= e->h_dp) {
			return true;
		}
	}
	return false;
}

// 3.1: a window that has come up or was called is not hidden.
static void
check_called(int i)
{
	if (i >= 0 && i < SC_MAX_NODES && c.nodes[i].visible && c.nodes[i].kind == SC_WINDOW && c.have_head) {
		HOLDS(c.focus == i && !covered(i));
	}
}

// 3.8, worked out once more: how far the keys are from where they belong now, in degrees.
static double
keys_off(const struct sc_node *n)
{
	const double middle[3] = {0, (400 - n->h_dp) / 2 * n->mpdp, 0};
	double pitch = sc_pitch_deg(c.head.q), yaw = sc_yaw_deg(c.head.q), elev = (pitch > 20 ? pitch : 0) - 30;
	double p[3], to_yaw, to_elev, is[3], want[3], in = 0;
	int dialog = 0;
	while (dialog < SC_MAX_NODES && !(c.nodes[dialog].visible && c.nodes[dialog].kind == SC_DIALOG)) {
		dialog++;
	}
	int for_it = dialog < SC_MAX_NODES ? dialog : c.focus;
	const struct sc_node *w = for_it >= 0 ? &c.nodes[for_it] : NULL;
	if (w) {
		seen_at(w->pose.p, &to_yaw, &to_elev);
		if (for_it == dialog || fabs(remainder(to_yaw - yaw, 360)) <= 40) {
			double low[3] = {0, -w->h_dp / 2 * w->mpdp, 0};
			for (int i = 0; i < SC_MAX_NODES; i++) {
				const struct sc_node *b = &c.nodes[i];
				low[1] -= b->visible && b->kind == SC_BAR && b->parent == for_it ? b->h_dp * w->law : 0;
			}
			rotate(w->pose.q, low, p);
			seen_at((const double[3]){w->pose.p[0] + p[0], w->pose.p[1] + p[1], w->pose.p[2] + p[2]}, &yaw, &to_elev);
			yaw = to_yaw;
			elev = fmax(-45, fmin(elev, to_elev - 13.2));
		}
	}
	rotate(n->pose.q, middle, p);
	seen_at((const double[3]){n->pose.p[0] + p[0], n->pose.p[1] + p[1], n->pose.p[2] + p[2]}, &to_yaw, &to_elev);
	direction(to_yaw, to_elev, is);
	direction(yaw, elev, want);
	for (int i = 0; i < 3; i++) {
		in += is[i] * want[i];
	}
	return deg(acos(fmax(-1, fmin(in, 1))));
}

// 3.1: others have come up here with this call, and the last one of all is in front of them. When it is fixed, and what hides it is
// fixed as well, it goes a step in front of that.
static bool
last_in_front(int i)
{
	bool came = false, step = false;
	double now = dist(c.nodes[i].pose.p, c.head.p);
	for (int k = 0; k < SC_MAX_NODES; k++) {
		const struct sc_node *n = &c.nodes[k];
		if (k != i && n->used && n->kind == SC_WINDOW && n->placed && n->space == c.space) {
			double to = dist(n->pose.p, c.head.p);
			came = came || told.in[k] < 0 || told.called[k];
			step = step || (n->locked && fabs(now - (to > 0.45 ? 0.45 + (to - 0.45) * 0.95 : to * 0.95)) < 1e-9);
		}
	}
	return i == c.focus && came && step && now < dist(told.stood[i], c.head.p);
}

// 3.2: what is fixed stays in its place in the room, whatever else happens; only the one window that is called or put somewhere goes.
static void
check_fixed(void)
{
	int gone = 0;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		bool moving = i == told.moving; // a program has fixed it while it is moved
		if (told.fixed[i] && n->used && n->locked && !moving && dist(n->pose.p, told.stood[i]) > 1e-9) {
			HOLDS(strstr(last_call, "sc_window_") || told.called[i] || told.mixed || last_in_front(i));
			gone += !told.called[i];
		}
	}
	HOLDS(gone <= 1);
}

// 3.8: when the window with the focus has moved, or another one has the focus, the keyboard is where it belongs again.
static void
check_keyboard(void)
{
	bool step = strstr(last_call, "step"), ends = false;
	for (int i = 0; i < nev; i++) {
		bool end = ev[i].type == SC_EV_WINDOW_MOVE || ev[i].type == SC_EV_WINDOW_RESIZE ? ev[i].phase == SC_END : ev[i].type == SC_EV_FOCUS;
		ends = ends || end;
	}
	int k = sc_node_kind(&c, SC_KEYBOARD);
	const struct sc_press *p = &c.press;
	double yaw, elev, was_yaw, was_elev;
	if (k < 0 || !c.nodes[k].visible || !c.have_head || c.focus < 0 || (p->active && (p->node == k || p->is_move || p->is_resize)) ||
	    strstr(last_call, "sc_window_seat") || (step && !ends)) {
		return;
	}
	seen_at(c.nodes[c.focus].pose.p, &yaw, &elev);
	seen_at(told.focused_p, &was_yaw, &was_elev);
	if (c.focus != told.focused || fabs(remainder(yaw - was_yaw, 360)) > 1e-3 || fabs(elev - was_elev) > 1e-3) {
		const struct sc_pose is = c.head;
		double off = keys_off(&c.nodes[k]);
		c.head = told.head; // what a key does comes before the head has moved
		off = fmin(off, keys_off(&c.nodes[k]));
		c.head = is;
		HOLDS(off <= 10 + 1e-6);
	}
}

// 2.3: what is moved straight above the user, or far below, has its top where the top of the head is.
static bool
right_way_up(int i)
{
	const double side[3] = {1, 0, 0}, top[3] = {0, 1, 0};
	double x[3], y[3], h[3], yaw, elev;
	seen_at(c.nodes[i].pose.p, &yaw, &elev);
	if (!c.nodes[i].placed || !memcmp(told.q[i], c.nodes[i].pose.q, sizeof(told.q[i])) || fabs(elev) < 80.001) {
		return true;
	}
	rotate(c.nodes[i].pose.q, side, x);
	rotate(c.nodes[i].pose.q, top, y);
	rotate(c.head.q, top, h);
	return fabs(x[0] * h[0] + x[1] * h[1] + x[2] * h[2]) < 1e-6 && y[0] * h[0] + y[1] * h[1] + y[2] * h[2] > -1e-6;
}

static void
check_state(void)
{
	int panels = 0;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		HOLDS(n->visible == told.visible[i]);
		if (!n->used) {
			HOLDS(!n->visible);
			told.locked[i] = told.open[i] = false;
			continue;
		}
		HOLDS(sound(n));
		HOLDS(n->kind != SC_WINDOW || n->locked == told.locked[i]);
		HOLDS(!n->called || n->kind == SC_WINDOW);
		// The rules open the library by themselves. When it is out of sight then, the shell hears of it when it is seen.
		told.open[i] = told.open[i] || (n->kind == SC_LIBRARY && n->wanted);
		HOLDS(!of_shell(n->kind) || n->wanted == told.open[i]);
		HOLDS(!n->visible || (n->wanted && n->placed && n->mpdp >= 0 && !n->min));
		HOLDS(!n->visible || !c.room || n->kind == SC_TOAST || n->kind == SC_PALM);
		HOLDS(!n->visible || n->mpdp > 0 || n->kind == SC_BAR || n->kind == SC_MENU || n->kind == SC_TIP || n->kind == SC_CORNER);
		HOLDS(n->parent >= -1 && n->parent < SC_MAX_NODES && (n->parent < 0 || c.nodes[n->parent].used));
		HOLDS(n->from >= -1 && n->from < SC_MAX_NODES && (n->from < 0 || c.nodes[n->from].used));
		HOLDS(!n->visible || (there_is(i) && (n->kind != SC_WINDOW || n->space == c.space)));
		HOLDS(!n->visible || n->kind != SC_BAR || c.nodes[n->parent].kind != SC_WINDOW || c.nodes[n->parent].host == -1 ||
		      c.nodes[n->parent].host == n->parent);
		HOLDS(n->space >= 1 && n->space <= SC_MAX_SPACE && n->host >= -1 && (n->host < 0 || n->kind == SC_WINDOW));
		HOLDS(n->host >= 0 || (n->seat == 0 && !n->stacked));
		HOLDS(!c.press.active || !c.press.is_move || i != c.press.target || right_way_up(i));
		HOLDS(!n->visible || n->kind != SC_WINDOW || c.only < 0 || sc_together(&c, i, c.only));
		HOLDS(!n->visible || n->kind != SC_WINDOW || i == c.focus || (c.focus >= 0 && n->used_n < c.nodes[c.focus].used_n) || told.mixed);
		HOLDS(n->kind != SC_WINDOW || !n->placed || !c.have_head || strcmp(last_call, "a step") != 0 ||
		      fabs(dist(n->pose.p, c.head.p) - n->order_d) < 0.031); // 3.10
		if (n->host >= 0) {
			check_group(i);
		}
		if (n->visible && place_of(n->kind) == 0 && n->kind != SC_WINDOW) {
			HOLDS(n->parent >= 0 && c.nodes[n->parent].visible);
		}
		panels += n->wanted && sc_kind_exclusive(n->kind);
	}
	HOLDS(panels <= 1 && c.ev_lost == 0);
	HOLDS(c.focus == told.focus && (c.focus < 0 || (told.visible[c.focus] && c.nodes[c.focus].kind == SC_WINDOW)));
	HOLDS(c.only < 0 || (c.nodes[c.only].used && c.nodes[c.only].kind == SC_WINDOW && !c.nodes[c.only].min && c.nodes[c.only].space == c.space));
	HOLDS(c.mode >= 0 && c.mode < SC_MODES && c.space >= 1 && c.space <= SC_MAX_SPACE && (c.mode != SC_MODE_SETUP || !c.room));
	HOLDS(told.joined == c.join_on && (!c.join_on || (c.press.active && c.press.is_move && c.join_with >= 0)));
	HOLDS(c.join_with < 0 || (c.nodes[c.join_with].used && c.nodes[c.join_with].kind == SC_WINDOW));
	HOLDS(told.lost == c.gaze_gone);
	HOLDS(c.dot_node >= -1 && (c.dot_node < 0 || (c.measuring && c.nodes[c.dot_node].used)) && (!c.dot_waits || c.dot_node >= 0));
	HOLDS(c.hover_node == told.hover && (c.hover_node < 0 || told.visible[c.hover_node]));
	if (c.hover_node >= 0 && c.nodes[c.hover_node].kind != SC_WINDOW) {
		const struct sc_node *n = &c.nodes[c.hover_node];
		HOLDS(c.hover_region >= 0 && c.hover_region < n->nregions && c.hover_corner == -1);
		const struct sc_region *r = &n->regions[c.hover_region];
		HOLDS(!strcmp(r->name, told.region) && r->kind != SC_R_AREA && r->kind != SC_R_SCROLL);
	} else {
		HOLDS(c.hover_region == -1 && c.hover_corner >= -1 && c.hover_corner < 4 && (c.hover_node >= 0 || c.hover_corner < 0));
	}
	HOLDS(c.cand_node >= -1 && c.cand_node < SC_MAX_NODES && (c.cand_node < 0 || told.visible[c.cand_node]));
	HOLDS(c.cand_node < 0 || (c.cand_region >= (c.nodes[c.cand_node].kind == SC_WINDOW ? -1 : 0) &&
	                          c.cand_region < c.nodes[c.cand_node].nregions));
	HOLDS(isfinite(c.hover_x + c.hover_y + c.reach + c.shift + c.head_v + c.head_w + c.immersion));
	HOLDS(isfinite(c.ray_o[0] + c.ray_o[1] + c.ray_o[2] + c.ray_d[0] + c.ray_d[1] + c.ray_d[2]) && c.shift >= 0 && c.shift <= 1);
	HOLDS(c.palm_hand >= -1 && c.palm_hand < 2 && (c.palm_hand >= 0 || !c.palm_down));
	const struct sc_press *p = &c.press;
	if (p->active) {
		const struct sc_node *n = &c.nodes[p->node];
		HOLDS(told.visible[p->node] && p->region >= -1 && p->region < n->nregions && p->scroll >= -1 && p->scroll < n->nregions);
		HOLDS(p->target >= 0 ? told.visible[p->target] : p->target == -1 && !p->is_move);
		HOLDS(p->corner < 0 || (c.hover_node == p->node && c.hover_corner == p->corner)); // so the dot stays
		HOLDS(p->is_move + p->is_drag + p->is_resize + p->dead <= 1);
		HOLDS(c.pointer != SC_BY_NONE || p->by == SC_BY_CTRL_LEFT || p->by == SC_BY_CTRL_RIGHT);
	}
	HOLDS((told.press == IDLE) == (!p->active || (p->corner >= 0 && !p->is_resize)));
	HOLDS(told.palm == (c.palm_down && sc_node_kind(&c, SC_PALM) >= 0));
	HOLDS(told.far == c.far);
	// 6.6: the front stays, but for a reset of the view and for what comes into sight.
	double drawn = sc_immersion_drawn(&c), want = told.drawn < 0.02 && drawn >= 0.02 ? sc_yaw_deg(c.head.q) : told.front;
	HOLDS(fabs(remainder(c.front - want, 360)) < 1e-6);
	told.front = c.front;
	told.drawn = drawn;
}

// 6.7, worked out once more after a step that took dt seconds.
static void
check_circle(double dt)
{
	double set = c.mode == SC_MODE_SETUP ? 0 : c.immersion; // 6.8
	bool dark = c.cfg.mr && set > 0.52, on = dark && !c.room;
	if (on && !told.counts) {
		told.circle[0] = c.head.p[0];
		told.circle[1] = c.head.p[2];
	}
	told.counts = on;
	double d = hypot(c.head.p[0] - told.circle[0], c.head.p[2] - told.circle[1]), way = dt / 0.3;
	double to = dark && c.room ? told.safety : !on || d <= 0.5 ? 1 : d >= 1.5 ? 0 : 1.5 - d;
	double want = to > told.safety ? fmin(to, told.safety + way) : fmax(to, told.safety - way);
	HOLDS(fabs(c.safety - want) < 1e-9);
	HOLDS(fabs(told.drawn - set * want) < 1e-9);
	HOLDS(c.cfg.mr || c.safety == 1);
	HOLDS(c.far ? on && d > 0.45 : !on || d <= 0.5);
	told.safety = c.safety;
}

// 3.12, 6.8: what is done here moves nothing in the other spaces, and while it is locked nothing moves at all. Here nothing moves by itself
// either. Only what is done to a window itself does that, what is in the hand, and what brings everything along (along).
static void
check_still(bool along)
{
	bool itself = strstr(last_call, "sc_window_") || strstr(last_call, "sc_node_") || told.pressed;
	bool calm = strstr(last_call, "step") && !along && !c.press.active && told.placing;
	for (int i = 0; i < SC_MAX_NODES && !itself; i++) {
		const struct sc_node *n = &c.nodes[i];
		bool stays = calm || n->space != c.space || (c.mode != SC_MODE_OPEN && told.mode != SC_MODE_OPEN);
		for (int k = 0; k < SC_MAX_NODES && n->host >= 0; k++) { // unless one of its group has been given its place or another size
			stays = stays && !(sc_together(&c, i, k) && (told.in[k] < 0 || told.k[k] != c.nodes[k].k));
		}
		if (stays && n->used && n->placed && n->space == told.in[i]) {
			HOLDS(dist(n->pose.p, told.stood[i]) < 1e-9);
		}
	}
}

// 3.12: whether a window that comes up in another space does so next to one that is to be seen there and is not called itself.
static bool
stays_beside(int i, int from)
{
	while (from >= 0 && from < SC_MAX_NODES && sc_kind_attached(c.nodes[from].kind)) {
		from = c.nodes[from].parent;
	}
	const struct sc_node *f = from >= 0 && from < SC_MAX_NODES ? &c.nodes[from] : NULL;
	bool there = f && f->used && f->kind == SC_WINDOW && f->space == c.nodes[i].space && f->wanted && !f->min && told.in[from] == f->space;
	for (int k = 0; k < SC_MAX_NODES; k++) {
		there = there && !(told.called[k] && sc_together(&c, from, k));
	}
	return there;
}

// 3.12: windows have waited, and have got their place in another space now, the one that has come up first before the others.
static void
come_up_there(bool waited[SC_MAX_NODES])
{
	for (;;) {
		int i = -1;
		for (int k = 0; k < SC_MAX_NODES; k++) {
			i = waited[k] && (i < 0 || c.nodes[k].used_n < c.nodes[i].used_n) ? k : i;
		}
		if (i < 0) {
			return;
		}
		waited[i] = false;
		// The shell gives only new windows a place, so never one of a group. The others of the group may have taken it with them.
		told.called[i] = c.nodes[i].host >= 0 ? c.nodes[i].called : !stays_beside(i, told.from[i]);
		told.in[i] = c.nodes[i].space;
		HOLDS(c.nodes[i].called == told.called[i] || told.mixed);
	}
}

static void
heed(const char *call)
{
	bool along = c.brought != told.brought;
	last_call = call;
	for (int i = 0; i < nev; i++) {
		told_one(&ev[i]);
	}
	if (along) { // everything has come to the user (6.4, 3.12); the head may have moved since
		HOLDS(c.brought == told.brought + 1);
		told.circle[0] = c.stand[c.space].origin.p[0];
		told.circle[1] = c.stand[c.space].origin.p[2];
		told.front = sc_yaw_deg(c.stand[c.space].origin.q);
		told.brought = c.brought;
		times.brought++;
	} else if (c.mode == SC_MODE_OPEN && told.mode != SC_MODE_OPEN && c.stand[c.space].known && !told.known) { // nobody had been here
		told.circle[0] = c.head.p[0];
		told.circle[1] = c.head.p[2];
		told.front = c.front;
	} else if (c.space != told.space || c.stand[c.space].known != told.known) {
		told.front = c.front; // every space has its own
	}
	told.known = c.stand[c.space].known;
	if (told.mode == SC_MODE_OPEN && (c.mode != told.mode || c.space != told.space)) { // the user does not see the windows any more
		told.left[told.space] = c.have_head;
		memcpy(told.left_p[told.space], c.head.p, sizeof(told.left_p[0]));
		told.left_yaw[told.space] = sc_yaw_deg(c.head.q);
	}
	times.spaces += c.space != told.space;
	told.dead = c.press.active && c.press.dead;
	told.space = c.space;
	check_state();
	check_fixed();
	check_still(along);
	check_keyboard();
	bool waited[SC_MAX_NODES];
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		told.host[i] = n->used ? n->host : -1;
		told.large[i] = n->used && n->placed && n->law > 0 ? n->mpdp / n->law : 0;
		told.past[i] = told.host[i] >= 0 ? looks_past(n) : -1;
		memcpy(told.q[i], n->pose.q, sizeof(told.q[i]));
		bool there = n->used && n->kind == SC_WINDOW && n->placed;
		waited[i] = there && told.in[i] < 0 && n->space != c.space && !strstr(call, "sc_window_"); // else it is told after the call
		told.in[i] = there && !waited[i] ? n->space : -1;
		memcpy(told.stood[i], n->pose.p, sizeof(told.stood[i]));
		told.k[i] = n->k;
		told.fixed[i] = there && n->locked;
		told.called[i] = told.called[i] && n->used && n->placed && !(c.mode == SC_MODE_OPEN && c.have_head && n->space == c.space);
	}
	come_up_there(waited);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		HOLDS(!n->used || n->called == told.called[i] || told.mixed || !strstr(last_call, "step")); // it is told after the call
		told.from[i] = n->used && !n->placed ? n->from : -1;
	}
	told.mode = c.mode;
	told.moving = c.press.active && c.press.is_move ? c.press.target : -1;
	told.pressed = c.press.active;
	told.placing = c.have_head;
	told.head = c.head;
	told.focused = c.focus;
	if (c.focus >= 0) {
		memcpy(told.focused_p, c.nodes[c.focus].pose.p, sizeof(told.focused_p));
	}
	clear();
}

#define CALL(call) \
	do { \
		DO(call); \
		heed(#call); \
	} while (0)

static void
some_show(int i, int from)
{
	if (i >= 0 && i < SC_MAX_NODES && c.nodes[i].used) {
		told.open[i] = of_shell(c.nodes[i].kind);
	}
	CALL(sc_show(&c, i, from));
}

static void
some_hide(int i)
{
	if (i >= 0 && i < SC_MAX_NODES) {
		told.open[i] = false;
	}
	CALL(sc_hide(&c, i));
}

/*
 * The one who walks.
 */

// 3.1: windows wait until the user is in this space and it is open: they have come up or were called. The one that is in front then,
// the last one of all that are there, or -1 when none waits.
static int
waits(int space)
{
	int last = -1;
	bool any = false;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		if (n->used && n->kind == SC_WINDOW && n->wanted && !n->min && n->space == space) {
			any = any || !n->placed || told.called[i];
			last = last < 0 || n->used_n > c.nodes[last].used_n ? i : last;
		}
	}
	return any ? last : -1;
}

static struct
{
	double yaw, pitch, p[3], turn, tilt, go[3]; // the head and how it moves
	double rest, roll;                          // how high it looks by itself: more than 0 when the user lies down; how it is held
	int eyes_left, hand_left[2], ctrl_left[2];  // frames until something new is done
	int pinch_in;                               // frames until the right hand closes on what the eyes are on; -1: never
	double hand_v[2][3], at[2][3];              // where a controller points
	bool raised[2];
	bool with_ctrl;
	struct
	{
		int left, node;                  // frames; 0: the finger is only somewhere by the thumb
		double x, y, depth, vx, vy, v;   // where it is on the node, per frame
		double deepest;
		bool grab;                       // the hand closes when it is there
	} poke[2];
	int bar; // the one that a window which is being moved is brought to, or -1
	int blind; // for so many frames nobody sees the eyes
} body;

static int
any_node(bool visible) // -1: none
{
	int start_at = upto(SC_MAX_NODES);
	for (int k = 0; k < SC_MAX_NODES; k++) {
		int i = (start_at + k) % SC_MAX_NODES;
		if (visible ? c.nodes[i].visible : c.nodes[i].used) {
			return i;
		}
	}
	return -1;
}

static int
any_kind(enum sc_kind kind) // -1: none of them is visible
{
	int start_at = upto(SC_MAX_NODES);
	for (int k = 0; k < SC_MAX_NODES; k++) {
		int i = (start_at + k) % SC_MAX_NODES;
		if (c.nodes[i].visible && c.nodes[i].kind == kind) {
			return i;
		}
	}
	return -1;
}

static int
any(void) // sometimes one that does not exist
{
	return once_in(20) ? upto(SC_MAX_NODES + 4) - 2 : any_node(false);
}

// Something worth looking at: a button, a corner, a window, or nothing.
static void
target(double at[3])
{
	int i = once_in(8) ? -1 : once_in(2) ? any_kind(once_in(3) ? SC_WINDOW : SC_BAR) : any_node(true);
	if (i < 0) {
		direction(body.yaw + some(-50, 50), body.pitch + some(-40, 40), at);
		for (int k = 0; k < 3; k++) {
			at[k] = body.p[k] + 3 * at[k];
		}
		return;
	}
	const struct sc_node *n = &c.nodes[i];
	double x = some(-30, n->w_dp + 30), y = some(-30, n->h_dp + 30);
	if (n->nregions > 0 && !once_in(4)) {
		const struct sc_region *r = &n->regions[upto(n->nregions)];
		x = r->x + some(0, 1) * r->w;
		y = r->y + some(0, 1) * r->h;
	} else if (n->kind == SC_WINDOW && once_in(3)) {
		x = once_in(2) ? some(-28, 20) : n->w_dp + some(-20, 28);
		y = once_in(2) ? some(-28, 20) : n->h_dp + some(-20, 28);
	}
	point(i, x, y, at);
}

static void
body_head(double shake)
{
	const double roll[4] = {0, 0, sin(rad(body.roll / 2)), cos(rad(body.roll / 2))};
	body.pitch = fmin(fmax(body.pitch, -89), 98); // lying flat one sees a little beyond the point straight above
	head(body.p[0], body.p[1], body.p[2], body.yaw + shake, body.pitch);
	sc_qmul(in.head.q, roll, in.head.q);
}

static void
walk_head(void)
{
	if (once_in(150)) {
		bool still = !once_in(3);
		body.turn = still ? 0 : some(-1.5, 1.5);
		body.tilt = still ? 0 : some(-0.7, 0.7);
		for (int i = 0; i < 3; i++) {
			body.go[i] = still ? 0 : some(-0.01, 0.01);
		}
	}
	if (body.bar >= 0) {
		body.turn = body.tilt = body.go[0] = body.go[1] = body.go[2] = 0;
	} else if (once_in(3000)) {
		body.yaw = some(-180, 180);
		body.pitch = some(-60, 60);
		body.p[0] = some(-2, 2);
		body.p[2] = some(-2, 2);
	}
	body.yaw += body.turn;
	body.pitch += body.tilt - 0.01 * (body.pitch - body.rest);
	for (int i = 0; i < 3; i++) {
		body.p[i] += body.go[i];
	}
	body.p[1] = fmin(fmax(body.p[1], 0.8), 2);
	body_head(some(-0.02, 0.02));
	in.head_valid = in.head_valid ? !once_in(2000) : once_in(20);
}

static void
walk_eyes(void)
{
	if (body.eyes_left-- <= 0) {
		body.eyes_left = 15 + upto(30);
		target(eyes_at);
		in.gaze_valid = !once_in(12);
		body.pinch_in = once_in(4) ? -1 : 7 + upto(6);
		int b = once_in(12) ? any_kind(SC_BAR) : -1;
		if (b >= 0 && c.nodes[b].nregions == 2 && c.nodes[b].regions[1].kind == SC_R_MOVE) { // to take hold of it
			point(b, 150, 52, eyes_at);
			in.gaze_valid = true;
			body.turn = body.tilt = 0;
			body.pinch_in = 14;
			body.eyes_left = 40;
		} else if (c.dot_waits && c.nodes[c.dot_node].visible && !once_in(4)) { // the point that is asked for
			point(c.dot_node, c.dot_x, c.dot_y, eyes_at);
			in.gaze_valid = true;
			body.turn = body.tilt = 0;
			body.pinch_in = 30 + upto(20);
			body.eyes_left = 60;
		}
	}
	for (int i = 0; i < 3; i++) {
		in.gaze_o[i] = in.head.p[i];
		in.gaze_d[i] = eyes_at[i] - in.head.p[i] + some(-0.003, 0.003);
	}
	body.blind = once_in(4000) ? 250 + upto(200) : body.blind - (body.blind > 0);
}

// A window that is being moved goes to the bar of another one, waits there and is let go some time.
static bool
walk_to_bar(int h)
{
	struct sc_hand_in *s = &in.hand[h];
	const struct sc_press *p = &c.press;
	bool moves = p->active && p->is_move && p->hand == h && c.nodes[p->target].kind == SC_WINDOW && p->by != SC_BY_CTRL_LEFT &&
	             p->by != SC_BY_CTRL_RIGHT;
	if (!moves) {
		body.bar = moves || p->active ? body.bar : -1;
		return false;
	}
	if (body.bar < 0) {
		body.bar = once_in(10) ? any_kind(SC_BAR) : -1;
	}
	if (body.bar < 0 || body.bar == p->node || !c.nodes[body.bar].visible || once_in(400)) {
		body.bar = -1;
		return false;
	}
	struct sc_pose own, to;
	double m;
	sc_node_drawn(&c, p->node, &own, &m);
	sc_node_drawn(&c, body.bar, &to, &m);
	double part = dist(own.p, in.head.p) / dist(to.p, in.head.p), gain = fmax(p->gain, 1);
	for (int i = 0; i < 3; i++) {
		double way = in.head.p[i] + (to.p[i] - in.head.p[i]) * part - own.p[i];
		s->pinch_p[i] += fmin(fmax(way / gain, -0.02), 0.02) + body.go[i];
	}
	s->tracked = true;
	s->pinch_m = told.joined && once_in(40) ? 0.06 : 0.005;
	body.hand_left[h] = 5;
	return true;
}

static void
walk_hand(int h)
{
	struct sc_hand_in *s = &in.hand[h];
	if (walk_to_bar(h)) {
		return;
	}
	if (h == 1 && c.press.active && !c.press.is_zoom && c.nodes[c.press.node].kind == SC_WINDOW && once_in(60)) {
		in.hand[1 - c.press.hand % 2].tracked = true; // the other hand comes as well
		in.hand[1 - c.press.hand % 2].pinch_m = in.hand[1 - c.press.hand % 2].pinch_m < 0.04 ? 0.06 : 0.005;
		body.hand_left[1 - c.press.hand % 2] = 5 + upto(40);
	}
	if (h == 1 && body.pinch_in >= 0 && body.pinch_in-- == 0) {
		// What the eyes are on is meant: closed, held or pulled, opened.
		s->tracked = true;
		s->pinch_m = 0.005;
		bool bar = c.hover_node >= 0 && c.nodes[c.hover_node].kind == SC_BAR && c.hover_region >= 0 &&
		           c.nodes[c.hover_node].regions[c.hover_region].kind == SC_R_MOVE;
		body.hand_left[h] = bar ? 60 + upto(100) : once_in(4) ? 55 + upto(40) : 3 + upto(20);
		body.eyes_left = body.hand_left[h] + 4;
		bool still = !once_in(3) && !bar;
		for (int i = 0; i < 3; i++) {
			body.hand_v[h][i] = still ? 0 : some(-0.01, 0.01);
		}
	} else if (h == 1 && body.pinch_in > 0) {
		s->pinch_m = 0.06;
	} else if (body.hand_left[h]-- <= 0) {
		body.hand_left[h] = 1 + upto(once_in(4) ? 90 : 25);
		s->pinch_m = once_in(8) ? some(0, 0.05) : once_in(2) ? 0.005 : 0.06;
		s->tracked = !once_in(15);
		bool still = once_in(2);
		for (int i = 0; i < 3; i++) {
			body.hand_v[h][i] = still ? 0 : some(-0.012, 0.012);
		}
		if (once_in(6)) {
			body.raised[h] = !body.raised[h];
			if (body.raised[h]) {
				double b[3], to[3];
				raise_palm(h, some(0.3, 0.6), (h ? -1 : 1) * some(0, 20), some(-20, 20), b, to);
				double back[3];
				for (int i = 0; i < 3; i++) {
					back[i] = s->palm_p[i] - in.head.p[i]; // it was raised for a head that looks along -Z
				}
				taken_along(((const double[3]){0, 0, 0}), body.yaw, in.head.p, back, s->palm_p);
				taken_along(((const double[3]){0, 0, 0}), body.yaw, ((const double[3]){0, 0, 0}), s->palm_n, s->palm_n);
				body.hand_left[h] = 30 + upto(90);
				memset(body.hand_v[h], 0, sizeof(body.hand_v[h]));
				if (once_in(2)) {
					memcpy(eyes_at, s->palm_p, sizeof(eyes_at));
					body.eyes_left = 90;
					in.gaze_valid = true;
				}
			}
			s->palm_valid = body.raised[h];
		}
	}
	for (int i = 0; i < 3; i++) {
		if (once_in(400)) {
			s->pinch_p[i] = in.head.p[i] + some(-0.6, 0.6);
		}
		s->pinch_p[i] += body.hand_v[h][i] + body.go[i];
		if (fabs(s->pinch_p[i] - in.head.p[i]) > 0.7) {
			body.hand_v[h][i] = 0;
			s->pinch_p[i] += 0.05 * (in.head.p[i] - s->pinch_p[i]);
		}
	}
}

// The tip of the index finger: by the thumb, or on its way into something and out of it again.
static void
walk_finger(int h)
{
	struct sc_hand_in *s = &in.hand[h];
	s->tip_valid = !once_in(60);
	if (body.poke[h].left > 0 && !c.nodes[body.poke[h].node].visible) {
		body.poke[h].left = 0;
	}
	int i;
	if (body.poke[h].left == 0 && once_in(60) && (i = any_node(true)) >= 0) {
		const struct sc_node *n = &c.nodes[i];
		double x = some(-20, n->w_dp + 20), y = some(-20, n->h_dp + 20);
		if (n->nregions > 0 && !once_in(5)) {
			const struct sc_region *r = &n->regions[upto(n->nregions)];
			x = r->x + some(0, 1) * r->w;
			y = r->y + some(0, 1) * r->h;
		}
		body.poke[h].left = 20 + upto(100);
		body.poke[h].node = i;
		body.poke[h].x = x;
		body.poke[h].y = y;
		body.poke[h].depth = once_in(6) ? some(-0.03, 0) : some(0.01, 0.05);
		body.poke[h].v = -some(0.02, 0.6) * FRAME;
		body.poke[h].vx = once_in(3) ? some(-12, 12) : 0;
		body.poke[h].vy = once_in(3) ? some(-12, 12) : 0;
		body.poke[h].deepest = some(-0.04, 0.02);
		body.poke[h].grab = once_in(3);
		if (!once_in(5)) {
			point(i, x + some(-60, 60), y + some(-60, 60), eyes_at);
			body.eyes_left = body.poke[h].left;
			in.gaze_valid = true;
		}
		s->pinch_m = 0.06;
	}
	if (body.poke[h].left == 0) {
		for (int k = 0; k < 3; k++) {
			s->tip[k] = s->pinch_p[k] + some(-0.03, 0.03);
		}
		return;
	}
	body.poke[h].left--;
	body.poke[h].depth += body.poke[h].v;
	if (body.poke[h].v < 0 && body.poke[h].depth < body.poke[h].deepest) {
		body.poke[h].v = once_in(3) ? 0 : once_in(2) ? some(0.02, 0.6) * FRAME : 0.0001;
		s->pinch_m = body.poke[h].grab ? 0.005 : s->pinch_m;
	}
	if (body.poke[h].depth > 0.06) {
		body.poke[h].v = -some(0.02, 0.6) * FRAME; // once more
	}
	body.poke[h].x += body.poke[h].vx;
	body.poke[h].y += body.poke[h].vy;
	above(body.poke[h].node, body.poke[h].x, body.poke[h].y, body.poke[h].depth, s->tip);
	above(body.poke[h].node, body.poke[h].x, body.poke[h].y, body.poke[h].depth + (body.poke[h].grab ? 0.005 : 0.03), s->pinch_p);
	s->tracked = !once_in(300);
	s->pinch_m = s->pinch_m < 0.02 && once_in(20) ? 0.06 : s->pinch_m;
	body.hand_left[h] = 3;
	body.pinch_in = h == 1 ? -1 : body.pinch_in;
}

static void
walk_ctrl(int h)
{
	struct sc_ctrl_in *s = &in.ctrl[h];
	if (body.ctrl_left[h]-- <= 0) {
		body.ctrl_left[h] = 1 + upto(40);
		s->tracked = body.with_ctrl && !once_in(6);
		s->trigger = once_in(3) ? some(0, 1) : once_in(2);
		s->stick_y = once_in(3) ? some(-1, 1) : 0;
		if (!once_in(3)) {
			target(body.at[h]);
		}
	}
	if (s->tracked) {
		const double p[3] = {in.head.p[0] + (h ? 0.25 : -0.25), in.head.p[1] - 0.4, in.head.p[2]};
		aim(h, p, body.at[h]);
	}
}

// Now and then something that no device should send.
static void
walk_nonsense(void)
{
	static const double odd[] = {NAN, INFINITY, -INFINITY, 1e200, 0};
	double *const number[] = {&in.head.p[1], &in.head.q[3], &in.gaze_d[2], &in.hand[0].pinch_m, &in.hand[1].pinch_p[1],
	                          &in.hand[0].palm_n[0], &in.hand[0].tip[1], &in.ctrl[1].aim.q[1], &in.ctrl[0].trigger, &in.ctrl[1].stick_y};
	int k = upto(COUNT(number));
	double was = *number[k];
	*number[k] = odd[upto(COUNT(odd))];
	DO(sc_step(&c, &in));
	*number[k] = was;
	heed("a step with nonsense");
}

static void
some_regions(int i)
{
	static struct sc_region r[SC_MAX_REGIONS];
	int n = once_in(10) ? upto(SC_MAX_REGIONS + 1) : 1 + upto(8);
	double w = c.nodes[i].w_dp, h = c.nodes[i].h_dp;
	for (int k = 0; k < n; k++) {
		memset(&r[k], 0, sizeof(r[k]));
		snprintf(r[k].name, sizeof(r[k].name), "r%d", upto(12));
		r[k].kind = once_in(3) ? (enum sc_region_kind)upto(SC_R_KINDS) : SC_R_BUTTON;
		r[k].w = some(0, w);
		r[k].h = some(0, h);
		r[k].x = some(0, w - r[k].w);
		r[k].y = some(0, h - r[k].h);
	}
	// Two regions of the same name are one that the shell has declared twice; the engine takes the first.
	for (int k = 0; k < n; k++) {
		for (int j = 0; j < k; j++) {
			if (!strcmp(r[k].name, r[j].name)) {
				snprintf(r[k].name, sizeof(r[k].name), "r%d", 100 + k);
			}
		}
	}
	CALL(sc_node_regions(&c, i, r, n));
}

static void
some_node(void)
{
	static int number;
	char id[SC_NAME];
	enum sc_kind kind = once_in(3) ? SC_WINDOW : (enum sc_kind)upto(SC_KINDS);
	snprintf(id, sizeof(id), "%s:%d", sc_kind_name(kind), number++ % 200);
	int i = sc_node_add(&c, id, kind);
	if (i < 0) {
		return;
	}
	heed("sc_node_add");
	CALL(sc_node_size(&c, i, once_in(20) ? 1 : some(50, 1400), once_in(20) ? 1 : some(30, 900)));
	if (kind != SC_WINDOW) {
		some_regions(i);
		CALL(sc_node_attach(&c, i, any(), some(0, 400), some(0, 300), (enum sc_align)upto(2), 20));
		some_show(i, any());
		return;
	}
	CALL(sc_window_place(&c, i, any()));
	snprintf(id, sizeof(id), "bar%d", number++ % 200);
	int b = sc_node_add(&c, id, SC_BAR);
	if (b >= 0) {
		heed("sc_node_add");
		CALL(sc_node_size(&c, b, 300, 104));
		region(b, "r0", SC_R_BUTTON, 0, 24, 102, 56);
		region(b, "r1", SC_R_MOVE, 102, 24, 96, 56);
		CALL(sc_node_attach(&c, b, i, 0, 0, SC_BELOW, 0));
		some_show(b, -1);
	}
}

// Now the user is there. called: it was called, so it is seen as well
static void
check_waited(int i, bool called)
{
	if (i >= 0 && c.have_head && c.nodes[i].visible && !told.mixed) {
		HOLDS(!covered(i) && !c.nodes[i].called && (!called || sc_in_view(&c.head, &c.nodes[i].pose)));
	}
}

// 3.12: windows that were brought along are seen: the one with the focus, or another one of its group.
static void
check_brought(unsigned long before)
{
	int all[SC_GROUP], n = c.focus >= 0 ? sc_members(&c, c.focus, all) : 0;
	bool seen = n == 0 || c.nodes[c.focus].locked;
	for (int k = 0; k < n; k++) {
		seen = seen || sc_in_view(&c.head, &c.nodes[all[k]].pose);
	}
	HOLDS(c.brought == before || seen || told.mixed);
}

// 3.12: whether the user is somewhere else than when they saw this space last.
static bool
has_moved(int space)
{
	const struct sc_stand *s = &c.stand[space];
	double now = sc_yaw_deg(c.head.q);
	bool any = false, same_way = told.left[space] && fabs(remainder(now - told.left_yaw[space], 360)) <= 40 + 1e-9;
	if (!c.have_head) {
		return false;
	}
	if (s->known && dist(c.head.p, s->origin.p) > 0.5 && !(told.left[space] && dist(c.head.p, told.left_p[space]) <= 0.5)) {
		return true;
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		double yaw, elev;
		bool hidden = space == c.space && c.only >= 0 && !sc_together(&c, i, c.only); // the focus view goes on
		if (n->used && n->kind == SC_WINDOW && n->placed && !n->min && n->space == space && !hidden) {
			seen_at(n->pose.p, &yaw, &elev);
			if ((!n->locked || same_way) && fabs(remainder(yaw - now, 360)) <= 40 + 1e-9) {
				return false;
			}
			any = any || !n->locked;
		}
	}
	return any;
}

// ... and what stands here still does when the user comes back, or puts the headset on again, without having gone anywhere. was: before
static void
check_stands(const struct sc_node *was)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		bool stands = n->used && n->kind == SC_WINDOW && n->space == c.space;
		for (int k = 0; k < SC_MAX_NODES; k++) { // unless it had no place, or one of its group (that is minimised, or it would have waited)
			stands = stands && (was[k].placed || !sc_together(&c, i, k));
		}
		HOLDS(!stands || told.mixed || dist(n->pose.p, was[i].pose.p) < 1e-9);
	}
}

// ... unless one of them is called to the front there (3.1). Then the others are where the user sees them all the same, nearer or farther.
static void
check_beside(const struct sc_node *was)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &c.nodes[i];
		if (n->used && n->kind == SC_WINDOW && n->space == c.space && n->host < 0 && was[i].placed && !was[i].called && !told.mixed) {
			double in = 0;
			for (int k = 0; k < 3; k++) {
				in += (n->pose.p[k] - c.head.p[k]) * (was[i].pose.p[k] - c.head.p[k]);
			}
			HOLDS(in > (1 - 1e-9) * dist(n->pose.p, c.head.p) * dist(was[i].pose.p, c.head.p));
		}
	}
}

static void
some_space(int space)
{
	int i = waits(space);
	bool called = i >= 0 && told.called[i], goes = space >= 1 && space <= SC_MAX_SPACE && space != c.space && c.mode == SC_MODE_OPEN;
	bool along = goes && has_moved(space);
	unsigned long brought = c.brought;
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	bool pressed = c.press.active;
	CALL(sc_space(&c, space));
	HOLDS((c.brought != brought) == along);
	check_waited(i, called);
	check_brought(brought);
	if (!along && goes && c.have_head && !pressed) {
		(i < 0 ? check_stands : check_beside)(was);
	}
}

static void
some_mode(enum sc_mode mode)
{
	int i = waits(c.space);
	bool called = i >= 0 && told.called[i], along = mode == SC_MODE_OPEN && c.mode != mode && has_moved(c.space);
	unsigned long brought = c.brought;
	enum sc_mode before = c.mode;
	struct sc_node was[SC_MAX_NODES];
	memcpy(was, c.nodes, sizeof(was));
	bool pressed = c.press.active;
	CALL(sc_set_mode(&c, mode));
	HOLDS((c.brought != brought) == along);
	HOLDS(c.mode == before || (!c.press.active && !c.palm_down)); // 4.4: a press belongs to the time in which it has begun
	check_waited(i, called);
	check_brought(brought);
	if (!along && i < 0 && !pressed) {
		check_stands(was);
	} else if (!along && mode == SC_MODE_OPEN && before != mode && c.have_head && !pressed) {
		check_beside(was);
	}
}

// A window has been called to the front. When nobody can tell now whether the user sees it, that is looked after when the user is there.
static void
was_called(int i)
{
	bool there = i >= 0 && i < SC_MAX_NODES && c.nodes[i].used && c.nodes[i].kind == SC_WINDOW && c.nodes[i].wanted;
	if (there && c.nodes[i].space == c.space && (c.mode != SC_MODE_OPEN || !c.have_head)) {
		told.called[i] = true;
	}
	check_called(i);
}

static void
some_window_space(int i, int space, int from)
{
	bool comes = i >= 0 && i < SC_MAX_NODES && c.nodes[i].space != c.space && space == c.space;
	if (space == c.space && once_in(2)) {
		CALL(sc_window_fetch(&c, i, from));
	} else {
		CALL(sc_window_space(&c, i, space));
	}
	if (comes) {
		was_called(i);
	}
}

// What a window is opened or called from. One of a group does not come from another window: that says how a single one is turned (3.1).
static int
some_from(int i)
{
	int from = any(), to = from;
	while (to >= 0 && to < SC_MAX_NODES && sc_kind_attached(c.nodes[to].kind)) {
		to = c.nodes[to].parent;
	}
	bool group = i >= 0 && i < SC_MAX_NODES && c.nodes[i].used && c.nodes[i].host >= 0;
	return group && to >= 0 && to < SC_MAX_NODES && c.nodes[to].kind == SC_WINDOW ? -1 : from;
}

// What the third batch has brought: spaces, groups, the lock, the setup.
static void
some_new_call(int i)
{
	int with = once_in(3) ? any() : any_kind(SC_WINDOW), alone[SC_GROUP];
	double p[6], worst;
	switch (upto(17)) {
	case 0: some_space(once_in(10) ? upto(130) - 10 : 1 + upto(4)); break;
	case 1: some_space(1); break;
	case 2: some_window_space(i, once_in(10) ? upto(130) - 10 : 1 + upto(4), -1); break;
	case 3: some_window_space(i, c.space, some_from(i)); break;
	case 4:
	case 5:
	case 6: {
		i = once_in(4) ? i : any_kind(SC_WINDOW);
		bool can = sc_can_join(&c, i, with);
		int host = i >= 0 && i < SC_MAX_NODES ? c.nodes[i].host : -1;
		CALL(sc_window_join(&c, i, with));
		HOLDS(can ? sc_together(&c, i, with) && c.nodes[i].host >= 0 : i < 0 || i >= SC_MAX_NODES || c.nodes[i].host == host);
		HOLDS(!can || dist(c.nodes[i].centre, c.head.p) < 1e-12);
		times.joined += can;
		break;
	}
	case 7:
		CALL(sc_window_split(&c, i));
		HOLDS(i < 0 || i >= SC_MAX_NODES || !c.nodes[i].used || sc_members(&c, i, alone) == 1);
		break;
	case 8:
	case 9: CALL(sc_window_stack(&c, i, once_in(2))); break;
	case 10: {
		const double centre[3] = {some(-1, 1), once_in(5) ? NAN : some(1, 2), some(-1, 1)};
		CALL(sc_window_seat(&c, i, with, upto(4) - 1, once_in(2), once_in(2) ? centre : NULL));
		break;
	}
	case 11: {
		some_mode((enum sc_mode)(once_in(10) ? upto(9) - 3 : upto(SC_MODES)));
		times.modes += c.mode != SC_MODE_OPEN;
		break;
	}
	case 12:
		i = sc_node_kind(&c, SC_SETUP) >= 0 && !once_in(5) ? sc_node_kind(&c, SC_SETUP) : i;
		if (!c.measuring) {
			CALL(sc_set_mode(&c, once_in(5) ? c.mode : SC_MODE_SETUP)); // in another one its panel is not to be seen
			some_show(i, -1);
			CALL(sc_dots_begin(&c));
		}
		for (int k = 0; k < SC_DOTS; k++) {
			c.dot_ok[k] = c.dot_ok[k] || (c.dot_ok[0] && once_in(2)); // as if they had been measured one after the other
		}
		CALL(sc_dot(&c, upto(SC_DOTS + 1), i, some(-10, 800), some(-10, 600)));
		break;
	case 13: {
		int which;
		bool good = sc_dots_fit(&c, p, &worst, &which);
		HOLDS(which >= -1 && which < SC_DOTS && isfinite(worst) && worst >= 0 && (!good || which == -1));
		for (int k = 0; k < 6 && good; k++) {
			HOLDS(fabs(p[k]) <= (k % 3 ? 0.35 : 15));
		}
		break;
	}
	case 14:
		for (int k = 0; k < 6; k++) {
			c.cfg.eyes[k] = once_in(3) ? 0 : k % 3 ? some(-0.05, 0.05) : some(-1, 1);
		}
		break;
	case 15:
		if (once_in(4)) {
			int space = once_in(10) ? upto(130) - 10 : 5 + upto(4);
			for (int k = 0; k < SC_MAX_NODES; k++) {
				told.mixed = told.mixed || (space != c.space && c.nodes[k].used && c.nodes[k].kind == SC_WINDOW && c.nodes[k].space == space);
			}
			int old = c.space;
			bool left = told.left[old];
			double left_yaw = told.left_yaw[old];
			memcpy(p, told.left_p[old], sizeof(told.left_p[old]));
			CALL(sc_space_name(&c, space));
			if (c.space != old) { // it is the same one
				told.left[old] = false;
				told.left[c.space] = left;
				memcpy(told.left_p[c.space], p, sizeof(told.left_p[old]));
				told.left_yaw[c.space] = left_yaw;
			}
		}
		break;
	default: {
		int space = once_in(10) ? upto(130) - 10 : 1 + upto(5);
		double front = some(-180, 180);
		const double left[4] = {in.head.p[0], in.head.p[1], in.head.p[2], some(-180, 180)};
		DO(sc_set_stand(&c, space, in.head.p, some(-180, 180), front, once_in(2) ? left : NULL));
		told.front = space == c.space ? front : told.front;
		if (space >= 1 && space <= SC_MAX_SPACE) {
			told.left[space] = c.stand[space].left;
			memcpy(told.left_p[space], c.stand[space].left_p, sizeof(told.left_p[space]));
			told.left_yaw[space] = c.stand[space].left_yaw;
		}
		heed("sc_set_stand");
		break;
	}
	}
}

static void
turn_key(enum sc_key key, bool down, double t)
{
	if (down && once_in(10)) {
		CALL(sc_room(&c, true, SC_BY_KEY));
	}
	bool pressed = down && !c.keys[key].down && (key == SC_KEY_CROWN || key == SC_KEY_FUNCTION);
	CALL(sc_key(&c, key, down, t));
	// 6.2: that ends the room view, whatever else there is. Only points come first, and only a toast with one could be seen now.
	HOLDS(!pressed || !c.room || (c.measuring && (c.dot_node < 0 || c.nodes[c.dot_node].visible)));
}

static void
some_call(void)
{
	int i = any();
	if (once_in(3)) { // the shell takes its dialogs away again, and nobody looks at the room, at points or at a lock for ever
		static const enum sc_kind modal[] = {SC_DIALOG, SC_POWER, SC_PIN};
		i = any_kind(modal[upto(3)]);
		if (i >= 0) {
			some_hide(i);
		} else if (once_in(3)) {
			CALL(sc_room(&c, false, SC_BY_PROGRAM));
		} else if (once_in(3)) {
			CALL(sc_dots_end(&c));
		} else if (once_in(2)) {
			some_mode(SC_MODE_OPEN);
		}
		return;
	}
	if (once_in(4)) {
		some_new_call(i);
		return;
	}
	switch (upto(27)) {
	case 0: some_show(i, any()); break;
	case 1: CALL(sc_toast_always(&c, i, once_in(2))); // fall through
	case 2:
	case 3: some_show(i, once_in(2) ? any_node(true) : -1); break;
	case 4:
	case 5: some_hide(i); break;
	case 6: {
		int from = some_from(i);
		CALL(sc_window_place(&c, i, from));
		bool there = i >= 0 && i < SC_MAX_NODES && c.nodes[i].used && c.nodes[i].kind == SC_WINDOW && c.nodes[i].space != c.space;
		if (i >= 0 && i < SC_MAX_NODES) { // it has a new place, or will have one; nobody has seen it in that space yet (3.12)
			told.called[i] = false;
			told.called[i] = there && c.nodes[i].placed && !stays_beside(i, from);
		}
		check_called(i);
		HOLDS(!there || !c.nodes[i].placed || !covered_there(i));
		break;
	}
	case 7:
		if (once_in(2)) {
			CALL(sc_window_min(&c, i, true));
		} else {
			CALL(sc_window_min(&c, i, false));
			was_called(i);
		}
		break;
	case 8: {
		int from = some_from(i);
		CALL(sc_window_raise(&c, i, from));
		was_called(i);
		break;
	}
	case 9: CALL(sc_window_lock(&c, i, once_in(2))); break;
	case 10: {
		int was = c.only, had = c.focus;
		CALL(sc_window_only(&c, once_in(2) ? i : -1));
		if (c.only >= 0 && c.only != was) {
			was_called(had >= 0 && sc_together(&c, had, i) ? had : i); // 3.13: the focus stays in the group
		}
		break;
	}
	case 11: {
		struct sc_pose pose = {.p = {some(-3, 3), some(0, 3), some(-3, 3)}, .q = {some(-1, 1), some(-1, 1), some(-1, 1), some(-1, 1)}};
		CALL(sc_window_set(&c, i, &pose, some(-0.1, 3)));
		break;
	}
	case 12: CALL(sc_node_size(&c, i, once_in(10) ? 1 : some(-10, 6000), once_in(10) ? 1 : some(-10, 1200))); break;
	case 13:
		if (i >= 0 && i < SC_MAX_NODES && c.nodes[i].used && c.nodes[i].kind != SC_WINDOW) {
			some_regions(i);
		}
		break;
	case 14: CALL(sc_node_attach(&c, i, any(), some(0, 400), some(0, 300), (enum sc_align)upto(2), some(0, 40))); break;
	case 15:
		if (once_in(3)) {
			CALL(sc_node_remove(&c, i));
		}
		break;
	case 16:
	case 17: some_node(); break;
	case 18:
		if (c.mode != SC_MODE_OPEN) { // the key that is lit
			turn_key(SC_KEY_CROWN, true, now);
			turn_key(SC_KEY_CROWN, false, now + 0.01);
			break;
		}
		turn_key((enum sc_key)upto(SC_KEYS), once_in(2), now + some(-0.02, 0.02));
		break;
	case 19: turn_key(once_in(2) ? SC_KEY_CROWN : SC_KEY_FUNCTION, once_in(2), now); break;
	case 20: CALL(sc_crown_turn(&c, some(-0.3, 0.3), now)); break;
	case 21: CALL(sc_home(&c, SC_BY_PROGRAM)); break;
	case 22:
		if (once_in(4)) {
			CALL(sc_recenter(&c, SC_BY_PROGRAM));
		}
		break;
	case 23:
		if (once_in(4)) {
			CALL(sc_room(&c, once_in(4), SC_BY_PROGRAM));
		}
		break;
	case 24: CALL(sc_set_immersion(&c, some(-0.5, 1.5))); break;
	case 25: {
		bool on = once_in(2);
		told.front = on && !c.scenery ? sc_yaw_deg(c.head.q) : told.front;
		CALL(sc_set_scenery(&c, on));
		break;
	}
	default:
		c.cfg.window_k = once_in(2) ? 0.839 : 1.0;
		c.cfg.pointing = once_in(5) ? SC_POINT_HEAD : SC_POINT_EYES;
		c.cfg.palm = !once_in(5);
		c.cfg.pinch_close_m = once_in(2) ? 0.015 : 0.010;
		break;
	}
}

// Nothing changes its place by accident: only by a movement of the user, by a call or by a reset of the view.
static void
check_places(const struct sc_node before[SC_MAX_NODES])
{
	bool all = false, panel = false, focus = false, held[SC_MAX_NODES] = {false}, sized[SC_MAX_NODES] = {false};
	for (int i = 0; i < nev; i++) {
		focus = focus || ev[i].type == SC_EV_FOCUS; // after which the keyboard goes to its place again
		all = all || (ev[i].type == SC_EV_ACTION && ev[i].action == SC_ACT_RECENTER);
		panel = panel || (ev[i].type == SC_EV_SHOWN && sc_kind_exclusive(c.nodes[ev[i].node].kind) && ev[i].flag);
	}
	for (int i = 0; i < nev; i++) {
		if (ev[i].type == SC_EV_WINDOW_MOVE) {
			held[ev[i].node] = true;
			double d = dist(c.nodes[ev[i].node].pose.p, c.head.p);
			bool keyboard = c.nodes[ev[i].node].kind == SC_KEYBOARD;
			HOLDS(ev[i].phase != SC_END || all || (keyboard ? focus || (d > 0.3 - 1e-9 && d < 1 + 1e-9) : d > 0.45 - 1e-9 && d < 6 + 1e-9));
			HOLDS(ev[i].phase != SC_END || all || dist(c.nodes[ev[i].node].centre, c.head.p) < 1e-12); // 3.13
			HOLDS(keyboard || all || (d > 0.40 && d < 6.5));
		} else if (ev[i].type == SC_EV_WINDOW_RESIZE) {
			sized[ev[i].node] = true;
		}
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *a = &before[i], *b = &c.nodes[i];
		// One of its group is moved or gets another size (3.13), or is held still while the others come round to the user.
		bool with = c.press.active && c.press.is_move && b->host >= 0 && sc_together(&c, i, c.press.target);
		for (int k = 0; k < SC_MAX_NODES; k++) {
			with = with || (b->host >= 0 && (held[k] || sized[k] || before[k].k != c.nodes[k].k) && sc_together(&c, i, k));
		}
		if (!b->used || !b->placed || !a->placed) {
			continue;
		}
		HOLDS(sized[i] || (a->w_dp == b->w_dp && a->h_dp == b->h_dp));
		if (b->kind == SC_WINDOW || b->kind == SC_DOCK) {
			bool same = !memcmp(&a->pose, &b->pose, sizeof(a->pose));
			HOLDS(same || all || held[i] || with || (b->kind == SC_DOCK && panel));
		}
	}
}

static void
walk_step(void)
{
	static struct sc_node before[SC_MAX_NODES];
	walk_head();
	walk_eyes();
	for (int h = 0; h < 2; h++) {
		walk_hand(h);
		walk_finger(h);
		walk_ctrl(h);
	}
	in.gaze_valid = in.gaze_valid && !body.blind;
	bool known = c.have_head;
	double front = c.stand[c.space].front;
	memcpy(before, c.nodes, sizeof(before));
	double t = c.t;
	in.t = now += once_in(500) ? some(0, 0.6) : once_in(100) ? 0 : some(0.010, 0.015);
	DO(sc_step(&c, &in));
	last_call = "a step";
	if (known) {
		check_places(before);
	} else if (c.have_head) {
		told.circle[0] = in.head.p[0];
		told.circle[1] = in.head.p[2];
		told.front = told.known ? front : sc_yaw_deg(in.head.q);
	}
	heed("a step");
	check_circle(c.t - t);
	struct sc_draw d[SC_MAX_NODES];
	int n = sc_draw_list(&c, d, SC_MAX_NODES);
	check_order(d, n);
	check_pick(d, n, c.ray_o, c.ray_d);
	double at[3], v[3];
	target(at);
	for (int i = 0; i < 3; i++) {
		v[i] = at[i] - in.head.p[i];
	}
	check_pick(d, n, in.head.p, v);
	if (once_in(300)) {
		walk_nonsense();
	}
	if (once_in(body.bar < 0 ? 12 : 200)) { // what takes a second is left alone for most of it
		some_call();
	}
}

/*
 * No dead ends: whatever has happened, a user who sits down calmly gets to everything with the crown and a pinch.
 */

static void
calm(double seconds)
{
	double end = now + seconds;
	while (now < end) {
		double t = c.t;
		in.t = now += FRAME;
		for (int i = 0; i < 3; i++) {
			in.gaze_o[i] = in.head.p[i];
			in.gaze_d[i] = eyes_at[i] - in.head.p[i];
		}
		DO(sc_step(&c, &in));
		heed("a calm step");
		check_circle(c.t - t);
	}
}

static void
face(const double at[3]) // turns the head there
{
	double v[3];
	for (int i = 0; i < 3; i++) {
		v[i] = at[i] - in.head.p[i];
	}
	head(in.head.p[0], in.head.p[1], in.head.p[2], deg(atan2(-v[0], -v[2])), deg(atan2(v[1], hypot(v[0], v[2]))));
	calm(1);
}

static void
crown(void)
{
	CALL(sc_key(&c, SC_KEY_CROWN, true, now));
	calm(0.1);
	CALL(sc_key(&c, SC_KEY_CROWN, false, now));
	calm(0.5);
}

// Nobody is locked out (6.9) or stuck in the first use (6.10). The number pad or the page is there, and a pinch presses the
// button that the user looks at, or turns the head to. Without eyes and hands the crown presses that one.
static void
get_through(enum sc_mode mode, enum sc_kind kind)
{
	CALL(sc_dots_end(&c));
	CALL(sc_set_mode(&c, mode));
	c.cfg.pointing = mode == SC_MODE_SETUP ? SC_POINT_HEAD : SC_POINT_EYES;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		enum sc_kind k = c.nodes[i].kind;
		if (c.nodes[i].used && (k == kind || k == SC_POWER || k == SC_VOLUME || k == SC_MENU)) {
			some_hide(i); // there is only one pad, a menu takes the first press for itself, and the others go by themselves
		}
	}
	int pad = sc_node_kind(&c, kind);
	if (pad < 0) {
		pad = sc_node_add(&c, "the way through", kind);
		if (pad < 0) {
			return; // the table is full
		}
		heed("sc_node_add");
	}
	CALL(sc_node_size(&c, pad, 420, 508));
	CALL(sc_node_regions(&c, pad, NULL, 0));
	region(pad, "key:5", SC_R_BUTTON, 156, 252, 108, 64);
	some_show(pad, -1);
	hand_at(1, in.head.p[0], in.head.p[1] - 0.7, in.head.p[2]);
	calm(1.5);
	if (c.room) {
		crown();
	}
	HOLDS(c.nodes[pad].visible);
	point(pad, 210, 284, eyes_at);
	face(eyes_at);
	int clicks = times.clicks, chosen = times.chosen;
	pinch(1, true);
	calm(0.1);
	pinch(1, false);
	calm(0.1);
	HOLDS(times.clicks == clicks + 1 && c.hover_node == pad);
	in.gaze_valid = in.hand[1].tracked = false;
	calm(1);
	crown();
	HOLDS(times.chosen == chosen + 1 && c.hover_node == pad);
	in.gaze_valid = in.hand[1].tracked = true;
}

static void
rescue(void)
{
	// The hands sink, the controllers are put away, the keys are let go; the shell answers its dialogs.
	memset(in.ctrl, 0, sizeof(in.ctrl));
	in.head_valid = in.gaze_valid = true;
	in.hand[0].tracked = in.hand[0].palm_valid = in.hand[1].palm_valid = body.raised[0] = body.raised[1] = false;
	in.hand[1].tip_valid = false;
	body.poke[0].left = body.poke[1].left = 0;
	hand_at(1, in.head.p[0] + 0.2, in.head.p[1] - 0.35, in.head.p[2] - 0.3);
	pinch(1, false);
	memset(c.cfg.eyes, 0, sizeof(c.cfg.eyes));
	body.pitch = body.rest > 0 ? body.rest + some(-20, 5) : some(-30, 40);
	body_head(0);
	for (int k = 0; k < SC_KEYS; k++) {
		CALL(sc_key(&c, (enum sc_key)k, false, now));
	}
	get_through(SC_MODE_SETUP, SC_SETUP);
	get_through(SC_MODE_SHUT, SC_PIN);
	CALL(sc_set_mode(&c, SC_MODE_OPEN));
	hand_at(1, in.head.p[0] + 0.2, in.head.p[1] - 0.35, in.head.p[2] - 0.3);
	body_head(0);
	direction(body.yaw, body.pitch, eyes_at);
	for (int i = 0; i < 3; i++) {
		eyes_at[i] = in.head.p[i] + 3 * eyes_at[i];
	}
	calm(1);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (c.nodes[i].used && (sc_kind_headed(c.nodes[i].kind) || c.nodes[i].kind == SC_KEYBOARD)) {
			some_hide(i); // these may be in front of everything; they go by themselves or have a button for it
		}
	}
	int l = sc_node_kind(&c, SC_LIBRARY);
	if (l < 0) {
		l = sc_node_add(&c, "the library", SC_LIBRARY);
		if (l < 0) {
			return; // the table is full
		}
		heed("sc_node_add");
	}
	CALL(sc_node_size(&c, l, 1128, 880));
	CALL(sc_node_regions(&c, l, NULL, 0));
	region(l, "app:0", SC_R_BUTTON, 500, 60, 120, 134);
	int presses = 0;
	while (!(c.nodes[l].visible && sc_in_view(&in.head, &c.nodes[l].pose)) && presses++ < 4) {
		crown();
	}
	HOLDS(presses <= 3);
	int before = times.clicks;
	for (int k = 0; k < 3 && !(times.clicks == before + 1 && c.hover_node == l); k++) {
		int m = c.hover_node; // the first one may only have closed a menu, or it was for one: the shell closes it then
		if (times.clicks > before && m >= 0 && c.nodes[m].kind == SC_MENU) {
			some_hide(m);
		}
		before = times.clicks;
		m = k && m < 0 ? sc_node_kind(&c, SC_MENU) : -1;
		if (m >= 0 && c.nodes[m].visible) {
			some_hide(m); // it met a gap between two of its rows: those of the shell have none
		}
		point(l, 560, 100, eyes_at);
		calm(0.3);
		pinch(1, true);
		calm(0.1);
		pinch(1, false);
		calm(0.1);
	}
	HOLDS(times.clicks == before + 1 && c.hover_node == l);
	// And the crown held: the dock is there and can be used.
	CALL(sc_key(&c, SC_KEY_CROWN, true, now));
	calm(0.6);
	CALL(sc_key(&c, SC_KEY_CROWN, false, now));
	int d = sc_node_kind(&c, SC_DOCK);
	HOLDS(d < 0 || !c.nodes[d].wanted || c.only >= 0 || (c.nodes[d].visible && dist(c.nodes[d].pose.p, in.head.p) < 2));
}

// Somebody takes hold of a window, brings it to the bar of another one, waits there and lets go (3.13).
static void
bring(void)
{
	int a = any_kind(SC_BAR);
	body.bar = any_kind(SC_BAR);
	if (a < 0 || a == body.bar || !c.nodes[a].visible || !c.nodes[body.bar].visible || c.nodes[a].parent < 0) {
		return;
	}
	int moved = c.nodes[a].parent, with = c.nodes[body.bar].parent;
	bool can = sc_can_join(&c, moved, with);
	point(a, 150, 52, eyes_at);
	calm(0.3);
	pinch(1, true);
	calm(0.05);
	if (c.press.active && c.press.target == moved) {
		for (int k = 0; k < 150; k++) {
			double held = in.hand[1].pinch_p[0];
			walk_to_bar(1);
			in.hand[1].pinch_p[0] += k == 0 && held == in.hand[1].pinch_p[0] ? 0.03 : 0; // it is there already: nothing moves by itself
			in.hand[1].pinch_m = 0.005;
			calm(FRAME);
		}
		can = can && told.joined && c.join_with == with;
		pinch(1, false);
		calm(0.1);
		HOLDS(!can || sc_together(&c, moved, with));
	}
	pinch(1, false);
	body.bar = -1;
	calm(0.1);
}

static void
walk(uint64_t seed, long steps)
{
	dice = seed;
	memset(&told, 0, sizeof(told));
	memset(&times, 0, sizeof(times));
	for (step_no = 0; step_no < steps && failures < 30; step_no++) {
		if (step_no % 3000 == 0) { // a new session
			start(some(0, 100));
			memset(&told, 0, sizeof(told));
			told.safety = 1;
			told.space = c.space;
			c.cfg.mr = step_no / 3000 % 2;
			told.focus = told.hover = told.focused = -1;
			memset(&body, 0, sizeof(body));
			body.pinch_in = body.bar = -1;
			body.p[1] = 1.6;
			body.with_ctrl = once_in(3);
			body.rest = once_in(5) ? some(50, 95) : 0;
			body.roll = once_in(3) ? some(-20, 20) : 0;
			in.head_valid = !once_in(4);
			for (int k = upto(24); k > 0; k--) {
				some_node();
			}
		}
		walk_step();
		if (step_no % 1000 == 999) {
			rescue();
			bring();
			bring();
		}
	}
}

static uint64_t walk_seed = 20260926;
static long walk_steps = 300000;

static void
test_walk(void)
{
	walk(walk_seed, walk_steps);
	if (walk_steps >= 300000 && walk_seed == 20260926) { // then everything has happened, and often
		OK(times.moves > 60 && times.resizes > 100 && times.clicks > 500 && times.drags > 500 && times.longs > 50);
		OK(times.palms > 40 && times.homes > 200 && times.panels > 500 && times.touches > 500 && times.grabs > 100);
		OK(times.zooms > 40 && times.far > 40);
		OK(times.joins > 20 && times.joined > 30 && times.spaces > 200 && times.brought > 100 && times.modes > 50 && times.dots > 5);
		OK(times.lost > 10 && times.chosen > 400); // most of them in get_through()
	}
	snprintf(note, sizeof(note),
	         "%ld steps with %d clicks, %d long presses, %d drags, %d moves, %d resizes, %d palm presses, %d panels, %d touches, %d grabs, "
	         "%d zooms, %d times out of the circle, %d + %d joined, %d spaces, brought %d times, %d times locked or set up, %d points, "
	         "eyes lost %d times, %d chosen",
	         walk_steps, times.clicks, times.longs, times.drags, times.moves, times.resizes, times.palms / 2, times.panels,
	         times.touches, times.grabs, times.zooms, times.far, times.joins, times.joined, times.spaces, times.brought, times.modes,
	         times.dots, times.lost, times.chosen);
}

static const struct
{
	const char *name; // begins with the section of the document
	void (*run)(void);
} groups[] = {
    {"names", test_names},
    {"2.1 poses", test_poses},
    {"2.2 size rule, curve, directions", test_arithmetic},
    {"2.2 another window size", test_window_k},
    {"2.3 which way things face", test_facing},
    {"3.1 what is in view", test_view},
    {"3.1 a new window", test_new_window},
    {"3.1 the row of windows", test_row},
    {"3.1 a new row", test_new_row},
    {"3.1 a window from the dock, from a window", test_window_from},
    {"3.1 a window from a panel", test_window_from_panel},
    {"3.1 a window is called to the front", test_raise},
    {"3.1 a window is called from behind another one", test_hidden_window},
    {"3.1 a window is called from the dock", test_called_from_dock},
    {"3.1 a new window comes up in front", test_new_in_front},
    {"3.1 the focus goes on", test_focus},
    {"3.2 moving a window by hand", test_move_hand},
    {"3.2 the window turns with the hand", test_move_turns},
    {"3.2 the beginning of a movement", test_move_begins_softly},
    {"3.2 how near, how far, fixed windows", test_move_limits},
    {"3.2 moving a window with a controller", test_move_controller},
    {"3.3 changing the size", test_resize},
    {"3.3 the smallest and the largest", test_resize_limits},
    {"3.3 a click at a corner", test_corner_click},
    {"3.4 where panels come up", test_panel_places},
    {"3.4 one panel after the other", test_panel_replaced},
    {"3.4 what closes a panel", test_panel_closes},
    {"3.4 walking away from a panel", test_panel_away},
    {"3.4 windows step back", test_step_back},
    {"3.4 windows never jump", test_step_back_smooth},
    {"3.4 the last window is gone", test_nothing_left},
    {"3.5 the dock", test_dock},
    {"3.5 the dock above the horizon", test_dock_above},
    {"3.5 the user lies on the back", test_lying},
    {"2.3 right above the user", test_facing_above},
    {"3.5 moving the dock", test_move_dock},
    {"3.6 bars, menus, the dot at a corner", test_attached},
    {"3.6 a menu", test_menu},
    {"3.6 a menu does not come back", test_menu_forgotten},
    {"3.7 panels in front of the head", test_headed},
    {"3.7 they come after the head", test_headed_follow},
    {"3.7 dialogs", test_modal},
    {"3.7 the lock screen, a lesson", test_headed_new},
    {"3.8 the keyboard", test_keyboard},
    {"3.8 the keyboard comes along", test_keyboard_follows},
    {"3.8 the row above the keys does not move them", test_keyboard_words},
    {"3.8 the keyboard and a dialog", test_keyboard_dialog},
    {"3.8 moving the keyboard", test_move_keyboard},
    {"3.9 focus view", test_only},
    {"3.12 every space has its windows", test_spaces},
    {"3.12 back in a space, somewhere else", test_space_moved},
    {"3.12 what has the focus is in view", test_space_in_view},
    {"3.12 what is fixed in the room", test_space_fixed},
    {"3.12 what the user was looking at", test_space_looked_at},
    {"3.12 what goes when the space changes", test_space_changes},
    {"3.12 a window comes up somewhere else", test_space_new_window},
    {"3.12 what does not count", test_space_counts},
    {"3.12 a window goes to another space", test_space_take},
    {"3.12 after a restart", test_space_restart},
    {"3.12 the number of the first space", test_space_name},
    {"3.13 how a group stands", test_group_places},
    {"3.13 high up and low down", test_group_high},
    {"3.13 what a group is arranged around", test_group_centre},
    {"3.13 the view is reset", test_group_recenter},
    {"3.13 one bar for all", test_group_bar},
    {"3.13 what they do together", test_group_together},
    {"3.13 one of them goes", test_group_gone},
    {"3.13 moving, other sizes", test_group_moves},
    {"3.13 how large they are", test_group_sizes},
    {"3.13 seen from the side", test_group_aside},
    {"3.13 back after a restart", test_group_back},
    {"3.13 the keyboard", test_group_keyboard},
    {"3.13 what does not go together", test_group_cannot},
    {"3.13 one is moved to the other", test_group_drag},
    {"3.10 the drawing order", test_order},
    {"3.10 a steady order", test_order_steady},
    {"3.10 the same distance", test_same_distance},
    {"3.10 a ray and a rectangle", test_ray},
    {"3.10 what a ray meets", test_pick},
    {"4.1 eyes and head", test_pointer},
    {"4.1 controllers", test_controllers},
    {"4.1 a controller comes into sight", test_controller_appears},
    {"4.1 a controller instead of hands", test_controller_instead_of_hands},
    {"4.1 the dot where it points", test_cursor},
    {"4.1 the filter of the eyes", test_gaze_filter},
    {"4.2 a click into a window", test_click_into_window},
    {"4.3 what is lit", test_hover},
    {"4.3 a panel changes its table", test_regions_change},
    {"4.4 a click", test_click},
    {"4.4 holding", test_long},
    {"4.4 what counts as a movement", test_threshold},
    {"4.4 pulling", test_drag},
    {"4.4 when a pull says something", test_drag_events},
    {"4.4 the focus goes to what is pressed", test_focus_by_press},
    {"4.4 a window is called while something is held", test_called_while_held},
    {"4.4 one long frame", test_long_frame},
    {"4.6 the eyes are corrected", test_eyes_corrected},
    {"4.6 five points", test_dots},
    {"4.6 a point is not measured", test_dots_refused},
    {"4.6 the eyes are not seen", test_eyes_lost},
    {"5.1 pinching", test_pinch},
    {"5.3 a hand is lost", test_hand_lost},
    {"5.3 the head is lost", test_head_lost},
    {"5.3 something goes away while it is held", test_gone_while_held},
    {"5.5 which hand is close", test_touch_near},
    {"5.5 a finger touches", test_touch_press},
    {"5.5 when it does not", test_touch_blocked},
    {"5.5 holding and sliding", test_touch_hold},
    {"5.5 pushing a window aside", test_touch_moves},
    {"5.5 two hands", test_touch_two},
    {"5.5 a hand takes hold", test_touch_grab},
    {"5.5 fingers and a controller", test_touch_and_controller},
    {"5.6 two hands pull the content", test_zoom},
    {"5.7 hands on a keyboard", test_typing},
    {"5.4 the palm button appears", test_palm_appears},
    {"5.4 without the eyes, and with two hands", test_palm_pointer},
    {"5.4 it stays", test_palm_stays},
    {"5.4 pressing it", test_palm_press},
    {"6.1 home", test_home},
    {"6.2 the crown", test_crown},
    {"6.2 the function key and the volume", test_function_key},
    {"6.2 a release before its press", test_keys_overtaken},
    {"6.3 looking at the room", test_room},
    {"6.4 everything is put in front of the user", test_recenter},
    {"6.4 panels, and windows that are fixed", test_recenter_panels},
    {"6.4 the place the windows are arranged for", test_origin},
    {"6.4 that place after a restart", test_origin_given},
    {"3.1 the first new window after a restart", test_new_after_last_run},
    {"6.5 immersion", test_immersion},
    {"6.6 the front of other surroundings", test_front},
    {"6.7 the safety circle", test_circle},
    {"6.7 what is said about it", test_circle_events},
    {"6.8 what there is", test_modes},
    {"6.8 locked, and open again", test_locked},
    {"6.8 what has come meanwhile", test_unlocked},
    {"6.8 on a table before that", test_on_a_table},
    {"6.8 the keys", test_mode_keys},
    {"7 defaults", test_defaults},
    {"nodes and their tables", test_nodes},
    {"windows that are put somewhere from outside", test_window_set},
    {"events wait in a ring", test_ring},
    {"numbers that are none", test_bad_input},
    {"before the head is known", test_before_the_head},
    {"only the clock of the caller counts", test_time},
    {"a random walk", test_walk},
    {"speed", test_speed},
};

// Without an argument everything but the speed, which says nothing with the checks of a sanitizer. TEXT: only groups with
// this text in their names. SEED and STEPS are for the random walk.
int
main(int argc, char *argv[])
{
	const char *only = argc > 1 ? argv[1] : "";
	if (argc > 3) {
		walk_seed = strtoull(argv[2], NULL, 10);
		walk_steps = atol(argv[3]);
	}
	for (int i = 0; i < COUNT(groups); i++) {
		if (only[0] ? !strstr(groups[i].name, only) : groups[i].run == test_speed) {
			continue;
		}
		int before = failures, done = checks;
		group = groups[i].name;
		note[0] = 0;
		groups[i].run();
		for (first = 1; first < 4 && groups[i].run != test_walk && groups[i].run != test_speed; first++) {
			groups[i].run();
		}
		first = 0;
		printf("%s: %s (%d checks%s%s)\n", failures == before ? "PASS" : "FAIL", group, checks - done, note[0] ? "; " : "", note);
	}
	return failures > 0;
}
