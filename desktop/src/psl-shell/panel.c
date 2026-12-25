// SPDX-License-Identifier: BSL-1.0
/*
 * panel.c - panels: their canvas, their regions, what psl-spaced says about them, the names of
 * buttons that are looked at, and pictures of them without psl-spaced. See ui.h.
 */
#define _GNU_SOURCE
#include "ui_private.h"

#include "../shell-proto/shell_proto.h"
#include "shell.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static struct panel *panels[MAX_PANELS];
static int npanels;
static int cur_scale = 1;
static struct panel *hot_panel;
static const struct panel *acting; // the user does something with it right now
static const char *acting_region;

static void tip_update(void);
static void tip_follow(void);

static const char *const kind_names[] = {"button", "move", "slider", "scroll", "area"};

struct panel *
panel_find(const char *id)
{
	for (int i = 0; id && i < npanels; i++) {
		if (!strcmp(panels[i]->id, id)) {
			return panels[i];
		}
	}
	return NULL;
}

/*
 * Canvas.
 */

static void
canvas_free(struct panel_priv *v)
{
	if (v->surface) {
		cairo_surface_destroy(v->surface);
		v->surface = NULL;
	}
	if (v->map) {
		munmap(v->map, v->size);
		v->map = NULL;
	}
	if (v->fd >= 0) {
		close(v->fd);
		v->fd = -1;
	}
}

static void
damage_all(struct panel *p)
{
	struct panel_priv *v = p->priv;
	v->damaged = true;
	v->x0 = v->y0 = 0;
	v->x1 = p->w;
	v->y1 = p->h;
}

static void
canvas_make(struct panel *p)
{
	struct panel_priv *v = p->priv;
	canvas_free(v);
	v->scale = cur_scale * (p->detail > 1 ? p->detail : 1);
	v->scale = v->scale > MAX_SCALE ? MAX_SCALE : v->scale;
	v->pw = (int)ceil(p->w - 1e-6) * v->scale;
	v->ph = (int)ceil(p->h - 1e-6) * v->scale;
	v->pw = v->pw < 1 ? 1 : v->pw;
	v->ph = v->ph < 1 ? 1 : v->ph;
	int stride = v->pw * 4;
	v->size = (size_t)stride * (size_t)v->ph;
	int flags = MAP_SHARED;
	if (!ui_offline) {
		v->fd = memfd_create("psl-shell-panel", MFD_CLOEXEC | MFD_ALLOW_SEALING);
		if (v->fd < 0 || ftruncate(v->fd, (off_t)v->size) != 0) {
			perror("psl-shell: canvas");
			exit(1);
		}
	} else {
		flags = MAP_PRIVATE | MAP_ANONYMOUS;
	}
	v->map = mmap(NULL, v->size, PROT_READ | PROT_WRITE, flags, v->fd, 0);
	if (v->map == MAP_FAILED) {
		perror("psl-shell: canvas");
		exit(1);
	}
	v->surface = cairo_image_surface_create_for_data(v->map, CAIRO_FORMAT_ARGB32, v->pw, v->ph, stride);
	v->announced = v->busy = v->drawn = false;
	v->nsent = -1;
	damage_all(p);
}

static void
send_attach(struct panel *p)
{
	struct panel_priv *v = p->priv;
	struct sm_out *m = ui_msg("attach");
	sm_str(m, "id", p->id);
	sm_str(m, "parent", v->parent);
	sm_num(m, "x", v->ax);
	sm_num(m, "y", v->ay);
	sm_str(m, "align", v->above ? "above" : "below");
	sm_num(m, "lift", v->lift);
	ui_send(m);
}

static void
announce(struct panel *p)
{
	struct panel_priv *v = p->priv;
	struct sm_out *m = ui_msg("panel");
	sm_str(m, "id", p->id);
	sm_str(m, "kind", p->kind);
	sm_num(m, "w", (double)v->pw / v->scale);
	sm_num(m, "h", (double)v->ph / v->scale);
	sm_int(m, "scale", v->scale);
	link_send_fd(m, v->fd);
	v->announced = true;
	if (v->attached) {
		send_attach(p);
	}
}

