// SPDX-License-Identifier: BSL-1.0
/*
 * bars.c - the bar under every window: close, the pill by which the window is moved and which has
 * its menu, minimise (05-shell.md 3.2, 3.6 and 9.6). psl-spaced puts a bar below its window and hides
 * it together with it.
 *
 * The bars are in view all the time, so they are small and quiet until they are looked at. They
 * have no ground: every part has to stand out from a bright and from a dark room by itself.
 */
#define _GNU_SOURCE
#include "shell.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define BAR_W 300.0
#define BAR_H 104.0
#define MID 52.0 // height of the middle of the pill and of the dots
#define PILL_W 60.0
#define PILL_H 40.0
#define ICON 36.0

#define GROW_S 0.12 // how long a part takes to its other size
#define STEP_S 0.03

enum
{
	MOVE,
	CLOSE,
	MIN,
	PARTS
};
static const struct
{
	const char *region;
	enum ui_kind kind;
	double x, w;  // of the region; it is 56 high
	double cx;    // middle of what is drawn
	double reach; // it draws no further than this to the left and right
} parts[PARTS] = {
    [MOVE] = {"move", UI_MOVES, 102, 96, 150, 45},
    [CLOSE] = {"close", UI_BUTTON, 0, 102, 86, 24},
    [MIN] = {"min", UI_BUTTON, 198, 102, 214, 24},
};

// How large a part is: 0 quiet, 1 looked at.
#define PRESSED 0.4
struct growth
{
	double from, to, since;
	double drawn; // what the picture shows
};

struct bar
{
	struct panel p;
	char id[32];  // of the panel
	char win[32]; // of the window
	char icon[256], name[96], tip[64];
	bool locked;
	struct growth growth[PARTS];
	int timer;
};
static struct bar *bars[MAX_WINS];

/*
 * Drawing.
 */

static double
grown(const struct growth *g, double now)
{
	double left = fmin(fmax(1 - (now - g->since) / GROW_S, 0), 1);
	return g->to + (g->from - g->to) * left * left * left;
}

static void
grow(struct growth *g, double to)
{
	if (to != g->to) {
		double now = ui_now();
		g->from = grown(g, now);
		g->to = to;
		// The first step is taken at once: what is looked at must answer without a delay.
		g->since = ui_offline ? 0 : now - STEP_S;
	}
}

static void
draw_dot(struct panel *p, cairo_t *cr, int part, const char *icon, double g)
{
	const char *region = parts[part].region;
	double d = 28 + 12 * g, x = parts[part].cx - d / 2, y = MID - d / 2, alpha = fmin(g / PRESSED, 1);
	ui_box(cr, x, y, d, d, d / 2, UI_PLATE, UI_DISC_A);
	ui_box(cr, x, y, d, d, d / 2, UI_TILE_HOT, alpha);
	ui_round(cr, x + 0.75, y + 0.75, d - 1.5, d - 1.5, d / 2);
	ui_color(cr, 0xFFFFFF, 0.4 * (1 - alpha));
	cairo_set_line_width(cr, 1.5);
	cairo_stroke(cr);
	if (g > 0) {
		ui_icon(cr, icon, parts[part].cx, MID, d / 2, UI_TEXT, alpha);
	}
	if (ui_hot(p, region) || ui_down(p, region)) {
		ui_ring(cr, x, y, d, d, d / 2);
	}
}

static void
draw_pill(struct bar *b, cairo_t *cr, double g)
{
	struct panel *p = &b->p;
	double x = -PILL_W / 2, y = -PILL_H / 2, scale = 1 + 0.1 * g;
	bool hot = ui_hot(p, "move") || ui_down(p, "move");
	cairo_save(cr);
	cairo_translate(cr, parts[MOVE].cx, MID);
	cairo_scale(cr, scale, scale);
	ui_box(cr, x, y, PILL_W, PILL_H, PILL_H / 2, hot ? UI_TILE_HOT : UI_PLATE, UI_PLATE_A);
	ui_round(cr, x + 0.5, y + 0.5, PILL_W - 1, PILL_H - 1, PILL_H / 2);
	ui_color(cr, 0xFFFFFF, 0.25);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
	if (hot) { // a little outside, so that it leaves room for the icon
		ui_ring(cr, x - 2.5, y - 2.5, PILL_W + 5, PILL_H + 5, PILL_H / 2 + 2.5);
	}
	ui_app_icon(cr, b->icon, b->name, 0, 0, ICON);
	if (b->locked) {
		ui_box(cr, 16, 4, 24, 24, 12, UI_PLATE, 1);
		ui_box(cr, 18, 6, 20, 20, 10, UI_ACCENT, 1);
		ui_icon(cr, "lock", 28, 16, 14, UI_TEXT, 1);
	}
	cairo_restore(cr);
}

