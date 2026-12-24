// SPDX-License-Identifier: BSL-1.0
/*
 * bars.c - the bar under every window: close, the pill by which the window is moved and which has
 * its menu, minimise (05-shell.md 3.2, 3.6 and 9.6). psl-spaced puts a bar below its window and hides
 * it together with it. Of windows that stand together (3.13) it shows one bar, that of the main one:
 * this has the icons of all of them, and what is done with it is done with all of them.
 *
 * The bars are in view all the time, so they are small and quiet until they are looked at. They
 * have no ground: every part has to stand out from a bright and from a dark room by itself.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../shell-proto/shell_proto.h"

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
#define NEXT 24.0 // from one icon to the next one, which lies on it
#define EDGE 2.0  // what is seen of the pill between the two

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
} parts[PARTS] = {[MOVE] = {"move", UI_MOVES}, [CLOSE] = {"close", UI_BUTTON}, [MIN] = {"min", UI_BUTTON}};
static int marked = PARTS; // the part the lessons speak of (6.10), PARTS: none

// How large a part is: 0 quiet, 1 looked at.
#define PRESSED 0.4
struct growth
{
	double from, to, since;
	double drawn; // what the picture shows
};

struct look // what a bar shows
{
	int n; // icons: of every window that stands there, in their order
	struct
	{
		char icon[256], name[96];
	} of[GROUP];
	char tip[64];
	bool locked;
	bool joins; // let go now, and this window and another one stand together
	bool held;  // and this is the one in the hand
};

struct bar
{
	struct panel p;
	char id[32];  // of the panel
	char win[32]; // of the window
	struct look look;
	struct growth growth[PARTS];
	int timer;
};
static struct bar *bars[MAX_WINS];
static char join_held[32], join_with[32]; // the windows that can be joined by letting go (3.13), "": none

struct place
{
	double x, w;  // of the region; it is 56 high
	double cx;    // middle of what is drawn
	double reach; // it draws no further than this to the left and right
};

// The table of 9.6: every icon more makes the pill wider, and the dots give way.
static struct place
place(const struct bar *b, int part)
{
	double more = (b->look.n - 1) * NEXT / 2; // on each side
	switch (part) {
	case CLOSE: return (struct place){0, 102 - more, 86 - more, 24};
	case MIN: return (struct place){198 + more, 102 - more, 214 + more, 24};
	default: return (struct place){102 - more, 96 + 2 * more, BAR_W / 2, 45 + 1.1 * more};
	}
}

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
draw_dot(struct bar *b, cairo_t *cr, int part, const char *icon)
{
	const char *region = parts[part].region;
	double cx = place(b, part).cx, g = b->growth[part].drawn;
	double d = 28 + 12 * g, x = cx - d / 2, y = MID - d / 2, alpha = fmin(g / PRESSED, 1);
	ui_box(cr, x, y, d, d, d / 2, UI_PLATE, UI_DISC_A);
	ui_box(cr, x, y, d, d, d / 2, UI_TILE_HOT, alpha);
	ui_round(cr, x + 0.75, y + 0.75, d - 1.5, d - 1.5, d / 2);
	ui_color(cr, 0xFFFFFF, 0.4 * (1 - alpha));
	cairo_set_line_width(cr, 1.5);
	cairo_stroke(cr);
	if (g > 0) {
		ui_icon(cr, icon, cx, MID, d / 2, UI_TEXT, alpha);
	}
	if (ui_hot(&b->p, region) || ui_down(&b->p, region) || marked == part) {
		ui_ring(cr, x, y, d, d, d / 2);
	}
}

// Side by side, each on the one before.
static void
draw_icons(const struct look *l, cairo_t *cr)
{
	for (int i = 0; i < l->n; i++) {
		double x = (i - (l->n - 1) / 2.0) * NEXT;
		cairo_save(cr);
		if (i + 1 < l->n) { // all of it but where the next one lies
			cairo_rectangle(cr, x - ICON / 2, -ICON / 2, ICON, ICON);
			cairo_new_sub_path(cr);
			cairo_arc(cr, x + NEXT, 0, ICON / 2 + EDGE, 0, 2 * M_PI);
			cairo_set_fill_rule(cr, CAIRO_FILL_RULE_EVEN_ODD);
			cairo_clip(cr);
		}
		ui_app_icon(cr, l->of[i].icon, l->of[i].name, x, 0, ICON);
		cairo_restore(cr);
	}
}

static void
draw_pill(struct bar *b, cairo_t *cr)
{
	const struct look *l = &b->look;
	double w = PILL_W + (l->n - 1) * NEXT, x = -w / 2, y = -PILL_H / 2, scale = 1 + 0.1 * b->growth[MOVE].drawn;
	bool hot = ui_hot(&b->p, "move") || ui_down(&b->p, "move");
	cairo_save(cr);
	cairo_translate(cr, place(b, MOVE).cx, MID);
	cairo_scale(cr, scale, scale);
	ui_box(cr, x, y, w, PILL_H, PILL_H / 2, hot ? UI_TILE_HOT : UI_PLATE, UI_PLATE_A);
	ui_round(cr, x + 0.5, y + 0.5, w - 1, PILL_H - 1, PILL_H / 2);
	ui_color(cr, 0xFFFFFF, 0.25);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
	if (hot || l->joins || marked == MOVE) { // a little outside, so that it leaves room for the icon
		ui_ring(cr, x - 2.5, y - 2.5, w + 5, PILL_H + 5, PILL_H / 2 + 2.5);
	}
	if (l->held) {
		ui_icon(cr, "group", 0, 0, 26, UI_TEXT, 1);
	} else {
		draw_icons(l, cr);
	}
	if (l->locked) {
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
		struct place at = place(b, i);
		struct growth *g = &b->growth[i];
		ui_region(p, region, parts[i].kind, at.x, 24, at.w, 56);
		grow(g, ui_down(p, region) ? PRESSED : ui_hot(p, region));
		// A part that is not drawn as a whole now keeps the size it has in the picture, or it would get a seam.
		if (x0 <= at.cx - at.reach && x1 >= at.cx + at.reach) {
			g->drawn = grown(g, now);
		}
		moving = moving || g->drawn != g->to;
	}
	ui_tip(p, "move", b->look.tip);
	ui_tip(p, "close", b->look.n > 1 ? T("Close all", "全部关闭") : T("Close", "关闭"));
	ui_tip(p, "min", T("Minimise", "最小化"));
	draw_dot(b, cr, CLOSE, "close");
	draw_dot(b, cr, MIN, "minus");
	draw_pill(b, cr);
	if (moving && !b->timer) {
		b->timer = ui_timer(STEP_S, step, b);
	}
}

/*
 * What is clicked.
 */

