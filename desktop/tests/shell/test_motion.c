// SPDX-License-Identifier: BSL-1.0
/*
 * test_motion.c - tests of the animations (shell_motion.c) against desktop/docs/05-shell.md 3.11; run.sh builds and starts
 * them. Every kind of coming, going and sliding is compared with the table of that section frame by frame, and then a
 * random walk looks for pictures that must not exist.
 */
#include "../../src/psl-spaced/shell_motion.h"

#include <math.h>
#include <stdarg.h>
#include <stdint.h>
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

// The same as seen from two things: 0 when a belongs to one of them as b does to the other.
static double
apart_on(const struct sc_pose *on_a, const double a[3], const struct sc_pose *on_b, const double b[3])
{
	double of[2][3];
	for (int k = 0; k < 2; k++) {
		const struct sc_pose *on = k ? on_b : on_a;
		const double *p = k ? b : a, back[4] = {-on->q[0], -on->q[1], -on->q[2], on->q[3]};
		const double v[3] = {p[0] - on->p[0], p[1] - on->p[1], p[2] - on->p[2]};
		sc_qrot(back, v, of[k]);
	}
	return apart(of[0], of[1]);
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

// The one of what is behind a panel: (0.3, 0.2) and (0, 1).
static double
soft(double x)
{
	double lo = 0, hi = 1;
	if (x <= 0 || x >= 1) {
		return x <= 0 ? 0 : 1;
	}
	for (int i = 0; i < 60; i++) {
		double s = (lo + hi) / 2, u = 1 - s;
		*(3 * u * u * s * 0.3 + 3 * u * s * s * 0 + s * s * s < x ? &lo : &hi) = s;
	}
	return 3 * (1 - lo) * (1 - lo) * lo * 0.2 + 3 * (1 - lo) * lo * lo + lo * lo * lo;
}

static double
rounded(double a) // as it is drawn: what is hardly there is not, what is nearly there is
{
	return a <= 0.004 ? 0 : a > 0.996 ? 1 : a;
}

static uint64_t dice;

static double
chance(void) // 0 ... 1, without 1; the same on every system
{
	uint64_t z = dice += 0x9e3779b97f4a7c15u;
	z = (z ^ z >> 30) * 0xbf58476d1ce4e5b9u;
	z = (z ^ z >> 27) * 0x94d049bb133111ebu;
	return (double)((z ^ z >> 31) >> 11) / 9007199254740992.0;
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
add_bar(int window)
{
	char name[SC_NAME];
	snprintf(name, sizeof(name), "bar:%s", c.nodes[window].id);
	int b = add(name, SC_BAR, 300, 104);
	struct sc_region r[2] = {{.name = "move", .kind = SC_R_MOVE, .x = 102, .y = 24, .w = 96, .h = 56},
	                         {.name = "close", .kind = SC_R_BUTTON, .x = 0, .y = 24, .w = 102, .h = 56}};
	sc_node_regions(&c, b, r, 2);
	sc_node_attach(&c, b, window, 0, 0, SC_BELOW, 0);
	sc_show(&c, b, window);
	return b;
}

static int
add_window(const char *id, int *bar)
{
	int w = add(id, SC_WINDOW, 1280, 800), b = add_bar(w);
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

static void
look_at_corner(int w, bool on) // just outside the upper left one of a window; or over everything again
{
	struct sc_pose pose;
	double mpdp, p[3];
	sc_node_drawn(&c, w, &pose, &mpdp);
	place(&pose, (-c.nodes[w].w_dp / 2 - 4) * mpdp, (c.nodes[w].h_dp / 2 + 4) * mpdp, 0, p);
	for (int i = 0; i < 3; i++) {
		in.gaze_d[i] = on ? p[i] - in.head.p[i] : i == 1 ? 0.7 : i == 2 ? -0.7 : 0;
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
switched_off(bool opaque) // opaque: the runtime cannot let anything be seen through
{
	begin(false);
	m.opaque = opaque;
	int bar, w = add_window("one", &bar), menu = add("menu", SC_MENU, 280, 700), dialog = add("dialog", SC_DIALOG, 420, 300);
	int corner = add("corner", SC_CORNER, 40, 40), seen[5] = {0};
	sc_node_attach(&c, menu, bar, 150, 80, SC_BELOW, 12);
	sc_show(&c, add("popup", SC_POPUP, 400, 72), -1); // it is there all the time
	for (int i = 0; i < 520; i++) {
		if (i == 5) {
			sc_window_place(&c, w, dock);
		} else if (i == 60) {
			sc_show(&c, library, dock);
		} else if (i == 150) {
			sc_show(&c, control, dock);
		} else if (i == 200) {
			sc_recenter(&c, SC_BY_KEY);
		} else if (i == 250) {
			sc_hide(&c, control);
		} else if (i == 280) {
			sc_show(&c, menu, bar);
		} else if (i == 320) {
			sc_show(&c, dialog, -1); // the menu goes (3.6)
		} else if (i == 400) {
			sc_hide(&c, dialog);
		} else if (i == 440) {
			sc_window_min(&c, w, true);
		}
		look_at_corner(w, (i >= 215 && i < 240) || (i >= 405 && i < 430));
		step(FRAME);
		struct sc_draw want[SC_MAX_NODES];
		int n = sc_draw_list(&c, want, SC_MAX_NODES);
		OK(n == count);
		bool panel = c.nodes[library].visible || c.nodes[control].visible || c.nodes[dialog].visible;
		OK(panel == ((i >= 60 && i < 250) || (i >= 320 && i < 400)) && c.nodes[menu].visible == (i >= 280 && i < 320));
		for (int k = 0; k < n && k < count; k++) {
			int e = list[k].node;
			bool behind = e == w || e == bar || e == corner || e == dock;
			double a = opaque ? 1 : e == dock && c.nodes[menu].visible ? 0.12 : panel && behind ? 0.5 : 1;
			OK(e == want[k].node && list[k].ghost == -1 && !memcmp(&list[k].pose, &want[k].pose, sizeof(want[k].pose)) &&
			   list[k].w_m == want[k].w_m && list[k].h_m == want[k].h_m && list[k].a == a && mo_seen(&m, &c, e) == a);
			seen[e == dock ? 0 : e == w ? 1 : e == bar ? 2 : e == corner ? 3 : 4] += a < 1;
		}
	}
	OK(opaque ? seen[0] + seen[1] + seen[2] + seen[3] == 0 : seen[0] > 300 && seen[1] > 200 && seen[2] > 200 && seen[3] > 10);
	OK(seen[4] == 0 && !c.nodes[corner].visible);
	OK(mo_keep(&m, &c, w) == -1 && !mo_leaving(&m, w) && mo_seen(&m, &c, w) == 0);
}

static void
test_off(void)
{
	switched_off(false);
	switched_off(true);
	// What the runtime can do does not change with the setting.
	begin(false);
	m.opaque = true;
	mo_switch(&m, true);
	OK(m.on && m.opaque);
	mo_switch(&m, false);
	OK(!m.on && m.opaque);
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

	// After a pause it goes on where it was, as if a tenth of a second had gone by.
	sc_window_min(&c, w, true);
	step(FRAME * 3);
	step(5);
	NEAR(drawn(w)->a, 1 - curve((FRAME * 3 + 0.1) / 0.312), 1e-6);
	sc_window_min(&c, w, false);
	after(1);
	OK(drawn(w)->a == 1);

	// Its program has ended: the picture stays for 0.3 s, and what is attached to it goes with it, whatever that is attached to.
	int menu = add("menu", SC_MENU, 280, 224);
	sc_node_attach(&c, menu, bar, 150, 80, SC_BELOW, 12);
	sc_show(&c, menu, bar);
	after(0.5);
	OK(drawn(menu)->a == 1 && drawn(bar)->a == 1);
	struct sc_node was = c.nodes[w];
	int g = mo_keep(&m, &c, w), of_bar = mo_keep(&m, &c, bar);
	OK(g >= 0 && mo_ghost(&m, g) && mo_ghost(&m, of_bar));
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
			OK(ghost(of_bar)->a == d->a && drawn(menu)->a == d->a);
			rises(d, &was.pose, 1280 * was.mpdp, was.mpdp, e, __LINE__);
		} else if (x > 1 + 1e-9) {
			OK(!mo_ghost(&m, g) && d->ghost == -9 && ghost(of_bar)->ghost == -9 && at(menu) == -1);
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
		g[i] = mo_keep(&m, &c, w[i]);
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
	OK(mo_keep(&m, &c, unseen) == -1);
	OK(mo_keep(&m, &c, -1) == -1 && mo_keep(&m, &c, SC_MAX_NODES) == -1 && !mo_ghost(&m, -1) && !mo_ghost(&m, MO_GHOSTS));
}

static void
test_panels(void)
{
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	sc_show(&c, library, dock);
	struct sc_node n = c.nodes[library];
	for (int i = 1; i <= 60; i++) { // alone: as a window
		step(FRAME);
		double e = curve(i * FRAME / 0.48), behind = 1 - 0.5 * soft(i * FRAME / 0.72);
		NEAR(drawn(w)->a, rounded(behind), 1e-6);
		NEAR(drawn(bar)->a, rounded(behind), 1e-6);
		NEAR(drawn(dock)->a, rounded(behind), 1e-6);
		NEAR(drawn(library)->a, rounded(e), 1e-6);
		if (e > 0.005) {
			rises(drawn(library), &n.pose, 1128 * n.mpdp, n.mpdp, e, __LINE__);
		}
	}
	OK(drawn(w)->a == 0.5 && drawn(library)->a == 1);
	sc_show(&c, control, dock); // in place of the other one: that goes first, and nothing comes back behind them
	struct sc_node old = n;
	n = c.nodes[control];
	OK(!c.nodes[library].visible && n.visible);
	const int gone = (int)ceil(0.26 / FRAME);
	for (int i = 1; i <= 60; i++) {
		step(FRAME);
		double out = 1 - curve(i * FRAME / 0.26), e = curve((i - gone) * FRAME / 0.48);
		NEAR(drawn(library)->a, rounded(out), 1e-6);
		OK(mo_leaving(&m, library) == (i < gone) && (at(library) >= 0) == (out > 0.004));
		if (out > 0.005) {
			rises(drawn(library), &old.pose, 1128 * old.mpdp, old.mpdp, out, __LINE__);
		}
		NEAR(drawn(control)->a, rounded(e), 1e-6);
		OK(i > gone || at(control) == -1);
		if (e > 0.005) {
			rises(drawn(control), &n.pose, 740 * n.mpdp, n.mpdp, e, __LINE__);
		}
		OK(drawn(w)->a == 0.5 && drawn(dock)->a == 0.5 && drawn(bar)->a == 0.5);
	}
	OK(drawn(control)->a == 1);
	sc_hide(&c, control); // alone: it sinks, and then the others come back
	for (int i = 1; i <= 80; i++) {
		step(FRAME);
		double e = 1 - curve(i * FRAME / 0.26), behind = 0.5 + 0.5 * soft((i - gone) * FRAME / 0.72);
		NEAR(drawn(control)->a, rounded(e), 1e-6);
		if (e > 0.005) {
			rises(drawn(control), &n.pose, 740 * n.mpdp, n.mpdp, e, __LINE__);
		}
		NEAR(drawn(w)->a, rounded(behind), 1e-6);
		NEAR(drawn(dock)->a, rounded(behind), 1e-6);
		NEAR(drawn(bar)->a, rounded(behind), 1e-6);
	}
	OK(at(control) == -1 && drawn(w)->a == 1);
	// Back to the first one before it has gone, and the second one has not been seen at all.
	sc_show(&c, library, dock);
	after(1);
	sc_show(&c, control, dock);
	after(0.1);
	double a = drawn(library)->a;
	OK(a > 0.1 && a < 0.9 && at(control) == -1);
	sc_show(&c, library, dock);
	step(FRAME);
	OK(drawn(library)->a > a && drawn(library)->a < a + 0.2 && at(control) == -1 && !mo_leaving(&m, control));
	after(0.5);
	OK(drawn(library)->a == 1 && at(control) == -1 && drawn(w)->a == 0.5);
	sc_hide(&c, library);
	after(1.2);
	// The others that come and go like this. In front of the last three nothing is as bright as before.
	static const enum sc_kind kinds[] = {SC_TASKS, SC_NOTES, SC_SPACES, SC_SETUP, SC_DIALOG, SC_POWER, SC_PIN};
	for (int k = 0; k < 7; k++) {
		int p = add("panel", kinds[k], 420, 508);
		const bool setup = kinds[k] == SC_SETUP;
		double out = k < 3 ? 0.26 : 0.30;
		sc_set_mode(&c, setup ? SC_MODE_SETUP : SC_MODE_OPEN);
		after(1.5);
		sc_show(&c, p, -1);
		n = c.nodes[p];
		OK(n.visible);
		step(FRAME * 6);
		double e = curve(FRAME * 6 / 0.48);
		NEAR(drawn(p)->a, e, 0.0041);
		rises(drawn(p), &n.pose, 420 * n.mpdp, n.mpdp, e, __LINE__);
		OK(setup ? drawn(w)->node < 0 : fabs(drawn(w)->a - (1 - 0.5 * soft(FRAME * 6 / 0.72))) < 1e-6);
		after(0.8);
		OK(drawn(p)->a == 1 && (setup || (drawn(w)->a == 0.5 && drawn(dock)->a == 0.5)));
		sc_hide(&c, p);
		step(FRAME * 6);
		e = 1 - curve(FRAME * 6 / out);
		NEAR(drawn(p)->a, e, 0.0041);
		rises(drawn(p), &n.pose, 420 * n.mpdp, n.mpdp, e, __LINE__);
		mo_keep(&m, &c, p); // the last picture of it stays, and counts like the panel
		sc_node_remove(&c, p);
		step(FRAME * 6);
		OK(setup || drawn(w)->a == 0.5);
		after(1.2);
		OK(setup || drawn(w)->a == 1);
	}
}

// 3.4: what is behind a panel is seen through, for as long as one is in the picture. It always goes from what is seen now.
static void
test_behind(void)
{
	begin(true);
	int bar, w = add_window("one", &bar), other = add_window("other", NULL), menu = add("menu", SC_MENU, 280, 224);
	int tip = add("tip", SC_TIP, 96, 36), popup = add("popup", SC_POPUP, 400, 72), toast = add("toast", SC_TOAST, 300, 56);
	int corner = add("corner", SC_CORNER, 40, 40);
	sc_window_place(&c, other, dock);
	sc_window_place(&c, w, dock);
	after(1);
	sc_show(&c, popup, -1); // these change nothing
	sc_show(&c, toast, -1);
	sc_node_attach(&c, tip, dock, 320, 0, SC_ABOVE, 8);
	sc_show(&c, tip, dock);
	after(1);
	OK(drawn(w)->a == 1 && drawn(dock)->a == 1 && drawn(bar)->a == 1 && drawn(popup)->a == 1 && drawn(toast)->a == 1 && drawn(tip)->a == 1);
	// To and fro in the middle
	sc_show(&c, control, dock);
	double was = 1;
	for (int i = 1; i <= 15; i++) {
		step(FRAME);
		was = drawn(w)->a;
	}
	OK(was > 0.55 && was < 0.95);
	sc_hide(&c, control);
	const double left = 0.26 * (1 - sc_ease_back(1 - curve(15 * FRAME / 0.48))); // so long the panel is still seen
	double from = was;
	int back = 0;
	for (int i = 1; i <= 75; i++) {
		step(FRAME);
		if (i * FRAME < left - 1e-9) { // it goes on for as long as the panel is seen
			from = 1 - 0.5 * soft((15 + i) * FRAME / 0.72);
			NEAR(drawn(w)->a, from, 1e-6);
			continue;
		}
		if (++back == 1) {
			from = drawn(w)->a;
			OK(at(control) == -1 && from < was);
			continue;
		}
		NEAR(drawn(w)->a, rounded(from + (1 - from) * soft((back - 1) * FRAME / 0.72)), 1e-6);
	}
	OK(drawn(w)->a == 1);
	// The menus and tips of the dock are not behind it, nor is anything that belongs to no window.
	sc_show(&c, control, dock);
	after(1);
	sc_node_attach(&c, menu, dock, 320, 0, SC_ABOVE, 8);
	sc_show(&c, menu, dock);
	sc_show(&c, tip, dock);
	after(1);
	OK(drawn(dock)->a == 0.5 && drawn(w)->a == 0.5 && drawn(other)->a == 0.5 && drawn(control)->a == 1);
	OK(drawn(menu)->a == 1 && drawn(popup)->a == 1 && drawn(tip)->a == (c.nodes[tip].visible ? 1 : 0));
	sc_hide(&c, menu);
	// The drop at the corner of a window
	look_at_corner(w, true);
	step(FRAME * 7);
	step(FRAME);
	OK(c.nodes[corner].visible && c.nodes[corner].parent == w && drawn(corner)->a == 0.5);
	look_at_corner(w, false);
	after(0.2);
	// A window that is closed goes from there. A new one comes when the panel has gone, as if there had never been one (3.11), while the
	// other one takes its time.
	int g = mo_keep(&m, &c, other);
	mo_keep(&m, &c, sc_node_find(&c, "bar:other"));
	sc_node_remove(&c, sc_node_find(&c, "bar:other"));
	sc_node_remove(&c, other);
	step(FRAME * 6);
	NEAR(ghost(g)->a, 0.5 * (1 - curve(FRAME * 6 / 0.30)), 1e-6);
	after(0.5);
	int late, two = add_window("two", &late);
	sc_window_place(&c, two, dock);
	sc_node_attach(&c, menu, late, 150 - 1000, 80, SC_BELOW, 12); // beside the dock
	sc_show(&c, menu, late);
	const struct sc_node n = c.nodes[two];
	const int gone = (int)ceil(0.26 / FRAME);
	OK(n.visible && c.nodes[menu].visible && !c.nodes[control].visible);
	for (int i = 1; i <= 80; i++) {
		step(FRAME);
		double e = curve((i - gone) * FRAME / 0.48), own = curve((i - gone) * FRAME / 0.24); // the bar and the menu: as long as this
		NEAR(drawn(control)->a, rounded(1 - curve(i * FRAME / 0.26)), 1e-6);
		NEAR(drawn(two)->a, rounded(e), 1e-6);
		NEAR(drawn(late)->a, rounded(e * own), 1e-6);
		NEAR(drawn(menu)->a, rounded(e * own * own), 1e-6);
		OK(i > gone || (at(two) == -1 && at(late) == -1 && at(menu) == -1));
		if (e > 0.005) {
			rises(drawn(two), &n.pose, 1280 * n.mpdp, n.mpdp, e, __LINE__);
		}
		NEAR(drawn(w)->a, rounded(0.5 + 0.5 * soft((i - gone) * FRAME / 0.72)), 1e-6);
		NEAR(drawn(dock)->a, rounded(0.5 + 0.5 * soft((i - gone) * FRAME / 0.72)), 1e-6);
	}
	OK(drawn(two)->a == 1 && drawn(w)->a == 1 && drawn(late)->a == 1);
	sc_hide(&c, menu);
	// In front of a question it comes at once, and only so much of it.
	int dialog = add("dialog", SC_DIALOG, 420, 300), three = add_window("three", NULL);
	sc_show(&c, dialog, -1);
	after(1);
	sc_window_place(&c, three, dock);
	for (int i = 1; i <= 40; i++) {
		step(FRAME);
		NEAR(drawn(three)->a, rounded(0.5 * curve(i * FRAME / 0.48)), 1e-6);
	}
	// The panel that asks is seen through itself, and as long as the question is in the picture.
	sc_hide(&c, dialog);
	after(1.2);
	sc_show(&c, control, dock);
	after(1);
	sc_show(&c, dialog, -1);
	for (int i = 1; i <= 75; i++) {
		step(FRAME);
		NEAR(drawn(control)->a, rounded(1 - 0.5 * soft(i * FRAME / 0.72)), 1e-6);
		OK(drawn(w)->a == 0.5);
	}
	OK(drawn(dialog)->a == 1);
	sc_hide(&c, dialog);
	step(FRAME * 6);
	OK(at(dialog) >= 0 && drawn(control)->a == 0.5);
	after(1.2);
	OK(drawn(control)->a == 1 && drawn(w)->a == 0.5);
	sc_hide(&c, control);
	after(1.2);
	sc_show(&c, dialog, -1);
	after(1);
	// So does one that comes up while the question goes: that makes room for nothing.
	sc_hide(&c, dialog);
	int four = add_window("four", NULL);
	sc_window_place(&c, four, dock);
	for (int i = 1; i <= 10; i++) {
		step(FRAME);
		OK(at(dialog) >= 0);
		NEAR(drawn(four)->a, rounded(0.5 * curve(i * FRAME / 0.48)), 1e-6);
	}
	after(1.2);
	OK(drawn(four)->a == 1);
	// One that still waits is put somewhere else: nobody has seen it where it was, so it does not come from there.
	sc_show(&c, control, dock);
	after(1);
	int five = add_window("five", NULL);
	sc_window_place(&c, five, dock);
	step(FRAME * 5);
	struct sc_pose there = c.nodes[five].pose;
	there.p[0] += 0.5;
	sc_window_set(&c, five, &there, 1.2);
	for (int i = 6; i <= 60; i++) {
		step(FRAME);
		double e = curve((i - gone) * FRAME / 0.48);
		NEAR(drawn(five)->a, rounded(e), 1e-6);
		if (e > 0.005) {
			rises(drawn(five), &there, 1.2, 1.2 / 1280, e, __LINE__);
		}
	}
	// So does the keyboard, which comes up with its window a few pictures later, and as fast as always. One that is there already stays.
	int keys = add("keyboard", SC_KEYBOARD, 900, 360);
	sc_show(&c, control, dock);
	after(1);
	sc_hide(&c, control);
	step(FRAME * 3);
	sc_show(&c, keys, -1);
	OK(c.nodes[keys].visible); // it can be pinched
	for (int i = 4; i <= 60; i++) {
		step(FRAME);
		OK(i > gone || at(keys) == -1);
		NEAR(drawn(keys)->a, rounded(curve((i - gone) * FRAME / 0.24)), 1e-6);
	}
	sc_hide(&c, keys);
	after(0.5);
	sc_show(&c, keys, -1);
	for (int i = 1; i <= 20; i++) {
		step(FRAME);
		NEAR(drawn(keys)->a, rounded(curve(i * FRAME / 0.24)), 1e-6); // no panel goes: at once
	}
	sc_hide(&c, keys);
	after(0.5);
	// While a recording stands: at once
	sc_show(&c, dialog, -1);
	after(1);
	sc_hide(&c, dialog);
	stand(1);
	OK(at(dialog) == -1 && drawn(three)->a == 1 && drawn(dock)->a == 1);
	sc_show(&c, control, dock);
	stand(1);
	OK(drawn(control)->a == 1 && drawn(three)->a == 0.5 && drawn(dock)->a == 0.5);
	sc_show(&c, dialog, -1);
	stand(1);
	OK(drawn(dialog)->a == 1 && drawn(control)->a == 0.5 && drawn(three)->a == 0.5);
	sc_hide(&c, dialog);
	stand(1);
	OK(drawn(control)->a == 1);
	// The user has gone to another space: nothing waits for the panel.
	sc_window_space(&c, three, 2);
	after(1);
	sc_space(&c, 2);
	sc_hide(&c, control);
	step(FRAME * 6);
	OK(mo_leaving(&m, control) && drawn(three)->a > 0.05);
	after(1.2);
	OK(drawn(three)->a == 1);
}

// 3.11: a window that is minimised goes where it is, and comes back where it is. Its bar is seen as much as it is itself.
static void
test_minimised(void)
{
	for (int group = 0; group < 2; group++) {
		begin(true);
		int bar[2], w[2] = {add_window("one", &bar[0]), add_window("two", &bar[1])};
		sc_window_place(&c, w[1], dock);
		sc_window_place(&c, w[0], dock);
		if (group) {
			sc_window_join(&c, w[1], w[0]);
		}
		after(1);
		struct sc_node was[2] = {c.nodes[w[0]], c.nodes[w[1]]};
		int shown = c.nodes[bar[0]].visible ? bar[0] : bar[1]; // a group has one bar
		OK(!group || c.nodes[bar[0]].visible != c.nodes[bar[1]].visible);
		sc_window_min(&c, w[0], true);
		for (int back = 0; back < 2; back++) {
			for (int i = 1; i <= 40; i++) {
				step(FRAME);
				double e = back ? curve(i * FRAME / 0.485) : 1 - curve(i * FRAME / 0.312);
				for (int k = 0; k <= group; k++) {
					NEAR(drawn(w[k])->a, rounded(e), 1e-6);
					if (e > 0.005) {
						NEAR(apart(drawn(w[k])->pose.p, was[k].pose.p), 0, 1e-9);
						NEAR(angle(drawn(w[k])->pose.q, was[k].pose.q), 0, 1e-4);
						NEAR(drawn(w[k])->w_m, 1280 * was[k].mpdp, 1e-9);
					}
				}
				NEAR(drawn(shown)->a, drawn(w[0])->a, 1e-9);
				OK(group || drawn(w[1])->a == 1);
			}
			OK(back ? drawn(w[0])->a == 1 : at(w[0]) == -1 && at(shown) == -1);
			if (!back) {
				sc_window_min(&c, w[0], false);
				OK(c.nodes[w[0]].visible);
			}
		}
		// Half way back
		sc_window_min(&c, w[0], true);
		after(0.1);
		double a = drawn(w[0])->a;
		sc_window_min(&c, w[0], false);
		step(FRAME);
		OK(a > 0.1 && a < 0.9 && drawn(w[0])->a > a && drawn(w[0])->a < a + 0.2 && drawn(shown)->a == drawn(w[0])->a);
		after(0.5);
		OK(drawn(w[0])->a == 1 && drawn(shown)->a == 1);
		// It is closed afterwards: like any other
		int g = mo_keep(&m, &c, w[0]);
		sc_node_remove(&c, bar[0]);
		sc_node_remove(&c, w[0]);
		step(FRAME * 6);
		rises(ghost(g), &was[0].pose, 1280 * was[0].mpdp, was[0].mpdp, 1 - curve(FRAME * 6 / 0.30), __LINE__);
	}
	// Another window comes where one was that has been closed while it was minimised: like any other
	begin(true);
	int before = add_window("before", NULL);
	sc_window_place(&c, before, dock);
	after(1);
	sc_window_min(&c, before, true);
	after(1);
	OK(mo_keep(&m, &c, sc_node_find(&c, "bar:before")) == -1 && mo_keep(&m, &c, before) == -1);
	sc_node_remove(&c, sc_node_find(&c, "bar:before"));
	sc_node_remove(&c, before);
	int next = add_window("next", NULL);
	OK(next == before);
	sc_window_place(&c, next, dock);
	step(FRAME * 6);
	NEAR(drawn(next)->a, curve(FRAME * 6 / 0.48), 1e-6);
	rises(drawn(next), &c.nodes[next].pose, 1280 * c.nodes[next].mpdp, c.nodes[next].mpdp, curve(FRAME * 6 / 0.48), __LINE__);
	// It is called while the library is open: first that goes, then it comes, where it was.
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	sc_window_min(&c, w, true);
	after(0.5);
	sc_show(&c, library, dock);
	after(1);
	sc_window_raise(&c, w, library);
	OK(c.nodes[w].visible && !c.nodes[library].visible);
	const int gone = (int)ceil(0.26 / FRAME);
	for (int i = 1; i <= 60; i++) {
		step(FRAME);
		NEAR(drawn(w)->a, rounded(curve((i - gone) * FRAME / 0.485)), 1e-6);
		OK(drawn(bar)->a == drawn(w)->a);
		if (drawn(w)->a > 0.005) { // it may still be a little further back (3.4)
			struct sc_pose rule;
			double mpdp;
			sc_node_drawn(&c, w, &rule, &mpdp);
			NEAR(apart(drawn(w)->pose.p, rule.p), 0, 1e-9);
		}
	}
	OK(drawn(w)->a == 1);
	// With the menu of its bar. Each of the three may have any place in the table, the next one takes what has become free: in every
	// order all of it goes together, and nothing is seen once more when that is over.
	for (int order = 0; order < 6; order++) {
		begin(true);
		int first = order % 3, second = (first + 1 + order / 3) % 3, place_of[] = {first, second, 3 - first - second};
		int room[] = {add("a", SC_TOAST, 240, 48), add("b", SC_TOAST, 240, 48), add("c", SC_TOAST, 240, 48)}, all[3];
		for (int k = 0; k < 3; k++) {
			sc_node_remove(&c, room[place_of[k]]);
			all[k] = k == 0 ? add("one", SC_WINDOW, 1280, 800) : k == 1 ? add("bar:one", SC_BAR, 300, 104) : add("menu", SC_MENU, 280, 224);
			OK(all[k] == room[place_of[k]]);
		}
		sc_node_attach(&c, all[1], all[0], 0, 0, SC_BELOW, 0);
		sc_node_attach(&c, all[2], all[1], 150, 80, SC_BELOW, 12);
		sc_show(&c, all[1], all[0]);
		sc_window_place(&c, all[0], dock);
		sc_show(&c, all[2], all[1]);
		after(1);
		OK(drawn(all[0])->a == 1 && drawn(all[1])->a == 1 && drawn(all[2])->a == 1);
		sc_window_min(&c, all[0], true);
		for (int i = 1; i <= 40; i++) {
			step(FRAME);
			for (int k = 0; k < 3; k++) {
				NEAR(drawn(all[k])->a, rounded(1 - curve(i * FRAME / 0.312)), 1e-6);
			}
		}
	}
}

static void
turn_to(double yaw) // the head
{
	in.head.q[1] = sin(yaw * PI / 360);
	in.head.q[3] = cos(yaw * PI / 360);
}

// 3.7: panels in front of the head do not slide through the room. They go where they were and come where they are, the last 32 dp from the
// side where they were. The keyboard goes along with a dialog, in the same way.
static void
test_hop(void)
{
	static const struct
	{
		const char *id;
		enum sc_kind kind;
		double w, h;
	} all[] = {
	    {"dialog", SC_DIALOG, 420, 300},       {"power", SC_POWER, 420, 300},    {"toast", SC_TOAST, 300, 56},
	    {"volume", SC_VOLUME, 96, 336},        {"popup", SC_POPUP, 400, 72},     {"immersion", SC_IMMERSION, 300, 56},
	    {"lesson", SC_LESSON, 520, 176},       {"setup", SC_SETUP, 744, 480},
	};
	const int out = (int)ceil(0.18 / FRAME - 1e-9);
	for (int k = 0; k < 8; k++) {
		begin(true);
		int n = add(all[k].id, all[k].kind, all[k].w, all[k].h), keyboard = add("keyboard", SC_KEYBOARD, 900, 360), both = k == 0 ? 2 : 1;
		sc_set_mode(&c, all[k].kind == SC_SETUP ? SC_MODE_SETUP : SC_MODE_OPEN);
		sc_show(&c, n, -1);
		if (k == 0) {
			sc_show(&c, keyboard, n);
		}
		after(1);
		for (int side = -1; side <= 1; side += 2) { // turned to the right, and back to the left
			const int e[2] = {n, keyboard};
			struct sc_pose was[2] = {drawn(n)->pose, drawn(keyboard)->pose};
			turn_to(side < 0 ? -70 : 0);
			int wait = 0;
			while (apart(c.nodes[n].pose.p, was[0].p) < 0.1 && wait++ < 100) {
				step(FRAME);
			}
			OK(wait < 100 && (k || apart(c.nodes[keyboard].pose.p, was[1].p) > 0.1));
			for (int i = 1; i <= 70; i++) {
				double gone = curve(i * FRAME / 0.18), come = curve((i - out) * FRAME / 0.66);
				for (int j = 0; j < both; j++) {
					const struct mo_draw *d = drawn(e[j]);
					const struct sc_node *r = &c.nodes[e[j]];
					NEAR(d->a, rounded(i < out ? 1 - gone : come), 1e-6);
					if (i < out && 1 - gone > 0.005) {
						NEAR(apart(d->pose.p, was[j].p), 0, 1e-9);
						NEAR(angle(d->pose.q, was[j].q), 0, 1e-4);
					} else if (i > out && come > 0.005) {
						double x[3] = {1, 0, 0}, right[3], v[3], z[3] = {0, 0, 1}, front[3], along = 0, off = 0;
						sc_qrot(r->pose.q, x, right);
						sc_qrot(r->pose.q, z, front);
						for (int a = 0; a < 3; a++) {
							v[a] = d->pose.p[a] - r->pose.p[a];
							along += v[a] * right[a];
							off += v[a] * front[a];
						}
						NEAR(apart(d->pose.p, r->pose.p), 32 * r->mpdp * (1 - come), 1e-6); // so far from its place
						NEAR(off, 0, 1e-9);                                                  // in its own plane
						OK(1 - come < 0.01 || along * side > 0.9 * 32 * r->mpdp * (1 - come)); // it was on this side
						NEAR(angle(d->pose.q, r->pose.q), 0, 1e-4);
						NEAR(d->w_m, r->w_dp * r->mpdp, 1e-9);
					}
				}
				step(FRAME);
			}
			OK(drawn(n)->a == 1 && apart(drawn(n)->pose.p, c.nodes[n].pose.p) < 1e-9);
		}
	}
	// Once more while it is on its way out: it comes where it is by then. While it comes: it goes from there, and nothing leaps.
	begin(true);
	int n = add("dialog", SC_DIALOG, 420, 300);
	sc_show(&c, n, -1);
	after(1);
	struct sc_pose first = drawn(n)->pose, to = first; // not so far that the rules would put it somewhere else once more
	to.p[0] -= 0.2;
	c.nodes[n].pose = to;
	step(FRAME * 5);
	double a = drawn(n)->a;
	NEAR(a, 1 - curve(5 * FRAME / 0.18), 1e-6);
	to.p[0] -= 0.15;
	c.nodes[n].pose = to;
	step(FRAME);
	NEAR(drawn(n)->a, 1 - curve(6 * FRAME / 0.18), 1e-6);
	NEAR(apart(drawn(n)->pose.p, first.p), 0, 1e-9);
	for (int i = 7; i < out; i++) {
		step(FRAME);
	}
	step(FRAME);
	OK(at(n) == -1);
	for (int i = 1; i <= 14; i++) {
		step(FRAME);
	}
	a = drawn(n)->a;
	NEAR(a, curve(14 * FRAME / 0.66), 1e-6);
	struct sc_pose half = drawn(n)->pose;
	NEAR(apart(half.p, to.p), 32 * c.nodes[n].mpdp * (1 - a), 1e-6);
	c.nodes[n].pose = first;
	step(FRAME);
	OK(drawn(n)->a < a && drawn(n)->a > a - 0.3);
	NEAR(apart(drawn(n)->pose.p, half.p), 0, 1e-9);
	after(1);
	OK(drawn(n)->a == 1 && apart(drawn(n)->pose.p, first.p) < 1e-9);
	// It is closed on the way: it goes where it is seen.
	c.nodes[n].pose = to;
	step(FRAME * 4);
	a = drawn(n)->a;
	sc_hide(&c, n);
	step(FRAME * 4);
	NEAR(drawn(n)->a, a * (1 - curve(FRAME * 4 / 0.30)), 1e-6);
	after(0.4);
	OK(at(n) == -1);
	sc_show(&c, n, -1);
	step(FRAME * 6);
	NEAR(drawn(n)->a, curve(FRAME * 6 / 0.48), 1e-6); // the next time it only comes
	after(1);
	// The same when it is opened again before it has gone, and somewhere else by now
	c.nodes[n].pose = to;
	step(FRAME * 4);
	sc_hide(&c, n);
	step(FRAME * 4);
	OK(mo_leaving(&m, n));
	sc_show(&c, n, -1);
	OK(apart(c.nodes[n].pose.p, to.p) > 0.1);
	step(FRAME * 6);
	NEAR(drawn(n)->a, curve(FRAME * 6 / 0.48), 1e-6);
	rises(drawn(n), &c.nodes[n].pose, 420 * c.nodes[n].mpdp, c.nodes[n].mpdp, curve(FRAME * 6 / 0.48), __LINE__);
	// It jumps while it is still coming: it goes on with that where it was.
	first = c.nodes[n].pose;
	c.nodes[n].pose = to;
	for (int i = 1; i < out; i++) {
		step(FRAME);
		double e = curve((6 + i) * FRAME / 0.48), gone = curve(i * FRAME / 0.18);
		NEAR(drawn(n)->a, rounded(e * (1 - gone)), 1e-6);
		if (e * (1 - gone) > 0.005) {
			rises(drawn(n), &first, 420 * c.nodes[n].mpdp, c.nodes[n].mpdp, e, __LINE__);
		}
	}
	after(1);
	OK(drawn(n)->a == 1 && apart(drawn(n)->pose.p, to.p) < 1e-9);
	// The view is recentered on the way: nothing is left of the jump.
	c.nodes[n].pose = first;
	step(FRAME * 4);
	turn_to(-70);
	step(FRAME);
	sc_recenter(&c, SC_BY_KEY);
	for (int i = 1; i <= 90; i++) {
		step(FRAME);
		double x = (i - 1) * FRAME, e = curve((x - 0.60) / 0.48);
		if (x > 0.61 && e > 0.005) {
			NEAR(drawn(n)->a, rounded(e), 1e-6);
			NEAR(apart(drawn(n)->pose.p, c.nodes[n].pose.p), 0, 1e-9);
		}
	}
	OK(drawn(n)->a == 1);
	turn_to(0);
	after(2);
	// While a recording stands, and with everything else that is put in front of the user again: no jump.
	c.nodes[n].pose = to;
	stand(1);
	OK(drawn(n)->a == 1 && apart(drawn(n)->pose.p, to.p) < 1e-9);
	c.nodes[n].pose = first;
	step(FRAME * 4);
	stand(1);
	OK(drawn(n)->a < 0.9 && drawn(n)->a > 0.1);
	c.nodes[n].pose = to;
	stand(1);
	OK(drawn(n)->a == 1 && apart(drawn(n)->pose.p, to.p) < 1e-9);
	// The keyboard goes as large as it was, and comes as large as it is (3.8).
	int keyboard = add("keyboard", SC_KEYBOARD, 900, 360);
	sc_show(&c, keyboard, n);
	after(1);
	double mpdp = c.nodes[keyboard].mpdp;
	c.nodes[keyboard].pose.p[2] -= 0.2;
	c.nodes[keyboard].mpdp = 1.3 * mpdp;
	step(FRAME * 4);
	NEAR(drawn(keyboard)->w_m, 900 * mpdp, 1e-9);
	after(FRAME * 14);
	NEAR(drawn(keyboard)->w_m, 900 * 1.3 * mpdp, 1e-9);
	OK(drawn(keyboard)->a < 0.9);
	// Without a dialog it slides.
	sc_hide(&c, keyboard);
	sc_hide(&c, n);
	after(0.5);
	sc_show(&c, keyboard, -1);
	after(1);
	first = to = c.nodes[keyboard].pose;
	to.p[0] += 0.3;
	c.nodes[keyboard].pose = to;
	step(FRAME * 7);
	OK(drawn(keyboard)->a == 1);
	NEAR(apart(drawn(keyboard)->pose.p, first.p), 0.3 * curve(FRAME * 7 / 0.66), 1e-6);
	// It is hidden on the way, and shown at a third place before it has gone: it does not go on with that way.
	sc_hide(&c, keyboard);
	step(FRAME * 6);
	OK(mo_leaving(&m, keyboard) && at(keyboard) >= 0);
	sc_show(&c, keyboard, -1);
	to.p[0] -= 0.8;
	c.nodes[keyboard].pose = to;
	step(FRAME * 6);
	NEAR(drawn(keyboard)->a, curve(FRAME * 6 / 0.24), 1e-6);
	NEAR(apart(drawn(keyboard)->pose.p, to.p), 0, 1e-9);
	after(1);
	// A dialog opens while it slides, and it has its place: that is no reason to jump.
	mpdp = c.nodes[keyboard].mpdp;
	c.nodes[keyboard].mpdp = 1.3 * mpdp;
	step(FRAME * 7);
	sc_show(&c, n, -1);
	c.nodes[keyboard].pose = to;
	c.nodes[keyboard].mpdp = 1.3 * mpdp;
	step(FRAME);
	struct mo_draw on = *drawn(keyboard);
	OK(on.a == 1 && on.w_m > 900 * 1.02 * mpdp && on.w_m < 900 * 1.28 * mpdp);
	// Now it has another one. It goes from where it is on its way, as large as it is there.
	c.nodes[keyboard].pose.p[2] -= 0.5;
	step(FRAME * 4);
	NEAR(drawn(keyboard)->a, 1 - curve(FRAME * 4 / 0.18), 1e-6);
	NEAR(drawn(keyboard)->w_m, on.w_m, 1e-9);
	NEAR(apart(drawn(keyboard)->pose.p, on.pose.p), 0, 1e-9);
}

// 3.6: the menu of a bar is in front of the dock.
static void
test_menu_over(void)
{
	begin(true);
	int bar, w = add_window("one", &bar), menu = add("menu", SC_MENU, 280, 400);
	sc_window_place(&c, w, dock);
	after(1);
	// How far down the dock begins, seen from the head: its regions say so, not its own size, which has margins nobody sees.
	sc_node_size(&c, dock, 640, 648);
	struct sc_region r[2] = {{.name = "plate", .kind = SC_R_AREA, .x = 0, .y = 260, .w = 640, .h = 120},
	                         {.name = "grip", .kind = SC_R_MOVE, .x = 270, .y = 380, .w = 100, .h = 20}};
	sc_node_regions(&c, dock, r, 2);
	sc_node_attach(&c, menu, bar, 150, 80, SC_BELOW, 12);
	double first = 0;
	for (int h = 40; h <= 700; h += 20) {
		sc_node_size(&c, menu, 280, h);
		sc_show(&c, menu, bar);
		after(0.5);
		// The same by angles: both stand upright in front of the head, so the lower edge of the one and the upper one of the other decide.
		struct sc_pose pose;
		double mpdp, low[3], high[3];
		sc_node_drawn(&c, menu, &pose, &mpdp);
		place(&pose, 0, -h * mpdp / 2, 0, low);
		sc_node_drawn(&c, dock, &pose, &mpdp);
		place(&pose, 0, (324 - 260) * mpdp, 0, high);
		bool over = atan2(low[1] - 1.6, -low[2]) < atan2(high[1] - 1.6, -high[2]);
		OK(drawn(dock)->a == (over ? 0.12 : 1));
		first = over && first == 0 ? h : first;
		sc_hide(&c, menu);
		after(0.5);
		OK(drawn(dock)->a == 1);
	}
	OK(first > 60 && first < 640);
	// There and back
	sc_node_size(&c, menu, 280, 640);
	sc_show(&c, menu, bar);
	for (int i = 1; i <= 20; i++) {
		step(FRAME);
		NEAR(drawn(dock)->a, rounded(1 - 0.88 * curve(i * FRAME / 0.24)), 1e-6);
		OK(drawn(w)->a == 1 && drawn(bar)->a == 1);
	}
	sc_hide(&c, menu);
	for (int i = 1; i <= 20; i++) {
		step(FRAME);
		NEAR(drawn(dock)->a, rounded(0.12 + 0.88 * curve(i * FRAME / 0.24)), 1e-6);
	}
	// Beside it: nothing
	sc_node_attach(&c, menu, bar, 150 - 1600, 80, SC_BELOW, 12);
	sc_show(&c, menu, bar);
	after(0.5);
	OK(c.nodes[menu].visible && drawn(dock)->a == 1);
	// Over nothing but the margin at one side of it: the same
	struct sc_region own[2] = {{.name = "plate", .kind = SC_R_AREA, .x = 260, .y = 260, .w = 120, .h = 120},
	                           {.name = "grip", .kind = SC_R_MOVE, .x = 270, .y = 380, .w = 100, .h = 20}};
	sc_node_attach(&c, menu, bar, 150 - 260, 80, SC_BELOW, 12);
	after(0.5);
	OK(drawn(dock)->a == 0.12);
	sc_node_regions(&c, dock, own, 2);
	after(0.5);
	OK(c.nodes[menu].visible && drawn(dock)->a == 1);
	sc_node_regions(&c, dock, r, 2);
	after(0.5);
	OK(drawn(dock)->a == 0.12);
	// The menu of something else: nothing, wherever it is
	sc_hide(&c, menu);
	sc_node_attach(&c, menu, w, 640, 780, SC_BELOW, 12);
	sc_show(&c, menu, w);
	after(0.5);
	OK(c.nodes[menu].visible && drawn(menu)->a == 1 && drawn(dock)->a == 1);
	sc_hide(&c, menu);
	sc_node_attach(&c, menu, dock, 320, 260, SC_ABOVE, 12);
	sc_show(&c, menu, dock);
	after(0.5);
	OK(drawn(menu)->a == 1 && drawn(dock)->a == 1);
	// With a question in front of both the stronger one of the two reasons counts, not both.
	int dialog = add("dialog", SC_DIALOG, 420, 300);
	sc_hide(&c, menu);
	sc_node_attach(&c, menu, bar, 150, 80, SC_BELOW, 12);
	sc_show(&c, dialog, -1);
	sc_show(&c, menu, bar); // the other way round it would go (3.6)
	after(1);
	OK(c.nodes[menu].visible && c.nodes[dialog].visible && drawn(dock)->a == 0.12 && drawn(w)->a == 0.5 && drawn(menu)->a == 1);
	sc_hide(&c, menu);
	after(0.5);
	OK(drawn(dock)->a == 0.5);
	// The dock goes while the menu closes: it does not come up once more.
	sc_hide(&c, dialog);
	sc_show(&c, menu, bar);
	after(1.5);
	OK(drawn(dock)->a == 0.12);
	sc_hide(&c, menu);
	sc_hide(&c, dock);
	double a = 0.12;
	for (int i = 0; i < 25; i++) {
		step(FRAME);
		OK(drawn(dock)->a <= a + 1e-9);
		a = drawn(dock)->a;
	}
	OK(at(dock) == -1);
	// Without regions all of it counts.
	sc_node_regions(&c, dock, r, 0);
	sc_show(&c, dock, -1);
	sc_node_size(&c, menu, 280, first / 2);
	sc_show(&c, menu, bar);
	after(1);
	OK(drawn(dock)->a == 0.12);
}

// Whether a ray from the head meets both rectangles, or would if they were so much larger all round. Each one is given in dp from the
// upper left corner of its node.
static bool
both(int a, const double ra[4], int b, const double rb[4], double more)
{
	struct sc_pose pa, pb, to;
	double ka, kb, eye[3];
	sc_node_drawn(&c, a, &pa, &ka);
	sc_node_drawn(&c, b, &pb, &kb);
	sc_pose_inv(&pb, &to);
	place(&to, in.head.p[0], in.head.p[1], in.head.p[2], eye); // everything as b sees it
	for (int i = 0; i <= 60; i++) {
		for (int k = 0; k <= 60; k++) {
			double x = ra[0] - more + (ra[2] + 2 * more) * i / 60, y = ra[1] - more + (ra[3] + 2 * more) * k / 60, p[3], q[3];
			place(&pa, (x - c.nodes[a].w_dp / 2) * ka, (c.nodes[a].h_dp / 2 - y) * ka, 0, p);
			place(&to, p[0], p[1], p[2], q);
			double s = eye[2] / (eye[2] - q[2]); // where the ray is in the plane of b
			if (!(s > 0)) {
				continue;
			}
			double u = (eye[0] + (q[0] - eye[0]) * s) / kb + c.nodes[b].w_dp / 2, v = c.nodes[b].h_dp / 2 - (eye[1] + (q[1] - eye[1]) * s) / kb;
			if (u >= rb[0] - more && u <= rb[0] + rb[2] + more && v >= rb[1] - more && v <= rb[1] + rb[3] + more) {
				return true;
			}
		}
	}
	return false;
}

// The same with windows that stand anywhere, and lean in any way.
static void
test_menu_anywhere(void)
{
	begin(false);
	int bar, w = add_window("one", &bar), menu = add("menu", SC_MENU, 280, 224);
	const double r[4] = {120, 50, 400, 50}, all[4] = {0, 0, 280, 224};
	struct sc_region plate = {.name = "plate", .kind = SC_R_AREA, .x = r[0], .y = r[1], .w = r[2], .h = r[3]};
	sc_node_regions(&c, dock, &plate, 1);
	sc_window_place(&c, w, dock);
	sc_node_attach(&c, menu, bar, 150, 80, SC_BELOW, 12);
	sc_show(&c, menu, bar);
	step(FRAME);
	int over = 0, beside = 0, close = 0;
	dice = 5;
	for (int i = 0; i < 1500; i++) {
		// Its lower edge is somewhere round the dock, seen from the head.
		double az = (chance() - 0.5) * 70 * PI / 180, el = (-32 + 34 * chance()) * PI / 180, d = 1 + 2 * chance();
		double turned[4] = {0, sin(-az / 2), 0, cos(az / 2)}, half = (chance() - 0.5) * 80 * PI / 360, axis[3], l = 0;
		for (int k = 0; k < 3; k++) {
			axis[k] = chance() - 0.5;
			l += axis[k] * axis[k];
		}
		double lean[4] = {axis[0] / sqrt(l) * sin(half), axis[1] / sqrt(l) * sin(half), axis[2] / sqrt(l) * sin(half), cos(half)};
		struct sc_pose pose = {{in.head.p[0] + d * cos(el) * sin(az), in.head.p[1] + d * sin(el), in.head.p[2] - d * cos(el) * cos(az)}, {0}};
		sc_qmul(turned, lean, pose.q);
		sc_window_set(&c, w, &pose, (0.8 + 0.8 * chance()) * d);
		step(FRAME);
		OK(c.nodes[menu].visible && c.nodes[dock].visible);
		double a = mo_seen(&m, &c, dock);
		if (both(menu, all, dock, r, 0) || both(dock, r, menu, all, 0)) {
			ok(a == 0.12, __LINE__, "round %d: the menu is in front of the dock, of which %.2f is seen", i, a);
			over++;
		} else if (!both(menu, all, dock, r, 12) && !both(dock, r, menu, all, 12)) {
			ok(a == 1, __LINE__, "round %d: the menu is not in front of the dock, of which %.2f is seen", i, a);
			beside++;
		} else {
			close++;
		}
	}
	ok(over > 200 && beside > 200 && close < 200, __LINE__, "%d over it, %d beside it, %d too close to say", over, beside, close);
}

// 3.11: what makes room for a panel, and what the shell wants away at once, is not in the next picture, nor is its ghost.
static void
test_at_once(void)
{
	begin(true);
	int keyboard = add("keyboard", SC_KEYBOARD, 900, 360), menu = add("menu", SC_MENU, 280, 224), w = add_window("one", NULL);
	sc_window_place(&c, w, dock);
	for (int i = 0; i < 4; i++) {
		sc_show(&c, keyboard, -1);
		after(0.5);
		OK(drawn(keyboard)->a == 1);
		if (i % 2) { // it is on its way out already
			sc_hide(&c, keyboard);
			step(FRAME * 5);
			NEAR(drawn(keyboard)->a, 1 - curve(FRAME * 5 / 0.30), 1e-6);
		}
		if (i < 2) {
			sc_show(&c, library, dock);
		} else {
			sc_hide_now(&c, keyboard);
		}
		step(FRAME);
		OK(!c.nodes[keyboard].visible && at(keyboard) == -1 && !mo_leaving(&m, keyboard) && mo_seen(&m, &c, keyboard) == 0);
		sc_hide(&c, library);
		after(1);
	}
	// It comes back as always.
	sc_show(&c, keyboard, -1);
	step(FRAME * 5);
	NEAR(drawn(keyboard)->a, curve(FRAME * 5 / 0.24), 1e-6);
	sc_hide(&c, keyboard);
	after(0.5);
	// A panel with its menu, which was not all there yet. What was behind it comes back at once, and nobody waits.
	sc_show(&c, control, dock);
	after(1);
	sc_node_attach(&c, menu, control, 200, 200, SC_BELOW, 12);
	sc_show(&c, menu, control);
	step(FRAME * 6);
	OK(drawn(menu)->a > 0.1 && drawn(menu)->a < 0.9 && drawn(w)->a == 0.5);
	sc_hide_now(&c, control);
	step(FRAME);
	OK(at(control) == -1 && at(menu) == -1);
	NEAR(drawn(w)->a, 0.5 + 0.5 * soft(FRAME / 0.72), 1e-6);
	int two = add_window("two", NULL);
	sc_window_place(&c, two, dock);
	step(FRAME * 6);
	NEAR(drawn(two)->a, curve(FRAME * 6 / 0.48), 1e-6);
	after(1);
	// Its node goes before the next picture: no ghost of it.
	sc_show(&c, control, dock);
	after(1);
	sc_node_attach(&c, menu, control, 200, 200, SC_BELOW, 12);
	sc_show(&c, menu, control);
	after(0.5);
	OK(drawn(menu)->a == 1);
	sc_hide_now(&c, control);
	OK(mo_keep(&m, &c, control) == -1);
	sc_node_remove(&c, control);
	step(FRAME);
	OK(at(menu) == -1);
	for (int i = 0; i < count; i++) {
		OK(list[i].ghost < 0);
	}
	// In the middle of the view being recentered
	sc_show(&c, keyboard, -1);
	after(0.5);
	sc_recenter(&c, SC_BY_KEY);
	step(FRAME * 5);
	OK(drawn(keyboard)->a > 0.1);
	sc_hide_now(&c, keyboard);
	step(FRAME);
	OK(at(keyboard) == -1);
	// While a recording stands
	after(2);
	sc_show(&c, keyboard, -1);
	after(0.5);
	sc_hide_now(&c, keyboard);
	stand(1);
	OK(at(keyboard) == -1);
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
	NEAR(left, 0.26, 0.03);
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
	for (i = 1; i <= 20; i++) {
		double e = curve(i * FRAME / 0.24);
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

// 3.3: the drop beside a corner is there at once and gone at once. It goes along with its window, also while that one slides.
static void
test_corner(void)
{
	begin(true);
	int w = add_window("one", NULL), drop = add("corner", SC_CORNER, 40, 40);
	sc_window_place(&c, w, dock);
	after(1);
	for (int k = 0; k < 6; k++) { // from one corner to the next
		const struct sc_node *n = &c.nodes[w];
		double p[3], mpdp, d = 20 * n->mpdp, x = (k & 1 ? 1 : -1) * (640 * n->mpdp + d), y = (k & 2 ? -1 : 1) * (400 * n->mpdp + d);
		place(&n->pose, x, y, 0, p);
		for (int i = 0; i < 3; i++) {
			in.gaze_d[i] = p[i] - in.head.p[i];
		}
		for (int i = 0; i < 20; i++) {
			struct sc_pose rule;
			step(FRAME);
			sc_node_drawn(&c, drop, &rule, &mpdp);
			OK(drawn(drop)->a == (c.nodes[drop].visible ? 1 : 0) && (at(drop) >= 0) == c.nodes[drop].visible);
			OK(!c.nodes[drop].visible || (apart(drawn(drop)->pose.p, rule.p) < 1e-9 && angle(drawn(drop)->pose.q, rule.q) < 1e-6));
		}
		OK(c.nodes[drop].visible && c.hover_corner == k % 4);
	}
	struct sc_pose to = c.nodes[w].pose;
	to.p[1] += 0.05; // less than it takes to have something else lit
	sc_window_set(&c, w, &to, 1280 * c.nodes[w].mpdp);
	for (int i = 0; i < 5; i++) {
		step(FRAME);
		double tip[3], end[3];
		const struct mo_draw *d = drawn(drop), *on = drawn(w);
		place(&d->pose, -d->w_m / 2, d->h_m / 2, 0, tip);
		place(&on->pose, on->w_m / 2, on->h_m / 2, 0, end);
		OK(c.hover_corner == 1 && apart(tip, end) < 1e-9 && apart(on->pose.p, to.p) > 0.01);
	}
	in.gaze_d[0] = 0;
	in.gaze_d[1] = 1;
	in.gaze_d[2] = -0.1;
	after(0.2);
	OK(at(drop) == -1 && !m.items[drop].used);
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
	    {"immersion", SC_IMMERSION, 300, 56, 0.24, 0.18},   {"keyboard", SC_KEYBOARD, 900, 360, 0.24, 0.30},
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
		for (int i = 1; i <= 24; i++) {
			step(FRAME);
			double e = 1 - curve(i * FRAME / all[k].out);
			ok(fabs(drawn(n)->a - (e < 0.004 ? 0 : e > 0.996 ? 1 : e)) <= 0.0041, __LINE__, "%s: %.4f, not %.4f", all[k].id, drawn(n)->a, e);
		}
		OK(at(n) == -1);
	}
	// The drop at a corner is there at once, and gone at once.
	int corner = add("corner", SC_CORNER, 40, 40), seen = 0;
	struct sc_pose pose;
	double mpdp, p[3];
	sc_node_drawn(&c, w, &pose, &mpdp);
	place(&pose, -644 * mpdp, 404 * mpdp, 0, p);
	for (int i = 0; i < 40; i++) {
		for (int k = 0; k < 3; k++) {
			in.gaze_d[k] = i / 10 % 2 ? p[k] - in.head.p[k] : k == 1 ? 0.7 : k == 2 ? -0.7 : 0;
		}
		step(FRAME);
		OK((drawn(corner)->a == 1) == c.nodes[corner].visible && (at(corner) >= 0) == c.nodes[corner].visible);
		seen += c.nodes[corner].visible;
	}
	OK(seen > 10 && seen < 35);
}

// 3.1: a window that is called from where it cannot be seen stands in its new place at once, with all that belongs to it. What it changes
// its distance with, and one that was in view all the time, slides (3.11).
static void
test_called(void)
{
	for (int i = 0; i < 6; i++) { // in view, or behind the user; alone, in a group, or behind one that stands nearer
		bool away = i & 1;
		int how = i / 2, bar;
		begin(true);
		int w = add_window("one", &bar), other = how ? add_window("two", NULL) : -1;
		sc_window_place(&c, w, dock);
		if (how) {
			sc_window_place(&c, other, w);
		}
		if (how == 1) {
			sc_window_join(&c, other, w);
		}
		after(1);
		struct sc_pose from = c.nodes[w].pose;
		double yaw = away ? 160 : 0;
		sc_direction(in.head.p, yaw, how == 2 ? -1 : 25, 1.75, from.p);
		sc_facing(in.head.p, from.p, false, from.q);
		sc_window_set(&c, w, &from, 1280 * c.nodes[w].mpdp);
		if (how == 2) {
			struct sc_pose near = from;
			sc_direction(in.head.p, 0, 0, 1.2, near.p);
			sc_facing(in.head.p, near.p, false, near.q);
			sc_window_set(&c, other, &near, 1.2);
		}
		after(1);
		struct sc_pose stood = c.nodes[w].pose, others = how ? c.nodes[other].pose : stood;
		sc_window_raise(&c, w, -1);
		for (int k = 0; k < 45; k++) {
			step(FRAME);
			const struct mo_draw *d = drawn(w);
			OK(d->a == 1);
			if (away || how < 2) { // where it belongs, with its bar, and what it is joined with
				NEAR(apart(d->pose.p, c.nodes[w].pose.p), 0, 1e-9);
				NEAR(angle(d->pose.q, c.nodes[w].pose.q), 0, 1e-6);
				NEAR(d->w_m, 1280 * c.nodes[w].mpdp, 1e-9);
				double under[3], top[3];
				const struct mo_draw *b = drawn(bar);
				place(&d->pose, 0, -d->h_m / 2, 0, under);
				place(&b->pose, 0, b->h_m / 2, 0, top);
				NEAR(apart(under, top), 0, 1e-9);
				OK(how != 1 || apart(drawn(other)->pose.p, c.nodes[other].pose.p) < 1e-9);
			} else if (k < 30) { // it comes to the front from where it stood
				OK(apart(d->pose.p, c.nodes[w].pose.p) > 1e-3 && apart(d->pose.p, stood.p) < apart(stood.p, c.nodes[w].pose.p));
			}
			if (how == 2 && k < 30) {
				double gone = apart(drawn(other)->pose.p, others.p);
				OK(gone > 0 && gone < apart(others.p, c.nodes[other].pose.p));
			}
		}
		OK((apart(stood.p, c.nodes[w].pose.p) > 1) == away && c.nodes[w].jumps == away);
		OK(how != 2 || apart(others.p, c.nodes[other].pose.p) > 0.3);
	}
	// It was on its way when it was called: it is there all the same.
	begin(true);
	int w = add_window("one", NULL);
	sc_window_place(&c, w, dock);
	after(1);
	struct sc_pose back = c.nodes[w].pose;
	sc_direction(in.head.p, 170, 0, 1.75, back.p);
	sc_facing(in.head.p, back.p, false, back.q);
	sc_window_set(&c, w, &back, 1);
	after(0.3);
	OK(apart(drawn(w)->pose.p, back.p) > 0.1);
	sc_window_raise(&c, w, dock);
	step(FRAME);
	NEAR(apart(drawn(w)->pose.p, c.nodes[w].pose.p), 0, 1e-9);
	// One that was sent away comes as always: it fades in where it belongs.
	sc_window_set(&c, w, &back, 1);
	sc_window_min(&c, w, true);
	after(1);
	OK(at(w) == -1);
	sc_window_raise(&c, w, dock);
	step(FRAME);
	OK(drawn(w)->a < 0.1);
	after(0.6);
	OK(drawn(w)->a == 1 && apart(drawn(w)->pose.p, c.nodes[w].pose.p) < 1e-9);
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
	double seen[3], wide = drawn(w)->w_m;
	memcpy(seen, drawn(w)->pose.p, sizeof(seen));
	OK(wide > 1.05 * w0 && wide < 1.15 * w0);
	sc_window_set(&c, w, &to, w0);
	step(FRAME);
	NEAR(apart(drawn(w)->pose.p, seen), 0, 0.02);
	NEAR(drawn(w)->w_m, wide, 0.01 * w0);
	after(0.7);
	NEAR(apart(drawn(w)->pose.p, to.p), 0, 1e-9);
	NEAR(drawn(w)->w_m, w0, 1e-9);
	// It turns where it is, as when it becomes one of a group: that takes as long.
	struct sc_pose turned = to;
	const double by[4] = {0, sin(15 * PI / 180), 0, cos(15 * PI / 180)};
	sc_qmul(to.q, by, turned.q);
	sc_window_set(&c, w, &turned, w0);
	for (int i = 1; i <= 50; i++) {
		step(FRAME);
		NEAR(angle(drawn(w)->pose.q, to.q), 30 * curve(i * FRAME / 0.66), 0.35);
		NEAR(apart(drawn(w)->pose.p, to.p), 0, 1e-9);
	}
	NEAR(angle(drawn(w)->pose.q, turned.q), 0, 1e-4);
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
	mo_keep(&m, &c, last);
	mo_keep(&m, &c, bar);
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
			g = mo_keep(&m, &c, gone);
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
		OK(drawn(w)->a > 0 && drawn(w)->a < 0.5);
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
	// It is over before the panel has gone that was open when it began: a new window does not wait for that.
	sc_set_mode(&c, SC_MODE_OPEN);
	sc_show(&c, library, dock);
	after(1);
	sc_set_mode(&c, SC_MODE_SETUP);
	after(0.1);
	int two = add_window("two", NULL);
	sc_window_place(&c, two, dock);
	sc_set_mode(&c, SC_MODE_OPEN);
	step(FRAME * 6);
	OK(!c.nodes[library].visible && mo_leaving(&m, library) && drawn(library)->a > 0.004 && drawn(two)->a > 0.05);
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
	double way = apart(c.nodes[two].pose.p, was.p);
	OK(!c.press.active && way > 0.1);
	for (int i = 1; i <= 120; i++) { // as they did while it was held (3.13)
		double left = way * exp(-i * FRAME / 0.15);
		NEAR(apart(drawn(two)->pose.p, c.nodes[two].pose.p), left, 1e-3 * way);
		step(FRAME);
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
		OK(drawn(bar)->a == a); // its bar is seen as much as it is itself
	}
	OK(c.press.active && c.press.is_move);
	OK(drawn(dock)->a == 1);
	// It follows the hand without delay
	NEAR(apart(drawn(w)->pose.p, c.nodes[w].pose.p), 0, 1e-9);
	in.hand[1].pinch_m = 0.06;
	for (int i = 0, open = 0; i < 22; i++) {
		step(FRAME);
		open += !c.press.active;
		d = apart(drawn(w)->pose.p, in.head.p);
		NEAR(drawn(w)->a, 1 - curve(1 - open * FRAME / 0.24) * (0.3 + 0.4 / (1 + exp(-3 * (d - 2.4)))), 0.0041);
		OK(drawn(bar)->a == drawn(w)->a);
	}
	OK(!c.press.active && drawn(w)->a == 1);
	// A question comes up while it is held: of the two reasons the stronger one counts, not both. Far away that is the hand, near it is
	// the panel.
	int dialog = add("dialog", SC_DIALOG, 420, 300);
	for (int far = 0; far < 2; far++) {
		struct sc_pose there = c.nodes[w].pose;
		for (int i = 0; i < 3; i++) {
			there.p[i] = in.head.p[i] + (there.p[i] - in.head.p[i]) * (far ? 4 : 0.9) / apart(there.p, in.head.p);
		}
		sc_window_set(&c, w, &there, 1.2);
		after(1);
		look_at(bar);
		after(0.3);
		in.hand[1].pinch_m = 0.005;
		after(0.1);
		for (int i = 0; i < 20; i++) {
			in.hand[1].pinch_p[0] += 0.003;
			step(FRAME);
		}
		OK(c.press.active && c.press.is_move);
		sc_show(&c, dialog, -1);
		after(1);
		d = apart(c.nodes[w].pose.p, in.head.p);
		double own = 1 - (0.3 + 0.4 / (1 + exp(-3 * (d - 2.4))));
		OK(c.press.active && (far ? own < 0.48 : own > 0.6));
		NEAR(drawn(w)->a, far ? own : 0.5, 1e-6);
		OK(drawn(bar)->a == drawn(w)->a);
		sc_hide(&c, dialog);
		in.hand[1].pinch_m = 0.06;
		after(1.5);
		OK(drawn(w)->a == 1);
	}
	// They make it larger: the same, but not for the drop they hold it by.
	int corner = add("corner", SC_CORNER, 40, 40);
	sc_window_place(&c, w, dock);
	after(1);
	look_at_corner(w, true);
	after(0.3);
	in.hand[1].pinch_m = 0.005;
	after(0.1);
	for (int i = 0; i < 40; i++) {
		in.hand[1].pinch_p[0] -= 0.002;
		step(FRAME);
	}
	OK(c.press.active && c.press.is_resize && c.nodes[corner].visible && drawn(corner)->a == 1);
	d = apart(c.nodes[w].pose.p, in.head.p);
	NEAR(drawn(w)->a, 1 - (0.3 + 0.4 / (1 + exp(-3 * (d - 2.4)))), 1e-6);
	OK(drawn(bar)->a == drawn(w)->a);
	in.hand[1].pinch_m = 0.06;
	after(0.5);
	OK(!c.press.active && drawn(w)->a == 1);
}

// The right hand has taken hold of the bar of a window, and the window begins to move.
static void
take_up(int bar)
{
	in.hand[1] = (struct sc_hand_in){.tracked = true, .pinch_m = 0.06, .pinch_p = {0.2, 1.3, -0.4}};
	look_at(bar);
	after(0.3);
	in.hand[1].pinch_m = 0.005;
	after(0.1);
	in.hand[1].pinch_p[0] += 0.016;
	step(FRAME);
	OK(c.press.active && c.press.is_move);
}

// 3.2: when a window is let go, the rules have it at its last place at once. Its picture goes on from where it is seen, as fast as it
// was, and comes to rest there.
static void
test_let_go(void)
{
	static const struct
	{
		double by[3]; // of the hand, in every frame
		int frames;
		double rest, tau;
		double goes; // how far it goes in the first frame, in terms of the last one in the hand
	} all[] = {
	    {{0.01, 0, 0}, 14, 0, 0.158, 1.22},     // flung
	    {{0.002, 0, 0}, 30, 0, 0.047, 0.74},    // put down while it still comes after the hand, which stops
	    {{0, 0, -0.012}, 30, 0.5, 0.087, 0},    // held beyond the farthest place
	    {{0, 0.004, 0.002}, 30, 0.5, 0.047, 0}, // it is there already
	};
	for (int k = 0; k < 4; k++) {
		begin(true);
		int bar, w = add_window("one", &bar);
		sc_window_place(&c, w, dock);
		after(1);
		take_up(bar);
		double before[3], last[3], leap = 0;
		for (int i = 0; i < all[k].frames; i++) {
			for (int j = 0; j < 3; j++) {
				in.hand[1].pinch_p[j] += all[k].by[j];
			}
			memcpy(before, drawn(w)->pose.p, sizeof(before));
			step(FRAME);
			leap = apart(drawn(w)->pose.p, before);
			NEAR(apart(drawn(w)->pose.p, c.nodes[w].pose.p), 0, 1e-9);
		}
		after(all[k].rest);
		struct mo_draw was = *drawn(w);
		in.hand[1].pinch_m = 0.06;
		step(FRAME);
		OK(!c.press.active);
		struct sc_pose rule = c.nodes[w].pose;
		double way = apart(rule.p, was.pose.p), mpdp = c.nodes[w].mpdp, bend = angle(rule.q, was.pose.q);
		OK(k == 3 || way > 0.01);
		if (all[k].goes > 0) {
			NEAR(apart(drawn(w)->pose.p, was.pose.p) / leap, all[k].goes, 0.03);
		}
		for (int i = 1; i <= 130; i++) {
			double left = exp(-i * FRAME / all[k].tau), want[3];
			const struct mo_draw *d = drawn(w);
			for (int j = 0; j < 3; j++) {
				want[j] = rule.p[j] + (was.pose.p[j] - rule.p[j]) * left;
			}
			NEAR(apart(d->pose.p, want), 0, 2e-4 * way + 1e-9);
			NEAR(d->w_m, 1280 * mpdp + (was.w_m - 1280 * mpdp) * left, 1e-3);
			NEAR(angle(d->pose.q, rule.q), bend * left, 0.02);
			memcpy(last, d->pose.p, sizeof(last));
			OK(!memcmp(&rule, &c.nodes[w].pose, sizeof(rule))); // nothing of this has to do with the rules
			step(FRAME);
		}
		NEAR(apart(drawn(w)->pose.p, rule.p), 0, 1e-9);
		// What puts it somewhere else later makes it slide as ever.
		struct sc_pose to = rule;
		to.p[1] += 0.3;
		sc_window_set(&c, w, &to, 1280 * mpdp);
		step(FRAME);
		after(0.33 - FRAME);
		NEAR(apart(drawn(w)->pose.p, rule.p), 0.3 * curve(0.5), 0.3 * 0.01);
	}
	// On its way it is taken elsewhere: it turns off from where it is seen.
	begin(true);
	int bar, w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	struct sc_pose first = c.nodes[w].pose;
	take_up(bar);
	for (int i = 0; i < 14; i++) {
		in.hand[1].pinch_p[0] += 0.02;
		step(FRAME);
	}
	in.hand[1].pinch_m = 0.06;
	after(0.05);
	double seen[3];
	memcpy(seen, drawn(w)->pose.p, sizeof(seen));
	OK(!c.press.active && apart(seen, c.nodes[w].pose.p) > 0.2);
	sc_window_set(&c, w, &first, 1280 * c.nodes[w].mpdp);
	step(FRAME);
	NEAR(apart(drawn(w)->pose.p, seen), 0, 0.03);
	after(0.7);
	NEAR(apart(drawn(w)->pose.p, first.p), 0, 1e-9);
	// Where it joins another one it goes to its place beside that like anything that the rules put somewhere else.
	begin(true);
	int other = add_window("other", NULL);
	w = add_window("one", &bar);
	struct sc_pose there;
	sc_direction(in.head.p, -30, 0, 1.75, there.p);
	sc_facing(in.head.p, there.p, false, there.q);
	sc_window_set(&c, other, &there, 1280 * sc_law(1.75, 0.839));
	sc_window_place(&c, w, -1);
	after(1);
	take_up(bar);
	const double from[2] = {in.hand[1].pinch_p[0] - in.head.p[0], in.hand[1].pinch_p[2] - in.head.p[2] - 0.08};
	for (int i = 1; i <= 120; i++) {
		double a = -fmin(i, 30) * PI / 180;
		in.hand[1].pinch_p[0] = in.head.p[0] + cos(a) * from[0] + sin(a) * from[1];
		in.hand[1].pinch_p[2] = in.head.p[2] + 0.08 - sin(a) * from[0] + cos(a) * from[1];
		step(FRAME);
	}
	struct mo_draw was = *drawn(w);
	in.hand[1].pinch_m = 0.06;
	for (int i = 1; i <= 50; i++) {
		step(FRAME);
		OK(!c.press.active && c.nodes[w].host == other);
		double way = apart(c.nodes[w].pose.p, was.pose.p);
		OK(way > 1);
		NEAR(apart(drawn(w)->pose.p, was.pose.p) / way, curve(i * FRAME / 0.66), 1e-6);
	}
	// Without animations it is there at once.
	begin(false);
	w = add_window("one", &bar);
	sc_window_place(&c, w, dock);
	after(1);
	take_up(bar);
	for (int i = 0; i < 14; i++) {
		in.hand[1].pinch_p[0] += 0.02;
		step(FRAME);
	}
	memcpy(seen, drawn(w)->pose.p, sizeof(seen));
	in.hand[1].pinch_m = 0.06;
	step(FRAME);
	OK(!c.press.active && apart(seen, c.nodes[w].pose.p) > 0.4);
	NEAR(apart(drawn(w)->pose.p, c.nodes[w].pose.p), 0, 1e-12);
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
	// Nothing is left of it when it closes because of that: nobody waits for it.
	in.head.p[0] = in.head.p[2] = 0;
	in.head.p[1] = 1.6;
	after(0.5);
	int w = add_window("one", NULL);
	sc_window_place(&c, w, dock);
	sc_show(&c, library, dock);
	after(1);
	OK(drawn(w)->a == 0.5 && apart(c.nodes[library].pose.p, pose.p) < 1e-9);
	for (int i = 0; i < 2; i++) {
		for (int k = 0; k < 3; k++) {
			in.head.p[k] = pose.p[k] + normal[k] * (i ? 0.63 : 0.6402);
		}
		step(FRAME);
		OK(c.nodes[library].visible == !i && at(library) == -1);
	}
	NEAR(drawn(w)->a, 0.5 + 0.5 * soft(FRAME / 0.72), 1e-6);
	// The others do not mind.
	in.head.p[0] = in.head.p[2] = 0;
	in.head.p[1] = 1.6;
	sc_show(&c, control, dock);
	after(1);
	const struct sc_pose of = c.nodes[control].pose;
	sc_qrot(of.q, z, normal);
	sc_qrot(of.q, x, side);
	for (int i = 0; i < 10; i++) {
		for (int k = 0; k < 3; k++) {
			in.head.p[k] = of.p[k] + normal[k] * (0.3 + 0.4 * i) + side[k] * (i % 3 - 1);
		}
		step(FRAME);
		OK(c.nodes[control].visible && drawn(control)->a == 1);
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
	// All of it takes the same time, also what comes and goes more quickly otherwise. What is attached to something is seen as that is, too.
	int keyboard = add("keyboard", SC_KEYBOARD, 744, 400), menu = add("menu", SC_MENU, 280, 224);
	for (int panel = 0; panel < 2; panel++) {
		sc_show(&c, panel ? library : keyboard, dock);
		sc_node_attach(&c, menu, panel ? library : dock, 320, 100, SC_ABOVE, 8);
		sc_show(&c, menu, dock);
		after(1);
		const int all[] = {w, dock, panel ? library : keyboard, menu};
		struct sc_pose there[4];
		double full[4];
		for (int k = 0; k < 4; k++) {
			there[k] = drawn(all[k])->pose;
			full[k] = drawn(all[k])->a;
			OK(full[k] == (panel && k < 2 ? 0.5 : 1));
		}
		for (int back = 0; back < 2; back++) {
			sc_room(&c, !back, SC_BY_KEY);
			for (int i = 1; i <= 40; i++) {
				step(FRAME);
				double e = back ? curve(i * FRAME / 0.48) : 1 - curve(i * FRAME / 0.30);
				for (int k = 0; k < 4 && e > 0.1; k++) {
					NEAR(drawn(all[k])->a, full[k] * (back && k == 3 ? e * e : e), 0.0041);
					NEAR(apart(drawn(all[k])->pose.p, there[k].p), 0, 1e-9);
				}
			}
			OK(back || count == 0);
		}
		OK(drawn(menu)->a == 1);
		sc_hide(&c, panel ? library : keyboard);
		sc_hide(&c, menu);
		after(1.2);
	}
	// A new window ends it, and does not wait for the panel that the look at the room has sent away.
	sc_show(&c, library, dock);
	after(1);
	sc_room(&c, true, SC_BY_KEY);
	after(0.1);
	int two = add_window("two", NULL);
	sc_window_place(&c, two, dock);
	sc_room(&c, false, SC_BY_PROGRAM);
	step(FRAME * 6);
	OK(!c.nodes[library].visible && mo_leaving(&m, library) && drawn(library)->a > 0.05 && drawn(two)->a > 0.05);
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
	OK(drawn(w)->a == a / 2 && drawn(two)->a == 0.5 && apart(drawn(two)->pose.p, c.nodes[two].pose.p) < 1e-9);
	bool open = c.nodes[library].visible;
	OK(open && drawn(library)->a == 1 && mo_seen(&m, &c, library) == 1 && mo_seen(&m, &c, w) == drawn(w)->a && mo_seen(&m, &c, control) == 0);
	sc_hide(&c, library);
	OK(mo_keep(&m, &c, two) == -1);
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
	// What is on its way to being seen through stays as it is, and goes on afterwards.
	sc_hide(&c, control);
	after(1.2);
	sc_show(&c, library, dock);
	after(0.2);
	a = drawn(w)->a;
	OK(a > 0.55 && a < 0.95);
	stand(20);
	OK(drawn(w)->a == a && drawn(dock)->a == a);
	step(FRAME);
	NEAR(drawn(w)->a, 1 - 0.5 * soft((0.2 + FRAME) / 0.72), 0.02);
	OK(drawn(w)->a < a);
	// So does the dock under the menu of a bar.
	int menu = add("menu", SC_MENU, 280, 700);
	sc_hide(&c, library);
	after(1.2);
	sc_node_attach(&c, menu, bar, 150, 80, SC_BELOW, 12);
	sc_show(&c, menu, bar);
	after(0.1);
	a = drawn(dock)->a;
	OK(a > 0.2 && a < 0.95);
	stand(20);
	OK(drawn(dock)->a == a);
	after(0.3);
	OK(drawn(dock)->a == 0.12);
}

// What was drawn in the frame before, by the same numbers as the items.
static struct was
{
	bool seen;
	char id[SC_NAME];
	struct sc_pose pose;
	double w_m, a;
	int parent;
	enum sc_align align;
	double ax, h;     // where on its parent, how high (dp)
	double size;      // metres per dp by the rules, 1: like those of the window it belongs to
	double on;        // the same for what it is attached to
	double far, bend; // how far it was from its place at most since it last stood there
	unsigned jumps;   // of the window that it is or belongs to
	bool leaves;      // an exclusive panel that is on its way out
} before[MO_ITEMS];
static enum sc_mode mode_before;
static bool now_hidden;     // in this step the shell wanted something away at once
static int waited, panels_in_turn, hops, covered;

// How much is seen of a node when everything has come to rest (3.4, 3.6).
static double
at_rest(int node, bool over)
{
	const enum sc_kind kind = c.nodes[node].kind;
	bool panel = false, question = false;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		bool there = c.nodes[i].used && c.nodes[i].visible;
		panel = panel || (there && sc_kind_exclusive(c.nodes[i].kind));
		question = question || (there && sc_kind_modal(c.nodes[i].kind));
	}
	bool desk = kind == SC_WINDOW || kind == SC_BAR || kind == SC_CORNER || kind == SC_DOCK;
	return kind == SC_DOCK && over ? 0.12 : (desk && panel) || ((desk || sc_kind_exclusive(kind)) && question) ? 0.5 : 1;
}

// Whether the menu covers a part of the dock, asked with rays from the head through many points of it; the dock is larger by so much on
// every side (dp). It has no regions, so all of it counts.
static bool
hits_dock(int menu, double more)
{
	struct sc_pose of, on;
	double mpdp, dock_mpdp;
	if (!c.nodes[menu].visible || !c.nodes[dock].visible || c.nodes[c.nodes[menu].parent].kind != SC_BAR) {
		return false;
	}
	sc_node_drawn(&c, menu, &of, &mpdp);
	sc_node_drawn(&c, dock, &on, &dock_mpdp);
	for (int i = 0; i < 61 * 61; i++) {
		double p[3], x[3] = {1, 0, 0}, y[3] = {0, 1, 0}, z[3] = {0, 0, 1}, a[3], b[3], n[3], up = 0, down = 0, u = 0, v = 0;
		place(&of, (i % 61 / 60.0 - 0.5) * c.nodes[menu].w_dp * mpdp, (i / 61 / 60.0 - 0.5) * c.nodes[menu].h_dp * mpdp, 0, p);
		sc_qrot(on.q, x, a);
		sc_qrot(on.q, y, b);
		sc_qrot(on.q, z, n);
		for (int k = 0; k < 3; k++) {
			up += (on.p[k] - c.head.p[k]) * n[k];
			down += (p[k] - c.head.p[k]) * n[k];
		}
		if (fabs(down) < 1e-9 || up / down <= 0) {
			continue;
		}
		for (int k = 0; k < 3; k++) {
			double at = c.head.p[k] + (p[k] - c.head.p[k]) * up / down - on.p[k];
			u += at * a[k];
			v += at * b[k];
		}
		if (fabs(u) < (c.nodes[dock].w_dp / 2 + more) * dock_mpdp && fabs(v) < (c.nodes[dock].h_dp / 2 + more) * dock_mpdp) {
			return true;
		}
	}
	return false;
}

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
	static double other_for; // for so long nothing of that kind has happened
	static int space;
	static bool room;
	static unsigned long brought;
	static int hung[MO_ITEMS]; // 1 + what a menu that was there hung on, also when too little of it was seen for it to be drawn
	bool calm = dt < 1.6 * FRAME, locked = c.mode == SC_MODE_SHUT && mode_before != SC_MODE_SHUT, leaves = false;
	// The room, another space, another mode, the view recentered: everything changes at once.
	other_for = c.mode != mode_before || c.space != space || c.room != room || c.brought != brought ? 0 : other_for + fmin(dt, 0.1);
	space = c.space;
	room = c.room;
	brought = c.brought;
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
		const struct mo_item *root = it; // the menu of a bar belongs to the window of the bar
		while (root->parent >= 0) {
			root = &m.items[root->parent];
		}
		now[i] = (struct was){.seen = true, .pose = d->pose, .w_m = d->w_m, .a = d->a, .parent = it->parent, .align = it->align,
		                      .size = it->mpdp / root->mpdp, .on = to->mpdp / root->mpdp, .jumps = root->jumps};
		if (d->node >= 0) {
			now[i].ax = c.nodes[d->node].ax;
			now[i].h = c.nodes[d->node].h_dp;
		}
		memcpy(now[i].id, it->id, sizeof(now[i].id));
		OK(!locked || (d->node >= 0 && it->there));
		now[i].leaves = panel && !it->there;
		leaves = leaves || now[i].leaves;
		// Of about the size that the rules give it, or on the way from a larger one. In metres that can be a lot: 11 m away (3.2) a
		// window is as large as it looked when the user had come close to it (2.2). What hangs on it goes along on its way out.
		double by = to != it ? to->scale * to->mpdp / it->on_mpdp : it->s < 1 ? it->from_mpdp / it->mpdp : 1, wide = it->w_m * fmax(1, by);
		ok(d->w_m < 3 * wide || (j >= 0 && d->w_m < 1.001 * before[j].w_m), __LINE__, "%s is %.2f m wide, not %.2f", it->id, d->w_m, wide);
		if (j < 0) {
			// Opened once more elsewhere, as below, but where it was the bar was only just coming: nothing of the two was seen yet.
			bool elsewhere = menu && hung[i] != 0 && hung[i] != 1 + it->parent;
			OK(!calm || panel || it->kind == SC_CORNER || elsewhere || d->a < most / 0.12 + 0.01);
			continue;
		}
		double far = apart(it->pose.p, before[j].pose.p), bend = angle(it->pose.q, before[j].pose.q);
		now[i].far = fmax(far < 1e-6 ? 0 : fmax(before[j].far, far), to == it ? 0 : now[it->parent].far);
		now[i].bend = fmax(bend < 1e-3 ? 0 : fmax(before[j].bend, bend), to == it ? 0 : now[it->parent].bend);
		bool goes_by_it = it->held > 0 || it->kind == SC_CURSOR || it->kind == SC_PALM || it->kind == SC_CORNER;
		for (int p = it->parent; p >= 0 && !goes_by_it; p = m.items[p].parent) { // the menu of a bar: that belongs to a window
			int then = find(m.items[p].id, before);
			goes_by_it = m.items[p].held > 0 || (then >= 0 && now[p].seen && now[p].h != before[then].h); // the hand has made it higher
		}
		// Opened once more, elsewhere, or another one; or its window has been put where the two are not of the same size (2.2), or taken
		// into the hand by somebody who has walked: that changes the size of its bar at once.
		bool other = menu && (it->parent != before[j].parent || it->align != before[j].align || now[i].ax != before[j].ax ||
		                      now[i].h != before[j].h || fabs(now[i].size / before[j].size - 1) > 0.02 ||
		                      fabs(now[i].on / before[j].on - 1) > 0.02);
		bool called = root->jumps != before[j].jumps; // from out of view (3.1): it is there at once, with all that belongs to it
		OK(!called || it != root || !it->there || it->v < 1 || m.cut_t >= 0 || apart(d->pose.p, it->pose.p) < 1e-9);
		if (calm && !goes_by_it && !other && !called && fmin(d->a, before[j].a) > 0.1) { // fainter: it may have begun anew at another place
			double leap = apart(d->pose.p, before[j].pose.p), turn = angle(d->pose.q, before[j].pose.q);
			int on = (int)(root - m.items), then = find(root->id, before);
			if (root != it && now[on].seen && then >= 0) { // it goes along with a window, which may be large and far away
				leap = fmin(leap, apart_on(&now[on].pose, d->pose.p, &before[then].pose, before[j].pose.p));
			}
			ok(leap < 0.1 * now[i].far + 0.055 + 25 * it->mpdp, __LINE__, "%s leaps %.3f m, was at most %.3f away", it->id, leap, now[i].far);
			ok(turn < 0.1 * now[i].bend + 5, __LINE__, "%s leaps %.1f degrees, was at most %.1f off", it->id, turn, now[i].bend);
			double fades = most / (menu ? 0.12 : 0.18) + (to == it ? 0 : most / 0.30); // also with what it is attached to
			fades += it->kind == SC_DOCK || to->kind == SC_DOCK ? most / 0.24 : 0;
			ok(panel || fabs(d->a - before[j].a) < fades + 0.01, __LINE__, "%s: %.2f, and %.2f before", it->id, d->a, before[j].a);
		}
	}
	for (int i = 0; i < MO_GHOSTS; i++) {
		ghosts += mo_ghost(&m, i);
	}
	// One panel after the other, and a new window after the panel. When everything has changed at once, all of it comes and goes together.
	int panels = 0;
	for (int i = 0; i < MO_ITEMS && m.on && other_for > 1.2; i++) {
		const struct mo_item *it = &m.items[i];
		panels += now[i].seen && sc_kind_exclusive(it->kind);
		OK(!(leaves && now[i].seen && it->kind == SC_WINDOW && it->there && find(now[i].id, before) < 0) || it->a < 0.05);
		waited += it->used && it->waits;
		panels_in_turn += now[i].leaves;
	}
	OK(panels <= 1);
	for (int i = 0; i < MO_ITEMS && m.on; i++) {
		hops += m.items[i].used && m.items[i].hop == MO_COMES;
	}
	for (int i = 0; i < MO_ITEMS && m.on; i++) { // when there is no room for more, one of them goes at once, and what belongs to it
		bool gone = before[i].seen && find(before[i].id, now) < 0 && calm && !locked && !now_hidden && ghosts < MO_GHOSTS - 2 &&
		            strcmp(before[i].id, "keyboard") != 0 && strcmp(before[i].id, "corner") != 0;
		for (int p = before[i].parent; p >= 0 && gone && before[p].seen; p = before[p].parent) {
			// The same window is there again: its ghost goes, with all it had. Or it comes back at another place before it has gone.
			gone = p < SC_MAX_NODES ? !m.items[p].there || m.items[p].a >= before[p].a : sc_node_find(&c, before[p].id) < 0;
		}
		for (int j = 0; j < MO_ITEMS && gone; j++) {
			const struct mo_item *it = &m.items[j];
			gone = !(it->used && !strcmp(it->id, before[i].id) && (it->there || sc_kind_exclusive(it->kind)));
		}
		ok(!gone || before[i].a < most / 0.12 + 0.01, __LINE__, "%s is gone at once, was %.2f", before[i].id, before[i].a);
	}
	for (int i = 0; i < MO_ITEMS; i++) {
		const struct mo_item *it = &m.items[i];
		hung[i] = it->used && it->there && it->kind == SC_MENU ? 1 + it->parent : 0;
	}
	memcpy(before, now, sizeof(before));
	now_hidden = false;
}

// For how long an item still goes on its way to being seen through, because it was on its way out when the panel came and is there again:
// a space is left and entered again at once. A new one is seen through from the start (3.11). Called once per frame.
static double
back_again(int item, double dt)
{
	static struct
	{
		char id[SC_NAME];
		bool out;
		double left;
	} last[MO_ITEMS], now[MO_ITEMS];
	if (item >= 0) {
		return now[item].left;
	}
	memcpy(last, now, sizeof(last));
	memset(now, 0, sizeof(now));
	for (int i = 0; i < MO_ITEMS; i++) {
		const struct mo_item *it = &m.items[i];
		if (!it->used) {
			continue;
		}
		memcpy(now[i].id, it->id, sizeof(now[i].id));
		now[i].out = !it->there && it->v > 0;
		for (int j = 0; j < MO_ITEMS; j++) { // it may have become a ghost
			if (!strcmp(last[j].id, it->id)) {
				now[i].left = it->there && last[j].out ? 0.75 : fmax(0, last[j].left - fmin(dt, 0.1));
			}
		}
	}
	return 0;
}

// Somebody who does everything at once. The picture must be sound in every frame, and still again a second after the last change.
static void
test_walk(void)
{
	int steps = getenv("WALK_STEPS") ? atoi(getenv("WALK_STEPS")) : 60000;
	dice = getenv("WALK_SEED") ? strtoull(getenv("WALK_SEED"), NULL, 10) : 1;
	begin(true);
	check_calm(1);
	int palm = add("palm", SC_PALM, 96, 72), menu = add("menu", SC_MENU, 280, 224), popup = add("popup", SC_POPUP, 400, 72);
	int dialog = add("dialog", SC_DIALOG, 420, 300), keyboard = add("keyboard", SC_KEYBOARD, 900, 360), corner = add("corner", SC_CORNER, 40, 40);
	int *const panels[] = {&dock, &library, &control, &popup, &dialog, &keyboard, &menu, &palm, &corner}; // all but the bars
	struct sc_node of_shell[9]; // what it had when it ended
	bool away = false;          // it has ended
	int w[10], serial = 0, kept[MO_GHOSTS] = {0}, most = 0, breaks = 0;
	double panel_for = 0;
	for (int i = 0; i < 10; i++) {
		w[i] = -1;
	}
	for (int s = 0; s < steps; s++) {
		int k = (int)(chance() * 10);
		if (away && (chance() < 0.05 || s % 1500 == 1499)) { // it is there again, and shows what was open (8.1)
			for (int i = 0; i < 9; i++) {
				*panels[i] = add(of_shell[i].id, of_shell[i].kind, of_shell[i].w_dp, of_shell[i].h_dp);
			}
			for (int i = 0; i < 10; i++) {
				if (w[i] >= 0) {
					add_bar(w[i]);
				}
			}
			for (int i = 0; i < 6; i++) {
				if (of_shell[i].wanted) {
					sc_show(&c, *panels[i], -1);
				}
			}
			away = false;
			events();
		}
		if (chance() < 0.08) {
			char id[SC_NAME];
			switch ((int)(chance() * 28)) {
			case 27: // the shell ends: its panels go at once, whatever goes on, and the windows stay
				if (!away && chance() < 0.3) {
					for (int i = 0; i < 9; i++) {
						of_shell[i] = c.nodes[*panels[i]];
						*panels[i] = -1;
					}
					for (int i = 0; i < SC_MAX_NODES; i++) {
						if (c.nodes[i].used && c.nodes[i].kind != SC_WINDOW) {
							mo_keep(&m, &c, i);
							sc_node_remove(&c, i);
						}
					}
					away = true;
					breaks++;
				}
				break;
			case 21: sc_show(&c, dialog, -1); break;
			case 22:
			case 23: sc_hide(&c, dialog); break;
			case 24: (chance() < 0.7 ? sc_show(&c, keyboard, -1) : sc_hide(&c, keyboard)); break;
			case 25: // the menu of a bar
				if (w[k] >= 0) {
					snprintf(id, sizeof(id), "bar:%s", c.nodes[w[k]].id);
					sc_node_size(&c, menu, 280, 100 + chance() * 900);
					sc_node_attach(&c, menu, sc_node_find(&c, id), chance() < 0.7 ? 150 : chance() * 3000 - 1500, 80, SC_BELOW, 12);
					sc_show(&c, menu, w[k]);
				}
				break;
			case 26:
				if (chance() < 0.4) {
					sc_hide_now(&c, chance() < 0.5 ? library : chance() < 0.5 ? keyboard : dialog);
					now_hidden = true;
				}
				break;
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
						w[k] = away ? add(id, SC_WINDOW, 1280, 800) : add_window(id, NULL);
						sc_window_place(&c, w[k], chance() < 0.5 ? dock : library);
					}
				}
				break;
			case 2:
				for (int all = chance() < 0.15 ? 10 : 1; all > 0; all--, k = (k + 1) % 10) {
					if (w[k] >= 0) {
						snprintf(id, sizeof(id), "bar:%s", c.nodes[w[k]].id);
						int b = sc_node_find(&c, id), g = mo_keep(&m, &c, w[k]);
						if (g >= 0) {
							kept[g]++;
						}
						mo_keep(&m, &c, b);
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
			OK(d->a > 0 && d->a <= 1);
			OK(isfinite(d->pose.p[0] + d->pose.p[1] + d->pose.p[2]) && isfinite(d->w_m) && d->w_m > 0 && d->h_m > 0);
			NEAR(d->pose.q[0] * d->pose.q[0] + d->pose.q[1] * d->pose.q[1] + d->pose.q[2] * d->pose.q[2] + d->pose.q[3] * d->pose.q[3], 1, 1e-6);
			OK(d->node < 0 || c.nodes[d->node].used);
			seen += d->ghost >= 0;
		}
		most = seen > most ? seen : most;
		// For as long as a panel is there the others are seen through.
		bool panel = false;
		for (int i = 0; i < MO_ITEMS && m.on; i++) {
			const struct mo_item *it = &m.items[i];
			panel = panel || (it->used && it->there && (sc_kind_exclusive(it->kind) || sc_kind_modal(it->kind)));
		}
		panel_for = panel ? panel_for + fmin(dt, 0.1) : 0; // after a pause everything goes on where it was
		back_again(-1, dt);
		for (int i = 0; i < count && panel_for > 0.9; i++) {
			int item = list[i].node >= 0 ? list[i].node : SC_MAX_NODES + list[i].ghost;
			const struct mo_item *it = &m.items[item], *of = it->kind == SC_BAR || it->kind == SC_CORNER ? &m.items[it->parent] : it;
			OK((of->kind != SC_WINDOW && of->kind != SC_DOCK) || list[i].a <= 0.5 + 1e-9 || back_again((int)(of - m.items), 0) > 0);
		}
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
			if (chance() < 0.7) {
				sc_hide(&c, dialog);
				sc_hide(&c, chance() < 0.5 ? library : control);
			}
			if (c.focus >= 0 && chance() < 0.7) { // with the menu of its bar, which may be large
				char id[SC_NAME];
				snprintf(id, sizeof(id), "bar:%s", c.nodes[c.focus].id);
				sc_node_size(&c, menu, 280, 100 + chance() * 900);
				sc_node_attach(&c, menu, sc_node_find(&c, id), chance() < 0.7 ? 150 : chance() * 3000 - 1500, 80, SC_BELOW, 12);
				sc_show(&c, menu, c.focus);
			}
			for (int i = 0; i < 220; i++) {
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
				if (c.nodes[rule[j].node].kind == SC_LIBRARY || !m.on) {
					continue;
				}
				bool over = d->node == dock && hits_dock(menu, -8), near = d->node == dock && hits_dock(menu, 8);
				OK(d->a == at_rest(d->node, over) || (over != near && d->a == at_rest(d->node, near)));
				covered += over;
			}
			panel_for = 0;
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
	printf(", at most %d at once; %d frames waited, %d with a panel on its way out, %d jumps seen, the dock covered %d times, "
	       "the shell gone %d times\n", most, waited, panels_in_turn, hops, covered, breaks);
	// With another seed it may happen that one of them is rare.
	OK(getenv("WALK_SEED") || (serial > 100 && most >= MO_GHOSTS / 2 && waited > 40 && panels_in_turn > 100 && hops > 100 && covered >= 2 &&
	                           breaks > 20));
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
	    {"3.11 what is behind a panel", test_behind},
	    {"3.11 minimised, and back", test_minimised},
	    {"3.7 panels in front of the head jump", test_hop},
	    {"3.6 the menu of a bar over the dock", test_menu_over},
	    {"3.6 it leans, and so does the dock", test_menu_anywhere},
	    {"3.11 away at once", test_at_once},
	    {"3.11 half way back", test_turns_round},
	    {"3.11 menu and palm button", test_menu_and_palm},
	    {"3.11 the drop beside a corner", test_corner},
	    {"3.11 the rest comes and goes", test_fades},
	    {"3.11 to another place", test_slide},
	    {"3.1 called from out of view", test_called},
	    {"3.11 the view is recentered", test_cut},
	    {"3.11 a window in the hand", test_held},
	    {"3.2 a window is let go", test_let_go},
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
