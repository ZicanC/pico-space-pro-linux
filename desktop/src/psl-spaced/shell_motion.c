// SPDX-License-Identifier: BSL-1.0
#include "shell_motion.h"

#include <math.h>
#include <string.h>

#define RAD(d) ((d) * 0.017453292519943295)
#define DEG(r) ((r) / 0.017453292519943295)

#define RISE_DOWN 30.0 // dp below its place
#define RISE_NEAR 50.0 // dp in front of it
#define RISE_LEAN 8.0  // degrees
#define SLIDE 0.66     // seconds
#define HOLD 0.24
#define HOP_OUT 0.18 // a panel in front of the head goes where it was, and comes where it is
#define HOP_IN 0.66
#define HOP_WAY 32.0 // dp: so much of its way is seen then
#define CUT_OUT 0.30 // everything goes, there is nothing for a moment, everything comes
#define CUT_NONE 0.30
#define CUT_IN 0.48
#define BEHIND 0.5 // so much is seen of what is behind a panel (3.4)
#define BEHIND_LEN 0.72
#define UNDER 0.12 // and of the dock under the menu of a bar (3.6)
#define UNDER_LEN 0.24
#define NOTHING 0.004 // less than one step of 255: not drawn

static double
clamp(double v, double lo, double hi)
{
	return v < lo ? lo : v > hi ? hi : v;
}

// 0 at a, 1 at b, straight between them
static double
ramp(double v, double a, double b)
{
	return clamp((v - a) / (b - a), 0, 1);
}

static double
distance(const double a[3], const double b[3])
{
	return sqrt((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]) + (a[2] - b[2]) * (a[2] - b[2]));
}

static double
qangle(const double a[4], const double b[4]) // degrees
{
	double d = fabs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]);
	return DEG(2 * acos(clamp(d, 0, 1)));
}

static void
moved(const struct sc_pose *pose, double x, double y, double z, double out[3]) // in the axes of the pose
{
	double v[3] = {x, y, z}, w[3];
	sc_qrot(pose->q, v, w);
	for (int i = 0; i < 3; i++) {
		out[i] = pose->p[i] + w[i];
	}
}

static void
between(const struct sc_pose *a, const struct sc_pose *b, double s, struct sc_pose *out)
{
	double sign = a->q[0] * b->q[0] + a->q[1] * b->q[1] + a->q[2] * b->q[2] + a->q[3] * b->q[3] < 0 ? -1 : 1;
	struct sc_pose r;
	for (int i = 0; i < 3; i++) {
		r.p[i] = a->p[i] + (b->p[i] - a->p[i]) * s;
	}
	for (int i = 0; i < 4; i++) {
		r.q[i] = a->q[i] + (sign * b->q[i] - a->q[i]) * s;
	}
	sc_qnorm(r.q);
	*out = r;
}

static bool
slides(enum sc_kind kind)
{
	switch (kind) {
	case SC_BAR:
	case SC_MENU:
	case SC_TIP:
	case SC_CORNER:
	case SC_CURSOR:
	case SC_PALM: return false;
	default: return true;
	}
}

// How a kind comes and goes, and how long that takes.
static enum mo_way
style(enum sc_kind kind, bool in, double *len)
{
	switch (kind) {
	case SC_LIBRARY:
	case SC_CONTROL:
	case SC_TASKS:
	case SC_NOTES:
	case SC_SPACES: *len = in ? 0.48 : 0.26; return MO_RISE;
	case SC_WINDOW:
	case SC_DOCK:
	case SC_DIALOG:
	case SC_POWER:
	case SC_PIN:
	case SC_SETUP: *len = in ? 0.48 : 0.30; return MO_RISE;
	case SC_MENU: *len = in ? 0.24 : 0.12; return MO_HANG;
	case SC_PALM: *len = in ? 0.24 : 0.18; return MO_GROW;
	case SC_TIP:
	case SC_CURSOR: *len = 0.12; return MO_FADE;
	case SC_CORNER: *len = 0; return MO_FADE; // it is there at once and gone at once (3.3)
	case SC_KEYBOARD: *len = in ? 0.24 : 0.30; return MO_FADE;
	default: *len = in ? 0.24 : 0.18; return MO_FADE;
	}
}

