// SPDX-License-Identifier: BSL-1.0
/*
 * test_motion.c - tests of the animations (shell_motion.c) against desktop/docs/05-shell.md 3.11; run.sh builds and starts
 * them. Every kind of coming, going and sliding is compared with the table of that section frame by frame, and then a
 * random walk looks for pictures that must not exist.
 */
#include "../../src/psl-spaced/shell_motion.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PI 3.14159265358979323846
#define FRAME (1.0 / 72)

static const char *group;
static int checks, failures;

static void
ok(bool good, int line, const char *format, ...)
{
	checks++;
	if (good || ++failures > 30) {
		return;
	}
	va_list ap;
	printf("  %s, line %d: ", group, line);
	va_start(ap, format);
	vprintf(format, ap);
	va_end(ap);
	printf("\n");
}

#define OK(cond) ok(cond, __LINE__, "%s", #cond)
#define NEAR(got, want, tolerance) ok(fabs((got) - (want)) <= (tolerance), __LINE__, "%s is %.6f, not %.6f", #got, (double)(got), (double)(want))

static double
apart(const double a[3], const double b[3])
{
	return sqrt((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]) + (a[2] - b[2]) * (a[2] - b[2]));
}

static double
angle(const double a[4], const double b[4])
{
	double d = fabs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]);
	return 2 * acos(d > 1 ? 1 : d) * 180 / PI;
}

// The curve: a cubic Bezier through (0,0) and (1,1) with the control points (0.3, 0) and (0.2, 1).
static double
curve(double x)
{
	double lo = 0, hi = 1;
	if (x <= 0 || x >= 1) {
		return x <= 0 ? 0 : 1;
	}
	for (int i = 0; i < 60; i++) {
		double s = (lo + hi) / 2, u = 1 - s;
		*(3 * u * u * s * 0.3 + 3 * u * s * s * 0.2 + s * s * s < x ? &lo : &hi) = s;
	}
	return 3 * (1 - lo) * lo * lo + lo * lo * lo;
}

/*
 * A shell with somebody in front of it.
 */

static struct sc c;
static struct sc_input in;
static struct mo m;
static struct mo_draw list[MO_ITEMS];
static int count;

static void
events(void)
{
	struct sc_event e;
	while (sc_event_next(&c, &e)) {
	}
}

static void
step(double dt)
{
	in.t += dt;
	for (int i = 0; i < 3; i++) {
		in.gaze_o[i] = in.head.p[i];
	}
	sc_step(&c, &in);
	events();
	mo_step(&m, &c, false);
	count = mo_draw_list(&m, &c, list, MO_ITEMS);
}

static void
stand(int frames) // a recording stands: no step of the rules, no time
{
	for (; frames > 0; frames--) {
		events();
		mo_step(&m, &c, true);
		count = mo_draw_list(&m, &c, list, MO_ITEMS);
	}
}

static void
after(double seconds)
{
	for (int n = (int)ceil(seconds / FRAME - 1e-6); n > 0; n--) {
		step(FRAME);
	}
}

static const struct mo_draw *
drawn(int node)
{
	static const struct mo_draw none = {.node = -9, .ghost = -9};
	for (int i = 0; i < count; i++) {
		if (list[i].node == node && node >= 0) {
			return &list[i];
		}
	}
	return &none;
}

static const struct mo_draw *
ghost(int g)
{
	static const struct mo_draw none = {.node = -9, .ghost = -9};
	for (int i = 0; i < count; i++) {
		if (list[i].ghost == g && g >= 0) {
			return &list[i];
		}
	}
	return &none;
}

static int
at(int node) // its place in the list, or -1
{
	for (int i = 0; i < count; i++) {
		if (list[i].node == node) {
			return i;
		}
	}
	return -1;
}

static int
add(const char *id, enum sc_kind kind, double w, double h)
{
	int n = sc_node_add(&c, id, kind);
	sc_node_size(&c, n, w, h);
	return n;
}

static int
add_window(const char *id, int *bar)
{
	char name[SC_NAME];
	int w = add(id, SC_WINDOW, 1280, 800);
	snprintf(name, sizeof(name), "bar:%s", id);
	int b = add(name, SC_BAR, 300, 104);
	struct sc_region r[2] = {{.name = "move", .kind = SC_R_MOVE, .x = 102, .y = 24, .w = 96, .h = 56},
	                         {.name = "close", .kind = SC_R_BUTTON, .x = 0, .y = 24, .w = 102, .h = 56}};
	sc_node_regions(&c, b, r, 2);
	sc_node_attach(&c, b, w, 0, 0, SC_BELOW, 0);
	sc_show(&c, b, w);
	if (bar) {
		*bar = b;
	}
	return w;
}

static int dock, library, control;

static void
begin(bool on)
{
	memset(&in, 0, sizeof(in));
	sc_init(&c);
	mo_init(&m, on);
	in.t = 100;
	in.head_valid = in.gaze_valid = true;
	in.head.p[1] = 1.6;
	in.head.q[3] = 1;
	in.gaze_d[1] = 0.7; // over everything
	in.gaze_d[2] = -0.7;
	dock = add("dock", SC_DOCK, 640, 148);
	library = add("library", SC_LIBRARY, 1128, 880);
	control = add("control", SC_CONTROL, 740, 520);
	sc_show(&c, dock, -1);
	step(FRAME);
}

static void
place(const struct sc_pose *pose, double x, double y, double z, double out[3])
{
	const double v[3] = {x, y, z};
	double w[3];
	sc_qrot(pose->q, v, w);
	for (int i = 0; i < 3; i++) {
		out[i] = pose->p[i] + w[i];
	}
}

// A node that rises to its place, or sinks from it: e of it is there.
static void
rises(const struct mo_draw *d, const struct sc_pose *pose, double w_m, double mpdp, double e, int line)
{
	double p[3], up[3], y[3] = {0, 1, 0}, u[3];
	place(pose, 0, -30 * mpdp * (1 - e), 50 * mpdp * (1 - e), p);
	ok(apart(d->pose.p, p) < 1e-6, line, "it is %.6f m from where it should be", apart(d->pose.p, p));
	ok(fabs(angle(d->pose.q, pose->q) - 8 * (1 - e)) < 1e-4, line, "it leans by %.5f, not %.5f degrees", angle(d->pose.q, pose->q), 8 * (1 - e));
	sc_qrot(pose->q, y, up);
	sc_qrot(d->pose.q, y, u);
	double z[3] = {0, 0, 1}, front[3];
	sc_qrot(pose->q, z, front);
	if (e < 0.98) { // backwards: its upper edge is further away
		ok(u[0] * front[0] + u[1] * front[1] + u[2] * front[2] < 0, line, "it leans to the front");
	}
	ok(fabs(d->w_m - w_m) < 1e-9, line, "its width is %.6f, not %.6f", d->w_m, w_m);
}

static void
test_off(void)
{
	begin(false);
	int bar, w = add_window("one", &bar);
	for (int i = 0; i < 400; i++) {
		if (i == 5) {
			sc_window_place(&c, w, dock);
		} else if (i == 60) {
			sc_show(&c, library, dock);
		} else if (i == 150) {
			sc_show(&c, control, dock);
		} else if (i == 200) {
			sc_recenter(&c, SC_BY_KEY);
		} else if (i == 300) {
			sc_window_min(&c, w, true);
		}
		step(FRAME);
		struct sc_draw want[SC_MAX_NODES];
		int n = sc_draw_list(&c, want, SC_MAX_NODES);
		OK(n == count);
		for (int k = 0; k < n && k < count; k++) {
			OK(list[k].node == want[k].node && list[k].ghost == -1 && !memcmp(&list[k].pose, &want[k].pose, sizeof(want[k].pose)) &&
			   list[k].w_m == want[k].w_m && list[k].h_m == want[k].h_m && list[k].a == 1 && list[k].dim == 1);
		}
	}
	OK(mo_keep(&m, w) == -1 && !mo_leaving(&m, w));
}

