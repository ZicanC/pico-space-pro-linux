// SPDX-License-Identifier: BSL-1.0
/*
 * spaces_panel.c - the panel with the parallel spaces (05-shell.md 9.11): a capsule for each of them, with its scenery and with
 * what is open there, and one more to add another. What a space is and does stands in spaces.c.
 */
#define _GNU_SOURCE
#include "../psl-spaced/environment.h"
#include "shell.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PANEL_W 888.0
#define PANEL_H 424.0
#define PLATE_X 64.0
#define PLATE_W 760.0
#define PLATE_H 344.0
#define COLS 5
#define COL_X 97.0
#define STEP_X 142.0
#define CAP_Y 24.0 // a capsule ...
#define CAP_W 126.0
#define CAP_H 200.0
#define REST_W 108.0 // ... and one that is not in view and not looked at
#define REST_H 172.0
#define NAME_Y 232.0
#define MORE_Y 280.0 // of the button below
#define MORE_W 56.0
#define MORE_H 48.0
#define ICONS 3 // so many applications are shown at most
#define ICON_D 24.0

#define PICTURE_PX 2.0f // pixels per dp of the pictures of the sceneries
#define PICTURE_FOV 0.9f

#define SLIDE 0.32  // s, from page to page
#define FLICK 500.0 // dp/s: letting go so fast turns the page
#define PULL 0.1    // of a page: so far does it as well

static const struct ui_text name_style = {.size = 16, .weight = 700, .align = UI_CENTER, .lines = 2};
static const struct ui_text note_style = {.size = 13, .weight = 400, .rgb = UI_TEXT2, .align = UI_CENTER, .lines = 3};

static struct panel panel;
static int asking; // the number of the space that is perhaps to be deleted, or 0

/*
 * Pages, turned by the buttons and by pulling sideways, as in the library.
 */

static int page;       // the one that is or will be in view
static double pos;     // where it is now, in pages
static double from, t0;
static int slide_timer;
static bool pulled;
static double pull_from, pull_dx, pull_t, pull_speed;

// The last column is for one more.
static int
last_page(void)
{
	return nspaces / COLS;
}

static bool
moving(void)
{
	return pulled || slide_timer;
}

static void
slide(void *data)
{
	(void)data;
	double t = fmin((ui_now() - t0) / SLIDE, 1), left = 1 - t;
	pos = page + (from - page) * left * left * left;
	slide_timer = t < 1 ? ui_timer(1.0 / 60, slide, NULL) : 0;
	slide_timer ? panel_redraw_region(&panel, "row") : panel_redraw(&panel);
}

static void
settle(int where)
{
	page = where < 0 ? 0 : where > last_page() ? last_page() : where;
	asking = 0;
	from = pos;
	t0 = ui_now();
	ui_timer_stop(&slide_timer);
	slide(NULL);
}

// The page with this column, at once.
static void
jump(int column)
{
	ui_timer_stop(&slide_timer);
	pulled = false;
	pos = page = column / COLS;
}

static void
drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)region;
	(void)x;
	(void)y;
	(void)dy;
	double now = ui_now();
	if (phase == UI_BEGIN) {
		ui_timer_stop(&slide_timer);
		pulled = true;
		asking = 0;
		pull_from = pos + dx / PLATE_W; // after a long press the hand has come some way already (8.3)
		pull_dx = dx;
		pull_t = now;
		pull_speed = 0;
	}
	if (!pulled) {
		return; // the panel was closed meanwhile
	}
	if (now - pull_t > 0.005) {
		pull_speed = 0.5 * pull_speed + 0.5 * (dx - pull_dx) / (now - pull_t);
		pull_dx = dx;
		pull_t = now;
	}
	pos = pull_from - dx / PLATE_W;
	pos = pos < 0 ? pos / 3 : pos > last_page() ? last_page() + (pos - last_page()) / 3 : pos; // nothing is there: it follows less
	panel_redraw_region(p, "row");
	if (phase == UI_END || phase == UI_CANCEL) {
		int to = (int)lround(pos);
		if (to == page && phase == UI_END) {
			to += pos - page > PULL || pull_speed < -FLICK ? 1 : pos - page < -PULL || pull_speed > FLICK ? -1 : 0;
		}
		pulled = false;
		settle(to);
	}
}