// Turns round where it is: how much of it is seen does not jump.
static void
turn(struct mo_item *it, bool in, double len)
{
	it->there = in;
	it->len = len;
	it->x = sc_ease_back(in ? it->v : 1 - it->v);
	it->follows = false;
}

static void
advance(struct mo_item *it, double dt)
{
	it->x = dt >= it->len ? 1 : fmin(1, it->x + dt / it->len);
	it->v = it->there ? sc_ease(it->x) : 1 - sc_ease(it->x);
}

// How much of the way to where it belongs is behind it.
static double
way_gone(const struct mo_item *it)
{
	return it->tau > 0 ? it->s : sc_ease(it->s);
}

// It goes to another place, from where it is seen now without what coming in still adds to it. tau: what is left of the way gets
// smaller by this time constant; 0: it slides there.
static void
set_off(struct mo_item *it, double tau)
{
	if (it->s < 1) {
		double s = way_gone(it);
		between(&it->from, &it->pose, s, &it->from);
		it->from_mpdp += (it->mpdp - it->from_mpdp) * s;
	} else {
		it->from = it->pose;
		it->from_mpdp = it->mpdp;
	}
	it->s = 0;
	it->tau = tau;
}

static double
towards(double v, double to, double step)
{
	return v < to ? fmin(to, v + step) : fmax(to, v - step);
}

/*
 * What is seen through (3.4, 3.6).
 */

// The curve of what is behind a panel: a cubic Bezier with the control points (0.3, 0.2) and (0, 1).
static double
soft(double x)
{
	double lo = 0, hi = 1, s = 0;
	for (int i = 0; i < 40; i++) {
		s = (lo + hi) / 2;
		*(0.9 * (1 - s) * (1 - s) * s + s * s * s < x ? &lo : &hi) = s;
	}
	return x <= 0 ? 0 : x >= 1 ? 1 : 0.6 * (1 - s) * (1 - s) * s + 3 * (1 - s) * s * s + s * s * s;
}

static double
pale(const struct mo_pale *p, double (*curve)(double))
{
	return p->was + (p->to - p->was) * curve(p->x);
}

// Always from what is seen now, and always in the full time.
static void
pale_step(struct mo_pale *p, double to, double (*curve)(double), double part, bool at_once)
{
	if (at_once) {
		*p = (struct mo_pale){to, to, 1};
	} else if (p->to != to) {
		*p = (struct mo_pale){pale(p, curve), to, 0};
	}
	p->x = fmin(1, p->x + part);
}

// Windows and the dock are seen through behind a panel, and that behind a question.
static bool
steps_aside(enum sc_kind kind, enum sc_kind panel)
{
	bool desk = kind == SC_WINDOW || kind == SC_BAR || kind == SC_CORNER || kind == SC_DOCK;
	return sc_kind_modal(panel) ? desk || sc_kind_exclusive(kind) : desk && sc_kind_exclusive(panel);
}

// The corners of a part of a node, given in dp, as seen from p. They go round it.
static void
corners(const struct sc_pose *pose, double w_m, double h_m, const double p[3], double out[4][3])
{
	for (int i = 0; i < 4; i++) {
		moved(pose, (i == 1 || i == 2 ? 0.5 : -0.5) * w_m, (i >= 2 ? 0.5 : -0.5) * h_m, 0, out[i]);
		for (int k = 0; k < 3; k++) {
			out[i][k] -= p[k];
		}
	}
}

// Whether a plane through one of the edges of a and the eye has all of a on one side and all of b on the other.
static bool
parted(double a[4][3], double b[4][3])
{
	for (int i = 0; i < 4; i++) {
		const double *u = a[i], *v = a[(i + 1) % 4];
		double n[3] = {u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]}, own = 0;
		for (int j = 0; j < 4; j++) {
			own += n[0] * a[j][0] + n[1] * a[j][1] + n[2] * a[j][2];
		}
		bool all = true;
		for (int j = 0; j < 4 && all; j++) {
			all = (n[0] * b[j][0] + n[1] * b[j][1] + n[2] * b[j][2]) * own <= 0;
		}
		if (all) {
			return true;
		}
	}
	return false;
}

