// SPDX-License-Identifier: BSL-1.0
/*
 * menu.c - a list of choices at a point of another panel (05-shell.md 3.6 and 9.7). There is one
 * menu; opening another one replaces it. psl-spaced closes it by itself when the user pinches
 * anywhere else, goes home, or when the panel it belongs to is gone. A pinch elsewhere also does what
 * is pinched there, unless that is the button that has opened the menu.
 */
#define _GNU_SOURCE
#include "shell.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define MAX_ITEMS 64
#define MAX_ROWS 12 // in view; the others are scrolled to
#define ROW 48.0
#define PAD 8.0      // between the edge and the rows
#define ROW_PAD 16.0 // inside a row
#define ICON 24.0
#define ICON_GAP 12.0
#define LEAST 160.0 // width
#define LEAST_HEAD 240.0 // the same with a head
#define MOST 480.0
#define LIFT 20.0 // 3.6
#define SAME_PINCH 0.2 // s: at most so long after the menu is gone comes what the pinch does that has closed it

static const struct ui_text style = {.size = 16, .weight = 500}, head_style = {.size = 14, .weight = 500, .rgb = UI_TEXT2};

static struct menu_item items[MAX_ITEMS];
static int nitems;
static bool icons; // some of them have one: all texts begin behind it, but not the head
static char parent[32], opener[32]; // the panel it belongs to, and the region of it that has opened it, "": nobody knows
static double left_at; // when a pinch outside has closed it, 0: that is over
static void (*on_chosen)(const char *id, void *data);
static void *on_chosen_data;

static bool is_open;
static bool leaving; // the list before may still be in view at psl-spaced: what is clicked is on that one
static double scroll, scroll0; // what is out of view above (dp); when the drag began
static int settle_timer, drop_timer;

static struct panel menu;

/*
 * Rows.
 */

static bool
scrolls(void)
{
	return nitems > MAX_ROWS;
}

static double
scroll_max(void)
{
	return scrolls() ? (nitems - MAX_ROWS) * ROW : 0;
}

static double
menu_width(void)
{
	double w = items[0].head ? LEAST_HEAD : LEAST;
	for (int i = 0; i < nitems; i++) {
		double text = items[i].head ? ui_text_width(items[i].text, head_style)
		                            : ui_text_width(items[i].text, style) + (icons ? ICON + ICON_GAP : 0);
		w = fmax(w, text + 2 * (PAD + ROW_PAD) + 1); // 1: rounding must not cut a text that fits
	}
	return ceil(fmin(w, MOST));
}

static void
draw_row(struct panel *p, cairo_t *cr, int i, double y)
{
	const struct menu_item *it = &items[i];
	char region[32];
	snprintf(region, sizeof(region), "item:%d", i);
	double w = p->w - 2 * PAD, x = PAD + ROW_PAD, cy = y + ROW / 2, alpha = it->faint ? 0.4 : 1;
	if (it->head) {
		ui_text_mid(cr, it->text, x, cy, w - 2 * ROW_PAD, head_style);
		return;
	}
	if (y > PAD - 1 && y + ROW < p->h - PAD + 1) { // only what is in view as a whole can be clicked
		ui_region(p, region, UI_BUTTON, PAD, y, w, ROW);
	}
	bool hot = ui_hot(p, region) || ui_down(p, region);
	if (hot && it->faint) {
		ui_box(cr, PAD, y, w, ROW, 12, UI_TILE, 0.6);
	} else if (hot) {
		ui_box(cr, PAD, y, w, ROW, 12, it->red ? UI_DANGER : UI_TILE_HOT, 1);
		ui_ring(cr, PAD, y, w, ROW, 12);
	}
	uint32_t rgb = it->red && !hot ? 0xFF8A7E : UI_TEXT;
	if (it->icon) {
		ui_icon(cr, it->icon, x + ICON / 2, cy, ICON, rgb, alpha);
	}
	x += icons ? ICON + ICON_GAP : 0;
	struct ui_text st = style;
	st.rgb = rgb;
	st.alpha = alpha;
	ui_text_mid(cr, it->text, x, cy, p->w - PAD - ROW_PAD - x, st);
}