static void
test_window(void)
{
	begin(true);
	after(1);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	double last = 0;
	for (int i = 1; i <= 50; i++) {
		step(FRAME);
		double e = curve(i * FRAME / 0.48);
		const struct sc_node *n = &c.nodes[w];
		const struct mo_draw *d = drawn(w);
		OK(c.nodes[w].visible); // the rules know nothing of it
		if (e < 0.005) {
			OK(d->a < 0.005);
			continue;
		}
		NEAR(d->a, e > 0.996 ? 1 : e, 0.0041);
		rises(d, &n->pose, 1280 * n->mpdp, n->mpdp, e, __LINE__);
		OK(d->a >= last);
		last = d->a;
		// The bar comes with its window: where it belongs under it, and never more of it than of the window
		const struct mo_draw *b = drawn(bar);
		if (c.nodes[bar].visible && b->node == bar) {
			struct sc_pose rule, back, own, seen_back, seen;
			double mpdp;
			sc_node_drawn(&c, bar, &rule, &mpdp);
			sc_pose_inv(&n->pose, &back);
			sc_pose_mul(&back, &rule, &own);
			sc_pose_inv(&d->pose, &seen_back);
			sc_pose_mul(&seen_back, &b->pose, &seen);
			ok(apart(own.p, seen.p) < 1e-6, __LINE__, "the bar is %.6f m from its place under the window", apart(own.p, seen.p));
			OK(b->a <= d->a + 1e-9);
		}
	}
	OK(drawn(w)->a == 1);
	NEAR(apart(drawn(w)->pose.p, c.nodes[w].pose.p), 0, 1e-9);

	// Its program has ended: the picture stays for 0.3 s
	struct sc_node was = c.nodes[w];
	int g = mo_keep(&m, w);
	mo_keep(&m, bar);
	OK(g >= 0 && mo_ghost(&m, g));
	sc_node_remove(&c, bar);
	sc_node_remove(&c, w);
	events();
	for (int i = 1; i <= 30; i++) {
		step(FRAME);
		double x = i * FRAME / 0.30, e = 1 - curve(x);
		const struct mo_draw *d = ghost(g);
		if (x < 1 && e > 0.005) {
			OK(mo_ghost(&m, g) && d->ghost == g && d->node == -1);
			NEAR(d->a, e > 0.996 ? 1 : e, 0.0041);
			rises(d, &was.pose, 1280 * was.mpdp, was.mpdp, e, __LINE__);
		} else if (x > 1 + 1e-9) {
			OK(!mo_ghost(&m, g) && d->ghost == -9);
		}
		OK(drawn(w)->node == -9 || c.nodes[w].used);
	}
}

static void
test_ghosts(void)
{
	enum
	{
		ALL = MO_GHOSTS + 4,
		GONE = MO_GHOSTS + 2,
	};
	begin(true);
	int w[ALL], g[ALL];
	char id[16];
	for (int i = 0; i < ALL; i++) {
		snprintf(id, sizeof(id), "w%d", i);
		w[i] = add_window(id, NULL);
		sc_window_place(&c, w[i], dock);
	}
	after(1);
	OK(count > ALL);
	for (int i = 0; i < GONE; i++) {
		g[i] = mo_keep(&m, w[i]);
		OK(g[i] >= 0 && g[i] < MO_GHOSTS && mo_ghost(&m, g[i]));
		sc_node_remove(&c, w[i]);
		events();
		step(FRAME);
	}
	// When there are too many, the one that has faded most is over
	OK(g[MO_GHOSTS] == g[0] && g[MO_GHOSTS + 1] == g[1]);
	int n = 0;
	for (int i = 0; i < count; i++) {
		n += list[i].ghost >= 0;
	}
	OK(n == MO_GHOSTS);
	// The window that has the same name again takes the place of its ghost
	snprintf(id, sizeof(id), "w%d", GONE - 1);
	int again = add_window(id, NULL);
	sc_window_place(&c, again, dock);
	step(FRAME);
	OK(!mo_ghost(&m, g[GONE - 1]) && mo_ghost(&m, g[GONE - 2]));
	after(0.4);
	for (int i = 0; i < MO_GHOSTS; i++) {
		OK(!mo_ghost(&m, i));
	}
	// Nothing is kept of one that has not been seen
	int unseen = add_window("unseen", NULL);
	step(FRAME);
	OK(mo_keep(&m, unseen) == -1);
	OK(mo_keep(&m, -1) == -1 && mo_keep(&m, SC_MAX_NODES) == -1 && !mo_ghost(&m, -1) && !mo_ghost(&m, MO_GHOSTS));
}

static void
test_panels(void)
{
	begin(true);
	int w = add_window("one", NULL);
	sc_window_place(&c, w, dock);
	after(1);
	sc_show(&c, library, dock);
	struct sc_node n = c.nodes[library];
	for (int i = 1; i <= 45; i++) { // alone: as a window
		step(FRAME);
		double e = curve(i * FRAME / 0.48), dark = curve(i * FRAME / 0.54);
		NEAR(drawn(w)->dim, pow(1 - 0.55 * dark, 2.2), 1e-6);
		OK(drawn(dock)->dim == 1);
		if (e > 0.005) {
			NEAR(drawn(library)->a, e > 0.996 ? 1 : e, 0.0041);
			rises(drawn(library), &n.pose, 1128 * n.mpdp, n.mpdp, e, __LINE__);
			OK(drawn(library)->dim == 1);
		}
	}
	sc_show(&c, control, dock); // in place of the other one: only opacity
	n = c.nodes[control];
	OK(!c.nodes[library].visible);
	for (int i = 1; i <= 25; i++) {
		step(FRAME);
		double x = i * FRAME / 0.18, e = curve(x), light = curve(fmax(0, 1 - i * FRAME / 0.30));
		NEAR(drawn(control)->a, e > 0.996 ? 1 : e, 0.0041);
		NEAR(apart(drawn(control)->pose.p, n.pose.p), 0, 1e-9);
		NEAR(angle(drawn(control)->pose.q, n.pose.q), 0, 1e-5);
		if (1 - e > 0.005) {
			NEAR(drawn(library)->a, 1 - e, 0.0041);
			OK(mo_leaving(&m, library));
		} else if (x > 1 + 1e-9) {
			OK(at(library) == -1 && !mo_leaving(&m, library));
		}
		NEAR(drawn(w)->dim, pow(1 - 0.55 * light, 2.2), 1e-6);
	}
	sc_hide(&c, control); // alone: it sinks
	for (int i = 1; i <= 20; i++) {
		step(FRAME);
		double e = 1 - curve(i * FRAME / 0.30);
		if (e > 0.005) {
			NEAR(drawn(control)->a, e > 0.996 ? 1 : e, 0.0041);
			rises(drawn(control), &n.pose, 740 * n.mpdp, n.mpdp, e, __LINE__);
		}
	}
	step(0.1);
	OK(at(control) == -1);
	// The others that come and go like this
	static const enum sc_kind kinds[] = {SC_SPACES, SC_DIALOG, SC_POWER, SC_PIN, SC_SETUP};
	for (int k = 0; k < 5; k++) {
		int p = add("panel", kinds[k], 420, 508);
		sc_set_mode(&c, kinds[k] == SC_SETUP ? SC_MODE_SETUP : SC_MODE_OPEN);
		after(1);
		sc_show(&c, p, -1);
		n = c.nodes[p];
		OK(n.visible);
		step(FRAME * 6);
		double e = curve(FRAME * 6 / 0.48);
		NEAR(drawn(p)->a, e, 0.0041);
		rises(drawn(p), &n.pose, 420 * n.mpdp, n.mpdp, e, __LINE__);
		after(0.5);
		OK(drawn(p)->a == 1);
		sc_hide(&c, p);
		step(FRAME * 6);
		e = 1 - curve(FRAME * 6 / 0.30);
		NEAR(drawn(p)->a, e, 0.0041);
		rises(drawn(p), &n.pose, 420 * n.mpdp, n.mpdp, e, __LINE__);
		sc_node_remove(&c, p);
		after(0.4);
	}
}

