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
#define CUT_OUT 0.30 // everything goes, there is nothing for a moment, everything comes
#define CUT_NONE 0.30
#define CUT_IN 0.48
#define DARK 0.45  // colours of a window behind the library, as bytes of sRGB (3.4)
#define GAMMA 2.2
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
	case SC_WINDOW:
	case SC_DOCK:
	case SC_LIBRARY:
	case SC_CONTROL:
	case SC_TASKS:
	case SC_NOTES:
	case SC_SPACES:
	case SC_DIALOG:
	case SC_POWER:
	case SC_PIN:
	case SC_SETUP: *len = in ? 0.48 : 0.30; return MO_RISE;
	case SC_MENU: *len = in ? 0.24 : 0.12; return MO_HANG;
	case SC_PALM: *len = in ? 0.54 : 0.18; return MO_GROW;
	case SC_TIP:
	case SC_CORNER:
	case SC_CURSOR: *len = 0.12; return MO_FADE;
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
	it->x = fmin(1, it->x + dt / it->len);
	it->v = it->there ? sc_ease(it->x) : 1 - sc_ease(it->x);
}

static double
towards(double v, double to, double step)
{
	return v < to ? fmin(to, v + step) : fmax(to, v - step);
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
		mo_init(m, on);
		m->t = t;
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
	return !m->on ? c->nodes[node].used && c->nodes[node].visible : m->items[node].used ? m->items[node].a : 0;
}