// 3.6: the menu of a bar is in front of the dock, as the user sees it. The dock is what its regions take up.
static bool
menu_over(const struct sc *c, int dock)
{
	const struct sc_node *n = &c->nodes[dock];
	double x0 = n->nregions > 0 ? INFINITY : 0, y0 = x0, x1 = n->nregions > 0 ? 0 : n->w_dp, y1 = n->nregions > 0 ? 0 : n->h_dp;
	for (int i = 0; i < n->nregions; i++) {
		const struct sc_region *r = &n->regions[i];
		x0 = fmin(x0, r->x);
		y0 = fmin(y0, r->y);
		x1 = fmax(x1, r->x + r->w);
		y1 = fmax(y1, r->y + r->h);
	}
	struct sc_pose pose;
	double mpdp, a[4][3], b[4][3];
	sc_node_drawn(c, dock, &pose, &mpdp);
	moved(&pose, ((x0 + x1) / 2 - n->w_dp / 2) * mpdp, (n->h_dp / 2 - (y0 + y1) / 2) * mpdp, 0, pose.p);
	corners(&pose, (x1 - x0) * mpdp, (y1 - y0) * mpdp, c->head.p, a);
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *e = &c->nodes[i];
		if (!e->used || !e->visible || e->kind != SC_MENU || e->parent < 0 || c->nodes[e->parent].kind != SC_BAR) {
			continue;
		}
		sc_node_drawn(c, i, &pose, &mpdp);
		corners(&pose, e->w_dp * mpdp, e->h_dp * mpdp, c->head.p, b);
		if (!parted(a, b) && !parted(b, a)) {
			return true;
		}
	}
	return false;
}

// How much of a node is seen without animations.
static double
plain(const struct mo *m, const struct sc *c, int node)
{
	const enum sc_kind kind = c->nodes[node].kind;
	double a = 1;
	for (int i = 0; i < SC_MAX_NODES && !m->opaque; i++) {
		a = c->nodes[i].used && c->nodes[i].visible && steps_aside(kind, c->nodes[i].kind) ? BEHIND : a;
	}
	return !m->opaque && kind == SC_DOCK && menu_over(c, node) ? UNDER : a;
}

void
mo_init(struct mo *m, bool on)
{
	memset(m, 0, sizeof(*m));
	m->on = on;
	m->cut_t = -1;
}

void
mo_switch(struct mo *m, bool on)
{
	if (m->on != on) {
		double t = m->t;
		bool opaque = m->opaque;
		mo_init(m, on);
		m->t = t;
		m->opaque = opaque;
	}
}

bool
mo_ghost(const struct mo *m, int ghost)
{
	return ghost >= 0 && ghost < MO_GHOSTS && m->items[SC_MAX_NODES + ghost].used;
}

bool
mo_leaving(const struct mo *m, int node)
{
	return node >= 0 && node < SC_MAX_NODES && m->items[node].used && !m->items[node].there;
}

double
mo_seen(const struct mo *m, const struct sc *c, int node)
{
	if (node < 0 || node >= SC_MAX_NODES) {
		return 0;
	}
	if (!m->on) {
		return c->nodes[node].used && c->nodes[node].visible ? plain(m, c, node) : 0;
	}
	return m->items[node].used ? m->items[node].a : 0;
}

// Nothing is left of an item, nor of what is attached to it.
static void
vanish(struct mo *m, int i)
{
	m->items[i].used = false;
	for (int k = 0; k < MO_ITEMS; k++) {
		if (m->items[k].used && m->items[k].parent == i) {
			vanish(m, k);
		}
	}
}