#define MAX_JOIN 8 // windows to choose from (9.6)

static char menu_win[32], menu_bar[32]; // the window whose menu was opened, and its bar

static struct menu_item
item(const char *id, const char *icon, const char *text)
{
	struct menu_item it = {.icon = icon};
	copy_str(it.id, sizeof(it.id), id);
	copy_str(it.text, sizeof(it.text), text);
	return it;
}

// Below the bar. While the keyboard is there, above it: the keyboard begins right below the bar (3.8) and is drawn in
// front of a menu (3.10), so only the first line would be seen.
static void
open_menu(const struct menu_item *it, int n, void (*chosen)(const char *id, void *data))
{
	bool above = keyboard_on();
	menu_open(menu_bar, BAR_W / 2, above ? 24 : 80, above, it, n, chosen, NULL);
}

// With the bar the window gets the focus, and its text field may call the keyboard when the menu is there already.
void
bars_keyboard(void)
{
	menu_move(menu_bar, BAR_W / 2, 24, true);
}

// Whether w can be added to the other one, or to its group (3.13).
static bool
can_join(const struct win *w, const struct win *with)
{
	struct win *group[GROUP];
	return w != with && w->visible && with->visible && !w->locked && !with->locked && !w->host[0] && win_group(with, group) < GROUP;
}

static int
by_use(const void *a, const void *b)
{
	unsigned long x = (*(struct win *const *)a)->order, y = (*(struct win *const *)b)->order;
	return x < y ? 1 : x > y ? -1 : 0;
}

// Those that can be added to it, the one used last first.
static int
to_join(const struct win *with, struct win *out[MAX_WINS])
{
	int n = 0;
	for (int i = 0; i < MAX_WINS; i++) {
		if (wins[i].used && can_join(&wins[i], with)) {
			out[n++] = &wins[i];
		}
	}
	qsort(out, (size_t)n, sizeof(out[0]), by_use);
	return n < MAX_JOIN ? n : MAX_JOIN;
}

static void
on_join(const char *id, void *data)
{
	(void)data;
	struct win *w = win_find(id), *with = win_find(menu_win);
	if (w && with && can_join(w, with)) { // things may have changed since the menu was opened
		win_join(w, with);
	}
}

static void
ask_join(const struct win *with)
{
	struct win *list[MAX_WINS];
	struct menu_item it[MAX_JOIN];
	int n = to_join(with, list);
	for (int i = 0; i < n; i++) {
		it[i] = item(list[i]->id, "window", list[i]->title[0] ? list[i]->title : win_name(list[i]));
		it[i].app = app_find(list[i]->app);
	}
	open_menu(it, n, on_join);
}

static void
on_space(const char *id, void *data)
{
	(void)data;
	struct win *w = win_find(menu_win);
	const struct space *s = space_find(atoi(id));
	if (w && s) {
		char text[200];
		snprintf(text, sizeof(text), T("Moved to %s", "移到了“%s”"), space_name(s));
		win_to_space(w, s->id);
		toast_icon("spaces", text);
	}
}