/*
 * Drawing. x is where the column is now, rest where its regions are.
 */

static void
disc(cairo_t *cr, double cx, double cy, double r, uint32_t rgb)
{
	cairo_arc(cr, cx, cy, r, 0, 2 * M_PI);
	ui_color(cr, rgb, 1);
	cairo_fill(cr);
}

// The windows that stand for the applications there, the one that was used last first.
static int
open_there(int space, const struct win *out[ICONS])
{
	unsigned long below = ~0ul;
	int n = 0;
	while (n < ICONS) {
		const struct win *next = NULL;
		for (int i = 0; i < MAX_WINS; i++) {
			const struct win *w = &wins[i];
			bool there = w->used && (w->space ? w->space : space_now) == space;
			next = there && w->order < below && (!next || w->order > next->order) ? w : next;
		}
		if (!next) {
			break;
		}
		below = next->order;
		bool shown = false;
		for (int k = 0; k < n; k++) {
			shown = shown || !strcmp(win_name(out[k]), win_name(next));
		}
		if (!shown) {
			out[n++] = next;
		}
	}
	return n;
}

static void
draw_icons(cairo_t *cr, int space, double cx, double cy)
{
	const struct win *list[ICONS];
	int n = open_there(space, list);
	for (int i = 0; i < n; i++) {
		const struct app *a = app_find(list[i]->app);
		ui_app_icon(cr, a ? a->icon : "", win_name(list[i]), cx + (i - (n - 1) / 2.0) * (ICON_D + 5), cy, ICON_D);
	}
}

struct capsule
{
	double x, y, w, h;
	bool lit; // looked at or pressed
};

// Finds its size, and makes all that is drawn until end_capsule() smaller while it is pressed.
static struct capsule
begin_capsule(struct panel *p, cairo_t *cr, const char *region, double x, bool big)
{
	bool still = !moving(), down = still && ui_down(p, region), lit = down || (still && ui_hot(p, region));
	big = big || lit;
	struct capsule c = {.w = big ? CAP_W : REST_W, .h = big ? CAP_H : REST_H, .lit = lit};
	c.x = x + (CAP_W - c.w) / 2;
	c.y = CAP_Y + (CAP_H - c.h) / 2;
	double cx = x + CAP_W / 2, cy = CAP_Y + CAP_H / 2, scale = down ? 0.95 : 1;
	cairo_save(cr);
	cairo_translate(cr, cx, cy);
	cairo_scale(cr, scale, scale);
	cairo_translate(cr, -cx, -cy);
	return c;
}

static void
end_capsule(cairo_t *cr, const struct capsule *c, bool ring)
{
	if (ring) {
		ui_ring(cr, c->x, c->y, c->w, c->h, c->w / 2);
	}
	cairo_restore(cr);
}

static void
draw_more(struct panel *p, cairo_t *cr, const char *region, double x)
{
	bool lit = !moving() && (ui_hot(p, region) || ui_down(p, region));
	double left = x + (CAP_W - MORE_W) / 2, cy = MORE_Y + MORE_H / 2;
	if (lit) {
		ui_box(cr, left, MORE_Y + 4, MORE_W, MORE_H - 8, 20, UI_TILE_HOT, 1);
		ui_ring(cr, left, MORE_Y + 4, MORE_W, MORE_H - 8, 20);
	}
	for (int i = -1; i <= 1; i++) {
		disc(cr, x + CAP_W / 2 + 9 * i, cy, 2.75, lit ? UI_TEXT : UI_TEXT2);
	}
}