int
mo_keep(struct mo *m, const struct sc *c, int node)
{
	struct mo_item *it = node >= 0 && node < SC_MAX_NODES ? &m->items[node] : NULL;
	if (it) {
		m->min[node] = false; // the next one in this place
	}
	if (!it || !it->used) {
		return -1;
	}
	if (c->nodes[node].used && c->nodes[node].at_once) {
		vanish(m, node);
		return -1;
	}
	int g = -1;
	if (m->on && !m->still && it->a > NOTHING) {
		// A free one, or the one that is nearly over.
		for (int i = 0; i < MO_GHOSTS; i++) {
			const struct mo_item *e = &m->items[SC_MAX_NODES + i], *best = g < 0 ? NULL : &m->items[SC_MAX_NODES + g];
			if (!best || (best->used && (!e->used || e->v < best->v))) {
				g = i;
			}
		}
	}
	int to = g < 0 ? -1 : SC_MAX_NODES + g;
	if (to >= 0) {
		int n = 0;
		for (int i = 0; i < m->count; i++) { // the one that was there before is over
			if (m->order[i] != to) {
				m->order[n++] = m->order[i];
			}
		}
		m->count = n;
		vanish(m, to);
		m->items[to] = *it;
		if (it->there) {
			double len;
			enum mo_way way = style(it->kind, false, &len);
			m->items[to].way = it->v >= 1 ? way : it->way;
			turn(&m->items[to], false, len);
		}
		for (int i = 0; i < m->count; i++) {
			m->order[i] = m->order[i] == node ? to : m->order[i];
		}
	}
	for (int i = 0; i < MO_ITEMS; i++) {
		if (m->items[i].parent == node) {
			m->items[i].parent = to;
		}
	}
	memset(it, 0, sizeof(*it));
	return g;
}

/*
 * One frame.
 */

// 3.4: the library fades before it closes because the user goes away from it.
static double
panel_near(const struct sc *c, const struct sc_pose *pose)
{
	double normal[3], z[3] = {0, 0, 1}, view[3], d = 0, l = 0;
	sc_qrot(pose->q, z, normal);
	for (int i = 0; i < 3; i++) {
		view[i] = c->head.p[i] - pose->p[i];
		d += view[i] * normal[i];
		l += view[i] * view[i];
	}
	double off = l > 0 ? DEG(acos(clamp(d / sqrt(l), -1, 1))) : 0;
	return ramp(d, 0.64, 0.8) * ramp(d, 2.3, 2.1) * ramp(off, 22, 14);
}

static bool
in_hand(const struct sc *c, int i) // or it is in a group with what is in the hand (3.13)
{
	const struct sc_press *p = &c->press;
	return p->active && ((p->is_move && sc_together(c, p->target, i)) || (p->is_resize && sc_together(c, p->node, i)));
}

static bool
carried(const struct sc *c, int i)
{
	return c->press.active && c->press.is_move && sc_together(c, c->press.target, i);
}

// It has its place in front of the head, or goes along with a dialog that has: it does not slide through the room (3.7).
static bool
hops(const struct sc *c, enum sc_kind kind)
{
	bool dialog = false;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		dialog = dialog || (c->nodes[i].used && c->nodes[i].visible && c->nodes[i].kind == SC_DIALOG);
	}
	return sc_kind_headed(kind) || (kind == SC_KEYBOARD && dialog);
}

static double
hop_seen(const struct mo_item *it) // how much of it, because of that
{
	double e = sc_ease(it->hop_x);
	return it->hop == MO_GOES ? 1 - e : it->hop == MO_COMES ? e : 1;
}

// It goes where it is seen now. When it is on its way out already, this changes nothing.
static void
hop(struct mo_item *it)
{
	it->hop_x = sc_ease_back(1 - hop_seen(it));
	it->hop = MO_GOES;
	it->left = it->base;
	it->left_mpdp = it->base_mpdp;
}