/*
 * Life of a panel.
 */

void
panel_add(struct panel *p)
{
	if (p->added || npanels >= MAX_PANELS) {
		if (!p->added) {
			fprintf(stderr, "psl-shell: too many panels, %s is left out\n", p->id);
		}
		return;
	}
	p->priv = calloc(1, sizeof(*p->priv));
	if (!p->priv) {
		exit(1);
	}
	p->priv->fd = -1;
	p->added = true;
	p->on = false;
	p->hot[0] = p->down[0] = 0;
	panels[npanels++] = p;
	canvas_make(p);
}

void
panel_drop(struct panel *p)
{
	if (!p->added) {
		return;
	}
	if (p->priv->announced) {
		struct sm_out *m = ui_msg("drop");
		sm_str(m, "id", p->id);
		ui_send(m);
	}
	for (int i = 0; i < npanels; i++) {
		if (panels[i] == p) {
			memmove(&panels[i], &panels[i + 1], (size_t)(npanels - i - 1) * sizeof(panels[0]));
			npanels--;
			break;
		}
	}
	canvas_free(p->priv);
	free(p->priv);
	p->priv = NULL;
	p->added = p->on = false;
	p->hot[0] = p->down[0] = 0;
	if (hot_panel == p) {
		hot_panel = NULL;
		tip_update();
	}
}

void
panel_drop_later(struct panel *p, void (*then)(struct panel *p))
{
	if (!p->added) {
		return;
	}
	panel_hide(p);
	p->priv->dropping = true;
	p->priv->then = then;
}

void
panel_size(struct panel *p, double w, double h)
{
	if (fabs(w - p->w) < 1e-9 && fabs(h - p->h) < 1e-9) {
		return;
	}
	p->w = w;
	p->h = h;
	if (p->added) {
		canvas_make(p);
	}
}

void
panel_redraw(struct panel *p)
{
	if (p->added) {
		damage_all(p);
	}
}

static void
damage(struct panel *p, double x0, double y0, double x1, double y1)
{
	struct panel_priv *v = p->priv;
	if (!v->damaged) {
		v->damaged = true;
		v->x0 = x0;
		v->y0 = y0;
		v->x1 = x1;
		v->y1 = y1;
		return;
	}
	v->x0 = fmin(v->x0, x0);
	v->y0 = fmin(v->y0, y0);
	v->x1 = fmax(v->x1, x1);
	v->y1 = fmax(v->y1, y1);
}

void
panel_redraw_region(struct panel *p, const char *region)
{
	if (!p->added || !region[0]) {
		return;
	}
	struct panel_priv *v = p->priv;
	for (int i = 0; i < v->nreg; i++) {
		struct region *r = &v->reg[i];
		if (!strcmp(r->name, region)) {
			damage(p, r->x - 8, r->y - 8, r->x + r->w + 8, r->y + r->h + 8);
		}
	}
}

void
panels_redraw_all(void)
{
	for (int i = 0; i < npanels; i++) {
		damage_all(panels[i]);
	}
}

void
panel_show(struct panel *p, const char *from)
{
	if (!p->added) {
		return;
	}
	struct panel_priv *v = p->priv;
	v->shown_before = v->show_pending ? v->shown_before : v->wanted;
	v->wanted = v->show_pending = true;
	v->away = false;
	static unsigned shows;
	v->since = ++shows;
	snprintf(v->from, sizeof(v->from), "%s", from ? from : "");
}

static void
hide(struct panel *p, bool now)
{
	if (!p->added || !p->priv->wanted) {
		return;
	}
	struct panel_priv *v = p->priv;
	bool sent = !v->show_pending || v->shown_before;
	v->wanted = v->show_pending = false;
	if (sent || p->on) {
		v->hide_sent = true;
		struct sm_out *m = ui_msg("hide");
		sm_str(m, "id", p->id);
		if (now) {
			sm_int(m, "now", 1);
		}
		ui_send(m);
	}
}

