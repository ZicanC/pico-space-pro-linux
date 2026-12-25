// SPDX-License-Identifier: BSL-1.0
/*
 * dock.c - the dock (05-shell.md 9.2), always there: the library, the applications the user keeps in
 * it, those that are open besides, below them the time and the ways to tasks, control centre and
 * notifications, and at the bottom a round grip that moves it. The empty places of the plate do as well.
 */
#define _GNU_SOURCE
#include "sway.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define EDGE 72.0      // the grip is within it below, nothing above: the middle of the rest is the middle of the panel
#define H (EDGE + 148 + EDGE)
#define PLATE_Y (EDGE + 4)
#define PLATE_H 88.0
#define MIN_W 420.0
#define MAX_W 1428.0
#define SIDE 20.0      // from the edge of the plate to the first icon
#define CELL 76.0
#define LINE 20.0      // the place of the line between the two groups
#define ICON 64.0
#define ICONS_Y (EDGE + 48)   // middle of the row of icons
#define STATUS_Y (EDGE + 120) // middle of the row below
#define GRIP_Y (EDGE + 193)
#define GRIP 40.0
#define GRIP_LARGE 48.0 // when it is looked at
#define MAX_ITEMS 24   // more than that would be too small to point at

static struct item
{
	struct app app; // a copy: the list may change
	bool open;      // it has windows
	bool group;     // one of them stands together with others (3.13)
	bool pinned;
} items[MAX_ITEMS];
static int nitems;   // without the library
static int nothers;  // of them at the end: open, not pinned
static char others[MAX_WINS][64]; // these, in the order they came
static int dots_timer;

static char menu_app[64], menu_wins[MAX_WINS][32]; // what the open menu is about

static void draw(struct panel *p, cairo_t *cr);
static void click(struct panel *p, const char *region, double x, double y);
static bool menu(struct panel *p, const char *region, double x, double y);

static struct panel dock = {
    .id = "dock", .kind = "dock", .w = MIN_W, .h = H, .draw = draw, .click = click, .hold = click, .menu = menu};

/*
 * What is in it.
 */

static bool
is_open(const struct app *a)
{
	struct win *w;
	return win_of_app(a, &w, 1) > 0;
}

// Icons do not change their places while windows are used: the order in which they came is kept.
static int
update_others(struct app **out)
{
	int n = 0;
	for (int i = 0; i < MAX_WINS; i++) {
		const struct app *a = others[i][0] ? app_find(others[i]) : NULL;
		if (a && is_open(a) && !app_pinned(a)) {
			memmove(others[n++], others[i], sizeof(others[0]));
		}
	}
	memset(others[n], 0, (size_t)(MAX_WINS - n) * sizeof(others[0]));
	for (int i = 0; i < MAX_WINS && n < MAX_WINS; i++) {
		const struct app *a = wins[i].used && win_here(&wins[i]) ? app_find(wins[i].app) : NULL;
		bool there = !a || app_pinned(a);
		for (int k = 0; k < n; k++) {
			there = there || !strcmp(others[k], a->id);
		}
		if (!there) {
			copy_str(others[n++], sizeof(others[0]), a->id);
		}
	}
	for (int i = 0; i < n; i++) {
		out[i] = app_find(others[i]);
	}
	return n;
}

static double
row_width(void) // of all icons at their full size
{
	return (nitems + 1) * CELL + (nothers > 0 ? LINE : 0);
}

// The middle of an icon, 0 is the library, and the width of its place; both smaller when there are many.
static double
icon_x(int i, double *cell)
{
	double all = row_width(), f = fmin((dock.w - 2 * SIDE) / all, 1);
	*cell = CELL * f;
	return (dock.w - all * f) / 2 + (i + 0.5) * *cell + (nothers > 0 && i > nitems - nothers ? LINE * f : 0);
}