// The node is in the picture of the rules.
static void
take(struct mo *m, const struct sc *c, const struct sc_draw *d, double dt)
{
	const struct sc_node *n = &c->nodes[d->node];
	struct mo_item *it = &m->items[d->node];
	double mpdp = n->w_dp > 0 ? d->w_m / n->w_dp : 1, far = 0, bend = 0, len;
	if (it->used && strcmp(it->id, n->id) != 0) {
		mo_keep(m, c, d->node);
	}
	if (it->used) {
		far = distance(it->pose.p, d->pose.p);
		bend = qangle(it->pose.q, d->pose.q);
	} else {
		*it = (struct mo_item){.used = true, .kind = n->kind, .s = 1, .away = 1};
		memcpy(it->id, n->id, sizeof(it->id));
		for (int g = SC_MAX_NODES; g < MO_ITEMS; g++) { // the same window again: its ghost has no place next to it
			m->items[g].used = m->items[g].used && strcmp(m->items[g].id, n->id) != 0;
		}
	}
	if (!it->there) {
		if (it->v > 0 && (far > 0.02 || bend > 2)) {
			it->v = 0; // it comes back at another place
		}
		bool fresh = it->v <= 0;
		enum mo_way way = style(n->kind, true, &len);
		if (c->room != m->room) {
			way = MO_FADE;
			len = 0.48;
		} else if (n->kind == SC_WINDOW && m->min[d->node]) { // it has been minimised until now
			way = MO_FADE;
			len = 0.485;
		} else if (n->kind == SC_BAR && fresh && n->parent >= 0 && m->min[n->parent]) {
			it->v = 1; // as much of it is seen as of its window
		}
		it->way = fresh ? way : it->way;
		it->s = fresh ? 1 : it->s;
		it->hop = fresh ? MO_STAYS : it->hop;
		it->waits = fresh && !m->still && (n->kind == SC_WINDOW || n->kind == SC_KEYBOARD || sc_kind_exclusive(n->kind));
		turn(it, true, len);
		if (m->still) {
			it->x = it->v = 1;
		}
	} else if ((m->still && (far > 0 || bend > 0)) || n->jumps != it->jumps) {
		it->s = 1;
		it->hop = MO_STAYS;
	} else if (it->carried && !carried(c, d->node) && n->settle > 0 && !m->cut) {
		set_off(it, n->settle); // it has been let go (3.2)
	} else if (slides(n->kind) && !in_hand(c, d->node) && !m->cut &&
	           (far > fmax(0.03, 2.5 * dt) || bend > fmax(3, 150 * dt) || fabs(mpdp / it->mpdp - 1) > 0.01)) {
		set_off(it, 0);
	}
	if (it->waits) {
		it->s = 1; // nothing of it has been seen yet
	} else if (it->s <= 0 && it->tau <= 0 && hops(c, n->kind)) {
		it->s = 1;
		hop(it);
	}
	it->carried = carried(c, d->node);
	it->jumps = n->jumps;
	it->pose = d->pose;
	it->w_m = d->w_m;
	it->h_m = d->h_m;
	it->mpdp = mpdp;
	it->align = n->align;
	it->parent = sc_kind_attached(n->kind) || n->kind == SC_CORNER ? n->parent : -1;
	if (n->kind == SC_LIBRARY && c->have_head) {
		it->away = panel_near(c, &d->pose);
	}
}

// It is not in the picture any more.
static void
leave(struct mo *m, const struct sc *c, int node)
{
	struct mo_item *it = &m->items[node];
	double len;
	enum mo_way way = style(it->kind, false, &len);
	if (c->room != m->room) {
		way = MO_FADE;
		len = 0.30;
	} else if (it->kind == SC_WINDOW && c->nodes[node].used && c->nodes[node].min) {
		way = MO_FADE;
		len = 0.312;
	}
	it->way = it->v >= 1 ? way : it->way;
	turn(it, false, len);
	if (m->still) {
		it->x = 1;
		it->v = 0;
	}
}

// The last bit of the way of a panel that has jumped: it comes in from the side where it was.
static void
come_in(const struct mo_item *it, struct sc_pose *at)
{
	struct sc_pose back, was;
	sc_pose_inv(at, &back);
	sc_pose_mul(&back, &it->left, &was);
	double l = hypot(was.p[0], was.p[1]), way = HOP_WAY * it->mpdp * (1 - sc_ease(it->hop_x));
	if (l > 0.01) {
		moved(at, was.p[0] / l * way, was.p[1] / l * way, 0, at->p);
	}
}