static void
test_turns_round(void)
{
	begin(true);
	after(1);
	sc_show(&c, library, dock);
	after(0.1);
	for (int k = 0; k < 6; k++) { // back and forth: how much is seen never jumps
		double a = drawn(library)->a;
		sc_hide(&c, library);
		step(FRAME);
		OK(drawn(library)->a < a && a - drawn(library)->a < 0.25);
		after(0.05);
		a = drawn(library)->a;
		sc_show(&c, library, dock);
		step(FRAME);
		OK(drawn(library)->a > a && drawn(library)->a - a < 0.2);
		after(0.07);
	}
	after(0.5);
	OK(drawn(library)->a == 1);
	// The rest of the way takes the rest of the time
	sc_hide(&c, library);
	double left = 0;
	while (at(library) >= 0 && left < 1) {
		step(FRAME);
		left += FRAME;
	}
	NEAR(left, 0.30, 0.03);
}

static void
test_menu_and_palm(void)
{
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	int menu = add("menu", SC_MENU, 280, 224);
	after(1);
	for (int above = 0; above < 2; above++) {
		sc_node_attach(&c, menu, w, 640, 780, above ? SC_ABOVE : SC_BELOW, 12);
		sc_show(&c, menu, w);
		for (int i = 1; i <= 20; i++) {
			step(FRAME);
			double e = curve(i * FRAME / 0.24), part = 0.95 + 0.05 * e, edge[3], want[3];
			struct sc_pose rule;
			double mpdp;
			sc_node_drawn(&c, menu, &rule, &mpdp);
			const struct mo_draw *d = drawn(menu);
			NEAR(d->a, e > 0.996 ? 1 : e, 0.0041);
			NEAR(d->w_m, 280 * mpdp * part, 1e-9);
			NEAR(d->h_m, 224 * mpdp * part, 1e-9);
			// The edge at the anchor does not move
			double s = above ? -1 : 1;
			place(&d->pose, 0, s * d->h_m / 2, 0, edge);
			place(&rule, 0, s * 224 * mpdp / 2, 0, want);
			NEAR(apart(edge, want), 0, 1e-9);
		}
		sc_hide(&c, menu);
		for (int i = 1; i <= 10; i++) {
			step(FRAME);
			double e = 1 - curve(i * FRAME / 0.12);
			if (e > 0.005) {
				NEAR(drawn(menu)->a, e > 0.996 ? 1 : e, 0.0041);
			}
		}
		OK(at(menu) == -1);
	}
	int palm = add("palm", SC_PALM, 96, 72);
	struct sc_hand_in *h = &in.hand[0];
	*h = (struct sc_hand_in){.tracked = true, .palm_valid = true, .pinch_m = 0.06, .open = 1, .palm_p = {-0.1, 1.45, -0.4}, .palm_n = {0, 0.2, 0.98}, .palm_f = {0, 0.98, -0.2}};
	h->pinch_p[0] = -0.1, h->pinch_p[1] = 1.5, h->pinch_p[2] = -0.4;
	for (int i = 0; i < 3; i++) {
		in.gaze_d[i] = h->palm_p[i] - in.head.p[i];
	}
	int i = 0;
	while (!c.nodes[palm].visible && i++ < 200) {
		step(FRAME);
	}
	OK(c.nodes[palm].visible);
	for (i = 1; i <= 42; i++) {
		double e = curve(i * FRAME / 0.54);
		const struct mo_draw *d = drawn(palm);
		NEAR(d->a, e < 0.004 ? 0 : e > 0.996 ? 1 : e, 0.0041);
		if (e > 0.005) {
			NEAR(d->w_m / (96 * c.nodes[palm].mpdp), 0.7 + 0.3 * e, 1e-6);
			NEAR(apart(d->pose.p, c.nodes[palm].pose.p), 0, 1e-9);
		}
		step(FRAME);
	}
	h->palm_valid = h->tracked = false;
	i = 0;
	while (c.nodes[palm].visible && i++ < 200) {
		step(FRAME);
	}
	for (i = 1; i <= 15; i++) {
		double e = 1 - curve(i * FRAME / 0.18);
		if (e > 0.005) {
			NEAR(drawn(palm)->a, e > 0.996 ? 1 : e, 0.0041);
		}
		step(FRAME);
	}
	OK(at(palm) == -1);
}

static void
look_at(int node)
{
	struct sc_pose pose;
	double p[3], mpdp;
	sc_node_drawn(&c, node, &pose, &mpdp);
	place(&pose, 0, 0, 0, p);
	for (int i = 0; i < 3; i++) {
		in.gaze_d[i] = p[i] - in.head.p[i];
	}
}

// The last two rows of the table: they come and go where they are, only by their opacity.
static void
test_fades(void)
{
	static const struct
	{
		const char *id;
		enum sc_kind kind;
		double w, h, in, out;
	} all[] = {
	    {"bar:one", SC_BAR, 300, 104, 0.24, 0.18},          {"popup", SC_POPUP, 400, 72, 0.24, 0.18},
	    {"toast", SC_TOAST, 300, 56, 0.24, 0.18},           {"volume", SC_VOLUME, 96, 336, 0.24, 0.18},
	    {"immersion", SC_IMMERSION, 300, 56, 0.24, 0.18},   {"keyboard", SC_KEYBOARD, 900, 360, 0.24, 0.18},
	    {"lesson", SC_LESSON, 520, 176, 0.24, 0.18},        {"tip", SC_TIP, 96, 36, 0.12, 0.12},
	    {"cursor", SC_CURSOR, 16, 16, 0.12, 0.12},
	};
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	sc_hide(&c, bar);
	after(0.5);
	for (unsigned k = 0; k < sizeof(all) / sizeof(all[0]); k++) {
		const bool dot = all[k].kind == SC_CURSOR, tip = all[k].kind == SC_TIP;
		int n = k ? add(all[k].id, all[k].kind, all[k].w, all[k].h) : bar;
		if (tip) {
			sc_node_attach(&c, n, dock, 320, 0, SC_ABOVE, 8);
		}
		if (dot) { // it is there while the head points at something (4.1)
			look_at(dock);
			in.head.q[0] = sin(atan2(in.gaze_d[1], -in.gaze_d[2]) / 2);
			in.head.q[3] = cos(atan2(in.gaze_d[1], -in.gaze_d[2]) / 2);
			c.cfg.pointing = SC_POINT_HEAD;
		} else {
			sc_show(&c, n, tip ? dock : k ? -1 : w);
		}
		for (int i = 1; i <= 24; i++) {
			step(FRAME);
			double e = curve(i * FRAME / all[k].in), mpdp;
			struct sc_pose rule;
			sc_node_drawn(&c, n, &rule, &mpdp);
			ok(fabs(drawn(n)->a - (e < 0.004 ? 0 : e > 0.996 ? 1 : e)) <= 0.0041, __LINE__, "%s: %.4f, not %.4f", all[k].id, drawn(n)->a, e);
			OK(e < 0.005 || (apart(drawn(n)->pose.p, rule.p) < 1e-9 && fabs(drawn(n)->w_m - all[k].w * mpdp) < 1e-9));
		}
		if (dot) {
			c.cfg.pointing = SC_POINT_EYES;
		} else {
			sc_hide(&c, n);
		}
		for (int i = 1; i <= 18; i++) {
			step(FRAME);
			double e = 1 - curve(i * FRAME / all[k].out);
			ok(fabs(drawn(n)->a - (e < 0.004 ? 0 : e > 0.996 ? 1 : e)) <= 0.0041, __LINE__, "%s: %.4f, not %.4f", all[k].id, drawn(n)->a, e);
		}
		OK(at(n) == -1);
	}
}