static void
put(struct item *it, const struct app *a, bool pinned)
{
	struct win *list[MAX_WINS];
	int n = win_of_app(a, list, MAX_WINS);
	memset(it, 0, sizeof(*it));
	memcpy(&it->app, a, sizeof(it->app));
	it->open = n > 0;
	for (int i = 0; i < n; i++) {
		it->group = it->group || list[i]->host[0];
	}
	it->pinned = pinned;
}

static void
update(void)
{
	static struct item now[MAX_ITEMS];
	struct app *pins[MAX_ITEMS], *rest[MAX_WINS];
	int nr = update_others(rest), np = app_pins(pins, MAX_ITEMS - 1 - nr), n = 0;
	for (int i = 0; i < np; i++) {
		put(&now[n++], pins[i], true);
	}
	for (int i = 0; i < nr; i++) {
		put(&now[n++], rest[i], false);
	}
	bool same = n == nitems && nr == nothers;
	for (int i = 0; i < n; i++) {
		if (same && memcmp(&now[i], &items[i], sizeof(now[0])) != 0) {
			same = !strcmp(now[i].app.id, items[i].app.id);
			char region[32];
			app_region(region, "app:", now[i].app.id);
			panel_redraw_region(&dock, region);
		}
	}
	memcpy(items, now, sizeof(items));
	nitems = n;
	nothers = nr;
	if (!same) {
		panel_size(&dock, fmin(fmax(2 * SIDE + row_width(), MIN_W), MAX_W), H);
		panel_redraw(&dock);
	}
}

/*
 * Drawing.
 */

static void
dot(cairo_t *cr, double cx, double cy, double r, uint32_t rgb)
{
	cairo_new_sub_path(cr);
	cairo_arc(cr, cx, cy, r, 0, 2 * M_PI);
	ui_color(cr, rgb, 1);
	cairo_fill(cr);
}

static void
draw_plate(struct panel *p, cairo_t *cr)
{
	ui_region(p, "plate", UI_MOVES, 0, PLATE_Y, p->w, PLATE_H);
	ui_plate(cr, 0, PLATE_Y, p->w, PLATE_H, PLATE_H / 2);
	// The eyes pass over it all the time, so it only gets a little brighter where it can be taken hold of.
	if (ui_hot(p, "plate") || ui_down(p, "plate")) {
		ui_round(cr, 1, PLATE_Y + 1, p->w - 2, PLATE_H - 2, PLATE_H / 2 - 1);
		ui_color(cr, 0xFFFFFF, ui_down(p, "plate") ? 0.6 : 0.35);
		cairo_set_line_width(cr, 2);
		cairo_stroke(cr);
	}
}

static void
draw_status(struct panel *p, cairo_t *cr)
{
	double x = p->w / 2 - (2 * 56 + 160 + 56) / 2 + 28; // four of them, the third is wider
	ui_round_button(p, cr, "spaces", "spaces", x, STATUS_Y, 36, 56, 48, 0);
	ui_tip(p, "spaces", T("Spaces", "平行空间"));
	ui_round_button(p, cr, "tasks", "windows", x + 56, STATUS_Y, 36, 56, 48, 0);
	ui_tip(p, "tasks", T("Tasks", "任务中心"));
	status_capsule(p, cr, x + 56 + 108, STATUS_Y, 160, 48);
	x += 56 + 2 * 108;
	ui_round_button(p, cr, "notes", "bell", x, STATUS_Y, 36, 56, 48, 0);
	ui_tip(p, "notes", T("Notifications", "通知中心"));
	if (notes_unread() > 0) {
		dot(cr, x + 13, STATUS_Y - 13, 6.5, UI_PLATE);
		dot(cr, x + 13, STATUS_Y - 13, 4.5, UI_DANGER);
	}
}