// Where an item is drawn. Those it is attached to come first.
static void
place(struct mo *m, const struct sc *c, int i)
{
	struct mo_item *it = &m->items[i];
	if (it->drawn) {
		return;
	}
	it->drawn = true;
	double e = it->v, scale = 1;
	struct mo_item *to = it->parent >= 0 && m->items[it->parent].used ? &m->items[it->parent] : NULL;
	if (to && it->there) { // when it goes, what it is attached to may stay and be put somewhere else: into a group (3.13)
		struct sc_pose back;
		sc_pose_inv(&to->pose, &back);
		sc_pose_mul(&back, &it->pose, &it->on);
		it->on_mpdp = to->mpdp;
	}
	struct sc_pose at = to ? it->on : it->pose;
	if (it->s < 1) {
		double s = way_gone(it);
		between(&it->from, &it->pose, s, &at);
		scale = (it->from_mpdp + (it->mpdp - it->from_mpdp) * s) / it->mpdp;
	}
	if (it->hop == MO_GOES) {
		at = it->left;
		scale = it->left_mpdp / it->mpdp;
	} else if (it->hop == MO_COMES) {
		come_in(it, &at);
	}
	it->base = at;
	it->base_mpdp = it->mpdp * scale;
	it->seen = it->v * it->away * hop_seen(it);
	it->pale = 1;
	if (it->way == MO_GROW || it->way == MO_HANG) {
		double part = it->way == MO_GROW ? 0.7 + 0.3 * e : 0.95 + 0.05 * e;
		if (it->way == MO_HANG) {
			moved(&at, 0, (it->align == SC_ABOVE ? -0.5 : 0.5) * it->h_m * (1 - part), 0, at.p);
		}
		scale *= part;
	}
	if (to) {
		place(m, c, it->parent);
		double by = to->scale * to->mpdp / it->on_mpdp;
		for (int k = 0; k < 3; k++) {
			at.p[k] *= by;
		}
		sc_pose_mul(&to->at, &at, &at);
		scale *= by;
		it->seen *= to->seen;
	}
	if (it->way == MO_RISE && e < 1) {
		double lean[4] = {-sin(RAD(RISE_LEAN * (1 - e)) / 2), 0, 0, cos(RAD(RISE_LEAN * (1 - e)) / 2)}, q[4];
		moved(&at, 0, -RISE_DOWN * it->mpdp * (1 - e), RISE_NEAR * it->mpdp * (1 - e), at.p);
		sc_qmul(at.q, lean, q);
		memcpy(at.q, q, sizeof(q));
	}
	// How much it is seen through: of several reasons the strongest one counts (3.11).
	if (it->kind == SC_WINDOW || it->kind == SC_DOCK) {
		it->pale = fmin(pale(&it->behind, soft), pale(&it->under, sc_ease));
	} else if (sc_kind_exclusive(it->kind)) {
		it->pale = pale(&it->behind, soft);
	}
	if (it->kind == SC_WINDOW) {
		double d = distance(c->head.p, at.p);
		it->pale = fmin(it->pale, 1 - sc_ease(it->held) * (0.3 + 0.4 / (1 + exp(-3 * (d - 2.4)))));
	} else if (it->kind == SC_BAR && to) {
		it->pale = to->pale;
	} else if (it->kind == SC_CORNER && to) {
		it->pale = pale(&to->behind, soft);
	}
	it->a = it->seen * it->pale;
	it->at = at;
	it->scale = scale;
	it->at_w = it->w_m * scale;
	it->at_h = it->h_m * scale;
}

// Everything is put in front of the user again: what was there goes where it was, what there is now comes afterwards.
static void
cut_step(struct mo *m, struct mo_item *it)
{
	double x = m->t - m->cut_t;
	if (x >= CUT_OUT + CUT_NONE + CUT_IN) {
		it->old = false;
	} else if (x >= CUT_OUT) {
		it->a *= sc_ease((x - CUT_OUT - CUT_NONE) / CUT_IN);
	} else if (it->old) {
		it->at = it->old_pose;
		it->at_w = it->old_w;
		it->at_h = it->old_h;
		it->a = it->old_a * (1 - sc_ease(x / CUT_OUT));
	} else {
		it->a = 0;
	}
}

