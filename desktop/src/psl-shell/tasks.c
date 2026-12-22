// SPDX-License-Identifier: BSL-1.0
/*
 * tasks.c - all open windows as cards: bring one to the front, close one or all. The one that was used last comes
 * first. 05-shell.md 9.4.
 */
#define _GNU_SOURCE
#include "shell.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PANEL_W 560.0
#define PANEL_H 733.0
#define PLATE_X 56.0
#define PLATE_W 448.0
#define PAD 12.0
#define HEAD_H 72.0
#define CARD_W 208.0
#define CARD_H 72.0
#define CLOSE_W 48.0
#define GAP 8.0
#define ROWS 6           // that are seen at once
#define FOOT_H 136.0     // from the plate to the lower edge of the close button
#define EMPTY_H 120.0    // where the cards would be, when there are none
#define ASK_FROM 3       // closing so many windows at once is asked for

static struct panel tasks;
static double top;            // of the plate
static double scroll, scroll0; // what is out of view above the list; the same when the drag began

static int
by_use(const void *a, const void *b)
{
	unsigned long x = (*(struct win *const *)a)->order, y = (*(struct win *const *)b)->order;
	return x < y ? 1 : x > y ? -1 : 0;
}

static int
in_order(struct win *out[MAX_WINS])
{
	int n = 0;
	for (int i = 0; i < MAX_WINS; i++) {
		if (wins[i].used) {
			out[n++] = &wins[i];
		}
	}
	qsort(out, (size_t)n, sizeof(out[0]), by_use);
	return n;
}

/*
 * Layout.
 */

static double
cards_height(int n)
{
	int rows = (n + 1) / 2;
	return n ? rows * (CARD_H + GAP) - GAP : EMPTY_H;
}

static double
list_height(int n)
{
	return fmin(cards_height(n), cards_height(2 * ROWS));
}

static double
plate_height(int n)
{
	return HEAD_H + list_height(n) + PAD;
}

// The plate is in the middle when the panel opens. Later on it grows and shrinks at its lower edge as far as there is
// room, so that the cards do not move away while they are being closed.
static void
place(bool anew)
{
	int n = win_count();
	double room = PANEL_H - plate_height(n) - FOOT_H;
	top = anew ? floor(room / 2) : fmin(top, room);
	scroll = fmin(fmax(scroll, 0), cards_height(n) - list_height(n));
}

/*
 * Drawing.
 */

// "win:<id>", "close:<id>". An id that is too long for the name of a region is replaced by its place in wins.
static void
region_of(char out[32], const char *what, const struct win *w)
{
	if (snprintf(out, 32, "%s:%s", what, w->id) >= 32) {
		snprintf(out, 32, "%s:#%d", what, (int)(w - wins));
	}
}

static struct win *
win_of(const char *region, const char *what)
{
	char name[32];
	for (int i = 0; i < MAX_WINS; i++) {
		region_of(name, what, &wins[i]);
		if (wins[i].used && !strcmp(name, region)) {
			return &wins[i];
		}
	}
	return NULL;
}

static void
draw_card_text(cairo_t *cr, const struct win *w, double x, double cy, double width)
{
	const char *name = win_name(w), *sub = w->min ? T("Minimised", "已最小化") : w->title;
	struct ui_text st = {.size = 15, .weight = 600}, small = {.size = 12, .weight = 400, .rgb = UI_TEXT2};
	name = name[0] ? name : T("Window", "窗口");
	bool two = sub[0] && strcmp(sub, name) != 0 && (w->min || ui_text_width(name, st) <= width);
	if (!two) {
		st.lines = 2;
		ui_text_mid(cr, name, x, cy, width, st);
		return;
	}
	double h1 = ui_text_height(name, width, st), h2 = ui_text_height(sub, width, small);
	ui_text(cr, name, x, cy - (h1 + h2) / 2, width, st);
	ui_text(cr, sub, x, cy + (h1 - h2) / 2, width, small);
}

// What of a card is in view gets a region when it is large enough for one.
static void
card_region(struct panel *p, const char *name, double x, double y, double w, double view_y, double view_h)
{
	double y0 = fmax(y, view_y), y1 = fmin(y + CARD_H, view_y + view_h);
	if (y1 - y0 >= 56) {
		ui_region(p, name, UI_BUTTON, x, y0, w, y1 - y0);
	}
}