// It has no ground of its own, so it has to stand out from a bright and from a dark room.
static void
draw_grip(struct panel *p, cairo_t *cr)
{
	bool down = ui_down(p, "grip"), hot = ui_hot(p, "grip") || down;
	double d = hot && !down ? GRIP_LARGE : GRIP, x = p->w / 2 - d / 2, y = GRIP_Y - d / 2;
	ui_region(p, "grip", UI_MOVES, p->w / 2 - 48, GRIP_Y - 24, 96, 48);
	ui_box(cr, x, y, d, d, d / 2, UI_TEXT, hot ? 0.5 : 0.25);
	ui_round(cr, x + 0.5, y + 0.5, d - 1, d - 1, d / 2);
	ui_color(cr, UI_PLATE, 0.45);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
	ui_box(cr, p->w / 2 - 6, GRIP_Y - 6, 12, 12, 6, UI_PLATE, 0.6);
	dot(cr, p->w / 2, GRIP_Y, 5, UI_TEXT);
	if (hot) {
		ui_ring(cr, x, y, d, d, d / 2);
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	double cell, x = icon_x(0, &cell), d = cell * ICON / CELL;
	draw_plate(p, cr);
	ui_round_button(p, cr, "library", "grid", x, ICONS_Y, d, cell, CELL, 0);
	ui_tip_above(p, "library", T("Home", "主页"));
	for (int i = 0; i < nitems; i++) {
		const struct item *it = &items[i];
		x = icon_x(i + 1, &cell);
		if (i == nitems - nothers) {
			ui_box(cr, x - (cell + LINE * cell / CELL) / 2 - 0.5, ICONS_Y - 18, 1, 36, 0, 0xFFFFFF, 0.3);
		}
		char region[32];
		app_region(region, "app:", it->app.id);
		ui_region(p, region, UI_BUTTON, x - cell / 2, ICONS_Y - CELL / 2, cell, CELL);
		ui_tip_above(p, region, it->app.name);
		app_draw(cr, &it->app, x, ICONS_Y, d, ui_hot(p, region), ui_down(p, region));
		if (it->open) {
			dot(cr, x, PLATE_Y + PLATE_H - 4, 2, UI_TEXT);
		}
		if (it->group) {
			double out = d / 2 * M_SQRT1_2; // on the edge of the icon, at the upper right
			dot(cr, x + out, ICONS_Y - out, 10, UI_PLATE);
			dot(cr, x + out, ICONS_Y - out, 8, UI_ACCENT);
			ui_icon(cr, "group", x + out, ICONS_Y - out, 12, UI_TEXT, 1);
		}
	}
	draw_status(p, cr);
	draw_grip(p, cr);
}

/*
 * What the user does.
 */

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	struct app *a = app_of_region(region, "app:");
	const struct panel *notes = panel_find("notes");
	if (a) {
		lessons_opens(a);
		app_open(a, p->id);
	} else if (!strcmp(region, "library") || !strcmp(region, "tasks") || !strcmp(region, "spaces")) {
		shell_toggle(region, p->id);
	} else if (!strcmp(region, "status")) {
		shell_toggle("control", p->id);
	} else if (!strcmp(region, "notes") && notes && notes->on) {
		shell_close("notes");
	} else if (!strcmp(region, "notes")) {
		notes_open(p->id);
	}
}

static void
chosen(const char *id, void *data)
{
	(void)data;
	struct app *a = app_find(menu_app);
	struct win *list[MAX_WINS], *w = NULL;
	int k;
	if (sscanf(id, "win:%d", &k) == 1 && k >= 0 && k < MAX_WINS) {
		w = win_find(menu_wins[k]);
		if (w) {
			win_raise(w, dock.id);
		}
	} else if (a && !strcmp(id, "new")) {
		app_open_new(a, dock.id);
	} else if (a && (!strcmp(id, "pin") || !strcmp(id, "unpin"))) {
		app_pin(a, id[0] == 'p');
	} else if (a && !strcmp(id, "close")) {
		wins_close(list, win_of_app(a, list, MAX_WINS));
	}
}

static void
add_line(struct menu_item *it, const char *id, const char *text, bool faint)
{
	*it = (struct menu_item){.faint = faint};
	copy_str(it->id, sizeof(it->id), id);
	copy_str(it->text, sizeof(it->text), text);
}