void
panel_hide(struct panel *p)
{
	hide(p, false);
}

void
panel_hide_now(struct panel *p)
{
	hide(p, true);
}

bool
panel_wanted(const struct panel *p)
{
	return p->added && p->priv->wanted;
}

bool
panel_coming(const struct panel *p)
{
	return panel_wanted(p) && !p->on && !p->priv->away;
}

// Only one of these is there at a time (3.4).
static bool
exclusive(const struct panel *p)
{
	return list_has("library,control,tasks,notes,spaces", p->kind);
}

void
panels_call_off(void)
{
	for (int i = 0; i < npanels; i++) {
		struct panel_priv *v = panels[i]->priv;
		if (v->show_pending && exclusive(panels[i])) {
			v->wanted = v->show_pending = false;
		}
	}
}

void
panel_attach(struct panel *p, const char *parent, double x, double y, bool above, double lift)
{
	if (!p->added) {
		return;
	}
	struct panel_priv *v = p->priv;
	v->attached = true;
	snprintf(v->parent, sizeof(v->parent), "%s", parent);
	v->ax = x;
	v->ay = y;
	v->above = above;
	v->lift = lift;
	if (v->announced) {
		send_attach(p);
	}
}

/*
 * Regions.
 */

void
ui_region(struct panel *p, const char *name, enum ui_kind kind, double x, double y, double w, double h)
{
	struct panel_priv *v = p->priv;
	if (!v->drawing) {
		return;
	}
	if (v->nreg >= MAX_REGIONS) {
		fprintf(stderr, "psl-shell: too many regions in %s, %s is left out\n", p->id, name);
		return;
	}
	struct region *r = &v->reg[v->nreg++];
	memset(r, 0, sizeof(*r));
	snprintf(r->name, sizeof(r->name), "%s", name);
	r->kind = kind;
	r->x = x;
	r->y = y;
	r->w = w;
	r->h = h;
}

void
ui_regions_clear(struct panel *p)
{
	p->priv->nreg = 0;
}

static void
tip_of(struct panel *p, const char *region, const char *text, bool above)
{
	struct panel_priv *v = p->priv;
	for (int i = v->nreg - 1; i >= 0; i--) {
		if (!strcmp(v->reg[i].name, region)) {
			copy_str(v->reg[i].tip, sizeof(v->reg[i].tip), text);
			v->reg[i].tip_above = above;
			return;
		}
	}
}

void
ui_tip(struct panel *p, const char *region, const char *text)
{
	tip_of(p, region, text, false);
}

void
ui_tip_above(struct panel *p, const char *region, const char *text)
{
	tip_of(p, region, text, true);
}

bool
ui_hot(const struct panel *p, const char *region)
{
	return p->hot[0] && !strcmp(p->hot, region);
}

bool
ui_down(const struct panel *p, const char *region)
{
	return p->down[0] && !strcmp(p->down, region);
}

static bool
regions_same(const struct panel_priv *v)
{
	if (v->nreg != v->nsent) {
		return false;
	}
	for (int i = 0; i < v->nreg; i++) {
		const struct region *a = &v->reg[i], *b = &v->sent[i];
		if (strcmp(a->name, b->name) != 0 || a->kind != b->kind || a->x != b->x || a->y != b->y || a->w != b->w || a->h != b->h) {
			return false;
		}
	}
	return true;
}

/*
 * Drawing.
 */

static void
draw(struct panel *p, int px0, int py0, int px1, int py1)
{
	struct panel_priv *v = p->priv;
	cairo_t *cr = cairo_create(v->surface);
	cairo_rectangle(cr, px0, py0, px1 - px0, py1 - py0);
	cairo_clip(cr);
	cairo_set_operator(cr, CAIRO_OPERATOR_CLEAR);
	cairo_paint(cr);
	cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
	cairo_scale(cr, v->scale, v->scale);
	v->nreg = 0;
	v->drawing = true;
	p->draw(p, cr);
	v->drawing = false;
	if (cairo_status(cr) != CAIRO_STATUS_SUCCESS) {
		fprintf(stderr, "psl-shell: drawing %s: %s\n", p->id, cairo_status_to_string(cairo_status(cr)));
	}
	cairo_destroy(cr);
	cairo_surface_flush(v->surface);
}

