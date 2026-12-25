// SPDX-License-Identifier: BSL-1.0
/*
 * bars.c - the bar under every window: its icon, by which the window is moved and which has its menu,
 * and close and minimise beside it (05-shell.md 3.2, 3.6 and 9.6). psl-spaced puts a bar below its
 * window and hides it together with it. Of windows that stand together (3.13) it shows one bar, that
 * of the main one: this has the icons of all of them, and what is done with it is done with all of
 * them.
 *
 * The bars are in view all the time, so there is only the icon until somebody looks there. They have
 * no ground: every part has to stand out from a bright and from a dark room by itself.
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
#define MID 52.0  // height of the middle of all that is drawn
#define ICON 40.0
#define NEXT 28.0 // from one icon to the next one, which lies on it
#define DISC 28.0
#define DISC_LARGE 40.0 // the one that is looked at
#define DISC_A 0.5      // opacity of the others
#define MENU_Y 107.0    // upper edge of the menu below the bar
#define MENU_ABOVE_Y 24.0

#define SEEN_S 0.13 // how long the discs take to come
#define GONE_S 0.05 // and to go
#define GROW_S 0.16 // how long a part takes to its other size
#define STEP_S 0.02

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

struct change // of something that is drawn, from 0 to 1 or back
{
	double from, to, since, takes;
	double drawn; // what the picture shows
};
#define PRESSED 0.4 // of the size of what is looked at

struct look // what a bar shows
{
	int n; // icons: of every window that stands there, in their order
	struct
	{
		char icon[256], name[96];
	} of[GROUP];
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
	struct change size[PARTS]; // 0 quiet, 1 looked at
	struct change seen[PARTS]; // 0 not there, 1 there
	int timer;
};
static struct bar *bars[MAX_WINS];
static char join_held[32], join_with[32]; // the windows that can be joined by letting go (3.13), "": none

struct place
{
	double x, y, w, h; // of the region
	double cx;         // middle of what is drawn
	double reach;      // it draws no further than this to the left and right
};

// The table of 9.6: the more icons there are the more room they take, and the discs give way.
static struct place
place(const struct bar *b, int part)
{
	double more = (b->look.n - 1) * NEXT / 2; // on each side
	switch (part) {
	case CLOSE: return (struct place){0, 24, 102 - more, 56, 90 - more, DISC_LARGE / 2};
	case MIN: return (struct place){198 + more, 24, 102 - more, 56, 210 + more, DISC_LARGE / 2};
	default: return (struct place){102 - more, 0, 96 + 2 * more, BAR_H, BAR_W / 2, 30 + 1.1 * more};
	}
}

/*
 * Drawing.
 */

static double
changed_to(const struct change *c, double now)
{
	double left = c->takes > 0 ? fmin(fmax(1 - (now - c->since) / c->takes, 0), 1) : 0;
	return c->to + (c->from - c->to) * left * left * left;
}

static void
change(struct change *c, double to, double takes)
{
	if (to != c->to) {
		double now = ui_now();
		c->from = changed_to(c, now);
		c->to = to;
		c->takes = ui_offline || !settings.motion ? 0 : takes;
		c->since = now - STEP_S; // the first step is taken at once: what is looked at must answer without a delay
	}
}

static void
draw_disc(struct bar *b, cairo_t *cr, int part, const char *icon, uint32_t rgb)
{
	double seen = b->seen[part].drawn, size = b->size[part].drawn, white = fmin(size / PRESSED, 1);
	double d = DISC + (DISC_LARGE - DISC) * size, cx = place(b, part).cx, x = cx - d / 2, y = MID - d / 2;
	if (seen <= 0) {
		return;
	}
	ui_box(cr, x, y, d, d, d / 2, UI_TEXT, seen * (DISC_A + (1 - DISC_A) * white));
	ui_round(cr, x + 0.5, y + 0.5, d - 1, d - 1, d / 2);
	ui_color(cr, UI_PLATE, 0.3 * seen);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
	ui_icon(cr, icon, cx, MID, d / 2, rgb, seen);
	if (ui_hot(&b->p, parts[part].region) || (marked == part && b->p.hot[0])) {
		ui_ring(cr, x, y, d, d, d / 2);
	}
}