static void
test_slide(void)
{
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	struct sc_pose from = c.nodes[w].pose, to = from;
	double w0 = 1280 * c.nodes[w].mpdp;
	to.p[0] += 0.6;
	to.p[1] += 0.2;
	sc_window_set(&c, w, &to, w0 * 1.2);
	double last = 0;
	for (int i = 1; i <= 50; i++) {
		step(FRAME);
		double e = curve(i * FRAME / 0.66), want[3];
		const struct mo_draw *d = drawn(w);
		OK(d->a == 1);
		for (int k = 0; k < 3; k++) {
			want[k] = from.p[k] + (to.p[k] - from.p[k]) * e;
		}
		NEAR(apart(d->pose.p, want), 0, 1e-6);
		NEAR(d->w_m, w0 * (1 + 0.2 * e), 1e-6);
		OK(e >= last);
		last = e;
		if (at(bar) >= 0) { // the bar goes with it: under its lower edge
			double under[3], b[3];
			place(&d->pose, 0, -d->h_m / 2, 0, under);
			memcpy(b, drawn(bar)->pose.p, sizeof(b));
			OK(apart(under, b) < 0.25 * d->w_m);
		}
	}
	NEAR(apart(drawn(w)->pose.p, to.p), 0, 1e-9);
	// On the way it is sent somewhere else: it turns off from where it is seen
	sc_window_set(&c, w, &from, w0);
	after(0.2);
	double seen[3];
	memcpy(seen, drawn(w)->pose.p, sizeof(seen));
	sc_window_set(&c, w, &to, w0);
	step(FRAME);
	NEAR(apart(drawn(w)->pose.p, seen), 0, 0.02);
	after(0.7);
	NEAR(apart(drawn(w)->pose.p, to.p), 0, 1e-9);
}

static void
test_cut(void)
{
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	struct sc_pose was = c.nodes[w].pose, dock_was = c.nodes[dock].pose;
	in.head.q[1] = sin(-40 * PI / 360);
	in.head.q[3] = cos(-40 * PI / 360);
	after(0.5);
	OK(apart(c.nodes[w].pose.p, was.p) < 1e-9);
	sc_recenter(&c, SC_BY_KEY);
	events();
	OK(apart(c.nodes[w].pose.p, was.p) > 0.5); // the rules put it there at once
	for (int i = 1; i <= 90; i++) {
		step(FRAME);
		double x = (i - 1) * FRAME;
		const struct mo_draw *d = drawn(w), *k = drawn(dock);
		if (x < 0.30 - 1e-9) {
			double e = 1 - curve(x / 0.30);
			if (e > 0.005) {
				NEAR(d->a, e > 0.996 ? 1 : e, 0.0041);
				NEAR(apart(d->pose.p, was.p), 0, 1e-9);
				NEAR(apart(k->pose.p, dock_was.p), 0, 1e-9);
			}
		} else if (x > 0.30 + 1e-9 && x < 0.60 - 1e-9) {
			OK(count == 0);
		} else if (x > 0.61) {
			double e = curve((x - 0.60) / 0.48);
			if (e > 0.005) {
				NEAR(d->a, e > 0.996 ? 1 : e, 0.0041);
				NEAR(apart(d->pose.p, c.nodes[w].pose.p), 0, 1e-9);
				NEAR(apart(k->pose.p, c.nodes[dock].pose.p), 0, 1e-9);
			}
		}
	}
	OK(drawn(w)->a == 1 && drawn(dock)->a == 1);
	// A window goes together with its menu, everything is put in front of the user, and before that is over its program ends: neither of
	// them comes back.
	int menu = add("menu", SC_MENU, 280, 224), last = add_window("last", &bar);
	sc_window_place(&c, last, dock);
	sc_node_attach(&c, menu, last, 640, 780, SC_ABOVE, 12);
	sc_show(&c, menu, last);
	after(1);
	OK(drawn(menu)->a == 1);
	sc_window_min(&c, last, true);
	step(FRAME);
	OK(mo_leaving(&m, menu) && drawn(menu)->a > 0.9);
	sc_recenter(&c, SC_BY_KEY);
	after(0.4);
	OK(count == 0);
	mo_keep(&m, last);
	mo_keep(&m, bar);
	sc_node_remove(&c, bar);
	sc_node_remove(&c, last);
	for (int i = 0; i < 60; i++) {
		step(FRAME);
		OK(at(menu) == -1);
	}
}

// 3.12: the windows of the one space go, those of the other one come. What belongs to no space stays.
// One that joins another one has no bar of its own any more (3.13), and its menu may close with that. For as long as they are seen they stay
// where they were on it: it slides to its place, and gets larger or smaller on the way.
static void
test_goes_along(void)
{
	begin(true);
	int bar, w = add_window("one", NULL), two = add_window("two", &bar), menu = add("menu", SC_MENU, 280, 224), own[2] = {bar, menu};
	sc_window_place(&c, w, dock);
	sc_window_place(&c, two, dock);
	step(FRAME);
	const struct sc_pose left = {{-1, 1.6, 0}, {0, sqrt(0.5), 0, sqrt(0.5)}};
	sc_window_set(&c, two, &left, 0.9); // near, so it is larger further away
	sc_node_attach(&c, menu, two, 640, 780, SC_ABOVE, 12);
	sc_show(&c, menu, two);
	after(1);
	struct sc_pose on[2], back;
	double large[2];
	sc_pose_inv(&drawn(two)->pose, &back);
	for (int k = 0; k < 2; k++) {
		OK(drawn(own[k])->a == 1);
		sc_pose_mul(&back, &drawn(own[k])->pose, &on[k]);
		large[k] = drawn(own[k])->w_m / drawn(two)->w_m;
	}
	double was = drawn(two)->w_m;
	sc_hide(&c, menu);
	sc_window_join(&c, two, w);
	for (int i = 1; i <= 12; i++) {
		step(FRAME);
		OK(!c.nodes[bar].visible && !c.nodes[menu].visible && drawn(two)->a == 1);
		sc_pose_inv(&drawn(two)->pose, &back);
		double by = drawn(two)->w_m / was;
		for (int k = 0; k < 2; k++) {
			double e = 1 - curve(i * FRAME / (k ? 0.12 : 0.18)), size = k ? 0.95 + 0.05 * e : 1;
			const struct mo_draw *d = drawn(own[k]);
			if (e < 0.005) {
				continue;
			}
			struct sc_pose now;
			sc_pose_mul(&back, &d->pose, &now);
			NEAR(d->a, e > 0.996 ? 1 : e, 0.0041);
			NEAR(angle(now.q, on[k].q), 0, 1e-4);
			NEAR(now.p[0], on[k].p[0] * by, 1e-9);
			NEAR(now.p[1], on[k].p[1] * by, k ? 0.01 : 1e-9); // the menu hangs on its lower edge
			NEAR(d->w_m / drawn(two)->w_m, large[k] * size, 1e-9);
		}
	}
	after(1);
	OK(apart(drawn(two)->pose.p, c.nodes[two].pose.p) < 1e-9 && fabs(drawn(two)->w_m / was - 1) > 0.2);
	OK(at(bar) == -1 && at(menu) == -1);
}