static void
draw_question(struct panel *p, cairo_t *cr, const struct space *s, double x)
{
	char region[2][32], text[160];
	snprintf(region[0], sizeof(region[0]), "delete:%d", s->id);
	snprintf(region[1], sizeof(region[1]), "keep:%d", s->id);
	ui_box(cr, x, CAP_Y, CAP_W, CAP_H, CAP_W / 2, UI_TILE, 0.55);
	ui_text_mid(cr, T("Delete?", "删除？"), x + 12, CAP_Y + 38, CAP_W - 24, name_style);
	ui_text_button(p, cr, region[0], T("Delete", "删除"), x + 15, CAP_Y + 62, CAP_W - 30, 48, UI_RED);
	ui_text_button(p, cr, region[1], T("Keep", "保留"), x + 15, CAP_Y + 118, CAP_W - 30, 48, 0);
	double y = NAME_Y + ui_text(cr, space_name(s), x - 4, NAME_Y, CAP_W + 8, name_style) + 6;
	snprintf(text, sizeof(text), T("Its windows move to\n%s", "它的窗口会移到\n“%s”"), space_name(space_default()));
	ui_text(cr, text, x - 4, y, CAP_W + 8, note_style);
}

static void
draw_space(struct panel *p, cairo_t *cr, const struct space *s, double x, double rest, bool here)
{
	char region[32], more[32];
	const char *name = space_name(s);
	bool now = s->id == space_now;
	int scenery = env_find(s->environment);
	snprintf(region, sizeof(region), "space:%d", s->id);
	snprintf(more, sizeof(more), "more:%d", s->id);
	if (here) {
		ui_region(p, region, UI_BUTTON, rest, CAP_Y, CAP_W, CAP_H);
		ui_region(p, more, UI_BUTTON, rest + (CAP_W - MORE_W) / 2, MORE_Y, MORE_W, MORE_H);
		ui_tip(p, more, T("More", "更多"));
		struct ui_text whole = name_style;
		whole.lines = 3;
		if (!moving() && ui_text_height(name, CAP_W + 8, whole) > ui_text_height(name, CAP_W + 8, name_style)) {
			ui_tip(p, region, name); // it is cut below the capsule
		}
	}
	struct capsule c = begin_capsule(p, cr, region, x, now);
	if (!view_draw(cr, scenery, c.x, c.y, c.w, c.h, c.w / 2)) {
		ui_box(cr, c.x, c.y, c.w, c.h, c.w / 2, UI_TILE, 1);
	}
	if (c.lit) {
		ui_box(cr, c.x, c.y, c.w, c.h, c.w / 2, 0xFFFFFF, 0.1);
	}
	if (scenery < 0) {
		ui_icon(cr, "room", x + CAP_W / 2, CAP_Y + CAP_H / 2, 40, UI_TEXT2, 1);
	}
	if (now) {
		disc(cr, x + CAP_W / 2, CAP_Y + 32, 13, UI_RING);
		ui_icon(cr, "check", x + CAP_W / 2, CAP_Y + 32, 18, 0xFFFFFF, 1);
	}
	draw_icons(cr, s->id, x + CAP_W / 2, CAP_Y + CAP_H / 2 + 56);
	end_capsule(cr, &c, now || c.lit);
	ui_text(cr, name, x - 4, NAME_Y, CAP_W + 8, name_style);
	draw_more(p, cr, more, x);
}

static void
draw_add(struct panel *p, cairo_t *cr, double x, double rest, bool here)
{
	bool full = nspaces == MAX_SPACES;
	double alpha = full ? 0.45 : 1;
	if (here) {
		ui_region(p, "add", UI_BUTTON, rest, CAP_Y, CAP_W, CAP_H);
	}
	struct capsule c = begin_capsule(p, cr, "add", x, false);
	ui_box(cr, c.x, c.y, c.w, c.h, c.w / 2, c.lit ? UI_TILE_HOT : UI_TILE, alpha * (c.lit ? 1 : 0.55));
	ui_icon(cr, "plus", x + CAP_W / 2, CAP_Y + CAP_H / 2, 40, UI_TEXT, alpha);
	end_capsule(cr, &c, c.lit);
	struct ui_text st = name_style;
	st.weight = 600;
	st.rgb = UI_TEXT2;
	st.alpha = alpha;
	ui_text(cr, T("Add a space", "加一个空间"), x - 4, NAME_Y, CAP_W + 8, st);
}