static void
draw_card(struct panel *p, cairo_t *cr, const struct win *w, double x, double y, double view_y, double view_h)
{
	char open[32], shut[32], tip[64];
	region_of(open, "win", w);
	region_of(shut, "close", w);
	double main_w = CARD_W - CLOSE_W, cy = y + CARD_H / 2, cx = x + CARD_W - CLOSE_W / 2 - 2;
	card_region(p, open, x, y, main_w, view_y, view_h);
	card_region(p, shut, x + main_w, y, CLOSE_W, view_y, view_h);
	copy_str(tip, sizeof(tip), w->title[0] ? w->title : win_name(w));
	ui_tip(p, open, tip);
	ui_tip(p, shut, T("Close", "关闭"));

	// The look reaches over the whole card (see hover()), a pinch only over the region itself.
	bool hot = ui_hot(p, open), shut_hot = ui_hot(p, shut) || ui_down(p, shut);
	const struct app *a = app_find(w->app);
	ui_box(cr, x, y, CARD_W, CARD_H, 24, hot ? UI_TILE_HOT : UI_TILE, 1);
	ui_app_icon(cr, a ? a->icon : "", win_name(w), x + 8 + 28, cy, ui_down(p, open) ? 50 : 56);
	draw_card_text(cr, w, x + 74, cy, main_w - 74 - 2);
	if (hot) {
		ui_ring(cr, x, y, CARD_W, CARD_H, 24);
	}
	if (shut_hot) {
		double d = ui_down(p, shut) ? 34 : 36;
		ui_box(cr, cx - d / 2, cy - d / 2, d, d, d / 2, UI_DANGER, 1);
	}
	ui_icon(cr, "close", cx, cy, 20, shut_hot ? UI_TEXT : UI_TEXT2, 1);
}

static void
draw_scrollbar(cairo_t *cr, double y, double view, double all)
{
	double room = view - 8, h = room * view / all; // it ends before the corner of the plate begins
	ui_box(cr, PLATE_X + PLATE_W - 7, y + scroll / (all - view) * (room - h), 3, h, 1.5, UI_TEXT, 0.35);
}

static void
draw(struct panel *p, cairo_t *cr)
{
	struct win *w[MAX_WINS];
	int n = in_order(w);
	double all = cards_height(n), view = list_height(n), plate_h = plate_height(n), y = top + HEAD_H, foot = top + plate_h;
	ui_region(p, "plate", UI_AREA, PLATE_X, top, PLATE_W, plate_h);
	ui_plate(cr, PLATE_X, top, PLATE_W, plate_h, 32);
	ui_text_mid(cr, T("Tasks", "任务"), PLATE_X + 24, top + HEAD_H / 2, 200, (struct ui_text){.size = 26, .weight = 700});
	if (n) {
		const char *text = T("Close all", "全部关闭");
		double bw = ceil(ui_text_width(text, (struct ui_text){.size = 16, .weight = 600})) + 36;
		ui_text_button(p, cr, "close_all", text, PLATE_X + PLATE_W - PAD - bw, top + (HEAD_H - 48) / 2, bw, 48, 0);
	} else {
		ui_text_mid(cr, T("No open windows", "没有打开的窗口"), PLATE_X + PAD, y + view / 2 - 8, PLATE_W - 2 * PAD,
		            (struct ui_text){.size = 16, .weight = 500, .rgb = UI_TEXT2, .align = UI_CENTER});
	}
	if (all > view) {
		ui_region(p, "list", UI_SCROLL, PLATE_X, y, PLATE_W, view);
		draw_scrollbar(cr, y, view, all);
	}
	cairo_save(cr);
	cairo_rectangle(cr, PLATE_X, y, PLATE_W, view);
	cairo_clip(cr);
	for (int i = 0; i < n; i++) {
		double cy = y + (i / 2) * (CARD_H + GAP) - scroll;
		if (cy + CARD_H > y && cy < y + view) {
			draw_card(p, cr, w[i], PLATE_X + PAD + (i % 2) * (CARD_W + GAP), cy, y, view);
		}
	}
	cairo_restore(cr);
	ui_round_button(p, cr, "home", "home", PANEL_W / 2, foot + 44, 48, 64, 56, 0);
	ui_tip(p, "home", T("Home", "主页"));
	ui_round_button(p, cr, "close", "close", PANEL_W / 2, foot + 108, 48, 64, 56, 0);
	ui_tip(p, "close", T("Close", "关闭"));
}

/*
 * What the user does.
 */

static void
close_all(void)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (wins[i].used) {
			win_close(&wins[i]);
		}
	}
}

static void
on_answer(int button, void *data)
{
	(void)data;
	if (button == 1) {
		close_all();
	}
}