static void
draw(struct panel *p, cairo_t *cr)
{
	ui_region(p, "plate", UI_AREA, 0, 0, p->w, p->h); // a glance between two rows is not outside of the menu
	if (scrolls()) {
		ui_region(p, "list", UI_SCROLL, 0, PAD, p->w, p->h - 2 * PAD);
	}
	ui_plate(cr, 0, 0, p->w, p->h, 20);
	cairo_save(cr);
	cairo_rectangle(cr, 0, PAD, p->w, p->h - 2 * PAD);
	cairo_clip(cr);
	for (int i = 0; i < nitems; i++) {
		double y = PAD + i * ROW - scroll;
		if (y + ROW > PAD && y < p->h - PAD) {
			draw_row(p, cr, i, y);
		}
	}
	cairo_restore(cr);
	if (scrolls()) {
		double room = p->h - 2 * PAD - 24, part = room * MAX_ROWS / nitems;
		ui_box(cr, p->w - 7, PAD + 12 + (room - part) * scroll / scroll_max(), 4, part, 2, UI_TEXT2, 0.5);
	}
}

/*
 * Scrolling: the rows follow the hand, then the nearest one settles at the top.
 */

static void
settle(void *data)
{
	(void)data;
	double goal = round(scroll / ROW) * ROW, left = goal - scroll;
	settle_timer = 0;
	if (fabs(left) < 1) {
		scroll = goal;
	} else {
		scroll += left * 0.4;
		settle_timer = ui_timer(0.016, settle, NULL);
	}
	panel_redraw(&menu);
}

static void
drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)region;
	(void)x;
	(void)y;
	(void)dx;
	if (!is_open || !scrolls()) {
		return;
	}
	if (phase == UI_BEGIN) {
		ui_timer_stop(&settle_timer);
		scroll0 = scroll + dy; // after a long press the hand has come some way already (8.3)
	}
	scroll = fmin(fmax(scroll0 - dy, 0), scroll_max());
	panel_redraw(p);
	if (phase == UI_END || phase == UI_CANCEL) {
		settle(NULL);
	}
}

/*
 * Opening and closing.
 */

static void
drop(void *data)
{
	(void)data;
	drop_timer = 0;
	panel_drop(&menu);
}

void
menu_close(void)
{
	if (!is_open) {
		return;
	}
	is_open = false;
	leaving = menu.on;
	ui_timer_stop(&settle_timer);
	panel_hide(&menu);
	// Its picture takes room at psl-spaced; the next menu often follows at once, so not immediately.
	ui_timer_stop(&drop_timer);
	drop_timer = ui_timer(2, drop, NULL);
}

void
menu_open(const char *par, double x, double y, bool above, const struct menu_item *it, int n,
          void (*chosen)(const char *id, void *data), void *data)
{
	const char *by = panel_acted_on(par);
	nitems = n < 0 ? 0 : n > MAX_ITEMS ? MAX_ITEMS : n;
	if (nitems == 0) {
		menu_close();
		return;
	}
	memcpy(items, it, (size_t)nitems * sizeof(items[0]));
	icons = false;
	for (int i = 0; i < nitems; i++) {
		icons = icons || items[i].icon;
	}
	if (by || strcmp(parent, par) != 0) { // else it is the next one, by a line of the one before: the same button has led there
		copy_str(opener, sizeof(opener), by ? by : "");
	}
	copy_str(parent, sizeof(parent), par);
	on_chosen = chosen;
	on_chosen_data = data;
	is_open = true;
	scroll = 0;
	ui_timer_stop(&settle_timer);
	ui_timer_stop(&drop_timer);
	panel_size(&menu, menu_width(), (scrolls() ? MAX_ROWS : nitems) * ROW + 2 * PAD);
	panel_add(&menu);
	panel_redraw(&menu);
	panel_attach(&menu, parent, x, y, above, LIFT);
	panel_show(&menu, parent);
}

void
menu_move(const char *par, double x, double y, bool above)
{
	if (is_open && !strcmp(parent, par)) {
		panel_attach(&menu, parent, x, y, above, LIFT);
	}
}