static bool
menu(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	const struct app *a = app_of_region(region, "app:");
	if (!a) {
		return false;
	}
	struct menu_item it[MAX_WINS + 3];
	struct win *list[MAX_WINS];
	int n = win_of_app(a, list, MAX_WINS), k = 0;
	for (; k < n; k++) {
		char id[16];
		snprintf(id, sizeof(id), "win:%d", k);
		copy_str(menu_wins[k], sizeof(menu_wins[k]), list[k]->id);
		add_line(&it[k], id, list[k]->title[0] ? list[k]->title : a->name, false);
	}
	bool pinned = app_pinned(a);
	add_line(&it[k++], "new", T("New window", "新窗口"), a->starting);
	add_line(&it[k++], pinned ? "unpin" : "pin", pinned ? T("Remove from dock", "从程序坞移除") : T("Keep in dock", "保留在程序坞"), false);
	if (n > 0) {
		add_line(&it[k++], "close", n > 1 ? T("Close windows", "关闭所有窗口") : T("Close", "关闭"), false);
	}
	copy_str(menu_app, sizeof(menu_app), a->id);
	int i = 0;
	while (i < nitems && strcmp(items[i].app.id, a->id) != 0) {
		i++;
	}
	double cell; // above the middle of the icon, not where the user has looked
	menu_open(p->id, icon_x(i + 1, &cell), PLATE_Y + 2, true, it, k, chosen, NULL);
	return true;
}

/*
 * The part.
 */

static void
dots(void *data)
{
	(void)data;
	bool any = false;
	dots_timer = 0;
	for (int i = 0; i < nitems; i++) {
		if (items[i].app.starting) {
			char region[32];
			app_region(region, "app:", items[i].app.id);
			panel_redraw_region(&dock, region);
			any = true;
		}
	}
	if (any) {
		dots_timer = ui_timer(OPENING_STEP, dots, NULL);
	}
}

static void
changed(unsigned what)
{
	if (what & (CH_APPS | CH_WINS | CH_SETTINGS)) {
		update();
		if (!dots_timer) {
			dots(NULL);
		}
	}
	if (what & CH_STATUS) {
		panel_redraw_region(&dock, "status");
	}
	if (what & CH_NOTES) {
		panel_redraw_region(&dock, "notes");
	}
}

static void
start(void)
{
	panel_add(&dock);
	panel_show(&dock, NULL);
}

static void
shots(const char *dir)
{
	char pins[sizeof(settings.dock)];
	copy_str(pins, sizeof(pins), settings.dock);
	update();
	ui_shot(&dock, dir, "", NULL, NULL);
	ui_shot(&dock, dir, "-hot", "app:files", NULL);
	ui_shot(&dock, dir, "-down", "app:files", "app:files");
	ui_shot(&dock, dir, "-library", "library", NULL);
	ui_shot(&dock, dir, "-plate", "plate", NULL);
	ui_shot(&dock, dir, "-grip", "grip", NULL);
	ui_shot(&dock, dir, "-grip-down", "grip", "grip");
	app_find("text")->starting = true;
	update();
	ui_shot(&dock, dir, "-starting", "notes", NULL);
	app_find("text")->starting = false;
	sample_group(2);
	update();
	ui_shot(&dock, dir, "-group", "app:browser", NULL);
	sample_group(0);
	copy_str(settings.dock, sizeof(settings.dock), "files");
	update();
	ui_shot(&dock, dir, "-few", NULL, NULL);
	for (int i = 0; i < napps; i++) {
		app_pin(&apps[i], true);
	}
	update();
	ui_shot(&dock, dir, "-many", "app:maps", NULL);
	copy_str(settings.dock, sizeof(settings.dock), pins);
	update();
}

const struct part part_dock = {.name = "dock", .start = start, .changed = changed, .shots = shots};