int
mo_keep(struct mo *m, int node)
{
	struct mo_item *it = node >= 0 && node < SC_MAX_NODES ? &m->items[node] : NULL;
	if (!it || !it->used) {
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
		for (int i = 0; i < MO_ITEMS; i++) {
			if (m->items[i].used && m->items[i].parent == to) {
				m->items[i].used = false;
			}
		}
		m->items[to] = *it;
		if (it->there) {
			double len;
			style(it->kind, false, &len);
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

// 3.4: it fades before it closes because the user goes away from it.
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

// The node is in the picture of the rules.
static void
take(struct mo *m, const struct sc *c, const struct sc_draw *d, double dt, bool replaced)
{
	const struct sc_node *n = &c->nodes[d->node];
	struct mo_item *it = &m->items[d->node];
	double mpdp = n->w_dp > 0 ? d->w_m / n->w_dp : 1, far = 0, bend = 0, len;
	if (it->used && strcmp(it->id, n->id) != 0) {
		mo_keep(m, d->node);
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
		} else if (replaced && sc_kind_exclusive(n->kind)) {
			way = MO_FADE;
			len = 0.18;
		}
		it->way = fresh ? way : it->way;
		it->s = fresh ? 1 : it->s;
		turn(it, true, len);
		if (m->still) {
			it->x = it->v = 1;
		}
	} else if (m->still && (far > 0 || bend > 0)) {
		it->s = 1;
	} else if (slides(n->kind) && !in_hand(c, d->node) && !m->cut &&
	           (far > fmax(0.03, 2.5 * dt) || bend > fmax(3, 150 * dt) || fabs(mpdp / it->mpdp - 1) > 0.01)) {
		// From where it is seen now, without what coming in still adds to it
		double s = sc_ease(it->s);
		if (it->s < 1) {
			between(&it->from, &it->pose, s, &it->from);
			it->from_mpdp += (it->mpdp - it->from_mpdp) * s;
		} else {
			it->from = it->pose;
			it->from_mpdp = it->mpdp;
		}
		it->s = 0;
	}
	it->pose = d->pose;
	it->w_m = d->w_m;
	it->h_m = d->h_m;
	it->mpdp = mpdp;
	it->align = n->align;
	it->parent = sc_kind_attached(n->kind) || n->kind == SC_CORNER ? n->parent : -1;
	if (sc_kind_exclusive(n->kind) && c->have_head) {
		it->away = panel_near(c, &d->pose);
	}
}

// It is not in the picture any more.
static void
leave(struct mo *m, const struct sc *c, struct mo_item *it, bool replaced)
{
	double len;
	enum mo_way way = style(it->kind, false, &len);
	if (c->room != m->room) {
		way = MO_FADE;
		len = 0.30;
	} else if (replaced && sc_kind_exclusive(it->kind)) {
		way = MO_FADE;
		len = 0.18;
	}
	it->way = it->v >= 1 ? way : it->way;
	turn(it, false, len);
	if (m->still) {
		it->x = 1;
		it->v = 0;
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
		double s = sc_ease(it->s);
		between(&it->from, &it->pose, s, &at);
		scale = (it->from_mpdp + (it->mpdp - it->from_mpdp) * s) / it->mpdp;
	}
	it->a = it->v * it->away;
	it->dim = 1;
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
		it->a *= to->v * to->away;
	}
	if (it->way == MO_RISE && e < 1) {
		double lean[4] = {-sin(RAD(RISE_LEAN * (1 - e)) / 2), 0, 0, cos(RAD(RISE_LEAN * (1 - e)) / 2)}, q[4];
		moved(&at, 0, -RISE_DOWN * it->mpdp * (1 - e), RISE_NEAR * it->mpdp * (1 - e), at.p);
		sc_qmul(at.q, lean, q);
		memcpy(at.q, q, sizeof(q));
	}
	if (it->kind == SC_WINDOW) {
		double d = distance(c->head.p, at.p);
		it->a *= 1 - sc_ease(it->held) * (0.3 + 0.4 / (1 + exp(-3 * (d - 2.4))));
		it->dim = pow(1 - (1 - DARK) * sc_ease(m->dark), GAMMA); // the runtime multiplies light, not bytes
	}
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
		it->dim = it->old_dim;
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
		m->dark = 0;
		m->cut_t = -1;
		m->cut = false;
	}
	m->begun = true;
	m->brought = c->brought;
	m->mode = c->mode;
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
	bool in_list[MO_ITEMS] = {false}, comes = false, goes = false;
	for (int k = 0; k < n; k++) {
		in_list[now[k].node] = true;
	}
	for (int i = 0; i < SC_MAX_NODES; i++) { // one panel in place of another one (3.4)
		const struct mo_item *it = &m->items[i];
		bool was = it->used && it->there && sc_kind_exclusive(it->kind);
		goes = goes || (was && !in_list[i]);
		comes = comes || (!was && in_list[i] && sc_kind_exclusive(c->nodes[i].kind));
	}
	for (int i = 0; m->cut && i < MO_ITEMS; i++) {
		struct mo_item *it = &m->items[i];
		it->old = it->used && it->a > NOTHING;
		it->old_pose = it->at;
		it->old_w = it->at_w;
		it->old_h = it->at_h;
		it->old_a = it->a;
		it->old_dim = it->dim;
		it->s = 1;
	}
	for (int k = 0; k < n; k++) {
		take(m, c, &now[k], dt, comes && goes);
	}
	for (int i = 0; i < MO_ITEMS; i++) {
		if (m->items[i].used && m->items[i].there && !in_list[i]) {
			leave(m, c, &m->items[i], comes && goes);
		}
	}
	if (m->cut) {
		m->cut_t = c->t;
	}
	for (int i = 0; i < MO_ITEMS; i++) {
		struct mo_item *it = &m->items[i];
		if (!it->used) {
			continue;
		}
		const struct mo_item *to = it->parent >= 0 ? &m->items[it->parent] : NULL;
		// What goes together with its window only follows it, unless the window comes back alone: into a group (3.13).
		it->follows = it->follows ? !(to && to->used && to->there) : !it->there && it->x <= 0 && it->v >= 1 && to && to->used && !to->there;
		if (!it->follows) {
			advance(it, dt);
		}
		it->s = fmin(1, it->s + dt / SLIDE);
		it->held = towards(it->held, i < SC_MAX_NODES && it->there && in_hand(c, i), dt / HOLD);
		it->drawn = false;
	}
	bool library = false;
	for (int i = 0; i < SC_MAX_NODES; i++) {
		library = library || (m->items[i].used && m->items[i].there && m->items[i].kind == SC_LIBRARY);
	}
	m->dark = towards(m->dark, library, dt / (library ? 0.54 : 0.30));
	m->room = c->room;

	// What is over.
	for (int pass = 0; pass < 2; pass++) {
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
			out[n] = (struct mo_draw){.node = now[n].node, .ghost = -1, .pose = now[n].pose, .w_m = now[n].w_m, .h_m = now[n].h_m, .a = 1, .dim = 1};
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
		                            .w_m = it->at_w, .h_m = it->at_h, .a = it->a > 1 - NOTHING ? 1 : it->a, .dim = it->dim};
	}
	return n;
}