// psl-spaced says both in the same frame: first that the menu is gone, then what is pinched.
bool
menu_left_by(const char *panel, const char *region)
{
	bool now = left_at > 0 && ui_now() - left_at < SAME_PINCH;
	left_at = 0;
	return now && opener[0] && !strcmp(panel, parent) && !strcmp(region, opener);
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	int i;
	if (!is_open || leaving || sscanf(region, "item:%d", &i) != 1 || i < 0 || i >= nitems || items[i].faint) {
		return;
	}
	// The menu is out of the way before anything else happens, so chosen may open the next one.
	struct menu_item it = items[i];
	void (*chosen)(const char *id, void *data) = on_chosen;
	void *data = on_chosen_data;
	menu_close();
	if (chosen) {
		chosen(it.id, data);
	}
}

static void
shown(struct panel *p, bool on, const char *why)
{
	leaving = false;
	if (on && !is_open) {
		panel_hide(p); // nobody has filled it
	} else if (!on && strcmp(why, "room") != 0 && strcmp(why, "asked") != 0) {
		// Also when only its parent went away: it does not come back with it. "asked" was menu_close(); the next menu may
		// have been opened since.
		left_at = is_open && !strcmp(why, "outside") ? ui_now() : 0;
		menu_close();
	}
}

static void
changed(unsigned what)
{
	(void)what;
	// The panel it belongs to went away while there was no connection.
	if (is_open && !panel_find(parent)) {
		menu_close();
	}
}

// A pinch that took a little longer is a choice as well: hold and click are the same.
static struct panel menu = {
    .id = "menu", .kind = "menu", .draw = draw, .click = click, .hold = click, .drag = drag, .shown = shown};

/*
 * Pictures.
 */

static struct menu_item
sample(const char *text)
{
	struct menu_item it = {0};
	copy_str(it.text, sizeof(it.text), text);
	return it;
}

static void
shots(const char *dir)
{
	struct menu_item it[20] = {sample(T("Keyboard", "键盘")), sample(T("Lock in place", "固定位置")),
	                           sample(T("Focus on this window", "专注于这个窗口")), sample(T("Close", "关闭")),
	                           sample(T("Minimise", "最小化"))};
	menu_open("bar", 0, 0, false, it, 5, NULL, NULL);
	ui_shot(&menu, dir, "", NULL, NULL);
	ui_shot(&menu, dir, "-hot", "item:1", NULL);

	it[0] = sample("PICO Space Linux");
	it[1] = sample(T("Release notes of the desktop, chapter 5: the shell with windows, panels and more", "桌面的发布说明第五章：窗口、面板和操作规则，以及更多很长很长很长的内容"));
	it[2] = sample(T("New window", "新窗口"));
	it[2].faint = true;
	it[3] = sample(T("Remove from dock", "从程序坞移除"));
	it[4] = sample(T("Close windows", "关闭所有窗口"));
	it[4].red = true;
	menu_open("dock", 0, 0, true, it, 5, NULL, NULL);
	ui_shot(&menu, dir, "-long", NULL, NULL);
	ui_shot(&menu, dir, "-red", "item:4", NULL);
	ui_shot(&menu, dir, "-faint", "item:2", NULL);

	it[0] = sample("A");
	menu_open("dock", 0, 0, true, it, 1, NULL, NULL);
	ui_shot(&menu, dir, "-small", NULL, NULL);

	it[0] = sample(T("Current window", "当前窗口"));
	it[1] = sample(T("Whole view", "整个视野"));
	it[1].icon = "check";
	menu_open("control", 0, 0, false, it, 2, NULL, NULL);
	ui_shot(&menu, dir, "-choice", "item:1", NULL);

	it[0] = sample(T("Text Editor", "文本编辑器"));
	it[0].head = true;
	it[1] = sample(T("Delete", "删除"));
	menu_open("notes", 0, 0, false, it, 2, NULL, NULL);
	ui_shot(&menu, dir, "-head", NULL, NULL);

	for (int i = 0; i < 20; i++) {
		it[i] = sample(T("A window", "一个窗口"));
	}
	menu_open("dock", 0, 0, true, it, 20, NULL, NULL);
	ui_shot(&menu, dir, "-many", "item:1", NULL);
	scroll = scroll_max();
	ui_shot(&menu, dir, "-many-end", "item:19", NULL);
	scroll -= ROW / 3;
	ui_shot(&menu, dir, "-many-moving", NULL, NULL);
	is_open = false;
	panel_drop(&menu);
}

const struct part part_menu = {.name = "menu", .changed = changed, .shots = shots};