static void
draw_one(struct panel *p)
{
	struct panel_priv *v = p->priv;
	int x0 = (int)floor(fmax(v->x0, 0) * v->scale), y0 = (int)floor(fmax(v->y0, 0) * v->scale);
	int x1 = (int)ceil(v->x1 * v->scale), y1 = (int)ceil(v->y1 * v->scale);
	x1 = x1 > v->pw ? v->pw : x1;
	y1 = y1 > v->ph ? v->ph : y1;
	v->damaged = false;
	if (x1 <= x0 || y1 <= y0) {
		return;
	}
	draw(p, x0, y0, x1, y1);
	if (!v->announced) {
		announce(p);
	}
	if (!regions_same(v)) {
		struct sm_out *m = ui_msg("regions");
		sm_str(m, "id", p->id);
		for (int i = 0; i < v->nreg; i++) {
			const struct region *r = &v->reg[i];
			char tmp[160];
			snprintf(tmp, sizeof(tmp), "%s:%s:%.6g,%.6g,%.6g,%.6g", r->name, kind_names[r->kind], r->x, r->y, r->w, r->h);
			sm_str(m, "r", tmp);
		}
		ui_send(m);
		memcpy(v->sent, v->reg, sizeof(v->sent));
		v->nsent = v->nreg;
	}
	struct sm_out *m = ui_msg("commit");
	sm_str(m, "id", p->id);
	sm_int(m, "n", ++v->serial);
	sm_int(m, "x", x0);
	sm_int(m, "y", y0);
	sm_int(m, "w", x1 - x0);
	sm_int(m, "h", y1 - y0);
	ui_send(m);
	v->busy = v->drawn = true;
}

// psl-spaced hears of them in the order in which they were asked for: a panel that opens puts others away (3.4, 3.6), and after it
// has started anew each of them is to be there again.
static struct panel *
next_to_show(void)
{
	struct panel *next = NULL;
	for (int i = 0; i < npanels; i++) {
		struct panel_priv *v = panels[i]->priv;
		if (v->show_pending && v->drawn && !v->damaged && (!next || v->since < next->priv->since)) {
			next = panels[i]; // it is drawn: nobody is to see what it was the last time, as another menu
		}
	}
	return next;
}

void
panels_draw(void)
{
	for (int i = 0; i < npanels; i++) {
		struct panel *p = panels[i];
		if (p->priv->dropping) {
			void (*then)(struct panel *) = p->priv->then;
			panel_drop(p);
			if (then) {
				then(p);
			}
			i = -1; // the list has changed
		}
	}
	if (!ui_connected()) {
		return;
	}
	for (int i = 0; i < npanels; i++) {
		struct panel_priv *v = panels[i]->priv;
		if (v->damaged && !v->busy) {
			draw_one(panels[i]);
		}
	}
	tip_follow();
	for (struct panel *p; (p = next_to_show()) != NULL;) {
		struct panel_priv *v = p->priv;
		struct sm_out *m = ui_msg("show");
		sm_str(m, "id", p->id);
		if (v->from[0]) {
			sm_str(m, "from", v->from);
		}
		if (p->always) {
			sm_int(m, "always", 1);
		}
		ui_send(m);
		v->show_pending = v->hide_sent = false;
	}
}

/*
 * What psl-spaced says.
 */

void
panels_connected(int scale)
{
	cur_scale = scale;
	draw_scale(scale);
	hot_panel = NULL;
	for (int i = 0; i < npanels; i++) {
		struct panel *p = panels[i];
		p->on = false;
		p->hot[0] = p->down[0] = 0;
		p->priv->show_pending = p->priv->wanted;
		p->priv->hide_sent = p->priv->shown_before = p->priv->away = false; // that was the connection before
		canvas_make(p);
	}
}