static void
ask_space(const struct win *w)
{
	struct menu_item it[MAX_SPACES];
	int n = 0;
	for (int i = 0; i < nspaces; i++) {
		if (spaces[i].id != w->space) {
			char id[16];
			snprintf(id, sizeof(id), "%d", spaces[i].id);
			it[n++] = item(id, "spaces", space_name(&spaces[i]));
		}
	}
	open_menu(it, n, on_space);
}

// The one of these that the focus view is about (3.9), or NULL.
static struct win *
only_one(struct win *const group[], int n)
{
	for (int i = 0; i < n; i++) {
		if (group[i]->only) {
			return group[i];
		}
	}
	return NULL;
}

static void
on_chosen(const char *id, void *data)
{
	(void)data;
	struct win *w = win_find(menu_win), *group[GROUP];
	if (!w) {
		return;
	}
	int n = win_group(w, group);
	struct win *only = only_one(group, n);
	if (!strcmp(id, "keyboard")) {
		keyboard_toggle();
	} else if (!strcmp(id, "lock")) {
		win_lock(w, !w->locked);
	} else if (!strcmp(id, "only")) {
		win_only(only ? only : w, !only);
	} else if (!strcmp(id, "join")) {
		ask_join(w);
	} else if (!strcmp(id, "stack") || !strcmp(id, "row")) {
		win_stack(w, id[0] == 's');
	} else if (!strcmp(id, "split")) {
		win_split(w);
	} else if (!strcmp(id, "space")) {
		ask_space(w);
	} else if (!strcmp(id, "close")) {
		wins_close(group, n);
	} else if (!strcmp(id, "min")) {
		win_minimise(w); // psl-spaced takes the others along
	}
}