static void
test_space(void)
{
	begin(true);
	int one = add_window("one", NULL), two = add_window("two", NULL);
	sc_window_place(&c, one, dock);
	sc_window_place(&c, two, dock);
	sc_window_space(&c, two, 2);
	after(1);
	struct sc_node n1 = c.nodes[one], n2 = c.nodes[two];
	OK(at(two) == -1 && drawn(one)->a == 1);
	for (int turn = 0; turn < 2; turn++) {
		int from = turn ? two : one, to = turn ? one : two;
		const struct sc_node *a = turn ? &n2 : &n1, *b = turn ? &n1 : &n2;
		unsigned long was = c.brought;
		sc_space(&c, turn ? 1 : 2);
		OK(c.brought == was);
		for (int i = 1; i <= 45; i++) {
			step(FRAME);
			double in_e = curve(i * FRAME / 0.48), out_e = 1 - curve(i * FRAME / 0.30);
			if (in_e > 0.005) {
				NEAR(drawn(to)->a, in_e > 0.996 ? 1 : in_e, 0.0041);
				rises(drawn(to), &b->pose, 1280 * b->mpdp, b->mpdp, in_e, __LINE__);
			}
			if (out_e > 0.005) {
				NEAR(drawn(from)->a, out_e > 0.996 ? 1 : out_e, 0.0041);
				rises(drawn(from), &a->pose, 1280 * a->mpdp, a->mpdp, out_e, __LINE__);
			}
			OK(drawn(dock)->a == 1 && apart(drawn(dock)->pose.p, c.nodes[dock].pose.p) < 1e-9);
		}
		OK(at(from) == -1 && drawn(to)->a == 1);
	}
	// The user is somewhere else by now: they are brought along, so it is as when the view is recentered.
	for (int k = 0; k < 2; k++) { // k: while a recording stands, it is there at once
		in.head.p[0] += 2;
		after(0.5);
		unsigned long was = c.brought;
		sc_space(&c, 2 - k);
		int to = k ? one : two, from = k ? two : one;
		OK(c.brought == was + 1);
		if (k) {
			stand(1);
			OK(at(from) == -1 && drawn(to)->a == 1 && apart(drawn(to)->pose.p, c.nodes[to].pose.p) < 1e-9);
			OK(apart(drawn(dock)->pose.p, c.nodes[dock].pose.p) < 1e-9);
			continue;
		}
		struct sc_pose old = drawn(from)->pose, dock_was = drawn(dock)->pose;
		OK(apart(dock_was.p, c.nodes[dock].pose.p) > 1);
		for (int i = 1; i <= 90; i++) {
			step(FRAME);
			double x = (i - 1) * FRAME, e = x < 0.30 ? 1 - curve(x / 0.30) : curve((x - 0.60) / 0.48);
			if (x < 0.30 - 1e-9 && e > 0.005) {
				NEAR(drawn(from)->a, e > 0.996 ? 1 : e, 0.0041);
				OK(apart(drawn(from)->pose.p, old.p) < 1e-9 && apart(drawn(dock)->pose.p, dock_was.p) < 1e-9 && at(to) == -1);
			} else if (x > 0.30 + 1e-9 && x < 0.60 - 1e-9) {
				OK(count == 0);
			} else if (x > 0.61 && e > 0.005) {
				NEAR(drawn(to)->a, e > 0.996 ? 1 : e, 0.0041);
				OK(apart(drawn(to)->pose.p, c.nodes[to].pose.p) < 1e-9 && at(from) == -1);
				OK(apart(drawn(dock)->pose.p, c.nodes[dock].pose.p) < 1e-9);
			}
		}
	}
	// Recentered while one stands, and in the middle of what was going on
	in.head.p[0] += 2;
	after(0.5);
	sc_recenter(&c, SC_BY_KEY);
	after(0.1);
	double a = drawn(one)->a;
	OK(a > 0.05 && a < 0.95);
	stand(3);
	OK(drawn(one)->a == a);
	sc_recenter(&c, SC_BY_PROGRAM);
	stand(1);
	OK(drawn(one)->a == 1 && apart(drawn(one)->pose.p, c.nodes[one].pose.p) < 1e-9 && drawn(dock)->a == 1);
	after(1);
	OK(drawn(one)->a == 1);
}

// 6.8: from the first picture on nothing is left of what was there, whatever was going on.
static void
test_shut(void)
{
	for (int i = 0; i < 6; i++) {
		begin(true);
		int bar, w = add_window("one", &bar), gone = add_window("gone", NULL), pin = add("pin", SC_PIN, 420, 508);
		sc_window_place(&c, w, dock);
		sc_window_place(&c, gone, dock);
		sc_show(&c, library, dock);
		after(1);
		int g = -1;
		switch (i) {
		case 0: break;
		case 1: sc_hide(&c, library); break; // on its way out
		case 2: // a ghost
			g = mo_keep(&m, gone);
			sc_node_remove(&c, gone);
			OK(mo_ghost(&m, g));
			break;
		case 3: sc_recenter(&c, SC_BY_KEY); break;
		case 4: sc_room(&c, true, SC_BY_KEY); break;
		default: sc_show(&c, control, dock); break;
		}
		if (i) {
			after(0.1);
		}
		sc_set_mode(&c, SC_MODE_SHUT);
		if (i % 2) {
			sc_show(&c, pin, -1);
			stand(1);
			OK(count == 1 && drawn(pin)->a == 1);
		} else {
			step(FRAME);
			OK(count == 0 && !mo_ghost(&m, g));
			sc_show(&c, pin, -1);
			after(0.6);
			OK(count == 1 && drawn(pin)->a == 1);
		}
		sc_hide(&c, pin);
		sc_set_mode(&c, SC_MODE_OPEN);
		step(FRAME * 6);
		OK(drawn(w)->a > 0 && drawn(w)->a < 0.9 && drawn(w)->dim == 1);
		after(1.2);
		OK(drawn(w)->a == 1 && drawn(pin)->node < 0);
	}
	// Only locking is a cut. When the first use begins everything leaves as it always does (3.11).
	begin(true);
	int one = add_window("one", NULL), setup = add("setup", SC_SETUP, 744, 480);
	sc_window_place(&c, one, dock);
	after(1);
	sc_set_mode(&c, SC_MODE_SETUP);
	sc_show(&c, setup, -1);
	step(FRAME * 6);
	NEAR(drawn(one)->a, 1 - curve(FRAME * 6 / 0.30), 0.0041);
	NEAR(drawn(dock)->a, 1 - curve(FRAME * 6 / 0.30), 0.0041);
	NEAR(drawn(setup)->a, curve(FRAME * 6 / 0.48), 0.0041);
	after(0.5);
	OK(count == 1 && drawn(setup)->a == 1);
	sc_set_mode(&c, SC_MODE_SHUT); // from there too
	step(FRAME);
	OK(count == 0);
}