// Light inside and dark outside: whatever is behind it, one of them can be seen.
static void
draw_edge(cairo_t *cr, double cx, double w)
{
	ui_round(cr, cx - w / 2 - 0.5, -ICON / 2 - 0.5, w + 1, ICON + 1, ICON / 2 + 0.5);
	ui_color(cr, UI_PLATE, 0.45);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
	ui_round(cr, cx - w / 2 + 0.75, -ICON / 2 + 0.75, w - 1.5, ICON - 1.5, ICON / 2 - 0.75);
	ui_color(cr, 0xFFFFFF, 0.8);
	cairo_set_line_width(cr, 1.5);
	cairo_stroke(cr);
}

static void
draw_icons(struct bar *b, cairo_t *cr)
{
	const struct look *l = &b->look;
	double w = ICON + (l->n - 1) * NEXT, scale = 1 + 0.1 * b->size[MOVE].drawn;
	// The disc that the lessons speak of is not there yet: whoever looks at the icon will see it.
	bool mark = marked == MOVE || (marked != PARTS && !b->p.hot[0]);
	cairo_save(cr);
	cairo_translate(cr, place(b, MOVE).cx, MID);
	cairo_scale(cr, scale, scale);
	if (l->held) {
		ui_box(cr, -w / 2, -ICON / 2, w, ICON, ICON / 2, UI_PLATE, UI_PLATE_A);
		draw_edge(cr, 0, w);
		ui_icon(cr, "group", 0, 0, 24, UI_TEXT, 1);
	}
	for (int i = 0; !l->held && i < l->n; i++) { // each on the one before
		double cx = (i - (l->n - 1) / 2.0) * NEXT;
		ui_app_icon(cr, l->of[i].icon, l->of[i].name, cx, 0, ICON);
		draw_edge(cr, cx, ICON);
	}
	if (ui_hot(&b->p, "move") || l->joins || mark) { // a little outside, so that it leaves room for the icon
		ui_ring(cr, -w / 2 - 3, -ICON / 2 - 3, w + 6, ICON + 6, ICON / 2 + 3);
	}
	if (l->locked) {
		ui_box(cr, w / 2 - 15, 5, 20, 20, 10, UI_PLATE, 1);
		ui_box(cr, w / 2 - 13.5, 6.5, 17, 17, 8.5, UI_ACCENT, 1);
		ui_icon(cr, "lock", w / 2 - 5, 15, 12, UI_TEXT, 1);
	}
	cairo_restore(cr);
}

static void
step(void *data)
{
	struct bar *b = data;
	b->timer = 0;
	panel_redraw(&b->p);
}

static void
draw(struct panel *p, cairo_t *cr)
{
	struct bar *b = p->data;
	double x0, y0, x1, y1, now = ui_now();
	bool looked = p->hot[0], moving = false; // nothing is, while the window is moved or gets another size (4.3)
	cairo_clip_extents(cr, &x0, &y0, &x1, &y1);
	ui_region(p, "bar", UI_AREA, 0, 0, BAR_W, BAR_H);
	for (int i = 0; i < PARTS; i++) {
		const char *region = parts[i].region;
		struct place at = place(b, i);
		struct change *size = &b->size[i], *seen = &b->seen[i];
		ui_region(p, region, parts[i].kind, at.x, at.y, at.w, at.h);
		change(size, !ui_hot(p, region) ? 0 : ui_down(p, region) ? PRESSED : 1, GROW_S);
		change(seen, i == MOVE || looked, looked ? SEEN_S : GONE_S);
		// A part that is not drawn as a whole now keeps the size it has in the picture, or it would get a seam.
		if (x0 <= at.cx - at.reach && x1 >= at.cx + at.reach) {
			size->drawn = changed_to(size, now);
			seen->drawn = changed_to(seen, now);
		}
		if (seen->drawn <= 0 && seen->to <= 0) { // nobody sees how it gets small again
			*size = (struct change){0};
		}
		moving = moving || size->drawn != size->to || seen->drawn != seen->to;
	}
	draw_disc(b, cr, CLOSE, "close", UI_DANGER);
	draw_disc(b, cr, MIN, "minus", UI_PLATE);
	draw_icons(b, cr);
	if (moving && !b->timer) {
		b->timer = ui_timer(STEP_S, step, b);
	}
}