// What the rules have done with everything at once since the last frame.
static void
begin(struct mo *m, const struct sc *c)
{
	bool brought = m->begun && c->brought != m->brought;
	m->cut = brought && !m->still;
	if (brought && m->still) { // it is there at once
		m->cut_t = -1;
		for (int i = 0; i < MO_ITEMS; i++) {
			m->items[i].old = false;
		}
	}
	if (m->begun && c->mode == SC_MODE_SHUT && m->mode != SC_MODE_SHUT) { // 6.8: nothing of it may be seen any more
		memset(m->items, 0, sizeof(m->items));
		m->count = 0;
		m->cut_t = -1;
		m->cut = false;
	}
	m->other = m->begun && (c->room != m->room || c->space != m->space || c->mode != m->mode);
	m->begun = true;
	m->brought = c->brought;
	m->mode = c->mode;
	m->space = c->space;
}

// Something new comes only when the panel that is on its way out has gone, and with it what is attached to it.
static bool
waits(const struct mo *m, const struct mo_item *it)
{
	for (int k = 0; k < 4 && it->parent >= 0 && !it->waits; k++) {
		it = &m->items[it->parent];
	}
	return it->used && it->waits;
}

// How much an item is seen through. What goes leaves that as it is.
static void
see_through(struct mo *m, const struct sc *c, int i, bool aside, double dt)
{
	struct mo_item *it = &m->items[i];
	double behind = it->behind.to, under = it->under.to;
	if (it->there) {
		behind = aside ? BEHIND : 1;
		under = it->kind == SC_DOCK && menu_over(c, i) ? UNDER : 1;
	}
	bool unseen = it->v <= 0;
	pale_step(&it->behind, behind, soft, dt / BEHIND_LEN, unseen || (m->still && behind != it->behind.to));
	pale_step(&it->under, under, sc_ease, dt / UNDER_LEN, unseen || (m->still && under != it->under.to));
}