static void
set_name(struct panel *p, char *field, const char *name)
{
	if (!strcmp(field, name)) {
		return;
	}
	panel_redraw_region(p, field);
	snprintf(field, 32, "%s", name);
	panel_redraw_region(p, field);
}

void
panel_press_over(struct panel *p)
{
	if (p->added && p->down[0]) {
		p->priv->spent = true;
		set_name(p, p->down, "");
	}
}

const char *
panel_acted_on(const char *id)
{
	return acting && !strcmp(acting->id, id) ? acting_region : NULL;
}

void
panels_disconnected(void)
{
	hot_panel = NULL;
	for (int i = 0; i < npanels; i++) {
		struct panel *p = panels[i];
		p->priv->busy = p->priv->announced = false;
		set_name(p, p->hot, "");
		set_name(p, p->down, "");
	}
	tip_update();
}

static void
on_hover(const struct sm_msg *m)
{
	struct panel *p = panel_find(sm_get(m, "id"));
	const char *region = sm_get_or(m, "region", "");
	if (hot_panel && hot_panel != p) {
		struct panel *old = hot_panel;
		hot_panel = NULL;
		set_name(old, old->hot, "");
		if (old->hover) {
			old->hover(old);
		}
	}
	hot_panel = p;
	if (p) {
		set_name(p, p->hot, region);
		if (p->hover) {
			p->hover(p);
		}
	}
	tip_update();
}

// Whether a panel that goes out of sight comes back by itself, or is closed (8.3).
static bool
for_a_while(const struct panel *p, const char *why)
{
	if (!strcmp(why, "mode")) {
		return !list_has("menu,tip,library,control,tasks,notes,spaces,power,toast,volume,immersion", p->kind);
	}
	return list_has("parent,only,room,hand,group", why);
}

bool
panels_message(const struct sm_msg *m)
{
	const char *v = m->verb;
	if (!strcmp(v, "hover")) {
		on_hover(m);
		return true;
	}
	bool press = !strcmp(v, "down") || !strcmp(v, "up") || !strcmp(v, "click") || !strcmp(v, "long") || !strcmp(v, "drag");
	if (!press && strcmp(v, "done") != 0 && strcmp(v, "shown") != 0) {
		return false;
	}
	struct panel *p = panel_find(sm_get(m, "id"));
	if (!p || p->priv->dropping) {
		return true;
	}
	if (!strcmp(v, "done")) {
		if (sm_int_or(m, "n", 0) == p->priv->serial) {
			p->priv->busy = false;
		}
		return true;
	}
	if (!strcmp(v, "shown")) {
		p->on = sm_int_or(m, "on", 0) != 0;
		const char *why = sm_get_or(m, "why", "asked");
		bool for_now = for_a_while(p, why);
		p->priv->away = !p->on && for_now;
		if (p->on) {
			// After panel_hide() this is from before, and "on=0" follows. What psl-spaced opens by itself is wanted.
			if (!p->priv->hide_sent || (!for_now && strcmp(why, "asked") != 0)) {
				p->priv->wanted = true;
			}
		} else {
			// "asked" is the answer to panel_hide(), and it may have been shown again since.
			if (!for_now && strcmp(why, "asked") != 0 && !p->priv->show_pending) {
				p->priv->wanted = false;
			}
			set_name(p, p->hot, "");
			set_name(p, p->down, "");
			if (hot_panel == p) {
				hot_panel = NULL;
			}
			tip_update();
		}
		if (p->shown) {
			p->shown(p, p->on, why);
		}
		if (p->on && exclusive(p) && strcmp(why, "room") != 0) {
			keyboard_behind_panel();
		}
		return true;
	}
	const char *region = sm_get_or(m, "region", "");
	double x = sm_num_or(m, "x", 0), y = sm_num_or(m, "y", 0);
	if (!strcmp(v, "down")) {
		p->priv->spent = false;
		p->priv->closed = menu_left_by(p->id, region);
		set_name(p, p->down, p->priv->closed ? "" : region);
		tip_update();
		return true;
	}
	if (p->priv->spent || (p->priv->closed && strcmp(v, "drag") != 0)) {
		return true;
	}
	acting = p;
	acting_region = region;
	if (!strcmp(v, "click")) {
		set_name(p, p->down, "");
		if (p->click) {
			p->click(p, region, x, y);
		}
	} else if (!strcmp(v, "long")) {
		if (p->menu && p->menu(p, region, x, y)) {
			panel_press_over(p); // it has done what it was for, however long the hand stays closed
		}
	} else if (!strcmp(v, "up")) {
		set_name(p, p->down, "");
		if (sm_int_or(m, "long", 0) && p->hold) {
			p->hold(p, region, x, y);
		}
	} else if (!strcmp(v, "drag") && p->drag) {
		const char *ph = sm_get_or(m, "phase", "move");
		enum ui_phase phase = !strcmp(ph, "begin") ? UI_BEGIN : !strcmp(ph, "end") ? UI_END : !strcmp(ph, "cancel") ? UI_CANCEL : UI_MOVE;
		p->drag(p, region, phase, x, y, sm_num_or(m, "dx", 0), sm_num_or(m, "dy", 0));
	}
	acting = NULL;
	return true;
}