static void
step(void *data)
{
	struct bar *b = data;
	b->timer = 0;
	for (int i = 0; i < PARTS; i++) {
		if (b->growth[i].drawn != b->growth[i].to) {
			panel_redraw_region(&b->p, parts[i].region);
		}
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	struct bar *b = p->data;
	double x0, y0, x1, y1, now = ui_now();
	bool moving = false;
	cairo_clip_extents(cr, &x0, &y0, &x1, &y1);
	for (int i = 0; i < PARTS; i++) {
		const char *region = parts[i].region;
		struct growth *g = &b->growth[i];
		ui_region(p, region, parts[i].kind, parts[i].x, 24, parts[i].w, 56);
		grow(g, ui_down(p, region) ? PRESSED : ui_hot(p, region));
		// A part that is not drawn as a whole now keeps the size it has in the picture, or it would get a seam.
		if (x0 <= parts[i].cx - parts[i].reach && x1 >= parts[i].cx + parts[i].reach) {
			g->drawn = grown(g, now);
		}
		moving = moving || g->drawn != g->to;
	}
	ui_tip(p, "move", b->tip);
	ui_tip(p, "close", T("Close", "关闭"));
	ui_tip(p, "min", T("Minimise", "最小化"));
	draw_dot(p, cr, CLOSE, "close", b->growth[CLOSE].drawn);
	draw_dot(p, cr, MIN, "minus", b->growth[MIN].drawn);
	draw_pill(b, cr, b->growth[MOVE].drawn);
	if (moving && !b->timer) {
		b->timer = ui_timer(STEP_S, step, b);
	}
}

/*
 * What is clicked.
 */

static char menu_win[32]; // the window whose menu was opened

static void
on_chosen(const char *id, void *data)
{
	(void)data;
	struct win *w = win_find(menu_win);
	if (!w) {
		return;
	}
	if (!strcmp(id, "keyboard")) {
		keyboard_toggle();
	} else if (!strcmp(id, "lock")) {
		win_lock(w, !w->locked);
	} else if (!strcmp(id, "only")) {
		win_only(w, !w->only);
	} else if (!strcmp(id, "close")) {
		win_close(w);
	} else if (!strcmp(id, "min")) {
		win_minimise(w);
	}
}

static struct menu_item
item(const char *id, const char *icon, const char *text)
{
	struct menu_item it = {.icon = icon};
	copy_str(it.id, sizeof(it.id), id);
	copy_str(it.text, sizeof(it.text), text);
	return it;
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	struct bar *b = p->data;
	struct win *w = win_find(b->win);
	if (!w) {
		return;
	}
	if (!strcmp(region, "close")) {
		win_close(w);
	} else if (!strcmp(region, "min")) {
		win_minimise(w);
	} else if (!strcmp(region, "move")) {
		bool keys = keyboard_on();
		struct menu_item it[] = {
		    item("keyboard", keys ? "keyboard-hide" : "keyboard", keys ? T("Hide keyboard", "收起键盘") : T("Keyboard", "键盘")),
		    item("lock", w->locked ? "unlock" : "lock", w->locked ? T("Unlock", "取消固定") : T("Lock in place", "固定位置")),
		    item("only", "focus", w->only ? T("Leave focus view", "退出专注") : T("Focus on this window", "专注于这个窗口")),
		    item("close", "close", T("Close", "关闭")),
		    item("min", "minus", T("Minimise", "最小化")),
		};
		copy_str(menu_win, sizeof(menu_win), w->id);
		menu_open(p->id, parts[MOVE].cx, 80, false, it, sizeof(it) / sizeof(it[0]), on_chosen, NULL);
	}
}

/*
 * One bar for every window.
 */

static void
let_go(struct panel *p)
{
	free(p->data);
}

static void
drop(struct bar **b)
{
	ui_timer_stop(&(*b)->timer);
	panel_drop_later(&(*b)->p, let_go);
	*b = NULL;
}

// The ids of panels have 31 characters like those of windows. A long one is cut; the number of the bar keeps it apart
// from others that begin with the same characters.
static struct bar *
make(int k, const char *win)
{
	struct bar *b = calloc(1, sizeof(*b));
	if (!b) {
		return NULL;
	}
	if (snprintf(b->id, sizeof(b->id), "bar:%s", win) >= (int)sizeof(b->id)) {
		snprintf(b->id, sizeof(b->id), "bar:%.24s~%02u", win, (unsigned)k % 100);
	}
	copy_str(b->win, sizeof(b->win), win);
	b->p = (struct panel){.id = b->id, .kind = "bar", .w = BAR_W, .h = BAR_H, .draw = draw, .click = click, .hold = click, .data = b};
	panel_add(&b->p);
	panel_attach(&b->p, win, 0, 0, false, 0);
	return b;
}

static bool
set(char *field, size_t size, const char *value)
{
	char was[256];
	copy_str(was, sizeof(was), field);
	copy_str(field, size, value);
	return strcmp(was, field) != 0;
}

static void
update(struct bar *b, const struct win *w)
{
	const struct app *a = app_find(w->app);
	char tip[sizeof(b->tip)];
	const char *title = w->title[0] ? w->title : win_name(w);
	copy_str(tip, sizeof(tip), title);
	if (strcmp(tip, title) != 0) {
		copy_str(tip, sizeof(tip) - strlen("…"), title);
		strcat(tip, "…");
	}
	bool redraw = set(b->icon, sizeof(b->icon), a ? a->icon : "");
	redraw = set(b->name, sizeof(b->name), win_name(w)) || redraw;
	redraw = set(b->tip, sizeof(b->tip), tip) || redraw;
	redraw = b->locked != w->locked || redraw;
	b->locked = w->locked;
	if (redraw) {
		panel_redraw_region(&b->p, "move");
	}
	if (!panel_wanted(&b->p)) {
		panel_show(&b->p, NULL); // psl-spaced hides it while the window is out of sight
	}
}

static void
changed(unsigned what)
{
	if (!(what & (CH_WINS | CH_APPS))) {
		return;
	}
	for (int i = 0; i < MAX_WINS; i++) {
		if (bars[i] && !win_find(bars[i]->win)) {
			drop(&bars[i]);
		}
	}
	for (int i = 0; i < MAX_WINS; i++) {
		int have = -1, room = -1;
		for (int k = 0; wins[i].used && k < MAX_WINS; k++) {
			if (!bars[k]) {
				room = room < 0 ? k : room;
			} else if (!strcmp(bars[k]->win, wins[i].id)) {
				have = k;
			}
		}
		if (have < 0 && room >= 0) {
			have = room;
			bars[have] = make(have, wins[i].id);
		}
		if (have >= 0 && bars[have]) {
			update(bars[have], &wins[i]);
		}
	}
}

void
bars_mark(const char *region)
{
	(void)region;
}

static void
shots(const char *dir)
{
	wins[0].locked = false;
	wins[1].locked = true;
	changed(CH_WINS);
	struct panel *p = &bars[0]->p, *locked = &bars[1]->p;
	ui_shot(p, dir, "", NULL, NULL);
	ui_shot(p, dir, "-move", "move", NULL);
	ui_shot(p, dir, "-move-down", "move", "move");
	ui_shot(p, dir, "-close", "close", NULL);
	ui_shot(p, dir, "-close-down", "close", "close");
	ui_shot(p, dir, "-min", "min", NULL);
	ui_shot(locked, dir, "-locked", NULL, NULL);
	ui_shot(locked, dir, "-locked-move", "move", NULL);
	wins[1].locked = false;
	for (int i = 0; i < MAX_WINS; i++) {
		if (bars[i]) {
			panel_drop(&bars[i]->p);
			free(bars[i]);
			bars[i] = NULL;
		}
	}
}

const struct part part_bars = {.name = "bars", .changed = changed, .shots = shots};