// 3.13: they are one thing in the hand.
static void
test_held_group(void)
{
	begin(true);
	int bar, w = add_window("one", &bar), two = add_window("two", NULL), alone = add_window("alone", NULL);
	sc_window_place(&c, alone, dock);
	sc_window_place(&c, w, dock);
	sc_window_place(&c, two, dock);
	after(1);
	struct sc_pose was = drawn(two)->pose;
	sc_window_join(&c, two, w);
	step(FRAME);
	OK(apart(drawn(two)->pose.p, was.p) < 0.1 && apart(c.nodes[two].pose.p, was.p) > 0.5); // it slides there
	after(1);
	NEAR(apart(drawn(two)->pose.p, c.nodes[two].pose.p), 0, 1e-9);
	in.hand[1] = (struct sc_hand_in){.tracked = true, .pinch_m = 0.06, .pinch_p = {0.2, 1.3, -0.4}};
	look_at(bar);
	after(0.3);
	in.hand[1].pinch_m = 0.005;
	after(0.1);
	for (int i = 0; i < 40; i++) {
		in.hand[1].pinch_p[0] += 0.006;
		step(FRAME);
		NEAR(apart(drawn(two)->pose.p, c.nodes[two].pose.p), 0, 1e-9); // none of them comes after the hand
	}
	OK(c.press.active && c.press.is_move && c.press.target == w);
	NEAR(drawn(two)->a, drawn(w)->a, 0.02);
	OK(drawn(two)->a < 0.7 && drawn(alone)->a == 1);
	in.hand[1].pinch_m = 0.06;
	after(0.3);
	OK(drawn(two)->a == 1 && drawn(w)->a == 1);
	// The user has walked on, and moves it for a moment only. The others are not around the user yet when it is let go: they slide there.
	in.head.p[0] += 1;
	in.hand[1].pinch_p[0] += 1;
	look_at(bar);
	after(0.3);
	in.hand[1].pinch_m = 0.005;
	step(FRAME);
	in.hand[1].pinch_p[0] += 0.02;
	step(FRAME);
	OK(c.press.active && c.press.is_move);
	was = drawn(two)->pose;
	in.hand[1].pinch_m = 0.06;
	step(FRAME);
	OK(!c.press.active && apart(c.nodes[two].pose.p, was.p) > 0.1 && apart(drawn(two)->pose.p, was.p) < 0.02);
	for (int i = 0; i < 60; i++) {
		was = drawn(two)->pose;
		step(FRAME);
		OK(apart(drawn(two)->pose.p, was.p) < 0.1);
	}
	NEAR(apart(drawn(two)->pose.p, c.nodes[two].pose.p), 0, 1e-9);
	// It goes together with its bar, and comes back without it: the bar does not stay for ever.
	int own = sc_node_find(&c, "bar:alone");
	OK(drawn(own)->a == 1);
	sc_window_space(&c, alone, 2);
	step(FRAME);
	OK(mo_leaving(&m, own));
	sc_window_space(&c, alone, 1);
	sc_window_join(&c, alone, w);
	after(1);
	OK(drawn(alone)->a == 1 && !c.nodes[own].visible && drawn(own)->node < 0);
}

static void
test_held(void)
{
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	in.hand[1] = (struct sc_hand_in){.tracked = true, .pinch_m = 0.06, .pinch_p = {0.2, 1.3, -0.4}};
	double p[3], mpdp;
	struct sc_pose pose;
	sc_node_drawn(&c, bar, &pose, &mpdp);
	place(&pose, 0, 0, 0, p);
	for (int i = 0; i < 3; i++) {
		in.gaze_d[i] = p[i] - in.head.p[i];
	}
	after(0.3);
	in.hand[1].pinch_m = 0.005;
	after(0.1);
	double a = 1, d = 0;
	for (int i = 0, held = 0; i < 40; i++) {
		in.hand[1].pinch_p[0] += 0.003;
		step(FRAME);
		OK(drawn(w)->a <= a + 1e-3);
		a = drawn(w)->a;
		held += c.press.active && c.press.is_move;
		d = apart(c.nodes[w].pose.p, in.head.p);
		NEAR(a, 1 - curve(held * FRAME / 0.24) * (0.3 + 0.4 / (1 + exp(-3 * (d - 2.4)))), 0.0041);
	}
	OK(c.press.active && c.press.is_move);
	OK(drawn(dock)->a == 1);
	// It follows the hand without delay
	NEAR(apart(drawn(w)->pose.p, c.nodes[w].pose.p), 0, 1e-9);
	in.hand[1].pinch_m = 0.06;
	for (int i = 0, open = 0; i < 22; i++) {
		step(FRAME);
		open += !c.press.active;
		NEAR(drawn(w)->a, 1 - curve(1 - open * FRAME / 0.24) * (0.3 + 0.4 / (1 + exp(-3 * (d - 2.4)))), 0.0041);
	}
	OK(!c.press.active && drawn(w)->a == 1);
}

static void
test_away(void)
{
	begin(true);
	after(0.5);
	sc_show(&c, library, dock);
	after(1);
	double normal[3], z[3] = {0, 0, 1};
	const struct sc_pose pose = c.nodes[library].pose;
	sc_qrot(pose.q, z, normal);
	const double d[] = {1.0, 0.8, 0.72, 0.66, 2.1, 2.2, 2.275}, want[] = {1, 1, 0.5, 0.125, 1, 0.5, 0.125};
	for (int i = 0; i < 7; i++) {
		for (int k = 0; k < 3; k++) {
			in.head.p[k] = pose.p[k] + normal[k] * d[i];
		}
		step(FRAME);
		NEAR(drawn(library)->a, want[i], 0.0041);
	}
	const double off[] = {0, 14, 18, 21}, seen[] = {1, 1, 0.5, 0.125};
	double x[3] = {1, 0, 0}, side[3];
	sc_qrot(pose.q, x, side);
	for (int i = 0; i < 4; i++) {
		for (int k = 0; k < 3; k++) {
			in.head.p[k] = pose.p[k] + (normal[k] + side[k] * tan(off[i] * PI / 180)) * 1.2;
		}
		step(FRAME);
		NEAR(drawn(library)->a, seen[i], 0.0041);
	}
}

static void
test_room(void)
{
	begin(true);
	int w = add_window("one", NULL);
	sc_window_place(&c, w, dock);
	after(1);
	struct sc_pose was = c.nodes[w].pose;
	sc_room(&c, true, SC_BY_KEY);
	for (int i = 1; i <= 25; i++) {
		step(FRAME);
		double e = 1 - curve(i * FRAME / 0.30);
		if (e > 0.005) {
			NEAR(drawn(w)->a, e > 0.996 ? 1 : e, 0.0041);
			NEAR(apart(drawn(w)->pose.p, was.p), 0, 1e-9);
		}
	}
	OK(count == 0);
	sc_room(&c, false, SC_BY_KEY);
	for (int i = 1; i <= 40; i++) {
		step(FRAME);
		double e = curve(i * FRAME / 0.48);
		if (e < 0.005) {
			continue;
		}
		NEAR(drawn(w)->a, e > 0.996 ? 1 : e, 0.0041);
		NEAR(apart(drawn(w)->pose.p, was.p), 0, 1e-9);
		NEAR(drawn(dock)->a, e > 0.996 ? 1 : e, 0.0041);
	}
}