void
mo_step(struct mo *m, const struct sc *c, bool still)
{
	struct sc_draw now[SC_MAX_NODES];
	double dt = still ? 0 : clamp(c->t - m->t, 0, 0.1); // after a pause everything goes on where it was
	m->t = c->t;
	m->still = still;
	if (!m->on) {
		return;
	}
	begin(m, c);
	int n = sc_draw_list(c, now, SC_MAX_NODES);
	bool in_list[MO_ITEMS] = {false};
	for (int k = 0; k < n; k++) {
		in_list[now[k].node] = true;
	}
	for (int i = 0; m->cut && i < MO_ITEMS; i++) {
		struct mo_item *it = &m->items[i];
		it->old = it->used && it->a > NOTHING;
		it->old_pose = it->at;
		it->old_w = it->at_w;
		it->old_h = it->at_h;
		it->old_a = it->a;
		it->s = 1;
		it->hop = MO_STAYS;
	}
	for (int k = 0; k < n; k++) {
		take(m, c, &now[k], dt);
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		if (m->items[i].used && m->items[i].there && !in_list[i]) {
			leave(m, c, i);
		}
		if (m->items[i].used && !m->items[i].there && c->nodes[i].at_once) {
			vanish(m, i);
		}
	}
	if (m->cut) {
		m->cut_t = c->t;
	}
	bool panel = false, question = false, going = false; // one is in the picture; an exclusive one is on its way out
	for (int i = 0; i < MO_ITEMS; i++) {
		const struct mo_item *it = &m->items[i];
		bool goes = it->used && !it->there && it->v > 0 && it->away > NOTHING;
		bool seen = goes || (it->used && it->there);
		panel = panel || (sc_kind_exclusive(it->kind) && seen);
		question = question || (sc_kind_modal(it->kind) && seen);
		going = going || (sc_kind_exclusive(it->kind) && goes);
	}
	for (int i = 0; i < MO_ITEMS; i++) {
		struct mo_item *it = &m->items[i];
		it->waits = it->waits && it->there && going && !m->other;
	}
	for (int i = 0; i < MO_ITEMS; i++) {
		struct mo_item *it = &m->items[i];
		if (!it->used) {
			continue;
		}
		if (it->kind == SC_WINDOW || it->kind == SC_DOCK || sc_kind_exclusive(it->kind)) {
			see_through(m, c, i, question || (panel && !sc_kind_exclusive(it->kind)), dt);
		}
		const struct mo_item *to = it->parent >= 0 ? &m->items[it->parent] : NULL;
		// What goes together with its window only follows it, unless the window comes back alone: into a group (3.13).
		it->follows = it->follows ? !(to && to->used && to->there) : !it->there && it->x <= 0 && it->v >= 1 && to && to->used && !to->there;
		if (!it->follows && !waits(m, it)) {
			advance(it, dt);
		}
		it->s = it->tau > 0 ? 1 - (1 - it->s) * exp(-dt / it->tau) : fmin(1, it->s + dt / SLIDE);
		it->s = it->s < 1 - 1e-4 ? it->s : 1;
		if (it->hop != MO_STAYS && it->there) {
			it->hop_x += dt / (it->hop == MO_GOES ? HOP_OUT : HOP_IN);
			if (it->hop_x >= 1) {
				it->hop = it->hop == MO_GOES ? MO_COMES : MO_STAYS;
				it->hop_x = 0;
			}
		}
		it->held = towards(it->held, i < SC_MAX_NODES && it->there && in_hand(c, i), dt / HOLD);
		it->drawn = false;
	}
	for (int i = 0; i < SC_MAX_NODES; i++) {
		m->min[i] = c->nodes[i].used && c->nodes[i].min;
	}
	m->room = c->room;

	// What is over. A menu hangs on a bar, and that on a window: when all of it goes together, every pass finds one of them.
	for (int pass = 0; pass < 3; pass++) {
		for (int i = 0; i < MO_ITEMS; i++) {
			struct mo_item *it = &m->items[i];
			if (it->follows && (it->parent < 0 || !m->items[it->parent].used)) {
				it->v = 0; // what it went together with is gone
			}
			if (it->used && !it->there && it->v <= 0 && !it->old) {
				it->used = false;
			}
		}
	}

	// The order: as the rules have it. What goes stays behind the one that it was in front of.
	int out[MO_ITEMS], count = 0;
	for (int k = 0; k < n; k++) {
		out[count++] = now[k].node;
	}
	for (int k = 0; k < m->count; k++) {
		int i = m->order[k], at = 0;
		if (!m->items[i].used || m->items[i].there) {
			continue;
		}
		for (int j = k - 1; j >= 0 && at == 0; j--) {
			for (int p = 0; p < count && at == 0; p++) {
				at = out[p] == m->order[j] ? p + 1 : 0;
			}
		}
		memmove(out + at + 1, out + at, (size_t)(count - at) * sizeof(out[0]));
		out[at] = i;
		count++;
	}
	memcpy(m->order, out, (size_t)count * sizeof(out[0]));
	m->count = count;
	for (int k = 0; k < count; k++) {
		place(m, c, out[k]);
	}
	for (int k = 0; m->cut_t >= 0 && k < count; k++) {
		cut_step(m, &m->items[out[k]]);
	}
	if (m->cut_t >= 0 && m->t - m->cut_t >= CUT_OUT + CUT_NONE + CUT_IN) {
		m->cut_t = -1;
	}
}

int
mo_draw_list(const struct mo *m, const struct sc *c, struct mo_draw *out, int max)
{
	int n = 0;
	if (!m->on) {
		struct sc_draw now[SC_MAX_NODES];
		int count = sc_draw_list(c, now, SC_MAX_NODES);
		for (; n < count && n < max; n++) {
			out[n] = (struct mo_draw){.node = now[n].node, .ghost = -1, .pose = now[n].pose, .w_m = now[n].w_m, .h_m = now[n].h_m,
			                          .a = plain(m, c, now[n].node)};
		}
		return n;
	}
	for (int k = 0; k < m->count && n < max; k++) {
		int i = m->order[k];
		const struct mo_item *it = &m->items[i];
		if (it->a <= NOTHING || it->at_w <= 0 || it->at_h <= 0) {
			continue;
		}
		out[n++] = (struct mo_draw){.node = i < SC_MAX_NODES ? i : -1, .ghost = i < SC_MAX_NODES ? -1 : i - SC_MAX_NODES, .pose = it->at,
		                            .w_m = it->at_w, .h_m = it->at_h, .a = it->a > 1 - NOTHING ? 1 : it->a};
	}
	return n;
}