/*
 * The name of a button: appears after it has been looked at for half a second.
 */

static char tip_text[MAX_TIP], tip_parent[32], tip_region[32];
static double tip_x, tip_y;
static bool tip_above;
static int tip_timer;

static struct ui_text tip_style = {.size = 14, .weight = 500, .align = UI_CENTER};

#define TIP_PAD 14.0
#define TIP_W (24 * 14 + 2 * TIP_PAD) // at most: the longest name of a space

static void
tip_draw(struct panel *p, cairo_t *cr)
{
	ui_box(cr, 0, 0, p->w, p->h, p->h / 2, UI_PLATE, UI_PLATE_A);
	ui_text_mid(cr, tip_text, TIP_PAD - 1, p->h / 2, p->w - 2 * TIP_PAD + 2, tip_style);
}

static struct panel tip_panel = {.id = "tip", .kind = "tip", .w = 120, .h = 32, .draw = tip_draw};

static void
tip_show(void *data)
{
	(void)data;
	tip_timer = 0;
	if (!tip_panel.added) {
		panel_add(&tip_panel);
	}
	panel_size(&tip_panel, ceil(fmin(ui_text_width(tip_text, tip_style) + 2 * TIP_PAD, TIP_W)), 32);
	panel_redraw(&tip_panel);
	panel_attach(&tip_panel, tip_parent, tip_x, tip_y, tip_above, 10);
	panel_show(&tip_panel, NULL);
}

static void
tip_update(void)
{
	const struct region *r = NULL;
	const struct panel *menu = panel_find("menu");
	bool beside = menu && hot_panel != menu && panel_wanted(menu); // the name of that would lie on the lines of the menu (3.6)
	if (hot_panel && !hot_panel->down[0] && !beside) {
		struct panel_priv *v = hot_panel->priv;
		for (int i = 0; i < v->nreg; i++) {
			if (v->reg[i].tip[0] && !strcmp(v->reg[i].name, hot_panel->hot)) {
				r = &v->reg[i];
			}
		}
	}
	bool same = r && (tip_timer || panel_wanted(&tip_panel)) && !strcmp(tip_region, r->name) && !strcmp(tip_parent, hot_panel->id);
	if (!same) {
		ui_timer_stop(&tip_timer);
		panel_hide(&tip_panel);
	}
	if (!r) {
		return;
	}
	double x = r->x + r->w / 2, y = r->tip_above ? r->y - 4 : r->y + r->h + 4;
	if (same && !strcmp(tip_text, r->tip) && tip_x == x && tip_y == y && tip_above == r->tip_above) {
		return;
	}
	snprintf(tip_text, sizeof(tip_text), "%s", r->tip);
	snprintf(tip_parent, sizeof(tip_parent), "%s", hot_panel->id);
	snprintf(tip_region, sizeof(tip_region), "%s", r->name);
	tip_x = x;
	tip_y = y;
	tip_above = r->tip_above;
	if (!tip_timer) {
		tip_timer = ui_timer(same ? 0 : 0.5, tip_show, NULL);
	}
}