// A recording stands: what is under way waits, what changes meanwhile does so at once.
static void
test_still(void)
{
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(0.2);
	double a = drawn(w)->a;
	struct sc_pose p = drawn(w)->pose;
	OK(a > 0.05 && a < 0.95);
	stand(100);
	OK(drawn(w)->a == a && apart(drawn(w)->pose.p, p.p) == 0);
	int two = add_window("two", NULL);
	sc_window_place(&c, two, dock);
	sc_show(&c, library, dock);
	stand(1);
	OK(drawn(w)->a == a && drawn(two)->a == 1 && apart(drawn(two)->pose.p, c.nodes[two].pose.p) < 1e-9);
	bool open = c.nodes[library].visible;
	OK(open && drawn(library)->a == 1 && mo_seen(&m, &c, library) == 1 && mo_seen(&m, &c, w) == a && mo_seen(&m, &c, control) == 0);
	sc_hide(&c, library);
	OK(mo_keep(&m, two) == -1);
	sc_node_remove(&c, sc_node_find(&c, "bar:two"));
	sc_node_remove(&c, two);
	stand(1);
	OK(drawn(library)->node < 0 && drawn(two)->node < 0 && drawn(w)->a == a);
	for (int i = 0; i < MO_GHOSTS; i++) {
		OK(!mo_ghost(&m, i));
	}
	// And then it goes on
	step(FRAME);
	OK(drawn(w)->a > a && drawn(w)->a < a + 0.15);
	after(1);
	OK(drawn(w)->a == 1);
	NEAR(apart(drawn(w)->pose.p, c.nodes[w].pose.p), 0, 1e-9);
	// Somewhere else, larger: at once
	sc_node_size(&c, w, 900, 700);
	sc_show(&c, control, dock);
	stand(1);
	OK(drawn(control)->a == 1);
	NEAR(drawn(w)->w_m, 900 * c.nodes[w].mpdp, 1e-9);
}

static double
chance(void)
{
	return rand() / (RAND_MAX + 1.0);
}

// What was drawn in the frame before, by the same numbers as the items.
static struct was
{
	bool seen;
	char id[SC_NAME];
	struct sc_pose pose;
	double a;
	int parent;
	enum sc_align align;
	double far, bend; // how far it was from its place at most since it last stood there
} before[MO_ITEMS];
static enum sc_mode mode_before;

static int
find(const char *id, const struct was list[MO_ITEMS])
{
	for (int i = 0; i < MO_ITEMS; i++) {
		if (list[i].seen && !strcmp(list[i].id, id)) {
			return i;
		}
	}
	return -1;
}

// Nothing leaps from one frame to the next, and nothing comes or goes at once. Only what is in the hand does, and what goes by a hand or
// by the gaze. Panels fade with every step of the user (3.4). When it is locked, all that is over is gone (6.8).
static void
check_calm(double dt)
{
	static struct was now[MO_ITEMS];
	bool calm = dt < 1.6 * FRAME, locked = c.mode == SC_MODE_SHUT && mode_before != SC_MODE_SHUT;
	double most = 2.6 * dt; // of a second, at the steepest of the curve
	int ghosts = 0;
	mode_before = c.mode;
	memset(now, 0, sizeof(now));
	for (int k = 0; k < count && m.on; k++) {
		const struct mo_draw *d = &list[k];
		int i = d->node >= 0 ? d->node : SC_MAX_NODES + d->ghost;
		const struct mo_item *it = &m.items[i], *to = it->parent >= 0 ? &m.items[it->parent] : it;
		int j = find(it->id, before); // it may have become a ghost
		bool panel = sc_kind_exclusive(it->kind), menu = it->kind == SC_MENU;
		now[i] = (struct was){.seen = true, .pose = d->pose, .a = d->a, .parent = it->parent, .align = it->align};
		memcpy(now[i].id, it->id, sizeof(now[i].id));
		OK(!locked || (d->node >= 0 && it->there));
		if (j < 0) {
			OK(!calm || panel || d->a < most / 0.12 + 0.01);
			continue;
		}
		double far = apart(it->pose.p, before[j].pose.p), bend = angle(it->pose.q, before[j].pose.q);
		now[i].far = fmax(far < 1e-6 ? 0 : fmax(before[j].far, far), to == it ? 0 : now[it->parent].far);
		now[i].bend = fmax(bend < 1e-3 ? 0 : fmax(before[j].bend, bend), to == it ? 0 : now[it->parent].bend);
		bool goes_by_it = it->held > 0 || to->held > 0 || it->kind == SC_CURSOR || it->kind == SC_PALM || it->kind == SC_CORNER;
		bool other = menu && (it->parent != before[j].parent || it->align != before[j].align); // opened once more, elsewhere
		if (calm && !goes_by_it && !other && fmin(d->a, before[j].a) > 0.1) { // fainter: it may have begun anew at another place
			double leap = apart(d->pose.p, before[j].pose.p), turn = angle(d->pose.q, before[j].pose.q);
			ok(leap < 0.1 * now[i].far + 0.055 + 25 * it->mpdp, __LINE__, "%s leaps %.3f m, was at most %.3f away", it->id, leap, now[i].far);
			ok(turn < 0.1 * now[i].bend + 5, __LINE__, "%s leaps %.1f degrees, was at most %.1f off", it->id, turn, now[i].bend);
			double by = most / (menu ? 0.12 : 0.18) + (to == it ? 0 : most / 0.30); // also with what it is attached to
			ok(panel || fabs(d->a - before[j].a) < by + 0.01, __LINE__, "%s: %.2f, and %.2f before", it->id, d->a, before[j].a);
		}
	}
	for (int i = 0; i < MO_GHOSTS; i++) {
		ghosts += mo_ghost(&m, i);
	}
	for (int i = 0; i < MO_ITEMS && m.on; i++) { // when there is no room for more, one of them goes at once, and what belongs to it
		bool gone = before[i].seen && find(before[i].id, now) < 0 && calm && !locked && ghosts < MO_GHOSTS - 2;
		for (int j = 0; j < MO_ITEMS && gone; j++) {
			const struct mo_item *it = &m.items[j];
			gone = !(it->used && !strcmp(it->id, before[i].id) && (it->there || sc_kind_exclusive(it->kind)));
		}
		ok(!gone || before[i].a < most / 0.12 + 0.01, __LINE__, "%s is gone at once, was %.2f", before[i].id, before[i].a);
	}
	memcpy(before, now, sizeof(before));
}