static void
ask_close_all(void)
{
	if (win_count() < ASK_FROM) {
		close_all();
		return;
	}
	char title[96];
	snprintf(title, sizeof(title), T("Close all %d windows?", "关闭全部 %d 个窗口？"), win_count());
	const char *const buttons[] = {T("Cancel", "取消"), T("Close all", "全部关闭")};
	dialog_ask(title, T("What has not been saved can be lost.", "没有保存的内容可能会丢失。"), buttons, 2, 1, on_answer, NULL);
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	struct win *w = win_of(region, "win"), *shut = win_of(region, "close");
	if (w) {
		win_raise(w, p->id); // psl-spaced closes this panel then
	} else if (shut) {
		win_close(shut);
	} else if (!strcmp(region, "close_all")) {
		ask_close_all();
	} else if (!strcmp(region, "home")) {
		shell_open("library", p->id); // the action "home" would only close this panel (05-shell.md 6.1)
	} else if (!strcmp(region, "close")) {
		panel_hide(p);
	}
}

static void
drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)region; // only the list can be dragged; a drag may begin on one of its cards
	(void)x;
	(void)y;
	(void)dx;
	if (phase == UI_BEGIN) {
		scroll0 = scroll + dy;
	}
	scroll = scroll0 - dy;
	place(false);
	panel_redraw_region(p, "list");
}

// The ring goes around the whole card, also where the region to close it begins; that part is drawn anew as well.
static void
hover(struct panel *p)
{
	static char last[32]; // the region that was looked at before
	const char *const both[] = {last, p->hot};
	for (int i = 0; i < 2; i++) {
		const struct win *w = win_of(both[i], "win");
		char shut[32];
		if (w) {
			region_of(shut, "close", w);
			panel_redraw_region(p, shut);
		}
	}
	copy_str(last, sizeof(last), p->hot);
}

static void
shown(struct panel *p, bool on, const char *why)
{
	(void)why;
	if (!on) {
		// Drawn now for the next time it opens.
		scroll = 0;
		place(true);
		panel_redraw(p);
	}
}

/*
 * The part.
 */

static struct panel tasks = {.id = "tasks", .kind = "tasks", .w = PANEL_W, .h = PANEL_H, .draw = draw, .click = click, .hold = click,
                             .drag = drag, .hover = hover, .shown = shown};

static void
start(void)
{
	place(true);
	panel_add(&tasks);
}

static void
changed(unsigned what)
{
	if (what & (CH_WINS | CH_APPS)) {
		place(!tasks.on);
		panel_redraw(&tasks);
	}
}

static void
shots(const char *dir)
{
	struct win before[MAX_WINS];
	memcpy(before, wins, sizeof(before));
	changed(CH_WINS);
	ui_shot(&tasks, dir, "", NULL, NULL);
	ui_shot(&tasks, dir, "-hot", "win:terminal", NULL);
	ui_shot(&tasks, dir, "-hot-close", "close:browser", NULL);

	// As many as there can be, with long names.
	for (int i = 3; i < MAX_WINS; i++) {
		struct win *w = &wins[i];
		*w = (struct win){.used = true, .visible = true, .w = 1280, .h = 800, .order = (unsigned long)i + 1};
		snprintf(w->id, sizeof(w->id), "window-%d", i);
		copy_str(w->app, sizeof(w->app), i < napps ? apps[i].id : "");
		copy_str(w->title, sizeof(w->title), i % 2 ? "A document with a very long title.pdf - Viewer" : "");
	}
	copy_str(wins[4].id, sizeof(wins[4].id), "an.id.that.fills.all.of.its.room");
	copy_str(wins[13].app, sizeof(wins[13].app), "long");
	copy_str(wins[14].app, sizeof(wins[14].app), "nobody-knows-it");
	copy_str(wins[14].title, sizeof(wins[14].title), "Donaudampfschifffahrtsgesellschaft and so on");
	changed(CH_WINS);
	ui_shot(&tasks, dir, "-long", "win:window-13", NULL);
	scroll = 150;
	ui_shot(&tasks, dir, "-long-scrolled", NULL, NULL);
	scroll = 0;

	memset(wins, 0, sizeof(wins));
	changed(CH_WINS);
	ui_shot(&tasks, dir, "-empty", NULL, NULL);
	memcpy(wins, before, sizeof(before));
	changed(CH_WINS);
}

const struct part part_tasks = {.name = "tasks", .start = start, .changed = changed, .shots = shots};