// The discs come and go with a look at any part of the bar, not only at the one that is drawn anew by itself.
static void
hover(struct panel *p)
{
	panel_redraw(p);
}

/*
 * What is clicked.
 */

#define MAX_JOIN 8 // windows to choose from (9.6)

static char menu_win[32], menu_bar[32]; // the window whose menu was opened, and its bar

static struct menu_item
item(const char *id, const char *text)
{
	struct menu_item it = {0};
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
	menu_open(menu_bar, BAR_W / 2, above ? MENU_ABOVE_Y : MENU_Y, above, it, n, chosen, NULL);
}

// The keyboard may be called when the menu is there already, with Super + K for instance.
void
bars_keyboard(void)
{
	menu_move(menu_bar, BAR_W / 2, MENU_ABOVE_Y, true);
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
		it[i] = item(list[i]->id, list[i]->title[0] ? list[i]->title : win_name(list[i]));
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
			it[n++] = item(id, space_name(&spaces[i]));
		}
	}
	open_menu(it, n, on_space);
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
	if (!strcmp(id, "keyboard")) {
		keyboard_toggle();
	} else if (!strcmp(id, "lock")) {
		win_lock(w, !w->locked);
	} else if (!strcmp(id, "only")) {
		win_only(w);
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
	it[k++] = item("keyboard", keys ? T("Hide keyboard", "收起键盘") : T("Keyboard", "键盘"));
	if (n == 1) {
		it[k++] = item("lock", w->locked ? T("Unlock", "取消固定") : T("Lock in place", "固定位置"));
	}
	it[k++] = item("only", win_only_one(w) ? T("Leave focus view", "退出专注")
	                       : n > 1         ? T("Focus on this group", "专注于这一组")
	                                       : T("Focus on this window", "专注于这个窗口"));
	if (to_join(w, others) > 0) {
		it[k++] = item("join", T("Group with another window", "组合窗口"));
	}
	if (n > 1) {
		it[k++] = w->stacked ? item("row", T("Side by side", "左右排列")) : item("stack", T("One above the other", "上下排列"));
		it[k++] = item("split", T("Ungroup", "取消组合"));
	}
	if (nspaces > 1) {
		it[k++] = item("space", T("Move to another space", "移到别的空间"));
	}
	it[k++] = item("close", T("Close", "关闭"));
	it[k++] = item("min", T("Minimise", "最小化"));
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
	b->seen[MOVE].to = b->seen[MOVE].drawn = 1; // the icon is always there
	b->p = (struct panel){.id = b->id, .kind = "bar", .w = BAR_W, .h = BAR_H, .draw = draw, .click = click, .hold = click,
	                      .hover = hover, .data = b};
	panel_add(&b->p);
	panel_attach(&b->p, win, 0, 0, false, 0);
	return b;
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
	ui_shot(p, dir, "-looked-at", "bar", NULL);
	ui_shot(p, dir, "-move", "move", NULL);
	ui_shot(p, dir, "-move-down", "move", "move");
	ui_shot(p, dir, "-moved", NULL, "move");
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
	ui_shot(p, dir, "-mark-close-move", "move", NULL);
	bars_mark(NULL);

	// The browser is held where it can be joined with the terminal.
	copy_str(join_held, sizeof(join_held), wins[0].id);
	copy_str(join_with, sizeof(join_with), wins[1].id);
	changed(CH_WINS);
	ui_shot(p, dir, "-join-held", NULL, "move");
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
	ui_shot(p, dir, "-three-looked-at", "bar", NULL);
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