// Somebody who does everything at once. The picture must be sound in every frame, and still again a second after the last change.
static void
test_walk(void)
{
	unsigned seed = getenv("WALK_SEED") ? (unsigned)atoi(getenv("WALK_SEED")) : 1;
	int steps = getenv("WALK_STEPS") ? atoi(getenv("WALK_STEPS")) : 60000;
	srand(seed);
	begin(true);
	check_calm(1);
	int palm = add("palm", SC_PALM, 96, 72), menu = add("menu", SC_MENU, 280, 224), popup = add("popup", SC_POPUP, 400, 72);
	int w[10], serial = 0, kept[MO_GHOSTS] = {0}, most = 0;
	(void)palm;
	for (int i = 0; i < 10; i++) {
		w[i] = -1;
	}
	for (int s = 0; s < steps; s++) {
		int k = (int)(chance() * 10);
		if (chance() < 0.08) {
			char id[SC_NAME];
			switch ((int)(chance() * 21)) {
			case 16: sc_space(&c, 1 + (int)(chance() * 3)); break;
			case 17: sc_window_space(&c, w[k], 1 + (int)(chance() * 3)); break;
			case 18: sc_window_join(&c, w[k], w[(int)(chance() * 10)]); break;
			case 19: sc_window_split(&c, w[k]); break;
			case 20: sc_set_mode(&c, c.mode != SC_MODE_OPEN ? SC_MODE_OPEN : chance() < 0.5 ? SC_MODE_SHUT : SC_MODE_SETUP); break;
			case 0:
			case 1:
				if (w[k] < 0) {
					snprintf(id, sizeof(id), "w%d", chance() < 0.3 ? serial : ++serial);
					if (sc_node_find(&c, id) < 0) {
						w[k] = add_window(id, NULL);
						sc_window_place(&c, w[k], chance() < 0.5 ? dock : library);
					}
				}
				break;
			case 2:
				for (int all = chance() < 0.15 ? 10 : 1; all > 0; all--, k = (k + 1) % 10) {
					if (w[k] >= 0) {
						snprintf(id, sizeof(id), "bar:%s", c.nodes[w[k]].id);
						int b = sc_node_find(&c, id), g = mo_keep(&m, w[k]);
						if (g >= 0) {
							kept[g]++;
						}
						mo_keep(&m, b);
						sc_node_remove(&c, b);
						sc_node_remove(&c, w[k]);
						w[k] = -1;
					}
				}
				break;
			case 3:
				if (w[k] >= 0) {
					sc_window_min(&c, w[k], chance() < 0.5);
				}
				break;
			case 4: sc_show(&c, chance() < 0.5 ? library : control, dock); break;
			case 5: sc_hide(&c, chance() < 0.5 ? library : control); break;
			case 6: sc_recenter(&c, SC_BY_KEY); break;
			case 7: sc_room(&c, chance() < 0.3, SC_BY_KEY); break;
			case 8: sc_home(&c, SC_BY_KEY); break;
			case 9:
				if (w[k] >= 0) {
					sc_node_attach(&c, menu, w[k], 640, 780, chance() < 0.5 ? SC_ABOVE : SC_BELOW, 12);
					sc_show(&c, menu, w[k]);
				}
				break;
			case 10: sc_hide(&c, menu); break;
			case 11: sc_show(&c, popup, -1); break;
			case 12: sc_hide(&c, popup); break;
			case 13:
				if (w[k] >= 0) {
					sc_window_only(&c, chance() < 0.5 ? w[k] : -1);
				}
				break;
			case 14: in.head.q[1] = sin(chance() - 0.5), in.head.q[3] = sqrt(1 - in.head.q[1] * in.head.q[1]); break;
			default: mo_switch(&m, chance() < 0.9); break;
			}
			events();
		}
		if (chance() < 0.02) {
			for (int i = 0; i < 3; i++) {
				in.head.p[i] = (i == 1 ? 1.6 : 0) + (chance() - 0.5) * 0.8;
			}
		}
		if (chance() < 0.05) { // looks at something
			struct sc_draw d[SC_MAX_NODES];
			int n = sc_draw_list(&c, d, SC_MAX_NODES);
			if (n > 0) {
				const struct sc_draw *e = &d[(int)(chance() * n)];
				double to[3];
				place(&e->pose, (chance() - 0.5) * e->w_m, (chance() - 0.5) * e->h_m, 0, to);
				for (int i = 0; i < 3; i++) {
					in.gaze_d[i] = to[i] - in.head.p[i];
				}
			}
		}
		in.hand[1].tracked = chance() > 0.001;
		if (chance() < 0.04) {
			in.hand[1].pinch_m = in.hand[1].pinch_m > 0.03 ? 0.005 : 0.06;
		}
		for (int i = 0; i < 3; i++) {
			in.hand[1].pinch_p[i] = (i == 0 ? 0.2 : i == 1 ? 1.3 : -0.4) + 0.05 * sin(s * 0.03 + i);
		}
		double dt = chance() < 0.01 ? chance() * 3 : FRAME * (0.5 + chance());
		step(dt);
		check_calm(dt);

		struct sc_draw rule[SC_MAX_NODES];
		int n = sc_draw_list(&c, rule, SC_MAX_NODES), seen = 0;
		bool twice[MO_ITEMS] = {false};
		OK(count <= MO_ITEMS);
		for (int i = 0; i < count; i++) {
			const struct mo_draw *d = &list[i];
			int id = d->node >= 0 ? d->node : SC_MAX_NODES + d->ghost;
			OK((d->node >= 0) != (d->ghost >= 0) && id >= 0 && id < MO_ITEMS && !twice[id]);
			twice[id] = true;
			OK(d->a > 0 && d->a <= 1 && d->dim >= pow(0.45, 2.2) - 1e-9 && d->dim <= 1);
			OK(isfinite(d->pose.p[0] + d->pose.p[1] + d->pose.p[2]) && isfinite(d->w_m) && d->w_m > 0 && d->w_m < 20 && d->h_m > 0);
			NEAR(d->pose.q[0] * d->pose.q[0] + d->pose.q[1] * d->pose.q[1] + d->pose.q[2] * d->pose.q[2] + d->pose.q[3] * d->pose.q[3], 1, 1e-6);
			OK(d->node < 0 || c.nodes[d->node].used);
			seen += d->ghost >= 0;
		}
		most = seen > most ? seen : most;
		// Those of the rules are in the same order
		int k0 = 0;
		for (int i = 0; i < count; i++) {
			for (int j = 0; j < n; j++) {
				if (rule[j].node == list[i].node) {
					OK(j >= k0);
					k0 = j;
				}
			}
		}
		if (s % 1500 == 1499) { // everything comes to rest
			in.hand[1].pinch_m = 0.06;
			sc_set_mode(&c, SC_MODE_OPEN);
			for (int i = 0; i < 180; i++) {
				step(FRAME);
				check_calm(FRAME);
			}
			n = sc_draw_list(&c, rule, SC_MAX_NODES);
			int far = 0; // a panel the user has gone too far away from is not seen at all
			for (int j = 0; j < n; j++) {
				const struct mo_draw *d = drawn(rule[j].node);
				if (d->node < 0) {
					far += sc_kind_exclusive(c.nodes[rule[j].node].kind);
					continue;
				}
				ok(apart(d->pose.p, rule[j].pose.p) < 1e-9 && fabs(d->w_m - rule[j].w_m) < 1e-9 && angle(d->pose.q, rule[j].pose.q) < 1e-4, __LINE__,
				   "%s does not come to rest: %.6f m away", c.nodes[rule[j].node].id, apart(d->pose.p, rule[j].pose.p));
				OK(d->a == 1 || sc_kind_exclusive(c.nodes[rule[j].node].kind));
			}
			OK(count == n - far);
			for (int i = 0; i < MO_GHOSTS; i++) {
				OK(!mo_ghost(&m, i));
			}
		}
	}
	printf("  %d windows, ghosts", serial);
	for (int i = 0; i < MO_GHOSTS; i++) {
		printf(" %d", kept[i]);
	}
	printf(", at most %d at once\n", most);
	OK(serial > 100 && most >= MO_GHOSTS / 2);
}

int
main(int argc, char *argv[])
{
	static const struct
	{
		const char *name;
		void (*run)(void);
	} groups[] = {
	    {"3.11 switched off the picture is that of the rules", test_off},
	    {"3.11 a window comes and goes", test_window},
	    {"3.11 ghosts", test_ghosts},
	    {"3.11 panels, one in place of another one", test_panels},
	    {"3.11 half way back", test_turns_round},
	    {"3.11 menu and palm button", test_menu_and_palm},
	    {"3.11 the rest comes and goes", test_fades},
	    {"3.11 to another place", test_slide},
	    {"3.11 the view is recentered", test_cut},
	    {"3.11 a window in the hand", test_held},
	    {"3.11 a group in the hand", test_held_group},
	    {"3.11 what goes, on something that goes elsewhere", test_goes_along},
	    {"3.11 another space", test_space},
	    {"3.11 locked", test_shut},
	    {"3.11 too near, too far at the side", test_away},
	    {"3.11 looking at the room", test_room},
	    {"3.11 while a recording stands", test_still},
	    {"3.11 a random walk", test_walk},
	};
	int bad = 0;
	for (unsigned i = 0; i < sizeof(groups) / sizeof(groups[0]); i++) {
		if (argc > 1 && argv[1][0] && !strstr(groups[i].name, argv[1])) {
			continue;
		}
		group = groups[i].name;
		checks = failures = 0;
		groups[i].run();
		printf("%s: motion %s, %d checks\n", failures ? "FAIL" : "PASS", group, checks);
		bad += failures > 0;
	}
	return bad > 0;
}