static void
ask(const struct win *w)
{
	struct win *group[GROUP], *others[MAX_WINS];
	int n = win_group(w, group), k = 0;
	bool keys = keyboard_on();
	struct menu_item it[10];
	it[k++] = item("keyboard", keys ? "keyboard-hide" : "keyboard", keys ? T("Hide keyboard", "收起键盘") : T("Keyboard", "键盘"));
	if (n == 1) {
		it[k++] = item("lock", w->locked ? "unlock" : "lock", w->locked ? T("Unlock", "取消固定") : T("Lock in place", "固定位置"));
	}
	it[k++] = item("only", "focus", only_one(group, n) ? T("Leave focus view", "退出专注")
	                                : n > 1            ? T("Focus on this group", "专注于这一组")
	                                                   : T("Focus on this window", "专注于这个窗口"));
	if (to_join(w, others) > 0) {
		it[k++] = item("join", "group", T("Group with another window", "组合窗口"));
	}
	if (n > 1) {
		it[k++] = w->stacked ? item("row", "row", T("Side by side", "左右排列"))
		                     : item("stack", "stack", T("One above the other", "上下排列"));
		it[k++] = item("split", "ungroup", T("Ungroup", "取消组合"));
	}
	if (nspaces > 1) {
		it[k++] = item("space", "spaces", T("Move to another space", "移到别的空间"));
	}
	it[k++] = item("close", "close", T("Close", "关闭"));
	it[k++] = item("min", "minus", T("Minimise", "最小化"));
	open_menu(it, k, on_chosen);
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	struct bar *b = p->data;
	struct win *w = win_find(b->win), *group[GROUP];
	if (!w) {
		return;
	}
	if (!strcmp(region, "close")) {
		wins_close(group, win_group(w, group));
	} else if (!strcmp(region, "min")) {
		win_minimise(w);
	} else if (!strcmp(region, "move")) {
		copy_str(menu_win, sizeof(menu_win), w->id);
		copy_str(menu_bar, sizeof(menu_bar), p->id);
		ask(w);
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

// The title of a window; the names of those that stand together.
static void
name_it(char tip[64], struct win *const group[], int n)
{
	char text[GROUP * 130];
	int len = snprintf(text, sizeof(text), "%s", n == 1 && group[0]->title[0] ? group[0]->title : win_name(group[0]));
	for (int i = 1; i < n; i++) {
		len += snprintf(text + len, sizeof(text) - (size_t)len, "%s%s", T(", ", "、"), win_name(group[i]));
	}
	copy_str(tip, 64, text);
	if (strcmp(tip, text) != 0) {
		copy_str(tip, 64 - strlen("…"), text);
		strcat(tip, "…");
	}
}

static void
update(struct bar *b, struct win *w)
{
	static struct look now; // compared as a whole, so nothing may be left over in it
	struct win *group[GROUP] = {w};
	memset(&now, 0, sizeof(now));
	// The bars of the others in a group are out of sight. They show what they will when it is split.
	now.n = strcmp(w->host, w->id) ? 1 : win_group(w, group);
	for (int i = 0; i < now.n; i++) {
		const struct app *a = app_find(group[i]->app);
		copy_str(now.of[i].icon, sizeof(now.of[i].icon), a ? a->icon : "");
		copy_str(now.of[i].name, sizeof(now.of[i].name), win_name(group[i]));
	}
	name_it(now.tip, group, now.n);
	now.locked = w->locked;
	now.held = !strcmp(w->id, join_held);
	now.joins = now.held || !strcmp(w->id, join_with);
	if (now.n != b->look.n) {
		panel_redraw(&b->p);
	} else if (memcmp(&now, &b->look, sizeof(now)) != 0) {
		panel_redraw_region(&b->p, "move");
	}
	memcpy(&b->look, &now, sizeof(now));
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
	if (!win_find(join_held) || !win_find(join_with)) {
		join_held[0] = join_with[0] = 0;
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

static void
message(const struct sm_msg *m)
{
	bool join = !strcmp(m->verb, "join"), on = join && sm_int_or(m, "on", 0);
	if (join || !strcmp(m->verb, "hello")) { // it knows of nothing that is held then
		copy_str(join_held, sizeof(join_held), on ? sm_get_or(m, "id", "") : "");
		copy_str(join_with, sizeof(join_with), on ? sm_get_or(m, "with", "") : "");
		changed(CH_WINS);
	}
}

void
bars_mark(const char *region)
{
	int part = 0;
	while (part < PARTS && (!region || strcmp(parts[part].region, region) != 0)) {
		part++;
	}
	for (int i = 0; part != marked && i < MAX_WINS; i++) {
		if (bars[i]) {
			panel_redraw(&bars[i]->p);
		}
	}
	marked = part;
}

static void
shots(const char *dir)
{
	struct win before[MAX_WINS];
	memcpy(before, wins, sizeof(before));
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

	bars_mark("move");
	ui_shot(p, dir, "-mark-move", NULL, NULL);
	bars_mark("close");
	ui_shot(p, dir, "-mark-close", NULL, NULL);
	bars_mark(NULL);

	// The browser is held where it can be joined with the terminal.
	copy_str(join_held, sizeof(join_held), wins[0].id);
	copy_str(join_with, sizeof(join_with), wins[1].id);
	changed(CH_WINS);
	ui_shot(p, dir, "-join-held", "move", "move");
	ui_shot(&bars[1]->p, dir, "-join", NULL, NULL);
	join_held[0] = 0;
	changed(CH_WINS);

	click(p, "move", 0, 0);
	ui_shot(panel_find("menu"), dir, "-window", "item:3", NULL);
	on_chosen("join", NULL);
	ui_shot(panel_find("menu"), dir, "-join", "item:0", NULL);
	on_chosen("space", NULL);
	ui_shot(panel_find("menu"), dir, "-space", "item:1", NULL);

	sample_group(2);
	changed(CH_WINS);
	ui_shot(p, dir, "-two", NULL, NULL);
	ui_shot(p, dir, "-two-move", "move", NULL);
	ui_shot(p, dir, "-two-close", "close", NULL);
	click(p, "move", 0, 0);
	ui_shot(panel_find("menu"), dir, "-group", "item:2", NULL);
	sample_group(GROUP);
	changed(CH_WINS);
	ui_shot(p, dir, "-three", NULL, NULL);
	ui_shot(p, dir, "-three-move-down", "move", "move");
	ui_shot(p, dir, "-three-min", "min", NULL);
	wins[0].stacked = true;
	click(p, "move", 0, 0);
	ui_shot(panel_find("menu"), dir, "-column", "item:2", NULL);
	sample_group(0);

	// More windows than are offered, with long titles.
	for (int i = 1; i < 12; i++) {
		wins[i] = (struct win){.used = true, .visible = true, .space = space_now, .order = (unsigned long)i + 1};
		snprintf(wins[i].id, sizeof(wins[i].id), "window-%d", i);
		copy_str(wins[i].app, sizeof(wins[i].app), i < 11 ? apps[i].id : "");
		copy_str(wins[i].title, sizeof(wins[i].title), i % 3 ? "A long title of a document, chapter 5, page 117.pdf - Viewer" : "");
	}
	click(p, "move", 0, 0);
	on_chosen("join", NULL);
	ui_shot(panel_find("menu"), dir, "-long-join", "item:1", NULL);
	menu_close();

	memcpy(wins, before, sizeof(before));
	for (int i = 0; i < MAX_WINS; i++) {
		if (bars[i]) {
			panel_drop(&bars[i]->p);
			free(bars[i]);
			bars[i] = NULL;
		}
	}
}

const struct part part_bars = {.name = "bars", .changed = changed, .message = message, .shots = shots};