static void
draw_page(struct panel *p, cairo_t *cr, int which)
{
	for (int i = which * COLS; i < (which + 1) * COLS && i <= nspaces; i++) {
		double rest = COL_X + (i % COLS) * STEP_X, x = rest + (which - pos) * PLATE_W;
		bool here = which == page;
		if (i == nspaces) {
			draw_add(p, cr, x, rest, here);
		} else if (here && spaces[i].id == asking) {
			draw_question(p, cr, &spaces[i], x);
		} else {
			draw_space(p, cr, &spaces[i], x, rest, here);
		}
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	bool pages = last_page() > 0;
	ui_region(p, "row", pages ? UI_SCROLL : UI_AREA, PLATE_X, 0, PLATE_W, PLATE_H);
	ui_plate(cr, PLATE_X, 0, PLATE_W, PLATE_H, 32);
	cairo_save(cr);
	ui_round(cr, PLATE_X + 1, 1, PLATE_W - 2, PLATE_H - 2, 31);
	cairo_clip(cr);
	for (int i = 0; i <= last_page(); i++) {
		if (i == page || fabs(i - pos) < 1) {
			draw_page(p, cr, i);
		}
	}
	cairo_restore(cr);
	if (pages) {
		const double left = PLATE_X / 2, right = PANEL_W - left, cy = PLATE_H / 2;
		ui_round_button(p, cr, "prev", "chevron-left", left, cy, 56, 64, 96, page > 0 ? 0 : UI_FAINT);
		ui_tip(p, "prev", T("Previous page", "上一页"));
		ui_round_button(p, cr, "next", "chevron-right", right, cy, 56, 64, 96, page < last_page() ? 0 : UI_FAINT);
		ui_tip(p, "next", T("Next page", "下一页"));
	}
	ui_close_button(p, cr, PANEL_W / 2, PANEL_H - 32, 56);
}

/*
 * What the user does with them.
 */

static void
renamed(const char *text, void *data)
{
	struct space *s = space_find((int)(intptr_t)data);
	if (s && text) {
		space_rename(s, text);
	}
}

static void
chosen(const char *id, void *data)
{
	struct space *s = space_find((int)(intptr_t)data);
	if (s && !strcmp(id, "rename")) {
		dialog_ask_text(T("Rename this space", "给空间改名"), space_name(s), SPACE_NAME, T("Rename", "改名"), renamed, data);
	} else if (s && !strcmp(id, "delete") && s != space_default()) {
		asking = s->id;
		panel_redraw(&panel);
	}
}

static void
open_menu(const struct space *s)
{
	struct menu_item items[2] = {{.id = "rename"}, {.id = "delete", .red = true}};
	copy_str(items[0].text, sizeof(items[0].text), T("Rename", "改名"));
	copy_str(items[1].text, sizeof(items[1].text), T("Delete", "删除"));
	double x = COL_X + (s - spaces) % COLS * STEP_X + CAP_W / 2;
	menu_open("spaces", x, MORE_Y + MORE_H, false, items, s == space_default() ? 1 : 2, chosen, (void *)(intptr_t)s->id);
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	const char *number = strchr(region, ':');
	struct space *s = number ? space_find(atoi(number + 1)) : NULL;
	if (!strcmp(region, "close")) {
		panel_hide(p);
	} else if (!strcmp(region, "prev") || !strcmp(region, "next")) {
		settle(page + (region[0] == 'p' ? -1 : 1));
	} else if (moving()) {
		return;
	} else if (!strcmp(region, "add")) {
		if (!space_add()) {
			toast(T("10 spaces at most", "最多 10 个空间"));
		}
	} else if (s && !strncmp(region, "space:", 6)) {
		panel_hide(p);
		space_go(s->id);
	} else if (s && !strncmp(region, "more:", 5)) {
		open_menu(s);
	} else if (s && s->id == asking) {
		asking = 0;
		region[0] == 'd' ? space_delete(s) : panel_redraw(p);
	}
}

static bool
menu(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	const struct space *s = strncmp(region, "space:", 6) ? NULL : space_find(atoi(region + 6));
	if (!s || moving()) {
		return false;
	}
	open_menu(s);
	return true;
}

static void
ready(void)
{
	panel_redraw(&panel);
}

static void
views(void)
{
	views_make((int)(CAP_W * PICTURE_PX), (int)(CAP_H * PICTURE_PX), PICTURE_FOV, ready);
}

static void
begin_there(void)
{
	asking = 0;
	jump((int)(space_here() - spaces));
	panel_redraw(&panel);
}

static void
shown(struct panel *p, bool on, const char *why)
{
	(void)p;
	if (on) {
		views(); // not before somebody wants to see them
		if (pulled) { // psl-spaced has ended meanwhile, and nobody says how the pull has
			pulled = false;
			settle(page);
		}
	} else if (strcmp(why, "room") != 0) { // after a look at the room everything is as it was (8.3)
		begin_there(); // so that it is right when it comes up again
	}
}

static struct panel panel = {.id = "spaces", .kind = "spaces", .w = PANEL_W, .h = PANEL_H, .draw = draw, .click = click, .hold = click,
                             .menu = menu, .drag = drag, .shown = shown};

/*
 * The part.
 */

static void
start(void)
{
	begin_there();
	panel_add(&panel);
}

static void
changed(unsigned what)
{
	if (!panel.on && (what & CH_SPACES)) {
		begin_there();
	}
	if (page > last_page()) {
		jump(nspaces);
	}
	asking = space_find(asking) ? asking : 0;
	if (what & (CH_SPACES | CH_WINS | CH_APPS | CH_SETTINGS)) {
		panel_redraw(&panel);
	}
}

/*
 * Pictures.
 */

static void
shot(const char *dir, const char *suffix, const char *hot, const char *down, int which)
{
	jump(which * COLS);
	ui_shot(&panel, dir, suffix, hot, down);
}

static void
shots(const char *dir)
{
	shot(dir, "-plain", NULL, NULL, 0); // the pictures are not ready yet
	views();
	shot(dir, "", NULL, NULL, 0);
	shot(dir, "-hot", "space:2", NULL, 0);
	shot(dir, "-down", "space:1", "space:1", 0);
	shot(dir, "-more", "more:3", NULL, 0);
	shot(dir, "-add", "add", NULL, 0);
	asking = 3;
	shot(dir, "-asking", NULL, NULL, 0);
	shot(dir, "-asking-hot", "delete:3", NULL, 0);
	asking = 0;

	int four = nspaces;
	while (space_add()) {
	}
	space_now = 7;
	shot(dir, "-ten", NULL, NULL, 0);
	shot(dir, "-ten-2", "prev", NULL, 1);
	shot(dir, "-ten-3", "add", NULL, 2);
	jump(0);
	pos = 0.4;
	pulled = true;
	ui_shot(&panel, dir, "-pulled", "row", "row");

	nspaces = four;
	space_now = 1;
	const char *const names[] = {T("A name of 24 characters.", "一二三四五六七八九十一二三四五六七八九十一二三四"), T("Supercalifragilisticexpi", "看电影和电视剧的地方"),
	                             T("Work in the afternoon", "在家里写作的那一个空间"), "WWWWWWWWWWWWWWWWWWWWWWWW"};
	for (int i = 0; i < four; i++) {
		copy_str(spaces[i].name, sizeof(spaces[i].name), names[i]);
	}
	shot(dir, "-long", "space:1", NULL, 0);
	asking = 2;
	shot(dir, "-long-asking", "keep:2", NULL, 0);
	asking = 0;
	for (int i = 0; i < four; i++) {
		spaces[i].name[0] = 0;
	}

	nspaces = 1;
	shot(dir, "-one", NULL, NULL, 0);
	nspaces = four;
}

const struct part part_spaces_panel = {.name = "spaces_panel", .start = start, .changed = changed, .shots = shots};