// What is looked at may have another name or another place after it has been drawn again.
static void
tip_follow(void)
{
	if (tip_timer || panel_wanted(&tip_panel)) {
		tip_update();
	}
}

/*
 * Pictures without psl-spaced.
 */

static int problems;

int
ui_problems(void)
{
	return problems;
}

static bool
clickable(const struct region *r)
{
	return r->kind == UI_BUTTON || r->kind == UI_MOVES || r->kind == UI_SLIDER;
}

static void
problem(const struct panel *p, const char *text, const struct region *a, const struct region *b)
{
	printf("PROBLEM %s: %s: %s (%g,%g %gx%g)%s%s\n", p->id, text, a->name, a->x, a->y, a->w, a->h, b ? " and " : "",
	       b ? b->name : "");
	problems++;
}

static void
check_regions(struct panel *p)
{
	struct panel_priv *v = p->priv;
	for (int i = 0; i < v->nreg; i++) {
		const struct region *a = &v->reg[i];
		if (a->x < -0.01 || a->y < -0.01 || a->x + a->w > p->w + 0.01 || a->y + a->h > p->h + 0.01 || a->w <= 0 || a->h <= 0) {
			problem(p, "outside of the panel", a, NULL);
		}
		if (!clickable(a)) {
			continue;
		}
		if (fmin(a->w, a->h) < 47.99 || fmax(a->w, a->h) < 55.99) {
			problem(p, "smaller than 56 x 48", a, NULL);
		}
		for (int k = i + 1; k < v->nreg; k++) {
			const struct region *b = &v->reg[k];
			if (!strcmp(a->name, b->name)) {
				problem(p, "two regions with one name", a, b);
			}
			// What a panel is moved by may lie under its buttons, as in the dock: the later region is on top (4.2).
			bool ground = a->kind == UI_MOVES && b->x >= a->x && b->y >= a->y && b->x + b->w <= a->x + a->w &&
			              b->y + b->h <= a->y + a->h;
			if (clickable(b) && !ground && a->x < b->x + b->w - 0.01 && b->x < a->x + a->w - 0.01 && a->y < b->y + b->h - 0.01 &&
			    b->y < a->y + a->h - 0.01) {
				problem(p, "regions overlap", a, b);
			}
		}
	}
}

void
ui_shot(struct panel *p, const char *dir, const char *suffix, const char *hot, const char *down)
{
	bool added = p->added;
	if (!added) {
		panel_add(p);
	}
	cur_scale = 2;
	draw_scale(2);
	canvas_make(p);
	snprintf(p->hot, sizeof(p->hot), "%s", hot ? hot : "");
	snprintf(p->down, sizeof(p->down), "%s", down ? down : "");
	draw_cuts = 0;
	draw(p, 0, 0, p->priv->pw, p->priv->ph);
	check_regions(p);
	const struct region *found = NULL;
	for (int i = 0; hot && i < p->priv->nreg; i++) {
		found = strcmp(p->priv->reg[i].name, hot) ? found : &p->priv->reg[i];
	}
	if (hot && !found) {
		printf("PROBLEM %s: there is no region %s\n", p->id, hot);
		problems++;
	}
	char path[512];
	snprintf(path, sizeof(path), "%s/%s%s.png", dir, p->id, suffix ? suffix : "");
	if (cairo_surface_write_to_png(p->priv->surface, path) != CAIRO_STATUS_SUCCESS) {
		printf("PROBLEM cannot write %s\n", path);
		problems++;
	}
	printf("%s: %gx%g dp, %d regions, %d texts cut\n", path, p->w, p->h, p->priv->nreg, draw_cuts);
	p->hot[0] = p->down[0] = 0;
	if (!added) {
		panel_drop(p);
	}
}
